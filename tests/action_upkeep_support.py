"""A migrated world and an `IdleDeps` for the AD-35 upkeep tests (D7.6e). Synthetic only."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from pa.action_workflows.idle import IdleDeps
from pa.action_workflows.lifecycle import NullWorkflowIndex, StoreLifecycle
from pa.action_workflows.offers import OfferResult, OfferStatus
from pa.action_workflows.runner import RunStatus
from pa.action_workflows.store import ActionWorkflowStore, WorkflowSignal
from pa.action_workflows.traces import SqliteActionTraceStore
from pa.core.action_workflows import (
    ActionTrace,
    ActionWorkflow,
    ActionWorkflowState,
    ActivationVia,
    EffectClass,
    SignalKind,
    SkipReason,
    StoredActionWorkflow,
)
from pa.core.clock import Clock
from pa.core.models import OwnerInterface, TrustedContext
from tests.action_workflow_support import World, reads_workflow

S = ActionWorkflowState


class SkippingTraces(SqliteActionTraceStore):
    """The one extra read `signals.SkippedTraces` asks of a trace store (D7.6b adds it for real)."""

    def skipped(self, ctx: TrustedContext, reason: SkipReason) -> tuple[ActionTrace, ...]:
        with self._store.db.reader() as conn:
            rows: Sequence[sqlite3.Row] = conn.execute(
                "SELECT trace_json FROM action_traces WHERE owner_id = ? AND status = 'skipped'"
                " AND skip_reason = ? ORDER BY at, trace_id",
                (ctx.owner_id, reason.value),
            ).fetchall()
        return tuple(ActionTrace.model_validate_json(r["trace_json"]) for r in rows)


class SpyOffers:
    """Records what `/workflows on` asked for and answers as a desk would."""

    def __init__(self, status: OfferStatus = OfferStatus.HELD) -> None:
        self.status = status
        self.asked: list[tuple[str, int, OwnerInterface, str]] = []

    def offer_undo(
        self,
        ctx: TrustedContext,
        stored: StoredActionWorkflow,
        asked_in: OwnerInterface,
        resource_id: str,
    ) -> OfferResult:
        return OfferResult(OfferStatus.UNAVAILABLE, reason="unused")

    def offer_switch_on(
        self,
        ctx: TrustedContext,
        stored: StoredActionWorkflow,
        asked_in: OwnerInterface,
        resource_id: str,
    ) -> OfferResult:
        self.asked.append(
            (stored.workflow.workflow_id, stored.workflow.version, asked_in, resource_id)
        )
        return OfferResult(
            self.status, item_id="held_1" if self.status is OfferStatus.HELD else None
        )


async def run_now(work: Any) -> Any:
    return work()


def make_deps(
    workflows: ActionWorkflowStore,
    traces: SqliteActionTraceStore,
    ctx: TrustedContext,
    clock: Clock,
    offers: SpyOffers | None = None,
) -> IdleDeps:
    return IdleDeps(
        store=workflows,
        traces=traces,
        lifecycle=StoreLifecycle(workflows, NullWorkflowIndex()),
        offers=offers or SpyOffers(),
        index=NullWorkflowIndex(),
        model=cast(Any, None),  # upkeep makes no model call: a use of it fails loudly
        model_lock=cast(Any, None),
        blocking=run_now,
        ctx=ctx,
        channel=None,
        undos=None,
        clock=clock,
    )


class UpkeepWorld(World):
    def __init__(self, folder: Path) -> None:
        super().__init__(folder)
        self.traces = SkippingTraces(self.store, self.clock)
        self.lifecycle = StoreLifecycle(self.workflows, NullWorkflowIndex())
        self.offers = SpyOffers()

    def deps(self) -> IdleDeps:
        return make_deps(self.workflows, self.traces, self.ctx, self.clock, self.offers)

    def active(self, wf: ActionWorkflow, event: str = "evt_1") -> StoredActionWorkflow:
        """Draft, check and switch on (a `changes` one with the owner's code, as the desk would)."""
        self.draft(wf, event)
        self.workflows.set_state(self.ctx, wf.workflow_id, wf.version, S.CHECKED, self.hash_of(wf))
        via = (
            ActivationVia.OWNER_CODE
            if wf.effect_class is EffectClass.CHANGES
            else ActivationVia.AUTO_READS
        )
        return self.workflows.set_state(
            self.ctx, wf.workflow_id, wf.version, S.ACTIVE, self.hash_of(wf), via
        )

    def many(self, count: int) -> list[ActionWorkflow]:
        """`count` distinct reads workflows (a distinct shape and ID each)."""
        return [
            reads_workflow(f"aw_n{i}", f"atr_n{i}", shape=f"s{i}").model_copy(
                update={"name": f"flow-{i}"}
            )
            for i in range(count)
        ]

    def state(self, wf: ActionWorkflow, version: int = 1) -> ActionWorkflowState:
        found = self.workflows.get(self.ctx, wf.workflow_id, version)
        assert found is not None
        return found.state

    def run(
        self,
        wf: ActionWorkflow,
        status: RunStatus,
        *,
        turn: str,
        when: datetime | None = None,
        version: int = 1,
        calls: int = 0,
    ) -> None:
        from pa.action_workflows.runner import RunRecord

        assert self.workflows.record_run(
            self.ctx,
            RunRecord(
                run_id=f"run_{turn}",
                workflow_id=wf.workflow_id,
                version=version,
                turn_id=turn,
                at=when or self.clock.now(),
                status=status,
                model_calls=calls,
            ),
        )

    def signal(
        self, wf: ActionWorkflow, kind: SignalKind, turn: str, when: datetime | None = None
    ) -> None:
        self.workflows.record_signal(
            self.ctx,
            WorkflowSignal(
                workflow_id=wf.workflow_id,
                version=wf.version,
                kind=kind,
                at=when or self.clock.now(),
                turn_id=turn,
            ),
        )

    def history_row(self, wf: ActionWorkflow, op: str, actor: str, reason: str) -> None:
        """A row another slice writes (D7.6c's Undo), put in by hand."""
        from pa.db.codec import to_text

        with self.store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO action_workflow_history (owner_id, workflow_id, version, op, actor,"
                " reason_code, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    self.ctx.owner_id,
                    wf.workflow_id,
                    wf.version,
                    op,
                    actor,
                    reason,
                    to_text(self.clock.now()),
                ),
            )

    def rows(self, sql: str) -> list[sqlite3.Row]:
        with self.store.db.reader() as conn:
            return conn.execute(sql).fetchall()

    def count(self, table: str) -> int:
        return self.rows(f"SELECT count(*) AS n FROM {table}")[0]["n"]  # noqa: S608 - test table
