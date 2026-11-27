"""The steps of a task (AD-37 section 1): the kind templates, the owner's step service and what a
plan view needs.

A step is a row of `obligation_steps` that the owner can see and tick off. This module decides what
the repository (`pa.db.obligation_steps`) does not: which typed steps a kind starts with, who may
change a step, and how a step reads. Three rules hold everywhere here.

- A step change never moves the obligation's revision and writes no obligation event. A revision
  cancels the approvals pinned to the task, re-derives its reminders and starts a new preparation
  (deep review F4); ticking off a step must cost none of that. The step's own `revision` is the
  compare-and-set.
- A step never creates a job, an effect or an approval, and never closes the task.
- Only the owner writes a word of a step. The label of every typed kind is code text; a custom
  step holds the owner's one line, which `clean_step_text` bounds.
"""

from __future__ import annotations

import sqlite3
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from pa.channel.owner_text import label
from pa.core.models import (
    MAX_STEP_LABEL_CHARS,
    Obligation,
    ObligationKind,
    ObligationState,
    ObligationStep,
    PlannableStepKind,
    PlannedStep,
    StepKind,
    StepOrigin,
    StepState,
    TimeWindow,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.obligation_steps import StepRepository, step_from_row
from pa.db.obligations import ObligationRepository
from pa.db.store import Store
from pa.memory.evidence import require_owner_channel
from pa.obligations.reminders import due_day

# What each kind of task starts with. No offsets: a guessed date is worse than none. The planner
# (TV2-b) adds the rest, and the owner adds their own.
TEMPLATES: dict[ObligationKind, tuple[PlannableStepKind, ...]] = {
    ObligationKind.TRAVEL: (
        StepKind.CHECK_CALENDAR,
        StepKind.RESEARCH,
        StepKind.DECIDE,
        StepKind.BOOK,
        StepKind.CONFIRM,
    ),
    ObligationKind.BILL: (StepKind.PAY, StepKind.CONFIRM),
    ObligationKind.DEADLINE: (StepKind.SUBMIT, StepKind.CONFIRM),
    ObligationKind.MEETING: (StepKind.CHECK_CALENDAR, StepKind.REPLY),
    ObligationKind.OTHER: (),
}

_FINISHED = frozenset({ObligationState.CLOSED, ObligationState.CANCELLED})


def seed_template(
    conn: sqlite3.Connection, obligation: Obligation, now: datetime
) -> tuple[ObligationStep, ...]:
    """Give an active task the typed steps of its kind, inside the transaction that wrote the
    revision that left it active. Idempotent: the repository adds a kind only once, so a link, a
    reopen or a second call adds nothing. A task that is not active gets none."""
    if obligation.state is not ObligationState.ACTIVE:
        return ()
    template = TEMPLATES.get(obligation.kind, ())
    if not template:
        return ()
    return StepRepository.append_typed(
        conn,
        obligation.owner_id,
        obligation.obligation_id,
        [PlannedStep(kind=kind, due_offset_days=None) for kind in template],
        origin=StepOrigin.TEMPLATE,
        obligation_revision=obligation.revision,
        now=now,
    )


def clean_step_text(text: str) -> str:
    """The owner's step text as one single-spaced line of 1 to 120 characters. A line break, a
    control or format character (a bidi override hides text on display) is `invalid_input`; so is
    an empty or longer text. The words themselves are read by nobody: no list, no pattern."""
    if any(unicodedata.category(char) in {"Cc", "Cf", "Zl", "Zp"} for char in text):
        raise PaError(ErrorCategory.INVALID_INPUT, "a step is one line of plain text")
    clean = " ".join(text.split())
    if not clean or len(clean) > MAX_STEP_LABEL_CHARS:
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            f"a step is one line of 1 to {MAX_STEP_LABEL_CHARS} characters",
        )
    return clean


@dataclass(frozen=True, slots=True)
class StepChange:
    """The step after a change, and whether this call changed it (False for a repeat: the step
    was already in the state asked for)."""

    step: ObligationStep
    changed: bool


class StepService:
    """The owner's step changes, each in one writer transaction with the obligation read inside
    it. Only an owner channel reaches them; a worker is `permission_denied`. Another owner's task
    looks the same as one that does not exist."""

    def __init__(self, store: Store) -> None:
        self._store = store
        self._repo = StepRepository(store.db)

    def steps(self, ctx: TrustedContext, obligation_id: str) -> tuple[ObligationStep, ...]:
        return self._repo.list_steps(ctx, obligation_id)

    def mark(
        self,
        ctx: TrustedContext,
        obligation_id: str,
        ordinal: int,
        state: StepState,
        *,
        now: datetime,
    ) -> StepChange:
        """`/step <task> <n> done|skip`: move the step the owner calls number `ordinal`. The step
        is read in this transaction, so the compare-and-set is on the revision just read; a step
        already in `state` is a repeat and changes nothing. A task that is finished keeps its
        steps readable and unchangeable (`invalid_input`)."""
        require_owner_channel(ctx)
        with self._store.writer.transaction() as conn:
            self._require_open(conn, ctx, obligation_id)
            step = StepRepository.at_ordinal(conn, ctx.owner_id, obligation_id, ordinal)
            if step is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "the task has no step with that number")
            if step.state is state:
                return StepChange(step, changed=False)
            moved = StepRepository.set_state(
                conn,
                ctx.owner_id,
                step.step_id,
                to_state=state,
                expected_revision=step.revision,
                now=now,
            )
            return StepChange(moved, changed=True)

    def mark_pinned(
        self,
        ctx: TrustedContext,
        step_id: str,
        *,
        expected_revision: int,
        state: StepState,
        now: datetime,
        obligation_id: str | None = None,
    ) -> StepChange:
        """A held change (D4.20) applied on the owner's tap: the step the owner was asked about,
        by its ID, and the step's own revision at that time. A step that moved since is
        `stale_revision`, even when the task's revision did not move; the task's revision is not
        compared at all (a step change never moves it). `obligation_id`, when given, is the task the
        owner was shown the step on: a step of another task is `stale_revision`."""
        require_owner_channel(ctx)
        with self._store.writer.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM obligation_steps WHERE owner_id = ? AND step_id = ?",
                (ctx.owner_id, step_id),
            ).fetchone()
            if row is None:
                raise PaError(ErrorCategory.STALE_REVISION, "that step no longer exists")
            step = step_from_row(row)
            if obligation_id is not None and step.obligation_id != obligation_id:
                raise PaError(ErrorCategory.STALE_REVISION, "that step is not on that task")
            if step.revision != expected_revision:
                raise PaError(
                    ErrorCategory.STALE_REVISION, "the step changed since the owner was asked"
                )
            self._require_open(conn, ctx, step.obligation_id)
            if step.state is state:
                return StepChange(step, changed=False)
            moved = StepRepository.set_state(
                conn,
                ctx.owner_id,
                step.step_id,
                to_state=state,
                expected_revision=expected_revision,
                now=now,
            )
            return StepChange(moved, changed=True)

    def add(
        self, ctx: TrustedContext, obligation_id: str, text: str, *, now: datetime
    ) -> ObligationStep:
        """`/step <task> add <text>`: the owner's own step, numbered after the rest. It works on
        any task that is not finished, with or without steps (a task made before steps existed has
        none until its next revision). A text that is not one clean line, or the 21st step, is
        `invalid_input` and writes nothing."""
        require_owner_channel(ctx)
        clean = clean_step_text(text)
        with self._store.writer.transaction() as conn:
            obligation = self._require_open(conn, ctx, obligation_id)
            return StepRepository.add_custom(
                conn,
                ctx.owner_id,
                obligation_id,
                clean,
                obligation_revision=obligation.revision,
                now=now,
            )

    @staticmethod
    def _require_open(
        conn: sqlite3.Connection, ctx: TrustedContext, obligation_id: str
    ) -> Obligation:
        obligation = ObligationRepository.get(conn, ctx.owner_id, obligation_id)
        if obligation is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown obligation")
        if obligation.state in _FINISHED:
            raise PaError(ErrorCategory.INVALID_INPUT, "the steps of a finished task cannot change")
        return obligation


# --- what a plan view shows -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PlanEntry:
    """One line of `/plan`: the number the owner types, the state, the words code wrote for a typed
    kind (`words`), the owner's own text for a custom step (`custom`, else None; the view hides it
    where titles are hidden) and the day it is due by when the task's due is certain and the step
    has an offset."""

    ordinal: int
    kind: StepKind
    state: StepState
    words: str
    custom: str | None
    by: date | None


def step_words(kind: StepKind, language: str | None = None) -> str:
    """The code's words for a kind of step, in the owner's language."""
    return label(f"step_{kind.value}", language)


def step_by_day(step: ObligationStep, due: TimeWindow) -> date | None:
    """The day a step is due by: the task's due day minus the step's offset in days, on the
    Brussels calendar. None unless the due is certain and dated and the step has an offset."""
    if step.due_offset_days is None:
        return None
    day = due_day(due)
    return None if day is None else day + timedelta(days=step.due_offset_days)


def plan_entries(
    steps: Sequence[ObligationStep], due: TimeWindow, language: str | None = None
) -> list[PlanEntry]:
    return [
        PlanEntry(
            ordinal=step.ordinal,
            kind=step.kind,
            state=step.state,
            words=step_words(step.kind, language),
            custom=step.label,
            by=step_by_day(step, due),
        )
        for step in steps
    ]
