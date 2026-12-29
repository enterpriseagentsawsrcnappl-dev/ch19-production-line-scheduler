"""Production line scheduler agents. One agent per line; agents coordinate only through the shared slot table.

Per job, a LangGraph workflow:  propose -> claim -> done
                                   ^         |  (a claim failed: roll back, retry with a new proposal)
                                   +---------+
                                propose -> conflict (no capacity)  |  claim -> conflict (attempts used up)
- propose reads the slot table and suggests a window; it writes nothing.
- claim takes each slot with a conditional write. If any slot is lost, the slots already taken for this
  attempt are released (rollback) and the next proposal starts later in the horizon.
- conflict is raised to the plant manager as an open conflict with a notice.
The model never chooses slots; it only writes the conflict summary.

`run_cycle` runs every line agent in its own thread, so agents really do race for the same machines.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, TypedDict

from langgraph.graph import END, StateGraph

from app.config import Settings
from app.llm import SchedulerModel
from app.store import Store
from app.tools import (
    claim_slot, get_job, log_event, machines_of_type, record_conflict, release_slot, slot_is_free, create_job,
)


class JobState(TypedDict):
    job_id: str
    cursor: int
    attempts: int
    machine_id: str | None
    start: int | None
    route: str


class LineScheduler:
    def __init__(self, store: Store, model: SchedulerModel, settings: Settings,
                 clock: Callable[[], float] = time.time) -> None:
        self._store = store
        self._model = model
        self._settings = settings
        self._clock = clock
        self._graph = self._build()

    # --- public API ---

    def submit(self, line_id: str, slots_needed: int) -> dict[str, Any]:
        if slots_needed < 1 or slots_needed > self._settings.horizon_slots:
            raise ValueError("slots_needed must fit in the scheduling horizon")
        return create_job(self._store, line_id, slots_needed)

    def run_job(self, job_id: str) -> dict[str, Any]:
        job = get_job(self._store, job_id)
        if job is None:
            raise KeyError("job not found")
        if job["status"] != "pending":
            return job
        self._graph.invoke({"job_id": job_id, "cursor": 0, "attempts": 0, "machine_id": None, "start": None, "route": ""})
        return get_job(self._store, job_id)  # type: ignore[return-value]

    def run_cycle(self) -> dict[str, Any]:
        """One scheduling cycle: each line's agent works through its pending jobs, lines in parallel."""
        jobs = [j for j in self._store.list("job") if j["status"] == "pending"]
        by_line: dict[str, list[dict[str, Any]]] = {}
        for job in sorted(jobs, key=lambda j: j["id"]):
            by_line.setdefault(job["line_id"], []).append(job)

        def work(line_jobs: list[dict[str, Any]]) -> list[str]:
            return [self.run_job(j["id"])["status"] for j in line_jobs]

        with ThreadPoolExecutor(max_workers=max(1, len(by_line))) as pool:
            outcomes = [s for result in pool.map(work, by_line.values()) for s in result]
        return {"jobs_processed": len(outcomes), "scheduled": outcomes.count("scheduled"),
                "conflicts": outcomes.count("conflict")}

    # --- graph ---

    def _build(self):
        builder = StateGraph(JobState)
        builder.add_node("propose", self._propose)
        builder.add_node("claim", self._claim)
        builder.add_node("conflict", self._conflict)
        builder.set_entry_point("propose")
        builder.add_conditional_edges("propose", lambda s: s["route"], {"claim": "claim", "conflict": "conflict"})
        builder.add_conditional_edges("claim", lambda s: s["route"],
                                      {"done": END, "retry": "propose", "conflict": "conflict"})
        builder.add_edge("conflict", END)
        return builder.compile()

    def _propose(self, state: JobState) -> dict[str, Any]:
        job = get_job(self._store, state["job_id"])
        now = self._clock()
        n = job["slots_needed"]
        for start in range(state["cursor"], self._settings.horizon_slots - n + 1):
            for machine in machines_of_type(self._store, job["machine_type"]):
                if machine["status"] != "up":
                    continue
                if all(slot_is_free(self._store, machine["id"], s, now) for s in range(start, start + n)):
                    return {"machine_id": machine["id"], "start": start, "route": "claim"}
        return {"route": "conflict"}

    def _claim(self, state: JobState) -> dict[str, Any]:
        job = get_job(self._store, state["job_id"])
        machine_id, start, n = state["machine_id"], state["start"], job["slots_needed"]
        now = self._clock()
        claimed: list[int] = []
        for slot in range(start, start + n):
            if claim_slot(self._store, machine_id, slot, job["agent_id"], job["id"], now, self._settings.lease_seconds):
                claimed.append(slot)
                continue
            for taken in claimed:  # roll back what this attempt took
                release_slot(self._store, machine_id, taken, job["agent_id"], now)
            log_event(self._store, "rollback", job["agent_id"], machine_id, start, job["id"], now, f"slot {slot} lost")
            attempts = state["attempts"] + 1
            job["attempts"] = attempts
            self._store.put("job", job)
            if attempts >= self._settings.max_attempts:
                return {"attempts": attempts, "route": "conflict"}
            return {"attempts": attempts, "cursor": start + 1, "route": "retry"}
        job.update({"status": "scheduled", "machine_id": machine_id, "slots": claimed, "attempts": state["attempts"]})
        self._store.put("job", job)
        return {"route": "done"}

    def _conflict(self, state: JobState) -> dict[str, Any]:
        job = get_job(self._store, state["job_id"])
        job["status"] = "conflict"
        job["attempts"] = max(job["attempts"], state["attempts"])
        self._store.put("job", job)
        summary = self._model.summarise_conflict(job["id"], job["machine_type"], job["attempts"])  # noqa: E501
        record_conflict(self._store, job, summary, self._clock())
        return {"route": "done"}
