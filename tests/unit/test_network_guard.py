"""Plan 24.3: offline tests must not reach real providers, even by accident."""

from __future__ import annotations

import socket

import httpx
import pytest

PROVIDER_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"


def test_live_provider_call_is_blocked() -> None:
    with pytest.raises(RuntimeError, match="network blocked"):
        httpx.get(PROVIDER_URL, timeout=5)


@pytest.mark.anyio
async def test_async_live_provider_call_is_blocked() -> None:
    async with httpx.AsyncClient(timeout=5) as client:
        with pytest.raises(RuntimeError, match="network blocked"):
            await client.get(PROVIDER_URL)


def test_raw_socket_to_public_address_is_blocked() -> None:
    with (
        socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock,
        pytest.raises(RuntimeError, match="network blocked"),
    ):
        sock.connect(("8.8.8.8", 443))


def test_loopback_resolution_is_allowed() -> None:
    assert socket.getaddrinfo("127.0.0.1", 11434)
    assert socket.getaddrinfo("localhost", 11434)
