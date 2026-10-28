"""The production fetcher over `httpx.MockTransport` (D5.7: outbound fetches are the review focus).

No socket is opened and the system resolver is never called: the resolver is injected. What is
proved: the connection goes to the address that was checked, a private answer anywhere in the
DNS reply blocks the request, redirects are returned and not followed, the body is cut at the byte
limit while it streams, cookies are not kept, and failures are typed without leaking the host."""

from __future__ import annotations

import gzip

import anyio
import httpx
import pytest

from pa.core.results import ErrorCategory
from pa.web.fetch import FetchError, FetchFailure, HttpxFetcher, is_public_address

pytestmark = pytest.mark.anyio

PUBLIC_V4 = "93.184.216.34"
PUBLIC_V6 = "2606:2800:220:1:248:1893:25c8:1946"


def resolver_for(*addresses: str):  # type: ignore[no-untyped-def]  # tiny test factory
    async def resolve(host: str) -> list[str]:
        return list(addresses)

    return resolve


def fetcher(handler, *addresses: str) -> HttpxFetcher:  # type: ignore[no-untyped-def]  # test factory
    return HttpxFetcher.create(
        resolver=resolver_for(*(addresses or (PUBLIC_V4,))),
        transport=httpx.MockTransport(handler),
    )


# --- the address check ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "127.1.2.3",
        "10.0.0.1",
        "172.16.0.1",
        "172.31.255.255",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",  # carrier-grade NAT
        "0.0.0.0",  # noqa: S104  # an address under test, not a bind
        "192.0.2.1",  # documentation range
        "224.0.0.1",
        "255.255.255.255",
        "::1",
        "::",
        "fe80::1",
        "fc00::1",
        "fd12:3456::1",
        "::ffff:8.8.8.8",  # IPv4-mapped, even when the embedded address is public
        "::ffff:127.0.0.1",
        "64:ff9b::808:808",  # NAT64
        "2002:7f00:1::",  # 6to4 embedding 127.0.0.1
        "2001:0:4136:e378:8000:63bf:3fff:fdd2",  # Teredo
        "not-an-address",
        "",
    ],
)
def test_non_public_addresses_are_refused(address: str) -> None:
    assert not is_public_address(address)


def test_ordinary_public_addresses_pass() -> None:
    assert is_public_address(PUBLIC_V4)
    assert is_public_address(PUBLIC_V6)
    assert is_public_address("8.8.8.8")


async def test_the_request_goes_to_the_checked_address_with_the_name_as_host_and_tls_name() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, headers={"content-type": "text/html"}, content=b"<p>hi</p>")

    result = await fetcher(handler).fetch(
        "https://docs.example.org/docs/a?x=1", max_bytes=1000, timeout_s=5
    )

    (request,) = seen
    assert request.url.host == PUBLIC_V4  # pinned: a second DNS answer cannot redirect it
    assert request.url.path == "/docs/a" and request.url.query == b"x=1"
    assert request.headers["host"] == "docs.example.org"
    assert request.extensions["sni_hostname"] == "docs.example.org"
    assert request.method == "GET"
    assert request.headers["user-agent"].startswith("JohnAI-reference/")
    assert "cookie" not in request.headers and "authorization" not in request.headers
    assert (result.status, result.body, result.url) == (
        200,
        b"<p>hi</p>",
        "https://docs.example.org/docs/a?x=1",
    )


async def test_an_ipv6_answer_is_pinned_in_brackets() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=b"x")

    await fetcher(handler, PUBLIC_V6).fetch("https://docs.example.org/", max_bytes=10, timeout_s=5)

    assert seen[0].url.host == PUBLIC_V6
    assert seen[0].headers["host"] == "docs.example.org"


@pytest.mark.parametrize(
    "answers",
    [
        ("127.0.0.1",),
        ("10.1.2.3",),
        ("169.254.169.254",),
        ("::1",),
        ("::ffff:10.0.0.1",),
        (PUBLIC_V4, "192.168.0.10"),  # one private record among public ones is enough to refuse
        ("192.168.0.10", PUBLIC_V4),
    ],
)
async def test_a_host_that_resolves_to_a_private_address_is_never_contacted(
    answers: tuple[str, ...],
) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, content=b"secret")

    with pytest.raises(FetchError) as caught:
        await fetcher(handler, *answers).fetch(
            "https://docs.example.org/", max_bytes=100, timeout_s=5
        )

    assert caught.value.reason is FetchFailure.BLOCKED_ADDRESS
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert calls == []
    assert "example.org" not in str(caught.value) and "192.168" not in str(caught.value)


async def test_no_answer_and_a_failing_resolver_are_unresolved() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("must not be called")

    empty = HttpxFetcher.create(resolver=resolver_for(), transport=httpx.MockTransport(handler))
    with pytest.raises(FetchError) as caught:
        await empty.fetch("https://docs.example.org/", max_bytes=10, timeout_s=5)
    assert caught.value.reason is FetchFailure.UNRESOLVED

    async def broken(host: str) -> list[str]:
        raise OSError("name resolution failed for docs.example.org")

    failing = HttpxFetcher.create(resolver=broken, transport=httpx.MockTransport(handler))
    with pytest.raises(FetchError) as again:
        await failing.fetch("https://docs.example.org/", max_bytes=10, timeout_s=5)
    assert again.value.reason is FetchFailure.UNRESOLVED
    assert "example.org" not in str(again.value)


async def test_a_non_http_url_is_refused_before_any_lookup() -> None:
    looked_up: list[str] = []

    async def resolve(host: str) -> list[str]:
        looked_up.append(host)
        return [PUBLIC_V4]

    client = HttpxFetcher.create(
        resolver=resolve, transport=httpx.MockTransport(lambda request: httpx.Response(200))
    )
    for url in ("file:///etc/passwd", "ftp://docs.example.org/", "javascript:1", "https:///x"):
        with pytest.raises(FetchError):
            await client.fetch(url, max_bytes=10, timeout_s=5)
    assert looked_up == []


# --- redirects, size, time, cookies ---------------------------------------------------------------


async def test_a_redirect_is_returned_not_followed() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(302, headers={"location": "https://evil.example/x"})

    result = await fetcher(handler).fetch("https://docs.example.org/a", max_bytes=100, timeout_s=5)

    assert result.is_redirect and result.location == "https://evil.example/x"
    assert len(calls) == 1


async def test_the_body_is_cut_at_the_byte_limit_while_it_streams() -> None:
    pulled = 0

    async def stream():  # type: ignore[no-untyped-def]  # test generator
        nonlocal pulled
        for _ in range(10_000):
            pulled += 1
            yield b"x" * 1000

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=stream())

    result = await fetcher(handler).fetch("https://docs.example.org/", max_bytes=2500, timeout_s=5)

    assert result.truncated and len(result.body) == 2500
    assert pulled < 10  # it stopped reading; it did not download ten megabytes first


async def test_a_declared_length_over_the_limit_reads_nothing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-length": "999999"}, content=b"x" * 999_999)

    result = await fetcher(handler).fetch("https://docs.example.org/", max_bytes=1000, timeout_s=5)

    assert result.truncated and result.body == b""


async def test_the_limit_applies_to_decoded_bytes_so_a_compressed_bomb_is_stopped() -> None:
    bomb = gzip.compress(b"A" * 5_000_000)
    assert len(bomb) < 10_000

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-encoding": "gzip"}, content=bomb)

    result = await fetcher(handler).fetch(
        "https://docs.example.org/", max_bytes=20_000, timeout_s=5
    )

    assert result.truncated and len(result.body) == 20_000


async def test_a_slow_response_times_out_with_a_typed_failure() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        await anyio.sleep(5)
        return httpx.Response(200, content=b"late")

    with pytest.raises(FetchError) as caught:
        await fetcher(handler).fetch("https://docs.example.org/", max_bytes=100, timeout_s=0.05)

    assert caught.value.reason is FetchFailure.TIMEOUT


async def test_transport_errors_are_typed_and_carry_no_host() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused by docs.example.org")

    def certificate(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] for docs.example.org")

    for handler, expected in ((refuse, FetchFailure.NETWORK), (certificate, FetchFailure.TLS)):
        with pytest.raises(FetchError) as caught:
            await fetcher(handler).fetch("https://docs.example.org/", max_bytes=10, timeout_s=5)
        assert caught.value.reason is expected
        assert "example.org" not in str(caught.value)


async def test_cookies_set_by_a_site_are_not_sent_back() -> None:
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("cookie"))
        return httpx.Response(200, headers={"set-cookie": "session=abc; Path=/"}, content=b"x")

    client = fetcher(handler)
    await client.fetch("https://docs.example.org/", max_bytes=10, timeout_s=5)
    await client.fetch("https://docs.example.org/", max_bytes=10, timeout_s=5)

    assert seen == [None, None]


async def test_response_metadata_is_passed_on() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            headers={
                "content-type": "text/plain",
                "retry-after": "30",
                "x-robots-tag": "noindex",
            },
            content=b"slow down",
        )

    result = await fetcher(handler).fetch("https://docs.example.org/", max_bytes=100, timeout_s=5)

    assert (result.status, result.content_type, result.retry_after_s, result.x_robots_tag) == (
        429,
        "text/plain",
        30.0,
        "noindex",
    )


async def test_proxy_environment_variables_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9")
    client = HttpxFetcher.create(resolver=resolver_for(PUBLIC_V4))

    # No mount means no proxy transport was built from the environment.
    assert not client._client._mounts  # type: ignore[attr-defined]  # asserting a private setting is the point
    await client.aclose()
