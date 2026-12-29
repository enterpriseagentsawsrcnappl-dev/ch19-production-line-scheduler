# Agentic Flow: Per-Job Scheduling States (ch19)

This state diagram is the per-job LangGraph workflow in `LineScheduler`, with its propose, claim and conflict nodes. A lost slot rolls back this attempt's claims and retries from a later start, and the job ends as scheduled or as a conflict for the plant manager. The model is called only on the conflict path, to write the summary, and never chooses a slot.

```mermaid
stateDiagram-v2
    [*] --> Propose
    Propose --> Claim: window found on an up machine
    Propose --> Conflict: no capacity in the horizon
    Claim --> Scheduled: all slots claimed
    Claim --> Propose: slot lost, rollback, retry from start plus 1
    Claim --> Conflict: slot lost and attempts used up
    Conflict --> ConflictOpen: summary recorded, notice to plant manager
    Scheduled --> [*]
    ConflictOpen --> [*]
```
