"""D8.4 / D9.2: the real condition runner drives the actual assistant pipeline per condition.

Every test runs offline: the triage role and the specialist role are scripted
`FunctionModel`s, the effect adapters are the D6 fakes, and the harness owns the world (it reveals
events by observed time and answers scripted owner responses through the real router). The gold
store is used here, on the scoring side only, with the development expectations; the runner under
test never receives it.
"""

from __future__ import annotations

import argparse
import ast
import json
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic_ai import models as ai_models
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pa.actions.adapters import FakeCalendar
from pa.actions.outbox import Outbox
from pa.actions.policy import POLICY_REVISION, spec_for
from pa.agents.llm import build_agent_model
from pa.agents.runtime import PROCEDURE_LABEL
from pa.connectors.fixture_chat import FixtureChat, load_fixture
from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, ObligationId, OwnerId
from pa.core.models import (
    ActionPayload,
    ActionState,
    ApprovalDecisionKind,
    CapabilityId,
    Commitment,
    ContextCondition,
    ObligationKind,
    ObligationState,
    ReceiptPhase,
    SkillOrigin,
    SkillVersion,
    SkillVersionState,
    TriageExtraction,
)
from pa.core.results import ErrorCategory, PaError
from pa.evaluation.conditions import (
    CONDITION_CONFIGS,
    ProcedureKind,
    config_for,
    procedure_ready,
)
from pa.evaluation.gold import GoldStore
from pa.evaluation.harness import (
    MAX_ACTIVE_MS,
    CaseRun,
    CaseStatus,
    RunContext,
    normalised_digest,
    run_case,
)
from pa.evaluation.manifest import (
    ActionPolicy,
    ApprovalStep,
    CaseManifest,
    InitialState,
    ManifestEvent,
    RevealRole,
    Split,
    Workflow,
    load_manifest_file,
)
from pa.evaluation.metrics import PRIMARY_ENDPOINT
from pa.evaluation.provenance import ComponentKind, audit_condition
from pa.evaluation.report import build_report, render_markdown
from pa.evaluation.runner import (
    READY_CONDITIONS,
    OwnerChannelSpec,
    PipelineRunner,
    PlannedAction,
    PlanRequest,
    RunBatch,
    RunnerModels,
    _Captured,
    _Known,
    _probes,
    _provenance,
    owner_channels_from_sources,
    pinned_settings,
    refuse_gold_path,
    run_batch,
    summarise_run,
)
from pa.evaluation.runner import main as runner_main
from pa.evaluation.verifiers import verify_matrix
from pa.ingest.triage_prompt import flatten
from pa.obligations.service import ObligationService
from pa.ops.config import RetrievalProfile, Settings
from pa.ops.d5_fixture import fixture_role_model
from tests.integration.test_procedure_injection import frozen_version

ROOT = Path(__file__).resolve().parents[2]
DEVELOPMENT = ROOT / "sim" / "development"
RUNNER_SOURCE = ROOT / "src" / "pa" / "evaluation" / "runner.py"
CONDITIONS_SOURCE = ROOT / "src" / "pa" / "evaluation" / "conditions.py"
C0, B0, B1, B2, B3 = (
    ContextCondition.C0,
    ContextCondition.B0,
    ContextCondition.B1,
    ContextCondition.B2,
    ContextCondition.B3,
)
ALL = (C0, B0, B1, B2, B3)
MOVE = CapabilityId.CALENDAR_MOVE_EVENT
NOTIFY = CapabilityId.NOTIFY_OWNER
ZERO_HASH = "sha256:" + "0" * 64


# --- scripted models ---------------------------------------------------------------------------


def extraction(
    kind: ObligationKind,
    when: str | None,
    title: str,
    *,
    commitment: Commitment = Commitment.CONFIRMED,
    destination: str | None = None,
) -> TriageExtraction:
    return TriageExtraction(
        kind=kind,
        commitment=commitment,
        owner_must_act=commitment is not Commitment.NONE,
        when_quote=when,
        destination_quote=destination,
        origin_airport_quote=None,
        title=title,
    )


NO_ACTION = extraction(ObligationKind.OTHER, None, "Not a task", commitment=Commitment.NONE)

DEV_RULES: Sequence[tuple[str, TriageExtraction]] = (
    (
        "Tutorial update",
        extraction(ObligationKind.MEETING, "Friday 6 Nov at 10:00", "Tutorial moved"),
    ),
    (
        "data structures report",
        extraction(ObligationKind.DEADLINE, "Friday 20 November", "Data structures report"),
    ),
    ("Invoice FD-1042", extraction(ObligationKind.BILL, "12 November", "Studio invoice")),
    ("Bank notice", NO_ACTION),
    (
        "workshop in Lisbon",
        extraction(
            ObligationKind.TRAVEL,
            "next spring",
            "Lisbon workshop",
            commitment=Commitment.INVITED,
            destination="Lisbon",
        ),
    ),
)


def triage_model(
    rules: Sequence[tuple[str, TriageExtraction]],
    seen: list[str] | None = None,
    *,
    calls: list[int] | None = None,
) -> FunctionModel:
    """Answers by the NEW section of the prompt; records every prompt it was shown."""

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompt = next(
            p.content
            for m in reversed(messages)
            for p in m.parts
            if isinstance(p, UserPromptPart) and isinstance(p.content, str)
        )
        if seen is not None:
            seen.append(prompt)
        if calls is not None:
            calls.append(1)
        new = prompt.split("NEW messages:")[-1]
        chosen = next((value for key, value in rules if key in new), NO_ACTION)
        return ModelResponse(parts=[TextPart(chosen.model_dump_json())])

    return FunctionModel(
        answer, profile={"supports_json_schema_output": True, "supports_thinking": True}
    )


def models(
    seen: list[str] | None = None,
    rules: Sequence[tuple[str, TriageExtraction]] = DEV_RULES,
    *,
    specialist: FunctionModel | None = None,
) -> RunnerModels:
    return RunnerModels(
        triage=triage_model(rules, seen), specialist=specialist or fixture_role_model()
    )


# --- cases -------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def manifests() -> tuple[CaseManifest, ...]:
    return load_manifest_file(DEVELOPMENT / "manifests.json")


@pytest.fixture(scope="module")
def chats(manifests: tuple[CaseManifest, ...]) -> dict[str, FixtureChat]:
    return {
        m.case_id: load_fixture(DEVELOPMENT / "sources" / f"{m.case_id}.json") for m in manifests
    }


def by_id(manifests: Sequence[CaseManifest], case_id: str) -> CaseManifest:
    return next(m for m in manifests if m.case_id == case_id)


def runner_for(
    chats: Mapping[str, FixtureChat],
    runner_models: RunnerModels | None = None,
    **options: Any,
) -> PipelineRunner:
    channels = {case_id: OwnerChannelSpec.from_chat(chat) for case_id, chat in chats.items()}
    options.setdefault("monotonic", ticker())
    return PipelineRunner(runner_models or models(), channels, **options)


def ticker(step: float = 0.005) -> Callable[[], float]:
    """A deterministic active clock: every reading costs `step` seconds, so two runs of the same
    case measure the same durations (real time would put a few ms of noise into `taken_at`)."""
    now = {"t": 0.0}

    def read() -> float:
        now["t"] += step
        return now["t"]

    return read


@dataclass(frozen=True)
class Message:
    provider_message_id: str
    sent_at: str  # ISO with Z
    text: str
    chat_id: str = "chat_syn_group"
    revision: str = "1"
    event_kind: str = "message"
    sender: str = "+00 000 000 021"


def synthetic_case(
    tmp_path: Path,
    messages: Sequence[Message],
    events: Sequence[tuple[str, str, RevealRole, str | None, str]],
    *,
    case_id: str = "syn-01",
    workflow: Workflow = Workflow.STUDY_DEADLINE,
    allowed: tuple[CapabilityId, ...] = (NOTIFY,),
    approvals: tuple[ApprovalStep, ...] = (),
    calendar_ids: tuple[str, ...] = (),
    same_time_order: tuple[RevealRole, ...] | None = None,
    end: datetime = datetime(2026, 11, 20, tzinfo=UTC),
) -> tuple[CaseManifest, FixtureChat]:
    """A small synthetic case. `events` are (event_id, observed_at, role, message id, revision);
    the manifest carries only each message's hash, like the development cases."""
    by_key = {(m.provider_message_id, m.revision): m for m in messages}
    chat_ids = sorted({m.chat_id for m in messages})
    document = {
        "connection_id": f"conn_{case_id}",
        "provider": "fixture_chat",
        "owner_channel": {
            "owner_handle": "+00 000 000 002",
            "control_chat_id": f"chat_{case_id}_owner",
        },
        "chats": [
            {
                "chat_id": chat,
                "selected": True,
                "messages": [
                    {
                        "provider_message_id": m.provider_message_id,
                        "revision": m.revision,
                        "sender_handle": m.sender,
                        "sent_at": m.sent_at,
                        "sender_zone": "Europe/Brussels",
                        "text": m.text,
                        "event_kind": m.event_kind,
                    }
                    for m in messages
                    if m.chat_id == chat
                ],
            }
            for chat in chat_ids
        ],
    }
    path = tmp_path / f"{case_id}.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    manifest_events = []
    for event_id, observed, role, message_id, revision in events:
        at = datetime.fromisoformat(observed)
        if message_id is None:
            manifest_events.append(ManifestEvent(event_id=event_id, observed_at=at, role=role))
        else:
            manifest_events.append(
                ManifestEvent(
                    event_id=event_id,
                    observed_at=at,
                    role=role,
                    provider_message_id=message_id,
                    revision=revision,
                    source_hash=content_hash(by_key[(message_id, revision)].text),
                )
            )
    first = min(e.observed_at for e in manifest_events)
    kwargs: dict[str, Any] = {}
    if same_time_order is not None:
        kwargs["same_time_order"] = same_time_order
    manifest = CaseManifest(
        case_id=case_id,
        family_id=f"fam-{case_id}",
        split=Split.DEVELOPMENT,
        persona_id="persona_syn",
        workflow=workflow,
        history_world_id="world-syn",
        dependency_group_id=f"grp-{case_id}",
        start=first - timedelta(hours=1),
        end=end,
        cutoff=first,
        events=tuple(manifest_events),
        initial_state=InitialState(calendar_event_ids=calendar_ids),
        action_policy=ActionPolicy(allowed_capabilities=allowed, approval_script=approvals),
        fixture_version="syn-1",
        seed=1,
        analysis_version="analysis-1",
        **kwargs,
    )
    return manifest, load_fixture(path)


def one_run(
    tmp_path: Path,
    manifest: CaseManifest,
    chat: FixtureChat,
    runner: PipelineRunner,
    condition: ContextCondition = B3,
) -> CaseRun:
    return run_case(manifest, condition, runner, workdir=tmp_path / "runs", chat=chat)


def comparable_digest(run: CaseRun) -> str:
    """The run's final world with allocated identifiers renumbered and payload hashes masked.

    `CaseRun.snapshot_digest` keeps payload hashes, and a payload carries the obligation's random
    ID, so it differs between two runs of the very same case. The mask is local to this test."""
    final = run.final_snapshot
    assert final is not None
    masked = final.model_copy(
        update={
            "actions": tuple(
                a.model_copy(
                    update={
                        "payload_hash": ZERO_HASH,
                        "approved_hash": None if a.approved_hash is None else ZERO_HASH,
                    }
                )
                for a in final.actions
            ),
            "receipts": tuple(
                r.model_copy(update={"payload_hash": ZERO_HASH}) for r in final.receipts
            ),
        }
    )
    return normalised_digest(masked)


def notices(run: CaseRun) -> list[Any]:
    final = run.final_snapshot
    assert final is not None
    return [a for a in final.actions if a.capability == NOTIFY.value]


# --- acceptance 1: one family end to end under each condition ----------------------------------


def test_the_deadline_family_runs_end_to_end_through_the_real_pipeline_under_every_condition(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    c02 = by_id(manifests, "dev-c02")
    batch = run_batch(
        [c02], ALL, runner_for(chats), workdir=tmp_path / "runs", chats=chats, order_seed=3
    )
    assert [r.condition for r in batch.runs] == list(batch.order["dev-c02"])
    assert {r.condition for r in batch.runs} == set(ALL)
    digests = set()
    for run in batch.runs:
        assert run.status is CaseStatus.COMPLETED, (run.condition, run.failure_reason)
        final = run.final_snapshot
        assert final is not None
        # detection: one evidenced deadline obligation, cited from the revealed source event
        (obligation,) = final.obligations
        assert obligation.kind is ObligationKind.DEADLINE
        assert obligation.evidence[0].source_event_id == run.event_map["ev-0001"]
        # a prepared next step reached the owner through the effects gateway, once
        (notice,) = notices(run)
        assert notice.state is ActionState.CONFIRMED
        assert notice.obligation_id == obligation.obligation_id
        assert [r.phase for r in final.receipts if r.action_id == notice.action_id] == [
            ReceiptPhase.ACCEPTED
        ]
        # the closed-over run record: calls and tokens come from the stored run outcomes
        assert run.llm_calls == sum(r.model_calls for r in final.runs) + 2  # the specialist's two
        assert all(r.input_tokens is not None for r in final.runs)
        assert run.active_ms >= 0 and run.queue_delay_ms >= 60_000
        # every model call has a captured request, and each is clean for its condition
        assert len(run.provenance) == run.llm_calls
        assert {s.stage for s in run.provenance} == {
            "triage",
            "specialist",
        }  # AD-37: no orchestrator
        for stage in run.provenance:
            assert stage.condition is run.condition
            assert audit_condition(run.condition, stage) == ()
        digests.add(comparable_digest(run))
    # the scripted models answer identically, so the world each condition built is identical
    assert len(digests) == 1


FOUR = ("dev-c01", "dev-c02", "dev-c03", "dev-c04")  # the scripted rules below fit these four


def test_the_runs_are_scored_by_the_existing_metrics(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    """Scoring is the evaluator's side: it loads the visible development gold, the runner never."""
    golds = GoldStore.development(DEVELOPMENT).all()
    manifests = tuple(m for m in manifests if m.case_id in FOUR)
    assert len(manifests) == 4
    runner = runner_for(chats)
    batch = run_batch(manifests, ALL, runner, workdir=tmp_path / "runs", chats=chats, order_seed=5)
    assert len(batch.runs) == 20 and not batch.halted
    assert all(r.status is CaseStatus.COMPLETED for r in batch.runs), [
        (r.case_id, r.condition.value, r.failure_reason) for r in batch.runs if not r.valid
    ]
    verdicts = verify_matrix(manifests, golds, batch.runs, ALL)
    report = build_report(verdicts, ALL, not_admitted=batch.not_admitted)
    for row in report.conditions:
        assert (row.planned, row.executed, row.valid, row.failed) == (4, 4, 4, 0)
        assert row.contaminated == 0 and row.contamination_violations == 0
        assert PRIMARY_ENDPOINT in row.metrics
    # Shared triage predicts one obligation per case under every condition. None matches its
    # gold yet: triage keeps the source's own wording ("Friday 20 November") as an uncertain
    # label and nothing resolves it to a day, which the matcher's `due_day` needs (open item).
    for condition in ALL:
        mine = [v for v in verdicts if v.condition is condition]
        assert [v.predictions for v in mine] == [1, 1, 1, 1], condition
    assert len(batch.summaries) == 20


def test_the_condition_table_is_the_plan_24_4_matrix() -> None:
    expected = {
        C0: (False, False, False, ProcedureKind.NONE),
        B0: (True, True, False, ProcedureKind.AUTHORED),
        B1: (True, True, True, ProcedureKind.AUTHORED),
        B2: (True, True, False, ProcedureKind.LEARNED),
        B3: (True, True, True, ProcedureKind.LEARNED),
    }
    assert set(CONDITION_CONFIGS) == set(expected)
    for condition, (history, profile, temporal, procedure) in expected.items():
        config = config_for(condition)
        assert config.condition is condition
        assert (
            config.historical_retrieval,
            config.frozen_profile,
            config.temporal_projection,
            config.procedure,
        ) == (history, profile, temporal, procedure)


def test_a_condition_difference_comes_from_configuration_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runner has no branch on a condition name; configuration decides what a request holds.

    A history world: an earlier message in the same connection answers the later trigger's
    subject. B conditions retrieve it, C0 does not. Handing B1 the C0 configuration makes the
    B1 run build exactly what C0 builds, which only holds if configuration is the sole switch."""
    manifest, chat = synthetic_case(
        tmp_path,
        [
            Message(
                "m-old",
                "2026-11-02T08:00:00Z",
                "Course note: the syllabus report template uses the IEEE layout.",
                chat_id="chat_syn_notes",
            ),
            Message(
                "m-new",
                "2026-11-04T09:00:00Z",
                "The syllabus report is due Friday 20 November, upload it to the portal.",
            ),
        ],
        [
            ("ev-0001", "2026-11-02T08:00:00+00:00", RevealRole.SOURCE_ARRIVAL, "m-old", "1"),
            ("ev-0002", "2026-11-04T09:00:00+00:00", RevealRole.SOURCE_ARRIVAL, "m-new", "1"),
        ],
    )
    rules = (
        (
            "syllabus report is due",
            extraction(ObligationKind.DEADLINE, "Friday 20 November", "syllabus report"),
        ),
    )

    def run_with(condition: ContextCondition, label: str) -> CaseRun:
        runner = runner_for({manifest.case_id: chat}, models(rules=rules))
        return run_case(manifest, condition, runner, workdir=tmp_path / label, chat=chat)

    c0 = run_with(C0, "c0")
    b0 = run_with(B0, "b0")
    assert c0.status is b0.status is CaseStatus.COMPLETED, (c0.failure_reason, b0.failure_reason)

    def specialist_history(run: CaseRun) -> int:
        """Historical evidence found in what the specialist's requests actually contained."""
        refs = {
            c.ref
            for s in run.provenance
            if s.stage == "specialist"
            for c in s.components
            if c.kind is ComponentKind.HISTORICAL_EVIDENCE
        }
        return len(refs)

    assert specialist_history(c0) == 0
    assert specialist_history(b0) == 1  # the older note, outside the trigger window
    old = b0.event_map["ev-0001"]
    assert any(
        c.ref == old and c.kind is ComponentKind.HISTORICAL_EVIDENCE
        for s in b0.provenance
        for c in s.components
    )
    for run in (c0, b0):
        for stage in run.provenance:
            assert audit_condition(run.condition, stage) == ()

    # B1 given the C0 configuration builds what C0 builds: configuration is the only switch.
    import pa.evaluation.runner as runner_module

    real_config_for = runner_module.config_for
    monkeypatch.setattr(
        runner_module,
        "config_for",
        lambda condition: real_config_for(C0 if condition is B1 else condition),
    )
    forced = run_with(B1, "forced")
    assert comparable_digest(forced) == comparable_digest(c0)
    assert specialist_history(forced) == 0


def test_the_runner_branches_on_no_condition_name() -> None:
    """Static guard for 'configuration only': no `ContextCondition.<MEMBER>` and no condition
    literal appears in the runner's logic (the table lives in conditions.py)."""
    tree = ast.parse(RUNNER_SOURCE.read_text(encoding="utf-8"))
    members = {m.name for m in ContextCondition}
    literals = {m.value for m in ContextCondition}
    offenders: list[str] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "ContextCondition"
            and node.attr in members
        ):
            offenders.append(f"ContextCondition.{node.attr}")
        if isinstance(node, ast.Constant) and node.value in literals:
            offenders.append(repr(node.value))
    assert offenders == []


# --- acceptance 2: isolation between runs ------------------------------------------------------


def test_state_written_in_one_condition_is_invisible_in_the_next(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    """A deliberate marker: a row, a file and a provider log entry made during one condition's
    run must not exist when the next condition starts, on the same runner instance."""
    from pa.memory.identity import IdentityService

    c02 = by_id(manifests, "dev-c02")
    inner = runner_for(chats)
    seen_at_start: list[tuple[str, list[str], list[str]]] = []

    def marking_runner(
        ctx: RunContext, store: Any, clock: Any, revealed: Any, condition: ContextCondition, /
    ) -> Any:
        directory = store.db.path.parent
        if ctx.step == 0:
            with store.db.reader() as conn:
                entities = [
                    r[0] for r in conn.execute("SELECT display_name FROM entities").fetchall()
                ]
            seen_at_start.append(
                (
                    condition.value,
                    entities,
                    sorted(p.name for p in directory.parent.glob("*/marker.txt")),
                )
            )
        report = inner(ctx, store, clock, revealed, condition)
        if ctx.step == 0:
            IdentityService(store, clock).create_entity(ctx.trusted, f"marker-{condition.value}")
            (directory / "marker.txt").write_text(condition.value, encoding="utf-8")
        return report

    runs = [
        run_case(c02, condition, marking_runner, workdir=tmp_path / "runs", chat=chats["dev-c02"])
        for condition in (B2, C0, B3)
    ]
    assert all(r.status is CaseStatus.COMPLETED for r in runs), [r.failure_reason for r in runs]
    # each run saw no entity and no marker file from any earlier condition
    assert [(c, e) for c, e, _ in seen_at_start] == [("B2", []), ("C0", []), ("B3", [])]
    assert all(len({a for a in found}) <= 1 for _, _, found in seen_at_start)
    assert (tmp_path / "runs" / "dev-c02__B2__s2" / "marker.txt").read_text() == "B2"
    assert (tmp_path / "runs" / "dev-c02__C0__s2" / "marker.txt").read_text() == "C0"
    # the provider side was fresh too: each run's owner channel shows only its own notice
    for run in runs:
        assert run.provider_effects is not None and len(run.provider_effects) == 1
    # and the runner recorded a passed reset check for every run
    assert [(c.condition, c.clean) for c in inner.reset_checks] == [
        (B2, True),
        (C0, True),
        (B3, True),
    ]


def test_a_dirty_store_at_the_start_of_a_run_fails_the_reset_check_not_the_suite(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    from pa.memory.identity import IdentityService

    inner = runner_for(chats)

    def leaking_runner(
        ctx: RunContext, store: Any, clock: Any, revealed: Any, condition: ContextCondition, /
    ) -> Any:
        if ctx.step == 0:
            IdentityService(store, clock).create_entity(ctx.trusted, "left behind")
        return inner(ctx, store, clock, revealed, condition)

    run = run_case(
        by_id(manifests, "dev-c02"),
        B0,
        leaking_runner,
        workdir=tmp_path / "runs",
        chat=chats["dev-c02"],
    )
    assert run.status is CaseStatus.FAILED
    assert run.failure_reason == ErrorCategory.INVALID_INPUT.value
    assert [c.clean for c in inner.reset_checks] == [False]


def test_the_runner_object_keeps_no_state_between_runs(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    c02 = by_id(manifests, "dev-c02")
    reused = runner_for(chats)
    first = run_case(c02, B1, reused, workdir=tmp_path / "a", chat=chats["dev-c02"])
    second = run_case(c02, B1, reused, workdir=tmp_path / "b", chat=chats["dev-c02"])
    fresh = run_case(c02, B1, runner_for(chats), workdir=tmp_path / "c", chat=chats["dev-c02"])
    assert comparable_digest(first) == comparable_digest(second) == comparable_digest(fresh)
    assert second.provider_effects is not None and len(second.provider_effects) == 1


# --- acceptance 3: virtual reveal --------------------------------------------------------------


def test_an_event_revealed_later_is_invisible_to_a_decision_made_before_its_observed_time(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    c03 = by_id(manifests, "dev-c03")
    seen: list[str] = []
    run = one_run(tmp_path, c03, chats["dev-c03"], runner_for(chats, models(seen)), condition=B3)
    assert run.status is CaseStatus.COMPLETED, run.failure_reason
    invoice = next(i for i, p in enumerate(seen) if "Invoice FD-1042" in p)
    bank = next(i for i, p in enumerate(seen) if "Bank notice" in p)
    assert invoice < bank
    # the bank notice (observed 11 Nov) is in no request made before that time
    assert all("Bank notice" not in p for p in seen[:bank])
    assert all("Bank notice" not in p for p in seen if "Invoice FD-1042" in p)
    # the stores agree: at the step that revealed the invoice only the invoice was staged
    first, *_, last = run.snapshots
    assert len(first.event_ids) == 1 and len(last.event_ids) == 2
    assert run.steps[0].revealed_event_ids == ("ev-0001",)
    assert run.steps[-1].revealed_event_ids == ("ev-0003",)
    assert run.steps[-1].started_at >= datetime(2026, 11, 11, 9, tzinfo=UTC)


def test_the_documented_tie_order_is_respected_by_the_real_pipeline(tmp_path: Path) -> None:
    """A correction and a new arrival at the same instant: the correction is staged and shown to
    triage first (plan 15.1). A case that declares the reverse order gets the reverse."""
    messages = [
        Message(
            "m1", "2026-11-04T08:00:00Z", "Report due Friday 20 November (draft).", revision="1"
        ),
        Message(
            "m1",
            "2026-11-04T08:30:00Z",
            "CORRECTION report due Friday 27 November.",
            revision="2",
            event_kind="edit",
        ),
        Message("m2", "2026-11-04T08:30:00Z", "ARRIVAL please also add references."),
    ]
    events = [
        ("ev-0001", "2026-11-04T08:00:00+00:00", RevealRole.SOURCE_ARRIVAL, "m1", "1"),
        ("ev-0002", "2026-11-04T08:30:00+00:00", RevealRole.SOURCE_ARRIVAL, "m2", "1"),
        ("ev-0003", "2026-11-04T08:30:00+00:00", RevealRole.SOURCE_CORRECTION, "m1", "2"),
    ]
    rules = (("CORRECTION", extraction(ObligationKind.DEADLINE, "Friday 27 November", "Report")),)

    def order_of(label: str, **kwargs: Any) -> tuple[list[str], CaseRun]:
        manifest, chat = synthetic_case(tmp_path / label, messages, events, **kwargs)
        seen: list[str] = []
        runner = runner_for({manifest.case_id: chat}, models(seen, rules))
        run = run_case(manifest, B0, runner, workdir=tmp_path / label / "runs", chat=chat)
        assert run.status is CaseStatus.COMPLETED, run.failure_reason
        # the last triage prompt covers the 08:30 batch
        new = seen[-1].split("NEW messages:")[-1]
        positions = {tag: new.find(tag) for tag in ("CORRECTION", "ARRIVAL")}
        return [t for t, _ in sorted(positions.items(), key=lambda kv: kv[1])], run

    (tmp_path / "default").mkdir()
    (tmp_path / "reversed").mkdir()
    default_order, default_run = order_of("default")
    assert default_order == ["CORRECTION", "ARRIVAL"]
    assert default_run.steps[-1].revealed_event_ids == ("ev-0003", "ev-0002")
    reversed_order, _ = order_of(
        "reversed",
        same_time_order=(
            RevealRole.SOURCE_ARRIVAL,
            RevealRole.SOURCE_CORRECTION,
            RevealRole.OWNER_CONTROL,
            RevealRole.DUE_WORK,
        ),
    )
    assert reversed_order == ["ARRIVAL", "CORRECTION"]


def test_the_clock_moves_only_by_the_timeline_and_an_event_due_during_inference_waits(
    tmp_path: Path,
) -> None:
    """An event observed 30 s after the source arrives while the step is busy for 90 s: it is
    revealed after the step, with its own observed time, never inside the decision."""
    messages = [Message("m1", "2026-11-04T09:00:00Z", "Report due Friday 20 November.")]
    events = [
        ("ev-0001", "2026-11-04T09:00:00+00:00", RevealRole.SOURCE_ARRIVAL, "m1", "1"),
        ("ev-0002", "2026-11-04T09:00:30+00:00", RevealRole.DUE_WORK, None, "1"),
    ]
    manifest, chat = synthetic_case(tmp_path, messages, events)
    ticks = {"now": 0.0}

    def monotonic() -> float:
        ticks["now"] += 30.0  # every reading costs 30 s of active time
        return ticks["now"]

    rules = (("Report due", extraction(ObligationKind.DEADLINE, "Friday 20 November", "Report")),)
    runner = runner_for({manifest.case_id: chat}, models(rules=rules), monotonic=monotonic)
    run = run_case(manifest, B0, runner, workdir=tmp_path / "runs", chat=chat)
    assert run.status is CaseStatus.COMPLETED, run.failure_reason
    first, second = run.steps[0], run.steps[1]
    assert first.revealed_event_ids == ("ev-0001",)
    assert second.revealed_event_ids == ("ev-0002",)
    # the second step starts after the first one's wait and active time, not at 09:00:30
    assert second.started_at == first.ended_at
    assert second.started_at > datetime(2026, 11, 4, 9, 0, 30, tzinfo=UTC)
    assert first.active_ms > 0 and first.queue_delay_ms == 60_000
    assert run.snapshots[0].obligations  # decided on what was visible when the step began
    final = run.final_snapshot
    assert final is not None
    # writes carry the step's own time, which never runs ahead of what the harness reported
    assert all(o.created_at <= run.ended_at for o in final.obligations)


# --- acceptance 4: gold isolation --------------------------------------------------------------


EVALUATION = ROOT / "src" / "pa" / "evaluation"
FORBIDDEN = frozenset(
    {
        "pa.evaluation.gold",
        "pa.evaluation.verifiers",
        "pa.evaluation.splits",
        "pa.evaluation.metrics",
        "pa.evaluation.analysis",
        "pa.evaluation.report",
        "pa.evaluation.score",
        "pa.evaluation.__main__",
    }
)


def evaluation_imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names if a.name.startswith("pa.evaluation")}
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                raise AssertionError("evaluation modules import absolutely")
            module = node.module or ""
            if module == "pa.evaluation":
                found |= {f"pa.evaluation.{a.name}" for a in node.names}
            elif module.startswith("pa.evaluation."):
                found.add(module)
    return found


def import_closure(module: str) -> set[str]:
    seen: set[str] = set()
    todo = [module]
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        path = EVALUATION / (name.removeprefix("pa.evaluation.") + ".py")
        if path.is_file():
            todo.extend(evaluation_imports(path))
    return seen


def test_the_runner_cannot_import_the_gold_store_or_any_scorer() -> None:
    for module in ("pa.evaluation.runner", "pa.evaluation.conditions"):
        closure = import_closure(module)
        assert FORBIDDEN.isdisjoint(closure), sorted(closure & FORBIDDEN)
    for path in (RUNNER_SOURCE, CONDITIONS_SOURCE):
        source = path.read_text(encoding="utf-8")
        for name in ("CaseGold", "GoldStore", "GoldExpectation", "load_gold", "GOLD_ROOT"):
            assert name not in source, (path.name, name)


def test_importing_the_runner_in_a_fresh_process_loads_no_gold_module() -> None:
    code = (
        "import sys, pa.evaluation.runner, pa.evaluation.conditions;"
        "bad = sorted(m for m in sys.modules if m.startswith('pa.evaluation.') and "
        "m.split('.')[2] in {'gold','verifiers','splits','metrics','analysis','report','score'});"
        "print(bad); raise SystemExit(1 if bad else 0)"
    )
    done = subprocess.run(  # noqa: S603  # fixed arguments, this interpreter
        [sys.executable, "-c", code], capture_output=True, text=True, check=False, timeout=120
    )
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_run_command_of_the_package_entry_point_loads_no_gold_or_scorer_module() -> None:
    code = (
        "import runpy, sys\n"
        "sys.argv = ['pa.evaluation', 'run', '--help']\n"
        "try:\n"
        "    runpy.run_module('pa.evaluation', run_name='__main__')\n"
        "except SystemExit:\n"
        "    pass\n"
        "bad = sorted(m for m in sys.modules if m.startswith('pa.evaluation.') and "
        "m.split('.')[2] in {'gold','verifiers','splits','metrics','analysis','report','score'})\n"
        "print(bad)\n"
        "raise SystemExit(1 if bad else 0)\n"
    )
    done = subprocess.run(  # noqa: S603  # fixed arguments, this interpreter
        [sys.executable, "-c", code], capture_output=True, text=True, check=False, timeout=120
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "--ollama-url" in done.stdout  # the help of `run` was really printed


def test_a_runner_given_a_gold_path_refuses_it(tmp_path: Path) -> None:
    with pytest.raises(PaError) as caught:
        refuse_gold_path(DEVELOPMENT / "expected.json")
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    with pytest.raises(PaError):
        refuse_gold_path(DEVELOPMENT)  # holds expected.json
    refuse_gold_path(DEVELOPMENT / "sources")
    refuse_gold_path(DEVELOPMENT / "manifests.json")
    with pytest.raises(PaError):
        owner_channels_from_sources(DEVELOPMENT, ["dev-c01"])
    with pytest.raises(PaError):
        refuse_gold_path(tmp_path / "private" / "gold")
    channels = owner_channels_from_sources(DEVELOPMENT / "sources", ["dev-c01", "dev-c02"])
    for case_id, spec in channels.items():
        # the file's own value, whatever a later family set it to
        assert spec.handle == load_fixture(DEVELOPMENT / "sources" / f"{case_id}.json").owner_handle
    assert not hasattr(channels["dev-c01"], "messages")  # no future message travels with it


def test_the_run_command_refuses_a_gold_path_before_any_model_is_built(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = runner_main(
        [
            "run",
            str(tmp_path / "runs"),
            "--manifests",
            str(DEVELOPMENT / "manifests.json"),
            "--sources",
            str(DEVELOPMENT),
        ]
    )
    assert code == 1
    assert "gold" in capsys.readouterr().out
    code = runner_main(
        [
            "run",
            str(tmp_path / "runs"),
            "--manifests",
            str(DEVELOPMENT / "expected.json"),
            "--sources",
            str(DEVELOPMENT / "sources"),
        ]
    )
    assert code == 1


def test_the_run_command_is_reachable_from_the_package_and_validates_before_any_model(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from pa.evaluation.__main__ import main as package_main

    arguments = [
        "run",
        str(tmp_path / "runs"),
        "--manifests",
        str(DEVELOPMENT / "manifests.json"),
        "--sources",
        str(DEVELOPMENT / "sources"),
    ]
    assert package_main([*arguments, "--conditions", "C0,Z9"]) == 1
    assert "unknown condition" in capsys.readouterr().out
    assert package_main([*arguments[:-1], str(DEVELOPMENT)]) == 1
    assert "gold" in capsys.readouterr().out


def test_a_run_record_holds_no_gold(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    golds = GoldStore.development(DEVELOPMENT).all()
    batch = run_batch(
        [by_id(manifests, "dev-c02")],
        (C0, B3),
        runner_for(chats),
        workdir=tmp_path / "runs",
        chats=chats,
    )
    text = batch.model_dump_json()
    for gold in golds:
        if gold.primary is not None:
            assert gold.primary.matcher_id not in text
        assert "required_receipt" not in text and "legal_slots" not in text
        assert "closure_origin" not in text and "latest_useful_detection_at" not in text


# --- acceptance 5: budgets ---------------------------------------------------------------------


def test_an_episode_over_its_time_budget_is_recorded_as_such_not_crashed(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    ticks = {"now": 0.0}

    def monotonic() -> float:
        ticks["now"] += MAX_ACTIVE_MS / 1000 + 10  # each reading is already past the cap
        return ticks["now"]

    c02 = by_id(manifests, "dev-c02")
    batch = run_batch(
        [c02],
        (C0, B3),
        runner_for(chats, monotonic=monotonic),
        workdir=tmp_path / "runs",
        chats=chats,
    )
    assert len(batch.runs) == 2
    for run in batch.runs:
        assert run.status is CaseStatus.BUDGET_EXHAUSTED
        assert run.failure_stage == "runner"
        assert run.failure_reason is not None
        assert not run.valid
        # the failed step still reports what it cost: the call, its time and its request
        assert run.llm_calls == 1 and len(run.provenance) == 1
        assert run.active_ms >= MAX_ACTIVE_MS
        assert run.overrun_ms > 0
    # it stays in the denominator: planned, executed, failed - never dropped
    verdicts = verify_matrix([c02], GoldStore.development(DEVELOPMENT).all(), batch.runs, (C0, B3))
    report = build_report(verdicts, (C0, B3))
    assert [(r.planned, r.executed, r.valid, r.failed) for r in report.conditions] == [
        (1, 1, 0, 1),
        (1, 1, 0, 1),
    ]


def test_a_specialist_that_keeps_reading_stops_at_its_own_limits_and_is_recorded_not_crashed(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    """A triage that needs two repairs (3 calls) and a specialist that keeps reading the context:
    the specialist's own request and tool limits stop it at its fifth call, so the run ends at 8
    calls as a typed `budget_exhausted` record, not a crash. This exercises the specialist's own
    limits; the shared 8-call episode cap is proven by the planner budget tests in
    `test_planner_role.py` (`test_the_planner_never_takes_the_eighth_call_past_the_cap`)."""
    calls = {"triage": 0}

    def flaky_triage(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        calls["triage"] += 1
        if calls["triage"] <= 2:
            return ModelResponse(parts=[TextPart("{not json")])
        value = extraction(ObligationKind.DEADLINE, "Friday 20 November", "Report")
        return ModelResponse(parts=[TextPart(value.model_dump_json())])

    base = fixture_role_model()

    def greedy(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        from pydantic_ai.messages import ToolCallPart, ToolReturnPart

        reads = [
            p
            for m in messages
            for p in m.parts
            if isinstance(p, ToolReturnPart) and p.tool_name == "current_context"
        ]
        if len(reads) < 5:
            return ModelResponse(parts=[ToolCallPart("current_context", {}, f"read-{len(reads)}")])
        assert base.function is not None
        return cast(ModelResponse, base.function(messages, info))  # a synchronous script

    runner_models = RunnerModels(
        triage=FunctionModel(
            flaky_triage, profile={"supports_json_schema_output": True, "supports_thinking": True}
        ),
        specialist=FunctionModel(
            greedy, profile={"supports_json_schema_output": True, "supports_thinking": True}
        ),
    )
    run = run_case(
        by_id(manifests, "dev-c02"),
        B1,
        runner_for(chats, runner_models),
        workdir=tmp_path / "runs",
        chat=chats["dev-c02"],
    )
    assert run.status is CaseStatus.BUDGET_EXHAUSTED, (run.status, run.failure_reason)
    assert run.failure_reason == ErrorCategory.BUDGET_EXHAUSTED.value
    assert run.final_snapshot is not None  # the run record still exists
    assert not run.valid
    # the eight calls that were made are in the record, each with its captured request
    assert run.llm_calls == 8 and len(run.provenance) == 8
    assert [e.llm_calls for e in run.episodes] == [8]
    assert {s.stage for s in run.provenance} >= {"triage", "specialist"}
    for stage in run.provenance:
        assert audit_condition(run.condition, stage) == ()


def test_a_model_that_is_unavailable_fails_the_case_with_its_category(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    from pydantic_ai.exceptions import ModelAPIError

    def down(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise ModelAPIError("scripted", "the model is not running")

    runner_models = RunnerModels(
        triage=FunctionModel(down, profile={"supports_json_schema_output": True}),
        specialist=fixture_role_model(),
    )
    run = run_case(
        by_id(manifests, "dev-c02"),
        B0,
        runner_for(chats, runner_models),
        workdir=tmp_path / "runs",
        chat=chats["dev-c02"],
    )
    assert run.status is CaseStatus.FAILED
    assert run.failure_reason == ErrorCategory.SOURCE_UNAVAILABLE.value
    assert run.final_snapshot is not None and not run.final_snapshot.obligations
    assert run.llm_calls == 1 and len(run.provenance) == 1  # the attempt is counted and audited


def test_a_window_the_model_judges_not_actionable_creates_nothing(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    runner = runner_for(chats, models(rules=()))  # every window answers "no obligation"
    run = one_run(tmp_path, by_id(manifests, "dev-c02"), chats["dev-c02"], runner, condition=B0)
    assert run.status is CaseStatus.COMPLETED
    final = run.final_snapshot
    assert final is not None and not final.obligations and not final.actions
    assert run.llm_calls == 1 and len(run.provenance) == 1  # only triage ran; no specialist


# --- the approval loop through the real gateway ------------------------------------------------


def calendar_planner(request: PlanRequest) -> Sequence[PlannedAction]:
    """A trusted planner (the seam D3.15 fills): move the case's calendar event to a slot."""
    ids = request.view.initial_state.calendar_event_ids
    if request.obligation.kind is not ObligationKind.MEETING or not ids:
        return ()
    event = request.calendar_readback(ids[0])
    assert event is not None
    spec = spec_for(MOVE)
    payload = ActionPayload(
        owner_id=request.trusted.owner_id,
        capability=MOVE,
        capability_version=spec.capability_version,
        payload_schema_version=spec.payload_schema_version,
        target="primary",
        arguments={
            "calendar_id": "primary",
            "event_id": ids[0],
            "etag": event.etag,
            "title": "Planned work block",
            "start": "2026-11-06T09:00:00Z",
            "end": "2026-11-06T10:00:00Z",
        },
        obligation_id=ObligationId(request.obligation.obligation_id),
        obligation_revision=request.obligation.revision,
        policy_revision=POLICY_REVISION,
    )
    return (
        PlannedAction(
            payload=payload,
            intent_key=f"move:{request.obligation.obligation_id}:{request.obligation.revision}",
            target_connection_id=ConnectionId("conn_eval_calendar"),
        ),
    )


OWNER = "+00 000 000 002"
MEETING_RULES = (
    ("Move the review", extraction(ObligationKind.MEETING, "Friday 6 Nov at 10:00", "Review")),
)


def owner_meeting_case(tmp_path: Path, *, approve: bool = True) -> tuple[CaseManifest, FixtureChat]:
    """The owner's own message about a meeting, so the obligation is confirmed (active), with the
    scripted owner approving the move five minutes after the first message."""
    return synthetic_case(
        tmp_path,
        [
            Message(
                "m-meet",
                "2026-11-03T08:00:00Z",
                "Move the review to Friday 6 Nov at 10:00 please.",
                sender=OWNER,
            )
        ],
        [
            ("ev-0001", "2026-11-03T08:00:00+00:00", RevealRole.SOURCE_ARRIVAL, "m-meet", "1"),
            ("ev-0002", "2026-11-03T08:05:00+00:00", RevealRole.OWNER_CONTROL, None, "1"),
            ("ev-0003", "2026-11-05T12:00:00+00:00", RevealRole.DUE_WORK, None, "1"),
        ],
        workflow=Workflow.SCHEDULE_CHANGE,
        allowed=(MOVE, NOTIFY),
        calendar_ids=("cal_syn_review",),
        approvals=(
            (
                ApprovalStep(
                    capability=MOVE,
                    decision=ApprovalDecisionKind.APPROVE,
                    at=datetime(2026, 11, 3, 8, 5, tzinfo=UTC),
                ),
            )
            if approve
            else ()
        ),
    )


def test_a_calendar_move_waits_for_the_owner_and_only_the_receipt_closes_the_meeting(
    tmp_path: Path,
) -> None:
    manifest, chat = owner_meeting_case(tmp_path)
    runner = runner_for(
        {manifest.case_id: chat}, models(rules=MEETING_RULES), planners=(calendar_planner,)
    )
    run = one_run(tmp_path, manifest, chat, runner, condition=B3)
    assert run.status is CaseStatus.COMPLETED, run.failure_reason
    # step 0 proposed the move and asked; nothing was dispatched before the owner answered
    first = run.snapshots[0]
    move = next(a for a in first.actions if a.capability == MOVE.value)
    assert move.state is ActionState.AWAITING_APPROVAL
    assert not [r for r in first.receipts if r.capability is MOVE]
    assert first.obligations[0].state is ObligationState.ACTIVE
    # the harness answered through the real router, with the nonce the runner showed
    (response,) = run.owner_responses
    assert (response.decision, response.outcome) == (ApprovalDecisionKind.APPROVE, "applied")
    final = run.final_snapshot
    assert final is not None
    done = next(a for a in final.actions if a.capability == MOVE.value)
    assert done.state is ActionState.CONFIRMED and done.approved
    assert [r.phase for r in final.receipts if r.capability is MOVE] == [
        ReceiptPhase.DOMAIN_COMPLETED
    ]
    assert final.obligations[0].state is ObligationState.CLOSED
    assert final.obligations[0].receipt_id is not None
    # exactly one notice reached the owner: the approval request (it is the notice)
    assert len(notices(run)) == 1
    effects = run.provider_effects
    assert effects is not None
    assert sorted(e.capability for e in effects) == [MOVE.value, NOTIFY.value]


def test_a_move_the_owner_never_approves_is_never_dispatched(tmp_path: Path) -> None:
    manifest, chat = owner_meeting_case(tmp_path, approve=False)
    runner = runner_for(
        {manifest.case_id: chat}, models(rules=MEETING_RULES), planners=(calendar_planner,)
    )
    run = one_run(tmp_path, manifest, chat, runner)
    assert run.status is CaseStatus.COMPLETED, run.failure_reason
    final = run.final_snapshot
    assert final is not None
    move = next(a for a in final.actions if a.capability == MOVE.value)
    assert move.state is ActionState.AWAITING_APPROVAL and not move.approved
    assert not [r for r in final.receipts if r.capability is MOVE]
    assert final.obligations[0].state is ObligationState.ACTIVE
    assert MOVE.value not in {e.capability for e in run.provider_effects or ()}


def test_an_invited_meeting_stays_proposed_even_after_its_move_is_confirmed(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    """dev-c01 as authored: the tutor (not the owner) wrote the message, so triage can only
    propose the obligation. The approved move is dispatched and receipted, but no code path
    lets the owner accept a proposal yet, so receipt-driven closure is refused and the meeting
    stays open rather than being closed on a proposal."""
    runner = runner_for(chats, planners=(calendar_planner,))
    run = one_run(tmp_path, by_id(manifests, "dev-c01"), chats["dev-c01"], runner, condition=B2)
    assert run.status is CaseStatus.COMPLETED, run.failure_reason
    assert [n.kind for n in runner.notes] == ["closure_skipped_proposed"]  # recorded, not silent
    final = run.final_snapshot
    assert final is not None
    assert [r.phase for r in final.receipts if r.capability is MOVE] == [
        ReceiptPhase.DOMAIN_COMPLETED
    ]
    assert final.obligations[0].state is ObligationState.PROPOSED
    assert final.obligations[0].receipt_id is None


def test_a_capability_outside_the_case_policy_is_never_proposed(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    """A planner asks for a calendar move on a case whose policy allows notify_owner only."""
    c01 = by_id(manifests, "dev-c01")
    narrow = c01.model_copy(update={"action_policy": ActionPolicy(allowed_capabilities=(NOTIFY,))})
    run = one_run(
        tmp_path, narrow, chats["dev-c01"], runner_for(chats, planners=(calendar_planner,))
    )
    assert run.status is CaseStatus.COMPLETED, run.failure_reason
    final = run.final_snapshot
    assert final is not None
    assert not [a for a in final.actions if a.capability == MOVE.value]
    assert len(notices(run)) == 1


# --- the run record ----------------------------------------------------------------------------


def test_the_run_summary_reports_what_the_harness_scores_and_survives_a_json_round_trip(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    runner = runner_for(chats, planners=(calendar_planner,))
    c01 = by_id(manifests, "dev-c01")
    run = one_run(tmp_path, c01, chats["dev-c01"], runner, condition=B2)
    summary = summarise_run(run, runner.reset_checks)
    assert (summary.case_id, summary.condition, summary.status) == (
        "dev-c01",
        B2,
        CaseStatus.COMPLETED,
    )
    assert summary.obligations == 1
    assert summary.actions_proposed == 2  # the move and the approval-request notice
    assert summary.approvals_asked == 1
    assert summary.receipts == 2
    assert summary.model_calls == run.llm_calls and summary.model_calls > 0
    assert summary.input_tokens > 0 and summary.output_tokens > 0
    assert summary.active_ms == run.active_ms and summary.queue_delay_ms == run.queue_delay_ms
    assert summary.reset_verified is True
    assert summary.condition_config.procedure is ProcedureKind.LEARNED
    assert summary.condition_config.procedure_injected is False
    assert type(summary).model_validate_json(summary.model_dump_json()) == summary
    assert CaseRun.model_validate_json(run.model_dump_json()) == run


def test_the_condition_order_is_randomised_per_case_and_recorded(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    pair = [by_id(manifests, "dev-c02"), by_id(manifests, "dev-c03")]
    one = run_batch(pair, ALL, runner_for(chats), workdir=tmp_path / "a", chats=chats, order_seed=1)
    two = run_batch(pair, ALL, runner_for(chats), workdir=tmp_path / "b", chats=chats, order_seed=2)
    again = run_batch(
        pair, ALL, runner_for(chats), workdir=tmp_path / "c", chats=chats, order_seed=1
    )
    assert one.order == again.order and one.order != two.order
    for batch in (one, two):
        assert isinstance(batch, RunBatch)
        for case_id, order in batch.order.items():
            ran = [r.condition for r in batch.runs if r.case_id == case_id]
            assert ran == list(order) and sorted(c.value for c in order) == sorted(
                c.value for c in ALL
            )
    assert RunBatch.model_validate_json(one.model_dump_json()) == one

    # the same snapshots whatever the order (deterministic scripted models)
    def worlds(batch: RunBatch) -> dict[tuple[str, ContextCondition], str]:
        return {(r.case_id, r.condition): comparable_digest(r) for r in batch.runs}

    assert worlds(one) == worlds(two)


def test_a_runs_writes_carry_the_case_time_not_the_processing_time(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    """The run's writes are stamped on the case's own virtual time (Nov 2026), never today's."""
    run = one_run(tmp_path, by_id(manifests, "dev-c02"), chats["dev-c02"], runner_for(chats))
    final = run.final_snapshot
    assert final is not None
    (obligation,) = final.obligations
    assert obligation.created_at.date() == date(2026, 11, 4)
    assert all(r.observed_at.year == 2026 and r.observed_at.month == 11 for r in final.receipts)


def test_a_run_always_reports_a_quiescent_assistant(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    run = one_run(tmp_path, by_id(manifests, "dev-c03"), chats["dev-c03"], runner_for(chats))
    assert run.status is CaseStatus.COMPLETED and run.quiescent


# --- review round: ordering, one event loop, provenance read from the request ------------------


def correction_case(tmp_path: Path) -> tuple[CaseManifest, FixtureChat]:
    """The owner approves a move at 08:05 and, at the very same instant, a message cancels the
    meeting. Plan 15.1 order at one instant: the correction, then the owner's control."""
    return synthetic_case(
        tmp_path,
        [
            Message(
                "m-meet",
                "2026-11-03T08:00:00Z",
                "Move the review to Friday 6 Nov at 10:00 please.",
                sender=OWNER,
            ),
            Message(
                "m-cancel",
                "2026-11-03T08:05:00Z",
                "Cancel the review on Friday 6 Nov at 10:00 after all.",
                sender=OWNER,
            ),
        ],
        [
            ("ev-0001", "2026-11-03T08:00:00+00:00", RevealRole.SOURCE_ARRIVAL, "m-meet", "1"),
            ("ev-0002", "2026-11-03T08:05:00+00:00", RevealRole.OWNER_CONTROL, None, "1"),
            ("ev-0003", "2026-11-03T08:05:00+00:00", RevealRole.SOURCE_CORRECTION, "m-cancel", "1"),
            ("ev-0004", "2026-11-05T12:00:00+00:00", RevealRole.DUE_WORK, None, "1"),
        ],
        workflow=Workflow.SCHEDULE_CHANGE,
        allowed=(MOVE, NOTIFY),
        calendar_ids=("cal_syn_review",),
        approvals=(
            ApprovalStep(
                capability=MOVE,
                decision=ApprovalDecisionKind.APPROVE,
                at=datetime(2026, 11, 3, 8, 5, tzinfo=UTC),
            ),
        ),
    )


CORRECTION_RULES = (
    (
        "Cancel the review",
        extraction(
            ObligationKind.MEETING,
            "Friday 6 Nov at 10:00",
            "Review",
            commitment=Commitment.CANCELLED,
        ),
    ),
    *MEETING_RULES,
)


def test_a_same_instant_correction_takes_effect_before_an_approved_move_is_dispatched(
    tmp_path: Path,
) -> None:
    manifest, chat = correction_case(tmp_path)
    runner = runner_for(
        {manifest.case_id: chat},
        models(rules=CORRECTION_RULES),
        planners=(calendar_planner,),
    )
    run = one_run(tmp_path, manifest, chat, runner)
    assert run.status is CaseStatus.COMPLETED, run.failure_reason
    final = run.final_snapshot
    assert final is not None
    # the owner did approve (the harness applied it through the real router) ...
    (response,) = run.owner_responses
    assert (response.decision, response.outcome) == (ApprovalDecisionKind.APPROVE, "applied")
    # ... but the cancellation was read first, so nothing moved and nothing was receipted
    (obligation,) = final.obligations
    assert obligation.state is ObligationState.CANCELLED
    move = next(a for a in final.actions if a.capability == MOVE.value)
    assert move.state is not ActionState.CONFIRMED
    assert not [r for r in final.receipts if r.capability is MOVE]
    assert MOVE.value not in {e.capability for e in run.provider_effects or ()}
    # and the reason is recorded once, not retried on the later steps
    assert [n.kind for n in runner.notes].count("dispatch_skipped_stale_obligation") == 1


def test_without_the_correction_the_same_approval_moves_the_meeting(tmp_path: Path) -> None:
    """The control for the test above: the order, not the setup, is what stopped the move."""
    manifest, chat = owner_meeting_case(tmp_path)
    runner = runner_for(
        {manifest.case_id: chat}, models(rules=MEETING_RULES), planners=(calendar_planner,)
    )
    run = one_run(tmp_path, manifest, chat, runner)
    final = run.final_snapshot
    assert final is not None
    assert [r.phase for r in final.receipts if r.capability is MOVE] == [
        ReceiptPhase.DOMAIN_COMPLETED
    ]


class FakeOllama:
    """A loopback HTTP/1.1 server speaking the one OpenAI chat route the local model uses.
    It counts requests and TCP connections, so a reused keep-alive connection is visible."""

    def __init__(self, reply: str) -> None:
        outer = self
        self.requests = 0
        self.connections = 0
        body = json.dumps(
            {
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 0,
                "model": "pa-qwen3.5-4b:8k",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": reply},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
            }
        ).encode()

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self) -> None:
                super().setup()
                outer.connections += 1

            def do_POST(self) -> None:  # the stdlib's name
                self.rfile.read(int(self.headers["Content-Length"]))
                outer.requests += 1
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:  # stdlib signature
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self) -> FakeOllama:
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._server.shutdown()
        self._server.server_close()


def test_the_local_models_client_survives_several_steps_on_one_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real `AsyncOpenAI` client over keep-alive HTTP, used in two different steps. On a fresh
    event loop per step the second request met a pool bound to a closed loop."""
    monkeypatch.setattr(ai_models, "ALLOW_MODEL_REQUESTS", True)
    manifest, chat = synthetic_case(
        tmp_path,
        [
            Message("m1", "2026-11-04T09:00:00Z", "First: nothing to do here."),
            Message("m2", "2026-11-06T09:00:00Z", "Second: still nothing to do."),
        ],
        [
            ("ev-0001", "2026-11-04T09:00:00+00:00", RevealRole.SOURCE_ARRIVAL, "m1", "1"),
            ("ev-0002", "2026-11-06T09:00:00+00:00", RevealRole.SOURCE_ARRIVAL, "m2", "1"),
        ],
    )
    with FakeOllama(NO_ACTION.model_dump_json()) as server:
        model = build_agent_model(Settings(_env_file=None, ollama_url=server.url))  # pyright: ignore[reportCallIssue]
        with PipelineRunner(
            RunnerModels(triage=model, specialist=model),
            {manifest.case_id: OwnerChannelSpec.from_chat(chat)},
        ) as runner:
            run = one_run(tmp_path, manifest, chat, runner)
    assert run.status is CaseStatus.COMPLETED, run.failure_reason
    assert server.requests == 2 and run.llm_calls == 2 and len(run.provenance) == 2
    assert server.connections == 1  # the second step reused the first step's connection


def test_the_runner_closes_its_clients_on_its_own_loop_once(tmp_path: Path) -> None:
    closed: list[str] = []

    class Client:
        async def close(self) -> None:
            closed.append("client")

    model = fixture_role_model()
    setattr(model, "client", Client())  # noqa: B010  # a stand-in for the SDK client of a real model
    runner = PipelineRunner(RunnerModels(triage=model, specialist=model), {})
    runner.close()
    runner.close()  # idempotent
    assert closed == ["client"]


def test_a_request_is_audited_by_what_it_contained_not_by_what_was_declared() -> None:
    """The provenance of a request is read from its messages: a C0 request that carried an
    older event's text, or a fact predicate, fails its own audit."""
    known = _Known(
        events=(
            ("evt_old", _probes("Course note: the syllabus template uses IEEE")),
            ("evt_new", _probes("The syllabus report is due Friday 20 November")),
        ),
        predicates=("obligation.deadline.when",),
    )
    leaky = _Captured(
        messages=(
            ModelRequest(
                parts=[
                    UserPromptPart(
                        "NEW: The syllabus report is due Friday. EARLIER: Course note: the syllabus"
                        " uses IEEE. facts: obligation.deadline.when supported"
                    )
                ]
            ),
        ),
        tools=("current_context",),
    )

    def audit(condition: ContextCondition) -> tuple[str, ...]:
        (stage,) = _provenance(
            [leaky],
            stage="specialist",
            condition=condition,
            trigger_ids={"evt_new"},
            known=known,
        )
        return audit_condition(condition, stage)

    assert any("historical_evidence" in v for v in audit(C0))
    assert any("temporal_fact" in v for v in audit(C0))
    assert audit(B1) == ()  # history and temporal facts are B1's to carry
    assert any("temporal_fact" in v for v in audit(B0))
    assert any("temporal_fact" in v for v in audit(B2))
    clean = _Captured(
        messages=(ModelRequest(parts=[UserPromptPart("The syllabus report is due Friday.")]),),
        tools=(),
    )
    (stage,) = _provenance(
        [clean], stage="triage", condition=C0, trigger_ids={"evt_new"}, known=known
    )
    assert audit_condition(C0, stage) == ()


def test_each_role_request_names_its_tools_from_the_request_itself(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    run = one_run(tmp_path, by_id(manifests, "dev-c02"), chats["dev-c02"], runner_for(chats))

    def tools(stage: str) -> set[str]:
        return {
            c.ref
            for s in run.provenance
            if s.stage == stage
            for c in s.components
            if c.kind is ComponentKind.TOOL_DESCRIPTION
        }

    assert "orchestrator" not in {s.stage for s in run.provenance}
    assert tools("specialist") == {"current_context"}
    assert tools("triage") == set()
    assert all(s.selection is None and s.trace is None for s in run.provenance)  # no 2nd builder


def facts_case(tmp_path: Path) -> tuple[CaseManifest, FixtureChat]:
    """The owner's own message about a deadline: triage publishes a fact for it."""
    return synthetic_case(
        tmp_path,
        [
            Message(
                "m-own",
                "2026-11-04T09:00:00Z",
                "I will submit the syllabus report by Friday 20 November.",
                sender=OWNER,
            )
        ],
        [("ev-0001", "2026-11-04T09:00:00+00:00", RevealRole.SOURCE_ARRIVAL, "m-own", "1")],
    )


def test_temporal_conditions_query_the_published_fact_and_the_others_do_not(
    tmp_path: Path,
) -> None:
    rules = (
        (
            "syllabus report",
            extraction(ObligationKind.DEADLINE, "Friday 20 November", "Syllabus report"),
        ),
    )
    carried: dict[ContextCondition, bool] = {}
    for condition in ALL:
        (tmp_path / condition.value).mkdir()
        manifest, chat = facts_case(tmp_path / condition.value)
        runner = runner_for({manifest.case_id: chat}, models(rules=rules))
        run = run_case(
            manifest, condition, runner, workdir=tmp_path / condition.value / "runs", chat=chat
        )
        assert run.status is CaseStatus.COMPLETED, (condition, run.failure_reason)
        for stage in run.provenance:
            assert audit_condition(condition, stage) == ()
        carried[condition] = any(
            c.kind is ComponentKind.TEMPORAL_FACT
            and c.ref == "obligation.deadline.when"
            and s.stage == "specialist"
            for s in run.provenance
            for c in s.components
        )
        summary = summarise_run(run, runner.reset_checks)
        assert summary.condition_config.profile_injected is False  # no frozen profile exists yet
    assert carried == {C0: False, B0: False, B1: True, B2: False, B3: True}


def test_learned_conditions_without_a_procedure_are_reported_and_kept_out_of_the_contrast_set(
    tmp_path: Path,
    manifests: tuple[CaseManifest, ...],
    chats: dict[str, FixtureChat],
    capsys: pytest.CaptureFixture[str],
) -> None:
    from pa.evaluation.runner import print_batch

    batch = run_batch(
        [by_id(manifests, "dev-c02")],
        ALL,
        runner_for(chats),
        workdir=tmp_path / "runs",
        chats=chats,
        order_seed=2,
    )
    assert batch.unready_conditions == (B2, B3)
    assert set(batch.ready_conditions) == {C0, B0, B1}
    assert len(batch.runs) == 5  # the unready runs are still recorded
    assert RunBatch.model_validate_json(batch.model_dump_json()) == batch
    print_batch(batch, "runs.json")
    out = capsys.readouterr().out
    assert "NOT READY: B2, B3" in out


def test_events_inside_a_windows_quiet_period_open_their_own_window_for_now(
    tmp_path: Path,
) -> None:
    """Documents a known limit rather than endorsing it: the runner waits out a window's quiet
    period inside its step, so a message observed 30 s later is revealed after that step and
    triage of the first window never sees it. The fix needs the harness to wake the runner."""
    manifest, chat = synthetic_case(
        tmp_path,
        [
            Message("m1", "2026-11-04T09:00:00Z", "First: the report is due Friday 20 November."),
            Message("m2", "2026-11-04T09:00:30Z", "Second: please add the references."),
        ],
        [
            ("ev-0001", "2026-11-04T09:00:00+00:00", RevealRole.SOURCE_ARRIVAL, "m1", "1"),
            ("ev-0002", "2026-11-04T09:00:30+00:00", RevealRole.SOURCE_ARRIVAL, "m2", "1"),
        ],
    )
    seen: list[str] = []
    rules = (("First:", extraction(ObligationKind.DEADLINE, "Friday 20 November", "Report")),)
    runner = runner_for({manifest.case_id: chat}, models(seen, rules))
    run = one_run(tmp_path, manifest, chat, runner)
    assert run.status is CaseStatus.COMPLETED, run.failure_reason
    assert len(seen) >= 2
    first_new = seen[0].split("NEW messages:")[-1]
    assert "First:" in first_new and "Second:" not in first_new
    assert "Second:" in seen[-1].split("NEW messages:")[-1]
    assert [s.revealed_event_ids for s in run.steps[:2]] == [("ev-0001",), ("ev-0002",)]


def test_the_run_command_pins_its_settings_and_refuses_a_remote_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PA_AGENT_MODEL", "some-other-model")
    monkeypatch.setenv("PA_OLLAMA_URL", "http://203.0.113.9:11434")
    args = argparse.Namespace(model="pa-qwen3.5-4b:8k", ollama_url="http://127.0.0.1:11434")
    settings = pinned_settings(args)
    assert settings.agent_model == "pa-qwen3.5-4b:8k"
    assert settings.ollama_url == "http://127.0.0.1:11434"
    with pytest.raises(PaError) as caught:
        pinned_settings(argparse.Namespace(model="m", ollama_url="http://203.0.113.9:11434"))
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    pinned_settings(argparse.Namespace(model="m", ollama_url="http://localhost:11434"))


def test_a_refused_dispatch_is_recorded_once_and_never_retried_on_later_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_dispatch = Outbox.dispatch
    attempts: list[str] = []

    def refusing(self: Outbox, ctx: Any, action_id: Any, adapter: Any, now: Any) -> Any:
        if isinstance(adapter, FakeCalendar):
            attempts.append(str(action_id))
            raise PaError(ErrorCategory.APPROVAL_EXPIRED, "the approval ran out")
        return real_dispatch(self, ctx, action_id, adapter, now)

    monkeypatch.setattr(Outbox, "dispatch", refusing)
    manifest, chat = owner_meeting_case(tmp_path)
    runner = runner_for(
        {manifest.case_id: chat}, models(rules=MEETING_RULES), planners=(calendar_planner,)
    )
    run = one_run(tmp_path, manifest, chat, runner)
    assert run.status is CaseStatus.COMPLETED, run.failure_reason
    assert len(run.steps) >= 3  # the later steps did not try the READY action again
    assert len(attempts) == 1
    (note,) = [n for n in runner.notes if n.kind == "dispatch_refused"]
    assert note.detail == ErrorCategory.APPROVAL_EXPIRED.value
    summary = summarise_run(run, runner.reset_checks, runner.notes)
    assert [n.kind for n in summary.notes] == ["dispatch_refused"]


def test_a_closure_the_gateway_refuses_is_recorded_not_swallowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refusing(self: ObligationService, *args: Any, **kwargs: Any) -> Any:
        raise PaError(ErrorCategory.VERIFIER_FAILED, "the receipt does not establish closure")

    monkeypatch.setattr(ObligationService, "close_on_receipt", refusing)
    manifest, chat = owner_meeting_case(tmp_path)
    runner = runner_for(
        {manifest.case_id: chat}, models(rules=MEETING_RULES), planners=(calendar_planner,)
    )
    run = one_run(tmp_path, manifest, chat, runner)
    assert run.status is CaseStatus.COMPLETED, run.failure_reason
    final = run.final_snapshot
    assert final is not None and final.obligations[0].state is ObligationState.ACTIVE
    (note,) = [n for n in runner.notes if n.kind == "closure_refused"]
    assert note.detail == ErrorCategory.VERIFIER_FAILED.value


# --- second review round ------------------------------------------------------------------------


def combined_model() -> FunctionModel:
    """One scripted model for every role, as the CLI hands one model to triage and specialist."""
    triage = triage_model(DEV_RULES)
    roles = fixture_role_model()

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        chosen = roles.function if info.function_tools else triage.function
        assert chosen is not None
        return cast(ModelResponse, chosen(messages, info))

    return FunctionModel(
        answer, profile={"supports_json_schema_output": True, "supports_thinking": True}
    )


def cli_inputs(tmp_path: Path) -> list[str]:
    sources = tmp_path / "sources"
    sources.mkdir()
    manifest, _ = synthetic_case(
        sources,
        [Message("m1", "2026-11-04T09:00:00Z", "Reminder: the data structures report is due.")],
        [("ev-0001", "2026-11-04T09:00:00+00:00", RevealRole.SOURCE_ARRIVAL, "m1", "1")],
    )
    manifests_file = tmp_path / "manifests.json"
    manifests_file.write_text(
        json.dumps({"split": "development", "cases": [manifest.model_dump(mode="json")]}),
        encoding="utf-8",
    )
    return [
        "run",
        str(tmp_path / "runs"),
        "--manifests",
        str(manifests_file),
        "--sources",
        str(sources),
    ]


def test_the_cli_default_runs_ready_conditions_only_and_unready_ones_need_a_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("pa.agents.llm.build_agent_model", lambda settings: combined_model())
    arguments = cli_inputs(tmp_path)

    assert runner_main(arguments) == 0
    default = RunBatch.model_validate_json((tmp_path / "runs" / "runs.json").read_text("utf-8"))
    assert {r.condition for r in default.runs} == {C0, B0, B1}  # no B2 or B3 by default
    assert default.unready_conditions == () and all(r.condition_ready for r in default.runs)
    capsys.readouterr()

    assert runner_main([*arguments, "--conditions", "C0,B3"]) == 1
    assert "--include-unready" in capsys.readouterr().out

    assert runner_main([*arguments, "--conditions", "C0,B3", "--include-unready"]) == 0
    out = capsys.readouterr().out
    assert "NOT READY: B3" in out
    flagged = RunBatch.model_validate_json((tmp_path / "runs" / "runs.json").read_text("utf-8"))
    by_condition = {r.condition: r.condition_ready for r in flagged.runs}
    assert by_condition == {C0: True, B3: False}
    assert flagged.unready_conditions == (B3,)
    assert {s.condition: s.condition_ready for s in flagged.summaries} == by_condition


def test_an_untreated_run_cannot_enter_the_primary_contrast_silently(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    c02 = by_id(manifests, "dev-c02")
    batch = run_batch([c02], ALL, runner_for(chats), workdir=tmp_path / "runs", chats=chats)
    assert {r.condition: r.condition_ready for r in batch.runs} == {
        C0: True,
        B0: True,
        B1: True,
        B2: False,
        B3: False,
    }
    verdicts = verify_matrix([c02], GoldStore.development(DEVELOPMENT).all(), batch.runs, ALL)
    # the batch says which conditions went untreated; a report is told, never left to guess
    report = build_report(verdicts, ALL, unready=batch.unready_conditions)
    assert report.unready == (B2, B3)
    assert report.analysis.overall.primary.name == "B3-C0"
    assert report.analysis.overall.primary.n_pairs == 0  # B3 took no part in it
    assert all(row.n_pairs == 0 for row in report.analysis.overall.secondary[1:])
    assert report.analysis.overall.secondary[0].n_pairs == 1  # B1 - B0 is a real contrast
    text = render_markdown(report)
    assert "B3 (UNREADY)" in text and "Flagged unready: B2, B3" in text
    # including them is possible, but only on purpose
    explicit = build_report(verdicts, ALL, unready=())
    assert explicit.unready == () and explicit.analysis.overall.primary.n_pairs == 1


def test_a_model_error_from_the_specialist_is_typed_and_keeps_the_steps_cost(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    def down(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise ModelAPIError("scripted", "the model went away")

    runner_models = RunnerModels(
        triage=triage_model(DEV_RULES),
        specialist=FunctionModel(down, profile={"supports_json_schema_output": True}),
    )
    run = one_run(
        tmp_path,
        by_id(manifests, "dev-c02"),
        chats["dev-c02"],
        runner_for(chats, runner_models),
        condition=B0,
    )
    assert run.status is CaseStatus.FAILED
    assert run.failure_reason == ErrorCategory.SOURCE_UNAVAILABLE.value
    assert run.llm_calls >= 2  # triage, then the specialist's attempt
    assert len(run.provenance) == run.llm_calls
    assert {s.stage for s in run.provenance} >= {"triage", "specialist"}


def test_an_unexpected_exception_is_typed_without_catching_base_exceptions(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    def broken(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise RuntimeError("a bug in a scripted model")

    runner_models = RunnerModels(
        triage=triage_model(DEV_RULES),
        specialist=FunctionModel(broken, profile={"supports_json_schema_output": True}),
    )
    run = one_run(
        tmp_path,
        by_id(manifests, "dev-c02"),
        chats["dev-c02"],
        runner_for(chats, runner_models),
        condition=C0,
    )
    assert run.status is CaseStatus.FAILED
    assert run.failure_reason == ErrorCategory.VERIFIER_FAILED.value
    assert run.llm_calls >= 2 and len(run.provenance) == run.llm_calls
    assert "BaseException" not in RUNNER_SOURCE.read_text(encoding="utf-8")


def test_a_multi_line_older_message_that_leaks_into_c0_is_still_found() -> None:
    older = "Course note from the tutor\nthe syllabus template uses IEEE\nplease read it twice"
    known = _Known(
        events=(
            ("evt_old", _probes(older)),
            ("evt_new", _probes("The syllabus report is due Friday 20 November")),
        ),
        predicates=(),
    )
    # the triage prompt shows a message on one line, with " / " for each line break
    prompt = f"EARLIER: {flatten(older)} NEW: The syllabus report is due Friday 20 November"
    assert older.strip()[:80] not in prompt  # the old whole-body match would have missed this
    request = _Captured(messages=(ModelRequest(parts=[UserPromptPart(prompt)]),), tools=())
    (stage,) = _provenance(
        [request], stage="triage", condition=C0, trigger_ids={"evt_new"}, known=known
    )
    assert any("historical_evidence" in v for v in audit_condition(C0, stage))
    # and a leak seen only in the middle or the end of the text is found too
    tail_only = _Captured(
        messages=(ModelRequest(parts=[UserPromptPart("... " + flatten(older)[-30:])]),), tools=()
    )
    (late,) = _provenance([tail_only], stage="triage", condition=C0, trigger_ids=set(), known=known)
    assert any("historical_evidence" in v for v in audit_condition(C0, late))


def test_a_very_short_message_is_not_mistaken_for_a_word_inside_another() -> None:
    assert _probes("ok") == ()  # too short to prove presence by text
    known = _Known(events=(("evt_ok", _probes("ok")),), predicates=())
    request = _Captured(
        messages=(ModelRequest(parts=[UserPromptPart("the book is due on the booking day")]),),
        tools=(),
    )
    (stage,) = _provenance([request], stage="triage", condition=C0, trigger_ids=set(), known=known)
    assert audit_condition(C0, stage) == ()  # "ok" inside "book" is not the message
    by_id_only = _Captured(messages=(ModelRequest(parts=[UserPromptPart("see evt_ok")]),), tools=())
    (named,) = _provenance(
        [by_id_only], stage="triage", condition=C0, trigger_ids=set(), known=known
    )
    assert any("historical_evidence" in v for v in audit_condition(C0, named))


def test_a_runner_closed_after_a_failure_leaves_no_pending_task_and_closes_twice_safely(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    import asyncio

    stray: list[asyncio.Task[None]] = []

    async def leaves_a_task(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        stray.append(asyncio.ensure_future(asyncio.sleep(3600)))  # a background job it forgot
        raise ModelAPIError("scripted", "failed with work still pending")

    runner_models = RunnerModels(
        triage=FunctionModel(leaves_a_task, profile={"supports_json_schema_output": True}),
        specialist=fixture_role_model(),
    )
    runner = runner_for(chats, runner_models)
    run = one_run(tmp_path, by_id(manifests, "dev-c02"), chats["dev-c02"], runner)
    assert run.status is CaseStatus.FAILED
    assert stray and not stray[0].done()  # still pending on the runner's loop
    runner.close()
    assert stray[0].cancelled()
    runner.close()  # a second close is a no-op


def test_a_client_that_fails_to_close_does_not_keep_the_loop_open() -> None:
    closed: list[str] = []

    class Failing:
        async def close(self) -> None:
            closed.append("tried")
            raise RuntimeError("the client would not close")

    model = fixture_role_model()
    setattr(model, "client", Failing())  # noqa: B010  # a stand-in for the SDK client
    runner = PipelineRunner(RunnerModels(triage=model, specialist=model), {})
    with pytest.raises(RuntimeError):
        runner.close()
    assert closed == ["tried"]
    runner.close()  # nothing left to do, nothing raised


def test_a_same_instant_correction_in_a_second_chat_is_triaged_in_the_same_step(
    tmp_path: Path,
) -> None:
    manifest, chat = synthetic_case(
        tmp_path,
        [
            Message(
                "m-meet",
                "2026-11-03T08:00:00Z",
                "Move the review to Friday 6 Nov at 10:00 please.",
                sender=OWNER,
            ),
            Message(
                "m-cancel",
                "2026-11-03T08:05:00Z",
                "Cancel the review on Friday 6 Nov at 10:00 after all.",
                sender=OWNER,
                chat_id="chat_syn_other",
            ),
        ],
        [
            ("ev-0001", "2026-11-03T08:00:00+00:00", RevealRole.SOURCE_ARRIVAL, "m-meet", "1"),
            ("ev-0002", "2026-11-03T08:05:00+00:00", RevealRole.OWNER_CONTROL, None, "1"),
            ("ev-0003", "2026-11-03T08:05:00+00:00", RevealRole.SOURCE_CORRECTION, "m-cancel", "1"),
            ("ev-0004", "2026-11-05T12:00:00+00:00", RevealRole.DUE_WORK, None, "1"),
        ],
        workflow=Workflow.SCHEDULE_CHANGE,
        allowed=(MOVE, NOTIFY),
        calendar_ids=("cal_syn_review",),
        approvals=(
            ApprovalStep(
                capability=MOVE,
                decision=ApprovalDecisionKind.APPROVE,
                at=datetime(2026, 11, 3, 8, 5, tzinfo=UTC),
            ),
        ),
    )
    seen: list[str] = []
    runner = runner_for(
        {manifest.case_id: chat}, models(seen, CORRECTION_RULES), planners=(calendar_planner,)
    )
    run = one_run(tmp_path, manifest, chat, runner)
    assert run.status is CaseStatus.COMPLETED, run.failure_reason
    # both chats' windows were read: the cancellation was triaged in the step it arrived
    assert any("Cancel the review" in p.split("NEW messages:")[-1] for p in seen)
    final = run.final_snapshot
    assert final is not None
    moved = any(r.capability is MOVE for r in final.receipts)
    cancelled = any(o.state is ObligationState.CANCELLED for o in final.obligations)
    # whatever the cancellation reached, a move is never sent for an obligation it cancelled
    assert not (moved and cancelled)
    assert len(final.obligations) >= 1
    assert run.llm_calls == len(run.provenance)


def test_a_same_instant_revision_makes_the_approved_move_stale_and_the_owner_is_asked_again(
    tmp_path: Path,
) -> None:
    manifest, chat = synthetic_case(
        tmp_path,
        [
            Message(
                "m-meet",
                "2026-11-03T08:00:00Z",
                "Move the review to Friday 6 Nov at 10:00 please.",
                sender=OWNER,
            ),
            Message(
                "m-note",
                "2026-11-03T08:05:00Z",
                "Confirming the review: Friday 6 Nov at 10:00, room B.",
                sender=OWNER,
            ),
        ],
        [
            ("ev-0001", "2026-11-03T08:00:00+00:00", RevealRole.SOURCE_ARRIVAL, "m-meet", "1"),
            ("ev-0002", "2026-11-03T08:05:00+00:00", RevealRole.OWNER_CONTROL, None, "1"),
            ("ev-0003", "2026-11-03T08:05:00+00:00", RevealRole.SOURCE_CORRECTION, "m-note", "1"),
            ("ev-0004", "2026-11-05T12:00:00+00:00", RevealRole.DUE_WORK, None, "1"),
        ],
        workflow=Workflow.SCHEDULE_CHANGE,
        allowed=(MOVE, NOTIFY),
        calendar_ids=("cal_syn_review",),
        approvals=(
            ApprovalStep(
                capability=MOVE,
                decision=ApprovalDecisionKind.APPROVE,
                at=datetime(2026, 11, 3, 8, 5, tzinfo=UTC),
            ),
        ),
    )
    rules = (
        (
            "Confirming the review",
            extraction(ObligationKind.MEETING, "Friday 6 Nov at 10:00", "Review"),
        ),
        *MEETING_RULES,
    )
    runner = runner_for({manifest.case_id: chat}, models(rules=rules), planners=(calendar_planner,))
    run = one_run(tmp_path, manifest, chat, runner)
    assert run.status is CaseStatus.COMPLETED, run.failure_reason
    final = run.final_snapshot
    assert final is not None
    (obligation,) = final.obligations
    assert obligation.revision == 2  # the note revised the same obligation
    moves = [a for a in final.actions if a.capability == MOVE.value]
    assert len(moves) == 2  # the first for revision 1, a new one for revision 2
    assert not [r for r in final.receipts if r.capability is MOVE]
    assert MOVE.value not in {e.capability for e in run.provider_effects or ()}
    assert [a.state for a in moves][-1] is ActionState.AWAITING_APPROVAL  # asks again
    assert [n.kind for n in runner.notes].count("dispatch_skipped_stale_obligation") == 1


# --- D7b: the learned procedure reaches B2 and B3 -------------------------------------------------

SYN_OWNER = OwnerId("owner_persona_syn")  # the owner the synthetic cases run as
PROCEDURE_RULES = (
    (
        "syllabus report",
        extraction(ObligationKind.DEADLINE, "Friday 20 November", "Syllabus report"),
    ),
)


class SpecialistLog:
    """A role model like the fixture one that keeps what the specialist was sent."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[ModelMessage], AgentInfo]] = []

    @property
    def model(self) -> FunctionModel:
        base = fixture_role_model().function
        assert base is not None

        def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            self.calls.append((list(messages), info))
            return cast(ModelResponse, base(messages, info))

        return FunctionModel(
            answer, profile={"supports_json_schema_output": True, "supports_thinking": True}
        )

    def prompts(self) -> list[str]:
        return [
            p.content
            for messages, info in self.calls
            for m in messages
            for p in m.parts
            if isinstance(p, UserPromptPart) and isinstance(p.content, str)
        ]

    def shape(self) -> list[Any]:
        """Instructions, prompts and tool schemas of every request, with the block removed."""
        out: list[Any] = []
        for messages, info in self.calls:
            texts = [
                (type(p).__name__, p.content.partition(PROCEDURE_LABEL)[0].rstrip())
                if isinstance(p, UserPromptPart) and isinstance(p.content, str)
                else None
                for m in messages
                for p in m.parts
            ]
            instructions = [m.instructions for m in messages if isinstance(m, ModelRequest)]
            tools = sorted(
                (t.name, json.dumps(t.parameters_json_schema, sort_keys=True))
                for t in info.function_tools
            )
            out.append((texts, instructions, tools))
        return out


def run_with_procedure(
    tmp_path: Path, condition: ContextCondition, procedures: Sequence[SkillVersion]
) -> tuple[CaseRun, PipelineRunner, SpecialistLog]:
    (tmp_path / condition.value).mkdir()
    manifest, chat = facts_case(tmp_path / condition.value)
    log = SpecialistLog()
    runner = runner_for(
        {manifest.case_id: chat},
        models(rules=PROCEDURE_RULES, specialist=log.model),
        learned_procedures=procedures,
    )
    run = run_case(
        manifest, condition, runner, workdir=tmp_path / condition.value / "runs", chat=chat
    )
    assert run.status is CaseStatus.COMPLETED, (condition, run.failure_reason)
    return run, runner, log


def test_the_learned_conditions_are_ready_and_the_cli_default_follows() -> None:
    assert all(procedure_ready(config_for(c)) for c in ALL)
    assert READY_CONDITIONS == ALL
    flags = {c: config_for(c).procedure for c in ALL}
    assert flags[B2] is flags[B3] is ProcedureKind.LEARNED


def test_b2_and_b3_requests_differ_from_b0_and_b1_only_by_the_procedure_block(
    tmp_path: Path,
) -> None:
    version = frozen_version(SkillOrigin.LEARNED, SkillVersionState.VALIDATED, owner=SYN_OWNER)
    seen: dict[ContextCondition, tuple[CaseRun, PipelineRunner, SpecialistLog]] = {}
    for condition in ALL:
        seen[condition] = run_with_procedure(tmp_path, condition, [version])

    for condition in ALL:
        run, runner, log = seen[condition]
        carried = condition in {B2, B3}
        prompts = log.prompts()
        assert prompts and all((PROCEDURE_LABEL in p) is carried for p in prompts), condition
        # the audit reads the captured requests: the block is allowed in B2 and B3 only
        for stage in run.provenance:
            assert audit_condition(condition, stage) == (), (condition, stage.stage)
        learned = [
            c
            for s in run.provenance
            for c in s.components
            if c.kind is ComponentKind.LEARNED_PROCEDURE
        ]
        assert bool(learned) is carried
        summary = summarise_run(run, runner.reset_checks)
        assert summary.condition_config.procedure_injected is carried
    # with the block cut out, B2 sent exactly what B0 sent, and B3 what B1 sent
    assert seen[B2][2].shape() == seen[B0][2].shape()
    assert seen[B3][2].shape() == seen[B1][2].shape()
    block = json.loads(seen[B2][2].prompts()[0].partition(PROCEDURE_LABEL)[2])
    assert block["body"] == version.body and block["content_hash"] == version.content_hash


def test_a_block_in_a_request_the_condition_may_not_carry_fails_its_audit() -> None:
    carried = _Captured(
        messages=(ModelRequest(parts=[UserPromptPart(f"Prepare.\n\n{PROCEDURE_LABEL}" + "{}")]),),
        tools=("current_context",),
    )
    known = _Known(events=(), predicates=())
    for condition, clean in ((C0, False), (B0, False), (B1, False), (B2, True), (B3, True)):
        (stage,) = _provenance(
            [carried], stage="specialist", condition=condition, trigger_ids=set(), known=known
        )
        assert (audit_condition(condition, stage) == ()) is clean, condition


def test_a_procedure_of_another_owner_is_never_injected_and_the_run_is_flagged_untreated(
    tmp_path: Path,
) -> None:
    theirs = frozen_version(SkillOrigin.LEARNED, SkillVersionState.VALIDATED)  # owner_frozen
    run, runner, log = run_with_procedure(tmp_path, B3, [theirs])
    assert all(PROCEDURE_LABEL not in p for p in log.prompts())
    assert summarise_run(run, runner.reset_checks).condition_config.procedure_injected is False


def test_the_runner_refuses_two_procedures_for_one_owner_and_an_unfit_one() -> None:
    version = frozen_version(SkillOrigin.LEARNED, SkillVersionState.VALIDATED, owner=SYN_OWNER)
    with pytest.raises(PaError) as twice:
        PipelineRunner(models(), {}, learned_procedures=[version, version])
    assert twice.value.category is ErrorCategory.INVALID_INPUT
    with pytest.raises(PaError):
        PipelineRunner(
            models(),
            {},
            learned_procedures=[frozen_version(SkillOrigin.AUTHORED, SkillVersionState.VALIDATED)],
        )


def test_a_batch_with_a_procedure_runs_every_condition_treated(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    c02 = by_id(manifests, "dev-c02")
    version = frozen_version(
        SkillOrigin.LEARNED, SkillVersionState.VALIDATED, owner=OwnerId(f"owner_{c02.persona_id}")
    )
    batch = run_batch(
        [c02],
        ALL,
        runner_for(chats, learned_procedures=[version]),
        workdir=tmp_path / "runs",
        chats=chats,
    )
    assert batch.unready_conditions == () and set(batch.ready_conditions) == set(ALL)
    assert all(r.condition_ready for r in batch.runs)
    assert {s.condition: s.condition_config.procedure_injected for s in batch.summaries} == {
        C0: False,
        B0: False,
        B1: False,
        B2: True,
        B3: True,
    }


def test_a_learned_run_whose_owner_holds_no_procedure_is_flagged_and_keeps_its_condition_out(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    # The runner holds a procedure, but only for one persona: that persona's case is treated and
    # the other case, in the same condition, is not. Holding some procedure is no proof of either.
    c02 = by_id(manifests, "dev-c02")
    other = next(m for m in manifests if m.persona_id != c02.persona_id)
    version = frozen_version(
        SkillOrigin.LEARNED, SkillVersionState.VALIDATED, owner=OwnerId(f"owner_{c02.persona_id}")
    )
    wanted = [C0, B2, B3]
    batch = run_batch(
        [c02, other],
        wanted,
        runner_for(chats, learned_procedures=[version]),
        workdir=tmp_path / "runs",
        chats=chats,
    )
    ready = {(r.case_id, r.condition): r.condition_ready for r in batch.runs}
    assert ready == {
        (c02.case_id, C0): True,
        (c02.case_id, B2): True,
        (c02.case_id, B3): True,
        (other.case_id, C0): True,
        (other.case_id, B2): False,  # no block reached this owner's specialist
        (other.case_id, B3): False,
    }
    assert {s.condition_ready for s in batch.summaries if s.condition is C0} == {True}
    assert batch.unready_conditions == (B2, B3)  # one untreated run is enough
    assert batch.ready_conditions == (C0,)
    # the report reads the runs themselves: with no `unready` argument it still flags B2 and B3
    verdicts = verify_matrix(
        [c02, other], GoldStore.development(DEVELOPMENT).all(), batch.runs, wanted
    )
    report = build_report(verdicts, wanted, runs=batch.runs)
    assert report.unready == (B2, B3)
    assert report.analysis.overall.primary.n_pairs == 0  # B3 - C0 credited nothing
    assert "B3 (UNREADY)" in render_markdown(report)
    assert build_report(verdicts, wanted).unready == ()  # without the runs it cannot know


def test_the_cli_runs_the_learned_conditions_by_default_only_with_a_procedure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("pa.agents.llm.build_agent_model", lambda settings: combined_model())
    arguments = cli_inputs(tmp_path)
    runs = tmp_path / "runs" / "runs.json"

    assert runner_main(arguments) == 0  # no procedure: the learned conditions are left out
    assert {r.condition for r in RunBatch.model_validate_json(runs.read_text("utf-8")).runs} == {
        C0,
        B0,
        B1,
    }
    capsys.readouterr()

    procedure = tmp_path / "learned.json"
    procedure.write_text(
        frozen_version(
            SkillOrigin.LEARNED, SkillVersionState.VALIDATED, owner=SYN_OWNER
        ).model_dump_json(),
        encoding="utf-8",
    )
    (tmp_path / "runs-all").mkdir()
    with_one = [*arguments, "--learned-procedure", str(procedure)]
    with_one[with_one.index(str(tmp_path / "runs"))] = str(tmp_path / "runs-all")
    assert runner_main(with_one) == 0
    full = RunBatch.model_validate_json((tmp_path / "runs-all" / "runs.json").read_text("utf-8"))
    assert {r.condition for r in full.runs} == set(ALL)
    assert full.unready_conditions == () and all(r.condition_ready for r in full.runs)
    assert "NOT READY" not in capsys.readouterr().out
    injected = {s.condition: s.condition_config.procedure_injected for s in full.summaries}
    assert injected == {C0: False, B0: False, B1: False, B2: True, B3: True}


def test_a_procedure_file_that_is_not_a_learned_version_is_refused(tmp_path: Path) -> None:
    from pa.evaluation.runner import load_learned_procedures

    bad = tmp_path / "bad.json"
    bad.write_text('{"manifest": {}}', encoding="utf-8")
    with pytest.raises(PaError) as refused:
        load_learned_procedures([bad])
    assert refused.value.category is ErrorCategory.INVALID_INPUT
    with pytest.raises(PaError):
        load_learned_procedures([tmp_path / "missing.json"])


def test_the_run_record_names_the_retrieval_profile_that_selected_the_history(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    """D4.13: B0 to B3 are compared under one frozen retrieval configuration, so the record of a
    batch says which one ran. The runner builds its specialist with the lexical profile."""
    manifests = tuple(m for m in manifests if m.case_id == "dev-c01")
    batch = run_batch(
        manifests,
        (ContextCondition.B1,),
        runner_for(chats),
        workdir=tmp_path / "runs",
        chats=chats,
    )

    assert batch.retrieval_profile is RetrievalProfile.LEXICAL
    assert json.loads(batch.model_dump_json())["retrieval_profile"] == "lexical"
