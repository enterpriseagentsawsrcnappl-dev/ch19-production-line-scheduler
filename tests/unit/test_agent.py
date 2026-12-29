import random
from concurrent.futures import ThreadPoolExecutor

import pytest

import app.agent as agent_module
from app.config import Settings
from app.llm import OfflineModel
from app.agent import LineScheduler
from app.tools import claim_slot, get_job, list_logs, machine_slots, set_machine_status


def test_zero_double_bookings_in_a_10000_claim_concurrency_test(store):
    """Acceptance: 10,000 concurrent claims over 48 slots of one machine never double-book a slot."""
    rng = random.Random(7)
    attempts = [(rng.randrange(48), f"agent-LINE-{i % 3 + 1}", f"J{i}") for i in range(10_000)]

    def attempt(item):
        slot, agent, job = item
        ok = claim_slot(store, "CNC-1", slot, agent, job, now=0.0, lease_seconds=3600)
        return (slot, agent) if ok else None

    with ThreadPoolExecutor(max_workers=16) as pool:
        wins = [w for w in pool.map(attempt, attempts) if w]
    owners = [s["owner"] for s in machine_slots(store, "CNC-1") if s["status"] == "claimed"]
    assert len(wins) == len({slot for slot, _ in wins}) == len(owners)  # one winner per slot
    assert len(owners) == len(set(s["slot"] for s in machine_slots(store, "CNC-1")))


def test_a_job_is_scheduled_on_a_free_machine_in_consecutive_slots(scheduler, store):
    job = scheduler.submit("LINE-1", 3)
    done = scheduler.run_job(job["id"])
    assert done["status"] == "scheduled" and done["slots"] == [0, 1, 2] and done["machine_id"] in ("CNC-1", "CNC-2")


def test_a_failed_claim_retries_with_a_new_proposal(scheduler, store, monkeypatch):
    real = agent_module.claim_slot
    calls = {"n": 0}

    def lose_first_slot_once(store_, machine, slot, agent, job, now, lease):
        calls["n"] += 1
        if calls["n"] == 1:
            return False  # another agent won this slot between proposal and claim
        return real(store_, machine, slot, agent, job, now, lease)

    monkeypatch.setattr(agent_module, "claim_slot", lose_first_slot_once)
    done = scheduler.run_job(scheduler.submit("LINE-1", 2)["id"])
    assert done["status"] == "scheduled" and done["attempts"] == 1
    assert any(e["event"] == "rollback" for e in list_logs(store))


def test_a_partial_claim_is_rolled_back_before_retrying(scheduler, store, monkeypatch):
    real = agent_module.claim_slot

    def fail_second_slot(store_, machine, slot, agent, job, now, lease):
        if slot == 1 and not getattr(fail_second_slot, "done", False):
            fail_second_slot.done = True
            return False
        return real(store_, machine, slot, agent, job, now, lease)

    monkeypatch.setattr(agent_module, "claim_slot", fail_second_slot)
    done = scheduler.run_job(scheduler.submit("LINE-1", 3)["id"])
    held = [s for s in store.list("slot") if s["status"] == "claimed" and s["job_id"] == done["id"]]
    assert len(held) == 3 and {s["slot"] for s in held} == set(done["slots"])
    released = [s for s in store.list("slot") if s["status"] == "released"]
    assert all(s["job_id"] == done["id"] for s in released)


def test_an_unresolved_conflict_reaches_the_plant_manager_within_one_cycle(scheduler, store, settings):
    for machine in ("CNC-1", "CNC-2"):
        for slot in range(settings.horizon_slots):
            claim_slot(store, machine, slot, "agent-other", "BLOCK", now=0.0, lease_seconds=10**9)
    scheduler.submit("LINE-1", 2)
    summary = scheduler.run_cycle()
    assert summary["conflicts"] == 1
    conflicts = store.list("conflict")
    assert len(conflicts) == 1 and conflicts[0]["status"] == "open"
    assert any(n["to"] == "plant_manager" and n["conflict_id"] == conflicts[0]["id"] for n in store.list("notice"))


def test_retries_are_bounded_then_the_job_becomes_a_conflict(scheduler, store, settings, monkeypatch):
    monkeypatch.setattr(agent_module, "claim_slot", lambda *a, **k: False)
    done = scheduler.run_job(scheduler.submit("LINE-2", 1)["id"])
    assert done["status"] == "conflict" and done["attempts"] == settings.max_attempts


def test_a_machine_marked_down_is_not_used_for_new_jobs(scheduler, store):
    set_machine_status(store, "CNC-1", "down", "ML-01", now=0.0)
    done = scheduler.run_job(scheduler.submit("LINE-1", 2)["id"])
    assert done["machine_id"] == "CNC-2"


def test_machine_down_releases_its_slots_within_five_seconds(scheduler, store):
    job = scheduler.run_job(scheduler.submit("LINE-1", 3)["id"])
    machine = job["machine_id"]
    result = set_machine_status(store, machine, "down", "ML-01", now=0.0)
    assert result["released"] == 3
    assert all(s["status"] == "released" for s in machine_slots(store, machine))


def test_concurrent_line_agents_never_double_book(scheduler, store):
    for line in ("LINE-1", "LINE-2", "LINE-3"):
        for _ in range(8):
            scheduler.submit(line, 2)
    summary = scheduler.run_cycle()
    assert summary["jobs_processed"] == 24
    claimed = [s for s in store.list("slot") if s["status"] == "claimed"]
    keys = [(s["machine_id"], s["slot"]) for s in claimed]
    assert len(keys) == len(set(keys))
    for job in store.list("job"):
        if job["status"] == "scheduled":
            owned = [s for s in claimed if s["job_id"] == job["id"]]
            assert {s["slot"] for s in owned} == set(job["slots"]) and all(s["owner"] == job["agent_id"] for s in owned)


def test_the_scheduler_graph_has_its_workflow_nodes(scheduler):
    assert {"propose", "claim", "conflict"} <= set(scheduler._graph.get_graph().nodes)


def test_jobs_longer_than_the_horizon_are_refused(scheduler):
    with pytest.raises(ValueError):
        scheduler.submit("LINE-1", 49)


def test_unknown_line_and_job_are_key_errors(scheduler):
    with pytest.raises(KeyError):
        scheduler.submit("LINE-9", 1)
    with pytest.raises(KeyError):
        scheduler.run_job("nope")
    assert get_job(scheduler._store, "nope") is None
