"""HTTP API for the production line schedulers. Swagger UI at /docs, OpenAPI at /openapi.json.

Machine status changes need a maintenance lead (X-Maintenance-Lead-Id). Conflict resolution needs a plant
manager (X-Plant-Manager-Id). Both are checked against the seeded people; neither can be taken from a body.
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import mcp_server
from app import tools as sched_tools
from app.agent import LineScheduler
from app.config import Settings, get_settings
from app.llm import build_model
from app.seed import seed
from app.store import Store, build_store

app = FastAPI(
    title="Production Line Schedulers with Shared State (ch19)",
    version="0.1.0",
    description="One scheduler agent per production line claims machine slots with conditional writes, retries a "
                "failed claim with a new proposal, releases claims when a machine goes down, and escalates conflicts "
                "to the plant manager. PRD: PRD-CH19-PRODUCTION-LINE-SCHEDULER.",
)


class JobIn(BaseModel):
    line_id: str = Field(min_length=3, max_length=20, examples=["LINE-1"])
    slots_needed: int = Field(ge=1, le=48, examples=[3])


class JobOut(BaseModel):
    id: str
    line_id: str
    machine_type: str
    slots_needed: int
    status: str = Field(description="pending, scheduled or conflict")
    machine_id: str | None
    slots: list[int]
    attempts: int
    agent_id: str


class SlotOut(BaseModel):
    machine_id: str
    slot: int
    status: str
    owner: str
    job_id: str
    lease_expires_at: float


class MachineStatusIn(BaseModel):
    status: str = Field(pattern="^(up|down)$")


class MachineStatusOut(BaseModel):
    machine_id: str
    status: str
    released: int


class ConflictOut(BaseModel):
    id: str
    job_id: str
    line_id: str
    summary: str
    attempts: int
    status: str
    resolved_by: str | None
    resolution: str | None


class ResolveIn(BaseModel):
    resolution: str = Field(min_length=3, max_length=300, examples=["Run on LINE-2 after the shift change"])


class CycleOut(BaseModel):
    jobs_processed: int
    scheduled: int
    conflicts: int


class LogOut(BaseModel):
    event: str
    agent_id: str
    machine_id: str
    slot: int | None
    job_id: str | None
    reason: str | None
    at: float


class ErrorOut(BaseModel):
    code: str
    message: str


_state: dict[str, Any] = {}


def get_store() -> Store:
    return _state["store"]


def get_scheduler() -> LineScheduler:
    return _state["scheduler"]


def get_lead_id(request: Request) -> str:
    lead = request.headers.get("X-Maintenance-Lead-Id")
    if not lead:
        raise HTTPException(status_code=401, detail={"code": "unauthenticated", "message": "X-Maintenance-Lead-Id header is required"})
    if get_store().get("maintenance_lead", lead) is None:
        raise HTTPException(status_code=401, detail={"code": "unauthenticated", "message": "unknown maintenance lead"})
    return lead


def get_manager_id(request: Request) -> str:
    manager = request.headers.get("X-Plant-Manager-Id")
    if not manager:
        raise HTTPException(status_code=401, detail={"code": "unauthenticated", "message": "X-Plant-Manager-Id header is required"})
    if get_store().get("plant_manager", manager) is None:
        raise HTTPException(status_code=401, detail={"code": "unauthenticated", "message": "unknown plant manager"})
    return manager


@app.on_event("startup")
def startup() -> None:
    settings: Settings = get_settings()
    store = build_store(settings.database_url)
    seed(store)
    _state["store"] = store
    _state["scheduler"] = LineScheduler(store, build_model(settings), settings)
    mcp_server.bind_store(store)


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
    detail = exc.detail if isinstance(exc.detail, dict) else {"code": "error", "message": str(exc.detail)}
    return JSONResponse(status_code=exc.status_code, content=detail)


@app.get("/health/live", tags=["health"], summary="Liveness probe")
def live() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/health/ready", tags=["health"], summary="Readiness probe")
def ready() -> dict[str, Any]:
    settings = get_settings()
    return {"status": "ok", "model": settings.model_provider, "store": "postgres" if settings.database_url else "memory"}


@app.get("/v1/lines", tags=["lines"], summary="Production lines and their machine type")
def lines(store: Store = Depends(get_store)) -> list[dict[str, Any]]:
    return sorted(store.list("line"), key=lambda l: l["id"])


@app.get("/v1/machines", tags=["machines"], summary="Machines and their status")
def machines(store: Store = Depends(get_store)) -> list[dict[str, Any]]:
    return sorted(store.list("machine"), key=lambda m: m["id"])


@app.post("/v1/jobs", response_model=JobOut, status_code=201, tags=["jobs"],
          summary="Submit a job to a line's scheduler agent (scheduled in the next cycle)",
          responses={404: {"model": ErrorOut}, 422: {"model": ErrorOut}})
def submit(body: JobIn) -> JobOut:
    try:
        return JobOut(**get_scheduler().submit(body.line_id, body.slots_needed))
    except KeyError:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "line not found"})
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"code": "invalid_job", "message": str(exc)})


@app.get("/v1/jobs", response_model=list[JobOut], tags=["jobs"], summary="All jobs")
def jobs(store: Store = Depends(get_store)) -> list[JobOut]:
    return [JobOut(**j) for j in sorted(store.list("job"), key=lambda j: j["id"])]


@app.get("/v1/jobs/{job_id}", response_model=JobOut, tags=["jobs"], summary="One job and its slots",
         responses={404: {"model": ErrorOut}})
def job(job_id: str, store: Store = Depends(get_store)) -> JobOut:
    found = sched_tools.get_job(store, job_id)
    if found is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "job not found"})
    return JobOut(**found)


@app.post("/v1/cycles/run", response_model=CycleOut, tags=["jobs"],
          summary="Run one scheduling cycle: every line agent works its pending jobs, in parallel")
def cycle() -> CycleOut:
    return CycleOut(**get_scheduler().run_cycle())


@app.get("/v1/machines/{machine_id}/slots", response_model=list[SlotOut], tags=["machines"],
         summary="Slot claims on a machine", responses={404: {"model": ErrorOut}})
def slots(machine_id: str, store: Store = Depends(get_store)) -> list[SlotOut]:
    if store.get("machine", machine_id) is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "machine not found"})
    return [SlotOut(**{k: s[k] for k in SlotOut.model_fields}) for s in sched_tools.machine_slots(store, machine_id)]


@app.post("/v1/machines/{machine_id}/status", response_model=MachineStatusOut, tags=["machines"],
          summary="Mark a machine up or down; going down releases its claims",
          responses={401: {"model": ErrorOut}, 404: {"model": ErrorOut}})
def machine_status(machine_id: str, body: MachineStatusIn, lead_id: str = Depends(get_lead_id)) -> MachineStatusOut:
    try:
        return MachineStatusOut(**sched_tools.set_machine_status(get_store(), machine_id, body.status, lead_id, time.time()))
    except KeyError:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "machine not found"})


@app.get("/v1/conflicts", response_model=list[ConflictOut], tags=["conflicts"], summary="Conflicts raised to the plant manager")
def conflicts(store: Store = Depends(get_store)) -> list[ConflictOut]:
    return [ConflictOut(**c) for c in sorted(store.list("conflict"), key=lambda c: c["raised_at"])]


@app.post("/v1/conflicts/{conflict_id}/resolve", response_model=ConflictOut, tags=["conflicts"],
          summary="Plant manager resolves a conflict",
          responses={401: {"model": ErrorOut}, 404: {"model": ErrorOut}, 409: {"model": ErrorOut}})
def resolve(conflict_id: str, body: ResolveIn, manager_id: str = Depends(get_manager_id)) -> ConflictOut:
    try:
        return ConflictOut(**sched_tools.resolve_conflict(get_store(), conflict_id, manager_id, body.resolution))
    except KeyError:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "conflict not found"})
    except ValueError as exc:
        raise HTTPException(status_code=409, detail={"code": "already_resolved", "message": str(exc)})


@app.get("/v1/logs", response_model=list[LogOut], tags=["audit"], summary="Claim, release and takeover log, with agent ids")
def logs(limit: int = Query(100, ge=1, le=1000), store: Store = Depends(get_store)) -> list[LogOut]:
    return [LogOut(**{k: e[k] for k in LogOut.model_fields}) for e in sched_tools.list_logs(store, limit)]
