"""D6.7: `pa run` prepares the next step of each active obligation revision, once.

The supervisor runs over a database seeded by the real triage path (a deadline obligation with
its window and triage job). Only the edges are fakes: a `FunctionModel` plays the specialist
and the planner, and the owner channel is the in-memory one. Every test names the acceptance
item it proves. The approval round trip on a fake calendar is in `test_end_to_end.py`. Synthetic
data only.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.exceptions import ModelConnectionError
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.ollama import OllamaModel

from pa import app
from pa.actions.adapters import FakeOwnerChannel
from pa.agents.handoff import HandoffBuilder, PlannedEffect, request_key
from pa.agents.hosted_wait import HostedWait, WaitReason
from pa.agents.runtime import NextStepService
from pa.channel.owner_text import task_handle
from pa.core.clock import ModelReplayClock, VirtualClock
from pa.core.ids import EventId, OwnerId
from pa.core.models import (
    Commitment,
    ContextCondition,
    ObligationKind,
    PlannedStep,
    RuntimeMode,
    SpecialistDomain,
    SpecialistDraft,
    StepKind,
    TaskPlan,
    TriageExtraction,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.connection import connect
from pa.db.runs import EpisodeRepository
from pa.db.store import open_store
from pa.obligations.service import ObligationService
from pa.ops import prepare as prepare_module
from pa.ops.prepare import PREPARE_PROMPT_VERSION, PrepareDeps
from tests.integration.d6_support import CONTROL_CHAT, CONTROL_CONN, OWNER_HANDLE
from tests.integration.test_assistant_workflows import NOW
from tests.integration.test_assistant_workflows import seed as workflow_seed
from tests.integration.test_run_supervisor import FakeChannel, Rig, make_rig, running, seed

pytestmark = pytest.mark.anyio

OWNER = app.FIXTURE_OWNER
NEXT_STEP = "SENTINEL-NEXT-STEP prepare the sourced outline; execution remains open."
# Code routes straight to the specialist (AD-37): two calls (reads, draft) make the preparation,
# and the planner adds one call in the same episode.
SPECIALIST_CALLS = 2
CALLS_PER_EPISODE = SPECIALIST_CALLS + 1
WINDOW = {"start": "2026-10-24T00:00:00+02:00", "end": "2026-10-31T00:00:00+01:00"}


class Model:
    """A scripted specialist and planner. It records every call it answers."""

    plan_reply: str | None = None  # a subclass sets this to script a planner answer

    def __init__(self, *, forged: bool = False, on_draft: Callable[[], None] | None = None) -> None:
        self.forged = forged
        self.on_draft = on_draft  # runs just before the specialist's draft, e.g. a fake sync insert
        self.calls: list[str] = []
        self.offered: list[set[str]] = []
        self.prompts: list[str] = []

    def answer(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        names = {tool.name for tool in info.function_tools}
        returns = [p for m in messages for p in m.parts if isinstance(p, ToolReturnPart)]
        if not names:  # the planner is the one tool-free role of a preparation
            self.calls.append("planner")
            plan = TaskPlan(steps=(PlannedStep(kind=StepKind.RESEARCH, due_offset_days=None),))
            return ModelResponse(parts=[TextPart(self.plan_reply or plan.model_dump_json())])
        self.calls.append("specialist")
        if not returns:
            self.offered.append(names)
            parts = [ToolCallPart("current_context", {}, "context")]
            if "calendar_busy" in names:
                parts.append(ToolCallPart("calendar_busy", dict(WINDOW), "calendar"))
            return ModelResponse(parts=parts)
        by_name: dict[str, Any] = {}
        for part in returns:
            value: Any = part.content
            if isinstance(value, dict):
                value = value.get("result", value)
            by_name[part.tool_name] = json.loads(value) if isinstance(value, str) else value
        self.prompts.append(repr(by_name["current_context"]))
        if self.on_draft is not None:
            self.on_draft()
        ids = (
            (EventId("evt_forged"),)
            if self.forged
            else tuple(EventId(s["id"]) for s in by_name["current_context"]["sources"])
        )
        draft = SpecialistDraft(next_step=NEXT_STEP, source_event_ids=ids)
        return ModelResponse(parts=[TextPart(draft.model_dump_json())])

    def build(self) -> FunctionModel:
        return FunctionModel(
            self.answer, profile={"supports_json_schema_output": True, "supports_thinking": True}
        )


def query(db: Path, sql: str, *args: object) -> list[tuple[Any, ...]]:
    with closing(connect(db, read_only=True)) as conn:
        return [tuple(r) for r in conn.execute(sql, args).fetchall()]


async def world(
    tmp_path: Path, model: FunctionModel, *, planners: tuple[Any, ...] = ()
) -> tuple[Rig, FakeChannel]:
    """A database with one active deadline obligation (real triage), a control connection and
    the in-memory owner channel; the prepare task is on."""
    db = tmp_path / "pa.db"
    await workflow_seed(db)
    seed(db, (str(CONTROL_CONN), "telegram"), owner=OWNER)
    rig = make_rig(tmp_path, db=db, start=NOW)
    channel = FakeChannel(
        FakeOwnerChannel(CONTROL_CONN, CONTROL_CHAT, rig.vt.clock, owner_handle=OWNER_HANDLE)
    )
    rig.parts.owner_channel = lambda store: channel
    rig.parts.prepare = lambda store: PrepareDeps(model, planners)
    return rig, channel


async def settle(rig: Rig, until: Callable[[], bool], limit: int = 40) -> None:
    """Advance virtual time in steps until `until` holds (a bounded loop, never one check)."""
    for _ in range(limit):
        await rig.vt.run_for(timedelta(seconds=30))
        if until():
            return


def sent(channel: FakeChannel) -> list[str]:
    return [r.text for r in channel.adapter.log]


def prepared_notices(channel: FakeChannel) -> list[str]:
    return [t for t in sent(channel) if "Task prepared" in t.split("\n")[0]]


def preparation_rows(db: Path) -> list[tuple[Any, ...]]:
    return query(
        db,
        "SELECT request_key, obligation_revision, state FROM preparations ORDER BY created_at",
    )


# --- acceptance 1: exactly one episode, none on a second tick or a restart -------------------


async def test_an_active_obligation_is_prepared_once_and_a_tick_or_restart_adds_nothing(
    tmp_path: Path,
) -> None:
    scripted = Model()
    rig, channel = await world(tmp_path, scripted.build())
    (before,) = query(rig.db, "SELECT obligation_id, revision, state FROM obligations")
    assert before[2] == "active"

    async with running(rig.supervisor(OWNER)):
        await settle(rig, lambda: bool(prepared_notices(channel)))
        await rig.vt.run_for(timedelta(minutes=10))  # many more ticks
    assert len(scripted.calls) == CALLS_PER_EPISODE
    assert len(prepared_notices(channel)) == 1
    assert preparation_rows(rig.db) == [
        (f"specialist:prep-{before[0]}-r{before[1]}-a1", 1, "ready")
    ]
    assert query(rig.db, "SELECT state FROM specialist_runs") == [("completed",)]
    # The attempt is a typed, completed run of its own, apart from the obligation's state.
    assert query(
        rig.db, "SELECT status, prompt_version, model_calls FROM runs WHERE prompt_version = ?",
        PREPARE_PROMPT_VERSION,
    ) == [("completed", PREPARE_PROMPT_VERSION, SPECIALIST_CALLS)]  # fmt: skip
    assert query(rig.db, "SELECT revision, state FROM obligations") == [(1, "active")]

    # A restart (a new process over the same database) prepares and announces nothing again.
    async with running(rig.supervisor(OWNER)):
        await rig.vt.run_for(timedelta(minutes=10))
    assert len(scripted.calls) == CALLS_PER_EPISODE
    assert len(prepared_notices(channel)) == 1
    assert len(preparation_rows(rig.db)) == 1


# --- acceptance 2: a new revision is prepared, an unchanged one is not -----------------------


async def test_a_linked_correction_gets_a_new_preparation_and_the_old_revision_does_not(
    tmp_path: Path,
) -> None:
    import json as _json

    from pa.core.models import (
        Commitment,
        ObligationKind,
        TriageExtraction,
    )
    from pa.ops.d5_fixture import STUDY_FIXTURE

    scripted = Model()
    rig, channel = await world(tmp_path, scripted.build())
    async with running(rig.supervisor(OWNER)):
        await settle(rig, lambda: bool(prepared_notices(channel)))
    assert len(scripted.calls) == CALLS_PER_EPISODE

    # The owner's correction arrives in a later message: a new window, a new triage job and the
    # same obligation at the next revision (the ordinary linker path, not a row edit).
    fixture = _json.loads(STUDY_FIXTURE.read_text())
    fixture["chats"][0]["messages"].append(
        {
            "provider_message_id": "d67_correction_001",
            "sender_handle": "fixture_owner_handle",
            "sent_at": "2026-10-24T08:05:00Z",
            "sender_zone": "Europe/Brussels",
            "text": "Synthetic follow-up: I will finish the study report by 2026-10-26.",
        }
    )
    corrected = tmp_path / "correction.json"
    corrected.write_text(_json.dumps(fixture), encoding="utf-8")

    from pydantic_ai.models.function import FunctionModel as _FM

    def triage(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        value = TriageExtraction(
            kind=ObligationKind.DEADLINE,
            commitment=Commitment.CONFIRMED,
            owner_must_act=True,
            when_quote="2026-10-26",
            destination_quote=None,
            origin_airport_quote=None,
            title="Synthetic preparation",
        )
        return ModelResponse(parts=[TextPart(value.model_dump_json())])

    assert await app.run_fixture_triage(
        rig.db,
        _FM(triage, profile={"supports_json_schema_output": True, "supports_thinking": True}),
        fixture_path=corrected,
    )
    (after,) = query(rig.db, "SELECT revision FROM obligations")
    assert after[0] == 2, "the correction is a new revision of the same obligation"

    async with running(rig.supervisor(OWNER)):
        await settle(rig, lambda: len(prepared_notices(channel)) == 2)
        await rig.vt.run_for(timedelta(minutes=10))
    assert len(scripted.calls) == 2 * CALLS_PER_EPISODE  # one new episode, none for revision 1
    assert [r[1] for r in preparation_rows(rig.db)] == [1, 2]
    assert len(prepared_notices(channel)) == 2


# --- acceptance 3: owner-bound handoff, calendar_busy, no browser ---------------------------


async def test_the_handoff_offers_calendar_busy_and_no_browser_and_only_the_owners_context(
    tmp_path: Path,
) -> None:
    db = tmp_path / "pa.db"
    await workflow_seed(db)
    ctx = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
    with open_store(db) as store:
        (obligation,) = ObligationService(store).list_obligations(ctx)
        built = HandoffBuilder(store, VirtualClock(NOW)).build(ctx, obligation)
        assert built is not None
        assert built.owner_id == OWNER
        assert built.allowed_tool_ids == ("current_context", "calendar_busy")
        assert built.browser is None and built.browser_event_id is None
        assert built.flight_search is None and built.schedule is None
        assert built.domain is SpecialistDomain.DEADLINE
        assert built.context.condition is ContextCondition.B1
        assert built.request_key == f"prep-{obligation.obligation_id}-r{obligation.revision}-a1"
        # Only the obligation's own source: the connection of its window, nothing else.
        (conn_ids,) = {
            tuple(r) for r in query(db, "SELECT connection_id FROM conversation_windows LIMIT 1")
        }
        assert built.context.connection_ids == conn_ids

        # Another owner's obligation is refused outright, never built under this owner.
        other = issue_trusted_context(
            OwnerId("owner_other"), TrustedChannel.WORKER, RuntimeMode.FIXTURE
        )
        with pytest.raises(PaError) as refused:
            HandoffBuilder(store, VirtualClock(NOW)).build(other, obligation)
        assert refused.value.category is ErrorCategory.PERMISSION_DENIED


async def test_the_specialist_is_offered_calendar_busy_and_nothing_to_browse_with(
    tmp_path: Path,
) -> None:
    scripted = Model()
    rig, channel = await world(tmp_path, scripted.build())
    async with running(rig.supervisor(OWNER)):
        await settle(rig, lambda: bool(prepared_notices(channel)))
    assert scripted.offered == [{"current_context", "calendar_busy"}]
    (publication,) = query(rig.db, "SELECT output_json FROM specialist_runs")
    trace = json.loads(publication[0])["trace"]
    assert sorted(trace["called_tools"]) == ["calendar_busy", "current_context"]


async def test_another_owners_obligation_is_never_prepared_under_this_owner(
    tmp_path: Path,
) -> None:
    scripted = Model()
    rig, channel = await world(tmp_path, scripted.build())
    other = OwnerId("owner_someone_else")
    # This process serves another owner of the same database: the first owner's obligation is
    # not theirs, so nothing is built, asked of the model, stored or announced.
    async with running(rig.supervisor(other)):
        await rig.vt.run_for(timedelta(minutes=10))
    assert scripted.calls == []
    assert query(rig.db, "SELECT COUNT(*) FROM preparations") == [(0,)]
    assert query(
        rig.db, "SELECT COUNT(*) FROM runs WHERE prompt_version = ?", PREPARE_PROMPT_VERSION
    ) == [(0,)]
    assert prepared_notices(channel) == []


# --- acceptance 5: the episode budget holds --------------------------------------------------


@pytest.mark.parametrize(
    "exhaust",
    [
        pytest.param("UPDATE episodes SET calls_used = 7", id="eight-calls"),
        pytest.param(
            "UPDATE episodes SET active_ms_used = max_active_ms", id="one-hundred-twenty-s"
        ),
    ],
)
async def test_a_run_over_the_episode_budget_ends_budget_exhausted_and_leaves_the_obligation(
    tmp_path: Path, exhaust: str
) -> None:
    scripted = Model()
    rig, channel = await world(tmp_path, scripted.build())
    ctx = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
    with open_store(rig.db) as store:
        (obligation,) = ObligationService(store).list_obligations(ctx)
        # The attempt's own episode exists before the run, so the exhaustion applies to it.
        EpisodeRepository(store.db).get_or_create_keyed(ctx, request_key(obligation), NOW)
        with store.writer.transaction() as conn:
            conn.execute(exhaust)
    (before,) = query(rig.db, "SELECT obligation_id, revision, state, next_action FROM obligations")

    async with running(rig.supervisor(OWNER)):
        await settle(
            rig,
            lambda: bool(
                query(rig.db, "SELECT 1 FROM runs WHERE prompt_version = ?", PREPARE_PROMPT_VERSION)
            ),
        )
        calls_at_failure = len(scripted.calls)
        await rig.vt.run_for(timedelta(minutes=10))
        assert len(scripted.calls) == calls_at_failure  # never asked again for this revision

    assert calls_at_failure <= 1
    assert query(
        rig.db,
        "SELECT status, failure_category, failure_stage FROM runs WHERE prompt_version = ?",
        PREPARE_PROMPT_VERSION,
    ) == [
        ("budget_exhausted", "budget_exhausted", f"prepare:{before[0]}:{before[1]}"),
    ]
    assert query(rig.db, "SELECT obligation_id, revision, state, next_action FROM obligations") == [
        before
    ]
    assert query(rig.db, "SELECT COUNT(*) FROM preparations WHERE state = 'ready'") == [(0,)]
    assert query(rig.db, "SELECT COUNT(*) FROM actions") == [(0,)]
    assert prepared_notices(channel) == []
    assert query(rig.db, "SELECT MAX(calls_used) FROM episodes")[0][0] <= 8


# --- acceptance 6: unavailable evidence leaves nothing and is not retried -------------------


async def test_a_specialist_citing_unavailable_evidence_leaves_nothing_and_is_not_asked_again(
    tmp_path: Path,
) -> None:
    scripted = Model(forged=True)
    rig, channel = await world(tmp_path, scripted.build())
    async with running(rig.supervisor(OWNER)) as sup:
        await settle(
            rig,
            lambda: bool(
                query(rig.db, "SELECT 1 FROM runs WHERE prompt_version = ?", PREPARE_PROMPT_VERSION)
            ),
        )
        calls_at_failure = len(scripted.calls)
        await rig.vt.run_for(timedelta(minutes=10))  # more ticks: the model is not asked again
        assert len(scripted.calls) == calls_at_failure == SPECIALIST_CALLS
        assert any(line.startswith("prepare:") for line in sup.health.status_lines())

    assert query(
        rig.db, "SELECT status, failure_category FROM runs WHERE prompt_version = ?",
        PREPARE_PROMPT_VERSION,
    ) == [("failed", "invalid_input")]  # fmt: skip
    assert query(rig.db, "SELECT COUNT(*) FROM preparations WHERE state = 'ready'") == [(0,)]
    assert query(rig.db, "SELECT state, output_json FROM specialist_runs") == [
        ("invalidated", None)
    ]
    assert query(rig.db, "SELECT COUNT(*) FROM actions") == [(0,)]
    assert prepared_notices(channel) == []

    # A restart does not ask the model for that revision either.
    async with running(rig.supervisor(OWNER)):
        await rig.vt.run_for(timedelta(minutes=10))
    assert len(scripted.calls) == SPECIALIST_CALLS  # no preparation, so no planner call either


# --- the triage recovery rule: a crash never re-prompts -------------------------------------


async def test_a_crash_during_the_model_call_never_asks_the_model_again_for_that_revision(
    tmp_path: Path,
) -> None:
    from tests.integration.test_specialist_claim_recovery import strand

    scripted = Model()
    rig, channel = await world(tmp_path, scripted.build())
    ctx = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
    with open_store(rig.db) as store:
        (obligation,) = ObligationService(store).list_obligations(ctx)
        built = HandoffBuilder(store, VirtualClock(NOW)).build(ctx, obligation)
        assert built is not None
        # The process died after the claim, before any answer was stored.
        strand(NextStepService(store, VirtualClock(NOW), scripted.build()), store, ctx, built)

    async with running(rig.supervisor(OWNER)) as sup:
        assert sup.startup is not None and sup.startup.specialist_claims_retired == 1
        await settle(
            rig,
            lambda: bool(
                query(rig.db, "SELECT 1 FROM runs WHERE prompt_version = ?", PREPARE_PROMPT_VERSION)
            ),
        )
        await rig.vt.run_for(timedelta(minutes=10))
    assert scripted.calls == []
    assert query(
        rig.db, "SELECT status, failure_category FROM runs WHERE prompt_version = ?",
        PREPARE_PROMPT_VERSION,
    ) == [("budget_exhausted", "budget_exhausted")]  # fmt: skip
    assert prepared_notices(channel) == []


async def test_a_crash_after_the_answer_was_stored_finishes_from_it_without_the_model(
    tmp_path: Path,
) -> None:
    scripted = Model()
    rig, channel = await world(tmp_path, scripted.build())
    ctx = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
    clock = VirtualClock(NOW)
    with open_store(rig.db) as store:
        (obligation,) = ObligationService(store).list_obligations(ctx)
        built = HandoffBuilder(store, clock).build(ctx, obligation)
        assert built is not None
        await NextStepService(store, clock, scripted.build()).prepare(ctx, built)
    assert len(scripted.calls) == SPECIALIST_CALLS
    assert query(rig.db, "SELECT COUNT(*) FROM actions") == [(0,)]  # no notice yet

    async with running(rig.supervisor(OWNER)):
        await settle(rig, lambda: bool(prepared_notices(channel)))
        await rig.vt.run_for(timedelta(minutes=10))
    # The stored answer was used, not asked again: the one new call is the planner's, which the
    # revision had not had yet.
    assert scripted.calls == ["specialist"] * SPECIALIST_CALLS + ["planner"]
    assert len(prepared_notices(channel)) == 1


# --- acceptance 7: the notice is content-free, control chat only, once ----------------------


async def test_the_notice_carries_no_source_text_or_title_and_goes_to_the_control_chat_once(
    tmp_path: Path,
) -> None:
    scripted = Model()
    rig, channel = await world(tmp_path, scripted.build())
    (row,) = query(rig.db, "SELECT obligation_id, title FROM obligations")
    oid, title = str(row[0]), str(row[1])
    bodies = [r[0] for r in query(rig.db, "SELECT body FROM source_bodies")]
    assert title and bodies

    async with running(rig.supervisor(OWNER)):
        await settle(rig, lambda: bool(prepared_notices(channel)))
        await rig.vt.run_for(timedelta(minutes=10))
        (notice,) = prepared_notices(channel)

    assert task_handle(oid) in notice and f"/why {task_handle(oid)}" in notice
    assert title not in notice and NEXT_STEP not in notice and "SENTINEL" not in notice
    for body in bodies:
        assert body[:30] not in notice
    assert len(channel.adapter.log) == 1  # the one notice is the only message sent
    # The only destination is the control chat: the action's target is the control chat, and
    # the owner channel refuses anything else.
    targets = query(
        rig.db,
        "SELECT json_extract(payload_json, '$.target') FROM actions"
        " WHERE capability = 'notify_owner'",
    )
    assert targets and {t[0] for t in targets} == {CONTROL_CHAT}
    assert query(
        rig.db,
        "SELECT COUNT(*) FROM actions"
        " WHERE json_extract(payload_json, '$.arguments.template') = 'prepared'",
    ) == [(1,)]


# --- the Christmas flagship: a travel obligation is prepared in the research domain ---------

CHRISTMAS = Path(__file__).resolve().parents[2] / "sim/fixtures/chat/christmas.json"


def christmas_triage() -> FunctionModel:
    """A scripted triage for the synthetic Christmas chat (the real model does this in the
    local test): a tentative trip home, with the time as the chat words it."""

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        value = TriageExtraction(
            kind=ObligationKind.TRAVEL,
            commitment=Commitment.TENTATIVE,
            owner_must_act=True,
            when_quote="Natal",
            destination_quote=None,
            origin_airport_quote=None,
            title="Travel home for Christmas",
        )
        return ModelResponse(parts=[TextPart(value.model_dump_json())])

    return FunctionModel(
        answer, profile={"supports_json_schema_output": True, "supports_thinking": True}
    )


async def christmas_world(
    tmp_path: Path, triage: FunctionModel | OllamaModel, model: FunctionModel | OllamaModel
) -> tuple[Rig, FakeChannel]:
    """The Christmas chat triaged into a travel obligation, then a `pa run` over its database
    with the prepare task on. Shared with the real-model test in tests/local."""
    db = tmp_path / "christmas.db"
    assert await app.run_fixture_triage(db, triage, fixture_path=CHRISTMAS)
    seed(db, (str(CONTROL_CONN), "telegram"), owner=OWNER)
    start = datetime(2026, 10, 24, 19, 30, tzinfo=UTC)
    rig = make_rig(tmp_path, db=db, start=start)
    rig.vt.clock = ModelReplayClock(start)  # virtual wall time, real active time
    rig.parts.clock = rig.vt.clock
    channel = FakeChannel(
        FakeOwnerChannel(CONTROL_CONN, CONTROL_CHAT, rig.vt.clock, owner_handle=OWNER_HANDLE)
    )
    rig.parts.owner_channel = lambda store: channel
    rig.parts.prepare = lambda store: PrepareDeps(model)
    return rig, channel


async def test_the_christmas_travel_obligation_is_prepared_in_the_research_domain(
    tmp_path: Path,
) -> None:
    scripted = Model()
    rig, channel = await christmas_world(tmp_path, christmas_triage(), scripted.build())
    (obligation,) = query(rig.db, "SELECT obligation_id, kind, state FROM obligations")
    assert (obligation[1], obligation[2]) == ("travel", "active")

    async with running(rig.supervisor(OWNER)):
        await settle(rig, lambda: bool(prepared_notices(channel)))
        await rig.vt.run_for(timedelta(minutes=10))

    (notice,) = prepared_notices(channel)
    assert task_handle(str(obligation[0])) in notice and notice.startswith(
        "\u2708\ufe0f Task prepared"
    )
    assert "Natal" not in notice and "Christmas" not in notice  # no source text, no title
    (stored,) = query(rig.db, "SELECT output_json FROM specialist_runs WHERE state = 'completed'")
    result = json.loads(stored[0])["result"]
    assert result["domain"] == "research"
    assert result["status"] == "needs_context"  # no route, dates or observed offers: nothing booked
    assert result["offers"] == []
    # Preparing is not acting: the booking stays open and no effect exists.
    assert query(rig.db, "SELECT state FROM obligations") == [("active",)]
    assert query(rig.db, "SELECT COUNT(*) FROM actions WHERE capability <> 'notify_owner'") == [
        (0,)
    ]


# --- review fixes (security review of 90fac08) ----------------------------------------------


def bump_epoch(db: Path) -> None:
    """A fake sync insert: any new source row moves the owner's context epoch."""
    with closing(connect(db)) as conn:
        conn.execute("UPDATE context_versions SET epoch = epoch + 1")
        conn.commit()


def prepare_runs(db: Path) -> list[tuple[Any, ...]]:
    return query(
        db,
        "SELECT status, failure_category, failure_stage FROM runs WHERE prompt_version = ?"
        " ORDER BY started_at, rowid",
        PREPARE_PROMPT_VERSION,
    )


async def test_a_stored_preparation_is_finished_after_the_clock_moved_without_the_model(
    tmp_path: Path,
) -> None:
    """B1: the handoff carries the clock, so a rebuilt one never hashes like the stored one. The
    replay reads the stored answer and finishes it; the revision is not failed."""
    scripted = Model()
    rig, channel = await world(tmp_path, scripted.build())
    ctx = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
    clock = VirtualClock(NOW)
    with open_store(rig.db) as store:
        (obligation,) = ObligationService(store).list_obligations(ctx)
        built = HandoffBuilder(store, clock).build(ctx, obligation)
        assert built is not None
        await NextStepService(store, clock, scripted.build()).prepare(ctx, built)
    assert len(scripted.calls) == SPECIALIST_CALLS
    # The process restarts later: a handoff built now would differ from the stored one.
    await rig.vt.run_for(timedelta(minutes=5))
    with open_store(rig.db) as store:
        rebuilt = HandoffBuilder(store, rig.vt.clock).build(ctx, obligation)
        assert rebuilt is not None and rebuilt.context.cutoff != built.context.cutoff

    async with running(rig.supervisor(OWNER)):
        await settle(rig, lambda: bool(prepared_notices(channel)))
        await rig.vt.run_for(timedelta(minutes=10))
    # The specialist was not asked again; the revision's one planner call is the only new one.
    assert scripted.calls == ["specialist"] * SPECIALIST_CALLS + ["planner"]
    assert len(prepared_notices(channel)) == 1
    assert prepare_runs(rig.db) == []  # no failure recorded for the revision


async def test_a_context_that_moved_under_a_run_is_tried_again_once_as_the_next_attempt(
    tmp_path: Path,
) -> None:
    """B2: a sync insert during the model call makes the first attempt stale. It consumes one
    attempt only; the next tick prepares with a fresh handoff, in an episode of its own."""
    fired = {"n": 0}

    def sync_insert() -> None:
        if fired["n"] == 0:
            fired["n"] += 1
            bump_epoch(rig.db)

    scripted = Model(on_draft=sync_insert)
    rig, channel = await world(tmp_path, scripted.build())
    (obligation,) = query(rig.db, "SELECT obligation_id FROM obligations")
    oid = str(obligation[0])

    async with running(rig.supervisor(OWNER)):
        await settle(rig, lambda: bool(prepared_notices(channel)))
        await rig.vt.run_for(timedelta(minutes=10))

    assert prepare_runs(rig.db) == [
        ("failed", "stale_revision", f"prepare-retry:{oid}:1:1"),
        ("completed", None, None),
    ]
    assert query(rig.db, "SELECT request_key, state FROM specialist_runs ORDER BY rowid") == [
        (f"prep-{oid}-r1-a1", "invalidated"),
        (f"prep-{oid}-r1-a2", "completed"),
    ]
    assert len(prepared_notices(channel)) == 1
    # Each attempt has its own episode, apart from the triage job's, so neither can starve the
    # other: both stay within 8 calls.
    episodes = query(
        rig.db,
        "SELECT DISTINCT episode_id FROM runs WHERE prompt_version = ?",
        PREPARE_PROMPT_VERSION,
    )
    assert len(episodes) == 2
    assert query(rig.db, "SELECT MAX(calls_used) FROM episodes")[0][0] <= 8


class RefusedOnce(Model):
    """The model server refuses the first connection (Ollama not running, or restarting), then
    answers normally."""

    def __init__(self) -> None:
        super().__init__()
        self.refused = 0

    def answer(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if self.refused == 0:
            self.refused += 1
            raise ModelConnectionError("synthetic-model", "Connection error.", phase="connect")
        return super().answer(messages, info)


async def test_a_refused_connection_does_not_end_the_preparation_for_good(tmp_path: Path) -> None:
    """A refused connection proves the prompt never left this machine: triage, the digest and
    the briefing give such work back. A preparation recorded it as a terminal failure of the
    revision instead, so one moment without the model server dropped that next step for good,
    restart or not. It now uses one attempt, the status says the model is unavailable, and the
    next attempt prepares after a wait."""
    scripted = RefusedOnce()
    rig, channel = await world(tmp_path, scripted.build())
    (obligation,) = query(rig.db, "SELECT obligation_id FROM obligations")
    oid = str(obligation[0])

    async with running(rig.supervisor(OWNER)) as sup:
        await rig.vt.run_for(timedelta(minutes=2))
        assert prepare_runs(rig.db) == [
            ("unavailable", "source_unavailable", f"prepare-retry:{oid}:1:1")
        ]
        lines = sup.health.status_lines()
        assert any(line.startswith("prepare: failing (model unavailable") for line in lines), lines
        assert sup.health.model_state == "unavailable"
        await rig.vt.run_for(timedelta(minutes=30))
        assert not any(line.startswith("prepare:") for line in sup.health.status_lines())

    assert scripted.refused == 1
    assert prepare_runs(rig.db) == [
        ("unavailable", "source_unavailable", f"prepare-retry:{oid}:1:1"),
        ("completed", None, None),
    ]
    assert len(prepared_notices(channel)) == 1


async def test_a_hosted_wait_holds_the_preparation_until_it_ends_without_an_attempt(
    tmp_path: Path,
) -> None:
    """D1.7e items 1 and 2, preparation: while the model is not taking calls the supervisor
    makes no run, spends no attempt, asks the model nothing and names the reason; when the reason
    ends the revision is prepared once and the line goes."""
    scripted = Model()
    model = scripted.build()
    waiting: list[HostedWait | None] = [HostedWait(WaitReason.DAILY_CAP)]
    model.current_wait = lambda: waiting[0]  # type: ignore[attr-defined]  # the wait accessor
    rig, channel = await world(tmp_path, model)

    async with running(rig.supervisor(OWNER)) as sup:
        await rig.vt.run_for(timedelta(minutes=20))
        assert scripted.calls == [] and prepare_runs(rig.db) == []
        assert preparation_rows(rig.db) == [] and prepared_notices(channel) == []
        lines = sup.health.status_lines()
        assert "prepare: waiting for the Claude API: daily_cap" in lines, lines
        waiting[0] = None
        await settle(rig, lambda: bool(prepared_notices(channel)), limit=80)
        assert not any(line.startswith("prepare:") for line in sup.health.status_lines())

    assert prepare_runs(rig.db) == [("completed", None, None)]
    assert len(prepared_notices(channel)) == 1


class WaitsOnce(Model):
    """The hosted model refuses before any inference (a daily cap), then answers normally."""

    def __init__(self) -> None:
        super().__init__()
        self.waited = 0

    def answer(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if self.waited == 0:
            self.waited += 1
            raise HostedWait(WaitReason.DAILY_CAP)
        return super().answer(messages, info)


async def test_a_hosted_wait_is_an_unavailable_run_with_its_reason_and_the_step_is_retried(
    tmp_path: Path,
) -> None:
    """D1.7e items 3 and 8: the same deferral as a refused connection, and the stored failure
    says the model (not "the local model") is unavailable and why, by reason code only."""
    scripted = WaitsOnce()
    rig, channel = await world(tmp_path, scripted.build())
    (obligation,) = query(rig.db, "SELECT obligation_id FROM obligations")
    oid = str(obligation[0])

    async with running(rig.supervisor(OWNER)):
        await rig.vt.run_for(timedelta(minutes=2))
        assert prepare_runs(rig.db) == [
            ("unavailable", "source_unavailable", f"prepare-retry:{oid}:1:1")
        ]
        (message,) = query(
            rig.db,
            "SELECT failure_message FROM runs WHERE prompt_version = ?",
            PREPARE_PROMPT_VERSION,
        )
        assert message[0] == "the model is unavailable: daily_cap"
        await rig.vt.run_for(timedelta(minutes=30))

    assert prepare_runs(rig.db)[-1] == ("completed", None, None)
    assert len(prepared_notices(channel)) == 1


class MovesBeforeTheRead(Model):
    """The same sync insert, earlier: while the specialist is still choosing its tool call, so
    the fence inside the read tool is what meets it."""

    def __init__(self) -> None:
        super().__init__()
        self.db: Path | None = None
        self.moved = False

    def answer(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        names = {tool.name for tool in info.function_tools}
        returns = [p for m in messages for p in m.parts if isinstance(p, ToolReturnPart)]
        if names and not returns and not self.moved:
            self.moved = True
            assert self.db is not None
            bump_epoch(self.db)
        return super().answer(messages, info)


async def test_a_context_that_moves_before_the_specialists_read_is_tried_again_too(
    tmp_path: Path,
) -> None:
    """The fence inside the first-party read tool raises `stale_revision`, but the tool runs
    behind the MCP server, which handed the client a plain tool error. That is no typed failure:
    it escaped the handler, and the next pass found the abandoned claim and ended the revision
    as `budget_exhausted` with no notice. The toolset now gives back the failure the tool
    raised, so this is the designed retry."""
    scripted = MovesBeforeTheRead()
    rig, channel = await world(tmp_path, scripted.build())
    scripted.db = rig.db
    (obligation,) = query(rig.db, "SELECT obligation_id FROM obligations")
    oid = str(obligation[0])

    async with running(rig.supervisor(OWNER)):
        await settle(rig, lambda: bool(prepared_notices(channel)))
        await rig.vt.run_for(timedelta(minutes=10))

    assert prepare_runs(rig.db) == [
        ("failed", "stale_revision", f"prepare-retry:{oid}:1:1"),
        ("completed", None, None),
    ]
    assert len(prepared_notices(channel)) == 1


async def test_three_stale_attempts_end_the_revision_with_a_typed_failure(tmp_path: Path) -> None:
    scripted = Model(on_draft=lambda: bump_epoch(rig.db))
    rig, channel = await world(tmp_path, scripted.build())
    (obligation,) = query(rig.db, "SELECT obligation_id FROM obligations")
    oid = str(obligation[0])

    async with running(rig.supervisor(OWNER)):
        await settle(rig, lambda: len(prepare_runs(rig.db)) == 3)
        calls_at_end = len(scripted.calls)
        await rig.vt.run_for(timedelta(minutes=10))
        assert len(scripted.calls) == calls_at_end  # no fourth attempt

    assert prepare_runs(rig.db) == [
        ("failed", "stale_revision", f"prepare-retry:{oid}:1:1"),
        ("failed", "stale_revision", f"prepare-retry:{oid}:1:2"),
        ("failed", "stale_revision", f"prepare:{oid}:1"),
    ]
    assert scripted.calls.count("specialist") == 3 * SPECIALIST_CALLS  # one run per attempt
    assert prepared_notices(channel) == []
    assert query(rig.db, "SELECT COUNT(*) FROM preparations WHERE state = 'ready'") == [(0,)]


async def test_the_preparation_budget_is_its_own_not_the_triage_jobs(tmp_path: Path) -> None:
    """B2 (i): with the triage job's episode spent, the preparation still gets 8 calls."""
    scripted = Model()
    rig, channel = await world(tmp_path, scripted.build())
    with open_store(rig.db) as store, store.writer.transaction() as conn:
        conn.execute("UPDATE episodes SET calls_used = 8, active_ms_used = max_active_ms")
    triage_episodes = {r[0] for r in query(rig.db, "SELECT episode_id FROM episodes")}

    async with running(rig.supervisor(OWNER)):
        await settle(rig, lambda: bool(prepared_notices(channel)))

    assert len(scripted.calls) == CALLS_PER_EPISODE
    (run,) = query(
        rig.db,
        "SELECT episode_id, status FROM runs WHERE prompt_version = ?",
        PREPARE_PROMPT_VERSION,
    )
    assert run[1] == "completed" and run[0] not in triage_episodes


async def test_the_notice_and_proposals_run_in_a_worker_and_outside_the_model_lock(
    tmp_path: Path,
) -> None:
    """P1: delivering is a network call. It goes through the blocking runner and does not hold
    the model lock, which only the model run holds."""
    scripted = Model()
    rig, channel = await world(tmp_path, scripted.build())
    sup = rig.supervisor(OWNER)
    seen: list[tuple[bool, int, int]] = []

    async def blocking(fn: Callable[[], Any]) -> Any:
        before = len(prepared_notices(channel))
        locked = sup.model_lock.locked()
        result = fn()
        seen.append((locked, before, len(prepared_notices(channel))))
        return result

    rig.parts.blocking = blocking  # type: ignore[assignment]  # an async stand-in for the runner
    async with running(sup):
        await settle(rig, lambda: bool(prepared_notices(channel)))
    assert any(after > before and not locked for locked, before, after in seen)


async def test_a_planner_that_raises_a_validation_error_is_refused_and_the_notice_still_goes(
    tmp_path: Path,
) -> None:
    """P3: planners are trusted code, but their payloads are built from stored values; a
    pydantic or value error is a refused effect, never a lost notice."""
    from pa.core.models import ActionPayload

    def invalid(ctx: Any, obligation: Any, publication: Any) -> list[PlannedEffect]:
        ActionPayload.model_validate({})  # raises a pydantic ValidationError
        return []

    def malformed(ctx: Any, obligation: Any, publication: Any) -> list[PlannedEffect]:
        raise ValueError("a datetime out of range")

    scripted = Model()
    rig, channel = await world(tmp_path, scripted.build(), planners=(invalid, malformed))
    async with running(rig.supervisor(OWNER)):
        await settle(rig, lambda: bool(prepared_notices(channel)))
        await rig.vt.run_for(timedelta(minutes=5))
    assert len(prepared_notices(channel)) == 1
    assert [r[0] for r in prepare_runs(rig.db)] == ["completed"]
    assert query(rig.db, "SELECT COUNT(*) FROM actions WHERE capability <> 'notify_owner'") == [
        (0,)
    ]


async def test_more_unservable_obligations_than_the_page_do_not_hide_a_later_one(
    tmp_path: Path,
) -> None:
    """P4: 205 active obligations without a source window sort before the real one. A fixed
    scan of 200 would never reach it."""
    scripted = Model()
    rig, channel = await world(tmp_path, scripted.build())
    with open_store(rig.db) as store, store.writer.transaction() as conn:
        conn.execute(
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 205)"
            " INSERT INTO obligations (obligation_id, owner_id, creation_key, connection_id,"
            " resource_id, kind, title, state, tentative, due_json, evidence_json, revision,"
            " next_action, closure, receipt_id, created_at, updated_at)"
            " SELECT 'obl_ghost_' || printf('%04d', i), o.owner_id,"
            " 'sha256:' || printf('%064d', i), o.connection_id, o.resource_id, o.kind, o.title,"
            " 'active', o.tentative, o.due_json, o.evidence_json, 1, NULL, o.closure, NULL,"
            " '2020-01-01T00:00:00.000000Z', '2020-01-01T00:00:00.000000Z'"
            " FROM n, obligations o WHERE o.obligation_id NOT LIKE 'obl_ghost_%'"
        )
    assert query(rig.db, "SELECT COUNT(*) FROM obligations WHERE state = 'active'") == [(206,)]

    async with running(rig.supervisor(OWNER)):
        await settle(rig, lambda: bool(prepared_notices(channel)))
    assert len(prepared_notices(channel)) == 1
    assert len(scripted.calls) == CALLS_PER_EPISODE
    assert query(rig.db, "SELECT COUNT(*) FROM preparations WHERE state = 'ready'") == [(1,)]


async def test_an_obligation_the_builder_could_not_serve_is_looked_at_again_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P4: "cannot serve yet" is a pause, not a verdict that lasts until the process restarts."""
    real_build = HandoffBuilder.build
    asked: list[int] = []

    def build(
        self: HandoffBuilder, ctx: Any, obligation: Any, attempt: int = 1, **kwargs: Any
    ) -> Any:
        asked.append(attempt)
        return None if len(asked) == 1 else real_build(self, ctx, obligation, attempt, **kwargs)

    monkeypatch.setattr(HandoffBuilder, "build", build)
    scripted = Model()
    rig, channel = await world(tmp_path, scripted.build())
    async with running(rig.supervisor(OWNER)):
        await rig.vt.run_for(timedelta(minutes=2))
        assert prepared_notices(channel) == [] and asked == [1]  # paused, not asked every tick
        await settle(rig, lambda: bool(prepared_notices(channel)))
    assert len(asked) == 2
    assert len(prepared_notices(channel)) == 1


async def test_a_keyed_episode_cannot_be_attached_to_another_attempts_request(
    tmp_path: Path,
) -> None:
    scripted = Model()
    rig, _ = await world(tmp_path, scripted.build())
    ctx = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
    clock = VirtualClock(NOW)
    with open_store(rig.db) as store:
        (obligation,) = ObligationService(store).list_obligations(ctx)
        built = HandoffBuilder(store, clock).build(ctx, obligation, 1)
        assert built is not None
        with pytest.raises(PaError) as refused:
            await NextStepService(store, clock, scripted.build()).prepare(
                ctx, built, episode_key=request_key(obligation, 2)
            )
        assert refused.value.category is ErrorCategory.INVALID_INPUT
    assert scripted.calls == []


async def test_a_completed_preparation_whose_context_moved_before_its_notice_is_retried(
    tmp_path: Path,
) -> None:
    """A preparation was stored but its notice never went out (the channel was down, or the
    process died), and the owner's context moved since. The claim is `invalidated`, not a
    crash-time open one: that attempt is stale, and the next attempt prepares and notifies once."""
    scripted = Model()
    rig, channel = await world(tmp_path, scripted.build())
    ctx = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
    clock = VirtualClock(NOW)
    with open_store(rig.db) as store:
        (obligation,) = ObligationService(store).list_obligations(ctx)
        built = HandoffBuilder(store, clock).build(ctx, obligation, 1)
        assert built is not None
        key = request_key(obligation, 1)
        await NextStepService(store, clock, scripted.build()).prepare(ctx, built, episode_key=key)
        oid = str(obligation.obligation_id)
    assert len(scripted.calls) == SPECIALIST_CALLS
    bump_epoch(rig.db)
    # What a replay through the specialist's own claim does when the context has moved.
    with open_store(rig.db) as store, store.writer.transaction() as conn:
        conn.execute(
            "UPDATE specialist_runs SET state = 'invalidated', output_json = NULL"
            " WHERE request_key = ?",
            (key,),
        )
        conn.execute("UPDATE preparations SET state = 'invalidated', payload_json = NULL")

    async with running(rig.supervisor(OWNER)):
        await settle(rig, lambda: bool(prepared_notices(channel)))
        await rig.vt.run_for(timedelta(minutes=10))
    assert len(prepared_notices(channel)) == 1
    # One new attempt, no more. The planner's single call is for the revision, not the attempt.
    assert scripted.calls == ["specialist"] * (2 * SPECIALIST_CALLS) + ["planner"]
    assert prepare_runs(rig.db) == [
        ("failed", "stale_revision", f"prepare-retry:{oid}:1:1"),
        ("completed", None, None),
    ]
    assert query(rig.db, "SELECT request_key, state FROM specialist_runs ORDER BY rowid") == [
        (f"prep-{oid}-r1-a1", "invalidated"),
        (f"prep-{oid}-r1-a2", "completed"),
    ]


async def test_three_invalidated_preparations_end_the_revision_and_the_model_is_not_asked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each attempt completes, then its context moves before the notice: stale, up to the cap."""
    scripted = Model()
    rig, channel = await world(tmp_path, scripted.build())
    (row,) = query(rig.db, "SELECT obligation_id FROM obligations")
    oid = str(row[0])
    real_notify = prepare_module._notify

    def notify_after_the_context_moved(*args: Any, **kwargs: Any) -> bool:
        if kwargs.get("template") != "prepared":
            return real_notify(*args, **kwargs)
        # The answer is stored; the context moves; the channel is down, so no notice goes out.
        with closing(connect(rig.db)) as conn:
            conn.execute(
                "UPDATE specialist_runs SET state = 'invalidated', output_json = NULL"
                " WHERE state = 'completed'"
            )
            conn.execute("UPDATE preparations SET state = 'invalidated', payload_json = NULL")
            conn.commit()
        return False

    monkeypatch.setattr(prepare_module, "_notify", notify_after_the_context_moved)
    terminal = f"prepare:{oid}:1"
    async with running(rig.supervisor(OWNER)):
        # Each attempt records a completed run and then its stale retry, so wait for the terminal
        # row itself rather than a run count.
        await settle(rig, lambda: any(r[2] == terminal for r in prepare_runs(rig.db)))
        calls_at_end = len(scripted.calls)
        await rig.vt.run_for(timedelta(minutes=10))
        assert len(scripted.calls) == calls_at_end  # no fourth model run
    # Three attempts of the specialist, and one planner call for the revision (not one per attempt).
    assert calls_at_end == 3 * SPECIALIST_CALLS + 1
    assert [r[2] for r in prepare_runs(rig.db) if r[2]] == [
        f"prepare-retry:{oid}:1:1",
        f"prepare-retry:{oid}:1:2",
        f"prepare:{oid}:1",
    ]
    assert prepared_notices(channel) == []
