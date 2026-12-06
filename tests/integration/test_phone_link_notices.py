"""SF-c idea 11 through the real gateway: a reminder and a new-task notice end with the phone link
only when a phone is paired and the home-network listener is serving, and a notice stored with one
link text is resumed as stored when the link appears, vanishes or changes between two attempts.
Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.actions.outbox import Outbox
from pa.channel import phone_link
from pa.channel.new_task_notices import NewTaskReport, deliver_new_task_notices
from pa.channel.notifications import (
    ReminderReport,
    deliver_due_reminders,
    notify_owner_payload,
    resume_stored_notice,
)
from pa.core.models import ActionState
from tests.integration.d6_support import World, build_world, count, rows
from tests.unit.test_phone_link import LAN, setup_record


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


@pytest.fixture
def data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(phone_link, "pid_alive", lambda pid: pid == 4242)
    folder = tmp_path / "data"
    folder.mkdir()
    return folder


def link_for(w: World, port: int = 8765) -> str:
    return f"http://{LAN}:{port}/#/tasks/{w.obligation_id}"


def set_link(data: Path, port: int | None) -> None:
    """A serving listener on `port`, or none (the record is removed, as when the app stops)."""
    if port is None:
        (data / "app" / "listening.json").unlink(missing_ok=True)
    else:
        setup_record(data, port=port)


def remind(w: World, data: Path) -> ReminderReport:
    return deliver_due_reminders(w.ctx, w.store, w.channel, w.clock, "worker_1", data_dir=data)


def announce(w: World, data: Path) -> NewTaskReport:
    return deliver_new_task_notices(w.ctx, w.store, w.channel, w.clock, data_dir=data)


def test_a_reminder_ends_with_the_link_when_the_phone_is_reachable(w: World, data: Path) -> None:
    setup_record(data)
    assert remind(w, data) == ReminderReport(delivered=1)
    (text,) = [r.text for r in w.channel.log]
    assert text.endswith(f"\nOn your phone: {link_for(w)}")


def test_a_reminder_has_no_link_without_a_paired_phone_or_a_listener(w: World, data: Path) -> None:
    setup_record(data, paired=False)
    remind(w, data)
    (text,) = [r.text for r in w.channel.log]
    assert "On your phone" not in text


def test_a_reminder_without_a_data_folder_has_no_link(w: World) -> None:
    deliver_due_reminders(w.ctx, w.store, w.channel, w.clock, "worker_1")
    assert all("On your phone" not in r.text for r in w.channel.log)


def test_a_new_task_notice_has_none_when_the_listener_is_off(w: World, data: Path) -> None:
    setup_record(data, lan_address=None)
    announce(w, data)
    texts = [r.text for r in w.channel.log]
    assert texts and all("On your phone" not in t for t in texts)


def test_a_new_task_notice_carries_the_link_when_reachable(w: World, data: Path) -> None:
    setup_record(data)
    assert announce(w, data).delivered == 1
    (text,) = [r.text for r in w.channel.log]
    assert text.endswith(f"\nOn your phone: {link_for(w)}")


# appear, vanish, change: the first attempt is refused (provably unsent), the link differs on the
# second. The stored notice must go out once, with the text it was stored with.
CHANGES = [(None, 8765), (8765, None), (8765, 9000)]


def check_stored_text(w: World, first: int | None) -> None:
    (text,) = [r.text for r in w.channel.log]
    if first is None:
        assert "On your phone" not in text
    else:
        assert text.endswith(f"\nOn your phone: {link_for(w, first)}")
    assert count(w.store, "actions", "capability = 'notify_owner'") == 1


@pytest.mark.parametrize(("first", "second"), CHANGES)
def test_a_reminder_is_resumed_as_stored_when_the_link_changes_between_attempts(
    w: World, data: Path, first: int | None, second: int | None
) -> None:
    set_link(data, first)
    w.channel.refuse_next()
    assert remind(w, data) == ReminderReport(known_not_sent=1)
    set_link(data, second)
    w.clock.advance(timedelta(minutes=6))
    assert remind(w, data) == ReminderReport(delivered=1)
    check_stored_text(w, first)
    w.clock.advance(timedelta(hours=1))
    assert remind(w, data) == ReminderReport()
    assert len(w.channel.log) == 1


@pytest.mark.parametrize(("first", "second"), CHANGES)
def test_a_new_task_notice_is_resumed_as_stored_when_the_link_changes_between_attempts(
    w: World, data: Path, first: int | None, second: int | None
) -> None:
    set_link(data, first)
    w.channel.refuse_next()
    assert announce(w, data).known_not_sent == 1
    set_link(data, second)
    report = announce(w, data)
    assert (report.delivered, report.deferred, report.failed) == (1, 0, 0)
    check_stored_text(w, first)
    assert announce(w, data) == NewTaskReport()
    assert len(w.channel.log) == 1


@pytest.mark.parametrize("failure", ["timeout_next", "crash_after_accept_next"])
def test_an_unknown_notice_is_not_sent_again_nor_reported_delivered_when_the_link_changes(
    w: World, data: Path, failure: str
) -> None:
    set_link(data, 8765)
    getattr(w.channel, failure)()
    assert announce(w, data).unknown == 1
    sent_once = len(w.channel.log)  # 0 after a timeout, 1 after a lost answer
    set_link(data, None)
    for _ in range(2):
        assert announce(w, data) == NewTaskReport()
    assert len(w.channel.log) == sent_once
    assert rows(w.store, "SELECT state FROM actions")[0][0] == "unknown"


def test_resuming_an_unknown_stored_notice_sends_nothing_and_says_unknown(
    w: World, data: Path
) -> None:
    """The helper itself: an unknown stored notice is returned as unknown, with no result."""
    set_link(data, 8765)
    w.channel.timeout_next()
    announce(w, data)
    other = notify_owner_payload(
        w.ctx.owner_id,
        target=w.channel.chat_id,
        text="other words",
        template="new_task",
        obligation_id=w.obligation_id,
        obligation_revision=1,
    )
    resumed = resume_stored_notice(
        w.ctx,
        w.store,
        Outbox(w.store),
        w.channel,
        w.clock.now(),
        intent_key=f"new_task:{w.obligation_id}:1",
        payload=other,
    )
    assert resumed is not None
    state, result = resumed
    assert state is ActionState.UNKNOWN and result is None
    assert w.channel.log == []
