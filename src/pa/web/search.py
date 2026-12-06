"""On-request web search: the query guard, the numbered hits and the service (D5.8, AD-30 6).

**What this module is.** The code half of the `web-search` skill. The chat tools
(`pa.agents.chat_web`) call it; it calls the Tavily client (`pa.connectors.tavily`) and, to read
one hit, the D5.7 crawler over the D5.7 `HttpxFetcher` (public addresses only, address pinning,
robots.txt, size and time caps, in-host redirects only, text extraction).

**The query guard is a data-loss guard, not language routing.** The model writes the query, and a
query leaves this computer. `scrub_query` therefore removes four *shapes* of personal data before
it is sent: e-mail addresses, IBANs, and digit runs that are phone numbers or card numbers (seven
or more digits, with the usual separators). It never reads what the owner or the model *means*, it
matches no word of any language, and it does not decide whether to search; it only strips
characters that have a fixed shape. This is the one place of the web-search path that uses a
regular expression, and `tests/policy/test_web_search_boundaries.py` pins it as such. It cannot
find a name or an address, so the skill text also tells the model to keep personal details out of
the query, and the reply shows the owner exactly what was sent (`Searched: <query>`).

**No URL reaches the model.** A hit keeps its URL here, in a table the code owns. The model sees a
number, a title, a host and a snippet, and `web_read` takes the number. The table is per turn
(`TurnState.web_hits`), so a number from an earlier turn means nothing.

**Limits.** Per owner 5 searches an hour and 20 a day (settings), counted when the call is made so
that a failing call still costs one; per turn 2 searches and 2 reads. The owner counters live in
this object: they are soft limits that start again when the process (`john run`) restarts.
"""

from __future__ import annotations

import re
import unicodedata
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

import anyio
import httpx

from pa.connectors.tavily import MAX_RESULTS, RawHit, TavilyClient
from pa.core.clock import Clock
from pa.core.results import ErrorCategory, PaError
from pa.ops.secrets import SecretStore
from pa.web.crawl import CrawlLimits, CrawlScope, SiteCrawler, StopReason
from pa.web.fetch import Fetcher, HttpxFetcher
from pa.web.urls import canonical_page_url

KEY_NAME = "tavily_api_key"  # the keyring entry; never `.env`
SKILL_NAME = "web-search"

MAX_QUERY_CHARS = 200
MAX_RAW_QUERY_CHARS = 1000  # cut before the patterns run, so a huge query costs no CPU
MIN_PHONE_DIGITS = 7
OVERLAP_CHARS = 20  # a run this long, copied from private text, keeps the query home
TITLE_CHARS = 120
SNIPPET_CHARS = 240
PAGE_CHARS = 2000
PER_TURN_SEARCHES = 2
PER_TURN_READS = 2
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)

# Shapes, not words. An IBAN is two letters, two digits and groups of four letters or digits.
_EMAIL = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")
# After the first group every group of four holds a digit, so the word that follows an IBAN
# ("... 6769 bank") is not swallowed with it.
_IBAN = re.compile(
    r"\b[A-Za-z]{2}\d{2}[ ]?[A-Za-z0-9]{4}"
    r"(?:[ ]?(?=[A-Za-z0-9]{0,3}\d)[A-Za-z0-9]{4}){1,6}(?:[ ]?\d{1,3})?\b"
)
_DIGIT_RUN = re.compile(r"\+?\(?\d[\d ()./\-]*\d")
_DATE_SHAPES = (
    re.compile(r"\d{4}-\d{2}-\d{2}"),
    re.compile(r"\d{1,2}[./-]\d{1,2}[./-]\d{2,4}"),
)


class WebSearchState(StrEnum):
    ON = "on"
    OFF = "off"  # PA_WEB_SEARCH=off
    NO_KEY = "no_key"
    NO_KEYRING = "no_keyring"  # this computer has no secret store to hold a key


def read_key(secrets: SecretStore | None) -> str | None:
    """The stored Tavily key, or None when there is none or the store cannot be read."""
    if secrets is None:
        return None
    try:
        return secrets.get(KEY_NAME) or None
    except PaError:
        return None


def web_search_state(enabled: bool, secrets: SecretStore | None) -> WebSearchState:
    """Whether web search can run now. Reads the keyring each time: a key added by
    `john onboard web` while `john run` is up takes effect on the next turn."""
    if not enabled:
        return WebSearchState.OFF
    if secrets is None:
        return WebSearchState.NO_KEYRING
    return WebSearchState.ON if read_key(secrets) else WebSearchState.NO_KEY


# --- the query ----------------------------------------------------------------------------------


def _keep_digit_run(match: re.Match[str]) -> str:
    text = match.group(0)
    digits = sum(1 for c in text if c.isdigit())
    if digits < MIN_PHONE_DIGITS or any(shape.fullmatch(text) for shape in _DATE_SHAPES):
        return text
    return " "


def scrub_query(text: str) -> str:
    """The query as it may leave this computer: control characters gone, e-mail addresses, IBANs
    and phone-or-card digit runs removed, spaces collapsed, at most 200 characters.

    The integration owner approved this shape-only regex on 2 Nov 2026 as a data-loss guard on
    identifiers, not as a routing rule.

    `invalid_input` when nothing is left. A date such as 2026-10-30 is kept: it is a date shape,
    not a number that identifies a person."""
    # NFKC first: a fullwidth at sign or full stop would otherwise slip past the e-mail shape.
    cleaned = unicodedata.normalize("NFKC", text[:MAX_RAW_QUERY_CHARS])
    cleaned = "".join(" " if unicodedata.category(c).startswith("C") else c for c in cleaned)
    cleaned = _EMAIL.sub(" ", cleaned)
    cleaned = _IBAN.sub(" ", cleaned)
    cleaned = _DIGIT_RUN.sub(_keep_digit_run, cleaned)
    cleaned = " ".join(cleaned.split())[:MAX_QUERY_CHARS].rstrip()
    if not cleaned:
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            "the query is empty once personal data is removed; write it with general words",
        )
    return cleaned


def _norm(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def check_overlap(query: str, private_texts: Iterable[str], owner_text: str) -> None:
    """`permission_denied` when the query holds a run of `OVERLAP_CHARS` or more characters that
    appears in this turn's context pack or tool results (`private_texts`) and not in the owner's
    own message. A character-run match after NFKC, casefolding and whitespace collapsing: it reads
    no wording. It stops a model from copying a calendar title, a note or a message into a query
    that leaves the computer; the owner's own words may go."""
    q = _norm(query)
    if len(q) < OVERLAP_CHARS:
        return
    own = _norm(owner_text)
    corpus = "\n".join(_norm(t) for t in private_texts)
    for i in range(len(q) - OVERLAP_CHARS + 1):
        run = q[i : i + OVERLAP_CHARS]
        if run in corpus and run not in own:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED,
                "the query repeats text from the owner's own data; write it in general words",
            )


# --- the hits -----------------------------------------------------------------------------------


def clean_text(text: str, limit: int) -> str:
    """One line of third-party text: control and format characters become spaces, spaces
    collapse, and it is cut at `limit` characters."""
    flat = "".join(" " if unicodedata.category(c).startswith("C") else c for c in text)
    return " ".join(flat.split())[:limit].rstrip()


@dataclass(frozen=True, slots=True)
class WebHit:
    """One numbered result. `url` is the code's own table entry: it is never shown to the model
    and never in a `repr`."""

    number: int
    title: str
    host: str
    snippet: str
    url: str = field(repr=False)


def numbered_hits(raw: tuple[RawHit, ...]) -> tuple[WebHit, ...]:
    """At most five hits numbered from 1, in Tavily's order. A result whose address is not a
    public http(s) page (another scheme, credentials, an odd port, an IP address, a private name)
    or that repeats an earlier page is dropped, so every number can be read."""
    seen: set[str] = set()
    hits: list[WebHit] = []
    for item in raw:
        page = canonical_page_url(item.url)
        if page is None or page.ref in seen:
            continue
        seen.add(page.ref)
        hits.append(
            WebHit(
                number=len(hits) + 1,
                title=clean_text(item.title, TITLE_CHARS) or page.host,
                host=page.host,
                snippet=clean_text(item.content, SNIPPET_CHARS),
                url=page.url,
            )
        )
        if len(hits) == MAX_RESULTS:
            break
    return tuple(hits)


@dataclass(frozen=True, slots=True)
class ReadPage:
    host: str
    title: str | None
    text: str


# --- the service --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WebLimits:
    per_hour: int = 5
    per_day: int = 20
    per_turn_searches: int = PER_TURN_SEARCHES
    per_turn_reads: int = PER_TURN_READS


# One page: robots.txt and the page, nothing followed. No pause between the two requests, and a
# site's Crawl-delay is not waited out (two requests are not a crawl).
_READ_LIMITS = CrawlLimits(
    depth=0,
    pages=1,
    max_bytes=1_500_000,
    page_timeout_s=10.0,
    min_interval_s=0.0,
    max_crawl_delay_s=0.0,
    max_redirects=3,
    max_errors=1,
    max_text_chars=PAGE_CHARS,
    total_timeout_s=25.0,
    robots_max_bytes=100_000,
)


class WebSearch:
    """One per process. `state` is read at each use (the key may be added while it runs)."""

    def __init__(
        self,
        client: TavilyClient,
        state: Callable[[], WebSearchState],
        clock: Clock,
        *,
        limits: WebLimits | None = None,
        fetcher: Fetcher | None = None,
        sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
    ) -> None:
        self._client = client
        self._state = state
        self._clock = clock
        self.limits = limits or WebLimits()
        self._fetcher = fetcher
        self._sleep = sleep
        self._searches: deque[datetime] = deque()

    @property
    def state(self) -> WebSearchState:
        return self._state()

    def ready(self) -> bool:
        return self._state() is WebSearchState.ON

    def reserve(self) -> None:
        """Count one search against the hour and the day, or `rate_limited`. Called before the
        request, so a call that then fails still counts."""
        now = self._clock.now()
        while self._searches and now - self._searches[0] >= DAY:
            self._searches.popleft()
        in_hour = sum(1 for moment in self._searches if now - moment < HOUR)
        if in_hour >= self.limits.per_hour:
            raise PaError(ErrorCategory.RATE_LIMITED, "the hourly limit of web searches is used up")
        if len(self._searches) >= self.limits.per_day:
            raise PaError(ErrorCategory.RATE_LIMITED, "the daily limit of web searches is used up")
        self._searches.append(now)

    async def search(self, query: str) -> tuple[WebHit, ...]:
        """Numbered hits for an already scrubbed query. Raises `TavilyError`; never retries."""
        return numbered_hits(await self._client.search(query))

    async def read(self, hit: WebHit) -> ReadPage:
        """The text of one hit's page, through the D5.7 crawler limited to one page: robots.txt is
        read first and honoured, a redirect may stay on the same host only, and the text is cut at
        2,000 characters. Raises a typed `PaError`."""
        page = canonical_page_url(hit.url)
        if page is None:  # cannot happen for a hit from `numbered_hits`; refuse rather than guess
            raise PaError(ErrorCategory.INVALID_INPUT, "that result cannot be read")
        if self._fetcher is None:
            self._fetcher = HttpxFetcher.create()
        crawler = SiteCrawler(
            self._fetcher, limits=_READ_LIMITS, clock=self._clock, sleep=self._sleep
        )
        scope = CrawlScope(
            page.scheme, page.host, page.path + (f"?{page.query}" if page.query else ""), ("/",)
        )
        result = await crawler.crawl(scope)
        if result.pages:
            fetched = result.pages[0]
            return ReadPage(page.host, fetched.title, fetched.text[:PAGE_CHARS])
        if result.stopped in (StopReason.ROBOTS_DISALLOWS_START, StopReason.ROBOTS_UNAVAILABLE):
            raise PaError(
                ErrorCategory.PERMISSION_DENIED,
                "the site's robots.txt does not allow reading that page",
            )
        if result.stopped is StopReason.RATE_LIMITED:
            raise PaError(ErrorCategory.RATE_LIMITED, "the site is rate limiting reads")
        reason = next(iter(result.skipped), "unreadable")
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, f"the page could not be read ({reason})")


def build_web_search(
    *,
    enabled: bool,
    secrets: SecretStore | None,
    clock: Clock,
    per_hour: int = 5,
    per_day: int = 20,
    transport: httpx.AsyncBaseTransport | None = None,
    fetcher: Fetcher | None = None,
) -> WebSearch:
    """The process's web search. `transport` and `fetcher` are test seams."""
    client = TavilyClient(lambda: read_key(secrets), transport=transport)
    return WebSearch(
        client,
        lambda: web_search_state(enabled, secrets),
        clock,
        limits=WebLimits(per_hour=per_hour, per_day=per_day),
        fetcher=fetcher,
    )


__all__ = [
    "KEY_NAME",
    "MAX_QUERY_CHARS",
    "OVERLAP_CHARS",
    "PER_TURN_READS",
    "PER_TURN_SEARCHES",
    "SKILL_NAME",
    "ReadPage",
    "WebHit",
    "WebLimits",
    "WebSearch",
    "WebSearchState",
    "build_web_search",
    "check_overlap",
    "clean_text",
    "numbered_hits",
    "read_key",
    "scrub_query",
    "web_search_state",
]
