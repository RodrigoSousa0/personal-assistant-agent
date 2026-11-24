"""DR1a (deep review F5): who wrote what a link command rests on.

`owner_authored` is set from the transport's `is_owner` flag of the quoted messages and from
nothing else: at least one quoted message and every one of them the owner's. Synthetic data.
"""

from __future__ import annotations

import pytest
from test_triage_context import NOW, context, extraction, message

from pa.core.models import Commitment, EventKind, ObligationLinkCommand
from pa.ingest.triage import derive_command
from pa.memory.travel_slots import TravelCommand


def derived(*new, **overrides: object) -> ObligationLinkCommand:
    answer = extraction(Commitment.CANCELLED).model_copy(update=overrides)
    command, _ = derive_command(context(tuple(new)), answer, NOW)
    assert command is not None
    return command


def test_a_contacts_cancel_with_an_owner_ok_in_the_window_is_not_owner_authored() -> None:
    contact = message("O Natal foi cancelado.", n=1)
    owner = message("ok", owner=True, n=2)
    command = derived(contact, owner, when_quote="Natal")
    assert command.owner_authored is False


def test_an_owner_only_quote_is_owner_authored() -> None:
    command = derived(message("Afinal no Natal já não vou.", owner=True), when_quote="no Natal")
    assert command.owner_authored is True


def test_a_cancel_with_no_quote_is_not_owner_authored() -> None:
    command = derived(message("Afinal já não vou.", owner=True), when_quote=None)
    assert command.owner_authored is False


def test_a_quote_spread_over_an_owner_and_a_contact_message_is_not_owner_authored() -> None:
    owner = message("Natal em Lisboa", owner=True, n=1)
    contact = message("Madrid fica para a Páscoa", n=2)
    command = derived(owner, contact, when_quote="Natal", destination_quote="Madrid")
    assert command.owner_authored is False


def test_a_contacts_quote_in_a_window_the_owner_also_wrote_in_is_not_owner_authored() -> None:
    owner = message("Madrid", owner=True, n=1)
    contact = message("Natal cancelado", n=2)
    command = derived(owner, contact, when_quote="Natal")
    assert command.owner_authored is False


def test_the_flag_survives_the_travel_command_built_from_the_dump() -> None:
    answer = extraction(Commitment.TENTATIVE).model_copy(
        update={"when_quote": "Natal", "destination_quote": "Lisboa"}
    )
    new = message("Natal em Lisboa", owner=True)
    command, _ = derive_command(context((new,)), answer, NOW)
    assert isinstance(command, TravelCommand)
    assert command.owner_authored is True


def test_the_model_quoting_only_the_owners_word_does_not_make_a_contacts_cancel_the_owners() -> (
    None
):
    """The model chooses the quote. Here a contact wrote the cancellation and the model quoted
    the one word that is only in the owner's message: the window still has a contact's message,
    so the cancel is not owner-authored and never falls through to the one open candidate."""
    from test_obligation_rules import command as rules_command
    from test_obligation_rules import obligation

    from pa.obligations.service import Action, Decision, decide

    owner = message("Natal", owner=True, n=1)
    contact = message("it's cancelled", n=2)
    cancel = derived(owner, contact, when_quote="Natal")
    assert cancel.owner_authored is False

    open_trip = obligation(rules_command(when="páscoa"))
    assert decide(cancel, None, (open_trip,)) == Decision(Action.NO_MATCH, None)


def test_a_window_of_only_owner_messages_with_an_owner_quoted_cancel_is_owner_authored() -> None:
    first = message("Natal em Lisboa", owner=True, n=1)
    second = message("Afinal no Natal já não vou", owner=True, n=2)
    assert derived(first, second, when_quote="no Natal").owner_authored is True


def test_a_mixed_window_where_every_quote_is_the_owners_is_not_owner_authored() -> None:
    owner = message("Afinal no Natal já não vou", owner=True, n=1)
    contact = message("ok, vemos", n=2)
    assert derived(owner, contact, when_quote="no Natal").owner_authored is False


def carried(
    text: str, *, n: int = 1, forwarded: bool = False, email: bool = False, kind: str | None = None
):
    """An owner-side message with the transport flags a test needs set on its event."""
    from pa.core.models import EventKind
    from pa.ingest.triage import TriageMessage

    made = message(text, owner=True, n=n)
    update: dict[str, object] = {"forwarded": forwarded}
    if email:
        update["event_kind"] = EventKind.EMAIL
    if kind is not None:
        update["event_kind"] = EventKind(kind)
    return TriageMessage(made.event.model_copy(update=update), text, True)


@pytest.mark.parametrize("kind", [k.value for k in EventKind])
def test_only_chat_lines_the_owner_typed_can_be_owner_authored(kind: str) -> None:
    """An allowlist, not a denylist: every kind other than a typed or edited chat line (a mail
    body, a calendar change, any kind added later) is not the owner's own wording."""
    line = carried("Afinal no Natal já não vou", kind=kind)
    expected = kind in {EventKind.MESSAGE.value, EventKind.EDIT.value}
    assert derived(line, when_quote="no Natal").owner_authored is expected


def test_a_forwarded_cancel_is_not_the_owners_wording_and_never_cancels_the_candidate() -> None:
    """Security M1: the owner carried the words, a stranger wrote them."""
    from test_obligation_rules import command as rules_command
    from test_obligation_rules import obligation

    from pa.obligations.service import Action, Decision, decide

    forwarded = carried("flight cancelled", forwarded=True)
    cancel = derived(forwarded, when_quote="flight cancelled")
    assert cancel.owner_authored is False
    trip = obligation(rules_command(when="páscoa"))
    assert decide(cancel, None, (trip,)) == Decision(Action.NO_MATCH, None)


def test_a_forwarded_message_elsewhere_in_the_window_also_blocks_authorship() -> None:
    own = carried("Afinal no Natal já não vou", n=1)
    forwarded = carried("flight cancelled", n=2, forwarded=True)
    assert derived(own, forwarded, when_quote="no Natal").owner_authored is False


def test_a_sent_email_whose_body_quotes_a_contacts_cancel_is_not_owner_authored() -> None:
    """Security M1: a mail body cannot be split into the owner's words and the quoted text."""
    from test_obligation_rules import command as rules_command
    from test_obligation_rules import obligation

    from pa.obligations.service import Action, Decision, decide

    mail = carried("ok - the trip is cancelled", email=True)
    cancel = derived(mail, when_quote="the trip is cancelled")
    assert cancel.owner_authored is False
    trip = obligation(rules_command(when="páscoa"))
    assert decide(cancel, None, (trip,)) == Decision(Action.NO_MATCH, None)
