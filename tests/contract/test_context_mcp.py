from __future__ import annotations

import pytest
from fastmcp import Client
from pydantic_ai import ModelRetry

from pa.core.results import ErrorCategory, PaError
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


async def test_a_failure_inside_a_read_tool_reaches_the_caller_as_its_typed_failure() -> None:
    """The tool runs behind the MCP protocol, which gives the client a plain tool error. Callers
    handle typed failures only (a stale context is tried again; anything else is recorded), so the
    toolset must give back the category the tool raised and never let an untyped error out."""

    def moved() -> None:
        raise PaError(ErrorCategory.STALE_REVISION, "the context moved")

    server = make_context_server({"sources": []}, None, ("current_context",), fence=moved)
    async with PinnedContextToolset(server, ("current_context",)) as toolset:
        with pytest.raises(PaError) as stale:
            await toolset.direct_call_tool("current_context", {})
    assert stale.value.category is ErrorCategory.STALE_REVISION


async def test_a_fault_inside_a_read_tool_is_bad_input_and_a_missing_input_keeps_its_category() -> (
    None
):
    def overflow(start: object, end: object) -> object:
        raise OverflowError("date value out of range")

    tools = ("calendar_busy", "schedule_candidates")
    server = make_context_server({"sources": []}, None, tools, calendar=overflow)  # type: ignore[arg-type]  # a lookup that fails
    window = {"start": "2026-11-02T09:00:00+01:00", "end": "2026-11-03T09:00:00+01:00"}
    async with PinnedContextToolset(server, tools) as toolset:
        with pytest.raises(PaError) as fault:
            await toolset.direct_call_tool("calendar_busy", window)
        with pytest.raises(PaError) as missing:
            await toolset.direct_call_tool("schedule_candidates", {})
    assert fault.value.category is ErrorCategory.INVALID_INPUT
    assert missing.value.category is ErrorCategory.SOURCE_UNAVAILABLE


BAD = {"start": "SECRET-owner-text", "end": "2026-11-03T09:00:00+01:00"}
GOOD = {"start": "2026-11-02T09:00:00+01:00", "end": "2026-11-03T09:00:00+01:00"}


def _busy_server(**kwargs: object) -> object:
    return make_context_server({"sources": []}, None, ("calendar_busy",), **kwargs)  # type: ignore[arg-type]


async def test_bad_window_arguments_go_back_to_the_model_as_a_fixed_repair_then_end_typed() -> None:
    server = _busy_server(calendar=lambda start, end: {"slots": []})
    async with PinnedContextToolset(server, ("calendar_busy",)) as toolset:  # type: ignore[arg-type]
        for _ in range(2):
            with pytest.raises(ModelRetry) as repair:
                await toolset.direct_call_tool("calendar_busy", BAD)
            # The repair is the tool's fixed text; the model's own argument is never echoed.
            assert "SECRET" not in str(repair.value)
            assert "window bounds must be RFC 3339" in str(repair.value)
        with pytest.raises(PaError) as third:
            await toolset.direct_call_tool("calendar_busy", BAD)
        assert third.value.category is ErrorCategory.INVALID_INPUT
        assert "SECRET" not in str(third.value)


async def test_a_z_before_an_offset_is_read_and_a_bound_without_one_is_repaired() -> None:
    """Measured on the local model: `...Z+01:00` (a Z before an offset) keeps its offset. A wall
    time with no offset is still refused (the calendar contract) and goes back as a repair."""
    seen: list[tuple[object, object]] = []
    server = _busy_server(calendar=lambda start, end: seen.append((start, end)) or {"slots": []})
    async with PinnedContextToolset(server, ("calendar_busy",)) as toolset:  # type: ignore[arg-type]
        await toolset.direct_call_tool(
            "calendar_busy", {"start": "2026-12-24T09:00Z+01:00", "end": "2026-12-24T18:00+01:00"}
        )
        with pytest.raises(ModelRetry):
            await toolset.direct_call_tool(
                "calendar_busy", {"start": "2026-12-24T09:00", "end": "2026-12-24T18:00"}
            )
    ((start, end),) = seen
    assert start.isoformat() == "2026-12-24T09:00:00+01:00"  # type: ignore[attr-defined]
    assert end.isoformat() == "2026-12-24T18:00:00+01:00"  # type: ignore[attr-defined]
    assert toolset.repairs == 1


async def test_a_repaired_call_can_succeed_and_the_call_cap_still_binds() -> None:
    server = _busy_server(calendar=lambda start, end: {"slots": []})
    async with PinnedContextToolset(server, ("calendar_busy",)) as toolset:  # type: ignore[arg-type]
        with pytest.raises(ModelRetry):
            await toolset.direct_call_tool("calendar_busy", BAD)
        await toolset.direct_call_tool("calendar_busy", GOOD)
        await toolset.direct_call_tool("calendar_busy", GOOD)
        await toolset.direct_call_tool("calendar_busy", GOOD)
        with pytest.raises(PaError) as cap:
            await toolset.direct_call_tool("calendar_busy", GOOD)
    assert cap.value.category is ErrorCategory.BUDGET_EXHAUSTED
    # The failed first attempt counted toward the cap of 4 but is not a read that returned.
    assert toolset.called_tools == ["calendar_busy"] * 3 and toolset.attempts == 4


async def test_a_failed_call_is_not_recorded_as_called() -> None:
    server = _busy_server(calendar=lambda start, end: {"slots": []})
    async with PinnedContextToolset(server, ("calendar_busy",)) as toolset:  # type: ignore[arg-type]
        with pytest.raises(ModelRetry):
            await toolset.direct_call_tool("calendar_busy", BAD)
        assert toolset.called_tools == []
        await toolset.direct_call_tool("calendar_busy", GOOD)
        assert toolset.called_tools == ["calendar_busy"]


async def test_scope_denial_and_a_missing_calendar_stay_terminal() -> None:
    server = _busy_server()  # no calendar projection
    async with PinnedContextToolset(server, ("calendar_busy",)) as toolset:  # type: ignore[arg-type]
        with pytest.raises(PaError) as scope:
            await toolset.direct_call_tool("calendar_busy", {**GOOD, "owner_id": "x"})
        with pytest.raises(PaError) as missing:
            await toolset.direct_call_tool("calendar_busy", GOOD)
    assert scope.value.category is ErrorCategory.PERMISSION_DENIED
    assert missing.value.category is ErrorCategory.SOURCE_UNAVAILABLE
