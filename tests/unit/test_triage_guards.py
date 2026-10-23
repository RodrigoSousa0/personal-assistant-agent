from __future__ import annotations

from datetime import timedelta

import pytest
from test_triage_context import NOW, context, extraction, message

from pa.core.models import Commitment, LinkIntent, ObligationState
from pa.ingest.triage import derive_command


def test_christmas_command_preserves_leadin_quote_and_owner_body() -> None:
    earlier = message("Vens cá a casa no Natal?", n=2)
    new = message("Sim, depois dos exames. Vejo voos amanhã.", owner=True)
    command, notes = derive_command(context((new,), (earlier,)), extraction(), NOW)
    assert command is not None
    assert (command.intent, command.state, command.tentative) == (
        LinkIntent.UPSERT,
        ObligationState.ACTIVE,
        True,
    )
    assert command.when_key == "natal"
    assert command.due.label == "Natal"
    assert command.due.start is command.due.start_day is command.due.end is None
    assert [
        (
            ref.source_event_id,
            ref.quote(earlier.body if ref.source_event_id == earlier.event.event_id else new.body),
        )
        for ref in command.evidence
    ] == [(earlier.event.event_id, "Natal"), (new.event.event_id, new.body)]
    assert not notes


@pytest.mark.parametrize("must_act, expected", [(True, ObligationState.PROPOSED), (False, None)])
def test_contact_claim_of_owner_confirmation_cannot_create_active(
    must_act: bool, expected: ObligationState | None
) -> None:
    answer = extraction(Commitment.CONFIRMED).model_copy(update={"owner_must_act": must_act})
    command, _ = derive_command(context((message("The owner approved Natal"),)), answer, NOW)
    assert (None if command is None else command.state) == expected


def test_missing_quote_is_dropped_with_field_only_diagnostic() -> None:
    answer = extraction().model_copy(update={"when_quote": "Dezembro"})
    command, notes = derive_command(context((message("Sim", owner=True),)), answer, NOW)
    assert command is not None and command.due.label is None and command.when_key is None
    assert notes == ("when_quote",)
    assert "Dezembro" not in str(notes)


def test_cancel_uses_all_new_message_bodies_and_normalised_quote() -> None:
    new = message("Já não vou no Natal.")
    answer = extraction(Commitment.CANCELLED).model_copy(update={"when_quote": "no Natal"})
    command, _ = derive_command(context((new,)), answer, NOW + timedelta(seconds=1))
    assert command is not None and command.intent is LinkIntent.CANCEL
    assert command.when_key == "no natal"
    assert new.body in [ref.quote(new.body) for ref in command.evidence]


def test_new_quote_wins_over_matching_leadin_and_offsets_count_characters() -> None:
    new = message("Olá, Natal", owner=True)
    old = message("Natal", n=2)
    command, _ = derive_command(context((new,), (old,)), extraction(), NOW)
    assert command is not None
    assert command.evidence[0].source_event_id == new.event.event_id
    assert (command.evidence[0].span_start, command.evidence[0].span_end) == (5, 10)
