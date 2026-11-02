"""Check observed offers against admitted typed constraints; missing coverage abstains."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from pa.browser.flights import rank_offers
from pa.core.models import (
    ContextSelection,
    FactQueryStatus,
    FlightOption,
    FlightSearch,
    Money,
    TimeWindow,
)

RESEARCH_PREDICATES = (
    "calendar.available",
    "calendar.meeting",
    "calendar.busy",
    "calendar.appointment",
    "preference.travel.max_price",
    "preference.travel.max_stops",
)


@dataclass(frozen=True, slots=True)
class CalendarCheck:
    """The owner's busy time over the travel days, as the calendar projection answered it.

    `busy` holds the merged busy and tentative spans (no title, no text). `complete` is true only
    when a calendar is connected and the projection says nothing was left out (no paused
    connection, pending update or unexpanded series): only then does "no clash" mean "free"."""

    busy: tuple[tuple[datetime, datetime], ...]
    complete: bool


def evaluate_offers(
    selection: ContextSelection,
    request: FlightSearch,
    offers: tuple[FlightOption, ...],
    calendar: CalendarCheck | None = None,
) -> tuple[tuple[FlightOption, ...], bool, tuple[str, ...]]:
    """Rank the observed offers and drop what the owner's constraints rule out, in code.

    Returns the offers that remain, whether the calendar was checked well enough to call them
    free (`calendar_proven`), and what is still unknown. The calendar comes from `calendar` (the
    projection of the owner's real calendar) or from `calendar.available` facts."""
    ranked = rank_offers(request, offers)
    free: list[TimeWindow] = []
    busy: list[TimeWindow] = []
    unknown: list[str] = []
    for slot in selection.facts:
        if slot.predicate not in RESEARCH_PREDICATES:
            continue
        if slot.status is not FactQueryStatus.SUPPORTED or slot.truncated:
            unknown.append(slot.predicate)
            continue
        for assertion in slot.assertions:
            value = assertion.value
            if slot.predicate.startswith("calendar."):
                if (
                    not isinstance(value, TimeWindow)
                    or value.uncertain
                    or value.start is None
                    or value.end is None
                ):
                    unknown.append(slot.predicate)
                elif slot.predicate == "calendar.available":
                    free.append(value)
                else:
                    busy.append(value)
            elif slot.predicate == "preference.travel.max_price":
                if (
                    not isinstance(value, Money)
                    or value.currency != request.currency
                    or value.direction is not None
                ):
                    unknown.append(slot.predicate)
                else:
                    ranked = tuple(o for o in ranked if o.price.amount_minor <= value.amount_minor)
            elif slot.predicate == "preference.travel.max_stops":
                # FactValue stores this preference as canonical owner text, not arbitrary prose.
                if not isinstance(value, str) or value not in ("0", "1", "2", "3"):
                    unknown.append(slot.predicate)
                else:
                    ranked = tuple(o for o in ranked if o.stops <= int(value))
    ranked = tuple(
        o
        for o in ranked
        if not any(
            w.start is not None
            and w.end is not None
            and o.departure_at < w.end
            and w.start < o.arrival_at
            for w in busy
        )
    )
    if calendar is not None:
        ranked = tuple(
            o
            for o in ranked
            if not any(
                o.departure_at < end and start < o.arrival_at for start, end in calendar.busy
            )
        )
    if free:
        ranked = tuple(
            o
            for o in ranked
            if any(
                w.start is not None
                and w.end is not None
                and w.start <= o.departure_at
                and o.arrival_at <= w.end
                for w in free
            )
        )
    elif calendar is None or not calendar.complete:
        unknown.append("current calendar availability")
    proven = (bool(free) or (calendar is not None and calendar.complete)) and not unknown
    return ranked, proven, tuple(dict.fromkeys(unknown))
