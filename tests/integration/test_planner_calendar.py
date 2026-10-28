"""D3.14b item 4: the planner sees the owner's busy time through the handoff.

The handoff builder offers the read-only `calendar_busy` tool; the runtime binds it to the
handoff's own owner. In a fixture run a trip that overlaps a busy slot is reported as a conflict:
the specialist reads the slot, and `check_travel_window` over the same projection marks the day
busy while the free days stay free. Synthetic data only; the model is a `FunctionModel`.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pa.agents.runtime import NextStepService
from pa.core.clock import VirtualClock
from pa.core.ids import EventId
from pa.core.models import (
    RuntimeMode,
    SpecialistDomain,
    SpecialistDraft,
    SpecialistHandoff,
    TrustedChannel,
    issue_trusted_context,
)
from pa.db.store import Store, open_store
from pa.memory.calendar_projection import CalendarProjection
from pa.obligations.planning import DayState, check_travel_window
from pa.ops.d5_fixture import FIXTURE_NOW, seed_d5_workflow
from tests.integration.test_calendar_specialist import OTHER, put_calendar

pytestmark = pytest.mark.anyio

TRIP_FIRST, TRIP_LAST = date(2026, 12, 21), date(2026, 12, 24)
TRIP_WINDOW = {"start": "2026-12-21T00:00:00+01:00", "end": "2026-12-25T00:00:00+01:00"}


def reading_model(
    window: dict[str, str], seen: list[Any], offered: list[set[str]]
) -> FunctionModel:
    """Calls every tool the runtime offers, with the trip window for `calendar_busy`."""

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        names = {tool.name for tool in info.function_tools}
        returns = [p for m in messages for p in m.parts if isinstance(p, ToolReturnPart)]
        if "ask_specialist" in names:
            if any(p.tool_name == "ask_specialist" for p in returns):
                return ModelResponse(parts=[TextPart("Preparation delegated.")])
            return ModelResponse(parts=[ToolCallPart("ask_specialist", {}, "handoff")])
        if not returns:
            offered.append(names)
            calls = [ToolCallPart("current_context", {}, "context")]
            if "calendar_busy" in names:
                calls.append(ToolCallPart("calendar_busy", dict(window), "calendar"))
            return ModelResponse(parts=calls)
        by_name: dict[str, Any] = {p.tool_name: p.content for p in returns}
        for name, content in list(by_name.items()):
            value: Any = content.get("result", content) if isinstance(content, dict) else content
            by_name[name] = json.loads(value) if isinstance(value, str) else value
        if "calendar_busy" in by_name:
            seen.append(by_name["calendar_busy"])
        return ModelResponse(
            parts=[
                TextPart(
                    SpecialistDraft(
                        next_step="Plan the trip around the owner's busy time; booking stays open.",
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


async def prepared(path: Path, *, calendar_busy: bool) -> tuple[SpecialistHandoff, Store]:
    handoff = await seed_d5_workflow(path, SpecialistDomain.DEADLINE, calendar_busy=calendar_busy)
    return handoff, open_store(path)


def current(store: Store, handoff: SpecialistHandoff) -> SpecialistHandoff:
    """Pin the owner's epoch after the calendar events were stored: each one moves it."""
    with store.db.reader() as conn:
        epoch = conn.execute(
            "SELECT epoch FROM context_versions WHERE owner_id = ?", (handoff.owner_id,)
        ).fetchone()[0]
    return handoff.model_copy(update={"owner_epoch": epoch})


async def test_the_builder_offers_the_calendar_tool_only_when_asked(tmp_path: Path) -> None:
    plain = await seed_d5_workflow(tmp_path / "plain.db", SpecialistDomain.DEADLINE)
    with_calendar = await seed_d5_workflow(
        tmp_path / "calendar.db", SpecialistDomain.DEADLINE, calendar_busy=True
    )
    schedule = await seed_d5_workflow(
        tmp_path / "schedule.db", SpecialistDomain.SCHEDULE, calendar_busy=True
    )

    assert plain.allowed_tool_ids == ("current_context",)
    assert with_calendar.allowed_tool_ids == ("current_context", "calendar_busy")
    assert schedule.allowed_tool_ids == ("current_context", "schedule_candidates", "calendar_busy")


async def test_a_trip_that_overlaps_a_busy_slot_is_reported_as_a_conflict(tmp_path: Path) -> None:
    handoff, store = await prepared(tmp_path / "trip.db", calendar_busy=True)
    ctx = issue_trusted_context(handoff.owner_id, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    put_calendar(
        store,
        handoff.owner_id,
        "conn_cal_trip",
        "dentist",
        "2026-12-22T10:00:00+01:00",
        "2026-12-22T11:00:00+01:00",
    )
    # Another owner is busy on the 23rd: never visible to this owner's plan.
    put_calendar(
        store,
        OTHER,
        "conn_cal_other_trip",
        "theirs",
        "2026-12-23T10:00:00+01:00",
        "2026-12-23T11:00:00+01:00",
    )
    seen: list[Any] = []
    offered: list[set[str]] = []

    with store:
        output = await NextStepService(
            store, VirtualClock(FIXTURE_NOW), reading_model(TRIP_WINDOW, seen, offered)
        ).prepare(ctx, current(store, handoff))
        check = check_travel_window(ctx, CalendarProjection(store.db), TRIP_FIRST, TRIP_LAST)

    # The specialist was offered the tool and read the slot that overlaps the trip.
    assert any("calendar_busy" in names for names in offered)
    assert set(output.trace.called_tools) == {"current_context", "calendar_busy"}
    [report] = seen
    assert [(s["start"], s["end"], s["kind"]) for s in report["slots"]] == [
        ("2026-12-22T09:00:00.000000Z", "2026-12-22T10:00:00.000000Z", "busy")
    ]
    # Code decides the conflict: the 22nd is busy, the rest of the trip is free.
    states = {item.day: item.state for item in check.days}
    assert states == {
        date(2026, 12, 21): DayState.FREE,
        date(2026, 12, 22): DayState.BUSY,
        date(2026, 12, 23): DayState.FREE,  # the other owner's slot is not this owner's
        date(2026, 12, 24): DayState.FREE,
    }
    conflicts = [day for day, state in states.items() if state is DayState.BUSY]
    assert conflicts == [date(2026, 12, 22)]
    assert "dentist" not in json.dumps(report)  # times only


async def test_a_trip_clear_of_every_busy_slot_has_no_conflict(tmp_path: Path) -> None:
    handoff, store = await prepared(tmp_path / "clear.db", calendar_busy=True)
    ctx = issue_trusted_context(handoff.owner_id, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    put_calendar(
        store,
        handoff.owner_id,
        "conn_cal_clear",
        "later",
        "2026-12-29T10:00:00+01:00",
        "2026-12-29T11:00:00+01:00",
    )
    seen: list[Any] = []

    with store:
        await NextStepService(
            store, VirtualClock(FIXTURE_NOW), reading_model(TRIP_WINDOW, seen, [])
        ).prepare(ctx, current(store, handoff))
        check = check_travel_window(ctx, CalendarProjection(store.db), TRIP_FIRST, TRIP_LAST)

    assert seen[0]["slots"] == []
    assert {item.state for item in check.days} == {DayState.FREE}


async def test_without_the_flag_the_specialist_is_not_offered_the_calendar(
    tmp_path: Path,
) -> None:
    handoff, store = await prepared(tmp_path / "plain_run.db", calendar_busy=False)
    ctx = issue_trusted_context(handoff.owner_id, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    seen: list[Any] = []
    offered: list[set[str]] = []

    with store:
        output = await NextStepService(
            store, VirtualClock(FIXTURE_NOW), reading_model(TRIP_WINDOW, seen, offered)
        ).prepare(ctx, current(store, handoff))

    assert all("calendar_busy" not in names for names in offered)
    assert output.trace.called_tools == ("current_context",)
    assert seen == []
