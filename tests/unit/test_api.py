import pytest
from fastapi.testclient import TestClient

from app import main
from app.agent import LineScheduler
from app.config import Settings
from app.llm import OfflineModel
from app.seed import seed
from app.store import MemoryStore
from app.tools import claim_slot

LEAD = {"X-Maintenance-Lead-Id": "ML-01"}
PM = {"X-Plant-Manager-Id": "PM-01"}


@pytest.fixture
def client():
    store = MemoryStore()
    seed(store)
    settings = Settings()
    main._state.update(store=store, scheduler=LineScheduler(store, OfflineModel(), settings))
    return TestClient(main.app)


def test_health_lines_and_machines(client):
    assert client.get("/health/live").json() == {"status": "ok"}
    assert len(client.get("/v1/lines").json()) == 3
    assert {m["id"] for m in client.get("/v1/machines").json()} == {"CNC-1", "CNC-2", "PRESS-1"}


def test_submit_then_cycle_schedules_the_job(client):
    job = client.post("/v1/jobs", json={"line_id": "LINE-1", "slots_needed": 2}).json()
    assert job["status"] == "pending" and job["agent_id"] == "agent-LINE-1"
    assert client.post("/v1/cycles/run").json()["scheduled"] == 1
    done = client.get(f"/v1/jobs/{job['id']}").json()
    assert done["status"] == "scheduled" and done["slots"] == [0, 1]


def test_submit_validates_the_body(client):
    assert client.post("/v1/jobs", json={"line_id": "LINE-1", "slots_needed": 0}).status_code == 422
    assert client.post("/v1/jobs", json={"line_id": "LINE-9", "slots_needed": 1}).status_code == 404


def test_machine_status_needs_a_known_maintenance_lead(client):
    assert client.post("/v1/machines/CNC-1/status", json={"status": "down"}).status_code == 401
    assert client.post("/v1/machines/CNC-1/status", json={"status": "down"},
                       headers={"X-Maintenance-Lead-Id": "ML-99"}).status_code == 401
    assert client.post("/v1/machines/CNC-1/status", json={"status": "broken"}, headers=LEAD).status_code == 422


def test_machine_down_releases_claims_and_the_slots_endpoint_shows_it(client):
    client.post("/v1/jobs", json={"line_id": "LINE-1", "slots_needed": 2})
    client.post("/v1/cycles/run")
    slots = client.get("/v1/machines/CNC-1/slots").json()
    machine = "CNC-1" if slots else "CNC-2"
    r = client.post(f"/v1/machines/{machine}/status", json={"status": "down"}, headers=LEAD).json()
    assert r["released"] == len(slots)
    assert all(s["status"] == "released" for s in client.get(f"/v1/machines/{machine}/slots").json())


def test_unknown_machine_is_404(client):
    assert client.get("/v1/machines/NOPE/slots").status_code == 404
    assert client.post("/v1/machines/NOPE/status", json={"status": "up"}, headers=LEAD).status_code == 404


def test_conflict_is_raised_and_only_a_plant_manager_can_resolve(client):
    store = main._state["store"]
    for machine in ("CNC-1", "CNC-2"):
        for slot in range(48):
            claim_slot(store, machine, slot, "agent-other", "BLOCK", now=0.0, lease_seconds=10**12)
    client.post("/v1/jobs", json={"line_id": "LINE-2", "slots_needed": 1})
    client.post("/v1/cycles/run")
    conflicts = client.get("/v1/conflicts").json()
    assert len(conflicts) == 1 and conflicts[0]["status"] == "open"
    cid = conflicts[0]["id"]
    assert client.post(f"/v1/conflicts/{cid}/resolve", json={"resolution": "move to next week"}).status_code == 401
    done = client.post(f"/v1/conflicts/{cid}/resolve", json={"resolution": "move to next week"}, headers=PM).json()
    assert done["status"] == "resolved" and done["resolved_by"] == "PM-01"
    assert client.post(f"/v1/conflicts/{cid}/resolve", json={"resolution": "again"}, headers=PM).status_code == 409


def test_logs_endpoint_shows_agent_ids(client):
    client.post("/v1/jobs", json={"line_id": "LINE-3", "slots_needed": 1})
    client.post("/v1/cycles/run")
    logs = client.get("/v1/logs", params={"limit": 10}).json()
    assert logs and all(e["agent_id"] for e in logs)


def test_openapi_documents_every_route(client):
    spec = client.get("/openapi.json").json()
    for path in ("/v1/jobs", "/v1/cycles/run", "/v1/machines/{machine_id}/status", "/v1/conflicts/{conflict_id}/resolve",
                 "/v1/logs", "/v1/machines/{machine_id}/slots"):
        assert path in spec["paths"]
        assert "summary" in next(iter(spec["paths"][path].values()))
