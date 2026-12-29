"""MCP server exposing the scheduler's read tools (Model Context Protocol, official Python SDK / FastMCP).

Run over stdio for an MCP client:  python -m app.mcp_server
Read-only: claims, releases, machine status and conflict resolution stay on the REST API with the caller's identity.
"""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from app import tools as sched_tools
from app.config import get_settings
from app.store import Store, build_store

mcp = FastMCP("production-scheduler")
_store: Store | None = None


def bind_store(store: Store) -> None:
    global _store
    _store = store


def _s() -> Store:
    global _store
    if _store is None:
        bind_store(build_store(get_settings().database_url))
    assert _store is not None
    return _store


@mcp.tool(name="machine.slots")
def machine_slots(machine_id: str) -> list[dict[str, Any]]:
    """Slot claims on a machine, with owner agent and lease expiry."""
    return sched_tools.machine_slots(_s(), machine_id)


@mcp.tool(name="conflict.list")
def conflict_list() -> list[dict[str, Any]]:
    """Conflicts raised to the plant manager."""
    return _s().list("conflict")


@mcp.tool(name="log.list")
def log_list(limit: int = 50) -> list[dict[str, Any]]:
    """Claim, release, takeover and rollback events, with the agent id of each."""
    return sched_tools.list_logs(_s(), limit)


if __name__ == "__main__":
    mcp.run()
