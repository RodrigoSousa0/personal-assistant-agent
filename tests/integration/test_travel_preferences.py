"""D6.8 finding 5: a typed writer for the owner's travel preferences, with owner authority.

The writer is a service (the chat agent's memory tool will call the same one). It validates in
code: the departure airport must be one the research can start from, a price is integer minor
units with a currency, stops are 0 to 3. Each value is a fact about a travel-preferences entity
whose support is the owner's own command text. A value is read back only while it is still owner
authority with retained support. Synthetic data only.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, OwnerId
from pa.core.models import (
    Connection,
    ConnectionState,
    Money,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store
from pa.memory.travel_preferences import TravelPreferences, TravelPrefs, read_preferences

OWNER = OwnerId("owner_prefs")
CONTROL = ConnectionId("conn_owner_control")
NOW = datetime(2026, 10, 28, 9, tzinfo=UTC)


def owner_ctx() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with open_store(tmp_path / "prefs.db") as opened:
        opened.connections.register_connection(
            owner_ctx(),
            Connection(
                owner_id=OWNER,
                connection_id=CONTROL,
                provider="telegram",
                provider_principal="bot",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            NOW,
        )
        yield opened


def writer(store: Store, clock: VirtualClock | None = None) -> TravelPreferences:
    return TravelPreferences(
        store, clock or VirtualClock(NOW), control_connection_id=CONTROL, control_chat_id="chat_1"
    )


def test_nothing_is_set_until_the_owner_sets_it(store: Store) -> None:
    assert read_preferences(store, owner_ctx()) == TravelPrefs()


def test_the_departure_airport_is_written_and_read_from_any_connection(store: Store) -> None:
    writer(store).set_departure_airport(owner_ctx(), "BRU")
    prefs = read_preferences(store, owner_ctx())
    assert prefs.departure_airport == "BRU"


def test_a_place_name_is_looked_up_in_the_closed_table(store: Store) -> None:
    writer(store).set_departure_airport(owner_ctx(), "Brussels Airport")
    assert read_preferences(store, owner_ctx()).departure_airport == "BRU"


@pytest.mark.parametrize("value", ["MAD", "Atlantis", "", "BRU LIS", "DROP TABLE"])
def test_an_airport_the_research_cannot_start_from_is_refused_when_it_is_set(
    store: Store, value: str
) -> None:
    with pytest.raises(PaError) as refused:
        writer(store).set_departure_airport(owner_ctx(), value)
    assert refused.value.category is ErrorCategory.INVALID_INPUT
    assert read_preferences(store, owner_ctx()).departure_airport is None


def test_a_price_is_integer_minor_units_with_a_currency(store: Store) -> None:
    writer(store).set_max_price(owner_ctx(), 25000, "EUR")
    assert read_preferences(store, owner_ctx()).max_price == Money(
        amount_minor=25000, currency="EUR"
    )
    for amount, currency in ((0, "EUR"), (-5, "EUR"), (100, "XXX"), (100, "")):
        with pytest.raises(PaError):
            writer(store).set_max_price(owner_ctx(), amount, currency)


def test_stops_are_zero_to_three(store: Store) -> None:
    writer(store).set_max_stops(owner_ctx(), 1)
    assert read_preferences(store, owner_ctx()).max_stops == 1
    for stops in (-1, 4, 10):
        with pytest.raises(PaError):
            writer(store).set_max_stops(owner_ctx(), stops)


def test_a_later_value_replaces_the_earlier_one(store: Store) -> None:
    prefs = writer(store)
    prefs.set_departure_airport(owner_ctx(), "BRU")
    prefs.set_departure_airport(owner_ctx(), "LIS")
    assert read_preferences(store, owner_ctx()).departure_airport == "LIS"
    prefs.set_departure_airport(owner_ctx(), "BRU")  # and back again: not a conflict
    assert read_preferences(store, owner_ctx()).departure_airport == "BRU"


def test_writing_the_same_value_twice_is_harmless(store: Store) -> None:
    prefs = writer(store)
    first = prefs.set_departure_airport(owner_ctx(), "BRU")
    second = prefs.set_departure_airport(owner_ctx(), "BRU")
    assert read_preferences(store, owner_ctx()).departure_airport == "BRU"
    assert first.fact_id == second.fact_id or second.revision > first.revision


@pytest.mark.parametrize("channel", [TrustedChannel.WORKER, TrustedChannel.FIXTURE])
def test_only_an_owner_channel_writes_a_preference(store: Store, channel: TrustedChannel) -> None:
    other = issue_trusted_context(OWNER, channel, RuntimeMode.PERSONAL)
    with pytest.raises(PaError) as refused:
        writer(store).set_departure_airport(other, "BRU")
    assert refused.value.category is ErrorCategory.PERMISSION_DENIED
    assert read_preferences(store, owner_ctx()).departure_airport is None


def test_another_owners_preference_is_not_read(store: Store) -> None:
    writer(store).set_departure_airport(owner_ctx(), "BRU")
    stranger = issue_trusted_context(
        OwnerId("owner_other"), TrustedChannel.CLI, RuntimeMode.FIXTURE
    )
    assert read_preferences(store, stranger) == TravelPrefs()


def test_erasing_the_support_removes_the_value(store: Store) -> None:
    writer(store).set_departure_airport(owner_ctx(), "BRU")
    with store.db.reader() as conn:
        (event_id,) = conn.execute(
            "SELECT event_id FROM source_events WHERE provider_id LIKE 'owner_command:%'"
        ).fetchone()
    erase_event_body(store, owner_ctx(), event_id)
    assert read_preferences(store, owner_ctx()).departure_airport is None


def test_only_owner_authority_counts_as_a_preference(store: Store) -> None:
    """A candidate fact on the same subject and predicate (what a source-driven path could write)
    is never read as the owner's preference."""
    from pa.core.models import (
        EvidenceRef,
        FactAuthority,
        FactDelta,
        FactOperation,
        TimeWindow,
    )
    from pa.db.codec import from_text
    from pa.memory.facts import FactService

    prefs = writer(store)
    prefs.set_max_stops(owner_ctx(), 1)  # makes the subject and the support event
    subject = prefs.subject_id(owner_ctx())
    assert subject is not None
    with store.db.reader() as conn:
        event = conn.execute(
            "SELECT event_id, revision, provider_id, observed_at FROM source_events"
        ).fetchone()
    ref = EvidenceRef(
        source_event_id=event["event_id"],
        revision=event["revision"],
        provider_id=event["provider_id"],
        span_start=0,
        span_end=3,
        observed_at=from_text(event["observed_at"]),
    )
    FactService(store, VirtualClock(NOW)).apply(
        owner_ctx(),
        FactDelta(
            mutation_key="forged-candidate",
            subject_id=subject,
            predicate="preference.travel.max_price",
            operation=FactOperation.ASSERT,
            value=Money(amount_minor=1, currency="EUR"),
            effective=TimeWindow(start=NOW, uncertain=False),
            observed_at=ref.observed_at,
            evidence=(ref,),
            authority=FactAuthority.CANDIDATE,
            expected_revision=0,
        ),
    )
    assert read_preferences(store, owner_ctx()).max_price is None
    assert read_preferences(store, owner_ctx()).max_stops == 1
