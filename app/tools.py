"""Tools for the production line schedulers. Plain Python; the line agents, REST API and MCP server all use them.

Shared machine state is the slot table. Every claim and release is a conditional write:
  - a free slot is taken with put_if_absent, or with replace_if on its version when it was released or its lease expired
  - a held slot cannot be taken by anyone else until its lease expires
  - every claim, release and takeover is logged with the agent id
A crashed agent holds a slot only until its lease runs out.
"""

from __future__ import annotations

import uuid
from typing import Any

from app.store import Store


def get_line(store: Store, line_id: str) -> dict[str, Any] | None:
    return store.get("line", line_id)


def get_machine(store: Store, machine_id: str) -> dict[str, Any] | None:
    return store.get("machine", machine_id)


def machines_of_type(store: Store, machine_type: str) -> list[dict[str, Any]]:
    return sorted([m for m in store.list("machine") if m["machine_type"] == machine_type], key=lambda m: m["id"])


def slot_key(machine_id: str, slot: int) -> str:
    return f"{machine_id}:{slot}"


def log_event(store: Store, event: str, agent_id: str, machine_id: str, slot: int | None, job_id: str | None,
              now: float, reason: str | None = None) -> dict[str, Any]:
    """Audit record. Carries agent ids, machine and slot; no personal data."""
    return store.put("log", {"id": str(uuid.uuid4()), "event": event, "agent_id": agent_id, "machine_id": machine_id,
                             "slot": slot, "job_id": job_id, "reason": reason, "at": now})


def get_slot(store: Store, machine_id: str, slot: int) -> dict[str, Any] | None:
    return store.get("slot", slot_key(machine_id, slot))


def slot_is_free(store: Store, machine_id: str, slot: int, now: float) -> bool:
    rec = get_slot(store, machine_id, slot)
    return rec is None or rec["status"] == "released" or rec["lease_expires_at"] <= now


def claim_slot(store: Store, machine_id: str, slot: int, agent_id: str, job_id: str, now: float, lease_seconds: int) -> bool:
    """Claim one slot with conditional writes. Returns False if another agent holds it or the machine is down."""
    machine = get_machine(store, machine_id)
    if machine is None or machine["status"] != "up":
        log_event(store, "claim_failed", agent_id, machine_id, slot, job_id, now, "machine_down")
        return False
    key = slot_key(machine_id, slot)
    claim = {"id": key, "machine_id": machine_id, "slot": slot, "status": "claimed", "owner": agent_id,
             "job_id": job_id, "version": 1, "lease_expires_at": now + lease_seconds}
    if store.put_if_absent("slot", claim):
        log_event(store, "claim", agent_id, machine_id, slot, job_id, now)
        return True
    current = store.get("slot", key)
    if current is None:  # cannot happen with a correct store; fail closed
        log_event(store, "claim_failed", agent_id, machine_id, slot, job_id, now, "store_inconsistent")
        return False
    if current["status"] == "claimed" and current["lease_expires_at"] > now:
        log_event(store, "claim_failed", agent_id, machine_id, slot, job_id, now, f"held_by:{current['owner']}")
        return False
    claim["version"] = current["version"] + 1
    if store.replace_if("slot", key, current["version"], claim):
        event = "lease_takeover" if current["status"] == "claimed" else "claim"
        log_event(store, event, agent_id, machine_id, slot, job_id, now)
        return True
    log_event(store, "claim_failed", agent_id, machine_id, slot, job_id, now, "lost_race")
    return False


def release_slot(store: Store, machine_id: str, slot: int, agent_id: str, now: float) -> bool:
    """Release a slot this agent holds. Other agents' slots are not released."""
    key = slot_key(machine_id, slot)
    current = store.get("slot", key)
    if current is None or current["status"] != "claimed" or current["owner"] != agent_id:
        return False
    released = {**current, "status": "released", "version": current["version"] + 1}
    if store.replace_if("slot", key, current["version"], released):
        log_event(store, "release", agent_id, machine_id, slot, current["job_id"], now)
        return True
    return False


def release_machine(store: Store, machine_id: str, now: float) -> int:
    """Free every claimed slot on a machine that is marked down. Returns how many were freed."""
    freed = 0
    for rec in [s for s in store.list("slot") if s["machine_id"] == machine_id and s["status"] == "claimed"]:
        current = store.get("slot", rec["id"])
        if current is None or current["status"] != "claimed":
            continue
        released = {**current, "status": "released", "version": current["version"] + 1}
        if store.replace_if("slot", rec["id"], current["version"], released):
            log_event(store, "release", current["owner"], machine_id, current["slot"], current["job_id"], now, "machine_down")
            freed += 1
    return freed


def set_machine_status(store: Store, machine_id: str, status: str, lead_id: str, now: float) -> dict[str, Any]:
    """Maintenance marks a machine up or down. Marking it down releases its claims."""
    if store.get("maintenance_lead", lead_id) is None:
        raise PermissionError("unknown maintenance lead")
    machine = get_machine(store, machine_id)
    if machine is None:
        raise KeyError("machine not found")
    machine["status"] = status
    store.put("machine", machine)
    released = release_machine(store, machine_id, now) if status == "down" else 0
    log_event(store, f"machine_{status}", lead_id, machine_id, None, None, now)
    return {"machine_id": machine_id, "status": status, "released": released}


def machine_slots(store: Store, machine_id: str) -> list[dict[str, Any]]:
    return sorted([s for s in store.list("slot") if s["machine_id"] == machine_id], key=lambda s: s["slot"])


# --- jobs, conflicts and the plant manager ---

def create_job(store: Store, line_id: str, slots_needed: int) -> dict[str, Any]:
    line = get_line(store, line_id)
    if line is None:
        raise KeyError("line not found")
    return store.put("job", {"line_id": line_id, "machine_type": line["machine_type"], "slots_needed": slots_needed,
                             "status": "pending", "machine_id": None, "slots": [], "attempts": 0,
                             "agent_id": f"agent-{line_id}"})


def get_job(store: Store, job_id: str) -> dict[str, Any] | None:
    return store.get("job", job_id)


def record_conflict(store: Store, job: dict[str, Any], summary: str, now: float) -> dict[str, Any]:
    conflict = store.put("conflict", {"job_id": job["id"], "line_id": job["line_id"], "summary": summary,
                                      "attempts": job["attempts"], "status": "open", "resolved_by": None,
                                      "resolution": None, "raised_at": now})
    store.put("notice", {"to": "plant_manager", "conflict_id": conflict["id"], "message": summary, "at": now})
    return conflict


def resolve_conflict(store: Store, conflict_id: str, manager_id: str, resolution: str) -> dict[str, Any]:
    if store.get("plant_manager", manager_id) is None:
        raise PermissionError("unknown plant manager")
    conflict = store.get("conflict", conflict_id)
    if conflict is None:
        raise KeyError("conflict not found")
    if conflict["status"] != "open":
        raise ValueError("conflict is already resolved")
    conflict.update({"status": "resolved", "resolved_by": manager_id, "resolution": resolution[:300]})
    return store.put("conflict", conflict)


def list_logs(store: Store, limit: int = 200) -> list[dict[str, Any]]:
    return sorted(store.list("log"), key=lambda e: e["at"])[-limit:]
