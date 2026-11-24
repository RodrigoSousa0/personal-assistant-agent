"""The step repository (AD-37, migration 038) and the owner-edit write of title and due.

The contract the TV2 slices consume: ordinals and kinds assigned by the repository, one step per
typed kind, the 20-step and six-per-plan caps, text only from the owner, a compare-and-set on the
step's own revision that a repeated command passes through, owner-scoped reads, and the owner's
custom text redacted by erasure. Every fixture is synthetic."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    ERASED_STEP_LABEL,
    Connection,
    ConnectionState,
    Obligation,
    ObligationStep,
    PlannedStep,
    RuntimeMode,
    StepKind,
    StepOrigin,
    StepState,
    TimeWindow,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
    step_progress,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.obligation_steps import StepRepository
from pa.db.obligations import ObligationRepository
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store
from pa.obligations.service import ObligationService

OWNER = OwnerId("owner_steps")
OTHER = OwnerId("owner_other")
CONN = ConnectionId("conn_control")
OTHER_CONN = ConnectionId("conn_other")
# 25 Oct 2026, 00:30 and 01:30 UTC: 02:30 CEST and 02:30 CET, the hour Brussels lives twice.
FIRST_PASS = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)
SECOND_PASS = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)
TRAVEL_TEMPLATE = (
    PlannedStep(kind=StepKind.CHECK_CALENDAR, due_offset_days=-30),
    PlannedStep(kind=StepKind.RESEARCH, due_offset_days=-21),
    PlannedStep(kind=StepKind.DECIDE, due_offset_days=None),
    PlannedStep(kind=StepKind.BOOK, due_offset_days=-14),
    PlannedStep(kind=StepKind.CONFIRM, due_offset_days=None),
)


def ctx(owner: OwnerId = OWNER) -> TrustedContext:
    return issue_trusted_context(owner, TrustedChannel.CLI, RuntimeMode.FIXTURE)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    opened = open_store(tmp_path / "pa.db", now=FIRST_PASS)
    for owner, conn_id in ((OWNER, CONN), (OTHER, OTHER_CONN)):
        opened.connections.register_connection(
            ctx(owner),
            Connection(
                connection_id=conn_id,
                owner_id=owner,
                provider="chat_fixture",
                provider_principal="principal_1",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            FIRST_PASS,
        )
    yield opened
    opened.close()


@pytest.fixture
def repo(store: Store) -> StepRepository:
    return StepRepository(store.db)


def _task(store: Store, message: str = "m1", owner: OwnerId = OWNER) -> Obligation:
    return (
        ObligationService(store)
        .create_owner_authored(
            ctx(owner),
            connection_id=CONN if owner == OWNER else OTHER_CONN,
            chat_id="chat_control",
            message_id=message,
            title=f"Task from {message}",
            due=TimeWindow(label="soon", uncertain=True),
            at=FIRST_PASS,
            now=FIRST_PASS,
        )
        .obligation
    )


def _append(
    store: Store,
    task: Obligation,
    planned: tuple[PlannedStep, ...],
    origin: StepOrigin = StepOrigin.TEMPLATE,
    owner: OwnerId = OWNER,
) -> tuple[ObligationStep, ...]:
    with store.writer.transaction() as conn:
        return StepRepository.append_typed(
            conn,
            owner,
            task.obligation_id,
            planned,
            origin=origin,
            obligation_revision=task.revision,
            now=FIRST_PASS,
        )


def _custom(store: Store, task: Obligation, label: str, owner: OwnerId = OWNER) -> ObligationStep:
    with store.writer.transaction() as conn:
        return StepRepository.add_custom(
            conn,
            owner,
            task.obligation_id,
            label,
            obligation_revision=task.revision,
            now=FIRST_PASS,
        )


def _set(
    store: Store, step: ObligationStep, to: StepState, expected: int, now: datetime = SECOND_PASS
) -> ObligationStep:
    with store.writer.transaction() as conn:
        return StepRepository.set_state(
            conn, step.owner_id, step.step_id, to_state=to, expected_revision=expected, now=now
        )


def _category(exc: pytest.ExceptionInfo[PaError]) -> ErrorCategory:
    return exc.value.category


# --- append_typed -------------------------------------------------------------------------------


def test_a_template_becomes_numbered_todo_steps_in_its_order(
    store: Store, repo: StepRepository
) -> None:
    task = _task(store)
    added = _append(store, task, TRAVEL_TEMPLATE)
    assert [(s.ordinal, s.kind, s.due_offset_days) for s in added] == [
        (1, StepKind.CHECK_CALENDAR, -30),
        (2, StepKind.RESEARCH, -21),
        (3, StepKind.DECIDE, None),
        (4, StepKind.BOOK, -14),
        (5, StepKind.CONFIRM, None),
    ]
    assert {(s.state, s.origin, s.revision, s.label) for s in added} == {
        (StepState.TODO, StepOrigin.TEMPLATE, 1, None)
    }
    assert {s.obligation_revision for s in added} == {task.revision}
    assert repo.list_steps(ctx(), task.obligation_id) == added


def test_a_template_applied_twice_and_a_plan_that_repeats_add_nothing_new(
    store: Store, repo: StepRepository
) -> None:
    task = _task(store)
    _append(store, task, TRAVEL_TEMPLATE)
    assert _append(store, task, TRAVEL_TEMPLATE) == ()
    planned = (
        PlannedStep(kind=StepKind.BOOK, due_offset_days=-3),  # already there
        PlannedStep(kind=StepKind.PAY, due_offset_days=-7),
        PlannedStep(kind=StepKind.PAY, due_offset_days=-1),  # repeated in the answer
        PlannedStep(kind=StepKind.REPLY, due_offset_days=None),
    )
    added = _append(store, task, planned, StepOrigin.PLANNER)
    assert [(s.ordinal, s.kind, s.due_offset_days, s.origin) for s in added] == [
        (6, StepKind.PAY, -7, StepOrigin.PLANNER),
        (7, StepKind.REPLY, None, StepOrigin.PLANNER),
    ]
    assert len(repo.list_steps(ctx(), task.obligation_id)) == 7


def test_a_kind_the_owner_skipped_is_not_planned_again(store: Store, repo: StepRepository) -> None:
    task = _task(store)
    (research,) = _append(store, task, (PlannedStep(kind=StepKind.RESEARCH, due_offset_days=None),))
    _set(store, research, StepState.SKIPPED, expected=1)
    planned = (PlannedStep(kind=StepKind.RESEARCH, due_offset_days=-5),)
    assert _append(store, task, planned, StepOrigin.PLANNER) == ()
    (kept,) = repo.list_steps(ctx(), task.obligation_id)
    assert kept.state is StepState.SKIPPED


def test_a_plan_adds_at_most_six_and_never_as_the_owner(store: Store) -> None:
    task = _task(store)
    seven = tuple(
        PlannedStep.model_validate({"kind": kind, "due_offset_days": None})
        for kind in ("check_calendar", "research", "decide", "book", "pay", "submit", "reply")
    )
    with pytest.raises(PaError) as too_many:
        _append(store, task, seven, StepOrigin.PLANNER)
    assert _category(too_many) is ErrorCategory.INVALID_INPUT
    with pytest.raises(PaError) as as_owner:
        _append(store, task, TRAVEL_TEMPLATE, StepOrigin.OWNER)
    assert _category(as_owner) is ErrorCategory.INVALID_INPUT
    # A template is not a plan: the cap is the planner's.
    assert len(_append(store, task, seven, StepOrigin.TEMPLATE)) == 7


def test_nothing_is_added_past_twenty_steps(store: Store, repo: StepRepository) -> None:
    task = _task(store)
    for number in range(19):
        _custom(store, task, f"Owner step {number}")
    added = _append(store, task, TRAVEL_TEMPLATE)
    assert [s.ordinal for s in added] == [20]
    assert len(repo.list_steps(ctx(), task.obligation_id)) == 20
    with pytest.raises(PaError) as full:
        _custom(store, task, "One too many")
    assert _category(full) is ErrorCategory.INVALID_INPUT


def test_steps_are_added_only_to_the_owners_own_obligation(store: Store) -> None:
    theirs = _task(store, "m9", owner=OTHER)
    with pytest.raises(PaError) as typed:
        _append(store, theirs, TRAVEL_TEMPLATE, owner=OWNER)
    with pytest.raises(PaError) as custom:
        _custom(store, theirs, "Mine now", owner=OWNER)
    assert _category(typed) is _category(custom) is ErrorCategory.INVALID_INPUT


# --- add_custom ---------------------------------------------------------------------------------


def test_the_owners_step_holds_their_words_after_the_typed_ones(store: Store) -> None:
    task = _task(store)
    _append(store, task, TRAVEL_TEMPLATE[:2])
    step = _custom(store, task, "Pedir o recibo ao senhorio")
    assert (step.ordinal, step.kind, step.origin, step.label) == (
        3,
        StepKind.CUSTOM,
        StepOrigin.OWNER,
        "Pedir o recibo ao senhorio",
    )


@pytest.mark.parametrize("label", ["", "two\nlines", " padded", "x" * 121, "nul\x00"])
def test_an_unusable_label_is_a_typed_refusal_and_writes_nothing(
    store: Store, repo: StepRepository, label: str
) -> None:
    task = _task(store)
    with pytest.raises(PaError) as refused:
        _custom(store, task, label)
    assert _category(refused) is ErrorCategory.INVALID_INPUT
    assert repo.list_steps(ctx(), task.obligation_id) == ()


# --- set_state ----------------------------------------------------------------------------------


def test_a_step_moves_with_a_compare_and_set_on_its_own_revision(
    store: Store, repo: StepRepository
) -> None:
    task = _task(store)
    first, *_ = _append(store, task, TRAVEL_TEMPLATE)
    done = _set(store, first, StepState.DONE, expected=1)
    assert (done.state, done.revision, done.updated_at) == (StepState.DONE, 2, SECOND_PASS)
    assert repo.list_steps(ctx(), task.obligation_id)[0] == done
    # The obligation is not touched: no revision, so no approval or preparation moves.
    after = ObligationRepository(store.db).get_obligation(ctx(), task.obligation_id)
    assert after is not None and after.revision == task.revision
    with pytest.raises(PaError) as stale:
        _set(store, done, StepState.SKIPPED, expected=1)
    assert _category(stale) is ErrorCategory.STALE_REVISION
    assert _set(store, done, StepState.SKIPPED, expected=2).revision == 3


def test_the_same_command_delivered_twice_changes_nothing_the_second_time(
    store: Store, repo: StepRepository
) -> None:
    task = _task(store)
    first, *_ = _append(store, task, TRAVEL_TEMPLATE)
    once = _set(store, first, StepState.DONE, expected=1)
    # The repeat read revision 1 before the first one landed; it is already done, so it passes.
    again = _set(store, first, StepState.DONE, expected=1, now=SECOND_PASS + timedelta(hours=1))
    assert again == once
    assert repo.list_steps(ctx(), task.obligation_id)[0].revision == 2


def test_another_owners_step_is_unknown_and_time_never_goes_backwards(store: Store) -> None:
    theirs = _task(store, "m9", owner=OTHER)
    (their_step,) = _append(store, theirs, TRAVEL_TEMPLATE[:1], owner=OTHER)
    with pytest.raises(PaError) as unknown, store.writer.transaction() as conn:
        StepRepository.set_state(
            conn,
            OWNER,
            their_step.step_id,
            to_state=StepState.DONE,
            expected_revision=1,
            now=SECOND_PASS,
        )
    assert _category(unknown) is ErrorCategory.INVALID_INPUT
    earlier = _set(store, their_step, StepState.DONE, expected=1, now=FIRST_PASS - timedelta(1))
    assert earlier.updated_at == their_step.updated_at == FIRST_PASS


# --- reads --------------------------------------------------------------------------------------


def test_reads_are_scoped_to_the_owner_and_grouped_for_a_list(
    store: Store, repo: StepRepository
) -> None:
    mine = _task(store, "m1")
    empty = _task(store, "m2")
    theirs = _task(store, "m9", owner=OTHER)
    _append(store, mine, TRAVEL_TEMPLATE)
    _append(store, theirs, TRAVEL_TEMPLATE, owner=OTHER)
    assert repo.list_steps(ctx(), theirs.obligation_id) == ()
    grouped = repo.steps_by_obligation(
        ctx(), [mine.obligation_id, empty.obligation_id, theirs.obligation_id]
    )
    assert set(grouped) == {mine.obligation_id}
    assert [s.ordinal for s in grouped[mine.obligation_id]] == [1, 2, 3, 4, 5]
    assert repo.steps_by_obligation(ctx(), []) == {}
    with store.db.reader() as conn:
        assert (
            StepRepository.at_ordinal(conn, OWNER, mine.obligation_id, 4)
            == (grouped[mine.obligation_id][3])
        )
        assert StepRepository.at_ordinal(conn, OWNER, mine.obligation_id, 6) is None
        assert StepRepository.at_ordinal(conn, OWNER, theirs.obligation_id, 1) is None


def test_progress_reads_from_stored_steps(store: Store, repo: StepRepository) -> None:
    task = _task(store)
    steps = _append(store, task, TRAVEL_TEMPLATE)
    _set(store, steps[0], StepState.DONE, expected=1)
    _set(store, steps[1], StepState.DONE, expected=1)
    _set(store, steps[2], StepState.SKIPPED, expected=1)
    assert step_progress(repo.list_steps(ctx(), task.obligation_id)) == (2, 4)


# --- erasure ------------------------------------------------------------------------------------


def test_erasing_the_tasks_source_redacts_the_owners_step_text_and_keeps_the_steps(
    store: Store, repo: StepRepository
) -> None:
    task = _task(store)
    _append(store, task, TRAVEL_TEMPLATE[:2])
    _custom(store, task, "Call the travel agent")
    erase_event_body(store, ctx(), EventId(task.evidence[0].source_event_id))
    steps = repo.list_steps(ctx(), task.obligation_id)
    assert [(s.kind, s.label) for s in steps] == [
        (StepKind.CHECK_CALENDAR, None),
        (StepKind.RESEARCH, None),
        (StepKind.CUSTOM, ERASED_STEP_LABEL),
    ]
    redacted = ObligationRepository(store.db).get_obligation(ctx(), task.obligation_id)
    assert redacted is not None and redacted.title == ERASED_STEP_LABEL


# --- ObligationRepository.update_details --------------------------------------------------------


def test_the_owners_rename_and_due_are_written_with_a_compare_and_set(store: Store) -> None:
    task = _task(store)
    due = TimeWindow(start=SECOND_PASS, zone="Europe/Brussels", label="02:30 CET", uncertain=False)
    edited = task.model_copy(
        update={
            "title": "Renamed by the owner",
            "due": due,
            "revision": task.revision + 1,
            "updated_at": SECOND_PASS,
        }
    )
    with store.writer.transaction() as conn:
        ObligationRepository.update_details(conn, edited, task.revision)
    stored = ObligationRepository(store.db).get_obligation(ctx(), task.obligation_id)
    assert stored is not None
    assert (stored.title, stored.due, stored.revision, stored.updated_at) == (
        "Renamed by the owner",
        due,
        task.revision + 1,
        SECOND_PASS,
    )
    assert (stored.state, stored.evidence, stored.tentative) == (
        task.state,
        task.evidence,
        task.tentative,
    )
    with pytest.raises(PaError) as stale, store.writer.transaction() as conn:
        ObligationRepository.update_details(conn, edited, task.revision)  # read before the edit
    assert _category(stale) is ErrorCategory.STALE_REVISION
    other_owner = edited.model_copy(update={"owner_id": OTHER, "revision": task.revision + 2})
    with pytest.raises(PaError) as foreign, store.writer.transaction() as conn:
        ObligationRepository.update_details(conn, other_owner, task.revision + 1)
    assert _category(foreign) is ErrorCategory.STALE_REVISION  # no row: indistinguishable


def test_a_link_still_never_writes_the_title_or_the_due(store: Store) -> None:
    task = _task(store)
    changed = task.model_copy(
        update={
            "title": "Not written by update",
            "due": TimeWindow(start_day=SECOND_PASS.date(), uncertain=False),
            "revision": task.revision + 1,
        }
    )
    with store.writer.transaction() as conn:
        ObligationRepository.update(conn, changed, task.revision)
    stored = ObligationRepository(store.db).get_obligation(ctx(), task.obligation_id)
    assert stored is not None
    assert (stored.title, stored.due, stored.revision) == (task.title, task.due, task.revision + 1)
