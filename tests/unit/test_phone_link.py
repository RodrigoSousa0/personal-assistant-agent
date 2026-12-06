"""SF-c idea 11: the "On your phone" link comes only from the app server's own record, only when a
phone is paired, and never names a loopback or public address. Synthetic data only."""

from __future__ import annotations

import ctypes
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from pa.appserver.devices import devices_file
from pa.channel import phone_link
from pa.channel.phone_link import phone_task_link
from pa.channel.previews import render_approval_request
from pa.core.ids import ActionId

TASK = "obl_0123456789abcdef0123456789abcdef"
LAN = "192.168.1.20"


def setup_record(data: Path, *, paired: bool = True, **record: object) -> None:
    (data / "app").mkdir(parents=True, exist_ok=True)
    (data / "app" / "devices.json").write_text(
        json.dumps({"v": 1, "devices": [{"id": "d1"}] if paired else []}), encoding="utf-8"
    )
    base = {"port": 8765, "pid": 4242, "lan_address": LAN}
    (data / "app" / "listening.json").write_text(json.dumps(base | record), encoding="utf-8")


@pytest.fixture(autouse=True)
def alive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(phone_link, "pid_alive", lambda pid: pid == 4242)


def test_the_devices_path_matches_the_device_store(tmp_path: Path) -> None:
    assert tmp_path.joinpath(*phone_link._DEVICES) == devices_file(tmp_path)  # pyright: ignore[reportPrivateUsage] - pins the copy


def test_a_paired_phone_and_a_running_listener_give_the_link(tmp_path: Path) -> None:
    setup_record(tmp_path)
    assert phone_task_link(tmp_path, TASK) == f"http://{LAN}:8765/#/tasks/{TASK}"


def test_no_data_folder_means_no_link() -> None:
    assert phone_task_link(None, TASK) is None


def test_no_paired_phone_means_no_link(tmp_path: Path) -> None:
    setup_record(tmp_path, paired=False)
    assert phone_task_link(tmp_path, TASK) is None


def test_no_devices_file_means_no_link(tmp_path: Path) -> None:
    setup_record(tmp_path)
    (tmp_path / "app" / "devices.json").unlink()
    assert phone_task_link(tmp_path, TASK) is None


def test_a_listener_that_is_off_means_no_link(tmp_path: Path) -> None:
    """The record has no home-network address while the listener is closed, or no record at all."""
    setup_record(tmp_path, lan_address=None)
    assert phone_task_link(tmp_path, TASK) is None
    (tmp_path / "app" / "listening.json").unlink()
    assert phone_task_link(tmp_path, TASK) is None


def test_a_record_left_by_a_dead_process_means_no_link(tmp_path: Path) -> None:
    setup_record(tmp_path, pid=999)
    assert phone_task_link(tmp_path, TASK) is None


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "0.0.0.0",  # noqa: S104 - the wildcard is a refused input here
        "8.8.8.8",
        "203.0.113.9",
        "169.254.1.1",
        "example.test",
        "::1",
        "",
    ],
)
def test_a_loopback_public_or_odd_address_is_never_linked(tmp_path: Path, address: str) -> None:
    setup_record(tmp_path, lan_address=address)
    assert phone_task_link(tmp_path, TASK) is None


@pytest.mark.parametrize("record", [{"port": True}, {"port": "8765"}, {"port": 0}, {"port": 70000}])
def test_a_damaged_port_means_no_link(tmp_path: Path, record: dict[str, Any]) -> None:
    setup_record(tmp_path, **record)
    assert phone_task_link(tmp_path, TASK) is None


def test_a_damaged_file_means_no_link(tmp_path: Path) -> None:
    setup_record(tmp_path)
    (tmp_path / "app" / "listening.json").write_text("{not json", encoding="utf-8")
    assert phone_task_link(tmp_path, TASK) is None


@pytest.mark.parametrize("pid", [2**40, 2**31, 0, -5, True, "4242", 4242.0])
def test_a_damaged_pid_means_no_link_and_never_reaches_the_process_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pid: object
) -> None:
    """On Windows `pid_alive(2**40)` raises `ctypes.ArgumentError`: it must not get there."""
    called: list[int] = []
    monkeypatch.setattr(phone_link, "pid_alive", lambda p: called.append(p) or True)
    setup_record(tmp_path, pid=pid)
    assert phone_task_link(tmp_path, TASK) is None and called == []


@pytest.mark.parametrize("error", [OverflowError, ValueError, ctypes.ArgumentError])
def test_a_process_check_that_raises_means_no_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    def broken(_pid: int) -> bool:
        raise error("damaged")

    monkeypatch.setattr(phone_link, "pid_alive", broken)
    setup_record(tmp_path)
    assert phone_task_link(tmp_path, TASK) is None


@pytest.mark.parametrize(
    "task", ["", "obl_1/../x", "obl 1", "obl_1#x", "obl_1?x", "obl_é", "x" * 65, "obl_1\n2"]
)
def test_an_id_that_is_not_an_id_never_enters_the_url(tmp_path: Path, task: str) -> None:
    setup_record(tmp_path)
    assert phone_task_link(tmp_path, task) is None


def test_the_approval_request_keeps_its_three_last_lines_with_the_link_above_them() -> None:
    """The terminal and the Telegram entity read the end of the text: the link goes above it."""
    from pa.channel.telegram import approval_entities

    link = f"http://{LAN}:8765/#/tasks/{TASK}"
    when = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)
    args = {
        "action_id": ActionId("act_1"),
        "payload_hash": "sha256:" + "a" * 64,
        "nonce": "n" * 16,
        "preview": "Move the dinner",
        "expires_at": when,
    }
    plain = render_approval_request(**args).text
    linked = render_approval_request(**args, phone_link=link).text
    assert f"On your phone: {link}\n\nValid until" in linked
    assert linked.split("Valid until", 1)[1] == plain.split("Valid until", 1)[1]
    assert approval_entities(linked) is not None
