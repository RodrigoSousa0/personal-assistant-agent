"""The language the transport says the owner writes in (D4.17a, AD-30 section 11.7).

Telegram sends the sender's `language_code` with every message. The chat agent answers in the
owner's language by itself; this value is only for the text that code writes when the model
cannot (a refused or failed turn). It is deliberately small and forgetful:

- kept in memory, keyed by the provider message ID, so nothing is stored and no migration is
  needed;
- bounded, oldest entries first out, so a long run cannot grow it;
- English after a restart, for an unknown message and for a code that is not a plain language
  tag, because the fallback catalog covers English and Portuguese and nothing else.

The value is a transport field, not owner text: it never reaches a prompt through here and it
is never used to route or to judge what the owner wrote.
"""

from __future__ import annotations

import locale
import threading
from collections import OrderedDict

DEFAULT_LANGUAGE = "en"
MAX_REMEMBERED = 256
_MAX_TAG_CHARS = 16


def primary_language(code: object) -> str | None:
    """The lower-case primary subtag of an IETF tag (`pt-BR` gives `pt`), or None.

    Structural only: two or three ASCII letters, optionally followed by `-` or `_` subtags of
    letters and digits, at most 16 characters in all. Anything else is not a language tag."""
    if not isinstance(code, str) or not 2 <= len(code) <= _MAX_TAG_CHARS or not code.isascii():
        return None
    head, *rest = code.replace("_", "-").split("-")
    if not 2 <= len(head) <= 3 or not head.isalpha():
        return None
    if any(not part or not part.isalnum() for part in rest):
        return None
    return head.lower()


def cli_language() -> str:
    """The language of this computer's locale for the terminal (`pt_PT.UTF-8` gives `pt`), or
    English when the locale is unset, `C` or not a language tag. The CLI has no sender whose
    language a transport reports, so the operating system's setting stands in for it."""
    try:
        name = locale.getlocale()[0]
    except (ValueError, TypeError):
        return DEFAULT_LANGUAGE
    return primary_language(name) or DEFAULT_LANGUAGE


class TransportLanguages:
    """Message ID to language, in memory. Safe to call from the poller and the ask step."""

    def __init__(self, max_entries: int = MAX_REMEMBERED) -> None:
        if max_entries < 1:
            raise ValueError("a language memory keeps at least one entry")
        self._max = max_entries
        self._lock = threading.Lock()
        self._seen: OrderedDict[str, str] = OrderedDict()

    def note(self, provider_message_id: str, language_code: object) -> None:
        """Remember the language of one message. A missing or unusable code is not remembered,
        so the lookup answers English for it."""
        language = primary_language(language_code)
        if language is None or not provider_message_id:
            return
        with self._lock:
            self._seen[provider_message_id] = language
            self._seen.move_to_end(provider_message_id)
            while len(self._seen) > self._max:
                self._seen.popitem(last=False)

    def lookup(self, provider_message_id: str) -> str:
        """The message's language, or `DEFAULT_LANGUAGE` when it is unknown, was forgotten or the
        process restarted."""
        with self._lock:
            return self._seen.get(provider_message_id, DEFAULT_LANGUAGE)
