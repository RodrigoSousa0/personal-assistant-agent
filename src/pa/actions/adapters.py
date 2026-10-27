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

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

from pa.connectors.base import InboundMessage
from pa.core.canonical import stable_key
from pa.core.clock import Clock, ensure_utc
from pa.core.ids import ConnectionId
from pa.core.models import ActionPayload, CapabilityId

# What the provider can see of an effect, per capability. Fields the provider does not know
# (template, obligation pin, ETag that changes on every write) are left out, so a provider
# record can be matched to the payload when the original answer was lost.
_CONTENT_FIELDS: dict[CapabilityId, tuple[str, ...]] = {
    CapabilityId.NOTIFY_OWNER: ("text",),
    CapabilityId.CALENDAR_MOVE_EVENT: ("calendar_id", "event_id", "start", "end"),
}


def effect_content_hash(payload: ActionPayload) -> str:
    """Hash of the provider-visible content of an effect, used to match a lookup result."""
    fields = _CONTENT_FIELDS[payload.capability]
    return stable_key(
        "effect-content",
        payload.capability,
        payload.target,
        *(payload.arguments.get(name) for name in fields),
    )


class KnownNotSent(Exception):
    """The provider provably did not act. `stale` marks a rejected precondition (an old ETag),
    which needs a new proposal rather than a repeat."""

    def __init__(self, reason: str, *, stale: bool = False) -> None:
        super().__init__(reason)
        self.stale = stale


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


@dataclass(frozen=True, slots=True)
class CalendarEvent:
    start: datetime
    end: datetime
    etag: str


@runtime_checkable
class ReadbackAdapter(EffectAdapter, Protocol):
    def readback(self, event_id: str) -> CalendarEvent | None:
        """The event as the provider holds it now, or None if it does not exist."""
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
    ) -> None:
        super().__init__()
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
class _CalendarMove:
    correlation: str
    event_id: str
    content_hash: str
    reference: str
    observed_at: datetime


class FakeCalendar(_FaultInjection):
    """In-memory calendar with ETag preconditions. Satisfies `ReadbackAdapter`."""

    def __init__(self, clock: Clock, connection_id: str) -> None:
        super().__init__()
        self._clock = clock
        self._connection_id = connection_id
        self._events: dict[str, tuple[datetime, datetime, str]] = {}
        self._moves: list[_CalendarMove] = []
        self._revision = 1

    @property
    def connection_id(self) -> str:
        return self._connection_id

    def add_event(
        self, event_id: str, start: datetime, end: datetime, etag: str = "etag-1"
    ) -> None:
        self._events[event_id] = (ensure_utc(start), ensure_utc(end), etag)

    def change_externally(self, event_id: str, start: datetime, end: datetime) -> None:
        """Someone else edits the event: its ETag changes, so an older preview goes stale."""
        self._revision += 1
        self._events[event_id] = (ensure_utc(start), ensure_utc(end), f"etag-ext-{self._revision}")

    def readback(self, event_id: str) -> CalendarEvent | None:
        found = self._events.get(event_id)
        return None if found is None else CalendarEvent(*found)

    @property
    def moves(self) -> int:
        return len(self._moves)

    def execute(self, payload: ActionPayload, correlation: str) -> AdapterAck:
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
        if current[2] != etag:
            # HTTP 412 in a real provider: the precondition failed, nothing was changed.
            raise KnownNotSent("the event changed since the preview", stale=True)
        self._revision += 1
        new_etag = f"etag-{self._revision}"
        self._events[event_id] = (
            ensure_utc(datetime.fromisoformat(start_text)),
            ensure_utc(datetime.fromisoformat(end_text)),
            new_etag,
        )
        move = _CalendarMove(
            correlation=correlation,
            event_id=event_id,
            content_hash=effect_content_hash(payload),
            reference=f"{event_id}:{new_etag}",
            observed_at=ensure_utc(self._clock.now()),
        )
        self._moves.append(move)
        if fault is _Fault.CRASH_AFTER_ACCEPT:
            raise RuntimeError("the process stopped after the provider accepted the move")
        return self._ack(move)

    def lookup(self, correlation: str) -> tuple[AdapterAck, ...]:
        return tuple(self._ack(m) for m in self._moves if m.correlation == correlation)

    @staticmethod
    def _ack(move: _CalendarMove) -> AdapterAck:
        return AdapterAck(
            provider_reference=move.reference,
            content_hash=move.content_hash,
            observed_at=move.observed_at,
        )
