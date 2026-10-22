"""Typed failure categories (plan section 6). Contract v1, pending Andrei's review.

A failure is always one of these categories, never an empty successful result, so callers
and the owner can tell "nothing to do" from "could not check".
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class ErrorCategory(StrEnum):
    INVALID_INPUT = "invalid_input"
    AMBIGUOUS = "ambiguous"
    STALE_REVISION = "stale_revision"
    PERMISSION_DENIED = "permission_denied"
    APPROVAL_EXPIRED = "approval_expired"
    SOURCE_UNAVAILABLE = "source_unavailable"
    RATE_LIMITED = "rate_limited"
    BUDGET_EXHAUSTED = "budget_exhausted"
    KNOWN_NOT_SENT = "known_not_sent"
    UNKNOWN_AFTER_DISPATCH = "unknown_after_dispatch"
    VERIFIER_FAILED = "verifier_failed"


# Read paths may back off and try again on these. Effects never retry from this set: only the
# action gateway may repeat a known_not_sent attempt, and unknown_after_dispatch never repeats
# until it is reconciled.
READ_RETRYABLE = frozenset({ErrorCategory.SOURCE_UNAVAILABLE, ErrorCategory.RATE_LIMITED})


class Failure(BaseModel):
    """A persisted failure: category plus a short message that holds no source content."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category: ErrorCategory
    message: str = Field(min_length=1, max_length=500)

    @property
    def read_retryable(self) -> bool:
        return self.category in READ_RETRYABLE


class PaError(Exception):
    """Raised for a typed failure; `failure` is what gets persisted or reported."""

    def __init__(self, category: ErrorCategory, message: str) -> None:
        super().__init__(f"{category.value}: {message}")
        self.failure = Failure(category=category, message=message)

    @property
    def category(self) -> ErrorCategory:
        return self.failure.category
