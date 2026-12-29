import pytest

from app.tools import (
    claim_slot, get_slot, list_logs, machine_slots, release_machine, release_slot, resolve_conflict,
    set_machine_status, slot_is_free,
)


def test_a_free_slot_can_be_claimed_once(store):
    assert claim_slot(store, "CNC-1", 0, "agent-LINE-1", "J1", now=0.0, lease_seconds=60)
    assert not claim_slot(store, "CNC-1", 0, "agent-LINE-2", "J2", now=0.0, lease_seconds=60)


def test_a_claim_on_a_down_machine_is_refused_and_logged(store):
    set_machine_status(store, "CNC-2", "down", "ML-01", now=0.0)
    assert not claim_slot(store, "CNC-2", 0, "agent-LINE-1", "J1", now=0.0, lease_seconds=60)
    assert any(e["reason"] == "machine_down" for e in list_logs(store))


def test_only_the_owner_can_release_a_slot(store):
    claim_slot(store, "CNC-1", 1, "agent-LINE-1", "J1", now=0.0, lease_seconds=60)
    assert not release_slot(store, "CNC-1", 1, "agent-LINE-2", now=1.0)
    assert release_slot(store, "CNC-1", 1, "agent-LINE-1", now=1.0)
    assert slot_is_free(store, "CNC-1", 1, now=2.0)


def test_machine_down_frees_its_slots_and_leaves_other_machines_alone(store):
    for s in range(3):
        claim_slot(store, "CNC-1", s, "agent-LINE-1", "J1", now=0.0, lease_seconds=60)
    claim_slot(store, "CNC-2", 0, "agent-LINE-2", "J2", now=0.0, lease_seconds=60)
    assert release_machine(store, "CNC-1", now=1.0) == 3
    assert all(s["status"] == "released" for s in machine_slots(store, "CNC-1"))
    assert get_slot(store, "CNC-2", 0)["status"] == "claimed"


def test_lease_expiry_lets_another_agent_take_over_a_crashed_agents_slot(store):
    assert claim_slot(store, "CNC-1", 5, "agent-crashed", "J1", now=0.0, lease_seconds=30)
    assert not claim_slot(store, "CNC-1", 5, "agent-LINE-2", "J2", now=29.0, lease_seconds=30)
    assert claim_slot(store, "CNC-1", 5, "agent-LINE-2", "J2", now=31.0, lease_seconds=30)
    assert any(e["event"] == "lease_takeover" and e["agent_id"] == "agent-LINE-2" for e in list_logs(store))


def test_every_claim_and_release_is_logged_with_the_agent_id(store):
    claim_slot(store, "PRESS-1", 2, "agent-LINE-3", "J9", now=0.0, lease_seconds=60)
    release_slot(store, "PRESS-1", 2, "agent-LINE-3", now=1.0)
    events = [(e["event"], e["agent_id"]) for e in list_logs(store)]
    assert events == [("claim", "agent-LINE-3"), ("release", "agent-LINE-3")]


def test_only_a_known_maintenance_lead_can_change_machine_status(store):
    with pytest.raises(PermissionError):
        set_machine_status(store, "CNC-1", "down", "ML-99", now=0.0)
    with pytest.raises(KeyError):
        set_machine_status(store, "NO-MACHINE", "down", "ML-01", now=0.0)


def test_only_a_known_plant_manager_resolves_a_conflict(store):
    store.put("conflict", {"id": "C1", "status": "open", "resolved_by": None, "resolution": None, "job_id": "J"})
    with pytest.raises(PermissionError):
        resolve_conflict(store, "C1", "PM-99", "move it")
    done = resolve_conflict(store, "C1", "PM-01", "move the job to LINE-2")
    assert done["status"] == "resolved" and done["resolved_by"] == "PM-01"
    with pytest.raises(ValueError):
        resolve_conflict(store, "C1", "PM-01", "again")


def test_the_store_conditional_writes_are_atomic_under_threads(store):
    from concurrent.futures import ThreadPoolExecutor

    wins = []

    def attempt(i):
        if store.put_if_absent("probe", {"id": "same", "version": 1, "owner": i}):
            wins.append(i)

    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(attempt, range(500)))
    assert len(wins) == 1
    assert store.replace_if("probe", "same", 999, {"id": "same", "version": 2}) is False
