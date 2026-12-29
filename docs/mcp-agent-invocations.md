# MCP and Tool Invocations (ch19)

This sequence shows how a line agent calls the slot tools with conditional writes, and how an MCP client reads slots, conflicts and logs through the FastMCP server. Agents do not message each other; they coordinate only through the slot table. The MCP server is read-only and exposes machine slots, open conflicts and the log.

```mermaid
sequenceDiagram
    participant Agent as Line agent (LineScheduler)
    participant Tools as app/tools.py
    participant Slots as Slot table (store)
    participant MCPClient as MCP client (stdio)
    participant MCP as app/mcp_server.py
    Agent->>Tools: claim_slot (put_if_absent or replace_if version)
    Tools->>Slots: conditional write, owner recorded
    Agent->>Tools: release_slot (owner only)
    Tools->>Slots: replace_if version
    MCPClient->>MCP: machine.slots (machine_id)
    MCP->>Tools: machine_slots
    MCPClient->>MCP: conflict.list
    MCP->>Tools: open conflicts
    MCPClient->>MCP: log.list (limit)
    MCP->>Tools: list_logs
```
