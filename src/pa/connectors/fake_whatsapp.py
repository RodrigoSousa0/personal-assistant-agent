"""An in-memory `ChatBridge` for tests: a synthetic append-only event log.

Synthetic data only, no network, no pairing and no Neonize. Like a linked-device bridge it
numbers every event with a rising sequence, can prune its oldest events (so a cursor falls below
the retained history), can redeliver an event it already logged (a reconnect replay appends it
again under a new sequence), and can be disconnected. `on_call` runs before each read so a test
can drop the connection between pages; `read_calls` records every read.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from pa.connectors.whatsapp import (
    BridgeDisconnected,
    BridgeEvent,
    BridgeEventKind,
    BridgeEvents,
    BridgeHistoryGone,
)

FAKE_BASE = datetime(2026, 10, 14, 9, tzinfo=UTC)  # synthetic
FAKE_STEP = timedelta(minutes=1)

CallHook = Callable[[str], None]


class FakeChatBridge:
    def __init__(
        self, *, on_call: CallHook | None = None, fail_with: Exception | None = None
    ) -> None:
        self.on_call = on_call
        self.fail_with = fail_with
        self.connected = True
        self.read_calls: list[tuple[int | None, int]] = []
        self._log: list[BridgeEvent] = []
        self._head = 0
        self._floor = 1

    @property
    def head_seq(self) -> int:
        return self._head

    @property
    def history_floor(self) -> int:
        return self._floor

    # --- bridge activity (test setup) ------------------------------------------------------

    def add_message(
        self,
        chat_id: str,
        message_id: str,
        text: str = "Synthetic text.",
        *,
        sender: str = "351000000001@s.whatsapp.net",
        from_me: bool = False,
        sent_at: datetime | None = None,
        zone: str | None = None,
        forwarded: bool = False,
        quoted: str | None = None,
    ) -> BridgeEvent:
        return self._append(
            kind=BridgeEventKind.MESSAGE,
            message_id=message_id,
            chat_id=chat_id,
            sender=sender,
            from_me=from_me,
            sent_at=sent_at if sent_at is not None else FAKE_BASE + (self._head + 1) * FAKE_STEP,
            zone=zone,
            text=text,
            forwarded=forwarded,
            quoted=quoted,
        )

    def add_edit(
        self,
        chat_id: str,
        message_id: str,
        edit_id: str,
        text: str,
        *,
        sender: str = "351000000001@s.whatsapp.net",
        from_me: bool = False,
        sent_at: datetime,
        zone: str | None = None,
    ) -> BridgeEvent:
        """`sent_at` is the original message's time: an edit does not move it."""
        return self._append(
            kind=BridgeEventKind.EDIT,
            message_id=message_id,
            chat_id=chat_id,
            sender=sender,
            from_me=from_me,
            sent_at=sent_at,
            zone=zone,
            text=text,
            edit_id=edit_id,
        )

    def add_revoke(
        self,
        chat_id: str,
        message_id: str,
        *,
        sender: str = "351000000001@s.whatsapp.net",
        from_me: bool = False,
    ) -> BridgeEvent:
        return self._append(
            kind=BridgeEventKind.REVOKE,
            message_id=message_id,
            chat_id=chat_id,
            sender=sender,
            from_me=from_me,
            sent_at=None,
        )

    def append_raw(self, event: BridgeEvent) -> BridgeEvent:
        """Store an event exactly as built (a test double or a malformed one); the head follows
        its sequence."""
        self._log.append(event)
        self._head = max(self._head, event.seq)
        return event

    def replay(self, seq: int) -> BridgeEvent:
        """Redeliver a logged event, as a bridge does after a reconnect: same message, new
        sequence."""
        original = next(e for e in self._log if e.seq == seq)
        return self.append_raw(replace(original, seq=self._head + 1))

    def prune_before(self, seq: int) -> None:
        """Drop events with a lower sequence, as a bridge with bounded history does."""
        self._log = [e for e in self._log if e.seq >= seq]
        self._floor = max(self._floor, seq)

    def reset(self) -> None:
        """A bridge database that was recreated: the log is empty and numbering restarts."""
        self._log = []
        self._head = 0
        self._floor = 1

    # --- ChatBridge ------------------------------------------------------------------------

    async def read(self, after_seq: int | None, limit: int) -> BridgeEvents:
        self.read_calls.append((after_seq, limit))
        if self.on_call is not None:
            self.on_call("read")
        if self.fail_with is not None:
            raise self.fail_with
        if not self.connected:
            raise BridgeDisconnected("session is down")
        if after_seq is not None and after_seq + 1 < self._floor:
            raise BridgeHistoryGone("history before the floor was pruned")
        start = after_seq if after_seq is not None else 0
        events = tuple(e for e in self._log if e.seq > start)[:limit]
        return BridgeEvents(events=events, last_seq=self._head, history_floor=self._floor)

    # --- internals -------------------------------------------------------------------------

    def _append(
        self,
        *,
        kind: BridgeEventKind,
        message_id: str,
        chat_id: str,
        sender: str,
        from_me: bool,
        sent_at: datetime | None,
        zone: str | None = None,
        text: str = "",
        edit_id: str | None = None,
        forwarded: bool = False,
        quoted: str | None = None,
    ) -> BridgeEvent:
        return self.append_raw(
            BridgeEvent(
                seq=self._head + 1,
                kind=kind,
                message_id=message_id,
                chat_id=chat_id,
                sender_handle=sender,
                from_me=from_me,
                sent_at=sent_at,
                sender_zone=zone,
                text=text,
                edit_id=edit_id,
                forwarded=forwarded,
                quoted_message_id=quoted,
            )
        )
