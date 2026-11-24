"""Step repository over migration 038's `obligation_steps` (AD-37).

Like `pa.db.obligations`, the write helpers take the caller's connection and never open a
transaction: a service runs one command's reads and writes inside one `Writer.transaction()`,
with the obligation read in that same transaction. The public reads open their own short
read-only connection and are scoped to the context's owner, so another owner's steps look the
same as missing ones.

Policy that is a property of the data lives here, so both callers (the kind templates and the
planner role) get it by construction: one step per typed kind, at most 20 steps, at most six
planner steps per call, text only in an owner's custom step. Which steps a kind gets, when the
planner runs and what the owner may change are the services' (`pa.obligations`, `pa.ops`).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from datetime import datetime

from pa.core.ids import ObligationId, OwnerId, StepId, new_id
from pa.core.models import (
    MAX_PLANNED_STEPS,
    MAX_STEPS_PER_OBLIGATION,
    ObligationStep,
    PlannedStep,
    StepKind,
    StepOrigin,
    StepState,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text, to_text
from pa.db.connection import Database


def step_from_row(row: sqlite3.Row) -> ObligationStep:
    return ObligationStep(
        step_id=StepId(row["step_id"]),
        owner_id=OwnerId(row["owner_id"]),
        obligation_id=ObligationId(row["obligation_id"]),
        ordinal=row["ordinal"],
        kind=StepKind(row["kind"]),
        label=row["label"],
        due_offset_days=row["due_offset_days"],
        state=StepState(row["state"]),
        origin=StepOrigin(row["origin"]),
        obligation_revision=row["obligation_revision"],
        revision=row["revision"],
        created_at=from_text(row["created_at"]),
        updated_at=from_text(row["updated_at"]),
    )


def _insert(conn: sqlite3.Connection, step: ObligationStep) -> None:
    conn.execute(
        "INSERT INTO obligation_steps (step_id, owner_id, obligation_id, ordinal, kind, label,"
        " due_offset_days, state, origin, obligation_revision, revision, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            step.step_id,
            step.owner_id,
            step.obligation_id,
            step.ordinal,
            step.kind.value,
            step.label,
            step.due_offset_days,
            step.state.value,
            step.origin.value,
            step.obligation_revision,
            step.revision,
            to_text(step.created_at),
            to_text(step.updated_at),
        ),
    )


class StepRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    # --- reads inside the caller's transaction ---------------------------------------------

    @staticmethod
    def steps(
        conn: sqlite3.Connection, owner_id: OwnerId, obligation_id: str
    ) -> tuple[ObligationStep, ...]:
        """The obligation's steps in ordinal order (the order the owner numbers them in)."""
        rows = conn.execute(
            "SELECT * FROM obligation_steps WHERE owner_id = ? AND obligation_id = ?"
            " ORDER BY ordinal",
            (owner_id, obligation_id),
        ).fetchall()
        return tuple(step_from_row(row) for row in rows)

    @staticmethod
    def at_ordinal(
        conn: sqlite3.Connection, owner_id: OwnerId, obligation_id: str, ordinal: int
    ) -> ObligationStep | None:
        """The step the owner calls number `ordinal` (`/step #h <n>`), or None."""
        row = conn.execute(
            "SELECT * FROM obligation_steps WHERE owner_id = ? AND obligation_id = ?"
            " AND ordinal = ?",
            (owner_id, obligation_id, ordinal),
        ).fetchone()
        return None if row is None else step_from_row(row)

    # --- writes inside the caller's transaction --------------------------------------------

    @staticmethod
    def append_typed(
        conn: sqlite3.Connection,
        owner_id: OwnerId,
        obligation_id: str,
        planned: Sequence[PlannedStep],
        *,
        origin: StepOrigin,
        obligation_revision: int,
        now: datetime,
    ) -> tuple[ObligationStep, ...]:
        """Append typed steps after the existing ones, as `todo`, and return the ones added.

        A kind the obligation already has, in any state (a step the owner skipped stays skipped),
        and a kind repeated in `planned` are left out, and nothing is added past the 20-step cap:
        a template applied twice or a planner answer that repeats itself adds nothing. Only the
        `template` and `planner` origins add typed steps here; at most six planner steps per call.
        An obligation that is not this owner's is `invalid_input`."""
        if origin is StepOrigin.OWNER:
            raise PaError(ErrorCategory.INVALID_INPUT, "an owner's step is added with add_custom")
        if origin is StepOrigin.PLANNER and len(planned) > MAX_PLANNED_STEPS:
            raise PaError(
                ErrorCategory.INVALID_INPUT, f"a plan adds at most {MAX_PLANNED_STEPS} steps"
            )
        _require_obligation(conn, owner_id, obligation_id)
        existing = StepRepository.steps(conn, owner_id, obligation_id)
        kinds = {step.kind for step in existing}
        ordinal = max((step.ordinal for step in existing), default=0)
        added: list[ObligationStep] = []
        for item in planned:
            if item.kind in kinds or ordinal >= MAX_STEPS_PER_OBLIGATION:
                continue
            kinds.add(item.kind)
            ordinal += 1
            step = ObligationStep(
                step_id=StepId(new_id("stp")),
                owner_id=owner_id,
                obligation_id=ObligationId(obligation_id),
                ordinal=ordinal,
                kind=item.kind,
                due_offset_days=item.due_offset_days,
                state=StepState.TODO,
                origin=origin,
                obligation_revision=obligation_revision,
                revision=1,
                created_at=now,
                updated_at=now,
            )
            _insert(conn, step)
            added.append(step)
        return tuple(added)

    @staticmethod
    def add_custom(
        conn: sqlite3.Connection,
        owner_id: OwnerId,
        obligation_id: str,
        label: str,
        *,
        obligation_revision: int,
        now: datetime,
    ) -> ObligationStep:
        """Append the owner's own step (`custom`, origin `owner`) with `label`, which the caller
        has already made one single-spaced line. A full obligation (20 steps) or a label the
        record refuses is `invalid_input`."""
        _require_obligation(conn, owner_id, obligation_id)
        last = conn.execute(
            "SELECT MAX(ordinal) FROM obligation_steps WHERE owner_id = ? AND obligation_id = ?",
            (owner_id, obligation_id),
        ).fetchone()[0]
        ordinal = (last or 0) + 1
        if ordinal > MAX_STEPS_PER_OBLIGATION:
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                f"a task has at most {MAX_STEPS_PER_OBLIGATION} steps",
            )
        try:
            step = ObligationStep(
                step_id=StepId(new_id("stp")),
                owner_id=owner_id,
                obligation_id=ObligationId(obligation_id),
                ordinal=ordinal,
                kind=StepKind.CUSTOM,
                label=label,
                state=StepState.TODO,
                origin=StepOrigin.OWNER,
                obligation_revision=obligation_revision,
                revision=1,
                created_at=now,
                updated_at=now,
            )
        except ValueError as exc:  # pydantic's ValidationError is a ValueError
            raise PaError(ErrorCategory.INVALID_INPUT, "the step text is not usable") from exc
        _insert(conn, step)
        return step

    @staticmethod
    def set_state(
        conn: sqlite3.Connection,
        owner_id: OwnerId,
        step_id: str,
        *,
        to_state: StepState,
        expected_revision: int,
        now: datetime,
    ) -> ObligationStep:
        """Move one step to `to_state` with a compare-and-set on the step's revision.

        A step already in `to_state` is returned unchanged with no write, so a command delivered
        twice changes nothing the second time. Otherwise a revision other than
        `expected_revision` is `stale_revision`, and an unknown step (or another owner's) is
        `invalid_input`. Any state may move to any other; the commands decide which they offer.
        `updated_at` never goes backwards."""
        row = conn.execute(
            "SELECT * FROM obligation_steps WHERE owner_id = ? AND step_id = ?",
            (owner_id, step_id),
        ).fetchone()
        if row is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown step")
        current = step_from_row(row)
        if current.state is to_state:
            return current
        if current.revision != expected_revision:
            raise PaError(
                ErrorCategory.STALE_REVISION,
                f"expected step revision {expected_revision}, current is {current.revision}",
            )
        moved = current.model_copy(
            update={
                "state": to_state,
                "revision": current.revision + 1,
                "updated_at": max(now, current.updated_at),
            }
        )
        cursor = conn.execute(
            "UPDATE obligation_steps SET state = ?, revision = ?, updated_at = ?"
            " WHERE owner_id = ? AND step_id = ? AND revision = ?",
            (
                moved.state.value,
                moved.revision,
                to_text(moved.updated_at),
                owner_id,
                step_id,
                expected_revision,
            ),
        )
        if cursor.rowcount != 1:
            raise PaError(ErrorCategory.STALE_REVISION, "step changed while being updated")
        return moved

    # --- owner-scoped reads ----------------------------------------------------------------

    def list_steps(self, ctx: TrustedContext, obligation_id: str) -> tuple[ObligationStep, ...]:
        with self._db.reader() as conn:
            return self.steps(conn, ctx.owner_id, obligation_id)

    def steps_by_obligation(
        self, ctx: TrustedContext, obligation_ids: Sequence[str]
    ) -> dict[ObligationId, tuple[ObligationStep, ...]]:
        """The steps of each named obligation of this owner, for a list view in one read. An
        obligation with no steps (or not this owner's) has no entry."""
        if not obligation_ids:
            return {}
        found: dict[ObligationId, list[ObligationStep]] = {}
        with self._db.reader() as conn:
            # One bound JSON array, not one placeholder per ID: no statement text is built from
            # the IDs, and no list is long enough to reach SQLite's variable limit.
            rows = conn.execute(
                "SELECT * FROM obligation_steps WHERE owner_id = ?"
                " AND obligation_id IN (SELECT value FROM json_each(?))"
                " ORDER BY obligation_id, ordinal",
                (ctx.owner_id, json.dumps(list(obligation_ids))),
            ).fetchall()
        for row in rows:
            step = step_from_row(row)
            found.setdefault(step.obligation_id, []).append(step)
        return {key: tuple(value) for key, value in found.items()}


def _require_obligation(conn: sqlite3.Connection, owner_id: OwnerId, obligation_id: str) -> None:
    exists = conn.execute(
        "SELECT 1 FROM obligations WHERE owner_id = ? AND obligation_id = ?",
        (owner_id, obligation_id),
    ).fetchone()
    if exists is None:
        # Another owner's obligation looks the same as one that does not exist.
        raise PaError(ErrorCategory.INVALID_INPUT, "unknown obligation")
