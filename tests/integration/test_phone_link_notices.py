"""SF-c idea 11 through the real gateway: a reminder and a new-task notice end with the phone link
only when a phone is paired and the home-network listener is serving. Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from pa.channel import phone_link
from pa.channel.new_task_notices import deliver_new_task_notices
from pa.channel.notifications import ReminderReport, deliver_due_reminders
from tests.integration.d6_support import World, build_world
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


def link_for(w: World) -> str:
    return f"http://{LAN}:8765/#/tasks/{w.obligation_id}"


def test_a_reminder_ends_with_the_link_when_the_phone_is_reachable(w: World, data: Path) -> None:
    setup_record(data)
    report = deliver_due_reminders(w.ctx, w.store, w.channel, w.clock, "worker_1", data_dir=data)
    assert report == ReminderReport(delivered=1)
    (text,) = [r.text for r in w.channel.log]
    assert text.endswith(f"\nOn your phone: {link_for(w)}")


def test_a_reminder_has_no_link_without_a_paired_phone_or_a_listener(w: World, data: Path) -> None:
    setup_record(data, paired=False)
    deliver_due_reminders(w.ctx, w.store, w.channel, w.clock, "worker_1", data_dir=data)
    (text,) = [r.text for r in w.channel.log]
    assert "On your phone" not in text


def test_a_reminder_without_a_data_folder_has_no_link(w: World) -> None:
    deliver_due_reminders(w.ctx, w.store, w.channel, w.clock, "worker_1")
    assert all("On your phone" not in r.text for r in w.channel.log)


def test_a_new_task_notice_ends_with_the_link_and_has_none_when_the_listener_is_off(
    w: World, data: Path
) -> None:
    setup_record(data, lan_address=None)
    deliver_new_task_notices(w.ctx, w.store, w.channel, w.clock, data_dir=data)
    texts = [r.text for r in w.channel.log]
    assert texts and all("On your phone" not in t for t in texts)


def test_a_new_task_notice_carries_the_link_when_reachable(w: World, data: Path) -> None:
    setup_record(data)
    report = deliver_new_task_notices(w.ctx, w.store, w.channel, w.clock, data_dir=data)
    assert report.delivered == 1
    (text,) = [r.text for r in w.channel.log]
    assert text.endswith(f"\nOn your phone: {link_for(w)}")
