"""D4.10 review P5/P6 and B1(c): the creation key a resolved quote gets, and a resolver fault."""

from __future__ import annotations

import pytest
from test_triage_context import NOW, context, extraction, message

import pa.ingest.triage as triage
from pa.core.models import ObligationLinkCommand
from pa.ingest.triage import TriageMessage, derive_command


def command_for(body: str, quote: str, *, revision: str = "1") -> ObligationLinkCommand:
    new = message(body, owner=True)
    event = new.event.model_copy(update={"revision": revision})
    new = TriageMessage(event=event, body=body, is_owner=True)
    answer = extraction().model_copy(update={"when_quote": quote})
    command, _ = derive_command(context((new,)), answer, NOW)
    assert command is not None
    return command


def test_an_edit_with_the_same_quote_and_anchor_has_the_same_key() -> None:
    first = command_for("Entrego até sexta.", "até sexta", revision="1")
    edited = command_for("Entrego até sexta, ok.", "até sexta", revision="2")
    assert first.creation_key == edited.creation_key
    assert first.when_key == edited.when_key


def test_a_pipe_in_a_quote_cannot_forge_the_day_part_of_a_key() -> None:
    plain = command_for("Entrego sexta.", "sexta")
    assert plain.when_key is not None
    day_part = plain.when_key.split("|", 1)[1]
    forged_quote = "Natal|" + day_part
    forged = command_for(forged_quote, forged_quote)
    assert forged.when_key is not None
    assert forged.when_key != forged_quote.casefold()  # the pipe in the quote is escaped
    # An unresolved quote has no separator at all: every pipe in its key is escaped.
    assert forged.when_key.count("|") == forged.when_key.count("\\|")


def test_a_resolver_fault_degrades_to_the_label_only_due(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("synthetic resolver fault")

    monkeypatch.setattr(triage, "resolve_time", boom)
    command = command_for("Entrego sexta.", "sexta")
    assert command.due.label == "sexta" and command.due.uncertain
    assert command.due.start_day is None and command.due.end is None
    assert command.when_key == "sexta"
