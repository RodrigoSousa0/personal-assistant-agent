"""mDNS / DNS-SD announcement of the phone listener, so the Android app finds the PC without a
typed address. Discovery is a convenience (the QR still works): every zeroconf failure is logged
as a warning and swallowed, and the listener never waits on it. The service carries only the
frozen contract: type, instance name, port, the listener's own private address, `v=1`, `path=/`."""

from __future__ import annotations

import logging
import socket
from collections.abc import Callable
from typing import Any

from zeroconf.asyncio import AsyncServiceInfo, AsyncZeroconf

from pa.appserver.files import is_rfc1918

_LOG = logging.getLogger(__name__)

SERVICE_TYPE = "_john._tcp.local."
_PREFIX = "John AI on "
_LABEL_MAX = 63  # DNS label limit, in bytes


def _default_factory(address: str) -> AsyncZeroconf:
    # Only the listener's private interface: never multicast on VPN or public interfaces.
    return AsyncZeroconf(interfaces=[address])


def instance_name(hostname: str) -> str:
    room = _LABEL_MAX - len(_PREFIX.encode())
    host = hostname.encode()[:room].decode(errors="ignore")
    return f"{_PREFIX}{host}"


class Announcer:
    """Registers one service at a time. `factory(address)` builds the zeroconf object, so tests
    inject a stub and never touch the network."""

    def __init__(self, factory: Callable[[str], Any] = _default_factory) -> None:
        self._factory = factory
        self._zc: Any = None
        self._info: AsyncServiceInfo | None = None

    async def announce(self, address: str, port: int) -> None:
        await self.withdraw()  # a move: the old announcement goes first
        if not is_rfc1918(address):
            _LOG.warning("mDNS announcement skipped: not a private IPv4 address")
            return
        try:
            info = AsyncServiceInfo(
                SERVICE_TYPE,
                f"{instance_name(socket.gethostname())}.{SERVICE_TYPE}",
                port=port,
                addresses=[socket.inet_aton(address)],
                properties={"v": "1", "path": "/"},
            )
            zc = self._factory(address)
            self._zc = zc
            await zc.async_register_service(info)
            self._info = info
        except Exception as exc:
            _LOG.warning("mDNS announcement failed: %s", type(exc).__name__)
            await self.withdraw()

    async def withdraw(self) -> None:
        zc, info, self._zc, self._info = self._zc, self._info, None, None
        if zc is None:
            return
        try:
            if info is not None:
                await zc.async_unregister_service(info)
            await zc.async_close()
        except Exception as exc:
            _LOG.warning("mDNS withdrawal failed: %s", type(exc).__name__)
