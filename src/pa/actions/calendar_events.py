"""The typed `calendar_create_event` payload: built, checked and read back by code only (D4.15).

A model chooses to add an event and fills text slots; it never supplies an event ID, a calendar,
an attendee or a URL. This module is the one place that turns those slots plus trusted values into
the arguments the owner approves, and the one place that re-reads them for the preview, the
adapters and the receipt check, so the owner consents to exactly what is sent.

The event ID (`event_key`) is derived from the effect's identity. Google accepts a client-supplied
`id` (base32hex lowercase, 5 to 1024 characters) and answers a second insert of the same ID with
HTTP 409, so a create is idempotent: a lost answer or a replay can never produce a second event.
"""

from __future__ import annotations

import base64
import hashlib
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta

from pa.actions.policy import POLICY_REVISION, spec_for
from pa.core.clock import ensure_utc
from pa.core.ids import OwnerId
from pa.core.models import ActionPayload, CapabilityId
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text

MIN_DURATION = timedelta(minutes=5)
MAX_DURATION = timedelta(hours=12)
# Untrusted dates are range-checked before any arithmetic (lessons: D3.15, D4.10).
EARLIEST_YEAR = 1970
LATEST_YEAR = 2200
MAX_TITLE_CHARS = 120
_EVENT_KEY = re.compile(r"[a-v0-9]{5,1024}")
# What may stand in a URL path as an event ID. Google's own IDs use this alphabet; a dot is
# left out on purpose, because `.` and `..` are path segments that an HTTP client resolves.
_EVENT_ID = re.compile(r"[A-Za-z0-9_-]{1,1024}")
# Joiners that emoji sequences and some scripts need. Every other format character goes.
_KEPT_FORMAT = frozenset({"\u200c", "\u200d"})
_KEY_DOMAIN = b"pa-calendar-event-id-v1"


def clean_title(text: str) -> str:
    """One line of printable text: control and format characters (newlines, bidi overrides,
    zero-width marks) become spaces, runs of space collapse, and the result is clipped.

    Raises `invalid_input` when nothing is left, since an untitled event is not a request."""
    spaced = "".join(
        " "
        if (unicodedata.category(c) in {"Cc", "Cf", "Zl", "Zp", "Cs", "Co", "Cn"})
        and c not in _KEPT_FORMAT
        else c
        for c in text
    )
    one_line = " ".join(spaced.split())
    if len(one_line) > MAX_TITLE_CHARS:
        one_line = one_line[: MAX_TITLE_CHARS - 1].rstrip() + "…"
    if not one_line.strip("".join(_KEPT_FORMAT) + " "):
        raise PaError(ErrorCategory.INVALID_INPUT, "the event needs a title")
    return one_line


def event_key_for(owner_id: str, calendar_id: str, intent_key: str) -> str:
    """The provider event ID of one intended create: 52 characters of base32hex, lowercase.

    Derived from the effect's identity (owner, calendar, intent), so the same intent always
    names the same event and a different intent never does."""
    # Each part is length-prefixed, so no choice of owner, calendar and intent can shift a
    # boundary and collide with another (a separator byte could be part of a value).
    digest = hashlib.sha256()
    for part in (_KEY_DOMAIN, owner_id.encode("utf-8"), calendar_id.encode("utf-8")):
        digest.update(len(part).to_bytes(8, "big") + part)
    tail = intent_key.encode("utf-8")
    digest.update(len(tail).to_bytes(8, "big") + tail)
    digest_bytes = digest.digest()
    return base64.b32hexencode(digest_bytes).decode("ascii").rstrip("=").lower()


def is_event_id(text: object) -> bool:
    """Whether `text` is safe to put in a Calendar API URL path as an event ID."""
    return isinstance(text, str) and _EVENT_ID.fullmatch(text) is not None


def is_event_key(text: object) -> bool:
    return isinstance(text, str) and _EVENT_KEY.fullmatch(text) is not None


def in_band(value: datetime) -> datetime:
    """`value` as aware UTC inside the sane band, or `invalid_input`; no arithmetic before this."""
    try:
        utc = ensure_utc(value)
    except (OverflowError, ValueError) as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, "the event time is out of range") from exc
    if not EARLIEST_YEAR <= utc.year <= LATEST_YEAR:
        raise PaError(ErrorCategory.INVALID_INPUT, "the event time is out of range")
    return utc


def check_window(start: datetime, end: datetime) -> tuple[datetime, datetime]:
    """The event window in UTC, or `invalid_input`: both times in the band, the end after the
    start, and a duration from five minutes to twelve hours."""
    first, last = in_band(start), in_band(end)
    if last <= first:
        raise PaError(ErrorCategory.INVALID_INPUT, "the event end is not after its start")
    length = last - first
    if length < MIN_DURATION or length > MAX_DURATION:
        raise PaError(
            ErrorCategory.INVALID_INPUT, "an event must last between 5 minutes and 12 hours"
        )
    return first, last


def calendar_create_payload(
    owner_id: OwnerId,
    *,
    calendar_id: str,
    intent_key: str,
    title: str,
    start: datetime,
    end: datetime,
) -> ActionPayload:
    """The payload for one create. `calendar_id` is trusted configuration and `intent_key` the
    domain occurrence (for a chat request: the message identity), both chosen by code. Times
    are truncated to the minute, so what the owner sees is what Google stores."""
    first, last = check_window(start, end)
    spec = spec_for(CapabilityId.CALENDAR_CREATE_EVENT)
    return ActionPayload(
        owner_id=owner_id,
        capability=CapabilityId.CALENDAR_CREATE_EVENT,
        capability_version=spec.capability_version,
        payload_schema_version=spec.payload_schema_version,
        target=calendar_id,
        arguments={
            "calendar_id": calendar_id,
            "event_key": event_key_for(owner_id, calendar_id, intent_key),
            "title": clean_title(title),
            "start": to_text(first.replace(second=0, microsecond=0)),
            "end": to_text(last.replace(second=0, microsecond=0)),
        },
        policy_revision=POLICY_REVISION,
    )


@dataclass(frozen=True, slots=True)
class CreateRequest:
    """A `calendar_create_event` payload after every check."""

    calendar_id: str
    event_key: str
    title: str
    start: datetime
    end: datetime


def _text(payload: ActionPayload, name: str) -> str:
    value = payload.arguments.get(name)
    if not isinstance(value, str) or not value:
        raise PaError(ErrorCategory.INVALID_INPUT, f"argument '{name}' must be non-empty text")
    return value


def _canonical_time(payload: ActionPayload, name: str) -> datetime:
    text = _text(payload, name)
    try:
        parsed = datetime.fromisoformat(text)
        utc = in_band(parsed)
    except ValueError as exc:
        raise PaError(
            ErrorCategory.INVALID_INPUT, f"argument '{name}' must be an aware timestamp"
        ) from exc
    # Only the canonical spelling is accepted: what is hashed, shown and sent is one string.
    if to_text(utc) != text or utc.second or utc.microsecond:
        raise PaError(ErrorCategory.INVALID_INPUT, f"argument '{name}' is not a canonical minute")
    return utc


def parse_create(payload: ActionPayload) -> CreateRequest:
    """Read and verify a create payload. Raises `invalid_input` for anything code would not
    have built: a wrong capability, a calendar that is not the target, a title that is not
    already one clean line, an event ID that is not base32hex, or a window outside the limits."""
    if payload.capability is not CapabilityId.CALENDAR_CREATE_EVENT:
        raise PaError(ErrorCategory.INVALID_INPUT, "not a calendar create payload")
    calendar_id = _text(payload, "calendar_id")
    if payload.target != calendar_id:
        raise PaError(ErrorCategory.INVALID_INPUT, "the target is not the payload's calendar")
    event_key = _text(payload, "event_key")
    if not is_event_key(event_key):
        raise PaError(ErrorCategory.INVALID_INPUT, "the event key is not a valid event id")
    title = _text(payload, "title")
    if clean_title(title) != title:
        raise PaError(ErrorCategory.INVALID_INPUT, "the event title is not one clean line")
    start = _canonical_time(payload, "start")
    end = _canonical_time(payload, "end")
    check_window(start, end)
    return CreateRequest(calendar_id, event_key, title, start, end)
