"""The named synthetic workflows use an actual browser, never a provider account."""

from __future__ import annotations

from contextlib import suppress
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import anyio
import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Route
from tests.integration.workflow_support import describe_read

from pa.browser.driver import FixtureBrowser
from pa.core.clock import VirtualClock
from pa.core.models import BrowserStop, FlightOption, FlightSearch, Money
from pa.core.results import ErrorCategory, PaError

T0 = datetime(2026, 10, 24, 10, tzinfo=UTC)
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
EDGE_AVAILABLE = EDGE.exists()


def search() -> FlightSearch:
    return FlightSearch(
        departure_airport="BRU",
        arrival_airport="LIS",
        outbound_date=date(2026, 12, 20),
        currency="EUR",
        max_stops=1,
        max_minor=20000,
    )


@pytest.mark.anyio
@pytest.mark.skipif(not EDGE_AVAILABLE, reason="installed Edge fixture browser unavailable")
async def test_missing_input_after_success_cannot_relabel_the_previous_observation(
    tmp_path: Path,
) -> None:
    from pa.browser.driver import FixtureBrowser

    clock = VirtualClock(T0)
    async with FixtureBrowser(tmp_path / "browser", clock) as browser:
        first = await browser.search_flights(search())
        assert first.stop is BrowserStop.COMPLETED and first.snapshot, describe_read(first, browser)
        clock.advance(timedelta(minutes=5))
        stopped = await browser.search_flights(FlightSearch())
        assert stopped.stop is BrowserStop.MISSING_CONTEXT
        assert stopped.snapshot == "" and stopped.observation_hash is None
        assert stopped.page_url is None and stopped.offers == ()


def offer(key: str, *, amount: int = 15000, **changes: object) -> FlightOption:
    value = FlightOption(
        offer_id=key,
        provider="Synthetic Flights",
        page_url="https://flights.fixture.invalid/search",
        observed_at=T0,
        departure_airport="BRU",
        arrival_airport="LIS",
        departure_at=datetime(2026, 12, 20, 10, tzinfo=UTC),
        arrival_at=datetime(2026, 12, 20, 13, tzinfo=UTC),
        price=Money(amount_minor=amount, currency="EUR"),
        stops=0,
        duration_minutes=180,
        fare_conditions="Non-refundable synthetic fare",
        baggage="One cabin bag",
    )
    return FlightOption.model_validate({**value.model_dump(), **changes})


def test_rank_excludes_invalid_observations_and_preserves_restrictions() -> None:
    from pa.browser.flights import rank_offers

    good = offer("good")
    cheap = offer("cheap", amount=12000, stops=1)
    invalid = (
        offer("wrong_route", departure_airport="AMS"),
        offer(
            "wrong_date",
            departure_at=datetime(2026, 12, 21, 10, tzinfo=UTC),
            arrival_at=datetime(2026, 12, 21, 13, tzinfo=UTC),
        ),
        offer("wrong_currency", price=Money(amount_minor=1, currency="USD")),
        offer("expensive", amount=20001),
        offer("stops", stops=2),
        offer("wrong_duration", duration_minutes=179),
    )
    result = rank_offers(search(), (*invalid, good, cheap))
    assert [o.offer_id for o in result] == ["cheap", "good"]
    assert result[1].fare_conditions == good.fare_conditions
    assert result[1].baggage == good.baggage and result[1].availability_uncertain
    assert rank_offers(search(), tuple(reversed((*invalid, good, cheap)))) == result


@pytest.mark.anyio
async def test_group_price_cannot_be_claimed_from_a_single_passenger_observation(
    tmp_path: Path,
) -> None:
    from pa.browser.driver import FixtureBrowser
    from pa.browser.flights import rank_offers

    request = search().model_copy(update={"passengers": 2})
    assert rank_offers(request, (offer("single"),)) == ()
    async with FixtureBrowser(tmp_path / "unused", VirtualClock(T0)) as browser:
        result = await browser.search_flights(request)
    assert result.stop is BrowserStop.MISSING_CONTEXT and not result.offers
    assert not (tmp_path / "unused").exists()


def test_duplicate_offer_identity_is_rejected_instead_of_hiding_conflict() -> None:
    from pa.browser.flights import rank_offers

    with pytest.raises(PaError):
        rank_offers(search(), (offer("duplicate"), offer("duplicate", amount=1)))


@pytest.mark.anyio
async def test_real_browser_reads_typed_flights_and_browser_only_leho(tmp_path: Path) -> None:
    from pa.browser.driver import FixtureBrowser

    if not EDGE_AVAILABLE:
        pytest.skip("installed Edge is required for the Windows browser acceptance")
    async with FixtureBrowser(tmp_path / "flights", VirtualClock(T0)) as browser:
        result = await browser.search_flights(search())
    assert result.stop is BrowserStop.COMPLETED, describe_read(result, browser)
    assert [o.offer_id for o in result.offers] == ["fixture-direct", "fixture-connection"]
    assert all(o.observed_at == T0 and o.availability_uncertain for o in result.offers)
    assert result.observation_hash and result.snapshot
    assert '"departure_at"' in result.snapshot and '"fare_conditions"' in result.snapshot
    assert len(result.snapshot.encode()) <= 8192
    async with FixtureBrowser(tmp_path / "leho", VirtualClock(T0)) as browser:
        leho = await browser.read_leho()
    assert leho.stop is BrowserStop.COMPLETED, describe_read(leho, browser)
    assert leho.items[0].title == "Synthetic study report"
    assert leho.items[0].due.start == datetime(2026, 10, 26, 16, tzinfo=UTC)
    assert leho.page_url == "https://leho.fixture.invalid/courses"
    assert '"due"' in leho.snapshot and '"zone":"Europe/Brussels"' in leho.snapshot


@pytest.mark.anyio
async def test_missing_context_never_launches_a_browser(tmp_path: Path) -> None:
    from pa.browser.driver import FixtureBrowser

    browser = FixtureBrowser(
        tmp_path / "unused", VirtualClock(T0), executable_path=tmp_path / "absent"
    )
    result = await browser.search_flights(FlightSearch())
    assert result.stop is BrowserStop.MISSING_CONTEXT
    assert not (tmp_path / "unused").exists()
    await browser.close()


@pytest.mark.anyio
async def test_return_date_is_explicitly_unsupported_by_outbound_only_schema(
    tmp_path: Path,
) -> None:
    from pa.browser.driver import FixtureBrowser

    browser = FixtureBrowser(tmp_path / "unused", VirtualClock(T0))
    result = await browser.search_flights(
        search().model_copy(update={"return_date": date(2026, 12, 27)})
    )
    assert result.stop is BrowserStop.MISSING_CONTEXT and not result.offers
    assert "return" in result.explanation.lower()
    await browser.close()


@pytest.mark.anyio
async def test_no_results_is_a_completed_observation_not_a_fabricated_offer(tmp_path: Path) -> None:
    from pa.browser.driver import FixtureBrowser

    if not EDGE_AVAILABLE:
        pytest.skip("installed Edge required")
    async with FixtureBrowser(
        tmp_path / "empty",
        VirtualClock(T0),
        fixture_html='<main data-testid="flight-results"><p>No observed offers</p></main>',
    ) as browser:
        result = await browser.search_flights(search())
    assert result.stop is BrowserStop.COMPLETED and result.offers == (), describe_read(
        result, browser
    )


def test_known_search_constraints_and_observation_time_are_not_floats() -> None:
    from pa.browser.flights import rank_offers

    value = offer(
        "duration", arrival_at=datetime(2026, 12, 20, 13, tzinfo=UTC) + timedelta(seconds=1)
    )
    assert rank_offers(search(), (value,)) == ()


def test_departure_date_is_resolved_in_the_named_airports_zone() -> None:
    from pa.browser.flights import rank_offers

    # BRU is already on 20 December while these stored instants are still 19 December UTC.
    value = offer(
        "local-midnight",
        departure_at=datetime(2026, 12, 19, 23, 30, tzinfo=UTC),
        arrival_at=datetime(2026, 12, 20, 2, 30, tzinfo=UTC),
    )
    assert rank_offers(search(), (value,)) == (value,)


@pytest.mark.anyio
async def test_unavailable_browser_reports_source_unavailable(tmp_path: Path) -> None:
    from pa.browser.driver import FixtureBrowser

    async with FixtureBrowser(
        tmp_path / "profile",
        VirtualClock(T0),
        executable_path=tmp_path / "absent",
    ) as browser:
        result = await browser.search_flights(search())
    assert result.stop is BrowserStop.SOURCE_UNAVAILABLE


@pytest.mark.anyio
async def test_forged_search_is_rejected_with_a_typed_failure_before_launch(tmp_path: Path) -> None:
    from pa.browser.driver import FixtureBrowser

    async with FixtureBrowser(tmp_path / "profile", VirtualClock(T0)) as browser:
        with pytest.raises(PaError) as failure:
            await browser.search_flights(search().model_copy(update={"passengers": 999}))
    assert failure.value.category is ErrorCategory.INVALID_INPUT


def _late_first_page(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    """The page is answered late, as a cold browser on a stalled runner would answer it."""
    original = FixtureBrowser._route

    async def late(self: FixtureBrowser, route: Route) -> None:
        await anyio.sleep(seconds)
        with suppress(PlaywrightError):  # the page may have given up and moved on by now
            await original(self, route)

    monkeypatch.setattr(FixtureBrowser, "_route", late)


@pytest.mark.anyio
@pytest.mark.skipif(not EDGE_AVAILABLE, reason="installed Edge fixture browser unavailable")
async def test_a_read_page_is_judged_against_the_read_navigation_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read goto's bound is the module constant (so hosted CI can widen it), not a literal:
    the same 2.5 s answer passes under a 15 s bound and fails typed under a 1 s bound. The wide
    bound leaves room for a cold Edge on a loaded Windows runner (5 s was not enough there)."""
    from pa.browser import driver

    _late_first_page(monkeypatch, 2.5)
    monkeypatch.setattr(driver, "_READ_GOTO_TIMEOUT_MS", 15000)
    async with FixtureBrowser(tmp_path / "ok", VirtualClock(T0)) as browser:
        slow = await browser.search_flights(search())
    assert slow.stop is BrowserStop.COMPLETED, describe_read(slow)
    monkeypatch.setattr(driver, "_READ_GOTO_TIMEOUT_MS", 1000)
    async with FixtureBrowser(tmp_path / "short", VirtualClock(T0)) as browser:
        late = await browser.search_flights(search())
        await anyio.sleep(2)  # the late handler finishes before the browser closes
    assert late.stop is BrowserStop.SOURCE_UNAVAILABLE and late.explanation.endswith(
        "did not load."
    )
