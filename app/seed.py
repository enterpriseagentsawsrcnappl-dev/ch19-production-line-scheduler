"""Demo data: synthetic production lines, machines and people. No real machines, PLCs or staff."""

from __future__ import annotations

from app.store import Store

LINES = [
    {"id": "LINE-1", "name": "Bracket line", "machine_type": "cnc"},
    {"id": "LINE-2", "name": "Housing line", "machine_type": "cnc"},
    {"id": "LINE-3", "name": "Stamping line", "machine_type": "press"},
]

MACHINES = [
    {"id": "CNC-1", "machine_type": "cnc", "status": "up"},
    {"id": "CNC-2", "machine_type": "cnc", "status": "up"},
    {"id": "PRESS-1", "machine_type": "press", "status": "up"},
]

PLANT_MANAGERS = [{"id": "PM-01", "name": "Test Plant Manager"}]
MAINTENANCE_LEADS = [{"id": "ML-01", "name": "Test Maintenance Lead"}]


def seed(store: Store) -> None:
    if store.list("machine"):
        return
    for line in LINES:
        store.put("line", line)
    for machine in MACHINES:
        store.put("machine", machine)
    for manager in PLANT_MANAGERS:
        store.put("plant_manager", manager)
    for lead in MAINTENANCE_LEADS:
        store.put("maintenance_lead", lead)
