"""Audit 4, group K: chat calendar and task tools, driven through the chat agent.

The model is a scripted `FunctionModel`; the store, the gateway and the fake calendar are the real
ones. Every test fails when the fix it names is reverted. Synthetic data only."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pa.actions.outbox import Outbox
from pa.core.models import TimeWindow
from tests.integration.chat_support import Call, ChatRig, Script, make_rig, owner_ctx
from tests.integration.d6_support import CONTROL_CONN

pytestmark = pytest.mark.anyio

MON_26_OCT = datetime(2026, 10, 26, 10, 0, tzinfo=UTC)  # 11:00 in Brussels (CET)
ZONE = "Europe/Brussels"
DENTIST = "Call the dentist"


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[ChatRig]:
    made = make_rig(tmp_path)
    yield made
    made.world.store.close()


def alias_of(shown: str, needle: str) -> str:
    for line in shown.splitlines():
        head = line.split(" ", 1)[0]
        if needle in line and len(head) >= 2 and head[0] in "ETN" and head[1:].isdigit():
            return head
    raise AssertionError(f"no aliased line holds {needle!r}")


def dentist(rig: ChatRig, day: str = "2026-10-30") -> None:
    rig.event("evt_dentist", "Dentist", f"{day}T15:00:00+01:00", f"{day}T16:00:00+01:00")


def delete_dentist() -> Callable[[str], Call]:
    return lambda shown: Call("calendar_delete", {"event": alias_of(shown, "Dentist")})


def move_dentist(start: str) -> Callable[[str], Call]:
    return lambda shown: Call(
        "calendar_move", {"event": alias_of(shown, "Dentist"), "start": start}
    )


def own_task(rig: ChatRig, title: str, due: TimeWindow | None = None) -> str:
    now = rig.clock.now()
    window = due or TimeWindow(end=now + timedelta(days=20), zone=ZONE, uncertain=False)
    created = rig.env.obligations.create_owner_authored(
        owner_ctx(),
        connection_id=CONTROL_CONN,
        chat_id="chat_owner_control",
        message_id=f"m_{title}",
        title=title,
        due=window,
        at=now,
        now=now,
    )
    return str(created.obligation.obligation_id)


def snooze_task(until: str) -> Callable[[str], Call]:
    return lambda shown: Call(
        "task_update", {"task": alias_of(shown, DENTIST), "action": "snooze", "until": until}
    )


# --- 5. a delete in a new turn is a new action -------------------------------------------------


async def test_a_delete_after_a_refused_delete_in_a_new_turn_dispatches_afresh(
    rig: ChatRig,
) -> None:
    dentist(rig)
    rig.world.calendar.refuse_next()
    first = await rig.turn(Script([delete_dentist(), "could not"]), "delete the dentist")
    assert "Not done" in first.text and rig.world.calendar.deletes == 0
    second = await rig.turn(Script([delete_dentist(), "done"]), "try deleting the dentist again")
    assert rig.world.calendar.deletes == 1, second.text
    assert len(rig.rows("SELECT * FROM actions")) == 2


# --- 6. a date with no time of day is not a midnight --------------------------------------------


async def test_a_date_without_a_time_is_refused_for_create_and_move(rig: ChatRig) -> None:
    dentist(rig)
    script = Script(
        [
            Call("calendar_create", {"title": "Lunch", "start": "2026-11-04"}),
            move_dentist("2026-10-31"),
            "ok",
        ]
    )
    await rig.turn(script, "do it", sent_at=MON_26_OCT)
    for seen in script.shown[1:3]:
        assert "error: invalid_input" in seen and "time of day" in seen
    assert rig.world.calendar.creates == 0 and rig.world.calendar.moves == 0


async def test_a_date_without_a_time_is_refused_for_snooze_and_held_snooze(rig: ChatRig) -> None:
    oid = own_task(rig, DENTIST)
    clean = Script([snooze_task("2026-11-20"), "ok"])
    await rig.turn(clean, "snooze it", sent_at=MON_26_OCT)
    assert "error: invalid_input" in clean.shown[1] and "time of day" in clean.shown[1]
    # A turn that read a message holds the change; the held path refuses the same value.
    asked = rig.message("owner_snooze", "snooze the task")
    held = Script(
        [Call("search", {"q": "tasks", "scope": "tasks"}), snooze_task("2026-11-20"), "ok"]
    )
    result = await rig.turn(held, "snooze the task", message_event=asked, sent_at=MON_26_OCT)
    assert "time of day" in held.shown[2] and result.edits == ()
    after = rig.env.obligations.get_obligation(owner_ctx(), oid)
    assert after is not None and after.revision == 1


# --- 7. the supervisor sent the write first ------------------------------------------------------


class RacedOutbox(Outbox):
    """The supervisor's `dispatch_approved` claims the `ready` write just before the chat does."""

    def dispatch(self, ctx, action_id, adapter, now):  # type: ignore[no-untyped-def,override]  # test double
        super().dispatch(ctx, action_id, adapter, now)
        return super().dispatch(ctx, action_id, adapter, now)  # refused: no longer ready


async def test_a_write_the_supervisor_sent_first_is_reported_as_done(rig: ChatRig) -> None:
    rig.env.outbox = RacedOutbox(rig.world.store)
    script = Script(
        [Call("calendar_create", {"title": "Lunch", "start": "2026-11-04T13:00"}), "ok"]
    )
    result = await rig.turn(script, "add lunch")
    assert rig.world.calendar.creates == 1
    assert "✅ Added: Lunch" in result.text and "Not done" not in result.text


async def test_a_write_the_supervisor_left_unknown_is_reported_unknown(rig: ChatRig) -> None:
    rig.env.outbox = RacedOutbox(rig.world.store)
    rig.world.calendar.timeout_next()
    script = Script(
        [Call("calendar_create", {"title": "Lunch", "start": "2026-11-04T13:00"}), "ok"]
    )
    result = await rig.turn(script, "add lunch")
    assert "unknown_after_dispatch" in script.shown[1]
    assert "✅" not in result.text and "Not done: not sent" not in result.text


# --- 8. open tasks sort soonest first, a day-only due included ----------------------------------


def order(text: str, *titles: str) -> list[str]:
    return sorted(titles, key=text.index)


async def test_open_tasks_sort_soonest_first_in_the_pack_and_in_search(rig: ChatRig) -> None:
    now = rig.clock.now()
    far_day = TimeWindow(end_day=(now + timedelta(days=60)).date(), zone=ZONE, uncertain=False)
    soon = TimeWindow(end=now + timedelta(days=3), zone=ZONE, uncertain=False)
    for title, due in (
        ("Far day task", far_day),
        ("Soon task", soon),
        ("Undated task", TimeWindow(uncertain=True)),
    ):
        own_task(rig, title, due)
    script = Script([Call("search", {"q": "tasks", "scope": "tasks"}), "ok"])
    await rig.turn(script, "what is open")
    expected = ["Soon task", "Far day task", "Undated task"]
    assert order(script.shown[0], *expected) == expected  # the pack
    found = script.shown[1].rsplit("[tool call", 1)[-1]  # the result alone, not the pack again
    assert order(found, *expected) == expected  # `search` with scope tasks


# --- 10. move and snooze take the owner's own time over the model's date --------------------------


async def test_move_takes_the_owners_time_over_a_wrong_model_date(rig: ChatRig) -> None:
    dentist(rig)
    script = Script([move_dentist("2026-11-07T10:00"), "ok"])  # the wrong Saturday
    result = await rig.turn(script, "move the dentist to Saturday 10am", sent_at=MON_26_OCT)
    assert "Moved: Dentist · 2026-10-31 10:00" in result.text


async def test_snooze_takes_the_owners_time_over_a_wrong_model_date(rig: ChatRig) -> None:
    own_task(rig, DENTIST)
    script = Script([snooze_task("2026-11-06T15:00"), "ok"])  # the wrong Friday
    result = await rig.turn(script, "snooze it to Friday 3pm", sent_at=MON_26_OCT)
    assert "2026-10-30 15:00" in result.text, result.text


async def test_a_held_snooze_takes_the_owners_time_over_a_wrong_model_date(rig: ChatRig) -> None:
    own_task(rig, DENTIST)
    asked = rig.message("owner_snooze", "snooze the task to Friday 3pm")
    script = Script(
        [Call("search", {"q": "tasks", "scope": "tasks"}), snooze_task("2026-11-06T15:00"), "ok"]
    )
    result = await rig.turn(
        script, "snooze the task to Friday 3pm", message_event=asked, sent_at=MON_26_OCT
    )
    (edit,) = result.edits
    assert edit.when.startswith("2026-10-30T14:00")  # 15:00 in Brussels, winter time
