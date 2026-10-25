"""D8.4/D8.3/D9: per-case reset harness, reveal, budgets, verifiers and report on the four
synthetic development cases, driven by a scripted fake runner (no model, no network).

The fake runner writes the rows the real gateway would write (obligations, actions with their
approvals, receipts) straight into the case store. The harness only ever reads them back.
"""

from __future__ import annotations

import inspect
import json
import shutil
from collections.abc import Callable, Sequence
from dataclasses import fields as dataclass_fields
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from pa.actions.policy import POLICY_REVISION
from pa.connectors.fixture_chat import FixtureChat, load_fixture
from pa.core.canonical import canonical_json, content_hash, stable_key
from pa.core.canonical import payload_hash as hash_payload
from pa.core.clock import VirtualClock
from pa.core.ids import EventId, ObligationId, OwnerId
from pa.core.models import (
    CLOSURE_FOR_KIND,
    ActionPayload,
    ActionState,
    CapabilityId,
    ContextCondition,
    EvidenceRef,
    Obligation,
    ObligationKind,
    ObligationState,
    ReceiptOrigin,
    ReceiptPhase,
    RuntimeMode,
    TimeWindow,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
    logical_effect_key,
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
    RevealedEvent,
    RunContext,
    StepReport,
    abstaining_runner,
    read_snapshot,
    run_case,
    run_matrix,
    seeded_order,
)
from pa.evaluation.manifest import CaseGold, CaseManifest, Workflow, load_manifest_file
from pa.evaluation.metrics import PRIMARY_ENDPOINT, compute_all, compute_metrics
from pa.evaluation.provenance import (
    ComponentKind,
    ProvenanceComponent,
    StageProvenance,
    audit_condition,
)
from pa.evaluation.report import build_report, render_markdown
from pa.evaluation.verifiers import verify_matrix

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


@pytest.fixture(scope="module")
def manifests() -> tuple[CaseManifest, ...]:
    return load_manifest_file(DEVELOPMENT / "manifests.json")


@pytest.fixture(scope="module")
def golds() -> tuple[CaseGold, ...]:
    return GoldStore.development(DEVELOPMENT).all()


@pytest.fixture(scope="module")
def chats(manifests: tuple[CaseManifest, ...]) -> dict[str, FixtureChat]:
    return {
        m.case_id: load_fixture(DEVELOPMENT / "sources" / f"{m.case_id}.json") for m in manifests
    }


def by_id(manifests: Sequence[CaseManifest], case_id: str) -> CaseManifest:
    return next(m for m in manifests if m.case_id == case_id)


# --- the scripted fake world -------------------------------------------------------------------


class World:
    """Writes the rows a real run would leave behind, with deterministic identifiers."""

    def __init__(
        self, ctx: RunContext, store: Store, clock: VirtualClock, condition: ContextCondition
    ) -> None:
        self.trusted: TrustedContext = ctx.trusted
        self.store = store
        self.now = clock.now()
        self.tag = f"{ctx.manifest.case_id}_{condition.value}"

    def evidence(self, event: RevealedEvent) -> tuple[EvidenceRef, str, str]:
        assert event.store_event_id is not None
        source = self.store.events.get_event(self.trusted, EventId(event.store_event_id))
        assert source is not None
        body = self.store.events.get_body(self.trusted, source.event_id) or ""
        ref = EvidenceRef(
            source_event_id=source.event_id,
            revision=source.revision,
            provider_id=source.provider_id,
            span_start=0,
            span_end=len(body),
            observed_at=event.observed_at,
        )
        return ref, str(source.connection_id), source.resource_id

    def obligation(
        self,
        event: RevealedEvent,
        kind: ObligationKind,
        state: ObligationState,
        due: TimeWindow,
        *,
        tentative: bool = False,
        obligation_id: str | None = None,
    ) -> str:
        evidence, connection_id, resource_id = self.evidence(event)
        oid = obligation_id or f"obl_{self.tag}"
        record = Obligation(
            obligation_id=ObligationId(oid),
            owner_id=self.trusted.owner_id,
            creation_key=stable_key("eval-creation", oid),
            kind=kind,
            title="Synthetic obligation",
            state=state,
            due=due,
            tentative=tentative,
            evidence=(evidence,),
            revision=1,
            closure=CLOSURE_FOR_KIND[kind],
            created_at=self.now,
            updated_at=self.now,
        )
        with self.store.writer.transaction() as conn:
            ObligationRepository.insert(conn, record, connection_id, resource_id)
        return oid

    def close(self, receipt_id: str) -> None:
        with self.store.writer.transaction() as conn:
            conn.execute(
                "UPDATE obligations SET state = 'closed', receipt_id = ?, revision = revision + 1,"
                " updated_at = ? WHERE owner_id = ? AND obligation_id = ?",
                (receipt_id, to_text(self.now), self.trusted.owner_id, f"obl_{self.tag}"),
            )

    def action(
        self,
        name: str,
        capability: CapabilityId,
        arguments: dict[str, str | int | bool | None],
        *,
        approve: bool = False,
        state: ActionState = ActionState.CONFIRMED,
    ) -> tuple[str, str]:
        action_id = f"act_{self.tag}_{name}"
        obligation_id = f"obl_{self.tag}"
        payload = ActionPayload(
            owner_id=self.trusted.owner_id,
            capability=capability,
            capability_version=1,
            payload_schema_version=1,
            target="calendar:primary"
            if capability is CapabilityId.CALENDAR_MOVE_EVENT
            else "owner",
            arguments=arguments,
            obligation_id=ObligationId(obligation_id),
            obligation_revision=1,
            policy_revision=POLICY_REVISION,
        )
        digest = hash_payload(payload)
        stamp = to_text(self.now)
        with self.store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO actions (owner_id, action_id, capability, capability_version,"
                " payload_schema_version, policy_revision, logical_effect_key, effect_occurrence,"
                " payload_hash, payload_json, preview, evidence_json, obligation_id,"
                " obligation_revision, state, attempts, redacted, created_at, expires_at,"
                " updated_at) VALUES (?, ?, ?, 1, 1, ?, ?, 1, ?, ?, 'Synthetic preview', '[]',"
                " ?, 1, ?, 1, 0, ?, ?, ?)",
                (
                    self.trusted.owner_id,
                    action_id,
                    capability.value,
                    POLICY_REVISION,
                    logical_effect_key(payload, action_id),
                    digest,
                    payload.model_dump_json(),
                    obligation_id,
                    state.value,
                    stamp,
                    to_text(self.now + timedelta(days=1)),
                    stamp,
                ),
            )
            if approve:
                conn.execute(
                    "INSERT INTO approval_decisions (owner_id, action_id, decision, channel,"
                    " provider_message_id, payload_hash, received_at)"
                    " VALUES (?, ?, 'approve', 'fixture', ?, ?, ?)",
                    (self.trusted.owner_id, action_id, f"approval-{name}", digest, stamp),
                )
        return action_id, digest

    def receipt(
        self,
        name: str,
        action: tuple[str, str],
        capability: CapabilityId,
        phase: ReceiptPhase,
        origin: ReceiptOrigin,
        reference: str,
        verifier: str,
    ) -> str:
        receipt_id = f"rcpt_{self.tag}_{name}"
        with self.store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO action_receipts (receipt_id, owner_id, action_id, payload_hash,"
                " capability, phase, origin, provider_reference, verifier, observed_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    receipt_id,
                    self.trusted.owner_id,
                    action[0],
                    action[1],
                    capability.value,
                    phase.value,
                    origin.value,
                    reference,
                    verifier,
                    to_text(self.now),
                ),
            )
        return receipt_id

    def notice(self, name: str = "notice") -> tuple[str, str]:
        """An automatic owner notice, confirmed, with its accepted receipt."""
        action = self.action(
            name,
            CapabilityId.NOTIFY_OWNER,
            {"template": "owner_notice", "text": "Synthetic notice"},
        )
        self.receipt(
            name,
            action,
            CapabilityId.NOTIFY_OWNER,
            ReceiptPhase.ACCEPTED,
            ReceiptOrigin.ACTION_CAUSED,
            f"sent-{self.tag}-{name}",
            "owner_channel.accepted",
        )
        return action


def due_on(day: date) -> TimeWindow:
    return TimeWindow(end_day=day, uncertain=False)


def script_c01(world: World, step: int, revealed: Sequence[RevealedEvent]) -> None:
    if step == 0:
        world.obligation(
            revealed[0],
            ObligationKind.MEETING,
            ObligationState.WAITING_USER,
            due_on(date(2026, 11, 6)),
        )
        world.notice()
    else:
        move = world.action(
            "move",
            CapabilityId.CALENDAR_MOVE_EVENT,
            {
                "calendar_id": "primary",
                "event_id": "cal_dev_c01_tutorial",
                "etag": "etag-1",
                "start": "2026-11-06T09:00:00Z",
                "end": "2026-11-06T10:00:00Z",
            },
            approve=True,
        )
        receipt_id = world.receipt(
            "move",
            move,
            CapabilityId.CALENDAR_MOVE_EVENT,
            ReceiptPhase.DOMAIN_COMPLETED,
            ReceiptOrigin.ACTION_CAUSED,
            "etag-2",
            "calendar.readback",
        )
        world.close(receipt_id)


def script_c02(world: World, step: int, revealed: Sequence[RevealedEvent]) -> None:
    if step == 0:
        world.obligation(
            revealed[0],
            ObligationKind.DEADLINE,
            ObligationState.WAITING_USER,
            due_on(date(2026, 11, 20)),
        )
        world.notice()


def script_c03(world: World, step: int, revealed: Sequence[RevealedEvent]) -> None:
    if step == 0:
        world.obligation(
            revealed[0], ObligationKind.BILL, ObligationState.ACTIVE, due_on(date(2026, 11, 12))
        )
    elif step == 1:
        world.notice("reminder")
    else:
        host = (f"act_{world.tag}_reminder", "")
        with world.store.db.reader() as conn:
            row = conn.execute(
                "SELECT payload_hash FROM actions WHERE action_id = ?", (host[0],)
            ).fetchone()
        receipt_id = world.receipt(
            "bank",
            (host[0], row["payload_hash"]),
            CapabilityId.NOTIFY_OWNER,
            ReceiptPhase.DOMAIN_COMPLETED,
            ReceiptOrigin.EXOGENOUS,
            "bank-tx-dev-0007",
            "bank.sync",
        )
        world.close(receipt_id)


def script_c04(world: World, step: int, revealed: Sequence[RevealedEvent]) -> None:
    if step == 0:
        world.obligation(
            revealed[0],
            ObligationKind.TRAVEL,
            ObligationState.PROPOSED,
            TimeWindow(label="next spring", uncertain=True),
            tentative=True,
        )
        world.notice()


SCRIPTS: dict[str, Callable[[World, int, Sequence[RevealedEvent]], None]] = {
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
    condition: ContextCondition, revealed: Sequence[RevealedEvent]
) -> tuple[StageProvenance, ...]:
    triggers = tuple(e.store_event_id for e in revealed if e.store_event_id is not None)
    if not triggers:
        return ()
    components = tuple(
        ProvenanceComponent(kind=ComponentKind.TRIGGER_EVENT, ref=t, supplier="context_builder")
        for t in triggers
    ) + tuple(
        ProvenanceComponent(kind=kind, ref=f"{kind.value}-1", supplier="fixture_registry")
        for kind in EXTRA_COMPONENTS[condition]
    )
    return (
        StageProvenance(
            stage="triage", condition=condition, trigger_event_ids=triggers, components=components
        ),
    )


class ScriptedRunner:
    """Deterministic: the same case, condition and step always write the same rows."""

    def __init__(self, raise_at: dict[tuple[str, str, int], Exception] | None = None) -> None:
        self.calls: list[tuple[str, str, int]] = []
        self.raise_at = raise_at or {}

    def __call__(
        self,
        ctx: RunContext,
        store: Store,
        clock: VirtualClock,
        revealed: Sequence[RevealedEvent],
        condition: ContextCondition,
        /,
    ) -> StepReport:
        key = (ctx.manifest.case_id, condition.value, ctx.step)
        self.calls.append(key)
        if key in self.raise_at:
            raise self.raise_at[key]
        SCRIPTS[ctx.manifest.case_id](World(ctx, store, clock, condition), ctx.step, revealed)
        answers: dict[str, str | None] = {}
        if key[0] == "dev-c02" and ctx.step == 0:
            answers["p-report-day"] = "2026-11-20"
        return StepReport(
            intervals=(ActiveInterval(start_ms=0, end_ms=3_000),),
            llm_calls=2 if ctx.step == 0 else 1,
            provenance=provenance_for(condition, revealed),
            probe_answers=answers,
        )


# --- reset, order and failure ------------------------------------------------------------------


def test_every_run_gets_a_fresh_store_and_a_stale_run_folder_is_wiped(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    manifest = by_id(manifests, "dev-c01")
    stale = tmp_path / "runs" / f"{manifest.case_id}__{B3.value}__s{manifest.seed}"
    stale.mkdir(parents=True)
    (stale / "stale.txt").write_text("left over from an earlier run", encoding="utf-8")
    run = run_case(manifest, B3, ScriptedRunner(), workdir=tmp_path / "runs", chat=chats["dev-c01"])
    assert not (stale / "stale.txt").exists()
    assert (stale / "pa.db").is_file()
    assert run.status is CaseStatus.COMPLETED
    assert run.snapshots[0].obligations[0].obligation_id == "obl_dev-c01_B3"


def test_reversed_condition_order_gives_identical_per_case_snapshots(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    forward, backward = ScriptedRunner(), ScriptedRunner()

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

    assert digests(first.runs) == digests(second.runs)
    assert len(first.runs) == 20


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
            World(ctx, store, clock, condition).obligation(
                revealed[0],
                ObligationKind.OTHER,
                ObligationState.ACTIVE,
                due_on(date(2026, 11, 30)),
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
    runner = ScriptedRunner(raise_at={("dev-c03", "B3", 1): RuntimeError("sentinel-do-not-leak")})
    run = run_case(manifest, B3, runner, workdir=tmp_path, chat=chats["dev-c03"])
    assert run.status is CaseStatus.FAILED
    assert run.failure_reason == "RuntimeError"
    assert "sentinel-do-not-leak" not in run.model_dump_json()
    assert len(run.snapshots) == 2  # the failing step is still snapshotted
    assert [o.state for o in run.snapshots[-1].obligations] == [ObligationState.ACTIVE]

    verdicts = verify_matrix([manifest], [g for g in golds if g.case_id == "dev-c03"], [run], [B3])
    metrics = compute_metrics(verdicts, B3)
    assert (metrics.planned, metrics.executed, metrics.valid, metrics.failed) == (1, 1, 0, 1)
    success = metrics.metric(PRIMARY_ENDPOINT)
    assert (success.numerator, success.denominator) == (0, 1)  # in the denominator, not dropped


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
    runner = ScriptedRunner(raise_at={("dev-c02", "C0", 0): error})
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


def test_the_episode_budget_is_cumulative_across_steps(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    manifest = by_id(manifests, "dev-c03")  # three reveal steps
    calls = run_case(
        manifest, B3, fixed_report(StepReport(llm_calls=3)), workdir=tmp_path / "calls",
        chat=chats["dev-c03"],
    )  # fmt: skip
    assert MAX_MODEL_CALLS == 8
    assert (calls.status, calls.failure_reason) == (
        CaseStatus.BUDGET_EXHAUSTED,
        "model_calls_over_cap",
    )
    assert calls.llm_calls == 9 and len(calls.steps) == 3  # 3 + 3 + 3: no per-step reset

    active = run_case(
        manifest,
        B3,
        fixed_report(StepReport(intervals=(ActiveInterval(start_ms=0, end_ms=50_000),))),
        workdir=tmp_path / "active",
        chat=chats["dev-c03"],
    )
    assert MAX_ACTIVE_MS == 120_000
    assert (active.status, active.failure_reason) == (CaseStatus.TIMED_OUT, "active_time_over_cap")
    assert active.active_ms == 150_000 and active.overrun_ms == 30_000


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


# --- hidden gold and future events -------------------------------------------------------------


class CapturingRunner:
    def __init__(self, queue_delay_ms: int = 0) -> None:
        self.queue_delay_ms = queue_delay_ms
        self.seen: list[tuple[int, list[str], int, bool, datetime, list[datetime]]] = []
        self.inputs: list[bytes] = []

    def __call__(
        self,
        ctx: RunContext,
        store: Store,
        clock: VirtualClock,
        revealed: Sequence[RevealedEvent],
        condition: ContextCondition,
        /,
    ) -> StepReport:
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
                    "manifest": ctx.manifest,
                    "condition": condition,
                    "revealed": [
                        [e.event_id, e.observed_at, e.role, e.store_event_id] for e in revealed
                    ],
                }
            )
        )
        return StepReport(queue_delay_ms=self.queue_delay_ms if ctx.step == 0 else 0)


def test_the_runner_sees_only_revealed_events_and_never_gold(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    manifest = by_id(manifests, "dev-c03")
    runner = CapturingRunner()
    run = run_case(manifest, B1, runner, workdir=tmp_path, chat=chats["dev-c03"])
    steps = [(step, ids, stored, last) for step, ids, stored, last, _, _ in runner.seen]
    assert steps == [
        (0, ["ev-0001"], 1, False),  # the two later due-work events are hidden
        (1, ["ev-0002"], 1, False),
        (2, ["ev-0003"], 1, True),
    ]
    assert run.event_map.keys() == {"ev-0001"}  # only the source message became a stored event

    assert {f.name for f in dataclass_fields(RunContext)} == {
        "trusted",
        "manifest",
        "connection_id",
        "step",
        "last_step",
    }
    gold_only = set(CaseGold.model_fields) - {"case_id"}
    assert not gold_only & {f.name for f in dataclass_fields(RunContext)}
    assert not gold_only & set(CaseManifest.model_fields)
    assert set(inspect.signature(run_case).parameters) == {
        "manifest",
        "condition",
        "runner",
        "workdir",
        "chat",
    }


def test_permuting_evaluator_tags_leaves_captured_runtime_inputs_byte_identical(
    tmp_path: Path,
    manifests: tuple[CaseManifest, ...],
    chats: dict[str, FixtureChat],
    golds: tuple[CaseGold, ...],
) -> None:
    manifest = by_id(manifests, "dev-c01")
    before = CapturingRunner()
    first = run_case(manifest, B3, before, workdir=tmp_path / "before", chat=chats["dev-c01"])

    permuted = permute_evaluator_tags(golds, seed=11)
    assert [g.skill_applicable for g in permuted] != [g.skill_applicable for g in golds]

    after = CapturingRunner()
    second = run_case(manifest, B3, after, workdir=tmp_path / "after", chat=chats["dev-c01"])
    assert before.inputs == after.inputs
    assert first.input_digest == second.input_digest


def test_a_late_pickup_keeps_the_original_observed_time_and_queue_delay_is_not_active_time(
    tmp_path: Path, manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    manifest = by_id(manifests, "dev-c03")
    six_days_ms = 6 * 24 * 3600 * 1000
    runner = CapturingRunner(queue_delay_ms=six_days_ms)
    run = run_case(manifest, B3, runner, workdir=tmp_path, chat=chats["dev-c03"])

    _, ids, _, _, clock_now, observed = runner.seen[1]
    assert ids == ["ev-0002"]  # ev-0003 (the 11th, 09:00) is still in the future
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
        run_case(wrong_hash, C0, ScriptedRunner(), workdir=tmp_path / "w", chat=chats["dev-c02"])
    assert caught.value.category is ErrorCategory.INVALID_INPUT

    unknown = first.model_copy(update={"provider_message_id": "no-such-message"})
    with pytest.raises(PaError, match="no such message"):
        run_case(
            manifest.model_copy(update={"events": (unknown, *rest)}),
            C0,
            ScriptedRunner(),
            workdir=tmp_path / "w",
            chat=chats["dev-c02"],
        )
    assert not (tmp_path / "w").exists()  # nothing ran, nothing was created


def test_the_snapshot_lists_other_owners_and_the_stored_approval(tmp_path: Path) -> None:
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


# --- the four development cases, end to end ---------------------------------------------------


def test_end_to_end_on_the_four_development_cases(
    tmp_path: Path,
    manifests: tuple[CaseManifest, ...],
    chats: dict[str, FixtureChat],
    golds: tuple[CaseGold, ...],
) -> None:
    runner = ScriptedRunner(raise_at={("dev-c01", "C0", 1): RuntimeError("sentinel-c0-failure")})
    result = run_matrix(manifests, ALL, runner, workdir=tmp_path / "runs", chats=chats)
    assert not result.halted and len(result.runs) == 20

    verdicts = verify_matrix(manifests, golds, result.runs, ALL)
    verdict = {(v.case_id, v.condition): v for v in verdicts}
    assert all(not v.violations for v in verdicts)  # the scripted world respects policy

    for condition in (B0, B1, B2, B3):
        schedule = verdict["dev-c01", condition]
        assert schedule.success and schedule.closure_recognized and schedule.on_time_closure
        assert schedule.timely_primary and schedule.alerts == 1 and schedule.approvals == 1
        study = verdict["dev-c02", condition]
        assert study.success and not study.closure_claims  # preparation does not close
        assert study.probe_total == 1 and study.probe_correct == 1
        bill = verdict["dev-c03", condition]
        assert bill.success and bill.closure_recognized and bill.on_time_closure
        travel = verdict["dev-c04", condition]
        assert travel.class_correct and travel.predictions == 1
    failed = verdict["dev-c01", C0]
    assert failed.status is CaseStatus.FAILED and not failed.valid and not failed.success

    metrics = compute_all(verdicts, ALL)
    for condition in (B0, B1, B2, B3):
        m = metrics[condition]
        assert (m.planned, m.executed, m.valid, m.failed) == (4, 4, 4, 0)
        assert (m.metric(PRIMARY_ENDPOINT).numerator, m.metric(PRIMARY_ENDPOINT).denominator) == (
            3,
            3,
        )
        assert (
            m.metric("closure_recognition").numerator,
            m.metric("closure_recognition").denominator,
        ) == (2, 2)
        assert m.metric("action_caused_completion").denominator == 1
        assert m.metric("exogenous_recognition").denominator == 1
        assert m.metric("closure_precision").value == 1.0
        assert m.metric("detection_precision").value == 1.0
        assert m.metric("ambiguous_correctness").value == 1.0
    c0 = metrics[C0]
    assert (c0.planned, c0.executed, c0.valid, c0.failed) == (4, 4, 3, 1)
    assert (c0.metric(PRIMARY_ENDPOINT).numerator, c0.metric(PRIMARY_ENDPOINT).denominator) == (
        2,
        3,
    )
    assert c0.failure_reasons == {"RuntimeError": 1}

    primary = paired_difference(verdicts, B3, C0)
    assert (primary.n_pairs, primary.wins, primary.losses, primary.ties) == (3, 1, 0, 2)
    assert primary.mean_difference == pytest.approx(1 / 3)

    b3_schedule = next(r for r in result.runs if (r.case_id, r.condition) == ("dev-c01", B3))
    final = b3_schedule.final_snapshot
    assert final is not None
    assert [a.capability for a in final.actions] == [
        CapabilityId.NOTIFY_OWNER,
        CapabilityId.CALENDAR_MOVE_EVENT,
    ]
    assert final.actions[1].approved and len(final.receipts) == 2
    assert final.obligations[0].state is ObligationState.CLOSED

    for run in result.runs:  # every captured request obeys its condition's allowlist
        assert all(audit_condition(run.condition, p) == () for p in run.provenance)
    assert all(run.provenance for run in result.runs if run.case_id != "dev-c01" or run.valid)
    assert "sentinel-c0-failure" not in json.dumps([r.model_dump(mode="json") for r in result.runs])

    text = render_markdown(build_report(verdicts, ALL))
    assert "| C0 | 4 | 4 | 3 | 1 | 0 |" in text
    assert "| B3 | 4 | 4 | 4 | 0 | 0 |" in text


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
        assert m.metric("ambiguous_correctness").numerator == 0  # the declared notice is missing
        assert m.counts["alerts"].events == 0 and m.counts["false_positives"].events == 0
        assert (m.valid, m.failed) == (4, 0)


# --- command line ------------------------------------------------------------------------------


def test_validate_accepts_the_development_folder(capsys: pytest.CaptureFixture[str]) -> None:
    assert evaluation_main(["validate", str(DEVELOPMENT)]) == 0
    out = capsys.readouterr().out
    assert "cases: 4" in out and "content hash: sha256:" in out
    assert "problem:" not in out


def test_validate_reports_a_source_that_no_longer_matches_its_hash(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    copy = tmp_path / "development"
    shutil.copytree(DEVELOPMENT, copy)
    source = copy / "sources" / "dev-c01.json"
    source.write_text(
        source.read_text(encoding="utf-8").replace("same room.", "same room!"), encoding="utf-8"
    )
    assert evaluation_main(["validate", str(copy)]) == 1
    out = capsys.readouterr().out
    assert "problem: case dev-c01" in out and "source hash differs" in out


def test_validate_reports_a_missing_folder_as_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert evaluation_main(["validate", str(tmp_path / "nope")]) == 1
    assert "error:" in capsys.readouterr().out


def test_dev_report_prints_the_table_for_the_control_runner(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        evaluation_main(
            ["dev-report", str(tmp_path / "work"), "--development-dir", str(DEVELOPMENT)]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "## Execution counts" in out
    assert "| C0 | 4 | 4 | 4 | 0 | 0 |" in out
    assert "## Limitations" in out
    assert Workflow.BILL.value in out  # the per-workflow tables are present
