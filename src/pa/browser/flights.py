"""Validate and rank only observed outbound offers, without a market-wide claim."""

from __future__ import annotations

from zoneinfo import ZoneInfo

from pydantic import ValidationError

from pa.core.models import FlightOption, FlightSearch
from pa.core.results import ErrorCategory, PaError

# The fixture workflow supports only these named airport zones, never guessed offsets.
_DEPARTURE_ZONES = {"BRU": "Europe/Brussels", "LIS": "Europe/Lisbon"}


def supported_departures() -> frozenset[str]:
    """The airports a search can start from: the ones whose zone the day check knows."""
    return frozenset(_DEPARTURE_ZONES)


def rank_offers(
    request: FlightSearch, offers: tuple[FlightOption, ...]
) -> tuple[FlightOption, ...]:
    try:
        request = FlightSearch.model_validate(request.model_dump())
        offers = tuple(FlightOption.model_validate(o.model_dump()) for o in offers)
    except ValidationError as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, "invalid flight search or observation") from exc
    if len(offers) > 16:
        raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "too many observed flight options")
    if len({o.offer_id for o in offers}) != len(offers):
        raise PaError(ErrorCategory.INVALID_INPUT, "duplicate observed offer identity")
    if not request.departure_airport or not request.arrival_airport or not request.outbound_date:
        return ()
    if (
        request.return_date is not None
        or request.passengers != 1
        or request.departure_airport not in _DEPARTURE_ZONES
    ):
        return ()  # The current record cannot establish the return leg of a round trip.
    valid = tuple(
        o
        for o in offers
        if o.departure_airport == request.departure_airport
        and o.arrival_airport == request.arrival_airport
        and o.departure_at.astimezone(ZoneInfo(_DEPARTURE_ZONES[request.departure_airport])).date()
        == request.outbound_date
        and o.price.currency == request.currency
        and (request.max_minor is None or o.price.amount_minor <= request.max_minor)
        and o.stops <= request.max_stops
        and (o.arrival_at - o.departure_at).total_seconds() == o.duration_minutes * 60
    )
    return tuple(
        sorted(
            valid,
            key=lambda o: (
                o.price.amount_minor,
                o.stops,
                o.duration_minutes,
                o.departure_at,
                o.offer_id,
            ),
        )
    )
