# ruff: noqa: F811  (the imported `prepared` fixture is named again as a test parameter)
"""H1b-A: held changes are bound to the owner and the exact change, not to a channel (AD-38 R5.3).

The edit book, the sites book, the disconnect book and the supervisor's app turns, over a real
database, the fake Bot API and a scripted model. The routes that decide an item from the app are
H1b-C's; these tests call the book's `take` the way the desk will. Synthetic data only.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pa.actions.adapters import FakeCalendar, FakeOwnerChannel
from pa.actions.proposals import ActionService
from pa.channel.edit_confirm import ChatEdits, EditKind, HeldEdit, present_edit
from pa.channel.result_lines import not_done
from pa.core.models import (
    ActionState,
    OwnerInterface,
    TimeWindow,
    TrustedChannel,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store, open_store
from pa.memory.conversation import (
    API_TERMINAL_PREFIX,
    APP_CHAT_ID,
    CLI_CHAT_ID,
    LAN_APP_PREFIX,
)
from pa.memory.notes import NoteKind, NoteSource, OwnerNotes
from pa.ops.runtime import Supervisor
from pa.web.commands import SitesCaller, SitesService
from pa.web.confirm import Binding
from pa.web.registry import SiteRegistry
from tests.integration.ask_support import put_event
from tests.integration.chat_support import ChatRig, make_rig, owner_ctx
from tests.integration.d6_support import CALENDAR_CONN, CONTROL_CHAT, CONTROL_CONN, OWNER
from tests.integration.d6_support import ctx as d6_ctx
from tests.integration.test_ask_john import Models, Prepared, ask_world, prepared  # noqa: F401  (the fixture)
from tests.integration.test_chat_edits import own_task, state_of
from tests.integration.test_interface_routing import Routing, app_id, put, reply_to, routing_rig
from tests.integration.test_run_supervisor import OWNER as RUN_OWNER_ID
from tests.integration.test_run_supervisor import running

OWNER_ID = str(OWNER)
APP = Binding(OWNER_ID, "app", "john-app")


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[ChatRig]:
    made = make_rig(tmp_path)
    yield made
    made.world.store.close()


def cli_ctx() -> Any:
    """What the app's request runs as: the owner on the `cli` channel (AD-36)."""
    return owner_ctx(TrustedChannel.CLI)


def owner_turn(rig: ChatRig, key: str = "m1", text: str = "I like tea") -> Any:
    """The owner's stored chat message a held change was asked in (its event is `derived_from`)."""
    return rig.log.record_owner_message(
        rig.ctx,
        connection_id=str(CONTROL_CONN),
        chat_id=CONTROL_CHAT,
        provider_message_id=f"om_{key}",
        text=text,
    )


def window(rig: ChatRig, days: int) -> str:
    return TimeWindow(
        end=rig.clock.now() + timedelta(days=days), zone="Europe/Brussels", uncertain=False
    ).model_dump_json()


def held_reschedule(rig: ChatRig, task_id: str, turn: Any, days: int = 5) -> HeldEdit:
    task = rig.env.obligations.get_obligation(rig.ctx, task_id)
    assert task is not None
    return HeldEdit(
        kind=EditKind.TASK_RESCHEDULE,
        target=task_id,
        revision=str(task.revision),
        when=window(rig, days),
        preview=f"Move the task to day {days}",
        turn_id=turn.turn_id,
        derived_from=(f"event:{turn.event_id}",),
    )


def held_done(rig: ChatRig, task_id: str, turn: Any) -> HeldEdit:
    task = rig.env.obligations.get_obligation(rig.ctx, task_id)
    assert task is not None
    return HeldEdit(
        kind=EditKind.TASK_DONE,
        target=task_id,
        revision=str(task.revision),
        preview="Mark the task done",
        turn_id=turn.turn_id,
        derived_from=(f"event:{turn.event_id}",),
    )


def telegram_binding(rig: ChatRig) -> Binding:
    return rig.binding()


# --- A1 to A7: the item layer over a real task --------------------------------------------------


def test_a1_an_edit_held_in_telegram_is_decided_by_owner_and_change_from_the_app(
    rig: ChatRig,
) -> None:
    turn = owner_turn(rig)
    task = own_task(rig)
    edit = held_done(rig, task, turn)
    edits = ChatEdits(rig.clock)
    issued = edits.hold_item(telegram_binding(rig), edit)

    done = edits.answer(
        cli_ctx(),
        rig.world.store,
        rig.clock,
        issued.item_id,
        edit.digest(),
        decider="app",
        approve=True,
    )

    assert done.applied and "Task done" in done.line
    assert state_of(rig, task).value == "closed"
    # The Telegram Yes then answers the fixed No and changes nothing more.
    late = edits.confirm(rig.ctx, rig.world.store, rig.clock, telegram_binding(rig), issued.code)
    assert not late.applied and late.line == not_done(ErrorCategory.PERMISSION_DENIED.value)
    assert edits.held(OWNER_ID) == ()
    tomb = edits.decided(OWNER_ID, issued.item_id)
    assert tomb is not None and (tomb.decider, tomb.answer) == ("app", "yes")


def test_a2_another_owners_id_or_this_id_under_another_owner_is_unknown_and_leaves_the_item(
    rig: ChatRig,
) -> None:
    turn = owner_turn(rig)
    task = own_task(rig)
    edit = held_done(rig, task, turn)
    edits = ChatEdits(rig.clock)
    issued = edits.hold_item(telegram_binding(rig), edit)

    for owner, item in (("synthetic_other", issued.item_id), (OWNER_ID, "cnf_not_an_item")):
        with pytest.raises(PaError) as caught:
            edits.take(owner, item, edit.digest(), decider="app")
        assert caught.value.category is ErrorCategory.PERMISSION_DENIED

    assert [i.item_id for i in edits.held(OWNER_ID)] == [issued.item_id]
    assert state_of(rig, task).value == "active"


def test_a3_a_changed_edit_keeps_the_item_and_the_first_digest_and_notice_stop_working(
    rig: ChatRig,
) -> None:
    turn = owner_turn(rig)
    task = own_task(rig)
    first = held_reschedule(rig, task, turn, days=5)
    second = held_reschedule(rig, task, turn, days=9)
    assert first.digest() != second.digest()
    edits = ChatEdits(rig.clock)
    one = edits.hold_item(telegram_binding(rig), first)
    two = edits.hold_item(telegram_binding(rig), second)

    assert two.item_id == one.item_id and two.code != one.code
    with pytest.raises(PaError) as caught:
        edits.take(OWNER_ID, one.item_id, first.digest(), decider="app")
    assert caught.value.category is ErrorCategory.STALE_REVISION
    # The first notice's Yes answers No and changes nothing.
    stale = edits.confirm(rig.ctx, rig.world.store, rig.clock, telegram_binding(rig), one.code)
    assert not stale.applied
    assert [i.digest for i in edits.held(OWNER_ID)] == [second.digest()]


def test_a3_two_step_changes_on_two_steps_of_one_task_are_two_items(rig: ChatRig) -> None:
    turn = owner_turn(rig)
    task = own_task(rig)

    def step(step_id: str) -> HeldEdit:
        return HeldEdit(
            kind=EditKind.TASK_STEP_DONE,
            target=task,
            step_id=step_id,
            step_revision="1",
            preview=f"Tick {step_id}",
            turn_id=turn.turn_id,
            derived_from=(f"event:{turn.event_id}",),
        )

    edits = ChatEdits(rig.clock)
    a = edits.hold_item(telegram_binding(rig), step("stp_1"))
    b = edits.hold_item(telegram_binding(rig), step("stp_2"))
    again = edits.hold_item(telegram_binding(rig), step("stp_1"))

    assert a.item_id != b.item_id and again.item_id == a.item_id
    assert len(edits.held(OWNER_ID)) == 2


def test_a3_a_new_task_is_one_item_per_title_and_two_kinds_on_one_target_are_two(
    rig: ChatRig,
) -> None:
    turn = owner_turn(rig)
    task = own_task(rig)
    edits = ChatEdits(rig.clock)

    def create(title: str) -> HeldEdit:
        return HeldEdit(
            kind=EditKind.TASK_CREATE,
            text=title,
            when=window(rig, 2),
            preview=title,
            turn_id=turn.turn_id,
            derived_from=(f"event:{turn.event_id}",),
        )

    one = edits.hold_item(telegram_binding(rig), create("Pay the rent"))
    two = edits.hold_item(telegram_binding(rig), create("Book the dentist"))
    done = edits.hold_item(telegram_binding(rig), held_done(rig, task, turn))
    moved = edits.hold_item(telegram_binding(rig), held_reschedule(rig, task, turn))

    assert len({one.item_id, two.item_id, done.item_id, moved.item_id}) == 4


def test_a4_a_task_that_moved_after_holding_changes_nothing_and_the_item_is_consumed(
    rig: ChatRig,
) -> None:
    turn = owner_turn(rig)
    task = own_task(rig)
    edit = held_done(rig, task, turn)
    edits = ChatEdits(rig.clock)
    issued = edits.hold_item(telegram_binding(rig), edit)
    rig.env.obligations.reschedule(
        rig.ctx,
        task,
        due=TimeWindow(
            end=rig.clock.now() + timedelta(days=7), zone="Europe/Brussels", uncertain=False
        ),
        expected_revision=rig.env.obligations.get_obligation(rig.ctx, task).revision,  # type: ignore[union-attr]  # the task exists
        now=rig.clock.now(),
    )

    answer = edits.answer(
        cli_ctx(),
        rig.world.store,
        rig.clock,
        issued.item_id,
        edit.digest(),
        decider="app",
        approve=True,
    )

    assert not answer.applied and answer.line == not_done(ErrorCategory.STALE_REVISION.value)
    assert state_of(rig, task).value == "active"
    assert edits.held(OWNER_ID) == ()  # consumed, not listed again


def test_a4_a_note_that_changed_after_holding_changes_nothing(rig: ChatRig) -> None:
    turn = owner_turn(rig)
    note_id = rig.seed_note("Owner likes tea", turn.event_id)
    from pa.channel.edit_confirm import note_revision

    note = next(n for n in rig.notes.list(rig.ctx) if n.note_id == note_id)
    edit = HeldEdit(
        kind=EditKind.NOTE_UPDATE,
        target=note_id,
        revision=note_revision(note),
        text="Owner likes green tea",
        preview="Change the note",
        turn_id=turn.turn_id,
        derived_from=(f"event:{turn.event_id}",),
    )
    edits = ChatEdits(rig.clock)
    issued = edits.hold_item(telegram_binding(rig), edit)
    rig.notes.update(
        rig.ctx,
        note_id,
        text="Owner likes coffee",
        turn_id="turn_other",
        source=NoteSource.MODEL_FROM_MESSAGE,
        derived_from=(f"event:{turn.event_id}",),
    )

    answer = edits.answer(
        cli_ctx(),
        rig.world.store,
        rig.clock,
        issued.item_id,
        edit.digest(),
        decider="app",
        approve=True,
    )

    assert not answer.applied
    assert [n.text for n in rig.notes.list(rig.ctx)] == ["Owner likes coffee"]
    assert edits.held(OWNER_ID) == ()


def race(*fns: Any) -> None:
    barrier = threading.Barrier(len(fns))

    def gated(fn: Any) -> None:
        barrier.wait()
        fn()

    threads = [threading.Thread(target=gated, args=(fn,)) for fn in fns]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


def test_a5_a_telegram_redeem_and_a_take_on_one_item_apply_once_every_round(
    rig: ChatRig,
) -> None:
    turn = owner_turn(rig)
    edits = ChatEdits(rig.clock)
    for n in range(50):
        task = own_task(rig, f"Task {n}")
        edit = held_done(rig, task, turn)
        issued = edits.hold_item(telegram_binding(rig), edit)
        results: list[bool] = []

        def tap(code: str = issued.code, results: list[bool] = results) -> None:
            results.append(
                edits.confirm(
                    rig.ctx, rig.world.store, rig.clock, telegram_binding(rig), code
                ).applied
            )

        def app(
            item: str = issued.item_id,
            digest: str = edit.digest(),
            results: list[bool] = results,
        ) -> None:
            results.append(
                edits.answer(
                    cli_ctx(),
                    rig.world.store,
                    rig.clock,
                    item,
                    digest,
                    decider="app",
                    approve=True,
                ).applied
            )

        race(tap, app)
        assert sorted(results) == [False, True]
        assert state_of(rig, task).value == "closed"


def test_a5_two_takes_on_one_item_apply_once_every_round(rig: ChatRig) -> None:
    turn = owner_turn(rig)
    edits = ChatEdits(rig.clock)
    for n in range(50):
        task = own_task(rig, f"Task {n}")
        edit = held_done(rig, task, turn)
        issued = edits.hold_item(telegram_binding(rig), edit)
        results: list[bool] = []

        def app(
            item: str = issued.item_id,
            digest: str = edit.digest(),
            results: list[bool] = results,
        ) -> None:
            results.append(
                edits.answer(
                    cli_ctx(),
                    rig.world.store,
                    rig.clock,
                    item,
                    digest,
                    decider="app",
                    approve=True,
                ).applied
            )

        race(app, app)
        assert sorted(results) == [False, True]


def test_a6_the_item_is_removed_before_the_apply_so_a_fault_leaves_nothing_changed(
    rig: ChatRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = owner_turn(rig)
    task = own_task(rig)
    edit = held_done(rig, task, turn)
    edits = ChatEdits(rig.clock)
    issued = edits.hold_item(telegram_binding(rig), edit)

    def broken(*_args: Any, **_kwargs: Any) -> list[str]:
        assert edits.held(OWNER_ID) == ()  # already gone when the apply starts
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the store went away")

    monkeypatch.setattr("pa.channel.edit_confirm.apply_edit", broken)
    first = edits.answer(
        cli_ctx(),
        rig.world.store,
        rig.clock,
        issued.item_id,
        edit.digest(),
        decider="app",
        approve=True,
    )
    monkeypatch.undo()
    retry = edits.answer(
        cli_ctx(),
        rig.world.store,
        rig.clock,
        issued.item_id,
        edit.digest(),
        decider="app",
        approve=True,
    )

    assert not first.applied and first.line == not_done(ErrorCategory.SOURCE_UNAVAILABLE.value)
    assert not retry.applied and state_of(rig, task).value == "active"
    assert edits.held(OWNER_ID) == ()


def test_a7_a_no_writes_the_tombstone_and_changes_nothing(rig: ChatRig) -> None:
    turn = owner_turn(rig)
    task = own_task(rig)
    edit = held_done(rig, task, turn)
    edits = ChatEdits(rig.clock)
    issued = edits.hold_item(telegram_binding(rig), edit)

    declined = edits.answer(
        cli_ctx(),
        rig.world.store,
        rig.clock,
        issued.item_id,
        edit.digest(),
        decider="app",
        approve=False,
    )

    assert not declined.applied and state_of(rig, task).value == "active"
    tomb = edits.decided(OWNER_ID, issued.item_id)
    assert tomb is not None and (tomb.decider, tomb.answer) == ("app", "no")


def test_a7_a_telegram_tap_leaves_a_telegram_tombstone(rig: ChatRig) -> None:
    turn = owner_turn(rig)
    task = own_task(rig)
    edit = held_done(rig, task, turn)
    edits = ChatEdits(rig.clock)
    issued = edits.hold_item(telegram_binding(rig), edit)

    edits.confirm(rig.ctx, rig.world.store, rig.clock, telegram_binding(rig), issued.code)

    tomb = edits.decided(OWNER_ID, issued.item_id)
    assert tomb is not None and (tomb.decider, tomb.answer) == ("telegram", "yes")


def test_a14_the_edit_cap_is_per_interface(rig: ChatRig) -> None:
    turn = owner_turn(rig)
    edits = ChatEdits(rig.clock)
    telegram = [
        edits.hold_item(
            telegram_binding(rig),
            HeldEdit(
                kind=EditKind.TASK_CREATE,
                text=f"T{n}",
                when=window(rig, 1),
                preview="x",
                turn_id=turn.turn_id,
                derived_from=(f"event:{turn.event_id}",),
            ),
        )
        for n in range(5)
    ]
    for n in range(6):
        edits.hold_item(
            APP,
            HeldEdit(
                kind=EditKind.TASK_CREATE,
                text=f"A{n}",
                when=window(rig, 1),
                preview="x",
                turn_id=turn.turn_id,
                derived_from=(f"event:{turn.event_id}",),
            ),
            asked_in=OwnerInterface.APP,
        )

    live = {i.item_id: i for i in edits.held(OWNER_ID)}
    assert all(t.item_id in live for t in telegram)
    app_texts = sorted(i.payload.text for i in live.values() if i.asked_in is OwnerInterface.APP)
    assert app_texts == [f"A{n}" for n in range(1, 6)]


# --- A11: a failed notice drops its item --------------------------------------------------------


def adapter_for(rig: ChatRig) -> FakeOwnerChannel:
    return FakeOwnerChannel(CONTROL_CONN, CONTROL_CHAT, rig.clock)


def test_a11_a_refused_send_drops_the_item_and_says_not_done(rig: ChatRig) -> None:
    turn = owner_turn(rig)
    edit = held_done(rig, own_task(rig), turn)
    edits = ChatEdits(rig.clock)
    adapter = adapter_for(rig)
    adapter.refuse_next()

    result = present_edit(rig.ctx, rig.world.store, adapter, rig.clock, edits, edit)

    assert result.status.value == "not_done" and "Not done" in result.line
    assert edits.held(OWNER_ID) == ()


def test_a11_a_pa_error_after_the_hold_drops_the_item(
    rig: ChatRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = owner_turn(rig)
    edit = held_done(rig, own_task(rig), turn)
    edits = ChatEdits(rig.clock)

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        assert edits.held(OWNER_ID) == ()  # held but not yet listed while the notice is in flight
        raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "no room")

    monkeypatch.setattr(ActionService, "propose", refuse)
    result = present_edit(rig.ctx, rig.world.store, adapter_for(rig), rig.clock, edits, edit)

    assert result.status.value == "not_done" and "Not done" in result.line
    assert edits.held(OWNER_ID) == ()


def test_a11_a_proposal_that_is_not_ready_drops_the_item(
    rig: ChatRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    turn = owner_turn(rig)
    edit = held_done(rig, own_task(rig), turn)
    edits = ChatEdits(rig.clock)
    monkeypatch.setattr(
        ActionService,
        "propose",
        lambda *_a, **_k: SimpleNamespace(state=ActionState.AWAITING_APPROVAL, proposal=None),
    )

    result = present_edit(rig.ctx, rig.world.store, adapter_for(rig), rig.clock, edits, edit)

    assert result.status.value == "not_done"
    assert edits.held(OWNER_ID) == ()


def test_a11_an_unexpected_fault_after_the_hold_drops_the_item_and_still_raises(
    rig: ChatRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = owner_turn(rig)
    edit = held_done(rig, own_task(rig), turn)
    edits = ChatEdits(rig.clock)

    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("synthetic fault")

    monkeypatch.setattr(ActionService, "propose", boom)
    with pytest.raises(RuntimeError):
        present_edit(rig.ctx, rig.world.store, adapter_for(rig), rig.clock, edits, edit)

    assert edits.held(OWNER_ID) == ()


def test_a11_an_asked_edit_stays_held_with_its_telegram_binding(rig: ChatRig) -> None:
    turn = owner_turn(rig)
    edit = held_done(rig, own_task(rig), turn)
    edits = ChatEdits(rig.clock)

    result = present_edit(rig.ctx, rig.world.store, adapter_for(rig), rig.clock, edits, edit)

    assert result.status.value == "asked"
    (item,) = edits.held(OWNER_ID)
    assert item.asked_in is OwnerInterface.TELEGRAM and item.turn_id == turn.turn_id
    assert item.binding == Binding(OWNER_ID, "telegram", CONTROL_CHAT)


# --- A16: the tapped held forget tells the owner what the clean forget tells ---------------------


def test_a16_a_tapped_held_forget_writes_the_record_line_the_clean_forget_writes(
    rig: ChatRig,
) -> None:
    from pa.channel.result_lines import source_stays_line
    from pa.memory.note_refs import short_id

    turn = owner_turn(rig, text="I like tea")
    note_id = rig.seed_note("Owner likes tea", turn.event_id)
    from pa.channel.edit_confirm import note_revision

    note = next(n for n in rig.notes.list(rig.ctx) if n.note_id == note_id)
    edit = HeldEdit(
        kind=EditKind.NOTE_FORGET,
        target=note_id,
        revision=note_revision(note),
        preview="Forget the note",
        turn_id=turn.turn_id,
        derived_from=(f"event:{turn.event_id}",),
    )
    edits = ChatEdits(rig.clock)
    code = edits.hold(telegram_binding(rig), edit)

    done = edits.confirm(rig.ctx, rig.world.store, rig.clock, telegram_binding(rig), code)

    assert done.applied
    assert "Forgot" in done.line and "Owner likes tea" in done.line
    assert str(source_stays_line(short_id(note_id))) in done.line
    assert rig.notes.list(rig.ctx) == ()


def test_a16_a_note_with_no_offered_source_gets_no_record_line(rig: ChatRig) -> None:
    turn = owner_turn(rig)
    # A note that rests on another person's message: its source is not offered.
    third = rig.message("ana", "Ana: lunch on Friday?")
    note_id = rig.seed_note("Ana likes lunch", third)
    from pa.channel.edit_confirm import note_revision

    note = next(n for n in rig.notes.list(rig.ctx) if n.note_id == note_id)
    edit = HeldEdit(
        kind=EditKind.NOTE_FORGET,
        target=note_id,
        revision=note_revision(note),
        preview="Forget the note",
        turn_id=turn.turn_id,
        derived_from=(f"event:{turn.event_id}",),
    )
    edits = ChatEdits(rig.clock)
    code = edits.hold(telegram_binding(rig), edit)

    done = edits.confirm(rig.ctx, rig.world.store, rig.clock, telegram_binding(rig), code)

    assert done.applied and "Still stored" not in done.line


# --- the sweep primitive for the desk (E6): what a held edit rests on -----------------------------


def test_a_held_edit_whose_message_was_erased_or_whose_target_moved_is_swept(
    rig: ChatRig,
) -> None:
    turn = owner_turn(rig)
    third = rig.message("ana", "Ana: lunch on Friday?")  # not an owner chat message: survives
    kept, moved, erased_for = own_task(rig, "Stays"), own_task(rig, "Moves"), own_task(rig, "Gone")
    edits = ChatEdits(rig.clock)

    def edit(task: str, event: Any, due_days: int) -> HeldEdit:
        task_row = rig.env.obligations.get_obligation(rig.ctx, task)
        assert task_row is not None
        return HeldEdit(
            kind=EditKind.TASK_RESCHEDULE,
            target=task,
            revision=str(task_row.revision),
            when=window(rig, due_days),
            preview="Move it",
            turn_id=turn.turn_id,
            derived_from=(f"event:{event}",),
        )

    edits.hold_item(telegram_binding(rig), edit(kept, third, 3))
    edits.hold_item(telegram_binding(rig), edit(moved, third, 4))
    edits.hold_item(telegram_binding(rig), edit(erased_for, turn.event_id, 5))
    moving = rig.env.obligations.get_obligation(rig.ctx, moved)
    assert moving is not None
    rig.env.obligations.reschedule(
        rig.ctx,
        moved,
        due=TimeWindow(
            end=rig.clock.now() + timedelta(days=7), zone="Europe/Brussels", uncertain=False
        ),
        expected_revision=moving.revision,
        now=rig.clock.now(),
    )
    rig.log.forget_all(rig.ctx)  # /forget chat: the owner's messages are erased

    gone = edits.sweep(rig.ctx, rig.world.store, rig.clock)

    assert gone == 2
    assert [i.payload.target for i in edits.held(OWNER_ID)] == [kept]


# --- A8 to A10: the supervisor holds for an app turn ---------------------------------------------

RUN_OWNER = str(RUN_OWNER_ID)
INVITE_START = "2026-10-26T16:00:00+01:00"
INVITE_END = "2026-10-26T17:00:00+01:00"
SITE_CODE = "KMNPQRST"  # the injected code source of the sites book: scanned for, never shown


@dataclass
class Held:
    q: Routing
    edits: ChatEdits
    sites: SitesService
    calendar: FakeCalendar
    store: Store

    def close(self) -> None:
        self.store.close()


def held_routing(tmp_path: Path, script: Any, *, tainted: bool = True) -> Held:
    """The routing rig (a real supervisor, a scripted model, a fake Telegram channel) with a shared
    edit book, a sites service and a fake calendar, as `pa run` wires them. With `tainted` one
    invite from another person is on today's calendar: the pack shows its title, so the turn read
    other people's text."""
    q = routing_rig(tmp_path, script=script)
    store = open_store(tmp_path / "pa.db")
    shim = SimpleNamespace(store=store, ctx=d6_ctx(RUN_OWNER_ID))
    source = put_event(
        shim,  # pyright: ignore[reportArgumentType] - a store-and-ctx stand-in for the D6 world
        "seed",
        "Tea chat",
        INVITE_START,
        INVITE_END,
        owner=RUN_OWNER_ID,
    )
    if tainted:
        put_event(
            shim,  # pyright: ignore[reportArgumentType] - as above
            "invite",
            "Quarterly planning",
            INVITE_START,
            INVITE_END,
            owner=RUN_OWNER_ID,
            stranger=True,
        )
    OwnerNotes(store, q.rig.vt.clock).save(
        shim.ctx,
        kind=NoteKind.NOTE,
        text="Owner likes tea",
        source=NoteSource.MODEL_FROM_MESSAGE,
        turn_id="turn_seed",
        key=None,
        derived_from=(f"event:{source}",),
    )
    clock = q.rig.vt.clock
    edits = ChatEdits(clock)
    calendar = FakeCalendar(clock, CALENDAR_CONN)
    sites = SitesService(SiteRegistry(store), clock, code_source=lambda: SITE_CODE)
    base = q.rig.parts.ask
    assert base is not None

    def ask(opened: Any) -> Any:
        deps = base(opened)
        assert deps is not None
        parts = replace(
            deps.chat_agent._parts,  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue] - the spy proxy's real parts
            calendar=calendar,
            calendar_id="cal_primary",
        )
        return replace(deps, chat_edits=edits, chat_agent=parts)

    q.rig.parts.ask = ask
    q.rig.parts.sites = lambda _store: sites
    return Held(q, edits, sites, calendar, store)


WRITES_SCRIPT = {
    1: ("calendar_read", {"day": "2026-10-26"}),  # shows the invite: the turn read their text
    2: ("task_create", {"title": "Pay the rent", "due": "2026-10-30"}),
    3: ("memory", {"action": "update", "note": "N1", "text": "Owner likes green tea"}),
    4: ("calendar_create", {"title": "Dentist", "start": "2026-10-30T15:00"}),
}


def writes_script(prompt: str, count: int) -> Any:
    return WRITES_SCRIPT.get(count, "All three are waiting for your OK.")


def activity_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "pa.activity"]


def awaiting_actions(sup: Supervisor) -> list[str]:
    with sup.store.db.reader() as conn:
        return [
            r["capability"]
            for r in conn.execute(
                "SELECT capability FROM actions WHERE state = ?",
                (ActionState.AWAITING_APPROVAL.value,),
            )
        ]


def every_text(sup: Supervisor) -> list[str]:
    """Every cell of every table, as text."""
    out: list[str] = []
    with sup.store.db.reader() as conn:
        names = [
            r["name"]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        for name in names:
            out.extend(
                str(value)
                for row in conn.execute(f'SELECT * FROM "{name}"')  # noqa: S608 - names from sqlite_master
                for value in tuple(row)
            )
    return out


@pytest.mark.anyio
async def test_a8_a_tainted_loopback_app_turn_holds_its_edits_and_its_calendar_write(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    h = held_routing(tmp_path, writes_script)
    try:
        with caplog.at_level(logging.INFO):
            async with running(h.q.supervisor()) as sup:
                turn = put(sup, "Do three things please", app_id(), chat=APP_CHAT_ID)
                await h.q.rig.vt.run_for(timedelta(minutes=3))
                found = reply_to(sup, turn)
                held = h.edits.held(RUN_OWNER)
                waiting = awaiting_actions(sup)
                tables = every_text(sup)
    finally:
        h.close()

    assert found is not None
    text, plan = found
    assert plan["outcome"] == "answered"
    assert sorted(i.payload.kind.value for i in held) == ["note_update", "task_create"]
    for item in held:
        assert item.asked_in is OwnerInterface.APP
        assert item.binding == Binding(RUN_OWNER, "app", APP_CHAT_ID)
        assert item.turn_id == turn.turn_id and item.payload.turn_id == turn.turn_id
    assert len(waiting) == 1 and "calendar" in waiting[0]  # the gateway's confirm_token action
    assert h.q.channel.adapter.log == []  # nothing went to Telegram
    assert not any("interface_dropped" in line for line in activity_lines(caplog))
    assert text.count("Needs confirmation") == 3  # the code-written record lines
    assert h.calendar.creates == 0
    # No book code or item ID was shown, stored or logged: the book never hands one to a lister.
    assert all("cnf_" not in cell for cell in tables)
    assert not any("cnf_" in r.getMessage() for r in caplog.records)


@pytest.mark.anyio
async def test_d1_a_tainted_terminal_turn_holds_its_edits_and_its_calendar_write(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """H2a part D: the terminal asked in a tainted turn, so its changes are held for the
    terminal (`asked_in: terminal`) instead of answered "unavailable here"."""
    h = held_routing(tmp_path, writes_script)
    try:
        with caplog.at_level(logging.INFO):
            async with running(h.q.supervisor()) as sup:
                turn = put(
                    sup,
                    "Do three things please",
                    f"{API_TERMINAL_PREFIX}{uuid.uuid4()}",
                    chat=CLI_CHAT_ID,
                )
                await h.q.rig.vt.run_for(timedelta(minutes=3))
                held = h.edits.held(RUN_OWNER)
                waiting = awaiting_actions(sup)
    finally:
        h.close()

    assert sorted(i.payload.kind.value for i in held) == ["note_update", "task_create"]
    for item in held:
        assert item.asked_in is OwnerInterface.TERMINAL
        assert item.binding == Binding(RUN_OWNER, "terminal", CLI_CHAT_ID)
        assert item.turn_id == turn.turn_id
    assert len(waiting) == 1 and "calendar" in waiting[0]
    assert h.q.channel.adapter.log == []  # nothing went to Telegram
    assert not any("interface_dropped" in line for line in activity_lines(caplog))


@pytest.mark.anyio
async def test_a9_a_lan_turn_holds_nothing(tmp_path: Path) -> None:
    # H2a part D: a terminal API turn now holds (D1); a `lan` turn still holds nothing.
    h = held_routing(tmp_path, writes_script)
    message_id, chat = f"{LAN_APP_PREFIX}{uuid.uuid4()}", APP_CHAT_ID
    try:
        async with running(h.q.supervisor()) as sup:
            turn = put(sup, "Do three things please", message_id, chat=chat)
            await h.q.rig.vt.run_for(timedelta(minutes=3))
            found = reply_to(sup, turn)
            waiting = awaiting_actions(sup)
            shown = "\n".join(h.q.spy.prompts)
    finally:
        h.close()

    assert found is not None
    assert h.edits.held(RUN_OWNER) == () and waiting == []
    assert h.q.channel.adapter.log == []
    assert "not available" in shown or "unavailable" in shown


@pytest.mark.anyio
async def test_a9_a_telegram_turn_still_shows_its_edit_as_a_notice(tmp_path: Path) -> None:
    h = held_routing(tmp_path, writes_script)
    try:
        async with running(h.q.supervisor()) as sup:
            put(sup, "Do three things please", "12345:1", chat=CONTROL_CHAT)
            await h.q.rig.vt.run_for(timedelta(minutes=3))
            held = h.edits.held(RUN_OWNER)
    finally:
        h.close()

    assert {i.asked_in for i in held} == {OwnerInterface.TELEGRAM}
    assert len(held) == 2 and len(h.q.channel.adapter.log) >= 3  # the reply and two notices


@pytest.mark.anyio
async def test_a10_a_site_code_from_an_app_turn_goes_nowhere(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def script(prompt: str, count: int) -> Any:
        return ("site_add", {}) if count == 1 else "I asked for your OK."

    h = held_routing(tmp_path, script, tainted=False)
    try:
        with caplog.at_level(logging.DEBUG):
            async with running(h.q.supervisor()) as sup:
                turn = put(
                    sup,
                    "Please add https://docs.example.org/guide as a trusted site",
                    app_id(),
                    chat=APP_CHAT_ID,
                )
                await h.q.rig.vt.run_for(timedelta(minutes=3))
                found = reply_to(sup, turn)
                items = h.sites.held_items(RUN_OWNER)
                tables = every_text(sup)
    finally:
        h.close()

    assert found is not None
    (item,) = items
    assert item.asked_in is OwnerInterface.APP and item.subject == "add:docs.example.org"
    assert item.binding == Binding(RUN_OWNER, "owner_chat", APP_CHAT_ID)
    assert h.q.channel.adapter.log == []
    assert not any("interface_dropped" in line for line in activity_lines(caplog))
    for needle in (SITE_CODE, "KMNP-QRST", "/sites confirm"):
        assert needle not in found[0]
        assert all(needle not in cell for cell in tables)
        assert not any(needle in r.getMessage() for r in caplog.records)


# --- the sites book: A15, and the item layer through the service ---------------------------------


def sites_service(rig: ChatRig) -> SitesService:
    return SitesService(SiteRegistry(rig.world.store), rig.clock)


def site_caller(chat_ref: str, ctx: Any = None) -> SitesCaller:
    return SitesCaller(ctx or owner_ctx(), chat_ref)


def test_a_site_proposal_is_taken_from_another_interface_and_the_typed_code_then_fails(
    rig: ChatRig,
) -> None:
    sites = sites_service(rig)
    proposal = sites.add(site_caller("12345"), "https://docs.example.org/guide")
    (item,) = sites.held_items(OWNER_ID)
    assert item.asked_in is OwnerInterface.TELEGRAM and item.subject == "add:docs.example.org"

    outcome = sites.take_item(
        site_caller(APP_CHAT_ID, cli_ctx()), item.item_id, item.digest, decider="app"
    )

    assert outcome is not None and "Registered docs.example.org" in outcome.text
    assert [s.site.host for s in sites.stats(site_caller("12345"))] == ["docs.example.org"]
    with pytest.raises(PaError) as caught:
        sites.confirm(site_caller("12345"), proposal.code)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    tomb = sites.decided_item(OWNER_ID, item.item_id)
    assert tomb is not None and (tomb.decider, tomb.answer) == ("app", "yes")


def test_a_site_no_from_the_app_registers_nothing_and_a_stale_digest_leaves_the_item(
    rig: ChatRig,
) -> None:
    sites = sites_service(rig)
    sites.add(site_caller(APP_CHAT_ID), "https://docs.example.org/guide")
    (item,) = sites.held_items(OWNER_ID)
    assert item.asked_in is OwnerInterface.APP

    with pytest.raises(PaError) as caught:
        sites.take_item(site_caller(APP_CHAT_ID), item.item_id, "sha256:other", decider="app")
    assert caught.value.category is ErrorCategory.STALE_REVISION
    assert len(sites.held_items(OWNER_ID)) == 1

    assert (
        sites.take_item(
            site_caller(APP_CHAT_ID), item.item_id, item.digest, decider="app", approve=False
        )
        is None
    )
    assert sites.stats(site_caller(APP_CHAT_ID)) == ()
    assert sites.held_items(OWNER_ID) == ()


def test_a_newer_site_proposal_from_another_interface_keeps_the_item_id(rig: ChatRig) -> None:
    sites = sites_service(rig)
    sites.add(site_caller("12345"), "https://docs.example.org/guide")
    (first,) = sites.held_items(OWNER_ID)
    sites.add(site_caller(APP_CHAT_ID), "https://docs.example.org/guide", every_hours=12)
    (second,) = sites.held_items(OWNER_ID)

    assert second.item_id == first.item_id and second.digest != first.digest
    assert second.asked_in is OwnerInterface.APP


def test_a15_five_wrong_typed_codes_in_telegram_void_app_held_site_items_too(
    rig: ChatRig,
) -> None:
    sites = sites_service(rig)
    sites.add(site_caller(APP_CHAT_ID), "https://one.example.org/")
    sites.add(site_caller("12345"), "https://two.example.org/")
    app_item = next(i for i in sites.held_items(OWNER_ID) if i.asked_in is OwnerInterface.APP)
    assert len(sites.held_items(OWNER_ID)) == 2

    for _ in range(5):
        with pytest.raises(PaError):
            sites.confirm(site_caller("12345"), "ZZZZ-ZZZZ")

    assert sites.held_items(OWNER_ID) == ()
    with pytest.raises(PaError) as caught:  # the app's answer is then "unknown": a 404 for C
        sites.take_item(site_caller(APP_CHAT_ID), app_item.item_id, app_item.digest, decider="app")
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


def test_a_site_removal_is_an_item_of_its_own_with_the_terminal_as_its_interface(
    rig: ChatRig,
) -> None:
    sites = sites_service(rig)
    sites.add(site_caller(CLI_CHAT_ID), "https://docs.example.org/guide")
    (add,) = sites.held_items(OWNER_ID)
    assert add.asked_in is OwnerInterface.TERMINAL
    sites.take_item(site_caller(CLI_CHAT_ID), add.item_id, add.digest, decider="terminal")
    sites.remove(site_caller("12345"), "docs.example.org")
    (removal,) = sites.held_items(OWNER_ID)

    assert removal.subject == "remove:docs.example.org" and removal.item_id != add.item_id


# --- the disconnect book: the item layer through the Tools service -------------------------------


def connect_gmail(rig: ChatRig) -> str:
    from pa.core.models import Connection, ConnectionState

    connection_id = "conn_gmail_1"
    rig.world.store.connections.register_connection(
        rig.ctx,
        Connection(
            connection_id=connection_id,  # type: ignore[arg-type]  # a synthetic ID
            owner_id=OWNER,
            provider="gmail",
            provider_principal="gmail-principal",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        rig.clock.now(),
    )
    return connection_id


def tools_for(rig: ChatRig) -> Any:
    from pa.channel.tools_commands import ToolsService
    from pa.ops.source_admin import SourceActions

    return ToolsService(
        rig.world.store,
        rig.clock,
        mode="fixture",
        actions=SourceActions(rig.world.store, rig.clock),
    )


def connection_state(rig: ChatRig, connection_id: str) -> str:
    return rig.rows("SELECT state FROM connections WHERE connection_id = ?", connection_id)[0][
        "state"
    ]


def test_a_disconnect_request_is_listed_and_decided_from_the_app(rig: ChatRig) -> None:
    from pa.channel.owner_router import ToolsAction

    connection = connect_gmail(rig)
    tools = tools_for(rig)
    asked = tools.handle(
        rig.ctx, ToolsAction.DISCONNECT, "gmail", binding=Binding(OWNER_ID, "telegram", "12345")
    )
    assert asked.code is not None
    (item,) = tools.held(OWNER_ID)
    assert item.asked_in is OwnerInterface.TELEGRAM and item.digest == "disconnect:gmail"

    reply = tools.take(cli_ctx(), item.item_id, item.digest, decider="app")

    assert "Disconnected" in reply.text and connection_state(rig, connection) == "revoked"
    # The Telegram button then answers No: the request is gone.
    late = tools.confirm(
        rig.ctx,
        asked.code,
        binding=Binding(OWNER_ID, "telegram", "12345"),
        stale="stale_request",
        tapped=True,
    )
    assert late.shape.value == "refused"
    tomb = tools.actions.decided(OWNER_ID, item.item_id)
    assert tomb is not None and (tomb.decider, tomb.answer) == ("app", "yes")


def test_a_disconnect_no_from_the_app_changes_nothing(rig: ChatRig) -> None:
    from pa.channel.owner_router import ToolsAction

    connection = connect_gmail(rig)
    tools = tools_for(rig)
    tools.handle(
        rig.ctx,
        ToolsAction.DISCONNECT,
        "gmail",
        binding=Binding(OWNER_ID, "cli", CLI_CHAT_ID),
    )
    (item,) = tools.held(OWNER_ID)
    assert item.asked_in is OwnerInterface.TERMINAL

    tools.take(cli_ctx(), item.item_id, item.digest, decider="app", approve=False)

    assert connection_state(rig, connection) == "active" and tools.held(OWNER_ID) == ()


# --- A12 and A13: the process-level Tools service ------------------------------------------------


def gmail_connected(db: Path) -> None:
    from pa.core.models import (
        Connection,
        ConnectionState,
        RuntimeMode,
        issue_trusted_context,
    )

    ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    with open_store(db) as store:
        store.connections.register_connection(
            ctx,
            Connection(
                connection_id="conn_gmail_1",  # type: ignore[arg-type]  # a synthetic ID
                owner_id=OWNER,
                provider="gmail",
                provider_principal="gmail-principal",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            datetime(2026, 10, 24, 17, 5, tzinfo=UTC),
        )


def state_in(db: Path) -> str:
    with open_store(db) as store, store.db.reader() as conn:
        return str(
            conn.execute(
                "SELECT state FROM connections WHERE connection_id = 'conn_gmail_1'"
            ).fetchone()["state"]
        )


def test_a12_a_disconnect_request_outlives_a_channel_reopen_under_john_run(
    tmp_path: Path,
) -> None:
    from pa.channel.telegram import open_telegram_channel, tools_service
    from tests.integration.telegram_support import callback, message, update
    from tests.integration.test_telegram_loop import run_command_world

    fake, env, db, w, _ = run_command_world(tmp_path)
    date = int(w.clock.now().timestamp())
    gmail_connected(db)
    with open_store(db) as store:
        shared = tools_service(store, env, None, None)  # the process-level service
        first = open_telegram_channel(store, env, OWNER, tools=shared)
        assert first is not None
        fake.pending = [update(1, message(1001, "/sources disconnect gmail", date=date))]
        first.poller.poll_once(0)
        keyboard = fake.sent[0]["reply_markup"]["inline_keyboard"][0]
        yes = keyboard[0]["callback_data"]
        assert yes.startswith("sy")
        (item,) = shared.held(OWNER_ID)
        first.close()

        second = open_telegram_channel(store, env, OWNER, tools=shared)  # the reopen
        assert second is not None
        assert [i.item_id for i in shared.held(OWNER_ID)] == [item.item_id]  # listed throughout
        fake.pending = [callback(2, yes)]
        second.poller.poll_once(0)
        second.close()

    assert state_in(db) == "revoked"
    assert fake.violations == []


def test_a13_the_standalone_runner_builds_its_own_service_and_works_within_one_channel(
    tmp_path: Path,
) -> None:
    from pa.channel.telegram import open_telegram_channel
    from tests.integration.telegram_support import callback, message, update
    from tests.integration.test_telegram_loop import run_command_world

    fake, env, db, w, _ = run_command_world(tmp_path)
    date = int(w.clock.now().timestamp())
    gmail_connected(db)
    with open_store(db) as store:
        channel = open_telegram_channel(store, env, OWNER)  # no `tools`: the fallback
        assert channel is not None
        fake.pending = [update(1, message(1001, "/sources disconnect gmail", date=date))]
        channel.poller.poll_once(0)
        yes = fake.sent[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        fake.pending = [callback(2, yes)]
        channel.poller.poll_once(0)
        channel.close()

    assert state_in(db) == "revoked"


def test_a13_without_a_process_service_a_reopen_forgets_the_request_as_before(
    tmp_path: Path,
) -> None:
    from pa.channel.telegram import open_telegram_channel
    from tests.integration.telegram_support import callback, message, update
    from tests.integration.test_telegram_loop import run_command_world

    fake, env, db, w, _ = run_command_world(tmp_path)
    date = int(w.clock.now().timestamp())
    gmail_connected(db)
    with open_store(db) as store:
        first = open_telegram_channel(store, env, OWNER)
        assert first is not None
        fake.pending = [update(1, message(1001, "/sources disconnect gmail", date=date))]
        first.poller.poll_once(0)
        yes = fake.sent[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        first.close()
        second = open_telegram_channel(store, env, OWNER)
        assert second is not None
        fake.pending = [callback(2, yes)]
        second.poller.poll_once(0)
        second.close()

    assert state_in(db) == "active"  # the accepted limit of the standalone runner: fail closed


# --- review fixes: the deletion record, discard by digest, hidden until shown --------------------


def held_forget(rig: ChatRig) -> tuple[HeldEdit, str]:
    from pa.channel.edit_confirm import note_revision

    turn = owner_turn(rig)
    note_id = rig.seed_note("Owner likes tea", turn.event_id)
    note = next(n for n in rig.notes.list(rig.ctx) if n.note_id == note_id)
    edit = HeldEdit(
        kind=EditKind.NOTE_FORGET,
        target=note_id,
        revision=note_revision(note),
        preview="Forget the note",
        turn_id=turn.turn_id,
        derived_from=(f"event:{turn.event_id}",),
    )
    return edit, note_id


def test_a_held_note_forget_without_the_deletion_record_is_refused_on_the_tap_and_the_answer(
    rig: ChatRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.memory.notes import OwnerNotes

    monkeypatch.setattr(OwnerNotes, "records_forgets", lambda *_a, **_k: False)
    edit, note_id = held_forget(rig)
    edits = ChatEdits(rig.clock)
    tapped = edits.hold_item(telegram_binding(rig), edit)
    refused = edits.confirm(rig.ctx, rig.world.store, rig.clock, telegram_binding(rig), tapped.code)
    assert not refused.applied
    assert refused.line == not_done(ErrorCategory.SOURCE_UNAVAILABLE.value)
    assert [n.note_id for n in rig.notes.list(rig.ctx)] == [note_id]

    held = edits.hold_item(telegram_binding(rig), edit)
    answered = edits.answer(
        cli_ctx(),
        rig.world.store,
        rig.clock,
        held.item_id,
        edit.digest(),
        decider="app",
        approve=True,
    )
    assert not answered.applied
    assert [n.note_id for n in rig.notes.list(rig.ctx)] == [note_id]
    with pytest.raises(PaError) as caught:
        from pa.channel.edit_confirm import apply_edit

        apply_edit(rig.ctx, rig.world.store, rig.clock, edit)
    assert "john doctor" in str(caught.value)


def test_a_failed_first_notice_leaves_a_newer_proposal_that_reused_the_id(
    rig: ChatRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = owner_turn(rig)
    task = own_task(rig)
    first = held_reschedule(rig, task, turn, days=5)
    second = held_reschedule(rig, task, turn, days=9)
    edits = ChatEdits(rig.clock)

    def replaced_then_failed(*_a: Any, **_k: Any) -> Any:
        edits.hold_item(telegram_binding(rig), second)  # E2 reuses E1's item ID
        raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "no room")

    monkeypatch.setattr(ActionService, "propose", replaced_then_failed)
    result = present_edit(rig.ctx, rig.world.store, adapter_for(rig), rig.clock, edits, first)

    assert result.status.value == "not_done"
    assert [i.digest for i in edits.held(OWNER_ID)] == [second.digest()]


def test_a_telegram_item_is_not_listed_while_its_notice_is_in_flight_and_a_failed_one_never_is(
    rig: ChatRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = owner_turn(rig)
    edits = ChatEdits(rig.clock)
    original = ActionService.propose
    seen: list[int] = []

    def watching(self: ActionService, *args: Any, **kwargs: Any) -> Any:
        seen.append(len(edits.held(OWNER_ID)))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(ActionService, "propose", watching)
    ok = held_done(rig, own_task(rig, "A"), turn)
    assert (
        present_edit(rig.ctx, rig.world.store, adapter_for(rig), rig.clock, edits, ok).status.value
        == "asked"
    )
    assert seen == [0]  # held, not yet listed, while the notice was proposed and sent
    assert len(edits.held(OWNER_ID)) == 1  # listed once its notice was asked

    failing = adapter_for(rig)
    failing.refuse_next()
    bad = held_done(rig, own_task(rig, "B"), turn)
    assert (
        present_edit(rig.ctx, rig.world.store, failing, rig.clock, edits, bad).status.value
        == "not_done"
    )
    assert [i.digest for i in edits.held(OWNER_ID)] == [ok.digest()]  # the failed one never was


@pytest.mark.anyio
async def test_the_runtime_gives_every_reopened_channel_the_one_process_tools_service(
    prepared: Prepared,
) -> None:
    world = ask_world(prepared, Models())
    store = open_store(world.db)
    try:
        factory: Any = world.parts.owner_channel
        first, second = factory(store), factory(store)  # the supervisor reopens the channel
        assert first is not None and second is not None
        assert first._loop._tools is second._loop._tools  # pyright: ignore[reportPrivateUsage]
        first.close()
        second.close()
    finally:
        store.close()
        await world.close()
