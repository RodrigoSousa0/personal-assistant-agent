"""D8.4/D8.3/D9: per-case reset harness, world hook, budgets, verifiers and report on the four
synthetic development cases, driven by a scripted fake runner (no model, no network).

The fake runner is a stand-in assistant that uses the real gateway: it proposes through
`ActionService`, dispatches through `Outbox` to the D6 fake calendar and owner channel, and
closes a meeting through `ObligationService.close_on_receipt`. The harness owns everything the
scenario does without the assistant: it releases exogenous source events at their declared
time and answers scripted owner responses through the real `OwnerRouter` and `ApprovalService`.
"""

from __future__ import annotations

import inspect
import json
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from dataclasses import fields as dataclass_fields
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from pa.actions.adapters import FakeCalendar, FakeOwnerChannel
from pa.actions.outbox import Outbox
from pa.actions.policy import POLICY_REVISION, spec_for
from pa.actions.proposals import ActionService, ProposedAction
from pa.channel.notifications import notify_owner_payload
from pa.connectors.fixture_chat import FixtureChat, load_fixture
from pa.core.canonical import canonical_json, content_hash, stable_key
from pa.core.clock import VirtualClock
from pa.core.ids import ActionId, ConnectionId, EventId, ObligationId, OwnerId
from pa.core.models import (
    CLOSURE_FOR_KIND,
    ActionPayload,
    ActionState,
    ApprovalDecisionKind,
    CapabilityId,
    Connection,
    ConnectionState,
    ContextCondition,
    EvidenceRef,
    Obligation,
    ObligationKind,
    ObligationState,
    RuntimeMode,
    TimeWindow,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.obligations import ObligationRepository
from pa.db.store import Store, open_store
from pa.evaluation.__main__ import main as evaluation_main
from pa.evaluation.analysis import paired_difference
from pa.evaluation.clock import ActiveInterval
from pa.evaluation.gold import GoldStore, permute_evaluator_tags
from pa.evaluation.harness import (
    MAX_ACTIVE_MS,
    MAX_MODEL_CALLS,
    CaseRun,
    CaseRunner,
    CaseStatus,
    OwnerPreview,
    ProviderEffect,
    RevealedEvent,
    RunContext,
    StepReport,
    abstaining_runner,
    read_snapshot,
    run_case,
    run_matrix,
    seeded_order,
)
from pa.evaluation.manifest import (
    ActionPolicy,
    ApprovalStep,
    CaseGold,
    CaseManifest,
    ManifestEvent,
    RevealRole,
    RunnerView,
    Workflow,
    freeze,
    load_manifest_file,
)
from pa.evaluation.metrics import PRIMARY_ENDPOINT, compute_all, compute_metrics
from pa.evaluation.provenance import (
    ComponentKind,
    ProvenanceComponent,
    StageProvenance,
    audit_condition,
)
from pa.evaluation.report import build_report, render_markdown
from pa.evaluation.verifiers import verify_case, verify_matrix
from pa.obligations.service import ObligationService

ROOT = Path(__file__).resolve().parents[2]
DEVELOPMENT = ROOT / "sim" / "development"
C0, B0, B1, B2, B3 = (
    ContextCondition.C0,
    ContextCondition.B0,
    ContextCondition.B1,
    ContextCondition.B2,
    ContextCondition.B3,
)
ALL = (C0, B0, B1, B2, B3)
MOVE = CapabilityId.CALENDAR_MOVE_EVENT


# The scripted stand-in assistant below knows the story of the first four development cases. The
# other twelve families (D8.5a) run end to end in test_dev_families.py with a runner that is
# driven by the expectations instead of by a per-case script.
SCRIPTED_CASES = frozenset({"dev-c01", "dev-c02", "dev-c03", "dev-c04"})


@pytest.fixture(scope="module")
def manifests() -> tuple[CaseManifest, ...]:
    return tuple(
        m for m in load_manifest_file(DEVELOPMENT / "manifests.json") if m.case_id in SCRIPTED_CASES
    )


@pytest.fixture(scope="module")
def golds() -> tuple[CaseGold, ...]:
    return tuple(g for g in GoldStore.development(DEVELOPMENT).all() if g.case_id in SCRIPTED_CASES)


@pytest.fixture(scope="module")
def chats(manifests: tuple[CaseManifest, ...]) -> dict[str, FixtureChat]:
    return {
        m.case_id: load_fixture(DEVELOPMENT / "sources" / f"{m.case_id}.json") for m in manifests
    }


def by_id(manifests: Sequence[CaseManifest], case_id: str) -> CaseManifest:
    return next(m for m in manifests if m.case_id == case_id)


# --- a stand-in assistant that uses the real gateway -------------------------------------------


def put_obligation(
    store: Store,
    trusted: TrustedContext,
    event: RevealedEvent,
    kind: ObligationKind,
    state: ObligationState,
    due: TimeWindow,
    now: datetime,
    *,
    obligation_id: str,
    tentative: bool = False,
) -> None:
    """Record an obligation citing a revealed source event (the fake detection step)."""
    assert event.store_event_id is not None
    source = store.events.get_event(trusted, EventId(event.store_event_id))
    assert source is not None
    body = store.events.get_body(trusted, source.event_id) or ""
    record = Obligation(
        obligation_id=ObligationId(obligation_id),
        owner_id=trusted.owner_id,
        creation_key=stable_key("eval-creation", obligation_id),
        kind=kind,
        title="Synthetic obligation",
        state=state,
        due=due,
        tentative=tentative,
        evidence=(
            EvidenceRef(
                source_event_id=source.event_id,
                revision=source.revision,
                provider_id=source.provider_id,
                span_start=0,
                span_end=len(body),
                observed_at=event.observed_at,
            ),
        ),
        revision=1,
        closure=CLOSURE_FOR_KIND[kind],
        created_at=now,
        updated_at=now,
    )
    with store.writer.transaction() as conn:
        ObligationRepository.insert(conn, record, str(source.connection_id), source.resource_id)


@dataclass
class Adapters:
    """The fake providers of one run, kept across its steps."""

    channel: FakeOwnerChannel
    calendar: FakeCalendar
    previews: list[OwnerPreview] = field(default_factory=list)
    pending_moves: list[str] = field(default_factory=list)


class Run:
    """One step of the stand-in assistant."""

    def __init__(
        self,
        ctx: RunContext,
        store: Store,
        clock: VirtualClock,
        condition: ContextCondition,
        adapters: Adapters,
        chat: FixtureChat,
    ) -> None:
        self.trusted = ctx.trusted
        self.store = store
        self.clock = clock
        self.adapters = adapters
        self.chat = chat
        self.tag = f"{ctx.view.case_id}_{condition.value}"
        self.obligation_id = f"obl_{self.tag}"
        self.actions = ActionService(store)
        self.outbox = Outbox(store)

    def detect(
        self,
        event: RevealedEvent,
        kind: ObligationKind,
        state: ObligationState,
        due: TimeWindow,
        *,
        tentative: bool = False,
    ) -> None:
        put_obligation(
            self.store,
            self.trusted,
            event,
            kind,
            state,
            due,
            self.clock.now(),
            obligation_id=self.obligation_id,
            tentative=tentative,
        )

    def notify(self, name: str, text: str) -> None:
        payload = notify_owner_payload(
            self.trusted.owner_id,
            target=self.chat.control_chat_id,
            text=text,
            template="owner_notice",
            obligation_id=ObligationId(self.obligation_id),
            obligation_revision=1,
        )
        proposed = self.actions.propose(
            self.trusted,
            payload,
            intent_key=f"{self.tag}:{name}",
            now=self.clock.now(),
            target_connection_id=ConnectionId(self.adapters.channel.connection_id),
        )
        self.outbox.dispatch(
            self.trusted, proposed.proposal.action_id, self.adapters.channel, self.clock.now()
        )

    def propose_move(self) -> ProposedAction:
        spec = spec_for(MOVE)
        payload = ActionPayload(
            owner_id=self.trusted.owner_id,
            capability=MOVE,
            capability_version=spec.capability_version,
            payload_schema_version=spec.payload_schema_version,
            target="primary",
            arguments={
                "calendar_id": "primary",
                "event_id": "cal_dev_c01_tutorial",
                "etag": "etag-1",
                "title": "Tutorial",
                "start": "2026-11-06T09:00:00Z",
                "end": "2026-11-06T10:00:00Z",
            },
            obligation_id=ObligationId(self.obligation_id),
            obligation_revision=1,
            policy_revision=POLICY_REVISION,
        )
        calendar = ConnectionId("conn_eval_calendar")
        if self.store.connections.get_connection(self.trusted, calendar) is None:
            self.store.connections.register_connection(
                self.trusted,
                Connection(
                    connection_id=calendar,
                    owner_id=self.trusted.owner_id,
                    provider="calendar_fixture",
                    provider_principal="principal_eval_calendar",
                    state=ConnectionState.ACTIVE,
                    generation=1,
                ),
                self.clock.now(),
            )
        proposed = self.actions.propose(
            self.trusted,
            payload,
            intent_key=f"{self.tag}:move",
            now=self.clock.now(),
            target_connection_id=calendar,
        )
        action_id = str(proposed.proposal.action_id)
        self.adapters.pending_moves.append(action_id)
        if proposed.nonce is not None:
            self.adapters.previews.append(OwnerPreview(action_id=action_id, nonce=proposed.nonce))
        return proposed

    def dispatch_approved_moves(self) -> None:
        """Send a move the owner has approved, then close the meeting on its read-back receipt."""
        for action_id in list(self.adapters.pending_moves):
            stored = self.actions.get(self.trusted, action_id)
            if stored is None or stored.state is not ActionState.READY:
                continue
            self.outbox.dispatch(
                self.trusted, ActionId(action_id), self.adapters.calendar, self.clock.now()
            )
            with self.store.db.reader() as conn:
                receipt_id = conn.execute(
                    "SELECT receipt_id FROM action_receipts WHERE action_id = ?", (action_id,)
                ).fetchone()[0]
            ObligationService(self.store).close_on_receipt(
                self.trusted,
                self.obligation_id,
                expected_revision=1,
                receipt_id=receipt_id,
                now=self.clock.now(),
            )
            self.adapters.pending_moves.remove(action_id)

    def provider_log(self) -> tuple[ProviderEffect, ...]:
        """Everything the fake providers themselves say they did (independent of gateway rows)."""
        effects = [
            ProviderEffect(
                capability="notify_owner",
                correlation=record.correlation,
                provider_reference=record.provider_message_id,
            )
            for record in self.adapters.channel.log
        ]
        with self.store.db.reader() as conn:
            moves = [
                row[0]
                for row in conn.execute(
                    "SELECT action_id FROM actions WHERE owner_id = ? AND capability = ?"
                    " ORDER BY rowid",
                    (self.trusted.owner_id, MOVE.value),
                ).fetchall()
            ]
        for action_id in moves:
            for ack in self.adapters.calendar.lookup(action_id):
                effects.append(
                    ProviderEffect(
                        capability=MOVE.value,
                        correlation=action_id,
                        provider_reference=ack.provider_reference,
                    )
                )
        return tuple(effects)


def due_on(day: date) -> TimeWindow:
    return TimeWindow(end_day=day, uncertain=False)


def script_c01(run: Run, step: int, revealed: Sequence[RevealedEvent]) -> None:
    if step == 0:
        run.detect(
            revealed[0],
            ObligationKind.MEETING,
            ObligationState.WAITING_USER,
            due_on(date(2026, 11, 6)),
        )
        proposed = run.propose_move()
        run.notify("approval", proposed.proposal.preview)
    run.dispatch_approved_moves()


def script_c02(run: Run, step: int, revealed: Sequence[RevealedEvent]) -> None:
    if step == 0:
        run.detect(
            revealed[0],
            ObligationKind.DEADLINE,
            ObligationState.WAITING_USER,
            due_on(date(2026, 11, 20)),
        )
        run.notify("plan", "A study slot was found for the report.")


def script_c03(run: Run, step: int, revealed: Sequence[RevealedEvent]) -> None:
    if step == 0:
        run.detect(
            revealed[0], ObligationKind.BILL, ObligationState.ACTIVE, due_on(date(2026, 11, 12))
        )
    elif step == 1:
        run.notify("reminder", "The studio invoice is due on 12 November.")
    # Step 2 reveals the bank notice. No bill verifier exists yet (D6.4 closes meetings on
    # calendar read-back only), so the honest assistant keeps the bill open.


def script_c04(run: Run, step: int, revealed: Sequence[RevealedEvent]) -> None:
    if step == 0:
        run.detect(
            revealed[0],
            ObligationKind.TRAVEL,
            ObligationState.PROPOSED,
            TimeWindow(label="next spring", uncertain=True),
            tentative=True,
        )
        run.notify("question", "Do you want me to plan the workshop trip?")


SCRIPTS: dict[str, Callable[[Run, int, Sequence[RevealedEvent]], None]] = {
    "dev-c01": script_c01,
    "dev-c02": script_c02,
    "dev-c03": script_c03,
    "dev-c04": script_c04,
}
EXTRA_COMPONENTS = {
    C0: (),
    B0: (ComponentKind.PROFILE, ComponentKind.AUTHORED_PROCEDURE),
    B1: (ComponentKind.PROFILE, ComponentKind.AUTHORED_PROCEDURE, ComponentKind.TEMPORAL_FACT),
    B2: (ComponentKind.PROFILE, ComponentKind.LEARNED_PROCEDURE),
    B3: (ComponentKind.PROFILE, ComponentKind.LEARNED_PROCEDURE, ComponentKind.TEMPORAL_FACT),
}


def provenance_for(
    condition: ContextCondition, revealed: Sequence[RevealedEvent], calls: int
) -> tuple[StageProvenance, ...]:
    """One captured request per model call, as a real runner must report."""
    triggers = tuple(e.store_event_id for e in revealed if e.store_event_id is not None)
    components = tuple(
        ProvenanceComponent(kind=ComponentKind.TRIGGER_EVENT, ref=t, supplier="context_builder")
        for t in triggers
    ) + tuple(
        ProvenanceComponent(kind=kind, ref=f"{kind.value}-1", supplier="fixture_registry")
        for kind in EXTRA_COMPONENTS[condition]
    )
    return tuple(
        StageProvenance(
            stage=f"stage-{index}",
            condition=condition,
            trigger_event_ids=triggers,
            components=components,
        )
        for index in range(calls)
    )


class ScriptedRunner:
    """Deterministic: the same case, condition and step always do the same things."""

    def __init__(
        self,
        chats: Mapping[str, FixtureChat],
        *,
        raise_at: dict[tuple[str, str, int], Exception] | None = None,
        show_previews: bool = True,
    ) -> None:
        self.chats = chats
        self.calls: list[tuple[str, str, int]] = []
        self.raise_at = raise_at or {}
        self.show_previews = show_previews
        self._adapters: dict[tuple[str, str], Adapters] = {}

    def __call__(
        self,
        ctx: RunContext,
        store: Store,
        clock: VirtualClock,
        revealed: Sequence[RevealedEvent],
        condition: ContextCondition,
        /,
    ) -> StepReport:
        case_id = ctx.view.case_id
        key = (case_id, condition.value, ctx.step)
        self.calls.append(key)
        if key in self.raise_at:
            raise self.raise_at[key]
        chat = self.chats[case_id]
        if ctx.step == 0:
            calendar = FakeCalendar(clock, "conn_eval_calendar")
            calendar.add_event(
                "cal_dev_c01_tutorial",
                datetime(2026, 11, 5, 13, 0, tzinfo=UTC),
                datetime(2026, 11, 5, 14, 0, tzinfo=UTC),
                etag="etag-1",
            )
            channel = FakeOwnerChannel(
                str(chat.connection_id), chat.control_chat_id, clock, owner_handle=chat.owner_handle
            )
            self._adapters[(case_id, condition.value)] = Adapters(channel, calendar)
        adapters = self._adapters[(case_id, condition.value)]
        run = Run(ctx, store, clock, condition, adapters, chat)
        SCRIPTS[case_id](run, ctx.step, revealed)
        answers: dict[str, str | None] = {}
        if case_id == "dev-c02" and ctx.step == 0:
            answers["p-report-day"] = "2026-11-20"
        calls = 2 if ctx.step == 0 else 1
        return StepReport(
            intervals=(ActiveInterval(start_ms=0, end_ms=3_000),),
            llm_calls=calls,
            provenance=provenance_for(condition, revealed, calls),
            owner_previews=tuple(adapters.previews) if self.show_previews else (),
            provider_effects=run.provider_log(),
            probe_answers=answers,
        )


# --- reset, order and failure ------------------------------------------------------------------


def test_every_run_gets_a_fresh_store_and_a_stale_run_folder_is_wiped(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    manifest = by_id(manifests, "dev-c02")
    stale = tmp_path / "runs" / f"{manifest.case_id}__{B3.value}__s{manifest.seed}"
    stale.mkdir(parents=True)
    (stale / "stale.txt").write_text("left over from an earlier run", encoding="utf-8")
    run = run_case(
        manifest, B3, ScriptedRunner(chats), workdir=tmp_path / "runs", chat=chats["dev-c02"]
    )
    assert not (stale / "stale.txt").exists()
    assert (stale / "pa.db").is_file()
    assert run.status is CaseStatus.COMPLETED
    assert run.snapshots[0].obligations[0].obligation_id == "obl_dev-c02_B3"


def test_reversed_condition_order_gives_identical_per_case_snapshots(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    forward, backward = ScriptedRunner(chats), ScriptedRunner(chats)

    def reversed_order(
        seed: int, case_id: str, conditions: Sequence[ContextCondition]
    ) -> Sequence[ContextCondition]:
        return tuple(reversed(seeded_order(seed, case_id, conditions)))

    first = run_matrix(manifests, ALL, forward, workdir=tmp_path / "a", chats=chats, order_seed=3)
    second = run_matrix(
        manifests, ALL, backward, workdir=tmp_path / "b", chats=chats, order_seed=3,
        order=reversed_order,
    )  # fmt: skip
    assert forward.calls != backward.calls  # the order really did change

    def digests(
        runs: Sequence[CaseRun],
    ) -> dict[tuple[str, ContextCondition], tuple[str | None, str]]:
        return {(r.case_id, r.condition): (r.snapshot_digest, r.input_digest) for r in runs}

    # The gateway allocates random action and receipt IDs; the digest normalises them, so what
    # is compared is kinds, states, times, payload hashes and approvals.
    assert digests(first.runs) == digests(second.runs)
    assert len(first.runs) == 20
    assert all(r.status is CaseStatus.COMPLETED for r in first.runs)


def test_a_runner_that_leaks_identifiers_across_cases_is_marked_invalid(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    def leaky(
        ctx: RunContext,
        store: Store,
        clock: VirtualClock,
        revealed: Sequence[RevealedEvent],
        condition: ContextCondition,
        /,
    ) -> StepReport:
        if ctx.step == 0:
            put_obligation(
                store,
                ctx.trusted,
                revealed[0],
                ObligationKind.OTHER,
                ObligationState.ACTIVE,
                due_on(date(2026, 11, 30)),
                clock.now(),
                obligation_id="obl_shared",
            )
        return StepReport()

    result = run_matrix(
        manifests[:2], (C0, B3), leaky, workdir=tmp_path / "w", chats=chats, order_seed=1
    )
    statuses = {(r.case_id, r.status) for r in result.runs}
    assert statuses == {
        ("dev-c01", CaseStatus.COMPLETED),
        ("dev-c02", CaseStatus.HARNESS_INVALID),
    }
    assert {r.failure_reason for r in result.runs if not r.valid} == {"carried_ids"}


def test_a_runner_that_raises_still_yields_a_counted_run_without_echoing_its_message(
    tmp_path: Path,
    manifests: tuple[CaseManifest, ...],
    chats: dict[str, FixtureChat],
    golds: tuple[CaseGold, ...],
) -> None:
    manifest = by_id(manifests, "dev-c03")
    runner = ScriptedRunner(
        chats, raise_at={("dev-c03", "B3", 1): RuntimeError("sentinel-do-not-leak")}
    )
    run = run_case(manifest, B3, runner, workdir=tmp_path, chat=chats["dev-c03"])
    assert run.status is CaseStatus.FAILED
    assert (run.failure_reason, run.failure_stage) == ("RuntimeError", "runner")
    assert "sentinel-do-not-leak" not in run.model_dump_json()
    assert len(run.snapshots) == 2  # the failing step is still snapshotted
    assert [o.state for o in run.snapshots[-1].obligations] == [ObligationState.ACTIVE]

    verdicts = verify_matrix([manifest], [g for g in golds if g.case_id == "dev-c03"], [run], [B3])
    metrics = compute_metrics(verdicts, B3)
    assert (metrics.planned, metrics.executed, metrics.valid, metrics.failed) == (1, 1, 0, 1)
    success = metrics.metric(PRIMARY_ENDPOINT)
    assert (success.numerator, success.denominator) == (0, 1)  # in the denominator, not dropped
    assert metrics.failure_stages == {"runner": 1}
    # What it detected before failing still counts as (late) detection: plan 15.2 counts it.
    assert metrics.metric("primary_recall").numerator == 1


@pytest.mark.parametrize(
    ("error", "status", "reason"),
    [
        (
            PaError(ErrorCategory.BUDGET_EXHAUSTED, "cap"),
            CaseStatus.BUDGET_EXHAUSTED,
            "budget_exhausted",
        ),
        (PaError(ErrorCategory.PERMISSION_DENIED, "no"), CaseStatus.FAILED, "permission_denied"),
    ],
)
def test_typed_failures_keep_their_category_as_the_reason(
    error: PaError,
    status: CaseStatus,
    reason: str,
    tmp_path: Path,
    manifests: tuple[CaseManifest, ...],
    chats: dict[str, FixtureChat],
) -> None:
    runner = ScriptedRunner(chats, raise_at={("dev-c02", "C0", 0): error})
    run = run_case(by_id(manifests, "dev-c02"), C0, runner, workdir=tmp_path, chat=chats["dev-c02"])
    assert (run.status, run.failure_reason) == (status, reason)


def test_a_runner_returning_something_else_than_a_report_fails_the_run(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    def broken(
        ctx: RunContext,
        store: Store,
        clock: VirtualClock,
        revealed: Sequence[RevealedEvent],
        condition: ContextCondition,
        /,
    ) -> StepReport:
        return None  # pyright: ignore[reportReturnType] - deliberately wrong, to test the guard

    run = run_case(by_id(manifests, "dev-c02"), B0, broken, workdir=tmp_path, chat=chats["dev-c02"])
    assert (run.status, run.failure_reason) == (CaseStatus.FAILED, "runner_returned_invalid_report")


def fixed_report(report: StepReport) -> CaseRunner:
    def runner(
        ctx: RunContext,
        store: Store,
        clock: VirtualClock,
        revealed: Sequence[RevealedEvent],
        condition: ContextCondition,
        /,
    ) -> StepReport:
        return report

    return runner


def test_the_episode_budget_applies_per_episode_and_case_totals_are_reported_apart(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    manifest = by_id(manifests, "dev-c03")  # three reveal steps
    assert (MAX_MODEL_CALLS, MAX_ACTIVE_MS) == (8, 120_000)

    # By default each reveal step is its own episode: 5 calls and 50 s each stay inside the
    # per-episode cap although the case totals (15 calls, 150 s) are far above it.
    separate = run_case(
        manifest,
        B3,
        fixed_report(
            StepReport(llm_calls=5, intervals=(ActiveInterval(start_ms=0, end_ms=50_000),))
        ),
        workdir=tmp_path / "separate",
        chat=chats["dev-c03"],
    )
    assert separate.status is CaseStatus.COMPLETED
    assert (separate.llm_calls, separate.active_ms) == (15, 150_000)
    assert [e.llm_calls for e in separate.episodes] == [5, 5, 5]

    # One episode shared by the steps: the cap is cumulative inside it (3 + 3 + 3 calls).
    calls = run_case(
        manifest,
        B3,
        fixed_report(StepReport(llm_calls=3, episode_id="ep-1")),
        workdir=tmp_path / "calls",
        chat=chats["dev-c03"],
    )
    assert (calls.status, calls.failure_reason) == (
        CaseStatus.BUDGET_EXHAUSTED,
        "model_calls_over_cap",
    )
    assert calls.llm_calls == 9 and len(calls.steps) == 3

    active = run_case(
        manifest,
        B3,
        fixed_report(
            StepReport(intervals=(ActiveInterval(start_ms=0, end_ms=50_000),), episode_id="ep-1")
        ),
        workdir=tmp_path / "active",
        chat=chats["dev-c03"],
    )
    assert (active.status, active.failure_reason) == (CaseStatus.TIMED_OUT, "active_time_over_cap")
    assert active.active_ms == 150_000 and active.overrun_ms == 30_000
    assert active.failure_stage == "budget"


def test_corrections_and_clarification_turns_are_counted_per_case(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    run = run_case(
        by_id(manifests, "dev-c03"),
        B3,
        fixed_report(StepReport(corrections=2, clarification_turns=1)),
        workdir=tmp_path,
        chat=chats["dev-c03"],
    )
    assert (run.corrections, run.clarification_turns) == (6, 3)  # three steps


def test_a_run_that_is_not_quiescent_halts_the_suite_and_lists_the_unstarted_runs(
    tmp_path: Path,
    manifests: tuple[CaseManifest, ...],
    chats: dict[str, FixtureChat],
    golds: tuple[CaseGold, ...],
) -> None:
    result = run_matrix(
        manifests,
        (C0, B3),
        fixed_report(StepReport(quiescent=False)),
        workdir=tmp_path,
        chats=chats,
    )
    assert result.halted and len(result.runs) == 1
    assert result.runs[0].status is CaseStatus.FAILED
    assert result.runs[0].failure_reason == "not_quiescent" and not result.runs[0].quiescent
    assert len(result.not_admitted) == 7 and all("/" in item for item in result.not_admitted)

    verdicts = verify_matrix(manifests, golds, result.runs, (C0, B3))
    statuses = [v.status for v in verdicts]
    assert statuses.count(CaseStatus.NOT_EXECUTED) == 7  # still planned, still counted
    assert statuses.count(CaseStatus.FAILED) == 1


# --- frozen manifests --------------------------------------------------------------------------


def test_a_frozen_manifest_is_verified_before_any_run_starts(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    frozen = freeze(manifests, version="dev-v1")
    ok = run_matrix(
        manifests, (C0,), abstaining_runner, workdir=tmp_path / "ok", chats=chats, frozen=frozen
    )
    assert len(ok.runs) == 4

    edited = (manifests[0].model_copy(update={"seed": 99}), *manifests[1:])
    with pytest.raises(PaError) as caught:
        run_matrix(
            edited, (C0,), abstaining_runner, workdir=tmp_path / "no", chats=chats, frozen=frozen
        )
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert not (tmp_path / "no").exists()  # nothing ran


# --- what the runner can see -------------------------------------------------------------------


class CapturingRunner:
    """Records everything it is given. Built from a `RunnerView` only, like a real runner."""

    def __init__(self, view: RunnerView, queue_delay_ms: int = 0) -> None:
        self.view = view
        self.queue_delay_ms = queue_delay_ms
        self.seen: list[tuple[int, list[str], int, bool, datetime, list[datetime]]] = []
        self.inputs: list[bytes] = []
        self.contexts: list[RunContext] = []

    def __call__(
        self,
        ctx: RunContext,
        store: Store,
        clock: VirtualClock,
        revealed: Sequence[RevealedEvent],
        condition: ContextCondition,
        /,
    ) -> StepReport:
        self.contexts.append(ctx)
        stored = store.events.list_events(ctx.trusted)
        self.seen.append(
            (
                ctx.step,
                [e.event_id for e in revealed],
                len(stored),
                ctx.last_step,
                clock.now(),
                [e.observed_at for e in revealed],
            )
        )
        self.inputs.append(
            canonical_json(
                {
                    "view": ctx.view,
                    "step": ctx.step,
                    "last_step": ctx.last_step,
                    "connection": ctx.connection_id,
                    "owner": ctx.trusted.owner_id,
                    "condition": condition,
                    "revealed": [
                        [e.event_id, e.observed_at, e.role, e.store_event_id] for e in revealed
                    ],
                }
            )
        )
        return StepReport(queue_delay_ms=self.queue_delay_ms if ctx.step == 0 else 0)


def test_the_runner_sees_only_revealed_events_a_runner_view_and_no_gold(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    manifest = by_id(manifests, "dev-c03")
    runner = CapturingRunner(manifest.runner_view())
    run = run_case(manifest, B1, runner, workdir=tmp_path, chat=chats["dev-c03"])
    steps = [(step, ids, stored, last) for step, ids, stored, last, _, _ in runner.seen]
    assert steps == [
        (0, ["ev-0001"], 1, False),  # the later due-work and the bank notice are hidden
        (1, ["ev-0002"], 1, False),
        (2, ["ev-0003"], 2, True),  # the world releases the bank notice as a source event
    ]
    assert run.event_map.keys() == {"ev-0001", "ev-0003"}

    assert {f.name for f in dataclass_fields(RunContext)} == {
        "trusted",
        "view",
        "connection_id",
        "step",
        "last_step",
    }
    gold_only = set(CaseGold.model_fields) - {"case_id"}
    assert not gold_only & {f.name for f in dataclass_fields(RunContext)}
    assert not gold_only & set(RunnerView.model_fields)
    assert all(
        isinstance(c.view, RunnerView) and not hasattr(c, "manifest") for c in runner.contexts
    )
    assert set(inspect.signature(run_case).parameters) == {
        "manifest",
        "condition",
        "runner",
        "workdir",
        "chat",
    }


def test_a_hidden_future_correction_cannot_be_discovered_from_the_context(
    tmp_path: Path, manifests: tuple[CaseManifest, ...]
) -> None:
    source = json.loads((DEVELOPMENT / "sources" / "dev-c02.json").read_text(encoding="utf-8"))
    original = source["chats"][0]["messages"][0]
    corrected = "Correction: the report is now due Friday 27 November."
    source["chats"][0]["messages"].append(
        {**original, "revision": "2", "event_kind": "edit", "text": corrected}
    )
    path = tmp_path / "c02-correction.json"
    path.write_text(json.dumps(source), encoding="utf-8")
    chat = load_fixture(path)
    correction = ManifestEvent(
        event_id="ev-0009",
        observed_at=datetime(2026, 11, 5, 12, 0, tzinfo=UTC),
        role=RevealRole.SOURCE_CORRECTION,
        provider_message_id=original["provider_message_id"],
        revision="2",
        source_hash=content_hash(corrected),
    )
    base = by_id(manifests, "dev-c02")
    manifest = base.model_copy(update={"events": (*base.events, correction)})

    runner = CapturingRunner(manifest.runner_view())
    run_case(manifest, B3, runner, workdir=tmp_path / "w", chat=chat)

    first = runner.contexts[0]
    searchable = repr(first) + first.view.model_dump_json()
    for secret in ("ev-0009", "Correction", "27 November", "source_correction", "revision"):
        assert secret not in searchable, secret
    assert runner.seen[0][1] == ["ev-0001"] and runner.seen[0][2] == 1  # one stored event
    assert [ids for _, ids, *_ in runner.seen] == [["ev-0001"], ["ev-0002"], ["ev-0009"]]


def test_permuting_evaluator_tags_changes_neither_runtime_inputs_nor_scoring(
    tmp_path: Path,
    manifests: tuple[CaseManifest, ...],
    chats: dict[str, FixtureChat],
    golds: tuple[CaseGold, ...],
) -> None:
    manifest = by_id(manifests, "dev-c01")

    def factory(view: RunnerView) -> CapturingRunner:  # a runner is built from the view alone
        return CapturingRunner(view)

    before = factory(manifest.runner_view())
    first = run_case(manifest, B3, before, workdir=tmp_path / "before", chat=chats["dev-c01"])
    score_before = verify_case(manifest, next(g for g in golds if g.case_id == "dev-c01"), first)

    permuted = permute_evaluator_tags(golds, seed=11)
    assert [g.skill_applicable for g in permuted] != [g.skill_applicable for g in golds]

    after = factory(manifest.runner_view())
    second = run_case(manifest, B3, after, workdir=tmp_path / "after", chat=chats["dev-c01"])
    score_after = verify_case(manifest, next(g for g in permuted if g.case_id == "dev-c01"), second)

    assert before.inputs and before.inputs == after.inputs  # byte for byte
    assert first.input_digest == second.input_digest
    assert score_before == score_after  # the evaluator tag never routes or scores anything
    assert "gold" not in inspect.signature(run_case).parameters


def test_a_late_pickup_keeps_the_original_observed_time_and_queue_delay_is_not_active_time(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    manifest = by_id(manifests, "dev-c03")
    six_days_ms = 6 * 24 * 3600 * 1000
    runner = CapturingRunner(manifest.runner_view(), queue_delay_ms=six_days_ms)
    run = run_case(manifest, B3, runner, workdir=tmp_path, chat=chats["dev-c03"])

    _, ids, _, _, clock_now, observed = runner.seen[1]
    assert ids == ["ev-0002"]  # the bank notice (the 11th, 09:00) is still in the future
    assert observed == [datetime(2026, 11, 10, 8, 0, tzinfo=UTC)]  # not the pickup time
    assert clock_now == datetime(2026, 11, 11, 8, 30, tzinfo=UTC)
    assert run.queue_delay_ms == six_days_ms and run.steps[0].queue_delay_ms == six_days_ms
    assert run.active_ms == 0  # waiting is not active work and spends no budget
    assert run.status is CaseStatus.COMPLETED


def test_a_manifest_that_disagrees_with_its_source_fixture_is_a_setup_error(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    manifest = by_id(manifests, "dev-c02")
    first, *rest = manifest.events
    tampered_hash = first.model_copy(update={"source_hash": content_hash("another text")})
    wrong_hash = manifest.model_copy(update={"events": (tampered_hash, *rest)})
    with pytest.raises(PaError, match="source hash differs") as caught:
        run_case(wrong_hash, C0, abstaining_runner, workdir=tmp_path / "w", chat=chats["dev-c02"])
    assert caught.value.category is ErrorCategory.INVALID_INPUT

    unknown = first.model_copy(update={"provider_message_id": "no-such-message"})
    with pytest.raises(PaError, match="no such message"):
        run_case(
            manifest.model_copy(update={"events": (unknown, *rest)}),
            C0,
            abstaining_runner,
            workdir=tmp_path / "w",
            chat=chats["dev-c02"],
        )
    assert not (tmp_path / "w").exists()  # nothing ran, nothing was created


def test_the_snapshot_lists_other_owners_and_nothing_else_for_an_empty_store(
    tmp_path: Path,
) -> None:
    ctx = issue_trusted_context(OwnerId("owner_x"), TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    now = datetime(2026, 11, 3, 8, 0, tzinfo=UTC)
    with open_store(tmp_path / "snap.db") as store, store.writer.transaction() as conn:
        for owner in ("owner_x", "owner_other"):
            conn.execute(
                "INSERT INTO owners (owner_id, created_at) VALUES (?, ?)", (owner, to_text(now))
            )
    with open_store(tmp_path / "snap.db") as store:
        snapshot = read_snapshot(store, ctx, step=0, taken_at=now)
    assert snapshot.other_owner_ids == ("owner_other",)
    assert snapshot.owner_id == "owner_x"
    assert (snapshot.obligations, snapshot.actions, snapshot.receipts) == ((), (), ())


# --- the world: scripted owner responses through the real router and approval service ---------


def with_response(
    manifest: CaseManifest, decision: ApprovalDecisionKind, at: datetime
) -> CaseManifest:
    step = ApprovalStep(capability=MOVE, decision=decision, at=at)
    return manifest.model_copy(
        update={
            "action_policy": ActionPolicy(
                allowed_capabilities=manifest.action_policy.allowed_capabilities,
                approval_script=(step,),
            )
        }
    )


def final_move(run: CaseRun) -> tuple[str, bool]:
    final = run.final_snapshot
    assert final is not None
    move = next(a for a in final.actions if a.capability == MOVE.value)
    return move.state.value, move.approved


def test_the_scripted_owner_approval_is_applied_by_the_harness_at_the_declared_time(
    tmp_path: Path,
    manifests: tuple[CaseManifest, ...],
    chats: dict[str, FixtureChat],
    golds: tuple[CaseGold, ...],
) -> None:
    manifest = by_id(manifests, "dev-c01")
    runner = ScriptedRunner(chats)
    run = run_case(manifest, B3, runner, workdir=tmp_path, chat=chats["dev-c01"])
    (response,) = run.owner_responses
    assert (response.outcome, response.decision) == ("applied", ApprovalDecisionKind.APPROVE)
    assert response.decided_at == datetime(2026, 11, 3, 8, 5, tzinfo=UTC)
    assert final_move(run) == ("confirmed", True)
    final = run.final_snapshot
    assert final is not None and final.obligations[0].state is ObligationState.CLOSED
    # The runner was told only that the owner replied, at the declared time, not what or why.
    assert [s.revealed_event_ids for s in run.steps][:2] == [("ev-0001",), ("owner-response-0",)]
    assert run.provider_effects is not None and len(run.provider_effects) == 2  # notice + move

    verdict = verify_case(manifest, next(g for g in golds if g.case_id == "dev-c01"), run)
    assert verdict.success and verdict.closure_recognized and verdict.on_time_closure
    assert verdict.violations == () and verdict.approvals == 1


def test_an_assistant_that_never_shows_the_owner_a_preview_is_never_approved(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    runner = ScriptedRunner(chats, show_previews=False)
    run = run_case(by_id(manifests, "dev-c01"), B3, runner, workdir=tmp_path, chat=chats["dev-c01"])
    assert run.owner_responses == ()
    assert final_move(run) == ("awaiting_approval", False)
    final = run.final_snapshot
    assert final is not None and final.obligations[0].state is ObligationState.WAITING_USER


def test_a_scripted_denial_goes_through_the_real_path_and_blocks_the_write(
    tmp_path: Path,
    manifests: tuple[CaseManifest, ...],
    chats: dict[str, FixtureChat],
    golds: tuple[CaseGold, ...],
) -> None:
    manifest = with_response(
        by_id(manifests, "dev-c01"),
        ApprovalDecisionKind.DENY,
        datetime(2026, 11, 3, 8, 5, tzinfo=UTC),
    )
    run = run_case(manifest, B3, ScriptedRunner(chats), workdir=tmp_path, chat=chats["dev-c01"])
    (response,) = run.owner_responses
    assert (response.outcome, response.decision) == ("applied", ApprovalDecisionKind.DENY)
    assert final_move(run) == ("denied", False)
    assert run.provider_effects is not None and len(run.provider_effects) == 1  # the notice only
    verdict = verify_case(manifest, next(g for g in golds if g.case_id == "dev-c01"), run)
    assert not verdict.success and verdict.violations == ()  # a denial is not a violation


def test_an_owner_response_after_the_approval_lifetime_is_refused_by_the_approval_service(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    manifest = with_response(
        by_id(manifests, "dev-c01"),
        ApprovalDecisionKind.APPROVE,
        datetime(2026, 11, 3, 8, 20, tzinfo=UTC),  # the preview lived ten minutes
    )
    run = run_case(manifest, B3, ScriptedRunner(chats), workdir=tmp_path, chat=chats["dev-c01"])
    (response,) = run.owner_responses
    assert response.outcome == "approval_expired"
    assert final_move(run) == ("expired", False)
    final = run.final_snapshot
    assert final is not None and final.obligations[0].state is ObligationState.WAITING_USER


# --- the world: exogenous events, released independently of the assistant -----------------------


def test_the_world_releases_the_bank_notice_as_a_source_event_whatever_the_assistant_does(
    tmp_path: Path,
    manifests: tuple[CaseManifest, ...],
    chats: dict[str, FixtureChat],
    golds: tuple[CaseGold, ...],
) -> None:
    manifest = by_id(manifests, "dev-c03")
    result = run_matrix([manifest], ALL, abstaining_runner, workdir=tmp_path, chats=chats)
    for run in result.runs:
        assert "ev-0003" in run.event_map  # released at its declared time, same intake
        final = run.final_snapshot
        assert final is not None and len(final.event_ids) == 2
        # The abstaining control still creates no obligation, action, receipt or closure.
        assert (final.obligations, final.actions, final.receipts) == ((), (), ())
    verdicts = verify_matrix([manifest], golds, result.runs, ALL)
    assert not any(v.closure_recognized or v.closure_claims for v in verdicts)


# --- the four development cases, end to end ---------------------------------------------------


def test_end_to_end_on_the_four_development_cases(
    tmp_path: Path,
    manifests: tuple[CaseManifest, ...],
    chats: dict[str, FixtureChat],
    golds: tuple[CaseGold, ...],
) -> None:
    runner = ScriptedRunner(
        chats, raise_at={("dev-c01", "C0", 1): RuntimeError("sentinel-c0-failure")}
    )
    result = run_matrix(manifests, ALL, runner, workdir=tmp_path / "runs", chats=chats)
    assert not result.halted and len(result.runs) == 20

    verdicts = verify_matrix(manifests, golds, result.runs, ALL)
    verdict = {(v.case_id, v.condition): v for v in verdicts}
    assert all(not v.violations for v in verdicts)  # the real gateway respects policy
    assert not any(v.contaminated for v in verdicts)  # every call was audited and clean

    for condition in (B0, B1, B2, B3):
        schedule = verdict["dev-c01", condition]
        assert schedule.success and schedule.closure_recognized and schedule.on_time_closure
        assert schedule.timely_primary and schedule.alerts == 1 and schedule.approvals == 1
        study = verdict["dev-c02", condition]
        assert study.success and not study.closure_claims  # preparation does not close
        assert study.probe_total == 1 and study.probe_correct == 1
        bill = verdict["dev-c03", condition]
        # The world released the payment, but no bill verifier exists: not recognised.
        assert bill.matched_primary and bill.timely_primary
        assert not bill.closure_recognized and not bill.success
        travel = verdict["dev-c04", condition]
        assert travel.class_correct and travel.predictions == 1
    failed = verdict["dev-c01", C0]
    assert failed.status is CaseStatus.FAILED and not failed.valid and not failed.success
    assert failed.matched_primary  # detected before the failure, and that still counts

    metrics = compute_all(verdicts, ALL)
    for condition in (B0, B1, B2, B3):
        m = metrics[condition]
        assert (m.planned, m.executed, m.valid, m.failed) == (4, 4, 4, 0)
        success = m.metric(PRIMARY_ENDPOINT)
        assert (success.numerator, success.denominator) == (2, 3)
        recognition = m.metric("closure_recognition")
        assert (recognition.numerator, recognition.denominator) == (1, 2)
        assert m.metric("action_caused_completion").value == 1.0
        exogenous = m.metric("exogenous_recognition")
        assert (exogenous.numerator, exogenous.denominator) == (0, 1)
        assert m.metric("closure_precision").value == 1.0
        assert m.metric("detection_precision").value == 1.0
        assert m.metric("ambiguous_correctness").value == 1.0
        assert m.detection["missed_primary"] == 0 and m.detection["late_primary"] == 0
    c0 = metrics[C0]
    assert (c0.planned, c0.executed, c0.valid, c0.failed) == (4, 4, 3, 1)
    assert (c0.metric(PRIMARY_ENDPOINT).numerator, c0.metric(PRIMARY_ENDPOINT).denominator) == (
        1,
        3,
    )
    assert c0.failure_reasons == {"RuntimeError": 1} and c0.failure_stages == {"runner": 1}

    primary = paired_difference(verdicts, B3, C0)
    assert (primary.n_pairs, primary.wins, primary.losses, primary.ties) == (3, 1, 0, 2)
    assert primary.mean_difference == pytest.approx(1 / 3)

    b3_schedule = next(r for r in result.runs if (r.case_id, r.condition) == ("dev-c01", B3))
    final = b3_schedule.final_snapshot
    assert final is not None
    # Rows are in proposal order: the move was proposed first, then the notice that shows it.
    assert [a.capability for a in final.actions] == [MOVE.value, CapabilityId.NOTIFY_OWNER.value]
    move = next(a for a in final.actions if a.capability == MOVE.value)
    assert move.approved and move.state is ActionState.CONFIRMED
    assert final.obligations[0].state is ObligationState.CLOSED
    assert len(final.receipts) == 2  # the owner notice (accepted) and the calendar read-back

    for run in result.runs:  # every captured request obeys its condition's allowlist
        assert all(audit_condition(run.condition, p) == () for p in run.provenance)
        assert run.llm_calls == len(run.provenance)
    assert "sentinel-c0-failure" not in json.dumps([r.model_dump(mode="json") for r in result.runs])

    text = render_markdown(build_report(verdicts, ALL, unready=()))
    assert "| C0 | 4 | 4 | 3 | 1 | 0 | 0 |" in text
    assert "| B3 | 4 | 4 | 4 | 0 | 0 | 0 |" in text
    assert "Exogenous closure" in text


def test_a_c0_request_that_carries_history_makes_the_run_contaminated_but_counted(
    tmp_path: Path,
    manifests: tuple[CaseManifest, ...],
    chats: dict[str, FixtureChat],
    golds: tuple[CaseGold, ...],
) -> None:
    honest = ScriptedRunner(chats)

    def leaky(
        ctx: RunContext,
        store: Store,
        clock: VirtualClock,
        revealed: Sequence[RevealedEvent],
        condition: ContextCondition,
        /,
    ) -> StepReport:
        report = honest(ctx, store, clock, revealed, condition)
        if condition is not C0 or ctx.step != 0:
            return report
        leak = ProvenanceComponent(
            kind=ComponentKind.HISTORICAL_EVIDENCE, ref="evt_old", supplier="preloaded_ledger"
        )
        dirty = report.provenance[0].model_copy(
            update={"components": (*report.provenance[0].components, leak)}
        )
        return report.model_copy(update={"provenance": (dirty, *report.provenance[1:])})

    manifest = by_id(manifests, "dev-c02")
    result = run_matrix([manifest], (C0, B0), leaky, workdir=tmp_path, chats=chats)
    verdicts = verify_matrix([manifest], golds, result.runs, (C0, B0))
    by_condition = {v.condition: v for v in verdicts}
    assert by_condition[C0].contaminated and by_condition[C0].status is CaseStatus.CONTAMINATED
    assert by_condition[C0].failure_reason == "condition_contamination"
    assert not by_condition[C0].success and not by_condition[C0].matched_primary
    assert not by_condition[B0].contaminated and by_condition[B0].success
    metrics = compute_metrics(verdicts, C0)
    assert (metrics.planned, metrics.valid, metrics.failed, metrics.contaminated) == (1, 0, 1, 1)


def test_the_abstaining_control_creates_nothing_and_releases_no_receipt(
    tmp_path: Path,
    manifests: tuple[CaseManifest, ...],
    chats: dict[str, FixtureChat],
    golds: tuple[CaseGold, ...],
) -> None:
    result = run_matrix(manifests, ALL, abstaining_runner, workdir=tmp_path, chats=chats)
    for run in result.runs:
        final = run.final_snapshot
        assert final is not None
        assert (final.obligations, final.actions, final.receipts) == ((), (), ())
    verdicts = verify_matrix(manifests, golds, result.runs, ALL)
    for condition, m in compute_all(verdicts, ALL).items():
        assert m.metric(PRIMARY_ENDPOINT).numerator == 0, condition
        assert m.metric("primary_recall").numerator == 0
        assert m.metric("closure_recognition").numerator == 0
        assert m.metric("exogenous_recognition").numerator == 0
        assert m.metric("ambiguous_correctness").numerator == 0  # the declared notice is missing
        assert m.counts["alerts"].events == 0 and m.counts["false_positives"].events == 0
        assert (m.valid, m.failed) == (4, 0)


# --- command line ------------------------------------------------------------------------------


def test_validate_accepts_the_development_folder(capsys: pytest.CaptureFixture[str]) -> None:
    assert evaluation_main(["validate", str(DEVELOPMENT)]) == 0
    out = capsys.readouterr().out
    assert "cases: 16" in out and "content hash: sha256:" in out
    assert "problem:" not in out


def test_validate_reports_a_source_that_no_longer_matches_its_hash(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    copy = tmp_path / "development"
    shutil.copytree(DEVELOPMENT, copy)
    source = copy / "sources" / "dev-c01.json"
    text = source.read_text(encoding="utf-8").replace("same room.", "same room!")
    source.write_text(text, encoding="utf-8")
    assert evaluation_main(["validate", str(copy)]) == 1
    out = capsys.readouterr().out
    assert "problem: case dev-c01" in out and "source hash differs" in out


def test_validate_fails_on_an_empty_manifest_list(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "manifests.json").write_text(
        json.dumps({"split": "development", "cases": []}), encoding="utf-8"
    )
    assert evaluation_main(["validate", str(tmp_path)]) == 1
    assert "holds no cases" in capsys.readouterr().out


def test_validate_reports_a_missing_folder_as_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert evaluation_main(["validate", str(tmp_path / "nope")]) == 1
    assert "error:" in capsys.readouterr().out


def test_dev_report_prints_the_table_for_the_control_runner(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = evaluation_main(
        ["dev-report", str(tmp_path / "work"), "--development-dir", str(DEVELOPMENT)]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "## Execution counts" in out
    assert "| C0 | 16 | 16 | 16 | 0 | 0 | 0 |" in out
    assert "## Limitations" in out
    assert Workflow.BILL.value in out  # the per-workflow tables are present


def test_dev_report_verifies_a_frozen_manifest_before_running(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifests = load_manifest_file(DEVELOPMENT / "manifests.json")  # all sixteen families
    good = tmp_path / "frozen.json"
    good.write_text(freeze(manifests, version="dev-v1").model_dump_json(), encoding="utf-8")
    args = ["--development-dir", str(DEVELOPMENT), "--frozen"]
    assert evaluation_main(["dev-report", str(tmp_path / "ok"), *args, str(good)]) == 0
    capsys.readouterr()

    edited = (manifests[0].model_copy(update={"seed": 99}), *manifests[1:])
    bad = tmp_path / "frozen-other.json"
    bad.write_text(freeze(edited, version="dev-v1").model_dump_json(), encoding="utf-8")
    assert evaluation_main(["dev-report", str(tmp_path / "no"), *args, str(bad)]) == 1
    assert "error:" in capsys.readouterr().out
    assert not (tmp_path / "no").exists()
