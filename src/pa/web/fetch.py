"""The one read-only HTTP path to a registered site (D5.7, AD-26).

`Fetcher` is the seam the crawler depends on; tests inject a fake or an `httpx.MockTransport`.
`HttpxFetcher` is the production implementation and enforces, before and during every request:

* GET only, no body, no cookies kept, no proxy and no environment settings (`trust_env=False`), so a
  proxy variable cannot route a request around the address check;
* no redirects: a redirect is returned to the crawler, which applies the site's scope to it;
* every address the host name resolves to must be public (`ipaddress.is_global`, plus the IPv6
  transition ranges that embed an IPv4 address). The request then goes to that address, with the
  name as `Host` header and TLS server name, so a DNS answer that changes between the check and
  the connection (rebinding) cannot send the request elsewhere;
* no content coding at all: `Accept-Encoding: identity` is sent, a response that carries any
  other `Content-Encoding` is a failure (`ENCODING`), and the body is read raw with `aiter_raw`.
  httpx decodes a whole network chunk before any byte count could see it, and stacked gzip turns
  a few hundred wire bytes into hundreds of megabytes, so the only safe decoder is none;
* a hard limit on body bytes, and one time limit for the whole request, DNS lookup included;
* no pooled connection survives a request (`max_keepalive_connections=0`): a kept-alive TLS
  connection to an address is reused for any host that resolves to it without a new certificate
  check, so a second registered site on the same address would skip verification.

A page is never trusted for its address: nothing here reads a `Location` or a link; the crawler
does, and only after validating it.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

import anyio
import httpx

from pa.core.results import ErrorCategory, PaError

USER_AGENT = "JohnAI-reference/1.0 (personal assistant; read-only; respects robots.txt)"
ACCEPT = "text/html,application/xhtml+xml,text/plain;q=0.9,text/markdown;q=0.9,*/*;q=0.1"
_REDIRECTS = frozenset({301, 302, 303, 307, 308})
_EMBEDDED_V4 = (
    ipaddress.ip_network("64:ff9b::/96"),  # NAT64
    ipaddress.ip_network("64:ff9b:1::/48"),  # local-use NAT64
    ipaddress.ip_network("2002::/16"),  # 6to4
    ipaddress.ip_network("2001::/23"),  # IETF protocol assignments, Teredo and ORCHIDv2 included
)
# Only global unicast is ever fetched; `::`, `::1`, IPv4-compatible `::a.b.c.d`, mapped, unique
# local, link-local, site-local and the unassigned space all lie outside it.
_GLOBAL_UNICAST_V6 = ipaddress.ip_network("2000::/3")


class FetchFailure(StrEnum):
    BLOCKED_ADDRESS = "blocked_address"
    UNRESOLVED = "unresolved"
    TIMEOUT = "timeout"
    NETWORK = "network"
    TLS = "tls"
    ENCODING = "encoding"


class FetchError(PaError):
    """A request that produced no response. The message holds no host, address or page text."""

    def __init__(self, failure: FetchFailure) -> None:
        super().__init__(ErrorCategory.SOURCE_UNAVAILABLE, f"web fetch failed: {failure.value}")
        self.reason = failure


@dataclass(frozen=True, slots=True)
class FetchResult:
    """One response. `body` holds at most `max_bytes` decoded bytes; `truncated` says there was
    more. `location` is the raw redirect target of a 3xx."""

    status: int
    url: str
    content_type: str | None
    body: bytes
    truncated: bool = False
    location: str | None = None
    retry_after_s: float | None = None
    x_robots_tag: str | None = None

    @property
    def is_redirect(self) -> bool:
        return self.status in _REDIRECTS and self.location is not None


class Fetcher(Protocol):
    async def fetch(self, url: str, *, max_bytes: int, timeout_s: float) -> FetchResult: ...


Resolver = Callable[[str], Awaitable[list[str]]]


async def system_resolver(host: str) -> list[str]:
    """The addresses the operating system resolves `host` to.

    The lookup runs in a worker thread that is *abandoned* when the caller's time limit expires:
    `getaddrinfo` cannot be interrupted, and without `abandon_on_cancel` a slow resolver would
    hold the request past its `fail_after` until the lookup returned on its own."""

    def lookup() -> list[str]:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        return list(dict.fromkeys(str(info[4][0]) for info in infos))

    return await anyio.to_thread.run_sync(lookup, abandon_on_cancel=True)


def is_public_address(address: str) -> bool:
    """True only for a globally routable unicast address. Private, loopback, link-local, CGNAT,
    documentation, multicast, reserved and unspecified ranges are all refused, and so are IPv6
    forms that embed an IPv4 address (mapped, NAT64, 6to4, Teredo): the embedded address is not
    checked, the form is refused."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and (
        ip not in _GLOBAL_UNICAST_V6
        or ip.ipv4_mapped is not None
        or any(ip in network for network in _EMBEDDED_V4)
    ):
        return False
    return ip.is_global and not ip.is_multicast


def _retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        seconds = float(value.strip())
    except ValueError:
        return None  # an HTTP-date form is not worth a date parser here: the crawl just stops
    return seconds if 0 <= seconds < 86_400 else None


class HttpxFetcher:
    """Production fetcher. Build it with `create`; pass `transport` only in tests."""

    def __init__(self, client: httpx.AsyncClient, resolver: Resolver) -> None:
        self._client = client
        self._resolver = resolver

    @classmethod
    def create(
        cls,
        *,
        resolver: Resolver = system_resolver,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> HttpxFetcher:
        client = httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            headers={"User-Agent": USER_AGENT, "Accept": ACCEPT, "Accept-Encoding": "identity"},
            limits=httpx.Limits(max_connections=2, max_keepalive_connections=0),
        )
        return cls(client, resolver)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def fetch(self, url: str, *, max_bytes: int, timeout_s: float) -> FetchResult:
        parts = httpx.URL(url)
        if parts.scheme not in ("http", "https") or not parts.host:
            raise FetchError(FetchFailure.NETWORK)
        try:
            with anyio.fail_after(timeout_s):
                pinned = await self._pin(parts.host)  # the lookup spends the same time budget
                target = parts.copy_with(host=pinned)
                return await self._get(url, target, parts.host, max_bytes)
        except TimeoutError:
            raise FetchError(FetchFailure.TIMEOUT) from None
        except httpx.TimeoutException:
            raise FetchError(FetchFailure.TIMEOUT) from None
        except httpx.ConnectError as error:
            raise FetchError(
                FetchFailure.TLS if "CERTIFICATE" in str(error).upper() else FetchFailure.NETWORK
            ) from None
        except httpx.HTTPError:
            raise FetchError(FetchFailure.NETWORK) from None
        finally:
            self._client.cookies.clear()

    async def _pin(self, host: str) -> str:
        try:
            addresses = await self._resolver(host)
        except (OSError, RuntimeError):
            raise FetchError(FetchFailure.UNRESOLVED) from None
        if not addresses:
            raise FetchError(FetchFailure.UNRESOLVED)
        if not all(is_public_address(address) for address in addresses):
            raise FetchError(FetchFailure.BLOCKED_ADDRESS)
        return addresses[0]

    async def _get(self, url: str, target: httpx.URL, host: str, max_bytes: int) -> FetchResult:
        request = self._client.build_request(
            "GET",
            target,
            headers={"Host": host},
            extensions={"sni_hostname": host},
        )
        response = await self._client.send(request, stream=True)
        try:
            coding = response.headers.get("content-encoding", "identity").strip().lower()
            if coding not in ("", "identity"):
                raise FetchError(FetchFailure.ENCODING)
            body = bytearray()
            truncated = False
            declared = response.headers.get("content-length", "").strip()
            # 19 digits cap the int() parse (a longer number is over any limit anyway).
            if (
                declared.isascii()
                and declared.isdecimal()
                and (len(declared) > 19 or int(declared) > max_bytes)
            ):
                truncated = True
            else:
                async for chunk in response.aiter_raw():
                    body.extend(chunk)
                    if len(body) > max_bytes:
                        del body[max_bytes:]
                        truncated = True
                        break
            return FetchResult(
                status=response.status_code,
                url=url,
                content_type=response.headers.get("content-type"),
                body=bytes(body),
                truncated=truncated,
                location=response.headers.get("location")
                if response.status_code in _REDIRECTS
                else None,
                retry_after_s=_retry_after(response.headers.get("retry-after")),
                x_robots_tag=response.headers.get("x-robots-tag"),
            )
        finally:
            await response.aclose()
