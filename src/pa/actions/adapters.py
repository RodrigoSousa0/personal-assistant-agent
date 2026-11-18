"""Effect adapters: the only code that touches a provider, and fakes for fixture mode (AD-10).

An adapter receives the typed payload and a correlation ID (the action ID) and nothing else: it
chooses no recipient and no URL, because the destination is part of the payload the owner saw or
fixed trusted configuration. `KnownNotSent` is the only exception that means "provably nothing
happened"; any other failure after the call began is an unknown outcome (plan 24.2).

The fakes keep an in-memory provider log, so tests can count real provider-side effects, and
inject the three failure shapes the gateway must survive: refused, crashed after accepting, and
timed out with no trace.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

from pa.actions.calendar_events import parse_create, parse_delete
from pa.connectors.base import InboundMessage
from pa.core.canonical import stable_key
from pa.core.clock import Clock, ensure_utc
from pa.core.ids import ConnectionId
from pa.core.models import ActionPayload, CapabilityId
from pa.core.results import PaError

# What the provider can see of an effect, per capability. Fields the provider does not know
# (template, obligation pin, ETag that changes on every write) are left out, so a provider
# record can be matched to the payload when the original answer was lost.
_CONTENT_FIELDS: dict[CapabilityId, tuple[str, ...]] = {
    CapabilityId.NOTIFY_OWNER: ("text",),
    CapabilityId.CALENDAR_MOVE_EVENT: ("calendar_id", "event_id", "start", "end"),
    CapabilityId.CALENDAR_CREATE_EVENT: ("calendar_id", "event_key", "title", "start", "end"),
    # The provider knows which event it removed; the title and time are display words only.
    CapabilityId.CALENDAR_DELETE_EVENT: ("calendar_id", "event_key"),
}


def provider_content_hash(
    capability: CapabilityId, target: str, arguments: Mapping[str, object]
) -> str:
    """Hash of the provider-visible fields of an effect. A live adapter builds `arguments` from
    what the provider holds, so `reconcile` can compare it with the hash of what was approved."""
    fields = _CONTENT_FIELDS[capability]
    return stable_key(
        "effect-content", capability, target, *(arguments.get(name) for name in fields)
    )


def effect_content_hash(payload: ActionPayload) -> str:
    """Hash of the provider-visible content of an effect, used to match a lookup result."""
    return provider_content_hash(payload.capability, payload.target, payload.arguments)


class KnownNotSent(Exception):
    """The provider provably did not act. `stale` marks a rejected precondition (an old ETag),
    which needs a new proposal rather than a repeat. `gone` marks a delete aimed at an event that
    was already deleted: nothing was removed, and the owner is told so."""

    def __init__(self, reason: str, *, stale: bool = False, gone: bool = False) -> None:
        super().__init__(reason)
        self.stale = stale
        self.gone = gone


@dataclass(frozen=True, slots=True)
class AdapterAck:
    """What the provider says it holds for one effect."""

    provider_reference: str
    content_hash: str
    observed_at: datetime
    # Owner-notice adapters name where the message went so its echo can be recognised.
    connection_id: str | None = None
    chat_id: str | None = None


class EffectAdapter(Protocol):
    @property
    def connection_id(self) -> str:
        """The connection this adapter acts through. The outbox sends an action only through
        the adapter of its target connection, and refuses an adapter that names none (D6.6)."""
        ...

    def execute(self, payload: ActionPayload, correlation: str) -> AdapterAck:
        """Perform the effect once. Raise `KnownNotSent` only when nothing happened."""
        ...

    def lookup(self, correlation: str) -> tuple[AdapterAck, ...]:
        """Provider records caused by this correlation, for reconciling an unknown outcome."""
        ...


class OwnerChannelAdapter(EffectAdapter, Protocol):
    """An adapter for the configured owner chat; the destination is trusted configuration."""

    @property
    def connection_id(self) -> str: ...

    @property
    def chat_id(self) -> str: ...

    @property
    def minimal_replies(self) -> bool:
        """Whether this chat gets pointers instead of content (`/memory`, D11.12)."""
        ...


@runtime_checkable
class SendHold(Protocol):
    """An adapter that can say it must not be asked to send right now (a flood wait, a blocked
    chat). Optional: `Outbox` and the delivery passes ask before they claim an attempt, so a hold
    costs no attempt and no provider call. The reason is a fixed sentence, never provider text."""

    def hold_reason(self) -> str | None: ...


def send_hold(adapter: object) -> str | None:
    """Why `adapter` should not be asked to send now, or None (also for an adapter without a
    hold, such as every fake)."""
    return adapter.hold_reason() if isinstance(adapter, SendHold) else None


@dataclass(frozen=True, slots=True)
class CalendarEvent:
    start: datetime
    end: datetime
    etag: str
    # The event title as the provider holds it, where the adapter reports it. A create is only
    # verified when it matches; a move does not read it.
    summary: str | None = None
    # Whether anyone but the owner is invited. None: the adapter cannot tell, which a caller must
    # treat as "yes" (a delete that cannot see the guests asks first).
    other_attendees: bool | None = None


@runtime_checkable
class ReadbackAdapter(EffectAdapter, Protocol):
    def readback(self, event_id: str) -> CalendarEvent | None:
        """The event as the provider holds it now, or None if it does not exist."""
        ...


@runtime_checkable
class GoneCheckAdapter(EffectAdapter, Protocol):
    def is_gone(self, event_id: str) -> bool:
        """Whether the provider no longer shows the event: not found, gone, or cancelled. A read
        that cannot tell raises; it is never answered with "gone"."""
        ...


class _Fault(StrEnum):
    REFUSE = "refuse"
    CRASH_AFTER_ACCEPT = "crash_after_accept"
    TIMEOUT = "timeout"


class _FaultInjection:
    """Single-shot failure modes shared by the fakes."""

    def __init__(self) -> None:
        self._next: _Fault | None = None

    def refuse_next(self) -> None:
        """The next call raises `KnownNotSent`; nothing reaches the provider log."""
        self._next = _Fault.REFUSE

    def crash_after_accept_next(self) -> None:
        """The next call is accepted and logged, then raises `RuntimeError` (lost answer)."""
        self._next = _Fault.CRASH_AFTER_ACCEPT

    def timeout_next(self) -> None:
        """The next call raises `TimeoutError` and leaves no trace in the provider log."""
        self._next = _Fault.TIMEOUT

    def _take(self) -> _Fault | None:
        fault, self._next = self._next, None
        return fault


@dataclass(frozen=True, slots=True)
class SentRecord:
    provider_message_id: str
    correlation: str
    text: str
    content_hash: str
    sent_at: datetime


class FakeOwnerChannel(_FaultInjection):
    """In-memory owner chat. Satisfies `OwnerChannelAdapter`."""

    def __init__(
        self,
        connection_id: str,
        chat_id: str,
        clock: Clock,
        *,
        owner_handle: str = "+00 000 000 002",
        minimal_replies: bool = False,
    ) -> None:
        super().__init__()
        self._minimal = minimal_replies
        self._connection_id = connection_id
        self._chat_id = chat_id
        self._clock = clock
        self._owner_handle = owner_handle
        self.log: list[SentRecord] = []

    @property
    def connection_id(self) -> str:
        return self._connection_id

    @property
    def chat_id(self) -> str:
        return self._chat_id

    @property
    def minimal_replies(self) -> bool:
        return self._minimal

    def execute(self, payload: ActionPayload, correlation: str) -> AdapterAck:
        fault = self._take()
        text = payload.arguments.get("text")
        if (
            payload.capability is not CapabilityId.NOTIFY_OWNER
            or payload.target != self._chat_id
            or not isinstance(text, str)
        ):
            raise KnownNotSent("the owner channel only accepts its own notices")
        if fault is _Fault.REFUSE:
            raise KnownNotSent("the owner channel refused the message")
        if fault is _Fault.TIMEOUT:
            raise TimeoutError("the owner channel did not answer")
        record = SentRecord(
            provider_message_id=f"fake_msg_{len(self.log) + 1}",
            correlation=correlation,
            text=text,
            content_hash=effect_content_hash(payload),
            sent_at=ensure_utc(self._clock.now()),
        )
        self.log.append(record)
        if fault is _Fault.CRASH_AFTER_ACCEPT:
            raise RuntimeError("the process stopped after the provider accepted the message")
        return self._ack(record)

    def lookup(self, correlation: str) -> tuple[AdapterAck, ...]:
        return tuple(self._ack(r) for r in self.log if r.correlation == correlation)

    def inbound_echoes(self) -> list[InboundMessage]:
        """The provider echo of each sent message, as the transport would deliver it: same
        connection, chat and provider ID, `from_me`, from the owner's own handle."""
        return [
            InboundMessage(
                connection_id=ConnectionId(self._connection_id),
                provider_message_id=r.provider_message_id,
                chat_id=self._chat_id,
                sender_handle=self._owner_handle,
                sent_at=r.sent_at,
                text=r.text,
                from_me=True,
            )
            for r in self.log
        ]

    def _ack(self, record: SentRecord) -> AdapterAck:
        return AdapterAck(
            provider_reference=record.provider_message_id,
            content_hash=record.content_hash,
            observed_at=record.sent_at,
            connection_id=self._connection_id,
            chat_id=self._chat_id,
        )


@dataclass(frozen=True, slots=True)
class _CalendarWrite:
    correlation: str
    capability: CapabilityId
    event_id: str
    content_hash: str
    reference: str
    observed_at: datetime
    # False for a replayed create that found its own earlier event: nothing new was made.
    made: bool


@dataclass(frozen=True, slots=True)
class _StoredEvent:
    start: datetime
    end: datetime
    etag: str
    summary: str | None
    other_attendees: bool = False


class FakeCalendar(_FaultInjection):
    """In-memory calendar with ETag preconditions. Satisfies `ReadbackAdapter`.

    It writes the two calendar capabilities the way Google does: a move needs the current ETag,
    and a create names its own event ID, so a second insert of that ID is a conflict that is
    confirmed only when the event already holds the same content."""

    def __init__(self, clock: Clock, connection_id: str) -> None:
        super().__init__()
        self._clock = clock
        self._connection_id = connection_id
        self._events: dict[str, _StoredEvent] = {}
        self._writes: list[_CalendarWrite] = []
        self._revision = 1

    @property
    def connection_id(self) -> str:
        return self._connection_id

    def add_event(
        self,
        event_id: str,
        start: datetime,
        end: datetime,
        etag: str = "etag-1",
        summary: str | None = None,
        other_attendees: bool = False,
    ) -> None:
        self._events[event_id] = _StoredEvent(
            ensure_utc(start), ensure_utc(end), etag, summary, other_attendees
        )

    def remove_externally(self, event_id: str) -> None:
        """Someone else deletes the event: a later delete finds it gone (HTTP 404 or 410)."""
        self._events.pop(event_id, None)

    def change_externally(self, event_id: str, start: datetime, end: datetime) -> None:
        """Someone else edits the event: its ETag changes, so an older preview goes stale."""
        self._revision += 1
        old = self._events.get(event_id)
        self._events[event_id] = _StoredEvent(
            ensure_utc(start),
            ensure_utc(end),
            f"etag-ext-{self._revision}",
            None if old is None else old.summary,
            False if old is None else old.other_attendees,
        )

    def readback(self, event_id: str) -> CalendarEvent | None:
        found = self._events.get(event_id)
        if found is None:
            return None
        return CalendarEvent(
            found.start, found.end, found.etag, found.summary, found.other_attendees
        )

    @property
    def moves(self) -> int:
        return sum(w.capability is CapabilityId.CALENDAR_MOVE_EVENT for w in self._writes)

    @property
    def creates(self) -> int:
        """Events this calendar created, whatever the number of attempts that asked for them."""
        return sum(
            w.capability is CapabilityId.CALENDAR_CREATE_EVENT and w.made for w in self._writes
        )

    @property
    def event_count(self) -> int:
        return len(self._events)

    @property
    def deletes(self) -> int:
        """Events this calendar removed."""
        return sum(w.capability is CapabilityId.CALENDAR_DELETE_EVENT for w in self._writes)

    def is_gone(self, event_id: str) -> bool:
        return event_id not in self._events

    def execute(self, payload: ActionPayload, correlation: str) -> AdapterAck:
        if payload.capability is CapabilityId.CALENDAR_CREATE_EVENT:
            return self._create(payload, correlation)
        if payload.capability is CapabilityId.CALENDAR_DELETE_EVENT:
            return self._delete(payload, correlation)
        return self._move(payload, correlation)

    def _delete(self, payload: ActionPayload, correlation: str) -> AdapterAck:
        fault = self._take()
        try:
            request = parse_delete(payload)
        except PaError:
            raise KnownNotSent("the calendar only accepts well-formed delete requests") from None
        if fault is _Fault.REFUSE:
            raise KnownNotSent("the calendar refused the request")
        if fault is _Fault.TIMEOUT:
            raise TimeoutError("the calendar did not answer")
        current = self._events.get(request.event_key)
        if current is None:
            # HTTP 404 or 410 before anything was removed: somebody already deleted it.
            raise KnownNotSent("the event is already gone", gone=True)
        if current.etag != request.etag:
            # HTTP 412: the event changed since it was shown, so nothing was removed.
            raise KnownNotSent("the event changed since the preview", stale=True)
        del self._events[request.event_key]
        return self._record(payload, correlation, request.event_key, current.etag, fault, made=True)

    def _create(self, payload: ActionPayload, correlation: str) -> AdapterAck:
        fault = self._take()
        try:
            request = parse_create(payload)
        except PaError:
            raise KnownNotSent("the calendar only accepts well-formed create requests") from None
        if fault is _Fault.REFUSE:
            raise KnownNotSent("the calendar refused the request")
        if fault is _Fault.TIMEOUT:
            raise TimeoutError("the calendar did not answer")
        held = self._events.get(request.event_key)
        if held is not None:
            # HTTP 409 in a real provider. Same content: this is our own earlier insert, so the
            # create stands and no second event exists. Anything else is somebody else's event.
            if (held.start, held.end, held.summary) != (request.start, request.end, request.title):
                raise KnownNotSent("an event with that id already holds different content")
            return self._record(
                payload, correlation, request.event_key, held.etag, fault, made=False
            )
        self._revision += 1
        etag = f"etag-{self._revision}"
        self._events[request.event_key] = _StoredEvent(
            request.start, request.end, etag, request.title
        )
        return self._record(payload, correlation, request.event_key, etag, fault, made=True)

    def _move(self, payload: ActionPayload, correlation: str) -> AdapterAck:
        fault = self._take()
        arguments = payload.arguments
        event_id = arguments.get("event_id")
        etag = arguments.get("etag")
        start_text = arguments.get("start")
        end_text = arguments.get("end")
        if (
            payload.capability is not CapabilityId.CALENDAR_MOVE_EVENT
            or not isinstance(event_id, str)
            or not isinstance(start_text, str)
            or not isinstance(end_text, str)
            or payload.target != arguments.get("calendar_id")
        ):
            raise KnownNotSent("the calendar only accepts its own move requests")
        if fault is _Fault.REFUSE:
            raise KnownNotSent("the calendar refused the request")
        if fault is _Fault.TIMEOUT:
            raise TimeoutError("the calendar did not answer")
        current = self._events.get(event_id)
        if current is None:
            raise KnownNotSent("the event does not exist")
        if current.etag != etag:
            # HTTP 412 in a real provider: the precondition failed, nothing was changed.
            raise KnownNotSent("the event changed since the preview", stale=True)
        self._revision += 1
        new_etag = f"etag-{self._revision}"
        self._events[event_id] = _StoredEvent(
            ensure_utc(datetime.fromisoformat(start_text)),
            ensure_utc(datetime.fromisoformat(end_text)),
            new_etag,
            current.summary,
            current.other_attendees,
        )
        return self._record(payload, correlation, event_id, new_etag, fault, made=True)

    def _record(
        self,
        payload: ActionPayload,
        correlation: str,
        event_id: str,
        etag: str,
        fault: _Fault | None,
        *,
        made: bool,
    ) -> AdapterAck:
        write = _CalendarWrite(
            correlation=correlation,
            capability=payload.capability,
            event_id=event_id,
            content_hash=effect_content_hash(payload),
            reference=f"{event_id}:{etag}",
            observed_at=ensure_utc(self._clock.now()),
            made=made,
        )
        self._writes.append(write)
        if fault is _Fault.CRASH_AFTER_ACCEPT:
            raise RuntimeError("the process stopped after the provider accepted the request")
        return self._ack(write)

    def lookup(self, correlation: str) -> tuple[AdapterAck, ...]:
        """Provider records caused by this correlation. A delete leaves none, as with the live
        writer: an event that is gone does not say who removed it, so a lost delete is never
        confirmed by lookup and stays unknown."""
        return tuple(
            self._ack(w)
            for w in self._writes
            if w.correlation == correlation
            and w.capability is not CapabilityId.CALENDAR_DELETE_EVENT
        )

    @staticmethod
    def _ack(write: _CalendarWrite) -> AdapterAck:
        return AdapterAck(
            provider_reference=write.reference,
            content_hash=write.content_hash,
            observed_at=write.observed_at,
        )
