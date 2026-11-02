"""D6.8 finding 2: triage's verified destination and origin quotes become typed airport slots.

The quote is checked word for word against the window (as every quote is), then looked up whole in
the closed place table, in code. Nothing a model wrote reaches a slot except through both checks.
Synthetic data only.
"""

from __future__ import annotations

import pytest
from test_triage_context import NOW, context, extraction, message

from pa.core.models import Commitment, ObligationKind
from pa.ingest.triage import derive_command
from pa.memory.places import airport_for
from pa.memory.travel_slots import DESTINATION_PREDICATE, ORIGIN_PREDICATE, slots_of


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("Lisboa", "LIS"),
        ("  LISBON ", "LIS"),
        ("Lisbon.", "LIS"),
        ("Brussels Airport", "BRU"),
        ("BRU", "BRU"),
        ("São Paulo", None),  # not in the table: no code, so no search
        ("xyz", None),  # a three-letter word is not a code unless the table knows it
        ("Lisbon and Porto", None),  # two places are not one place
        ("o voo para Lisboa", None),  # a sentence is never searched for a place name
        ("", None),
    ],
)
def test_the_place_table_is_closed_and_compares_the_whole_text(text: str, code: str | None) -> None:
    assert airport_for(text) == code


def test_a_verified_destination_quote_becomes_a_typed_slot_with_its_own_evidence() -> None:
    earlier = message("Vens cá a casa no Natal? Eu fico em Lisboa.", n=2)
    new = message("Sim, vejo voos amanhã.", owner=True)
    answer = extraction().model_copy(update={"destination_quote": "Lisboa"})
    command, notes = derive_command(context((new,), (earlier,)), answer, NOW)
    assert command is not None and not notes
    (slot,) = slots_of(command)
    assert (slot.predicate, slot.code) == (DESTINATION_PREDICATE, "LIS")
    # The slot cites the exact span the model quoted, not the whole message.
    assert slot.evidence.source_event_id == earlier.event.event_id
    assert slot.evidence.quote(earlier.body) == "Lisboa"
    assert slot.evidence in command.evidence


def test_destination_and_origin_are_two_slots() -> None:
    new = message("Saio de Brussels Airport para Lisboa no Natal.", owner=True)
    answer = extraction().model_copy(
        update={"destination_quote": "Lisboa", "origin_airport_quote": "Brussels Airport"}
    )
    command, _ = derive_command(context((new,)), answer, NOW)
    assert command is not None
    assert {(s.predicate, s.code) for s in slots_of(command)} == {
        (DESTINATION_PREDICATE, "LIS"),
        (ORIGIN_PREDICATE, "BRU"),
    }


def test_a_place_outside_the_table_gives_no_slot_but_keeps_the_obligation() -> None:
    new = message("Vou para Atlantis no Natal.", owner=True)
    answer = extraction().model_copy(update={"destination_quote": "Atlantis"})
    command, notes = derive_command(context((new,)), answer, NOW)
    assert command is not None and slots_of(command) == () and not notes


def test_a_quote_the_window_does_not_contain_gives_no_slot() -> None:
    """A model that invents a place (no message holds the quote) is dropped, as any quote is."""
    new = message("Vou no Natal.", owner=True)
    answer = extraction().model_copy(update={"destination_quote": "Lisboa"})
    command, notes = derive_command(context((new,)), answer, NOW)
    assert command is not None and slots_of(command) == ()
    assert notes == ("destination_quote",)


def test_only_a_travel_obligation_gets_slots() -> None:
    new = message("Entrego o relatório em Lisboa até sexta.", owner=True)
    answer = extraction().model_copy(
        update={"kind": ObligationKind.DEADLINE, "destination_quote": "Lisboa"}
    )
    command, _ = derive_command(context((new,)), answer, NOW)
    assert command is not None and slots_of(command) == ()


def test_a_cancellation_publishes_no_slots() -> None:
    new = message("Já não vou a Lisboa no Natal.", owner=True)
    answer = extraction(Commitment.CANCELLED).model_copy(update={"destination_quote": "Lisboa"})
    command, _ = derive_command(context((new,)), answer, NOW)
    assert command is not None and slots_of(command) == ()


def test_a_command_without_slots_is_the_plain_core_command() -> None:
    """No slot, no subclass: everything that does not travel is exactly what it was."""
    from pa.core.models import ObligationLinkCommand

    command, _ = derive_command(context((message("Sim", owner=True),)), extraction(), NOW)
    assert command is not None and type(command) is ObligationLinkCommand
