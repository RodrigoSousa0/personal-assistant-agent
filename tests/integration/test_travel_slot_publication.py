"""D6.8 finding 2: a travel obligation from a chat keeps its destination as a typed slot.

The real path: stored messages, a closed window, a scripted triage answer, the real triage job,
`FactPublishingLinker` and the obligation service. The slot is read back with `read_slots`, which
answers per obligation: another trip's destination is never this trip's. Synthetic data only.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage

from pa.core.canonical import content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    Obligation,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.db.store import Store, open_store
from pa.db.windows import WindowRepository
from pa.ingest.publication import FactPublishingLinker, seed_fixture_owner
from pa.ingest.triage_job import process_triage_jobs
from pa.memory.travel_slots import (
    DESTINATION_PREDICATE,
    ORIGIN_PREDICATE,
    TravelSlots,
    read_slots,
)
from pa.obligations.service import ObligationService

OWNER = OwnerId("owner_slots")
HANDLE = "owner_handle"
SENT = datetime(2026, 10, 24, 17, 2, tzinfo=UTC)


def ctx() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with open_store(tmp_path / "slots.db") as opened:
        opened.connections.register_connection(
            ctx(),
            Connection(
                owner_id=OWNER,
                connection_id=ConnectionId("conn_a"),
                provider="fixture",
                provider_principal="synthetic",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            SENT,
        )
        yield opened


def add(store: Store, number: int, text: str, *, handle: str, chat: str = "chat_a") -> SourceEvent:
    at = SENT + timedelta(minutes=number)
    event = SourceEvent(
        event_id=EventId(f"event_slot_{chat}_{number}"),
        owner_id=OWNER,
        connection_id=ConnectionId("conn_a"),
        connection_generation=1,
        provider_id=f"message_slot_{chat}_{number}",
        revision="1",
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.MESSAGE,
        provider_principal="synthetic",
        resource_id=chat,
        author_handle=handle,
        observed_at=at,
        content_hash=content_hash(text),
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
            at=at,
            zone="Europe/Brussels",
        ),
    )
    store.events.record_source_event(ctx(), event, text)
    WindowRepository(store.db).admit_event(ctx(), event.event_id)
    return event


def close_windows(store: Store) -> None:
    WindowRepository(store.db).close_due_windows(ctx(), SENT + timedelta(hours=1))


def reply(**fields: Any) -> str:
    base: dict[str, Any] = {
        "kind": "travel",
        "commitment": "tentative",
        "owner_must_act": True,
        "when_quote": "Natal",
        "destination_quote": None,
        "origin_airport_quote": None,
        "title": "Christmas travel",
    }
    return json.dumps(base | fields)


async def triage(
    store: Store, *replies: str, slot_subject: Any = None, seed_owner: bool = True
) -> list[Obligation]:
    queue = list(replies)

    async def respond(messages: Any, info: Any) -> ModelResponse:
        text = queue.pop(0) if len(queue) > 1 else queue[0]
        return ModelResponse(
            parts=[TextPart(text)], usage=RequestUsage(input_tokens=300, output_tokens=60)
        )

    clock = VirtualClock(SENT + timedelta(hours=2))
    if seed_owner:
        seed_fixture_owner(store, clock, ctx(), ConnectionId("conn_a"), HANDLE)
    await process_triage_jobs(
        ctx(),
        store,
        FunctionModel(
            respond,
            model_name="synthetic-triage",
            profile={"supports_thinking": True, "supports_json_schema_output": True},
        ),
        FactPublishingLinker(store, clock, HANDLE, slot_subject=slot_subject),
        frozenset({HANDLE}),
        clock,
        "triage_worker",
        timedelta(minutes=5),
    )
    return list(ObligationService(store).list_obligations(ctx()))


@pytest.mark.anyio
async def test_a_chat_destination_becomes_a_slot_of_that_obligation(store: Store) -> None:
    add(store, 1, "Vens passar o Natal a Lisboa?", handle="contact_handle")
    add(store, 2, "Sim, saio de Brussels, vejo voos amanhã.", handle=HANDLE)
    close_windows(store)
    (obligation,) = await triage(
        store, reply(destination_quote="Lisboa", origin_airport_quote="Brussels")
    )
    assert read_slots(store, ctx(), obligation) == TravelSlots(destination="LIS", origin="BRU")
    # It is a candidate fact about the owner, with the quote as its support, nothing more.
    with store.db.reader() as conn:
        rows = conn.execute(
            "SELECT DISTINCT predicate, json_extract(payload_json, '$.authority')"
            " FROM fact_changes ORDER BY predicate"
        ).fetchall()
    assert [tuple(r) for r in rows] == [
        ("obligation.travel.destination", "candidate"),
        ("obligation.travel.origin", "candidate"),
        ("obligation.travel.when", "candidate"),
    ]


@pytest.mark.anyio
async def test_a_second_trip_does_not_take_over_the_first_trips_destination(store: Store) -> None:
    """Facts are one slot per subject and predicate; the slot of a trip is the fact that cites
    this trip's own span, so a later trip elsewhere changes nothing about the first."""
    add(store, 1, "Vens passar o Natal a Lisboa?", handle="contact_handle")
    add(store, 2, "Sim, vejo voos amanhã.", handle=HANDLE)
    add(store, 31, "E a Páscoa em Madrid?", handle="contact_handle", chat="chat_b")
    add(store, 32, "Sim, vou à Páscoa.", handle=HANDLE, chat="chat_b")
    close_windows(store)
    found = await triage(
        store,
        reply(destination_quote="Lisboa"),
        reply(destination_quote="Madrid", when_quote="Páscoa", title="Easter travel"),
    )
    by_title = {o.title: o for o in found}
    assert read_slots(store, ctx(), by_title["Christmas travel"]).destination == "LIS"
    assert read_slots(store, ctx(), by_title["Easter travel"]).destination == "MAD"


@pytest.mark.anyio
async def test_an_unknown_place_leaves_no_slot(store: Store) -> None:
    add(store, 1, "Vens passar o Natal a Atlantis?", handle="contact_handle")
    add(store, 2, "Sim, vejo voos amanhã.", handle=HANDLE)
    close_windows(store)
    (obligation,) = await triage(store, reply(destination_quote="Atlantis"))
    assert read_slots(store, ctx(), obligation) == TravelSlots()


@pytest.mark.anyio
async def test_a_slot_from_text_that_looks_like_instructions_is_not_published(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The date label has had this guard since D4.14b (the scanner's verdict is stood in for, as
    `test_scan_flags_use` does); the destination has it too, and the obligation still stands."""
    from pa.ingest import publication

    monkeypatch.setattr(publication, "label_overlaps_strong", lambda text, start, end: True)
    add(store, 1, "Vens passar o Natal a Lisboa?", handle="contact_handle")
    add(store, 2, "Sim, vejo voos amanhã.", handle=HANDLE)
    close_windows(store)
    (obligation,) = await triage(store, reply(destination_quote="Lisboa"))
    assert read_slots(store, ctx(), obligation).destination is None


@pytest.mark.anyio
async def test_erasing_the_message_removes_the_slot(store: Store) -> None:
    from pa.db.retention import erase_event_body

    first = add(store, 1, "Vens passar o Natal a Lisboa?", handle="contact_handle")
    add(store, 2, "Sim, vejo voos amanhã.", handle=HANDLE)
    close_windows(store)
    (obligation,) = await triage(store, reply(destination_quote="Lisboa"))
    assert read_slots(store, ctx(), obligation).destination == "LIS"
    erase_event_body(store, ctx(), first.event_id)
    assert read_slots(store, ctx(), obligation).destination is None


@pytest.mark.anyio
async def test_the_same_window_published_again_changes_nothing(store: Store) -> None:
    add(store, 1, "Vens passar o Natal a Lisboa?", handle="contact_handle")
    add(store, 2, "Sim, vejo voos amanhã.", handle=HANDLE)
    close_windows(store)
    (obligation,) = await triage(store, reply(destination_quote="Lisboa"))
    before = len(_facts(store))
    clock = VirtualClock(SENT + timedelta(hours=3))
    linker = FactPublishingLinker(store, clock, HANDLE)
    from pa.core.models import TriageExtraction
    from pa.ingest.triage import build_triage_context, derive_command

    window = WindowRepository(store.db).closed_window_ending_with(
        ctx(), EventId("event_slot_chat_a_2")
    )
    assert window is not None
    triage_ctx = build_triage_context(ctx(), store, window, {HANDLE})
    command, _ = derive_command(
        triage_ctx, TriageExtraction.model_validate_json(reply(destination_quote="Lisboa")), SENT
    )
    assert command is not None
    linker.create_or_link(ctx(), command)
    assert len(_facts(store)) == before
    assert read_slots(store, ctx(), obligation).destination == "LIS"


def _facts(store: Store) -> list[Any]:
    with store.db.reader() as conn:
        return conn.execute("SELECT fact_id FROM fact_changes").fetchall()


@pytest.mark.anyio
async def test_an_invitation_the_owner_has_not_answered_still_keeps_its_destination(
    store: Store,
) -> None:
    """No message of the owner's in this source, so no confirmed alias and no date fact; the trip
    still has its destination, attached to the owner's own entity (`/accept` then researches it)."""
    from pa.core.models import EntityKind
    from pa.memory.identity import IdentityService

    entity = IdentityService(store, VirtualClock(SENT)).create_entity(
        ctx(), "Owner", kind=EntityKind.PERSON
    )
    add(store, 1, "Vens passar o Natal a Lisboa?", handle="contact_handle")
    close_windows(store)
    invited = reply(destination_quote="Lisboa", commitment="invited")
    (obligation,) = await triage(
        store, invited, slot_subject=lambda _ctx: entity.entity_id, seed_owner=False
    )
    assert obligation.state.value == "proposed"
    assert read_slots(store, ctx(), obligation).destination == "LIS"
    with store.db.reader() as conn:
        subjects = {r[0] for r in conn.execute("SELECT subject_id FROM fact_changes")}
        predicates = {r[0] for r in conn.execute("SELECT predicate FROM fact_changes")}
    assert subjects == {entity.entity_id}
    assert predicates == {"obligation.travel.destination"}  # no alias, so no date fact


@pytest.mark.anyio
async def test_without_a_fallback_subject_an_unanswered_invitation_has_no_slot(
    store: Store,
) -> None:
    add(store, 1, "Vens passar o Natal a Lisboa?", handle="contact_handle")
    close_windows(store)
    (obligation,) = await triage(
        store, reply(destination_quote="Lisboa", commitment="invited"), seed_owner=False
    )
    assert read_slots(store, ctx(), obligation).destination is None


@pytest.mark.anyio
async def test_two_trips_in_one_message_each_keep_their_own_span(store: Store) -> None:
    """Both trips cite the same message, so the event alone cannot tell them apart: the slot is
    the fact that cites the obligation's own span."""
    from datetime import timedelta as td

    add(store, 1, "Natal em Lisboa e Páscoa em Madrid?", handle="contact_handle")
    add(store, 2, "Sim ao Natal.", handle=HANDLE)
    # A quiet gap closes the first window before the next messages arrive.
    WindowRepository(store.db).close_due_windows(ctx(), SENT + td(minutes=30))
    add(store, 40, "E sim à Páscoa também.", handle=HANDLE)
    close_windows(store)
    found = await triage(
        store,
        reply(destination_quote="Lisboa", when_quote="Natal", title="Christmas travel"),
        reply(destination_quote="Madrid", when_quote="Páscoa", title="Easter travel"),
    )
    by_title = {o.title: o for o in found}
    assert len(found) == 2
    assert read_slots(store, ctx(), by_title["Christmas travel"]).destination == "LIS"
    assert read_slots(store, ctx(), by_title["Easter travel"]).destination == "MAD"


def _later(store: Store) -> None:
    """Every message is a window of its own here; close the ones added so far."""
    WindowRepository(store.db).close_due_windows(ctx(), SENT + timedelta(hours=5))


@pytest.mark.anyio
async def test_a_third_party_window_that_links_cannot_redirect_an_owner_committed_trip(
    store: Store,
) -> None:
    """The reviewer's case. The owner committed to a Lisbon trip. Later a contact writes about
    Paris for the same occasion; the command is only proposed and links to the same obligation.
    It must not publish a slot, so the trip still goes to Lisbon and nothing new is researched."""
    add(store, 1, "Vens passar o Natal a Lisboa?", handle="contact_handle")
    add(store, 2, "Sim, vejo voos amanhã.", handle=HANDLE)
    add(store, 90, "Mudámos: o Natal é em Paris!", handle="contact_handle")
    _later(store)
    found = await triage(
        store,
        reply(destination_quote="Lisboa", commitment="invited"),  # the contact's invitation
        reply(destination_quote="Lisboa"),  # the owner's yes: the trip is active
        reply(destination_quote="Paris", commitment="invited"),  # a contact, later
    )
    (trip,) = found
    assert trip.state.value == "active"
    assert read_slots(store, ctx(), trip).destination == "LIS"
    with store.db.reader() as conn:
        values = {
            r[0]
            for r in conn.execute(
                "SELECT json_extract(payload_json, '$.value') FROM fact_changes"
                " WHERE predicate = 'obligation.travel.destination'"
            )
        }
    assert values == {"LIS"}  # no Paris fact exists at all


@pytest.mark.anyio
async def test_the_owners_own_later_word_may_move_the_trip(store: Store) -> None:
    """The other side of the rule: an ACTIVE command, from the owner's words, does publish."""
    add(store, 1, "Vens passar o Natal a Lisboa?", handle="contact_handle")
    add(store, 2, "Sim, vejo voos amanhã.", handle=HANDLE)
    add(store, 90, "Na verdade vou ao Natal em Madrid", handle=HANDLE)
    _later(store)
    found = await triage(
        store,
        reply(destination_quote="Lisboa", commitment="invited"),
        reply(destination_quote="Lisboa"),
        reply(destination_quote="Madrid"),
    )
    (trip,) = found
    assert read_slots(store, ctx(), trip).destination == "MAD"


@pytest.mark.anyio
async def test_a_superseded_destination_is_not_read_as_a_slot(store: Store) -> None:
    """A corrected or retracted fact stays in the log; flight preparation must not use it."""
    add(store, 1, "Vens passar o Natal a Lisboa?", handle="contact_handle")
    add(store, 2, "Sim, saio de Brussels, vejo voos amanhã.", handle=HANDLE)
    close_windows(store)
    (obligation,) = await triage(
        store, reply(destination_quote="Lisboa", origin_airport_quote="Brussels")
    )
    assert read_slots(store, ctx(), obligation).destination == "LIS"
    with store.db.reader() as conn:
        destinations = [
            r["fact_id"]
            for r in conn.execute(
                "SELECT fact_id FROM fact_changes WHERE predicate = ?", (DESTINATION_PREDICATE,)
            )
        ]
        (origin,) = [
            r["fact_id"]
            for r in conn.execute(
                "SELECT fact_id FROM fact_changes WHERE predicate = ?", (ORIGIN_PREDICATE,)
            )
        ]
    with store.writer.transaction() as conn:  # the origin fact stands in for the correction
        conn.executemany(
            "INSERT INTO fact_supersessions (owner_id, fact_id, target_fact_id) VALUES (?, ?, ?)",
            [(OWNER, origin, target) for target in destinations],
        )
    assert read_slots(store, ctx(), obligation) == TravelSlots(destination=None, origin="BRU")
