"""The closed table of places a flight search understands (D6.8).

A destination or an origin reaches a search in one way only: a quote that code verified word for
word in a message (triage) or that the owner typed (chat, onboarding) is looked up here and
becomes an airport code. The table is code-owned and closed: an unknown place gives no code and
so no search, and nothing a model or a page says adds a row. The lookup compares the whole quote
(folded: no accents, no case, no punctuation); it never searches a sentence for a place name,
because routing on words found inside free text is exactly what the project forbids.

`supported_departure` names the airports the research can start from: the ones whose time zone
the offer check knows (`pa.browser.flights`). A departure outside that set is refused when it is
configured, not found out when a search quietly returns nothing.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType

from pa.browser.flights import supported_departures
from pa.memory.stopwords import fold

__all__ = [
    "AIRPORT_NAMES",
    "airport_for",
    "is_airport_code",
    "supported_departure",
    "supported_departure_codes",
]

# Place names the owner may say, in the comparison form (`fold`, words joined by one space), to
# airport codes.
_NAMES: dict[str, str] = {
    "lisbon": "LIS",
    "lisboa": "LIS",
    "lisbon airport": "LIS",
    "aeroporto de lisboa": "LIS",
    "humberto delgado": "LIS",
    "porto": "OPO",
    "oporto": "OPO",
    "porto airport": "OPO",
    "aeroporto do porto": "OPO",
    "faro": "FAO",
    "funchal": "FNC",
    "madeira": "FNC",
    "brussels": "BRU",
    "brussel": "BRU",
    "bruxelles": "BRU",
    "bruxelas": "BRU",
    "brussels airport": "BRU",
    "brussels national": "BRU",
    "zaventem": "BRU",
    "paris": "CDG",
    "london": "LHR",
    "londres": "LHR",
    "madrid": "MAD",
    "barcelona": "BCN",
    "amsterdam": "AMS",
    "amesterdao": "AMS",
}
AIRPORT_NAMES: Mapping[str, str] = MappingProxyType(_NAMES)
_CODES = frozenset(_NAMES.values())
_NOT_WORD = re.compile(r"[^a-z0-9 ]+")


def _comparison_form(text: str) -> str:
    return " ".join(_NOT_WORD.sub(" ", fold(text)).split())


def airport_for(text: str) -> str | None:
    """The airport code of a place or airport the whole of `text` names, or None.

    `text` is a verified quote or something the owner typed. A three-letter code is accepted only
    when it is one of the table's own airports ("BRU"), so a stray word never becomes a code."""
    form = _comparison_form(text)
    if not form or len(form) > 60:
        return None
    named = _NAMES.get(form)
    if named is not None:
        return named
    code = form.upper()
    return code if re.fullmatch(r"[A-Z]{3}", code) and code in _CODES else None


def is_airport_code(code: str) -> bool:
    return code in _CODES


def supported_departure_codes() -> tuple[str, ...]:
    return tuple(sorted(supported_departures()))


def supported_departure(code: str) -> bool:
    """Whether a search can start from `code` (the research reads one-way offers from these)."""
    return code in supported_departures()
