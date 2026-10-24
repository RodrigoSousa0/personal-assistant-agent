from __future__ import annotations

import pytest
from fastmcp import Client

from pa.core.results import PaError
from pa.mcp_servers.context import PinnedContextToolset, make_context_server

pytestmark = pytest.mark.anyio


async def test_context_protocol_is_real_parameterless_and_owner_bound() -> None:
    server = make_context_server(
        {"sources": [{"id": "evt_fixture", "text": "synthetic"}]}, None, ("current_context",)
    )
    async with Client(server) as client:
        descriptors = await client.list_tools()
        result = await client.call_tool("current_context", {})
        assert client.protocol_version
        assert descriptors[0].input_schema["properties"] == {}
        assert "evt_fixture" in str(result.data)
    toolset = PinnedContextToolset(server, ("current_context",))
    async with toolset:
        assert [t.name for t in await toolset.list_tools()] == ["current_context"]
        assert toolset.protocol_version


async def test_changed_descriptor_is_denied_instead_of_becoming_a_capability() -> None:
    server = make_context_server({"sources": []}, None, ("current_context",))

    @server.tool
    def arbitrary_url(url: str) -> str:
        return url

    with pytest.raises(PaError, match="descriptor"):
        async with PinnedContextToolset(server, ("current_context",)) as toolset:
            await toolset.list_tools()


async def test_owner_or_url_arguments_cannot_expand_the_bound_read() -> None:
    server = make_context_server({"sources": []}, None, ("current_context",))
    async with PinnedContextToolset(server, ("current_context",)) as toolset:
        with pytest.raises(PaError, match="scope"):
            await toolset.direct_call_tool("current_context", {"owner_id": "owner_other"})
        with pytest.raises(PaError, match="scope"):
            await toolset.direct_call_tool("arbitrary_http", {"url": "https://example.invalid/"})
        assert not toolset.called_tools
