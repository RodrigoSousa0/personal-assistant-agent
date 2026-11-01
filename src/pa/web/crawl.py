"""The bounded, read-only crawl of one registered site (D5.7, AD-26).

Input: a registered scope (scheme, host, start path, path prefixes), the pages already indexed
(`known_refs`, so a refresh can notice a page that vanished) and a `Fetcher`. Output: the pages to
index and the pages to forget, plus counts. Nothing is written here.

What keeps it inside the site:

* a link is followed only when its canonical form has exactly the registered host and lies under
  a registered path prefix at a segment boundary; `www.` and sub-domains are other hosts;
* a redirect is a link: the target must pass the same test (and `robots.txt`) or the page is
  recorded as `redirect_refused` and nothing is fetched from elsewhere;
* only `http`/`https` pages on the default port are considered (see `pa.web.urls`);
* the fetcher refuses non-public addresses (see `pa.web.fetch`).

What bounds the work: depth 2, 50 fetched pages, 2 MB and 10 s per page, one request per second
(or the site's `Crawl-delay`, up to 10 s), 3 redirect hops, five errors, five minutes in total.
`robots.txt` (RFC 9309) is read first: a 4xx means no rules, a 5xx or a failure means the site is
not crawled at all this time. Content types are an allow-list (HTML, XHTML, plain text, Markdown).

What it never does: run page scripts, submit a form, send a cookie, read a `<base>` element,
follow a link a page marks `nofollow`, or trust a page for anything but its own text. Page text is
returned as data for the `reference` corpus; the crawler never interprets it.

A page is `removed` only on direct evidence: 404 or 410, a robots `noindex`, or a redirect to
another page of the site. An error, a timeout or an unreached page leaves the index alone.
"""

from __future__ import annotations

import codecs
import re
from collections import deque
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, field, replace
from enum import StrEnum
from functools import partial

import anyio

from pa.core.canonical import content_hash
from pa.core.clock import Clock, SystemClock
from pa.web.extract import Extracted, extract_html, extract_plain
from pa.web.fetch import Fetcher, FetchError, FetchResult
from pa.web.robots import ALLOW_ALL, DISALLOW_ALL, RobotsRules, parse_robots
from pa.web.urls import PageUrl, canonical_page_url, path_in_prefixes, resolve_page_url

_HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})
_TEXT_TYPES = frozenset({"text/plain", "text/markdown"})
_CHARSETS = frozenset(
    {"utf-8", "ascii", "iso8859-1", "iso8859-2", "iso8859-15", "cp1250", "cp1251", "cp1252"}
    | {"cp1253", "cp1254", "cp1257", "utf-16", "utf-16-le", "utf-16-be", "euc-jp", "shift_jis"}
    | {"gbk", "big5", "euc-kr", "koi8-r"}
)
_CHARSET_PARAM = re.compile(r"charset\s*=\s*[\"']?([A-Za-z0-9_.:-]+)", re.IGNORECASE)
MAX_SEEN = 5000


@dataclass(frozen=True, slots=True)
class CrawlLimits:
    depth: int = 2
    pages: int = 50
    max_bytes: int = 2_000_000
    page_timeout_s: float = 10.0
    min_interval_s: float = 1.0
    max_crawl_delay_s: float = 10.0
    max_redirects: int = 3
    max_errors: int = 5
    max_text_chars: int = 60_000
    total_timeout_s: float = 300.0
    robots_max_bytes: int = 500_000


@dataclass(frozen=True, slots=True)
class CrawlScope:
    """What the owner registered. `host` is the A-label form; `prefixes` are normalised."""

    scheme: str
    host: str
    start_path: str
    prefixes: tuple[str, ...]


class StopReason(StrEnum):
    PAGE_CAP = "page_cap"
    DEADLINE = "deadline"
    RATE_LIMITED = "rate_limited"
    ROBOTS_UNAVAILABLE = "robots_unavailable"
    ROBOTS_DISALLOWS_START = "robots_disallows_start"
    START_FAILED = "start_failed"
    TOO_MANY_ERRORS = "too_many_errors"


class Skip(StrEnum):
    ROBOTS = "robots"
    REDIRECT_REFUSED = "redirect_refused"
    TOO_LARGE = "too_large"
    CONTENT_TYPE = "content_type"
    EMPTY = "empty"
    NOINDEX = "noindex"
    DUPLICATE = "duplicate"
    HTTP_ERROR = "http_error"
    FETCH_ERROR = "fetch_error"
    GONE = "gone"


@dataclass(frozen=True, slots=True)
class FetchedPage:
    """Main text of one page. `content_hash` is the hash of `text` exactly as indexed."""

    ref: str
    url: str
    path: str
    title: str | None
    text: str
    content_hash: str
    depth: int


@dataclass(frozen=True, slots=True)
class CrawlResult:
    pages: tuple[FetchedPage, ...]
    removed: tuple[str, ...]
    skipped: dict[str, int] = field(default_factory=dict)
    requests: int = 0
    stopped: StopReason | None = None
    # Characters dropped from hidden elements and comments (counts only, never the text).
    hidden_chars: int = 0

    @property
    def complete(self) -> bool:
        return self.stopped is None


def decode_body(body: bytes, content_type: str | None) -> str:
    """Decode with the declared charset when it is an ordinary text encoding, else UTF-8; bad
    bytes become U+FFFD, never an error."""
    name = "utf-8"
    match = _CHARSET_PARAM.search(content_type or "")
    if match:
        try:
            declared = codecs.lookup(match.group(1)).name
        except LookupError:
            declared = ""
        if declared in _CHARSETS:
            name = declared
    if name == "utf-8":
        name = "utf-8-sig"
    return body.decode(name, errors="replace")


def _media_type(content_type: str | None) -> str:
    return (content_type or "").split(";", 1)[0].strip().lower()


class SiteCrawler:
    """`sleep` and `clock` are injected so tests run the one-request-per-second rule instantly."""

    def __init__(
        self,
        fetcher: Fetcher,
        *,
        limits: CrawlLimits | None = None,
        clock: Clock | None = None,
        sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
    ) -> None:
        self._fetcher = fetcher
        self._limits = limits or CrawlLimits()
        self._clock = clock or SystemClock()
        self._sleep = sleep

    async def crawl(self, scope: CrawlScope, *, known_refs: Collection[str] = ()) -> CrawlResult:
        run = _Run(self._fetcher, self._limits, self._clock, self._sleep, scope)
        return await run.execute(known_refs)


class _Run:
    """One crawl. Its state is per run, so a `SiteCrawler` can be reused."""

    def __init__(
        self,
        fetcher: Fetcher,
        limits: CrawlLimits,
        clock: Clock,
        sleep: Callable[[float], Awaitable[None]],
        scope: CrawlScope,
    ) -> None:
        self.fetcher = fetcher
        self.limits = limits
        self.clock = clock
        self.sleep = sleep
        self.scope = scope
        self.robots: RobotsRules = ALLOW_ALL
        self.interval = limits.min_interval_s
        self.last_request: float | None = None
        self.started = clock.monotonic()
        self.requests = 0
        self.errors = 0
        self.skipped: dict[str, int] = {}
        self.stopped: StopReason | None = None
        self.hidden_chars = 0

    # --- bookkeeping ---

    def skip(self, kind: Skip) -> None:
        self.skipped[kind.value] = self.skipped.get(kind.value, 0) + 1

    def in_scope(self, page: PageUrl) -> bool:
        scheme_ok = page.scheme == self.scope.scheme or (
            page.scheme == "https" and self.scope.scheme == "http"
        )
        return (
            scheme_ok
            and page.host == self.scope.host
            and path_in_prefixes(page.path, self.scope.prefixes)
        )

    def out_of_time(self) -> bool:
        return self.clock.monotonic() - self.started > self.limits.total_timeout_s

    async def get(self, url: str, *, max_bytes: int | None = None) -> FetchResult:
        """One paced request. Raises `FetchError`."""
        if self.last_request is not None:
            wait = self.last_request + self.interval - self.clock.monotonic()
            if wait > 0:
                await self.sleep(wait)
        self.last_request = self.clock.monotonic()
        self.requests += 1
        return await self.fetcher.fetch(
            url,
            max_bytes=self.limits.max_bytes if max_bytes is None else max_bytes,
            timeout_s=self.limits.page_timeout_s,
        )

    # --- robots.txt ---

    async def load_robots(self) -> bool:
        """False when the site must not be crawled this time."""
        url = f"{self.scope.scheme}://{self.scope.host}/robots.txt"
        for _ in range(self.limits.max_redirects + 1):
            try:
                result = await self.get(url, max_bytes=self.limits.robots_max_bytes)
            except FetchError:
                return self._robots_unavailable()
            if result.is_redirect:
                here = canonical_page_url(url)
                nxt = (
                    resolve_page_url(here, result.location)
                    if here is not None and result.location is not None
                    else None
                )
                # Same host and same scheme: a robots.txt may not send us to plain http.
                if (
                    here is None
                    or nxt is None
                    or nxt.host != self.scope.host
                    or nxt.scheme != here.scheme
                ):
                    return self._robots_unavailable()
                url = nxt.url
                continue
            if result.status == 200:
                if result.truncated:
                    # Over the cap: the rules past it are unknown, and an empty prefix would
                    # read as "no rules". Fail closed.
                    return self._robots_unavailable()
                text = decode_body(result.body, result.content_type)
                self.robots = parse_robots(text)
                delay = self.robots.crawl_delay_s
                if delay is not None:
                    self.interval = max(
                        self.limits.min_interval_s, min(delay, self.limits.max_crawl_delay_s)
                    )
                return True
            if 400 <= result.status < 500 and result.status != 429:
                self.robots = ALLOW_ALL  # RFC 9309: unavailable (4xx) means no rules
                return True
            return self._robots_unavailable()
        return self._robots_unavailable()

    def _robots_unavailable(self) -> bool:
        self.robots = DISALLOW_ALL
        self.stopped = StopReason.ROBOTS_UNAVAILABLE
        return False

    def robots_allows(self, page: PageUrl) -> bool:
        return self.robots.allowed(page.path + (f"?{page.query}" if page.query else ""))

    # --- one page, redirects included ---

    async def load(self, start: PageUrl) -> tuple[PageUrl, FetchResult] | Skip | StopReason:
        """Fetch `start`, following in-scope redirects. A `Skip` says why nothing was loaded; a
        `StopReason` ends the crawl (rate limit, errors)."""
        current = start
        for _ in range(self.limits.max_redirects + 1):
            if not self.robots_allows(current):
                return Skip.ROBOTS
            try:
                result = await self.get(current.url)
            except FetchError:
                self.errors += 1
                return Skip.FETCH_ERROR
            if result.status == 429:
                return StopReason.RATE_LIMITED
            if result.is_redirect:
                nxt = (
                    resolve_page_url(current, result.location)
                    if result.location is not None
                    else None
                )
                if nxt is None or not self.in_scope(nxt):
                    return Skip.REDIRECT_REFUSED
                current = nxt
                continue
            if result.status >= 500:
                self.errors += 1
            return current, result
        return Skip.REDIRECT_REFUSED

    # --- the crawl ---

    async def execute(self, known_refs: Collection[str]) -> CrawlResult:
        scope = self.scope
        start = PageUrl(scope.scheme, scope.host, scope.start_path, "")
        if not await self.load_robots():
            return self.result([], set())
        known = set(known_refs)
        if not self.robots_allows(start):
            self.stopped = StopReason.ROBOTS_DISALLOWS_START
            # The site now opts out of the whole registered start: what was read from it before is
            # no longer ours to keep, so every page it is known by goes now, not at the time to
            # live. (An unreachable robots.txt is different: that keeps what is indexed.)
            return self.result([], {start.ref, *(r for r in known if self._known_in_scope(r))})

        queue: deque[tuple[PageUrl, int]] = deque([(start, 0)])
        seen: set[str] = {start.ref}
        for ref in sorted(known):
            known_page = canonical_page_url(f"{scope.scheme}://{ref}")
            if known_page is not None and self.in_scope(known_page) and known_page.ref not in seen:
                seen.add(known_page.ref)
                queue.append((known_page, 0))
        pages: list[FetchedPage] = []
        removed: set[str] = set()
        hashes: set[str] = set()
        fetched = 0
        first = True
        while queue:
            if self.out_of_time():
                self.stopped = StopReason.DEADLINE
                break
            if fetched >= self.limits.pages:
                self.stopped = StopReason.PAGE_CAP
                break
            page_url, depth = queue.popleft()
            fetched += 1
            outcome = await self.load(page_url)
            if isinstance(outcome, StopReason):
                self.stopped = outcome
                break
            if isinstance(outcome, Skip):
                self.skip(outcome)
                if outcome is Skip.ROBOTS and page_url.ref in known:
                    removed.add(page_url.ref)  # robots.txt now disallows a page we had read
                if first:
                    self.stopped = StopReason.START_FAILED
                    break
            else:
                final, result = outcome
                if final.ref != page_url.ref:
                    removed.add(page_url.ref)  # it now redirects: its own content is gone
                    if final.ref in seen:
                        self.skip(Skip.DUPLICATE)
                        first = False
                        continue
                    seen.add(final.ref)
                loaded = await self.read(final, result, depth)
                if loaded is None:
                    if result.status in (404, 410):
                        removed.add(final.ref)
                    if first:
                        self.stopped = StopReason.START_FAILED
                        break
                else:
                    page, extracted = loaded
                    if extracted.noindex:
                        removed.add(page.ref)
                        self.skip(Skip.NOINDEX)
                    elif page.content_hash in hashes:
                        self.skip(Skip.DUPLICATE)
                    else:
                        hashes.add(page.content_hash)
                        pages.append(page)
                    if depth < self.limits.depth and not extracted.nofollow:
                        self.enqueue(final, extracted, depth, seen, queue)
            first = False
            if self.errors >= self.limits.max_errors:
                self.stopped = StopReason.TOO_MANY_ERRORS
                break
        return self.result(pages, removed)

    def _known_in_scope(self, ref: str) -> bool:
        page = canonical_page_url(f"{self.scope.scheme}://{ref}")
        return page is not None and self.in_scope(page)

    def enqueue(
        self,
        page: PageUrl,
        extracted: Extracted,
        depth: int,
        seen: set[str],
        queue: deque[tuple[PageUrl, int]],
    ) -> None:
        for href in extracted.links:
            link = resolve_page_url(page, href)
            if (
                link is not None
                and link.ref not in seen
                and len(seen) < MAX_SEEN
                and self.in_scope(link)
            ):
                seen.add(link.ref)
                queue.append((link, depth + 1))

    async def read(
        self, page: PageUrl, result: FetchResult, depth: int
    ) -> tuple[FetchedPage, Extracted] | None:
        """The page's text, or None (with the reason counted) when it is not indexable."""
        if result.status != 200:
            self.skip(Skip.GONE if result.status in (404, 410) else Skip.HTTP_ERROR)
            return None
        media = _media_type(result.content_type)
        if media not in _HTML_TYPES | _TEXT_TYPES:
            self.skip(Skip.CONTENT_TYPE)
            return None
        if result.truncated:
            self.skip(Skip.TOO_LARGE)
            return None
        # Decoding and parsing up to 2 MB is CPU work: keep it off the event loop.
        extracted = await anyio.to_thread.run_sync(
            partial(self._extract, media, result.body, result.content_type)
        )
        self.hidden_chars += extracted.hidden_chars
        directives = (result.x_robots_tag or "").lower()
        if directives:
            extracted = replace(
                extracted,
                noindex=extracted.noindex or "noindex" in directives or "none" in directives,
                nofollow=extracted.nofollow or "nofollow" in directives or "none" in directives,
            )
        if not extracted.text.strip():
            self.skip(Skip.EMPTY)
            return None
        return (
            FetchedPage(
                ref=page.ref,
                url=page.url,
                path=page.path + (f"?{page.query}" if page.query else ""),
                title=extracted.title,
                text=extracted.text,
                content_hash=content_hash(extracted.text),
                depth=depth,
            ),
            extracted,
        )

    def _extract(self, media: str, body: bytes, content_type: str | None) -> Extracted:
        text = decode_body(body, content_type)
        if media in _HTML_TYPES:
            return extract_html(text, max_chars=self.limits.max_text_chars)
        return extract_plain(text, max_chars=self.limits.max_text_chars)

    def result(self, pages: list[FetchedPage], removed: set[str]) -> CrawlResult:
        return CrawlResult(
            pages=tuple(pages),
            removed=tuple(sorted(removed)),
            skipped=dict(self.skipped),
            requests=self.requests,
            stopped=self.stopped,
            hidden_chars=self.hidden_chars,
        )
