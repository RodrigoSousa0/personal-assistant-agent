"""D3.15 follow-up: a specialist reads the owner's busy time through the real runtime.

Synthetic data only. `NextStepService` runs the real specialist agent, the pinned
in-process MCP server and the episode budget; only the language model is a `FunctionModel`. The
calendar events are stored through the real store and projected by job materialization.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pa.agents.runtime import NextStepService
from pa.connectors.calendar import CalendarEvent, render_body
from pa.connectors.fake_calendar import timed
from pa.core.canonical import content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    SpecialistDraft,
    SpecialistHandoff,
    TemporalAnchor,
    TemporalPrecision,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store, open_store
from pa.ops.d5_fixture import FIXTURE_NOW, seed_d5_workflow

pytestmark = pytest.mark.anyio

OTHER = OwnerId("owner_calendar_other")
PRIVATE_TITLE = "PRIVATE_TITLE_SPECIALIST"
WINDOW = {"start": "2026-12-01T00:00:00+00:00", "end": "2026-12-02T00:00:00+00:00"}


def put_calendar(
    store: Store, owner: OwnerId, connection: str, provider_id: str, start: str, end: str
) -> None:
    ctx = issue_trusted_context(owner, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    body = render_body(
        CalendarEvent(
            id="x",
            etag="e",
            summary=PRIVATE_TITLE,
            description=PRIVATE_TITLE,
            start=timed(start),
            end=timed(end),
        )
    )
    if store.connections.get_connection(ctx, ConnectionId(connection)) is None:
        store.connections.register_connection(
            ctx,
            Connection(
                connection_id=ConnectionId(connection),
                owner_id=owner,
                provider="google_calendar",
                provider_principal="principal_specialist",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            FIXTURE_NOW,
        )
    store.events.record_source_event(
        ctx,
        SourceEvent(
            event_id=EventId(f"evt_{connection}_{provider_id}"),
            owner_id=owner,
            connection_id=ConnectionId(connection),
            connection_generation=1,
            provider_id=provider_id,
            revision="1",
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=EventKind.CALENDAR_CHANGE,
            provider_principal="principal_specialist",
            resource_id="cal_main",
            occurrence_key=f"cal_main|{provider_id}|",
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                at=FIXTURE_NOW,
            ),
            observed_at=FIXTURE_NOW,
            content_hash=content_hash(body),
        ),
        body,
    )
    store.jobs.materialize_jobs(ctx, FIXTURE_NOW + timedelta(minutes=1))


def mark_synced(store: Store, owner: OwnerId, connection: str, at: datetime) -> None:
    """Record what a successful calendar sync leaves: a complete cursor and a healthy sync state
    (D6.8: the calendar proves a free day only after a recent, complete sync)."""
    from pa.db.codec import to_text

    stamp = to_text(at)
    fingerprint = "sha256:" + "0" * 64
    with store.writer.transaction() as conn:
        generation = conn.execute(
            "SELECT generation FROM connections WHERE owner_id = ? AND connection_id = ?",
            (owner, connection),
        ).fetchone()[0]
        conn.execute(
            "INSERT OR REPLACE INTO source_cursors (owner_id, connection_id, query_fingerprint,"
            " connection_generation, version, token, coverage, published_at)"
            " VALUES (?, ?, ?, ?, 1, 'tok', 'complete', ?)",
            (owner, connection, fingerprint, generation, stamp),
        )
        conn.execute(
            "INSERT OR REPLACE INTO source_sync_state (owner_id, connection_id, query_fingerprint,"
            " last_attempt_at, last_success_at, consecutive_failures, last_published_version)"
            " VALUES (?, ?, ?, ?, ?, 0, 1)",
            (owner, connection, fingerprint, stamp, stamp),
        )


def specialist_model(
    window: dict[str, Any], seen: list[Any], *, extra_args: dict[str, Any] | None = None
) -> FunctionModel:
    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        names = {tool.name for tool in info.function_tools}
        returns = [p for m in messages for p in m.parts if isinstance(p, ToolReturnPart)]
        if not returns:
            assert "calendar_busy" in names  # the runtime offered it to the specialist
            return ModelResponse(
                parts=[
                    ToolCallPart("current_context", {}, "context"),
                    ToolCallPart("calendar_busy", {**window, **(extra_args or {})}, "calendar"),
                ]
            )
        by_name: dict[str, Any] = {p.tool_name: p.content for p in returns}
        for name in ("current_context", "calendar_busy"):
            content: Any = by_name[name]
            if isinstance(content, dict):
                content = content.get("result", content)
            by_name[name] = json.loads(content) if isinstance(content, str) else content
        seen.append(by_name["calendar_busy"])
        return ModelResponse(
            parts=[
                TextPart(
                    SpecialistDraft(
                        next_step="Prepare around the owner's busy time; execution remains open.",
                        source_event_ids=tuple(
                            EventId(s["id"]) for s in by_name["current_context"]["sources"]
                        ),
                    ).model_dump_json()
                )
            ]
        )

    return FunctionModel(
        answer, profile={"supports_json_schema_output": True, "supports_thinking": True}
    )


async def world(path: Path) -> tuple[SpecialistHandoff, Store]:
    h = await seed_d5_workflow(path)
    store = open_store(path)
    put_calendar(
        store,
        h.owner_id,
        "conn_cal_spec",
        "mine",
        "2026-12-01T10:00:00+01:00",
        "2026-12-01T11:00:00+01:00",
    )
    # Another owner is busy at the same time on a calendar of their own: never visible.
    put_calendar(
        store,
        OTHER,
        "conn_cal_other",
        "theirs",
        "2026-12-01T14:00:00+01:00",
        "2026-12-01T15:00:00+01:00",
    )
    with store.db.reader() as conn:
        epoch = conn.execute(
            "SELECT epoch FROM context_versions WHERE owner_id = ?", (h.owner_id,)
        ).fetchone()[0]
    return (
        h.model_copy(
            update={
                "owner_epoch": epoch,
                "allowed_tool_ids": (*h.allowed_tool_ids, "calendar_busy"),
            }
        ),
        store,
    )


async def test_a_specialist_reads_typed_title_free_slots_for_its_own_owner_only(
    tmp_path: Path,
) -> None:
    h, store = await world(tmp_path / "calendar-specialist.db")
    ctx = issue_trusted_context(h.owner_id, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    seen: list[Any] = []
    with store:
        output = await NextStepService(
            store, VirtualClock(FIXTURE_NOW), specialist_model(WINDOW, seen)
        ).prepare(ctx, h)

    assert set(output.trace.called_tools) == {"current_context", "calendar_busy"}
    [report] = seen
    assert report["slots"] == [
        {
            "start": "2026-12-01T09:00:00.000000Z",
            "end": "2026-12-01T10:00:00.000000Z",
            "kind": "busy",
            "all_day": False,
        }
    ]  # the other owner's 13:00Z slot is not here
    assert PRIVATE_TITLE not in json.dumps(report)
    assert output.result.status in {"needs_context", "proposed"}


async def test_the_owner_cannot_be_chosen_through_the_tool_arguments(tmp_path: Path) -> None:
    h, store = await world(tmp_path / "calendar-specialist-owner.db")
    ctx = issue_trusted_context(h.owner_id, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    seen: list[Any] = []
    model = specialist_model(WINDOW, seen, extra_args={"owner_id": str(OTHER)})
    with store, pytest.raises(PaError) as denied:
        await NextStepService(store, VirtualClock(FIXTURE_NOW), model).prepare(ctx, h)
    assert denied.value.category is ErrorCategory.PERMISSION_DENIED
    assert seen == []


async def test_a_window_over_31_days_is_refused_through_the_runtime(tmp_path: Path) -> None:
    h, store = await world(tmp_path / "calendar-specialist-window.db")
    ctx = issue_trusted_context(h.owner_id, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    long = {"start": "2026-12-01T00:00:00+00:00", "end": "2027-02-01T00:00:00+00:00"}
    with store, pytest.raises(PaError, match="31 days") as refused:
        await NextStepService(
            store, VirtualClock(FIXTURE_NOW), repairing_model([long], [])
        ).prepare(ctx, h)
    assert refused.value.category is ErrorCategory.INVALID_INPUT


async def test_the_calendar_tool_alone_is_not_a_valid_tool_set(tmp_path: Path) -> None:
    h, store = await world(tmp_path / "calendar-specialist-set.db")
    ctx = issue_trusted_context(h.owner_id, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    bad = h.model_copy(update={"allowed_tool_ids": ("calendar_busy",)})
    with store, pytest.raises(PaError) as denied:
        await NextStepService(
            store, VirtualClock(FIXTURE_NOW), specialist_model(WINDOW, [])
        ).prepare(ctx, bad)
    assert denied.value.category is ErrorCategory.PERMISSION_DENIED


# Not a date at all. (`...Z+01:00` and a bound with no offset are read since the local model
# wrote them; see test_context_mcp.)
MALFORMED = {"start": "the 27th of December", "end": "2025-12-28T00:00:00+01:00"}


def repairing_model(
    bounds: list[dict[str, str]],
    repairs: list[str],
    requests: list[tuple[bool, object, str]] | None = None,
) -> FunctionModel:
    """Calls calendar_busy with the next bounds each time the framework sends a repair.
    `requests` collects (is a repair, tool_choice, output_mode) of every request it receives."""

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if requests is not None:
            repair = any(isinstance(p, RetryPromptPart) for p in messages[-1].parts)
            choice = (info.model_settings or {}).get("tool_choice")
            requests.append((repair, choice, info.model_request_parameters.output_mode))
        retries = [p for m in messages for p in m.parts if isinstance(p, RetryPromptPart)]
        repairs[:] = [str(p.content) for p in retries]
        returns = {
            p.tool_name: p.content
            for m in messages
            for p in m.parts
            if isinstance(p, ToolReturnPart)
        }
        if not returns:
            first = ToolCallPart("current_context", {}, "context")
            return ModelResponse(parts=[first, ToolCallPart("calendar_busy", bounds[0], "c0")])
        if "calendar_busy" not in returns:
            nxt = bounds[min(len(retries), len(bounds) - 1)]
            return ModelResponse(parts=[ToolCallPart("calendar_busy", nxt, f"c{len(retries)}")])
        context: Any = returns["current_context"]
        if isinstance(context, dict):
            context = context.get("result", context)
        context = json.loads(context) if isinstance(context, str) else context
        draft = SpecialistDraft(
            next_step="Prepare around the owner's busy time; execution remains open.",
            source_event_ids=tuple(EventId(s["id"]) for s in context["sources"]),
        )
        return ModelResponse(parts=[TextPart(draft.model_dump_json())])

    return FunctionModel(
        answer, profile={"supports_json_schema_output": True, "supports_thinking": True}
    )


async def test_malformed_window_bounds_are_repaired_and_the_preparation_completes(
    tmp_path: Path,
) -> None:
    h, store = await world(tmp_path / "calendar-specialist-repair.db")
    ctx = issue_trusted_context(h.owner_id, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    repairs: list[str] = []
    with store:
        output = await NextStepService(
            store, VirtualClock(FIXTURE_NOW), repairing_model([MALFORMED, WINDOW], repairs)
        ).prepare(ctx, h)
    assert len(repairs) == 1 and "RFC 3339" in repairs[0]
    assert "27th of December" not in repairs[0]  # the model's own text is never echoed back
    assert output.result.status in {"needs_context", "proposed"}


async def test_three_malformed_calls_end_typed_invalid_input_within_the_caps(
    tmp_path: Path,
) -> None:
    h, store = await world(tmp_path / "calendar-specialist-repair-cap.db")
    ctx = issue_trusted_context(h.owner_id, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    repairs: list[str] = []
    with store, pytest.raises(PaError) as ended:
        await NextStepService(
            store, VirtualClock(FIXTURE_NOW), repairing_model([MALFORMED], repairs)
        ).prepare(ctx, h)
    assert ended.value.category is ErrorCategory.INVALID_INPUT
    assert len(repairs) == 2  # two repairs, then the third bad call ends the run


async def test_the_repair_request_still_requires_calendar_busy(tmp_path: Path) -> None:
    h, store = await world(tmp_path / "calendar-specialist-repair-choice.db")
    ctx = issue_trusted_context(h.owner_id, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    requests: list[tuple[bool, object, str]] = []
    with store:
        output = await NextStepService(
            store, VirtualClock(FIXTURE_NOW), repairing_model([MALFORMED, WINDOW], [], requests)
        ).prepare(ctx, h)
    repair = [r for r in requests if r[0]]
    assert len(repair) == 1
    # A failed read is not a read: the model is still made to call the tool, not to answer.
    assert repair[0][1] == ["calendar_busy"] and repair[0][2] != "native"
    # Its failed attempt never reaches the trace the evaluation reads.
    assert output.trace.called_tools == ("current_context", "calendar_busy")
    assert requests[-1][1] == "none"  # once the read returned, tool use closes as before


async def test_a_preparation_whose_only_calendar_read_failed_is_not_complete(
    tmp_path: Path,
) -> None:
    h, store = await world(tmp_path / "calendar-specialist-failed-read.db")
    ctx = issue_trusted_context(h.owner_id, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    answer = repairing_model([MALFORMED], [])

    def give_up(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if any(isinstance(p, RetryPromptPart) for p in messages[-1].parts):
            draft = SpecialistDraft(next_step="Prepared without the calendar.", source_event_ids=())
            return ModelResponse(parts=[TextPart(draft.model_dump_json())])
        return answer.function(messages, info)  # type: ignore[misc]

    with store, pytest.raises(PaError) as refused:
        await NextStepService(
            store,
            VirtualClock(FIXTURE_NOW),
            FunctionModel(give_up, profile={"supports_json_schema_output": True}),
        ).prepare(ctx, h)
    assert refused.value.category is ErrorCategory.VERIFIER_FAILED
    assert "handoff missing" in refused.value.failure.message
