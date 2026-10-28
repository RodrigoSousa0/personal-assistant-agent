"""A synthetic web for the crawler tests: a `Fetcher` that serves canned pages and records every
request it receives, and a virtual clock whose sleep advances time. No socket is ever opened."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from pa.core.clock import VirtualClock
from pa.web.fetch import FetchError, FetchFailure, FetchResult

T0 = datetime(2026, 10, 28, 9, 0, tzinfo=UTC)
HTML = "text/html; charset=utf-8"


@dataclass
class Reply:
    status: int = 200
    content_type: str | None = HTML
    body: bytes = b""
    location: str | None = None
    truncated: bool = False
    retry_after_s: float | None = None
    x_robots_tag: str | None = None
    error: FetchFailure | None = None


def html(body: str, *, head: str = "") -> Reply:
    return Reply(
        body=f"<!doctype html><html><head>{head}</head><body>{body}</body></html>".encode()
    )


def page(title: str, paragraph: str, *links: str, extra: str = "") -> Reply:
    """A page with one heading, one paragraph (long enough to count as main content) and links."""
    anchors = " ".join(f'<a href="{href}">link</a>' for href in links)
    return html(
        f"<main><h1>{title}</h1><p>{paragraph} {'filler ' * 40}</p>{anchors}{extra}</main>",
        head=f"<title>{title}</title>",
    )


@dataclass
class FakeWeb:
    """`pages` maps a full URL to a reply. A URL that is not listed answers 404."""

    pages: dict[str, Reply] = field(default_factory=dict)
    clock: VirtualClock = field(default_factory=lambda: VirtualClock(T0))
    requests: list[str] = field(default_factory=list)
    times: list[float] = field(default_factory=list)
    sleeps: list[float] = field(default_factory=list)
    limits_seen: list[tuple[int, float]] = field(default_factory=list)

    async def fetch(self, url: str, *, max_bytes: int, timeout_s: float) -> FetchResult:
        self.requests.append(url)
        self.times.append(self.clock.monotonic())
        self.limits_seen.append((max_bytes, timeout_s))
        reply = self.pages.get(url, Reply(status=404, content_type="text/plain", body=b"no"))
        if reply.error is not None:
            raise FetchError(reply.error)
        body = reply.body
        truncated = reply.truncated
        if len(body) > max_bytes:
            body, truncated = body[:max_bytes], True
        return FetchResult(
            status=reply.status,
            url=url,
            content_type=reply.content_type,
            body=body,
            truncated=truncated,
            location=reply.location,
            retry_after_s=reply.retry_after_s,
            x_robots_tag=reply.x_robots_tag,
        )

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.clock.advance(timedelta(seconds=seconds))

    def fetched_hosts(self) -> set[str]:
        return {url.split("/")[2] for url in self.requests}

    def fetched_paths(self, host: str = "docs.example.org") -> list[str]:
        return [
            "/" + url.split("/", 3)[3] if url.count("/") >= 3 else "/"
            for url in self.requests
            if url.split("/")[2] == host and not url.endswith("/robots.txt")
        ]
