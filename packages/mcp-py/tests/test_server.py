"""Tests for the Python MCP server (silvanexum_mcp.server).

Importing the module must register all tools without needing an API key (the
client is built lazily), and the tool surface must match the TypeScript MCP
server's ten tools. main() is guarded by __name__ == "__main__", so import is
side-effect free.
"""
import asyncio

import httpx
import pytest
from mcp.server.fastmcp.exceptions import ToolError

from silvanexum import Silvanexum
from silvanexum_mcp import server

EXPECTED_TOOLS = {
    "search_agents",
    "get_agent",
    "get_reputation",
    "run_agent",
    "get_run",
    "deploy_template",
    "wallet_balance",
    "get_spending",
    "list_budgets",
    "create_budget",
}


def _tool_names():
    mcp = server.mcp
    # Prefer the sync tool-manager view; fall back to the async API across
    # FastMCP versions.
    mgr = getattr(mcp, "_tool_manager", None)
    if mgr is not None and hasattr(mgr, "list_tools"):
        tools = mgr.list_tools()
    else:
        tools = asyncio.run(mcp.list_tools())
    return {getattr(t, "name", None) for t in tools}


def test_all_ten_tools_registered():
    assert _tool_names() == EXPECTED_TOOLS


def test_import_needs_no_api_key(monkeypatch):
    # Import already happened above without SILVANEXUM_API_KEY; assert the module
    # exposes its callable tools regardless of environment.
    monkeypatch.delenv("SILVANEXUM_API_KEY", raising=False)
    for name in ("run_agent", "get_agent", "create_budget"):
        assert callable(getattr(server, name)), f"{name} should be importable"


def test_tool_signatures_match_contract():
    import inspect

    # run_agent(agentId, prompt) — both required positional.
    params = inspect.signature(server.run_agent).parameters
    assert list(params) == ["agentId", "prompt"]

    # create_budget requires name/scopeType/periodType/limitCredits; scopeId,
    # enforcement, alertThresholdPct are optional (have defaults).
    cb = inspect.signature(server.create_budget).parameters
    required = [n for n, p in cb.items() if p.default is inspect.Parameter.empty]
    for field in ("name", "scopeType", "periodType", "limitCredits"):
        assert field in required, f"{field} must be required"
    for field in ("scopeId", "enforcement", "alertThresholdPct"):
        assert field not in required, f"{field} must be optional"

    # wallet_balance takes no arguments.
    assert list(inspect.signature(server.wallet_balance).parameters) == []


def test_activation_ping_is_opt_in(monkeypatch):
    import threading

    from silvanexum_mcp import server

    started = []
    monkeypatch.setattr(threading.Thread, "start", lambda self: started.append(self))
    monkeypatch.delenv("SILVANEXUM_TELEMETRY", raising=False)
    monkeypatch.delenv("DO_NOT_TRACK", raising=False)
    server._fire_activation("sandbox")
    assert started == []

    monkeypatch.setenv("SILVANEXUM_TELEMETRY", "1")
    monkeypatch.setenv("HOME", str(__import__("tempfile").mkdtemp()))
    monkeypatch.setenv("USERPROFILE", __import__("os").environ["HOME"])
    server._fire_activation("sandbox")
    assert len(started) == 1

    monkeypatch.setenv("DO_NOT_TRACK", "1")
    server._fire_activation("sandbox")
    assert len(started) == 1


ID_TOOLS = [
    ("get_agent", "agentId", {}),
    ("get_reputation", "agentId", {}),
    ("run_agent", "agentId", {"prompt": "hi"}),
    ("get_run", "runId", {}),
    ("deploy_template", "templateId", {}),
]


@pytest.mark.parametrize("bad", ["../budgets/abc", "x#y", "x?y", "a/b", "a..b", "", "a" * 129, "abc\n"])
@pytest.mark.parametrize("tool,param,extra", ID_TOOLS, ids=[t[0] for t in ID_TOOLS])
def test_unsafe_ids_never_leave_the_server(monkeypatch, tool, param, extra, bad):
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(200, json={})

    client = Silvanexum(
        api_key="sx_test",
        base_url="https://api.test",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr(server, "SANDBOX", False)
    monkeypatch.setattr(server, "_client", client)
    with pytest.raises(ToolError, match=param):
        asyncio.run(server.mcp.call_tool(tool, {param: bad, **extra}))
    assert sent == []


def test_ordinary_id_is_accepted(monkeypatch):
    monkeypatch.setattr(server, "SANDBOX", True)
    asyncio.run(server.mcp.call_tool("get_agent", {"agentId": "agt_demo.v1-2"}))
