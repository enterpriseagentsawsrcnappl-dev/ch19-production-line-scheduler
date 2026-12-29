import asyncio

from app import mcp_server
from app.seed import seed
from app.store import MemoryStore
from app.tools import claim_slot


def test_mcp_server_exposes_three_read_only_tools():
    names = {t.name for t in asyncio.run(mcp_server.mcp.list_tools())}
    assert names == {"machine.slots", "conflict.list", "log.list"}


def test_mcp_log_list_shows_claims_with_agent_ids():
    store = MemoryStore()
    seed(store)
    mcp_server.bind_store(store)
    claim_slot(store, "CNC-1", 0, "agent-LINE-1", "J1", now=0.0, lease_seconds=60)
    out = str(asyncio.run(mcp_server.mcp.call_tool("log.list", {"limit": 5})))
    assert "agent-LINE-1" in out and "claim" in out
