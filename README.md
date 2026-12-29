# Production Line Schedulers with Shared State (ch19)

Three production lines, each with a scheduler agent, share the same machines. The agents coordinate only through a
shared slot table. Every claim is a conditional write, so two agents cannot book the same machine slot even when
they act at the same time. A failed claim is rolled back and retried with a new proposal. A machine marked down
releases its claims. A conflict that cannot be resolved goes to the plant manager. All machines and jobs are synthetic.

This is a teaching exercise for chapter 19. The code runs locally with no AWS credentials. It does not control any
machine or PLC. It is not production code.

## Architecture and flow diagrams

Short forms. Full diagrams with notes are in [docs/architecture.md](docs/architecture.md), [docs/request-flow.md](docs/request-flow.md), [docs/agentic-flow.md](docs/agentic-flow.md) and [docs/mcp-agent-invocations.md](docs/mcp-agent-invocations.md).

Components:

```mermaid
flowchart LR
    Lines["Line agents (threads)"] --> Sched["app/agent.py LineScheduler"]
    Sched --> Tools["app/tools.py slot claims"]
    Tools --> Store["app/store.py slot table (DynamoDB stand-in)"]
```

Request flow:

```mermaid
sequenceDiagram
    participant Client as Operator client
    participant API as app/main.py
    participant Sched as LineScheduler
    Client->>API: POST /v1/cycles/run
    API->>Sched: run_cycle
    Sched-->>API: jobs processed, scheduled, conflicts
    API-->>Client: 200 CycleOut
```

Agentic flow:

```mermaid
stateDiagram-v2
    [*] --> Propose
    Propose --> Claim: window found
    Propose --> Conflict: no capacity
    Claim --> Propose: slot lost, retry
    Claim --> Scheduled: all slots claimed
    Claim --> Conflict: attempts used up
    Scheduled --> [*]
    Conflict --> [*]
```

MCP and tool invocations:

```mermaid
sequenceDiagram
    participant Agent as Line agent
    participant MCP as app/mcp_server.py (FastMCP)
    participant Tools as app/tools.py
    Agent->>Tools: claim_slot, release_slot
    MCP->>Tools: machine.slots, conflict.list, log.list
```

## Architecture

```
LINE-1 agent ─┐                          shared slot table (DynamoDB stand-in)
LINE-2 agent ─┼── run_cycle (threads) ──► "slot" records keyed machine:slot
LINE-3 agent ─┘                          claim:   put_if_absent, or replace_if(version) when released or lease expired
                                         release: replace_if(version), owner only
                                         every claim, release, takeover and rollback -> "log" (with agent id)

per job (LangGraph):  propose ──► claim ──► done (scheduled)
                         ▲          │ a slot was lost: roll back this attempt's slots, retry from start+1
                         └──────────┘ attempts used up, or no capacity ──► conflict ──► plant manager (notice)
```

| File | Role |
|------|------|
| `app/agent.py` | `LineScheduler`: the per-job LangGraph (propose, claim, conflict) and `run_cycle` with one thread per line |
| `app/tools.py` | Conditional claims, releases, machine down/up, jobs, conflicts, resolution, logs |
| `app/store.py` | Store with two atomic conditional writes: `put_if_absent` and `replace_if` (lock in memory, one SQL statement in PostgreSQL) |
| `app/llm.py` | Conflict summary: deterministic `OfflineModel`; Bedrock adapter (not exercised). Slot choice is never delegated to the model |
| `app/mcp_server.py` | FastMCP server: slots, conflicts and logs (read-only) |
| `app/main.py` | REST API with Swagger at `/docs` and OpenAPI at `/openapi.json` |
| `app/seed.py`, `app/config.py` | Synthetic lines (LINE-1, LINE-2 cnc; LINE-3 press), machines, people; settings (`SCHED_` prefix) |

Key rules:

- A slot is held until its lease expires. A crashed agent therefore holds a slot for at most `SCHED_LEASE_SECONDS`.
- Only the owning agent can release a slot. Going down releases all of a machine's claimed slots, and only that machine's.
- A down machine is never proposed or claimed.
- A job's slots are claimed one by one. If one is lost, the slots already taken in that attempt are released before the retry.
- Retries are bounded by `SCHED_MAX_ATTEMPTS`; after that the job becomes a conflict. No-capacity jobs become conflicts at once.
- Machine status needs a known maintenance lead (`X-Maintenance-Lead-Id`). Conflict resolution needs a known plant manager (`X-Plant-Manager-Id`).
- Logs carry the agent id, machine, slot, job and reason. They carry no personal data.
- LangGraph is used because the workflow is per job, with retry and escalation.

## Endpoints

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `/health/live`, `/health/ready` | none | Probes |
| GET | `/v1/lines`, `/v1/machines` | none | Lines and machines (status) |
| POST | `/v1/jobs` | none | Submit a job to a line's agent (201, status pending) |
| GET | `/v1/jobs`, `/v1/jobs/{id}` | none | Jobs, with machine, slots and attempts |
| POST | `/v1/cycles/run` | none | One cycle: every line agent works its pending jobs, in parallel |
| GET | `/v1/machines/{id}/slots` | none | Slot claims on a machine, with owner and lease expiry |
| POST | `/v1/machines/{id}/status` | `X-Maintenance-Lead-Id` | `{"status": "up" or "down"}`; going down releases claims |
| GET | `/v1/conflicts` | none | Conflicts raised to the plant manager |
| POST | `/v1/conflicts/{id}/resolve` | `X-Plant-Manager-Id` | Resolve a conflict (409 if already resolved) |
| GET | `/v1/logs?limit=` | none | Claim, release, takeover, rollback and machine events, with agent ids |

Errors use `{"code", "message"}`. Interactive docs: http://localhost:19019/docs.

## MCP tools

Run over stdio with `python -m app.mcp_server`.

| Tool | Arguments | Returns |
|------|-----------|---------|
| `machine.slots` | `machine_id` | Slot claims |
| `conflict.list` | none | Conflicts |
| `log.list` | `limit` | Recent log events |

## Run with Docker Compose

```
docker compose up --build
curl -X POST -H "Content-Type: application/json" -d '{"line_id":"LINE-1","slots_needed":3}' http://localhost:19019/v1/jobs
curl -X POST http://localhost:19019/v1/cycles/run
curl -X POST -H "X-Maintenance-Lead-Id: ML-01" -H "Content-Type: application/json" \
     -d '{"status":"down"}' http://localhost:19019/v1/machines/CNC-1/status
docker compose down
```

Ports: API `19019`, PostgreSQL `25019`. Synthetic people: maintenance lead `ML-01`, plant manager `PM-01`.

### Verified results (Docker Compose, this machine)

- `GET /health/live` returned `{"status":"ok"}`.
- A LINE-1 job for 3 slots was submitted, then one cycle ran: `{"jobs_processed":1,"scheduled":1,"conflicts":0}`. The job ended `scheduled` on CNC-1 in slots 0, 1 and 2.
- `POST /v1/machines/CNC-1/status` without a lead header returned HTTP 401.
- The same call as `ML-01` with `down` returned `released: 3`, freeing the job's three slots.
- `GET /v1/logs?limit=3` after a second LINE-3 job (2 slots) returned the claims, each with `agent-LINE-3` and machine `PRESS-1` (slots 0 and 1).

## Tests

```
python -m pytest -q tests/unit --cov=app --cov-report=term
```

Measured: **32 passed**, line coverage **92%** of `app/`. The uncovered lines are the Bedrock adapter and the
PostgresStore (exercised by the Compose check above).

Acceptance criteria as tests:

- `test_zero_double_bookings_in_a_10000_claim_concurrency_test`: 10,000 claims from 16 threads over 48 slots. Each slot has one winner.
- `test_an_unresolved_conflict_reaches_the_plant_manager_within_one_cycle`: a conflict and a plant-manager notice in the same cycle.
- `test_lease_expiry_lets_another_agent_take_over_a_crashed_agents_slot`
- `test_machine_down_releases_its_slots_within_five_seconds`: the release is synchronous; the test checks the result, not elapsed time.

Other tests cover: a failed claim retried with a new proposal, a partial claim rolled back, bounded retries, a down
machine not used, concurrent line agents never double-booking across a cycle, every claim and release logged with
its agent id, known-only maintenance leads and plant managers, and the atomicity of `put_if_absent` under 500 threads.

## Not exercised

- **Amazon DynamoDB** conditional writes: the same logic runs on the Store's `put_if_absent` and `replace_if`. The PostgreSQL version is one SQL statement but was not run under load.
- **Amazon ElastiCache for Redis** (short locks): not used; the lease lives in the slot record.
- **Amazon EventBridge** (machine events): machine status is set through the REST API.
- **AWS Step Functions** (conflict resolution): the per-job workflow is a LangGraph graph in process.
- **AWS Lambda** agents: the line agents are threads in one process.
- **Amazon Bedrock** scheduler reasoning (`BedrockModel`, `SCHED_MODEL_PROVIDER=bedrock`): not called by any test.
- **The 10,000-claim test is in-process** on a `MemoryStore`. It does not run against PostgreSQL or DynamoDB, and it does not test across processes.
- **Lock expiry in real time**: tested with a fixed clock, not with waiting.
- Control of real PLCs or machines and safety interlocks are out of scope.
- Production readiness is not claimed from local tests.
