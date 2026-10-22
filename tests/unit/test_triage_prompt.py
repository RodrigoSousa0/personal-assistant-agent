from __future__ import annotations

import pytest

from pa.ingest.triage_prompt import PROMPT_VERSION, message_line, render_user_prompt


def test_lead_in_comes_first_and_is_labelled_context() -> None:
    text = render_user_prompt(
        [message_line("contact", "19:02", "Vens cá a casa no Natal?")],
        [message_line("owner", "19:05", "Sim, depois dos exames. Vejo voos amanhã.")],
    )
    assert text.splitlines() == [
        "EARLIER messages (context only):",
        "  contact 19:02: Vens cá a casa no Natal?",
        "NEW messages:",
        "  owner 19:05: Sim, depois dos exames. Vejo voos amanhã.",
    ]
    assert PROMPT_VERSION == "triage-v1"


def test_no_lead_in_is_shown_as_none_and_new_messages_are_required() -> None:
    assert "  (none)" in render_user_prompt([], ["owner 19:05: ok"]).splitlines()
    with pytest.raises(ValueError):
        render_user_prompt(["owner 19:05: ok"], [])


def test_authors_are_only_owner_or_contact() -> None:
    with pytest.raises(ValueError):
        message_line("father", "19:02", "x")
