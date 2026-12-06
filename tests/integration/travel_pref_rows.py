"""Seeds the price-limit and stop-limit preference facts a test needs.

Production no longer writes these two preferences (only the departure airport is set by the
owner), but the flight search still reads them, so tests build the rows with the same writer.
"""

from __future__ import annotations

from pa.core.models import Money, TrustedContext
from pa.memory.travel_preferences import (
    MAX_PRICE_PREDICATE,
    MAX_STOPS_PREDICATE,
    TravelPreferences,
)


def set_max_price(
    prefs: TravelPreferences, ctx: TrustedContext, amount_minor: int, currency: str
) -> None:
    prefs._write(
        ctx,
        MAX_PRICE_PREDICATE,
        Money(amount_minor=amount_minor, currency=currency),
        f"{amount_minor} {currency}",
    )


def set_max_stops(prefs: TravelPreferences, ctx: TrustedContext, stops: int) -> None:
    prefs._write(ctx, MAX_STOPS_PREDICATE, str(stops), str(stops))
