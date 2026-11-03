"""The closed set of owner-fact keys, shared by the owner-facts pass and the chat `memory` tool
so a profile line has the same key on both paths (no duplicates)."""

from __future__ import annotations

from enum import StrEnum


class FactKey(StrEnum):
    """The closed set of keys. The same key replaces an older value, except the many-valued ones."""

    NAME = "name"
    AGE = "age"
    LANGUAGE = "language"
    STUDY = "study"
    HOME_CITY = "home_city"
    NATIONALITY = "nationality"
    PREFERENCE = "preference"
    OTHER = "other"


# The keys that may hold many lines. Every other key has one value: a new one replaces the old.
MANY_VALUED = (FactKey.PREFERENCE, FactKey.OTHER)


__all__ = ["MANY_VALUED", "FactKey"]
