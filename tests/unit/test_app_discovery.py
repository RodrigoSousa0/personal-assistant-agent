"""mDNS announcement of the phone listener: contract fields, private-address rule, withdrawal on
stop and move, and that a zeroconf failure never stops the listener. No multicast: a stub stands
in for zeroconf."""

from __future__ import annotations

import logging
import socket
from collections.abc import Callable
from datetime import UTC, datetime

import anyio
import anyio.lowlevel
import pytest
from zeroconf.asyncio import AsyncServiceInfo

import pa.appserver.server as server_mod
from pa.appserver.discovery import SERVICE_TYPE, Announcer, instance_name
from pa.appserver.server import LanListener
from pa.core.clock import VirtualClock

pytestmark = pytest.mark.anyio

Log = list[tuple[str, object]]


class FakeZc:
    def __init__(self, log: Log, address: str, fail: bool = False) -> None:
        self.log, self.address, self.fail = log, address, fail

    async def async_register_service(self, info: AsyncServiceInfo) -> None:
        if self.fail:
            raise OSError("no multicast")
        self.log.append(("register", info))

    async def async_unregister_service(self, info: AsyncServiceInfo) -> None:
        self.log.append(("unregister", info))

    async def async_close(self) -> None:
        self.log.append(("close", self.address))


def make(fail: bool = False) -> tuple[Announcer, Log, list[str]]:
    log: Log = []
    built: list[str] = []

    def factory(address: str) -> FakeZc:
        built.append(address)
        return FakeZc(log, address, fail)

    return Announcer(factory), log, built


def kinds(log: Log) -> list[str]:
    return [k for k, _ in log]


async def test_announces_the_frozen_contract() -> None:
    announcer, log, built = make()
    await announcer.announce("192.168.1.9", 8765)
    assert built == ["192.168.1.9"]  # zeroconf is bound to the private interface only
    kind, info = log[0]
    assert kind == "register" and isinstance(info, AsyncServiceInfo)
    assert info.type == SERVICE_TYPE == "_john._tcp.local."
    assert info.name == f"{instance_name(socket.gethostname())}.{SERVICE_TYPE}"
    assert info.name.startswith("John AI on ")
    assert info.port == 8765
    assert info.addresses == [socket.inet_aton("192.168.1.9")]
    assert info.decoded_properties == {"v": "1", "path": "/"}


def test_the_instance_name_stays_under_the_dns_label_limit() -> None:
    assert len(instance_name("é" * 100).encode()) <= 63
    assert instance_name("pc") == "John AI on pc"


@pytest.mark.parametrize("address", ["8.8.8.8", "127.0.0.1", "0.0.0.0", "::1", "172.32.0.1"])  # noqa: S104 - refused wildcard
async def test_refuses_an_address_that_is_not_rfc1918(address: str) -> None:
    announcer, log, built = make()
    await announcer.announce(address, 8765)
    assert log == [] and built == []


async def test_withdraws_on_stop_and_a_move_withdraws_old_before_new() -> None:
    announcer, log, _ = make()
    await announcer.announce("192.168.1.9", 8765)
    await announcer.announce("10.0.0.7", 8765)
    assert kinds(log) == ["register", "unregister", "close", "register"]
    await announcer.withdraw()
    assert kinds(log)[-2:] == ["unregister", "close"]
    await announcer.withdraw()  # nothing left: no second withdrawal
    assert len(log) == 6


async def test_a_zeroconf_failure_is_a_warning_not_an_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    announcer, _, _ = make(fail=True)
    with caplog.at_level(logging.WARNING):
        await announcer.announce("192.168.1.9", 8765)
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def _fake_serve(monkeypatch: pytest.MonkeyPatch, served: list[str]) -> None:
    async def fake(
        app: object,
        *,
        stop: anyio.Event,
        report: Callable[[str | None], None],
        host: str,
        **_: object,
    ) -> None:
        served.append(host)
        report(None)  # the socket is bound
        await stop.wait()

    monkeypatch.setattr(server_mod, "serve_app", fake)


def _listener(announcer: Announcer, picks: list[str]) -> LanListener:
    return LanListener(
        port=8765,
        clock=VirtualClock(datetime(2026, 1, 1, tzinfo=UTC)),
        shutdown_grace_s=1.0,
        pick=lambda: picks[0],
        announcer=announcer,
    )


async def _settle() -> None:
    for _ in range(30):
        await anyio.lowlevel.checkpoint()


async def test_the_listener_announces_when_bound_and_withdraws_on_move_and_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    announcer, log, built = make()
    picks = ["192.168.1.9"]
    lan = _listener(announcer, picks)
    served: list[str] = []
    _fake_serve(monkeypatch, served)
    stop = anyio.Event()
    async with anyio.create_task_group() as tg:
        tg.start_soon(lan.run, object(), stop)  # pyright: ignore[reportArgumentType]
        lan.open()
        await _settle()
        assert kinds(log) == ["register"]
        picks[0] = "10.0.0.7"  # the laptop moved
        lan.open()
        await _settle()
        assert served == ["192.168.1.9", "10.0.0.7"]
        assert built == ["192.168.1.9", "10.0.0.7"]
        assert kinds(log) == ["register", "unregister", "close", "register"]
        lan.close()
        await _settle()
        assert kinds(log)[-2:] == ["unregister", "close"]
        stop.set()
        lan.close()


async def test_a_failing_announcer_does_not_stop_the_listener(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    announcer, _, _ = make(fail=True)
    lan = _listener(announcer, ["192.168.1.9"])
    served: list[str] = []
    _fake_serve(monkeypatch, served)
    stop = anyio.Event()
    async with anyio.create_task_group() as tg:
        tg.start_soon(lan.run, object(), stop)  # pyright: ignore[reportArgumentType]
        lan.open()
        await _settle()
        assert lan.started_at is not None and served == ["192.168.1.9"]
        stop.set()
        lan.close()
