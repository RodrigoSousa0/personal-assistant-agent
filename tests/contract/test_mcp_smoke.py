"""G0 runtime check (plan D1.2): a real MCP list/call through the locked Pydantic AI and FastMCP.

The server is in-process and synthetic; it stands in for the first-party context server until
that module exists. A Python function labelled MCP would not count, so the call goes through
the protocol client.
"""

from __future__ import annotations

import pytest
from fastmcp import Client, FastMCP
from pydantic_ai import Agent, capture_run_messages
from pydantic_ai.mcp import MCPToolset
from pydantic_ai.messages import ToolCallPart, ToolReturnPart
from pydantic_ai.models.test import TestModel

pytestmark = pytest.mark.anyio


def synthetic_server() -> FastMCP:
    server = FastMCP("pa-smoke")

    @server.tool
    def fixture_event(event_id: str) -> dict[str, str]:
        """Return one synthetic source event by ID."""
        return {"event_id": event_id, "kind": "message", "text": "synthetic fixture"}

    return server


async def test_protocol_client_lists_and_calls_the_tool() -> None:
    async with Client(synthetic_server()) as client:
        tools = await client.list_tools()
        result = await client.call_tool("fixture_event", {"event_id": "evt-1"})
        protocol = client.protocol_version
    assert [tool.name for tool in tools] == ["fixture_event"]
    assert result.data == {"event_id": "evt-1", "kind": "message", "text": "synthetic fixture"}
    assert protocol  # negotiated version; record it rather than assume (plan 24.7)


async def test_agent_calls_mcp_tool_through_toolset() -> None:
    agent = Agent(TestModel(), toolsets=[MCPToolset(synthetic_server())])
    with capture_run_messages() as messages:
        await agent.run("Fetch the fixture event.")
    parts = [part for message in messages for part in message.parts]
    calls = [p for p in parts if isinstance(p, ToolCallPart)]
    returns = [p for p in parts if isinstance(p, ToolReturnPart)]
    assert [call.tool_name for call in calls] == ["fixture_event"]
    content = returns[0].content
    assert isinstance(content, dict)
    assert content.get("kind") == "message"
