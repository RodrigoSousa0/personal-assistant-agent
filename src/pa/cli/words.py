"""The words of the session that sit beside model text, in the owner's language (AD-30 section 6).

A confirmation card's title and its two buttons, and the hint that a first answer is slow, are
written by code and shown next to what the model said, so they come from a catalogue in the
transport language (English or Portuguese, as Telegram's buttons) and never from the model. The
rest of the screens stay English (D11.7). The yes letter is not here: it is
`confirmations.yes_answers(language)`, the one table of closed-question answers.
"""

from __future__ import annotations

__all__ = ["button_words", "card_title", "slow_first_answer"]

_BUTTONS = {"en": ("Yes", "No"), "pt": ("Sim", "Não")}
_CARD_TITLE = {"en": "Confirm this change?", "pt": "Confirmar esta alteração?"}
_SLOW = {
    "en": "the first answer can take about 20 s",
    "pt": "a primeira resposta pode demorar cerca de 20 s",
}


def _tag(language: str | None) -> str:
    tag = (language or "en").lower().split("-")[0]
    return tag if tag in _BUTTONS else "en"


def button_words(language: str | None = None) -> tuple[str, str]:
    """(yes, no) for the transport language."""
    return _BUTTONS[_tag(language)]


def card_title(language: str | None = None) -> str:
    return _CARD_TITLE[_tag(language)]


def slow_first_answer(language: str | None = None) -> str:
    return _SLOW[_tag(language)]
