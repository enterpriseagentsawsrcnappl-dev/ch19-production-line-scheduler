# Architecture: Production Line Scheduler (ch19)

This diagram shows the line agents, the shared slot table, the per-job LangGraph workflow, and the routes and audit log around them. The slot table is a DynamoDB stand-in in the store, and the line agents are threads in one process rather than Lambda functions. Agents coordinate only through conditional writes on that table, and the model only writes conflict summaries.

```mermaid
flowchart LR
    Lines["Line agents LINE-1, LINE-2, LINE-3 (threads)"] --> Cycle["app/agent.py LineScheduler run_cycle"]
    Cycle --> Graph["Per-job LangGraph (propose, claim, conflict)"]
    Graph --> Tools["app/tools.py claim_slot, release_slot, record_conflict"]
    Graph --> Model["app/llm.py SchedulerModel (conflict summary only)"]
    Tools --> Slots["Slot table (DynamoDB stand-in in app/store.py)"]
    Tools --> Logs["log records with agent ids"]
    Lead["Maintenance lead (X-Lead-Id)"] --> API["app/main.py FastAPI routes"]
    Manager["Plant manager (X-Manager-Id)"] --> API
    API --> Tools
    API --> Cycle
    MCP["app/mcp_server.py FastMCP tools (read-only)"] --> Tools
```
