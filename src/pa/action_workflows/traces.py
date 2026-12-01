"""The action-trace store (AD-35 section 3.2, D7.6a): one row per authenticated owner turn that
called a tool, written by the hook after the turn and read by the idle draft pass.

A trace keeps the tool IDs in order, each argument's binding class, the result kinds and outcomes,
and the argument values only for a call made before third-party text entered the turn, and only
until the trace is skipped or, for a drafted one, until the check pass has decided its draft
(`blank`). The row derives from `event:<message_event>` and is
deleted by the erasure triggers of migration 042 with that message.

The store is synchronous like the other stores; the caller wraps it in `blocking`.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

from pa.action_workflows.store import refuse_erased_sources
from pa.core.action_workflows import ActionTrace, SkipReason, TraceStatus
from pa.core.canonical import canonical_json
from pa.core.clock import Clock
from pa.core.models import RuntimeMode, TrustedChannel, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import Store

MAX_PENDING_LIMIT = 100
_LOG = logging.getLogger(__name__)


class ActionTraceStore(Protocol):
    def record(
        self, ctx: TrustedContext, trace: ActionTrace, extra_sources: Sequence[str] = ()
    ) -> bool:
        """Store `trace`. False when this `turn_id` is already stored (a duplicate delivery of
        the same message is one trace). A source message erased meanwhile is `stale_revision`.
        `extra_sources` are `event:` refs the turn's values may have been copied from (earlier
        messages the pack showed): the trace, and any workflow made from it, goes with each one.
        A ref that is not an event of this owner is dropped (it cannot be erased with anything);
        an erased or retracted one refuses the trace."""
        ...

    def get(self, ctx: TrustedContext, trace_id: str) -> ActionTrace | None: ...

    def pending(self, ctx: TrustedContext, limit: int = 10) -> tuple[ActionTrace, ...]:
        """Traces still waiting for the draft pass, oldest first."""
        ...

    def mark(
        self,
        ctx: TrustedContext,
        trace_id: str,
        status: TraceStatus,
        skip_reason: SkipReason | None = None,
        shape_hash: str | None = None,
    ) -> bool:
        """Settle a pending trace once: False when it is gone or already settled."""
        ...

    def blank(self, ctx: TrustedContext, trace_id: str) -> bool:
        """Drop the argument values of a drafted trace (the check has decided its draft). False
        when it is gone or not drafted."""
        ...

    def skipped(
        self, ctx: TrustedContext, reason: SkipReason, limit: int = MAX_PENDING_LIMIT
    ) -> tuple[ActionTrace, ...]:
        """The newest traces settled as skipped for `reason`, at most `limit` (D7.6e)."""
        ...

    def prune_settled(self, ctx: TrustedContext, before: datetime) -> int:
        """Delete settled traces older than `before` with their derivation rows (D7.6e)."""
        ...


def _require_trusted(ctx: TrustedContext) -> None:
    if not isinstance(ctx, TrustedContext):
        raise PaError(ErrorCategory.PERMISSION_DENIED, "a trusted context is required")
    if ctx.channel is TrustedChannel.FIXTURE and ctx.mode is not RuntimeMode.FIXTURE:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "the fixture channel needs fixture mode")


def _is_event(conn: sqlite3.Connection, ctx: TrustedContext, ref: str) -> bool:
    if not ref.startswith("event:"):
        return False
    row = conn.execute(
        "SELECT 1 FROM source_events WHERE owner_id = ? AND event_id = ?",
        (ctx.owner_id, ref.removeprefix("event:")),
    ).fetchone()
    return row is not None


def _blank_values(data: dict) -> None:
    for call in data["calls"]:
        for arg in call["args"]:
            arg["value"] = None


class SqliteActionTraceStore:
    def __init__(self, store: Store, clock: Clock) -> None:
        self._store = store
        self._clock = clock

    def record(
        self, ctx: TrustedContext, trace: ActionTrace, extra_sources: Sequence[str] = ()
    ) -> bool:
        _require_trusted(ctx)
        ref = f"event:{trace.message_event}"
        with self._store.writer.transaction() as conn:
            refs = [
                ref,
                *(r for r in dict.fromkeys(extra_sources) if r != ref and _is_event(conn, ctx, r)),
            ]
            refuse_erased_sources(conn, ctx, refs)
            try:
                done = conn.execute(
                    "INSERT INTO action_traces (owner_id, trace_id, turn_id, status, skip_reason,"
                    " shape_hash, interface, resource_id, trace_json, at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT (owner_id, turn_id) DO NOTHING",
                    (
                        ctx.owner_id,
                        trace.trace_id,
                        trace.turn_id,
                        trace.status.value,
                        None if trace.skip_reason is None else trace.skip_reason.value,
                        trace.shape_hash,
                        trace.interface.value,
                        trace.resource_id,
                        canonical_json(trace).decode("utf-8"),
                        to_text(trace.at),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise PaError(
                    ErrorCategory.STALE_REVISION, "that trace ID is already used"
                ) from exc
            if done.rowcount != 1:
                return False
            for source in refs:
                conn.execute(
                    "INSERT OR IGNORE INTO action_workflow_derivations"
                    " (owner_id, subject_kind, subject_id, source_ref) VALUES (?, 'trace', ?, ?)",
                    (ctx.owner_id, trace.trace_id, source),
                )
        return True

    def get(self, ctx: TrustedContext, trace_id: str) -> ActionTrace | None:
        _require_trusted(ctx)
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT trace_json FROM action_traces WHERE owner_id = ? AND trace_id = ?",
                (ctx.owner_id, trace_id),
            ).fetchone()
        return None if row is None else ActionTrace.model_validate_json(row["trace_json"])

    def pending(self, ctx: TrustedContext, limit: int = 10) -> tuple[ActionTrace, ...]:
        _require_trusted(ctx)
        with self._store.db.reader() as conn:
            rows: Sequence[sqlite3.Row] = conn.execute(
                "SELECT trace_id, trace_json FROM action_traces WHERE owner_id = ?"
                " AND status = 'pending' ORDER BY at, trace_id LIMIT ?",
                (ctx.owner_id, max(1, min(limit, MAX_PENDING_LIMIT))),
            ).fetchall()
        found: list[ActionTrace] = []
        for row in rows:
            try:
                found.append(ActionTrace.model_validate_json(row["trace_json"]))
            except ValueError as exc:  # settled, or it would hold one of the pass's slots forever
                _LOG.warning("an action trace row was settled as skipped (%s)", type(exc).__name__)
                self._skip_unreadable(ctx, row["trace_id"])
        return tuple(found)

    def _skip_unreadable(self, ctx: TrustedContext, trace_id: str) -> None:
        with self._store.writer.transaction() as conn:
            conn.execute(
                "UPDATE action_traces SET status = 'skipped', skip_reason = ? WHERE owner_id = ?"
                " AND trace_id = ? AND status = 'pending'",
                (SkipReason.UNCLASSIFIED_ARG.value, ctx.owner_id, trace_id),
            )

    def mark(
        self,
        ctx: TrustedContext,
        trace_id: str,
        status: TraceStatus,
        skip_reason: SkipReason | None = None,
        shape_hash: str | None = None,
    ) -> bool:
        _require_trusted(ctx)
        if status is TraceStatus.PENDING:
            raise PaError(ErrorCategory.INVALID_INPUT, "a trace is settled, not made pending")
        with self._store.writer.transaction() as conn:
            row = conn.execute(
                "SELECT trace_json FROM action_traces WHERE owner_id = ? AND trace_id = ?"
                " AND status = 'pending'",
                (ctx.owner_id, trace_id),
            ).fetchone()
            if row is None:
                return False
            settled = ActionTrace.model_validate_json(row["trace_json"]).model_copy(
                update={"status": status, "skip_reason": skip_reason, "shape_hash": shape_hash}
            )
            # `model_copy` does not validate: build it again so the status rules apply.
            data = settled.model_dump()
            if status is TraceStatus.SKIPPED:
                # Skipped: nothing will read the values again (data minimisation). A drafted trace
                # keeps them for the check, which replays the draft against them (`blank`).
                _blank_values(data)
            settled = ActionTrace.model_validate(data)
            done = conn.execute(
                "UPDATE action_traces SET status = ?, skip_reason = ?, shape_hash = ?,"
                " trace_json = ? WHERE owner_id = ? AND trace_id = ? AND status = 'pending'",
                (
                    status.value,
                    None if skip_reason is None else skip_reason.value,
                    shape_hash,
                    canonical_json(settled).decode("utf-8"),
                    ctx.owner_id,
                    trace_id,
                ),
            )
        return done.rowcount == 1

    def blank(self, ctx: TrustedContext, trace_id: str) -> bool:
        _require_trusted(ctx)
        with self._store.writer.transaction() as conn:
            row = conn.execute(
                "SELECT trace_json FROM action_traces WHERE owner_id = ? AND trace_id = ?"
                " AND status = 'drafted'",
                (ctx.owner_id, trace_id),
            ).fetchone()
            if row is None:
                return False
            data = ActionTrace.model_validate_json(row["trace_json"]).model_dump()
            _blank_values(data)
            conn.execute(
                "UPDATE action_traces SET trace_json = ? WHERE owner_id = ? AND trace_id = ?",
                (
                    canonical_json(ActionTrace.model_validate(data)).decode("utf-8"),
                    ctx.owner_id,
                    trace_id,
                ),
            )
        return True

    def skipped(
        self, ctx: TrustedContext, reason: SkipReason, limit: int = MAX_PENDING_LIMIT
    ) -> tuple[ActionTrace, ...]:
        _require_trusted(ctx)
        with self._store.db.reader() as conn:
            rows: Sequence[sqlite3.Row] = conn.execute(
                "SELECT trace_json FROM action_traces WHERE owner_id = ? AND status = 'skipped'"
                " AND skip_reason = ? ORDER BY at DESC, trace_id LIMIT ?",
                (ctx.owner_id, reason.value, max(1, min(limit, MAX_PENDING_LIMIT))),
            ).fetchall()
        readable: list[ActionTrace] = []
        for r in rows:
            try:
                readable.append(ActionTrace.model_validate_json(r["trace_json"]))
            except ValueError:  # an unreadable row settled by `pending` has nothing to review
                continue
        return tuple(readable)

    def prune_settled(self, ctx: TrustedContext, before: datetime) -> int:
        """Delete traces that are no longer pending and are older than `before`, with their
        derivation rows, in one transaction (D7.6e). A pending trace is never touched."""
        _require_trusted(ctx)
        cutoff = to_text(before)
        with self._store.writer.transaction() as conn:
            conn.execute(
                "DELETE FROM action_workflow_derivations WHERE owner_id = ? AND"
                " subject_kind = 'trace' AND subject_id IN (SELECT trace_id FROM action_traces"
                " WHERE owner_id = ? AND status <> 'pending' AND at < ?)",
                (ctx.owner_id, ctx.owner_id, cutoff),
            )
            done = conn.execute(
                "DELETE FROM action_traces WHERE owner_id = ? AND status <> 'pending' AND at < ?",
                (ctx.owner_id, cutoff),
            )
        return done.rowcount
