# Request Flow: Submit a Job and Run a Cycle (ch19)

This sequence follows a job from `POST /v1/jobs` through a scheduling cycle, where the line's agent proposes a window, claims each slot with a conditional write, and rolls back and retries if a slot was lost. A job with no capacity or exhausted attempts becomes a conflict with a notice to the plant manager. The response returns the job with its claimed slots or its conflict status.

```mermaid
sequenceDiagram
    participant Client as Operator client
    participant API as app/main.py
    participant Sched as LineScheduler
    participant Tools as app/tools.py
    participant Slots as Slot table (store)
    Client->>API: POST /v1/jobs (line_id, slots_needed)
    API->>Tools: create_job (status pending)
    API-->>Client: 201 JobOut
    Client->>API: POST /v1/cycles/run
    API->>Sched: run_cycle (one thread per line)
    Sched->>Sched: propose a free window (reads only)
    Sched->>Tools: claim_slot for each slot (conditional write)
    alt a slot was lost
        Sched->>Tools: release_slot for slots taken this attempt
        Sched->>Sched: retry from start plus 1, or conflict when attempts are used up
    else all slots claimed
        Tools->>Slots: mark job scheduled with slots
    end
    Sched->>Tools: record_conflict when no capacity or attempts used up
    API-->>Client: 200 CycleOut (jobs processed, scheduled, conflicts)
```
