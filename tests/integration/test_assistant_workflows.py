from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pa import app
from pa.agents.runtime import NextStepService
from pa.core.clock import VirtualClock
from pa.core.ids import EventId, JobId, OwnerId
from pa.core.models import (
    Commitment,
    ContextCondition,
    ContextRequest,
    ObligationKind,
    RuntimeMode,
    SpecialistDomain,
    SpecialistDraft,
    SpecialistHandoff,
    TriageExtraction,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store, open_store
from pa.obligations.service import ObligationService

pytestmark = pytest.mark.anyio
NOW = datetime(2026, 10, 24, 9, tzinfo=UTC)
STUDY = Path(__file__).resolve().parents[2] / "sim/fixtures/chat/d4-study.json"


def scripted_model(calls: list[str], *, forged: bool = False) -> FunctionModel:
    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        names = {tool.name for tool in info.function_tools}
        if "ask_specialist" in names:
            calls.append("orchestrator")
            if any(
                isinstance(p, ToolReturnPart) and p.tool_name == "ask_specialist"
                for m in messages
                for p in m.parts
            ):
                return ModelResponse(parts=[TextPart("Preparation delegated.")])
            return ModelResponse(parts=[ToolCallPart("ask_specialist", {}, "handoff")])
        calls.append("specialist")
        returns = [p for m in messages for p in m.parts if isinstance(p, ToolReturnPart)]
        if not returns:
            return ModelResponse(parts=[ToolCallPart(name, {}, name) for name in sorted(names)])
        content: Any = next(p.content for p in returns if p.tool_name == "current_context")
        if isinstance(content, dict):
            content = content.get("result", content)
        payload = json.loads(content) if isinstance(content, str) else content
        ids = (
            (EventId("evt_forged"),)
            if forged
            else tuple(EventId(s["id"]) for s in payload["sources"])
        )
        return ModelResponse(
            parts=[
                TextPart(
                    SpecialistDraft(
                        next_step="Prepare the sourced study outline; keep submission open.",
                        source_event_ids=ids,
                    ).model_dump_json()
                )
            ]
        )

    return FunctionModel(
        answer, profile={"supports_json_schema_output": True, "supports_thinking": True}
    )


@dataclass
class World:
    store: Store
    clock: VirtualClock
    handoff: SpecialistHandoff


async def seed(path: Path) -> None:
    def triage(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[
                TextPart(
                    TriageExtraction(
                        kind=ObligationKind.DEADLINE,
                        commitment=Commitment.CONFIRMED,
                        owner_must_act=True,
                        when_quote="2026-10-26",
                        destination_quote=None,
                        origin_airport_quote=None,
                        title="Prepare synthetic study report",
                    ).model_dump_json()
                )
            ]
        )

    model = FunctionModel(
        triage, profile={"supports_json_schema_output": True, "supports_thinking": True}
    )
    fixture = STUDY
    assert await app.run_fixture_triage(path, model, fixture_path=fixture)


def handoff(store: Store, key: str = "deadline") -> SpecialistHandoff:
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    obligation = ObligationService(store).list_obligations(ctx)[0]
    with store.db.reader() as conn:
        job = conn.execute("SELECT job_id FROM jobs WHERE kind='triage_window'").fetchone()[0]
        epoch = conn.execute(
            "SELECT epoch FROM context_versions WHERE owner_id=?", (ctx.owner_id,)
        ).fetchone()[0]
    event = store.events.get_event(ctx, obligation.evidence[0].source_event_id)
    assert event is not None
    return SpecialistHandoff(
        request_key=key,
        owner_id=ctx.owner_id,
        job_id=JobId(job),
        obligation_id=obligation.obligation_id,
        obligation_revision=obligation.revision,
        owner_epoch=epoch,
        domain=SpecialistDomain.DEADLINE,
        context=ContextRequest(
            condition=ContextCondition.B1,
            connection_ids=(event.connection_id,),
            trigger_event_ids=(event.event_id,),
            cutoff=NOW,
            valid_at=NOW,
        ),
    )


async def test_separate_specialist_mcp_budget_and_completed_replay(tmp_path: Path) -> None:
    path = tmp_path / "workflow.db"
    await seed(path)
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    calls: list[str] = []
    with open_store(path) as store:
        service = NextStepService(store, VirtualClock(NOW), scripted_model(calls))
        request = handoff(store)
        first = await service.prepare(ctx, request)
        assert first.result.status == "needs_context"
        assert first.trace.orchestrator_calls == first.trace.specialist_calls == 2
        assert first.trace.called_tools == ("current_context",)
        assert first.trace.protocol_version and first.trace.budget.calls_used == 5
        assert ObligationService(store).list_obligations(ctx)[0].state.value == "active"
        assert await service.prepare(ctx, request) == first
        assert len(calls) == 4


async def test_wrong_owner_and_forged_citation_fail_closed(tmp_path: Path) -> None:
    path = tmp_path / "denied.db"
    await seed(path)
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    calls: list[str] = []
    with open_store(path) as store:
        service = NextStepService(store, VirtualClock(NOW), scripted_model(calls, forged=True))
        request = handoff(store)
        other = issue_trusted_context(
            OwnerId("owner_other"), TrustedChannel.FIXTURE, RuntimeMode.FIXTURE
        )
        with pytest.raises(PaError) as denied:
            await service.prepare(other, request)
        assert denied.value.category is ErrorCategory.PERMISSION_DENIED and not calls
        with pytest.raises(PaError) as forged:
            await service.prepare(ctx, request)
        assert forged.value.category is ErrorCategory.INVALID_INPUT
        with store.db.reader() as conn:
            assert conn.execute("SELECT count(*) FROM preparations").fetchone()[0] == 0


def test_d5_fixture_command_runs_both_core_workflows_without_a_real_model(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("offline D5 fixture must never build a real model")

    monkeypatch.setattr(app, "build_agent_model", forbidden)
    assert app.main(["fixture", "d5", "--db", str(tmp_path / "d5.db")]) == 0
    report = json.loads(capsys.readouterr().out.split("D5_DEMO ")[-1])
    assert report["deadline_status"] == "needs_context"
    assert report["schedule_status"] == report["repair_state"] == "proposed"
    assert report["episode_calls"] == [5, 5]
    assert report["separate_specialist"] and report["replay_no_new_inference"]
    assert report["correction_invalidates_preparation"] and report["correction_purges_output"]
    assert report["cancellation_retires_obligation"] and report["cancellation_retires_reminder"]
    assert report["schedule_obligation_remains_open"] and report["effects_dispatched"] == 0


async def test_changed_replay_key_payload_and_pending_crash_do_not_reinfer(tmp_path: Path) -> None:
    from pa.core.canonical import payload_hash
    from pa.db.runs import episode_id_for_job

    path = tmp_path / "replay.db"
    await seed(path)
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    calls: list[str] = []
    with open_store(path) as store:
        service = NextStepService(store, VirtualClock(NOW), scripted_model(calls))
        request = handoff(store)
        await service.prepare(ctx, request)
        changed = request.model_copy(
            update={"context": request.context.model_copy(update={"question": "changed"})}
        )
        with pytest.raises(PaError) as conflict:
            await service.prepare(ctx, changed)
        assert conflict.value.category is ErrorCategory.INVALID_INPUT and len(calls) == 4
        with store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO specialist_runs(owner_id,request_key,request_hash,"
                "episode_id,owner_epoch,state)"
                " VALUES (?,?,?,?,?,'pending')",
                (
                    ctx.owner_id,
                    "crashed",
                    payload_hash(request),
                    episode_id_for_job(request.job_id),
                    request.owner_epoch,
                ),
            )
        crash = request.model_copy(update={"request_key": "after-crash"})
        with pytest.raises(PaError) as stopped:
            await service.prepare(ctx, crash)
        assert stopped.value.category is ErrorCategory.BUDGET_EXHAUSTED and len(calls) == 4


async def test_failure_spends_call_and_time_and_crash_resume_fails_closed(tmp_path: Path) -> None:
    from pa.db.runs import EpisodeRepository, episode_id_for_job

    path = tmp_path / "failure.db"
    await seed(path)
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    calls = 0

    def fail(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal calls
        calls += 1
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "synthetic model unavailable")

    with open_store(path) as store:
        request = handoff(store)
        service = NextStepService(store, VirtualClock(NOW), FunctionModel(fail))
        with pytest.raises(PaError) as unavailable:
            await service.prepare(ctx, request)
        assert unavailable.value.category is ErrorCategory.SOURCE_UNAVAILABLE
        budget = EpisodeRepository(store.db).get(ctx, episode_id_for_job(request.job_id))
        assert budget is not None and budget.calls_used == 2 and budget.active_ms_used > 0
        with pytest.raises(PaError) as recovery:
            await service.prepare(ctx, request)
        assert recovery.value.category is ErrorCategory.BUDGET_EXHAUSTED and calls == 1


async def test_cumulative_budget_includes_triage_and_stops_nested_roles(tmp_path: Path) -> None:
    from pa.db.runs import EpisodeRepository, episode_id_for_job

    path = tmp_path / "budget.db"
    await seed(path)
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    calls: list[str] = []
    with open_store(path) as store:
        request = handoff(store)
        with store.writer.transaction() as conn:
            conn.execute("UPDATE episodes SET max_calls=3 WHERE owner_id=?", (ctx.owner_id,))
        with pytest.raises(PaError) as exhausted:
            await NextStepService(store, VirtualClock(NOW), scripted_model(calls)).prepare(
                ctx, request
            )
        assert exhausted.value.category is ErrorCategory.BUDGET_EXHAUSTED
        budget = EpisodeRepository(store.db).get(ctx, episode_id_for_job(request.job_id))
        assert budget is not None and budget.calls_used == 3 and len(calls) == 2
        with store.db.reader() as conn:
            assert conn.execute("SELECT count(*) FROM preparations").fetchone()[0] == 0


async def test_concurrent_requests_cannot_share_an_episode(tmp_path: Path) -> None:
    import asyncio
    import inspect

    path = tmp_path / "concurrent.db"
    await seed(path)
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    entered, release = asyncio.Event(), asyncio.Event()
    calls: list[str] = []
    base = scripted_model(calls)

    async def blocked(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if not entered.is_set():
            entered.set()
            await release.wait()
        assert base.function is not None
        result = base.function(messages, info)
        return await result if inspect.isawaitable(result) else result

    with open_store(path) as store:
        request = handoff(store)
        model = FunctionModel(
            blocked, profile={"supports_thinking": True, "supports_json_schema_output": True}
        )
        service = NextStepService(store, VirtualClock(NOW), model)
        task = asyncio.create_task(service.prepare(ctx, request))
        await asyncio.wait_for(entered.wait(), 5)
        try:
            with pytest.raises(PaError) as competing:
                await service.prepare(ctx, request.model_copy(update={"request_key": "competing"}))
            assert competing.value.category is ErrorCategory.BUDGET_EXHAUSTED
        finally:
            release.set()
        assert (await task).result.status == "needs_context" and len(calls) == 4


async def test_forget_during_inference_discards_output_and_never_resumes(tmp_path: Path) -> None:
    from pa.db.retention import erase_event_body

    path = tmp_path / "forget.db"
    await seed(path)
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    with open_store(path) as store:
        request = handoff(store)

        def erase(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            erase_event_body(store, ctx, request.context.trigger_event_ids[0])
            return ModelResponse(parts=[ToolCallPart("ask_specialist", {}, "handoff")])

        service = NextStepService(store, VirtualClock(NOW), FunctionModel(erase))
        with pytest.raises(PaError):
            await service.prepare(ctx, request)
        with store.db.reader() as conn:
            assert conn.execute("SELECT output_json FROM specialist_runs").fetchone()[0] is None
            assert conn.execute("SELECT count(*) FROM preparations").fetchone()[0] == 0
        with pytest.raises(PaError):
            await service.prepare(ctx, request)


async def test_schedule_constraints_and_non_temporal_condition_cannot_be_forged(
    tmp_path: Path,
) -> None:
    from pa.ops.d5_fixture import seed_d5_workflow

    path = tmp_path / "schedule-pins.db"
    request = await seed_d5_workflow(path, SpecialistDomain.SCHEDULE)
    assert request.schedule is not None
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    calls: list[str] = []
    with open_store(path) as store:
        service = NextStepService(store, VirtualClock(NOW), scripted_model(calls))
        forged = request.model_copy(
            update={"schedule": request.schedule.model_copy(update={"duration_minutes": 90})}
        )
        with pytest.raises(PaError) as denied:
            await service.prepare(ctx, forged)
        assert denied.value.category is ErrorCategory.INVALID_INPUT and not calls
        with store.writer.transaction() as conn:
            conn.execute("DELETE FROM specialist_runs")
        no_temporal = request.model_copy(
            update={
                "context": request.context.model_copy(update={"condition": ContextCondition.B0})
            }
        )
        with pytest.raises(PaError) as condition:
            await service.prepare(ctx, no_temporal)
        assert condition.value.category is ErrorCategory.PERMISSION_DENIED and not calls


async def test_cancellation_invalidates_published_result_and_reminder(tmp_path: Path) -> None:
    from pa.obligations.preparations import PreparationService
    from pa.ops.d5_fixture import cancel_d5_deadline

    path = tmp_path / "cancel.db"
    await seed(path)
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    with open_store(path) as store:
        request = handoff(store)
        publication = await NextStepService(store, VirtualClock(NOW), scripted_model([])).prepare(
            ctx, request
        )
    await cancel_d5_deadline(path)
    with open_store(path) as store:
        obligation = ObligationService(store).get_obligation(ctx, request.obligation_id)
        assert obligation is not None and obligation.state.value == "cancelled"
        assert (
            PreparationService(store, VirtualClock(NOW)).get(
                ctx, publication.preparation.proposal_id
            )
            is None
        )
        with store.db.reader() as conn:
            assert conn.execute("SELECT output_json FROM specialist_runs").fetchone()[0] is None
            assert (
                conn.execute(
                    "SELECT count(*) FROM jobs WHERE kind='obligation_reminder'"
                    " AND state IN ('pending','leased')"
                ).fetchone()[0]
                == 0
            )


async def test_unrelated_source_cannot_replace_the_pinned_job_trigger(tmp_path: Path) -> None:
    from pa.ops.d5_fixture import stage_d5_source

    path = tmp_path / "wrong-trigger.db"
    await seed(path)
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    calls: list[str] = []
    with open_store(path) as store:
        request = handoff(store)
        ref = stage_d5_source(
            store,
            ctx,
            request.context.connection_ids[0],
            "unrelated",
            "Unrelated synthetic source.",
        )
        with store.db.reader() as conn:
            epoch = conn.execute(
                "SELECT epoch FROM context_versions WHERE owner_id=?", (ctx.owner_id,)
            ).fetchone()[0]
        forged = request.model_copy(
            update={
                "owner_epoch": epoch,
                "context": request.context.model_copy(
                    update={"trigger_event_ids": (ref.source_event_id,)}
                ),
            }
        )
        with pytest.raises(PaError) as denied:
            await NextStepService(store, VirtualClock(NOW), scripted_model(calls)).prepare(
                ctx, forged
            )
        assert denied.value.category is ErrorCategory.INVALID_INPUT and not calls


async def test_context_read_time_is_charged_before_the_next_model_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    from pa.agents import runtime
    from pa.db.runs import EpisodeRepository, episode_id_for_job

    path = tmp_path / "context-time.db"
    await seed(path)
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    original = runtime.ContextBuilder

    class SlowContext(original):
        # The specialist path reads context through `build_with_provenance` (D4.13), so the slow
        # read must sit there; on `build` it never ran and the test passed only on slow hosts.
        def build_with_provenance(self, *args: Any, **kwargs: Any) -> Any:
            time.sleep(0.2)
            return super().build_with_provenance(*args, **kwargs)

    monkeypatch.setattr(runtime, "ContextBuilder", SlowContext)
    calls: list[str] = []
    with open_store(path) as store:
        request = handoff(store)
        with store.writer.transaction() as conn:
            conn.execute("UPDATE episodes SET max_active_ms=10 WHERE owner_id=?", (ctx.owner_id,))
        with pytest.raises(PaError) as exhausted:
            await NextStepService(store, VirtualClock(NOW), scripted_model(calls)).prepare(
                ctx, request
            )
        assert exhausted.value.category is ErrorCategory.BUDGET_EXHAUSTED and not calls
        budget = EpisodeRepository(store.db).get(ctx, episode_id_for_job(request.job_id))
        assert budget is not None and budget.calls_used == 1 and budget.active_ms_used >= 200


@pytest.mark.parametrize("drop_queries", [False, True])
async def test_omitting_a_known_busy_appointment_cannot_preserve_a_conflicting_block(
    tmp_path: Path,
    drop_queries: bool,
) -> None:
    from pa.ops.d5_fixture import seed_d5_workflow

    path = tmp_path / "missing-fixed.db"
    request = await seed_d5_workflow(path, SpecialistDomain.SCHEDULE)
    assert request.schedule is not None
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    calls: list[str] = []
    forged = request.model_copy(
        update={"schedule": request.schedule.model_copy(update={"fixed": ()})}
    )
    if drop_queries:
        forged = forged.model_copy(
            update={"context": request.context.model_copy(update={"fact_queries": ()})}
        )
    with open_store(path) as store:
        with pytest.raises(PaError) as denied:
            await NextStepService(store, VirtualClock(NOW), scripted_model(calls)).prepare(
                ctx, forged
            )
        assert denied.value.category is ErrorCategory.INVALID_INPUT and not calls


async def test_conflicting_busy_calendar_abstains_before_model_calls(tmp_path: Path) -> None:
    from datetime import timedelta

    from pa.core.models import FactAuthority, FactDelta, FactOperation, TimeWindow
    from pa.memory.facts import FactService
    from pa.memory.identity import IdentityService
    from pa.ops.d5_fixture import seed_d5_workflow, stage_d5_source

    path = tmp_path / "conflict-busy.db"
    h = await seed_d5_workflow(path, SpecialistDomain.SCHEDULE)
    assert h.schedule is not None
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    calls: list[str] = []
    with open_store(path) as store:
        entity = IdentityService(store, VirtualClock(NOW)).resolve_handle(
            ctx, h.context.connection_ids[0], "fixture_owner_handle"
        )
        assert entity is not None
        ref = stage_d5_source(
            store,
            ctx,
            h.context.connection_ids[0],
            "conflicting-meeting",
            "Synthetic conflicting meeting time.",
        )
        FactService(store, VirtualClock(NOW)).apply(
            ctx,
            FactDelta(
                mutation_key="conflicting-meeting",
                subject_id=entity.entity_id,
                predicate="calendar.meeting",
                operation=FactOperation.ASSERT,
                value=TimeWindow(
                    start=NOW + timedelta(days=1, hours=3),
                    end=NOW + timedelta(days=1, hours=4),
                    uncertain=False,
                ),
                effective=TimeWindow(start=NOW, uncertain=False),
                observed_at=ref.observed_at,
                evidence=(ref,),
                authority=FactAuthority.SOURCE,
                expected_revision=1,
            ),
        )
        with store.db.reader() as conn:
            epoch = conn.execute(
                "SELECT epoch FROM context_versions WHERE owner_id=?", (ctx.owner_id,)
            ).fetchone()[0]
        h = h.model_copy(
            update={
                "owner_epoch": epoch,
                "schedule": h.schedule.model_copy(update={"owner_epoch": epoch, "fixed": ()}),
            }
        )
        with pytest.raises(PaError) as denied:
            await NextStepService(store, VirtualClock(NOW), scripted_model(calls)).prepare(ctx, h)
        assert denied.value.category is ErrorCategory.AMBIGUOUS and not calls


TRAVEL_NOW = datetime(2026, 10, 24, 20, tzinfo=UTC)
EDGE_PRESENT = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe").exists()


async def research_fixture(path: Path, profile: Path) -> SpecialistHandoff:
    from datetime import date

    from pa.browser.driver import FixtureBrowser
    from pa.core.canonical import canonical_json, content_hash, stable_key
    from pa.core.ids import ConnectionId
    from pa.core.models import (
        AnchorProvenance,
        EventKind,
        EvidenceRef,
        FlightSearch,
        JobKind,
        RevisionAuthority,
        SourceEvent,
        TemporalAnchor,
        TemporalPrecision,
    )
    from pa.db.windows import WindowRepository

    def triage(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        from pydantic_ai.messages import UserPromptPart

        prompt = next(
            p.content
            for m in reversed(messages)
            for p in m.parts
            if isinstance(p, UserPromptPart) and isinstance(p.content, str)
        )
        reply = "Vejo voos" in prompt.split("NEW messages:")[-1]
        return ModelResponse(
            parts=[
                TextPart(
                    TriageExtraction(
                        kind=ObligationKind.TRAVEL,
                        commitment=Commitment.TENTATIVE if reply else Commitment.NONE,
                        owner_must_act=reply,
                        when_quote="Natal" if reply else None,
                        destination_quote=None,
                        origin_airport_quote=None,
                        title="Synthetic travel preparation",
                    ).model_dump_json()
                )
            ]
        )

    model = FunctionModel(
        triage, profile={"supports_json_schema_output": True, "supports_thinking": True}
    )
    assert await app.run_fixture_triage(path, model)
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    search = FlightSearch(
        departure_airport="BRU",
        arrival_airport="LIS",
        outbound_date=date(2026, 12, 20),
        max_stops=1,
        max_minor=20000,
    )
    async with FixtureBrowser(profile, VirtualClock(TRAVEL_NOW)) as browser:
        observed = await browser.search_flights(search)
    with open_store(path) as store:
        obligation = ObligationService(store).list_obligations(ctx)[0]
        cid = ConnectionId("conn_fixture_chat")
        connection = store.connections.get_connection(ctx, cid)
        assert connection is not None
        refs: list[EvidenceRef] = []
        for key, record in (("search", search), ("observed", observed)):
            body = canonical_json(record).decode()
            event = SourceEvent(
                event_id=EventId(f"evt_research_{key}"),
                owner_id=ctx.owner_id,
                connection_id=cid,
                connection_generation=1,
                provider_id=f"research_{key}",
                revision="1",
                revision_authority=RevisionAuthority.PROVIDER_ORDERED,
                event_kind=EventKind.MESSAGE,
                provider_principal=connection.provider_principal,
                resource_id="chat_family_demo",
                author_handle=connection.provider_principal,
                observed_at=TRAVEL_NOW,
                anchor=TemporalAnchor(
                    precision=TemporalPrecision.INSTANT,
                    provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                    at=TRAVEL_NOW,
                    zone="Europe/Brussels",
                ),
                content_hash=content_hash(body),
            )
            store.events.record_source_event(ctx, event, body)
            refs.append(
                EvidenceRef(
                    source_event_id=event.event_id,
                    provider_id=event.provider_id,
                    revision=event.revision,
                    observed_at=TRAVEL_NOW,
                    span_start=0,
                    span_end=len(body),
                )
            )
        with store.db.reader() as conn:
            window_id = conn.execute(
                "SELECT window_id FROM obligation_links WHERE owner_id=? AND obligation_id=?",
                (ctx.owner_id, obligation.obligation_id),
            ).fetchone()[0]
            job_id = JobId(
                conn.execute(
                    "SELECT job_id FROM jobs WHERE owner_id=? AND dedupe_key=?",
                    (ctx.owner_id, stable_key(JobKind.TRIAGE_WINDOW, ctx.owner_id, window_id)),
                ).fetchone()[0]
            )
            epoch = conn.execute(
                "SELECT epoch FROM context_versions WHERE owner_id=?", (ctx.owner_id,)
            ).fetchone()[0]
        window = WindowRepository(store.db).get_window(ctx, window_id)
        assert window is not None
        return SpecialistHandoff(
            request_key="travel-options",
            owner_id=ctx.owner_id,
            job_id=job_id,
            obligation_id=obligation.obligation_id,
            obligation_revision=obligation.revision,
            owner_epoch=epoch,
            domain=SpecialistDomain.RESEARCH,
            browser=observed,
            browser_event_id=refs[1].source_event_id,
            flight_search=search,
            flight_search_event_id=refs[0].source_event_id,
            context=ContextRequest(
                condition=ContextCondition.B1,
                connection_ids=(cid,),
                trigger_event_ids=window.event_ids,
                cutoff=TRAVEL_NOW,
                valid_at=TRAVEL_NOW,
                history_exact_ids=tuple(ref.source_event_id for ref in refs),
            ),
        )


@pytest.mark.skipif(not EDGE_PRESENT, reason="installed Edge required for browser observation")
async def test_proactive_travel_reuses_core_and_keeps_booking_open(tmp_path: Path) -> None:
    from pa.core.models import Money, TimeWindow

    path = tmp_path / "travel.db"
    request = await research_fixture(path, tmp_path / "browser")
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    calls: list[str] = []
    with open_store(path) as store:
        request = research_fact(
            store,
            request,
            "calendar.available",
            TimeWindow(
                start=datetime(2026, 12, 20, 8, tzinfo=UTC),
                end=datetime(2026, 12, 20, 18, tzinfo=UTC),
                uncertain=False,
            ),
        )
        request = research_fact(
            store, request, "preference.travel.max_price", Money(amount_minor=16000, currency="EUR")
        )
        result = await NextStepService(
            store, VirtualClock(TRAVEL_NOW), scripted_model(calls)
        ).prepare(ctx, request)
        assert result.result.status == "proposed"
        assert [o.offer_id for o in result.result.offers] == [
            "fixture-direct",
        ]
        assert all(
            o.availability_uncertain and o.baggage and o.fare_conditions
            for o in result.result.offers
        )
        assert set(result.result.source_event_ids) >= {
            request.browser_event_id,
            request.flight_search_event_id,
        }
        obligation = ObligationService(store).get_obligation(ctx, request.obligation_id)
        assert (
            obligation is not None
            and obligation.state.value == "active"
            and obligation.receipt_id is None
        )
        assert len(calls) == 4 and result.trace.called_tools == ("current_context",)


@pytest.mark.skipif(not EDGE_PRESENT, reason="installed Edge required for browser observation")
@pytest.mark.parametrize("mutation", ["offer", "query", "condition"])
async def test_browser_or_search_pins_cannot_be_forged(tmp_path: Path, mutation: str) -> None:
    from pa.core.models import Money

    path = tmp_path / "forged-observation.db"
    request = await research_fixture(path, tmp_path / "browser")
    assert request.browser is not None and request.flight_search is not None
    if mutation == "offer":
        offer = request.browser.offers[0].model_copy(
            update={"price": Money(amount_minor=1, currency="EUR")}
        )
        request = request.model_copy(
            update={
                "browser": request.browser.model_copy(
                    update={"offers": (offer, *request.browser.offers[1:])}
                )
            }
        )
    elif mutation == "query":
        request = request.model_copy(
            update={
                "flight_search": request.flight_search.model_copy(
                    update={"departure_airport": "LIS"}
                )
            }
        )
    else:
        request = request.model_copy(
            update={
                "context": request.context.model_copy(update={"condition": ContextCondition.C0})
            }
        )
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    calls: list[str] = []
    with open_store(path) as store:
        with pytest.raises(PaError) as denied:
            await NextStepService(store, VirtualClock(TRAVEL_NOW), scripted_model(calls)).prepare(
                ctx, request
            )
        assert denied.value.category in {
            ErrorCategory.INVALID_INPUT,
            ErrorCategory.PERMISSION_DENIED,
        }
        assert not calls


def research_fact(
    store: Store, request: SpecialistHandoff, predicate: str, value: Any
) -> SpecialistHandoff:
    from pa.core.canonical import canonical_json
    from pa.core.models import FactAuthority, FactDelta, FactOperation, FactQuery, TimeWindow
    from pa.memory.facts import FactService
    from pa.memory.identity import IdentityService
    from pa.ops.d5_fixture import stage_d5_source

    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    clock = VirtualClock(TRAVEL_NOW)
    cid = request.context.connection_ids[0]
    connection = store.connections.get_connection(ctx, cid)
    assert connection is not None
    entity = IdentityService(store, clock).resolve_handle(ctx, cid, connection.provider_principal)
    assert entity is not None
    ref = stage_d5_source(
        store, ctx, cid, predicate.replace(".", "-"), canonical_json(value).decode()
    )
    FactService(store, clock).apply(
        ctx,
        FactDelta(
            mutation_key=predicate,
            subject_id=entity.entity_id,
            predicate=predicate,
            operation=FactOperation.ASSERT,
            value=value,
            effective=TimeWindow(start=TRAVEL_NOW, uncertain=False),
            observed_at=ref.observed_at,
            evidence=(ref,),
            authority=FactAuthority.OWNER,
            expected_revision=0,
        ),
    )
    with store.db.reader() as conn:
        epoch = conn.execute(
            "SELECT epoch FROM context_versions WHERE owner_id=?", (ctx.owner_id,)
        ).fetchone()[0]
    return request.model_copy(
        update={
            "owner_epoch": epoch,
            "context": request.context.model_copy(
                update={
                    "fact_queries": (
                        *request.context.fact_queries,
                        FactQuery(subject_id=entity.entity_id, predicate=predicate),
                    ),
                }
            ),
        }
    )


@pytest.mark.skipif(not EDGE_PRESENT, reason="installed Edge required")
async def test_research_abstains_without_calendar_availability(tmp_path: Path) -> None:
    path = tmp_path / "no-calendar.db"
    request = await research_fixture(path, tmp_path / "browser")
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    with open_store(path) as store:
        output = await NextStepService(store, VirtualClock(TRAVEL_NOW), scripted_model([])).prepare(
            ctx, request
        )
        assert output.result.status == "needs_context"
        assert "current calendar availability" in output.result.unknown


@pytest.mark.skipif(not EDGE_PRESENT, reason="installed Edge required")
@pytest.mark.parametrize("omit_busy", [False, True])
async def test_research_respects_busy_calendar_and_cannot_omit_known_busy_facts(
    tmp_path: Path, omit_busy: bool
) -> None:
    from pa.core.models import TimeWindow

    path = tmp_path / "busy-calendar.db"
    request = await research_fixture(path, tmp_path / "browser")
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    with open_store(path) as store:
        request = research_fact(
            store,
            request,
            "calendar.available",
            TimeWindow(
                start=datetime(2026, 12, 20, 8, tzinfo=UTC),
                end=datetime(2026, 12, 20, 18, tzinfo=UTC),
                uncertain=False,
            ),
        )
        request = research_fact(
            store,
            request,
            "calendar.meeting",
            TimeWindow(
                start=datetime(2026, 12, 20, 11, tzinfo=UTC),
                end=datetime(2026, 12, 20, 12, tzinfo=UTC),
                uncertain=False,
            ),
        )
        calls: list[str] = []
        if omit_busy:
            request = request.model_copy(
                update={
                    "context": request.context.model_copy(
                        update={
                            "fact_queries": request.context.fact_queries[:1],
                        }
                    )
                }
            )
            with pytest.raises(PaError) as denied:
                await NextStepService(
                    store, VirtualClock(TRAVEL_NOW), scripted_model(calls)
                ).prepare(ctx, request)
            assert denied.value.category is ErrorCategory.INVALID_INPUT and not calls
        else:
            output = await NextStepService(
                store, VirtualClock(TRAVEL_NOW), scripted_model(calls)
            ).prepare(ctx, request)
            assert output.result.status == "needs_context" and output.result.offers == ()
