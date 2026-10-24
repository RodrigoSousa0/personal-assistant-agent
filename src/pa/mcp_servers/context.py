"""First-party read tools bound to one trusted snapshot, never model-selected owners or URLs."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastmcp import FastMCP
from fastmcp.client.transports.memory import FastMCPTransport
from pydantic_ai.mcp import MCPToolset

from pa.core.canonical import canonical_json
from pa.core.models import ScheduleRepairResult
from pa.core.results import ErrorCategory, PaError

SERVER_NAME = "pa-context-v1"
DESCRIPTIONS = {
    "current_context": "Read the pinned context snapshot. No external effects.",
    "schedule_candidates": "Read the code-validated schedule candidate. No Calendar write.",
}


def make_context_server(
    payload: dict[str, Any],
    repair: ScheduleRepairResult | None,
    allowed: tuple[str, ...],
    fence: Callable[[], None] = lambda: None,
) -> FastMCP:
    encoded = canonical_json(payload).decode("utf-8")
    if len(encoded.encode("utf-8")) > 3072:
        raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "specialist context exceeds read bound")
    server = FastMCP(SERVER_NAME)
    if "current_context" in allowed:

        @server.tool(description=DESCRIPTIONS["current_context"])
        async def current_context() -> str:
            fence()
            return encoded

    if "schedule_candidates" in allowed:

        @server.tool(description=DESCRIPTIONS["schedule_candidates"])
        async def schedule_candidates() -> str:
            fence()
            if repair is None:
                raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "schedule inputs are missing")
            return canonical_json(repair).decode("utf-8")

    return server


def _descriptor(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "title": name.replace("_", " ").title(),
        "description": DESCRIPTIONS[name],
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}},
        "execution": None,
        "outputSchema": {
            "properties": {"result": {"type": "string"}},
            "required": ["result"],
            "type": "object",
            "x-fastmcp-wrap-result": True,
        },
        "icons": None,
        "annotations": None,
        "_meta": {"fastmcp": {"tags": []}},
    }


class PinnedContextToolset(MCPToolset):
    """Static descriptors and in-process transport are checked before discovery and each call."""

    def __init__(self, server: FastMCP, allowed: tuple[str, ...]) -> None:
        if (
            not allowed
            or len(set(allowed)) != len(allowed)
            or not set(allowed) <= DESCRIPTIONS.keys()
        ):
            raise PaError(ErrorCategory.INVALID_INPUT, "invalid specialist read-tool scope")
        super().__init__(
            server,
            id=SERVER_NAME,
            max_retries=0,
            tool_error_behavior="error",
            prefer_tasks=False,
            cache_tools=False,
            include_instructions=False,
            include_return_schema=False,
            init_timeout=5,
            read_timeout=5,
        )
        self._bound_server = server
        self._allowed = tuple(sorted(allowed))
        self.discovered_tools: tuple[str, ...] = ()
        self.called_tools: list[str] = []

    @property
    def protocol_version(self) -> str:
        return str(self.client.protocol_version)

    def _transport_pin(self) -> None:
        transport = self.client.transport
        if (
            not isinstance(transport, FastMCPTransport)
            or transport.server is not self._bound_server
            or self._bound_server.name != SERVER_NAME
        ):
            raise PaError(ErrorCategory.PERMISSION_DENIED, "first-party MCP transport changed")

    async def list_tools(self) -> list[Any]:
        self._transport_pin()
        tools = await super().list_tools()
        actual = sorted(
            (t.model_dump(mode="json", by_alias=True, exclude_none=False) for t in tools),
            key=lambda t: t["name"],
        )
        if actual != [_descriptor(name) for name in self._allowed]:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "first-party MCP descriptor changed")
        self.discovered_tools = self._allowed
        return tools

    async def direct_call_tool(self, name: str, args: dict[str, Any], **kwargs: Any) -> Any:
        await self.list_tools()
        if name not in self._allowed or args:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "specialist tool scope denied")
        if len(self.called_tools) >= 4:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "specialist tool-call cap reached")
        self.called_tools.append(name)
        return await super().direct_call_tool(name, args, **kwargs)
