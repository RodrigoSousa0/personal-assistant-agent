"""D3.15 acceptance 5: the specialist's `calendar_busy` tool is typed, title-free and bounded.

Synthetic data only. The tool is a first-party in-process MCP tool on the pinned context server:
its descriptor is pinned like the existing reads, the owner is bound by code (never an argument),
and the only inputs are the two window bounds.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from pydantic_ai import Agent

from pa.connectors.calendar import CalendarEvent, render_body
from pa.connectors.fake_calendar import timed
from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import PaError
from pa.db.store import Store, open_store
from pa.mcp_servers.context import PinnedContextToolset, make_context_server
from pa.memory.calendar_projection import CalendarProjection

pytestmark = pytest.mark.anyio

OWNER = OwnerId("owner_tool")
OTHER = OwnerId("owner_tool_other")
CONN = ConnectionId("conn_tool")
T0 = datetime(2026, 10, 26, 9, tzinfo=UTC)
CTX = issue_trusted_context(OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
PRIVATE_TITLE = "PRIVATE_TITLE_TOOL"
WINDOW = {"start": "2026-12-01T00:00:00+00:00", "end": "2026-12-02T00:00:00+00:00"}
TOOLS = ("calendar_busy",)


def put(store: Store, provider_id: str, start: str, end: str, status: str = "confirmed") -> None:
    text = render_body(
        CalendarEvent(
            id="x",
            etag="e",
            status=status,
            summary=PRIVATE_TITLE,
            description=PRIVATE_TITLE,
            start=timed(start),
            end=timed(end),
        )
    )
    store.events.record_source_event(
        CTX,
        SourceEvent(
            event_id=EventId(f"evt_{provider_id}"),
            owner_id=OWNER,
            connection_id=CONN,
            connection_generation=1,
            provider_id=provider_id,
            revision="1",
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=EventKind.CALENDAR_CHANGE,
            provider_principal="principal_tool",
            resource_id="cal_main",
            occurrence_key=f"cal_main|{provider_id}|",
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                at=T0,
            ),
            observed_at=T0,
            content_hash=content_hash(text),
        ),
        text,
    )
    store.jobs.materialize_jobs(CTX, T0 + timedelta(hours=1))


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with open_store(tmp_path / "tool.db") as opened:
        opened.connections.register_connection(
            CTX,
            Connection(
                connection_id=CONN,
                owner_id=OWNER,
                provider="google_calendar",
                provider_principal="principal_tool",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
        put(opened, "e1", "2026-12-01T10:00:00+01:00", "2026-12-01T11:00:00+01:00")
        put(opened, "e2", "2026-12-01T10:30:00+01:00", "2026-12-01T12:00:00+01:00")
        put(opened, "e3", "2026-12-01T15:00:00+01:00", "2026-12-01T16:00:00+01:00", "tentative")
        yield opened


def server_for(store: Store, owner: OwnerId = OWNER) -> Any:
    projection = CalendarProjection(store.db)
    ctx = issue_trusted_context(owner, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    return make_context_server(
        {"sources": []},
        None,
        TOOLS,
        calendar=lambda start, end: projection.busy(ctx, start, end),
    )


async def call(server: Any, arguments: dict[str, Any]) -> dict[str, Any]:
    async with Client(server) as client:
        result = await client.call_tool("calendar_busy", arguments)
    return json.loads(result.data)


async def test_the_tool_returns_typed_merged_slots_without_titles(store: Store) -> None:
    report = await call(server_for(store), WINDOW)

    assert report["slots"] == [
        {
            "start": "2026-12-01T09:00:00.000000Z",
            "end": "2026-12-01T11:00:00.000000Z",
            "kind": "busy",
            "all_day": False,
        },
        {
            "start": "2026-12-01T14:00:00.000000Z",
            "end": "2026-12-01T15:00:00.000000Z",
            "kind": "tentative",
            "all_day": False,
        },
    ]
    assert set(report) == {"window_start", "window_end", "slots", "coverage"}
    assert set(report["coverage"]) == {
        "excluded_connections",
        "pending_updates",
        "recurring_series",
        "horizon_end",
        "beyond_horizon",
    }
    assert PRIVATE_TITLE not in json.dumps(report)  # no title, description or source text anywhere


async def test_the_tool_refuses_a_window_longer_than_31_days(store: Store) -> None:
    too_long = {"start": "2026-12-01T00:00:00+00:00", "end": "2027-01-01T00:00:01+00:00"}
    with pytest.raises(Exception, match="31 days"):
        await call(server_for(store), too_long)
    exact = {"start": "2026-12-01T00:00:00+00:00", "end": "2027-01-01T00:00:00+00:00"}
    assert (await call(server_for(store), exact))["slots"]  # 31 days exactly is allowed


@pytest.mark.parametrize(
    "arguments",
    [
        {"start": "2026-12-01T00:00:00", "end": "2026-12-02T00:00:00"},  # no offset
        {"start": "tomorrow", "end": "next week"},
        {"start": WINDOW["end"], "end": WINDOW["start"]},  # backwards
        {"start": "0001-01-01T00:00:00+14:00", "end": "0001-01-02T00:00:00+14:00"},  # overflows
        {"start": "9999-12-30T00:00:00-12:00", "end": "9999-12-31T00:00:00-12:00"},
        {"start": "1900-01-01T00:00:00+00:00", "end": "1900-01-02T00:00:00+00:00"},  # far past
    ],
)
async def test_the_tool_refuses_unusable_windows(store: Store, arguments: dict[str, str]) -> None:
    with pytest.raises(Exception, match="window"):
        await call(server_for(store), arguments)


async def test_the_owner_is_bound_by_code_not_by_argument(store: Store) -> None:
    assert (await call(server_for(store, OTHER), WINDOW))["slots"] == []
    async with PinnedContextToolset(server_for(store), TOOLS) as toolset:
        with pytest.raises(PaError, match="scope"):
            await toolset.direct_call_tool("calendar_busy", {**WINDOW, "owner_id": str(OTHER)})
        with pytest.raises(PaError, match="scope"):
            await toolset.direct_call_tool("calendar_busy", {"start": WINDOW["start"]})
        assert not toolset.called_tools


async def test_the_pinned_toolset_lists_and_calls_the_tool_with_a_pinned_descriptor(
    store: Store,
) -> None:
    async with PinnedContextToolset(server_for(store), TOOLS) as toolset:
        assert [t.name for t in await toolset.list_tools()] == ["calendar_busy"]
        result = await toolset.direct_call_tool("calendar_busy", dict(WINDOW))
        assert toolset.called_tools == ["calendar_busy"]
        assert PRIVATE_TITLE not in str(result)
    server = server_for(store)

    @server.tool
    def arbitrary_url(url: str) -> str:
        return url

    with pytest.raises(PaError, match="descriptor"):
        async with PinnedContextToolset(server, TOOLS) as toolset:
            await toolset.list_tools()


async def test_a_server_without_a_lookup_fails_instead_of_returning_an_empty_calendar() -> None:
    server = make_context_server({"sources": []}, None, TOOLS)
    with pytest.raises(Exception, match="calendar projection is missing"):
        await call(server, WINDOW)


async def test_the_tool_makes_no_model_call(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a model was called from the calendar tool")

    for name in ("run", "run_sync", "run_stream"):
        monkeypatch.setattr(Agent, name, boom)
    assert (await call(server_for(store), WINDOW))["slots"]
