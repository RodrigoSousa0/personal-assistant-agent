from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from pa.core.models import FlightOption, FlightSearch, Money, SpecialistDraft, SpecialistHandoff


def test_flight_search_does_not_invent_missing_route_or_dates() -> None:
    search = FlightSearch(currency="EUR")
    assert search.departure_airport is None and search.outbound_date is None
    with pytest.raises(ValidationError):
        FlightSearch(departure_airport="https://arbitrary.example")
    with pytest.raises(ValidationError):
        FlightSearch(outbound_date=date(2026, 12, 24), return_date=date(2026, 12, 20))


def test_specialist_search_constraints_require_a_canonical_source_pin() -> None:
    fields = {
        "request_key": "search",
        "owner_id": "owner_fixture",
        "job_id": "job_fixture",
        "obligation_id": "obl_fixture",
        "obligation_revision": 1,
        "owner_epoch": 0,
        "domain": "research",
        "flight_search": {"currency": "EUR"},
        "context": {
            "condition": "C0",
            "connection_ids": ["conn_fixture"],
            "trigger_event_ids": ["evt_fixture"],
            "cutoff": "2026-10-24T09:00:00Z",
            "valid_at": "2026-10-24T09:00:00Z",
        },
    }
    with pytest.raises(ValidationError):
        SpecialistHandoff.model_validate(fields)
    fields["flight_search_event_id"] = "evt_fixture"
    assert SpecialistHandoff.model_validate(fields).flight_search == FlightSearch(currency="EUR")


def test_observed_offer_and_model_draft_cannot_create_effect_authority() -> None:
    with pytest.raises(ValidationError):
        SpecialistDraft.model_validate(
            {"next_step": "Prepare", "source_event_ids": (), "approved": True}
        )
    with pytest.raises(ValidationError):
        FlightOption(
            offer_id="synthetic",
            provider="fixture",
            page_url="https://flights.fixture.invalid/",
            observed_at=datetime(2026, 10, 24, tzinfo=UTC),
            departure_airport="BRU",
            arrival_airport="OPO",
            departure_at=datetime(2026, 12, 24, 10, tzinfo=UTC),
            arrival_at=datetime(2026, 12, 24, 9, tzinfo=UTC),
            price=Money(amount_minor=12000, currency="EUR"),
            stops=0,
            duration_minutes=60,
            fare_conditions="unknown",
            baggage="unknown",
        )
