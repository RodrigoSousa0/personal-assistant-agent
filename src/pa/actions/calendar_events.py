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
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol

from pa.actions.policy import POLICY_REVISION, spec_for
from pa.core.canonical import payload_hash
from pa.core.clock import ensure_utc, to_owner_local
from pa.core.ids import OwnerId
from pa.core.models import ActionPayload, CapabilityId, EvidenceRef
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text

MIN_DURATION = timedelta(minutes=5)
MAX_DURATION = timedelta(hours=12)
# Untrusted dates are range-checked before any arithmetic (lessons: D3.15, D4.10).
EARLIEST_YEAR = 1970
LATEST_YEAR = 2200
MAX_TITLE_CHARS = 120
# The title a background schedule repair puts on a move: the repair snapshot has no event title.
BLOCK_TITLE = "Planned work block"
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


# --- delete ---------------------------------------------------------------------------------------

MAX_ETAG_CHARS = 128


def format_event_time(value: datetime) -> str:
    """`2026-11-07 15:00`: ISO date and 24-hour time in the owner's zone, the same in every
    language, so no zone name is written. On the one hour that happens twice when the clocks go
    back, the zone abbreviation is added (`02:30 CEST`), because the wall time alone names two
    instants."""
    local = to_owner_local(value)
    first = local.replace(fold=0).utcoffset()
    second = local.replace(fold=1).utcoffset()
    clock = local.strftime("%Y-%m-%d %H:%M")
    if first != second:
        clock += f" {local.strftime('%Z')}"
    return clock


def calendar_delete_payload(
    owner_id: OwnerId,
    *,
    calendar_id: str,
    event_key: str,
    etag: str,
    title: str,
    start: datetime,
) -> ActionPayload:
    """The payload for deleting one event the calendar showed at `etag`.

    `event_key` is the provider's own ID of the event, read from the calendar by code (an ID in
    a message or a model's text is never trusted; `is_event_id` only keeps it safe in a URL).
    `title` and `start` are what the owner sees on the button and in the receipt line; they are
    arguments so the payload hash covers them. The delete goes out with `If-Match: <etag>`, so
    an event that changed since it was shown is never removed."""
    spec = spec_for(CapabilityId.CALENDAR_DELETE_EVENT)
    first = in_band(start)
    return ActionPayload(
        owner_id=owner_id,
        capability=CapabilityId.CALENDAR_DELETE_EVENT,
        capability_version=spec.capability_version,
        payload_schema_version=spec.payload_schema_version,
        target=calendar_id,
        arguments={
            "calendar_id": calendar_id,
            "event_key": event_key,
            "etag": etag,
            "title": clean_title(title),
            "start": to_text(first.replace(second=0, microsecond=0)),
        },
        policy_revision=POLICY_REVISION,
    )


@dataclass(frozen=True, slots=True)
class DeleteRequest:
    """A `calendar_delete_event` payload after every check."""

    calendar_id: str
    event_key: str
    etag: str
    title: str
    start: datetime


def parse_delete(payload: ActionPayload) -> DeleteRequest:
    """Read and verify a delete payload. Raises `invalid_input` for anything code would not have
    built: a wrong capability, a calendar that is not the target, an event ID that cannot stand in
    a URL path, an empty or oversized ETag, a title that is not one clean line or a start that is
    not a canonical minute."""
    if payload.capability is not CapabilityId.CALENDAR_DELETE_EVENT:
        raise PaError(ErrorCategory.INVALID_INPUT, "not a calendar delete payload")
    calendar_id = _text(payload, "calendar_id")
    if payload.target != calendar_id:
        raise PaError(ErrorCategory.INVALID_INPUT, "the target is not the payload's calendar")
    event_key = _text(payload, "event_key")
    if not is_event_id(event_key):
        raise PaError(ErrorCategory.INVALID_INPUT, "the event key is not a usable event id")
    etag = _text(payload, "etag")
    if len(etag) > MAX_ETAG_CHARS or etag != etag.strip() or not etag.isprintable():
        raise PaError(ErrorCategory.INVALID_INPUT, "the etag is not a usable precondition")
    title = _text(payload, "title")
    if clean_title(title) != title:
        raise PaError(ErrorCategory.INVALID_INPUT, "the event title is not one clean line")
    return DeleteRequest(calendar_id, event_key, etag, title, _canonical_time(payload, "start"))


def render_delete_preview(payload: ActionPayload) -> str:
    """What the owner is asked to confirm: `Delete: <title> · 2026-11-07 15:00`.
    Re-checks the payload, so one the adapter would refuse is refused before it is shown."""
    request = parse_delete(payload)
    return f"Delete: {request.title} · {format_event_time(request.start)}"


def render_delete_receipt(payload: ActionPayload) -> str:
    """The code-written line that ends the reply once the delete is verified:
    `Deleted: <title> · 2026-11-07 15:00`."""
    request = parse_delete(payload)
    return f"Deleted: {request.title} · {format_event_time(request.start)}"


# --- reading the event live before a delete ---------------------------------------------------


class LiveEvent(Protocol):
    """What a live read of an event gives back (`pa.actions.adapters.CalendarEvent`)."""

    @property
    def start(self) -> datetime: ...

    @property
    def etag(self) -> str: ...

    @property
    def summary(self) -> str | None: ...

    @property
    def other_attendees(self) -> bool | None: ...


class EventReader(Protocol):
    def readback(self, event_id: str) -> LiveEvent | None:
        """The event as the provider holds it now, or None if it does not exist."""
        ...


_PREPARED_SEAL = object()


@dataclass(frozen=True, slots=True)
class PreparedDelete:
    """A delete payload and the one fact `propose` needs about it.

    `has_other_attendees` is True when the live read showed guests, and also when the read failed
    or could not tell: a delete that cannot see its guests asks first (fail closed). `read_live`
    says which of the two it was. `evidence` is the calendar source event the title and time
    were read from, when the caller has it, so that erasing that event erases the pending action.

    Like `TrustedContext` it is not a Pydantic model and its constructor refuses anything but
    `prepare_calendar_delete`, which is the only place that attempts the live read. `ActionService`
    accepts an owner-chat delete only with one of these, so a payload built without the read can
    never become a direct delete."""

    payload: ActionPayload
    has_other_attendees: bool
    read_live: bool
    evidence: tuple[EvidenceRef, ...] = ()
    _seal: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._seal is not _PREPARED_SEAL:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED,
                "PreparedDelete must come from prepare_calendar_delete",
            )

    def matches(self, payload: ActionPayload) -> bool:
        """Whether `payload` is exactly the one this read prepared."""
        return payload_hash(payload) == payload_hash(self.payload)


def prepare_calendar_delete(
    owner_id: OwnerId,
    reader: EventReader,
    *,
    calendar_id: str,
    event_key: str,
    known_etag: str,
    known_title: str,
    known_start: datetime,
    evidence: tuple[EvidenceRef, ...] = (),
) -> PreparedDelete:
    """Build a delete payload from the event as the calendar holds it now (`events.get`).

    The `known_*` values are what the turn already read (the agenda); the live read refreshes the
    ETag, title and start and reports the guests, so the delete is aimed at the event as it is
    this moment. `evidence` is the calendar source event the caller read the event from, if it
    has one (an erasure of that event then reaches the action). If the read raises, the known
    values are used and the delete is marked as having guests, so it asks the owner first. If the
    event is no longer there, nothing is built (`stale_revision`): there is nothing to delete."""
    if not is_event_id(event_key):
        raise PaError(ErrorCategory.INVALID_INPUT, "the event key is not a usable event id")
    try:
        live = reader.readback(event_key)
    except Exception:  # any failure to read: build from what the turn knew and ask first
        return PreparedDelete(
            calendar_delete_payload(
                owner_id,
                calendar_id=calendar_id,
                event_key=event_key,
                etag=known_etag,
                title=known_title,
                start=known_start,
            ),
            has_other_attendees=True,
            read_live=False,
            evidence=evidence,
            _seal=_PREPARED_SEAL,
        )
    if live is None:
        raise PaError(ErrorCategory.STALE_REVISION, "the event is no longer on the calendar")
    return PreparedDelete(
        calendar_delete_payload(
            owner_id,
            calendar_id=calendar_id,
            event_key=event_key,
            etag=live.etag,
            title=live.summary or known_title,
            start=live.start,
        ),
        has_other_attendees=live.other_attendees is not False,
        read_live=True,
        evidence=evidence,
        _seal=_PREPARED_SEAL,
    )
