"""Real browser reads: intercepted synthetic origins (`FixtureBrowser`) and, for the sites the
owner approved, the installed Edge on a John-owned profile (`LiveBrowser`, AD-42).

Context routing is an application boundary, not a process/DNS/WebRTC sandbox. A live read may
reach only the approved host of the workflow it runs and the asset hosts approved with it; every
other request is aborted and recorded, which fails the read closed.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from fnmatch import fnmatch
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import urlencode, urlsplit

import anyio
from anyio import CancelScope, fail_after, move_on_after
from playwright.async_api import (
    BrowserContext,
    ConsoleMessage,
    Error,
    Page,
    Playwright,
    Route,
    WebSocketRoute,
    async_playwright,
)
from pydantic import ValidationError

from pa.browser.flights import rank_offers
from pa.browser.leho import read_items
from pa.core.canonical import canonical_json, content_hash
from pa.core.clock import Clock
from pa.core.models import BrowserReadResult, BrowserStop, FlightOption, FlightSearch, Money
from pa.core.results import ErrorCategory, PaError

FLIGHTS_ORIGIN = "https://flights.fixture.invalid"
LEHO_ORIGIN = "https://leho.fixture.invalid"
FLIGHTS_URL = FLIGHTS_ORIGIN + "/search"
LEHO_URL = LEHO_ORIGIN + "/courses"
_EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
_FIXTURES = Path(__file__).resolve().parents[3] / "sim" / "browser"
_MARKER = ".pa-fixture-browser"
_SNAPSHOT_BYTES = 8192
_SCREENSHOT_BYTES = 262144
_ACTIVE_TIMEOUT_SECONDS = 15
# Per-step page limits: a slow or stalled page stops the read instead of waiting. Tests on slow
# hosted runners may raise them (tests/conftest.py); production keeps these values.
_STEP_TIMEOUT_MS = 1000
_SETTLE_TIMEOUT_MS = 1500
# Starting Edge is not page work: it gets its own bound, which tests on slow runners may raise.
_LAUNCH_TIMEOUT_MS = 10000
# Any launch failure, a refused sandbox included: fail closed, never retried unsandboxed.
_NO_SANDBOXED_EDGE = "installed Edge did not start (sandbox on)"
# The named read workflows (flights, leho) navigate once; this is that navigation's bound. It is a
# constant, with the value it always had, so hosted CI can widen it in tests/conftest.py.
_READ_GOTO_TIMEOUT_MS = 5000
# A routed-site session may navigate this many times (goto, link or form submit) and no more.
_MAX_SITE_NAVIGATIONS = 8
_CLOSE_TIMEOUT_SECONDS = 5
_MAX_SEEN_HOSTS = 64  # a hostile page cannot grow the audit set without bound


def _site_url(url: str) -> tuple[str, bool]:
    """Hostname of a request URL, and whether it is plain https: no port, no userinfo."""
    try:
        parts = urlsplit(url)
        return parts.hostname or "", (
            parts.scheme == "https"
            and parts.port is None
            and parts.username is None
            and parts.password is None
        )
    except ValueError:
        return "", False


def claim_profile(profile: Path, marker_text: str) -> None:
    """Make `profile` this browser's own, or refuse it. A folder that holds anything and does not
    carry exactly this marker (the owner's everyday Edge profile, another site's, a fixture's) is
    never opened."""
    marker = profile / _MARKER
    if (
        profile.exists()
        and any(profile.iterdir())
        and (not marker.is_file() or marker.read_text(encoding="utf-8") != marker_text)
    ):
        raise PaError(
            ErrorCategory.PERMISSION_DENIED, "refusing a browser profile John does not own"
        )
    profile.mkdir(parents=True, exist_ok=True)
    marker.write_text(marker_text, encoding="utf-8")


class SiteResponder(Protocol):
    """The route map of one synthetic site: an exact URL in, the page body out, or None to block."""

    def respond(self, url: str) -> str | None: ...


def live_smoke_status(clock: Clock) -> BrowserReadResult:
    return BrowserReadResult(
        workflow="flights",
        stop=BrowserStop.SOURCE_UNAVAILABLE,
        observed_at=clock.now(),
        explanation="Live site read blocked: no permitted target or verified hostile-page egress "
        "isolation. Only intercepted synthetic origins are supported; no live request was made.",
    )


class FixtureBrowser:
    """A trusted fixture harness; HTML/path configuration is never a model-facing tool."""

    def __init__(
        self,
        profile_dir: Path,
        clock: Clock,
        *,
        fixture_html: str | None = None,
        executable_path: Path | None = None,
    ) -> None:
        self._profile = profile_dir
        self._clock = clock
        self._html = fixture_html
        self._executable = executable_path or _EDGE
        self._playwright: Playwright | None = None
        self._context: BrowserContext | None = None
        self._workflow: Literal["flights", "leho", "site"] | None = None
        self._events: list[str] = []
        self._pages = 0
        self._served = 0
        self._expected_url = ""
        self._snapshot = ""
        self._responder: SiteResponder | None = None
        self._approved_hosts: frozenset[str] = frozenset()
        self._hosts: set[str] = set()
        self._navigations = 0

    @property
    def hosts_seen(self) -> tuple[str, ...]:
        """Hostnames the page asked for in the current site session (names only, no content)."""
        return tuple(sorted(self._hosts))

    @property
    def navigations(self) -> int:
        return self._navigations

    @property
    def max_navigations(self) -> int:
        return _MAX_SITE_NAVIGATIONS

    @property
    def step_timeout_ms(self) -> int:
        return _STEP_TIMEOUT_MS

    @property
    def settle_timeout_ms(self) -> int:
        return _SETTLE_TIMEOUT_MS

    @property
    def active_timeout_seconds(self) -> float:
        return _ACTIVE_TIMEOUT_SECONDS

    @property
    def sign_in_paths(self) -> tuple[str, ...]:
        """Path patterns of the site's sign-in pages (`fnmatch`); a synthetic site has none."""
        return ()

    @property
    def boundary_events(self) -> tuple[str, ...]:
        """Content-free actual browser-boundary observations, capped at sixteen."""
        return tuple(self._events)

    async def __aenter__(self) -> FixtureBrowser:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()

    async def close(self) -> None:
        """Release the browser. State is cleared first and each step is bounded and shielded, so
        a cancelled caller or a wedged browser process cannot leave a half-closed harness."""
        context, playwright = self._context, self._playwright
        self._context = None
        self._playwright = None
        if context is not None:
            with move_on_after(_CLOSE_TIMEOUT_SECONDS, shield=True):
                await context.close()
        if playwright is not None:
            with move_on_after(_CLOSE_TIMEOUT_SECONDS, shield=True):
                await playwright.stop()

    def _event(self, kind: str) -> None:
        if len(self._events) < 16:
            self._events.append(kind)

    def _console(self, message: ConsoleMessage) -> None:
        if "Service Worker registration blocked" in message.text:
            self._event("service_worker_blocked")

    async def _socket(self, socket: WebSocketRoute) -> None:
        self._event("websocket_blocked")
        await socket.close(code=1008, reason="fixture-only named workflow")

    async def _site_route(self, route: Route, responder: SiteResponder) -> None:
        """Serve an exact, approved-host main-frame GET from the route map; abort the rest.

        Subresources, frames, other hosts, other methods, extra tabs and navigations beyond the
        cap are all blocked and counted, exactly as the named read workflows do.
        """
        request = route.request
        host, plain = _site_url(request.url)
        if len(self._hosts) < _MAX_SEEN_HOSTS:
            self._hosts.add(host)
        html: str | None = None
        if (
            plain
            and host in self._approved_hosts
            and request.method == "GET"
            and request.is_navigation_request()
            and request.frame.parent_frame is None
            and self._pages <= 1
            and self._navigations < _MAX_SITE_NAVIGATIONS
        ):
            html = responder.respond(request.url)
        if html is None:
            self._event("download_blocked" if "/download" in request.url else "http_blocked")
            await route.abort("blockedbyclient")
            return
        self._navigations += 1
        await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)

    @asynccontextmanager
    async def site_session(
        self, responder: SiteResponder | None, approved_hosts: frozenset[str]
    ) -> AsyncIterator[Page]:
        """One tab on a routed synthetic site, under the boundaries of the named workflows.

        The browser starts before the caller enters its time cap, so the cap covers steps only.
        The responder and the approved hosts are installed only once the browser has started and
        are always cleared on exit, and the tab is always closed here: the caller never owns the
        cleanup. Every request still passes through `_site_route`.
        """
        self._events.clear()
        self._pages = 0
        self._navigations = 0
        self._hosts = set()
        page: Page | None = None
        try:
            context = await self._start("site")
            self._approved_hosts = approved_hosts
            self._responder = responder
            page = await context.new_page()
            page.set_default_timeout(_STEP_TIMEOUT_MS)
            yield page
        finally:
            self._responder = None
            self._approved_hosts = frozenset()
            if page is not None and not page.is_closed():
                with CancelScope(shield=True), move_on_after(_CLOSE_TIMEOUT_SECONDS):
                    await page.close()

    async def _route(self, route: Route) -> None:
        if self._responder is not None:
            await self._site_route(route, self._responder)
            return
        request = route.request
        if (
            request.url == self._expected_url
            and request.method == "GET"
            and request.is_navigation_request()
            and request.frame.parent_frame is None
            and self._pages <= 1
            and self._served == 0
        ):
            self._served += 1
            html = self._html
            if html is None:
                html = (_FIXTURES / f"{self._workflow}.html").read_text(encoding="utf-8")
            await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return
        self._event("download_blocked" if "/download" in request.url else "http_blocked")
        await route.abort("blockedbyclient")

    async def _page_opened(self, page: Page) -> None:
        self._pages += 1
        page.on("console", self._console)
        page.on("filechooser", lambda _: self._event("filechooser_blocked"))
        page.on("download", lambda _: self._event("download_blocked"))
        if self._pages > 1:
            self._event("popup_blocked")
            await page.close()

    async def _start(self, workflow: Literal["flights", "leho", "site"]) -> BrowserContext:
        if self._workflow is not None and self._workflow != workflow:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "workflow profiles are separate")
        if self._context is not None:
            return self._context
        claim_profile(self._profile, self._marker(workflow))
        if not self._executable.is_file():
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "installed Edge executable unavailable")
        try:
            self._playwright = await async_playwright().start()
            try:
                self._context = await self._playwright.chromium.launch_persistent_context(
                    self._profile,
                    executable_path=self._executable,
                    headless=True,
                    chromium_sandbox=True,  # Playwright adds --no-sandbox otherwise (audit S1)
                    accept_downloads=False,
                    service_workers="block",
                    permissions=[],
                    args=[
                        "--disable-gpu",
                        "--disable-background-networking",
                        "--disable-extensions",
                    ],
                    timeout=_LAUNCH_TIMEOUT_MS,
                )
            except Error as exc:
                raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, _NO_SANDBOXED_EDGE) from exc
            await self._context.clear_permissions()
            await self._context.route("**/*", self._route)
            await self._context.route_web_socket("**/*", self._socket)
            # Close the initial blank page before the first permitted workflow navigation.
            for page in self._context.pages:
                await page.close()
            self._context.on("page", self._page_opened)
        except BaseException:
            # A cancelled or failed launch must not leave a half-started browser behind.
            with CancelScope(shield=True):
                await self.close()
            raise
        self._workflow = workflow
        return self._context

    def _marker(self, workflow: str) -> str:
        return f"fixture-v1:{workflow}"

    def _result(
        self,
        workflow: Literal["flights", "leho"],
        stop: BrowserStop,
        explanation: str,
        **values: object,
    ) -> BrowserReadResult:
        return BrowserReadResult.model_validate(
            {
                "workflow": workflow,
                "stop": stop,
                "observed_at": self._clock.now(),
                "page_url": self._expected_url or None,
                "snapshot": self._snapshot,
                "observation_hash": content_hash(self._snapshot) if self._snapshot else None,
                "explanation": explanation,
                **values,
            }
        )

    def _boundary(self, workflow: Literal["flights", "leho"]) -> BrowserReadResult | None:
        if not self._events:
            return None
        stop = (
            BrowserStop.DOWNLOAD_BLOCKED
            if "download_blocked" in self._events
            else BrowserStop.WRONG_ORIGIN
        )
        return self._result(
            workflow, stop, "Page attempted an operation outside the named read workflow."
        )

    async def _read_page(
        self,
        workflow: Literal["flights", "leho"],
        url: str,
    ) -> tuple[Page | None, BrowserReadResult | None]:
        self._events.clear()
        self._pages = 0
        self._served = 0
        self._snapshot = ""
        self._expected_url = url
        context = await self._start(workflow)
        page = await context.new_page()
        page.set_default_timeout(_STEP_TIMEOUT_MS)
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=_READ_GOTO_TIMEOUT_MS)
            await page.wait_for_load_state("networkidle", timeout=_SETTLE_TIMEOUT_MS)
        except Error:
            return page, self._boundary(workflow) or self._result(
                workflow,
                BrowserStop.SOURCE_UNAVAILABLE,
                "The named synthetic page did not load.",
            )
        if boundary := self._boundary(workflow):
            return page, boundary
        if page.url != url:
            return page, self._result(
                workflow, BrowserStop.WRONG_ORIGIN, "Unexpected navigation target."
            )
        for name, stop in (("login", BrowserStop.LOGIN_REQUIRED), ("captcha", BrowserStop.CAPTCHA)):
            if await page.get_by_test_id(name).count():
                return page, self._result(workflow, stop, "Named page requires owner handover.")
        try:
            snapshot = await page.locator("body").aria_snapshot(timeout=_STEP_TIMEOUT_MS)
        except Error:
            # No vision model/tool exists here: take a bounded in-memory checkpoint, then stop.
            reason = "Accessibility snapshot unavailable; screenshot checkpoint requires review."
            try:
                screenshot = await page.screenshot(timeout=_STEP_TIMEOUT_MS, animations="disabled")
            except Error:
                # A loaded machine can miss the 1 s budget; the read still stops, with this reason,
                # instead of surfacing as a generic validation failure.
                reason = "Accessibility snapshot and screenshot checkpoint unavailable."
            else:
                if len(screenshot) > _SCREENSHOT_BYTES:
                    reason = "Accessibility and screenshot checkpoints exceed the read budget."
            return page, self._result(workflow, BrowserStop.LAYOUT_CHANGED, reason)
        if len(snapshot.encode("utf-8")) > _SNAPSHOT_BYTES:
            return page, self._result(
                workflow, BrowserStop.STEP_LIMIT, "Accessibility snapshot exceeds 8192 bytes."
            )
        self._snapshot = snapshot
        container = "flight-results" if workflow == "flights" else "leho-items"
        if await page.get_by_test_id(container).count() != 1:
            return page, self._result(
                workflow, BrowserStop.LAYOUT_CHANGED, "Named result layout unavailable."
            )
        return page, None

    def _pin_observation(self, values: object) -> bool:
        # Accessible text can omit datetime/identity attributes. Pin the exact parsed DOM
        # witness too, so a staged snapshot supports every returned typed field.
        snapshot = self._snapshot + "\n[typed DOM observation]\n" + canonical_json(values).decode()
        if len(snapshot.encode("utf-8")) > _SNAPSHOT_BYTES:
            self._snapshot = ""
            return False
        self._snapshot = snapshot
        return True

    async def search_flights(self, request: FlightSearch) -> BrowserReadResult:
        try:
            with fail_after(_ACTIVE_TIMEOUT_SECONDS):
                return await self._search_flights(request)
        except ValidationError as exc:
            raise PaError(ErrorCategory.INVALID_INPUT, "invalid typed flight search") from exc
        except TimeoutError:
            await self.close()
            return self._result(
                "flights", BrowserStop.STEP_LIMIT, "Named browser active-time cap reached."
            )

    async def _search_flights(self, request: FlightSearch) -> BrowserReadResult:
        # A missing/unsupported request performs no read and must not relabel an earlier
        # witness with this attempt's observation time or search constraints.
        self._snapshot = ""
        self._expected_url = ""
        self._events.clear()
        request = FlightSearch.model_validate(request.model_dump())
        if (
            not request.departure_airport
            or not request.arrival_airport
            or not request.outbound_date
        ):
            return self._result(
                "flights",
                BrowserStop.MISSING_CONTEXT,
                "Departure, arrival and exact outbound date are required.",
            )
        if request.return_date is not None:
            return self._result(
                "flights",
                BrowserStop.MISSING_CONTEXT,
                "Return itinerary validation is unavailable in this outbound-only workflow.",
            )
        if request.passengers != 1:
            return self._result(
                "flights",
                BrowserStop.MISSING_CONTEXT,
                "These observations establish one passenger's fare; group totals are unknown.",
            )
        url = (
            FLIGHTS_URL
            + "?"
            + urlencode(
                {
                    "from": request.departure_airport,
                    "to": request.arrival_airport,
                    "date": request.outbound_date.isoformat(),
                    "passengers": request.passengers,
                    "currency": request.currency,
                }
            )
        )
        page: Page | None = None
        try:
            page, stopped = await self._read_page("flights", url)
            if stopped is not None:
                return stopped
            if page is None:
                raise ValueError("missing page")
            offers = await self._flight_rows(page)
            if not self._pin_observation(offers):
                return self._result(
                    "flights", BrowserStop.STEP_LIMIT, "Typed observation exceeds snapshot budget."
                )
            ranked = rank_offers(request, offers)
            return self._boundary("flights") or self._result(
                "flights",
                BrowserStop.COMPLETED,
                "Ranked these observed synthetic outbound offers; availability remains uncertain.",
                offers=ranked,
            )
        except (Error, ValueError, PaError) as exc:
            if isinstance(exc, PaError) and exc.category is ErrorCategory.PERMISSION_DENIED:
                raise
            if isinstance(exc, PaError):
                return self._result("flights", BrowserStop.SOURCE_UNAVAILABLE, exc.failure.message)
            return self._result(
                "flights", BrowserStop.LAYOUT_CHANGED, "Flight observation could not be validated."
            )
        finally:
            if page is not None and not page.is_closed():
                await page.close()

    async def _flight_rows(self, page: Page) -> tuple[FlightOption, ...]:
        rows = page.get_by_test_id("flight-offer")
        if await rows.count() > 16:
            raise ValueError("flight offer cap exceeded")
        result: list[FlightOption] = []
        for row in await rows.all():
            key = await row.get_attribute("data-offer-id")
            text: dict[str, str] = {}
            for name in (
                "provider",
                "departure-airport",
                "arrival-airport",
                "price-minor",
                "currency",
                "stops",
                "duration-minutes",
                "fare",
                "baggage",
            ):
                text[name] = await row.get_by_test_id(name).inner_text(timeout=_STEP_TIMEOUT_MS)
            departure = await row.get_by_test_id("departure").get_attribute(
                "datetime", timeout=_STEP_TIMEOUT_MS
            )
            arrival = await row.get_by_test_id("arrival").get_attribute(
                "datetime", timeout=_STEP_TIMEOUT_MS
            )
            if key is None or departure is None or arrival is None:
                raise ValueError("flight identity/time unavailable")
            result.append(
                FlightOption(
                    offer_id=key,
                    provider=text["provider"],
                    page_url=page.url,
                    observed_at=self._clock.now(),
                    departure_airport=text["departure-airport"],
                    arrival_airport=text["arrival-airport"],
                    departure_at=datetime.fromisoformat(departure),
                    arrival_at=datetime.fromisoformat(arrival),
                    price=Money(amount_minor=int(text["price-minor"]), currency=text["currency"]),
                    stops=int(text["stops"]),
                    duration_minutes=int(text["duration-minutes"]),
                    fare_conditions=text["fare"],
                    baggage=text["baggage"],
                    availability_uncertain=True,
                )
            )
        return tuple(result)

    async def read_leho(self) -> BrowserReadResult:
        try:
            with fail_after(_ACTIVE_TIMEOUT_SECONDS):
                return await self._read_leho()
        except TimeoutError:
            await self.close()
            return self._result(
                "leho", BrowserStop.STEP_LIMIT, "Named browser active-time cap reached."
            )

    async def _read_leho(self) -> BrowserReadResult:
        page: Page | None = None
        try:
            page, stopped = await self._read_page("leho", LEHO_URL)
            if stopped is not None:
                return stopped
            if page is None:
                raise ValueError("missing page")
            items = await read_items(page)
            if not self._pin_observation(items):
                return self._result(
                    "leho", BrowserStop.STEP_LIMIT, "Typed observation exceeds snapshot budget."
                )
            return self._boundary("leho") or self._result(
                "leho",
                BrowserStop.COMPLETED,
                "Read named synthetic browser-visible course deadlines.",
                items=items,
            )
        except PaError as exc:
            if exc.category is ErrorCategory.PERMISSION_DENIED:
                raise
            return self._result("leho", BrowserStop.SOURCE_UNAVAILABLE, exc.failure.message)
        except (Error, ValueError, ValidationError):
            return self._result(
                "leho", BrowserStop.LAYOUT_CHANGED, "Course observation could not be validated."
            )
        finally:
            if page is not None and not page.is_closed():
                await page.close()


# --- live sites (AD-42) -----------------------------------------------------------------------

# What a page shows when it will not let a read through: a password field, a one-time code field
# (second factor) or a CAPTCHA. Code-owned selectors, never workflow data.
_STOP_SELECTORS = (
    "input[type=password]",
    "input[autocomplete=one-time-code]",
    "iframe[src*=captcha]",
    ".g-recaptcha",
    ".h-captcha",
    "[data-testid=captcha]",
    "[data-testid=login]",
)
# The event a live session records for a main-frame navigation to a host outside the approval:
# a site that sends the reader away (to its sign-in provider) is signed out, not readable.
NAVIGATION_BLOCKED = "navigation_blocked"
_LIVE_ONLY = "a live profile runs approved workflows only"
_TYPES = {".js": "application/javascript", ".css": "text/css", ".png": "image/png"}


async def asks_to_sign_in(page: Page, sign_in_paths: tuple[str, ...]) -> bool:
    """Whether the page is a stop: a sign-in path of the site, a password or one-time-code field,
    or a CAPTCHA. Nothing is read from a page that is one."""
    path = urlsplit(page.url).path
    if any(fnmatch(path, pattern) for pattern in sign_in_paths):
        return True
    for selector in _STOP_SELECTORS:
        try:
            if await page.locator(selector).count():
                return True
        except Error:
            continue
    return False


class LiveBrowser(FixtureBrowser):
    """The installed Edge on the profile John owns for one site (`<data_dir>/browser/<site_id>`).

    It never opens the owner's everyday profile: the folder must be empty or carry this site's
    marker. A request may go only to the approved hosts of the running workflow (the site's host
    and the asset hosts approved with it), with any resource type; a main-frame navigation must be
    a GET and counts against the navigation cap. Everything else is aborted and recorded, which
    the interpreter turns into a closed failure; a main-frame navigation off the approved hosts
    (the site sending the reader to its sign-in provider) is recorded as `navigation_blocked`.
    Downloads, extra tabs, service workers, WebSockets and permissions stay off, as in fixture
    mode.

    `upstream` is a trusted test-harness hook: when set, an allowed request is answered from it
    instead of the network, so a test never leaves the machine. It is never exposed to an agent.
    """

    def __init__(
        self,
        profile_dir: Path,
        clock: Clock,
        *,
        site_id: str,
        sign_in_paths: tuple[str, ...] = (),
        executable_path: Path | None = None,
        upstream: SiteResponder | None = None,
    ) -> None:
        super().__init__(profile_dir, clock, executable_path=executable_path)
        self._site_id = site_id
        self._sign_in = tuple(sign_in_paths)
        self._upstream = upstream

    @property
    def sign_in_paths(self) -> tuple[str, ...]:
        return self._sign_in

    def _marker(self, workflow: str) -> str:
        return f"live-v1:{self._site_id}"

    async def search_flights(self, request: FlightSearch) -> BrowserReadResult:
        raise PaError(ErrorCategory.PERMISSION_DENIED, _LIVE_ONLY)

    async def read_leho(self) -> BrowserReadResult:
        raise PaError(ErrorCategory.PERMISSION_DENIED, _LIVE_ONLY)

    async def _route(self, route: Route) -> None:
        request = route.request
        host, plain = _site_url(request.url)
        if len(self._hosts) < _MAX_SEEN_HOSTS:
            self._hosts.add(host)
        main = request.is_navigation_request() and request.frame.parent_frame is None
        # Read-only for every request: a script subrequest could otherwise write with the profile.
        approved = (
            plain
            and host in self._approved_hosts
            and self._pages <= 1
            and request.method in {"GET", "HEAD"}
        )
        if main and approved and self._navigations >= _MAX_SITE_NAVIGATIONS:
            approved = False
        if not approved:
            if main and not (plain and host in self._approved_hosts):
                self._event(NAVIGATION_BLOCKED)
            else:
                self._event("download_blocked" if "/download" in request.url else "http_blocked")
            await route.abort("blockedbyclient")
            return
        if main:
            self._navigations += 1
        if self._upstream is None:
            await route.continue_()
            return
        body = self._upstream.respond(request.url)
        if body is None:
            await route.fulfill(status=404, content_type="text/plain", body="")
            return
        suffix = Path(urlsplit(request.url).path).suffix
        kind = _TYPES.get(suffix, "text/html; charset=utf-8")
        await route.fulfill(status=200, content_type=kind, body=body)


SIGN_IN_TIMEOUT_S = 600.0
_SIGN_IN_POLL_S = 1.0


async def sign_in(
    profile: Path,
    site_id: str,
    start_url: str,
    *,
    executable_path: Path | None = None,
    sign_in_paths: tuple[str, ...] = (),
    timeout_s: float = SIGN_IN_TIMEOUT_S,
    headless: bool = False,
    upstream: SiteResponder | None = None,
) -> bool:
    """Open the site's own profile in a visible window on its start page, for the owner to sign
    in (AD-42 rule 2). John types nothing and reads nothing from the page: it only looks at the
    address and at whether a sign-in field is still showing. True when the start page was seen
    signed in; False when the owner closed the window first or the time ran out.

    The window is the owner's to drive (a sign-in provider may live on another host), so its
    requests are not routed; downloads, service workers and permissions stay off. `headless` and
    `upstream` are test-harness hooks: a test answers every request from `upstream` and never
    shows a window or leaves the machine."""
    claim_profile(profile, f"live-v1:{site_id}")
    executable = executable_path or _EDGE
    if not executable.is_file():
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "installed Edge executable unavailable")
    start = urlsplit(start_url)
    async with async_playwright() as playwright:
        try:
            context = await playwright.chromium.launch_persistent_context(
                profile,
                executable_path=executable,
                headless=headless,
                chromium_sandbox=True,  # Playwright adds --no-sandbox otherwise (audit S1)
                accept_downloads=False,
                service_workers="block",
                permissions=[],
                args=["--disable-extensions"],
                timeout=_LAUNCH_TIMEOUT_MS,
            )
        except Error as exc:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, _NO_SANDBOXED_EDGE) from exc
        try:
            if upstream is not None:
                await context.route("**/*", _answer_from(upstream))
            page = context.pages[0] if context.pages else await context.new_page()
            closed = False

            def gone(*_: object) -> None:
                nonlocal closed
                closed = True

            context.on("close", gone)
            page.on("close", gone)
            with move_on_after(timeout_s):
                with suppress(Error):
                    await page.goto(start_url, wait_until="domcontentloaded")
                while not closed:
                    with suppress(Error):
                        here = urlsplit(page.url)
                        if (here.scheme, here.hostname, here.path) == (
                            start.scheme,
                            start.hostname,
                            start.path,
                        ) and not await asks_to_sign_in(page, sign_in_paths):
                            return True
                    await anyio.sleep(_SIGN_IN_POLL_S)
            return False
        finally:
            with move_on_after(_CLOSE_TIMEOUT_SECONDS, shield=True), suppress(Error):
                await context.close()


def _answer_from(upstream: SiteResponder) -> Callable[[Route], Awaitable[None]]:
    async def answer(route: Route) -> None:
        body = upstream.respond(route.request.url)
        if body is None:
            await route.abort("blockedbyclient")
        else:
            await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)

    return answer
