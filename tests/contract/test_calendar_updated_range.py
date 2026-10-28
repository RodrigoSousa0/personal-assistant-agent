"""D3.14b item 7 (PATCH-1, from the D3.15 review): an `updated` stamp outside the supported years
is unknown, and never an unhandled `OverflowError` that fails the whole page.

`0001-01-01T00:00:00+05:00` cannot be converted to UTC and `9999-12-31T23:59:59-05:00` overflows
the same way, so both used to raise from inside the validator. Synthetic data only.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from tests.contract.test_calendar_adapter import event, fetch

from pa.connectors.calendar import CalendarEvent
from pa.connectors.fake_calendar import FakeCalendarApi
from pa.core.models import AnchorProvenance, TemporalPrecision

TOO_EARLY = "0001-01-01T00:00:00+05:00"
TOO_LATE = "9999-12-31T23:59:59-05:00"
WIRE = {"id": "e1", "etag": "etag-1"}


@pytest.mark.parametrize(
    "stamp", [TOO_EARLY, TOO_LATE, "1969-12-31T23:59:59Z", "2201-01-01T00:00:00Z"]
)
def test_an_updated_stamp_outside_the_supported_years_is_unknown(stamp: str) -> None:
    assert CalendarEvent.model_validate({**WIRE, "updated": stamp}).updated is None


@pytest.mark.parametrize(
    ("stamp", "year"), [("1970-01-01T00:00:00Z", 1970), ("2200-12-31T00:00:00Z", 2200)]
)
def test_the_supported_year_bounds_themselves_are_kept(stamp: str, year: int) -> None:
    parsed = CalendarEvent.model_validate({**WIRE, "updated": stamp}).updated
    assert parsed is not None and parsed.year == year


def test_an_ordinary_stamp_keeps_its_instant_and_a_missing_one_stays_missing() -> None:
    kept = CalendarEvent.model_validate({**WIRE, "updated": "2026-10-27T10:00:00+01:00"}).updated
    assert kept is not None and kept.isoformat() == "2026-10-27T09:00:00+00:00"
    assert CalendarEvent.model_validate({**WIRE}).updated is None
    assert CalendarEvent.model_validate({**WIRE, "updated": None}).updated is None


@pytest.mark.parametrize("stamp", ["not a date", "2026-13-45T00:00:00Z", "2026-10-27T10:00:00"])
def test_a_malformed_stamp_is_still_a_validation_error_not_unknown(stamp: str) -> None:
    with pytest.raises(ValueError):
        CalendarEvent.model_validate({**WIRE, "updated": stamp})


def test_an_overflow_during_conversion_is_a_validation_error_never_a_raw_overflow() -> None:
    class Unconvertible(datetime):
        def astimezone(self, tz: object = None) -> datetime:  # type: ignore[override] # test double
            raise OverflowError("date value out of range")

    stamp = Unconvertible(2026, 10, 27, 10, tzinfo=UTC)

    with pytest.raises(ValueError, match="cannot be converted"):
        CalendarEvent.model_validate({**WIRE, "updated": stamp})


@pytest.mark.anyio
@pytest.mark.parametrize("stamp", [TOO_EARLY, TOO_LATE])
async def test_a_page_with_such_an_event_is_staged_with_an_unknown_anchor(stamp: str) -> None:
    api = FakeCalendarApi(page_size=10)
    api.put(event("odd", updated=stamp))
    api.put(event("fine"))

    page = await fetch(api)

    assert [s.event.provider_id for s in page.items] == ["odd", "fine"]  # the page was not failed
    odd = page.items[0].event
    assert odd.source_revision_at is None
    assert odd.anchor.precision is TemporalPrecision.UNKNOWN
    assert odd.anchor.provenance is AnchorProvenance.UNKNOWN
