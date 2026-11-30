"""Which of the owner's sources are connected, paused or not synced yet (D4.16, taken by D4.17b).

"I don't see that in your messages or calendar" is the wrong answer when the calendar was never
connected, is paused, or has not synced yet: it says nothing was found, when nothing was looked at.
This module reads the connection state from the store, in code, and the chat agent's context pack
and its `calendar_read` tool state it, so the model relays a fact instead of guessing.

Taken from `slice/d4.16-ask-as-a-chat` (284c6f0): `SourceStatusReader` and the provider constants.
Not taken: the English and Portuguese regexes that guessed which source a question needed
(`sources_needed`) and the fixed EN/PT replies (`notice`). AD-30 puts that decision with the model,
which sees every source's state in the pack. New here: `SourceStatus`, which adds the time of the
last published sync and the number of stored events, for the pack's coverage lines.

A connection counts as ready when it is active and has either published a sync or stored at least
one event; active with neither is "not synced yet" (the first sync has not run), so a fresh
connection is never mistaken for an empty calendar. Reading is owner-bound and uses only reader
connections: it writes nothing and returns no message text.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from pa.core.models import LOCAL_OWNER_PROVIDER, ConnectionState, TrustedContext
from pa.core.results import PaError
from pa.db.codec import from_text
from pa.db.store import Store
from pa.ops.setup_steps import command_for_source

# The providers that stand for each source. The fixture calendar is what demo mode and the tests
# connect.
CALENDAR_PROVIDERS = ("google_calendar", "calendar_fixture")
GMAIL_PROVIDER = "gmail"
WHATSAPP_PROVIDER = "whatsapp"
TELEGRAM_PROVIDER = "telegram"

# The command that connects each kind, written verbatim in the pack (language-neutral). Each is a
# step of the one setup table that `john status` and `john doctor` use too (D4.17f).
CONNECT_COMMANDS: dict[str, str] = {
    "calendar": command_for_source("calendar"),
    "email": command_for_source("email"),
    "whatsapp": command_for_source("whatsapp"),
    "telegram": command_for_source("telegram"),
    "messages": f"{command_for_source('email')} (Gmail) or {command_for_source('whatsapp')}"
    " (WhatsApp)",
}


class SourceKind(StrEnum):
    CALENDAR = "calendar"
    EMAIL = "email"
    WHATSAPP = "whatsapp"
    TELEGRAM = "telegram"
    MESSAGES = "messages"  # any source of messages


class SourceState(StrEnum):
    READY = "ready"
    NOT_CONNECTED = "not_connected"
    PAUSED = "paused"
    NOT_SYNCED = "not_synced"


@dataclass(frozen=True, slots=True)
class SourceReport:
    kind: SourceKind
    state: SourceState
    # The connection to resume when the source is paused (its id is shown in /status).
    connection_id: str | None = None

    @property
    def ready(self) -> bool:
        return self.state is SourceState.READY


@dataclass(frozen=True, slots=True)
class SourceStatus:
    """A report plus what the pack states about it: when the last sync was published and how many
    events are stored (None when the store could not say)."""

    report: SourceReport
    last_sync: datetime | None = None
    stored_events: int | None = None


class SourceStatusReader:
    """Reads the owner's connections and says which sources are ready."""

    def __init__(
        self, store: Store, *, calendar_providers: Collection[str] = CALENDAR_PROVIDERS
    ) -> None:
        self._store = store
        self._calendar = frozenset(calendar_providers)

    @property
    def calendar_providers(self) -> frozenset[str]:
        return self._calendar

    def connection_ids(
        self, ctx: TrustedContext, kind: SourceKind, state: ConnectionState
    ) -> list[str]:
        """The connections of one kind that are in `state`, for pause and resume by kind."""
        return [
            str(c.connection_id)
            for c in self._store.connections.list_connections(ctx)
            if self._is_kind(c.provider, kind) and c.state is state
        ]

    def report(self, ctx: TrustedContext, kind: SourceKind) -> SourceReport:
        """The state of one source. A database that cannot be read counts as not connected: the
        owner is told how to connect, which is safe, and nothing is claimed about their data."""
        try:
            connections = self._store.connections.list_connections(ctx)
        except (PaError, sqlite3.Error):  # cannot tell: never a crash
            return SourceReport(kind, SourceState.NOT_CONNECTED)
        mine = [c for c in connections if self._is_kind(c.provider, kind)]
        if not mine:
            return SourceReport(kind, SourceState.NOT_CONNECTED)
        active = [c for c in mine if c.state is ConnectionState.ACTIVE]
        if active:
            if kind is SourceKind.TELEGRAM or any(
                self._has_data(ctx, c.connection_id) for c in active
            ):
                return SourceReport(kind, SourceState.READY)
            return SourceReport(kind, SourceState.NOT_SYNCED, str(active[0].connection_id))
        paused = [c for c in mine if c.state is ConnectionState.PAUSED]
        if paused:
            return SourceReport(kind, SourceState.PAUSED, str(paused[0].connection_id))
        return SourceReport(kind, SourceState.NOT_CONNECTED)  # revoked: connect it again

    def status(self, ctx: TrustedContext, kind: SourceKind) -> SourceStatus:
        """`report` with the last sync time and the stored event count of the active connections."""
        report = self.report(ctx, kind)
        if report.state not in (SourceState.READY, SourceState.NOT_SYNCED, SourceState.PAUSED):
            return SourceStatus(report)
        try:
            ids = [
                str(c.connection_id)
                for c in self._store.connections.list_connections(ctx)
                if self._is_kind(c.provider, kind)
            ]
            if not ids:
                return SourceStatus(report)
            marks = ",".join("?" for _ in ids)
            with self._store.db.reader() as conn:
                synced = conn.execute(
                    "SELECT MAX(published_at) FROM source_cursors"  # noqa: S608  # one "?" per id
                    f" WHERE owner_id = ? AND connection_id IN ({marks})",
                    (ctx.owner_id, *ids),
                ).fetchone()[0]
                count = conn.execute(
                    "SELECT COUNT(*) FROM source_events WHERE owner_id = ?"  # noqa: S608  # one "?" per id
                    f" AND connection_id IN ({marks}) AND retention = 'retained'",
                    (ctx.owner_id, *ids),
                ).fetchone()[0]
            return SourceStatus(report, None if synced is None else from_text(synced), int(count))
        except (PaError, sqlite3.Error, ValueError):
            return SourceStatus(report)

    def missing(self, ctx: TrustedContext, kinds: Sequence[SourceKind]) -> tuple[SourceReport, ...]:
        """The reports of the sources among `kinds` that are not ready."""
        reports = (self.report(ctx, kind) for kind in dict.fromkeys(kinds))
        return tuple(r for r in reports if not r.ready)

    def _is_kind(self, provider: str, kind: SourceKind) -> bool:
        if kind is SourceKind.CALENDAR:
            return provider in self._calendar
        if kind is SourceKind.EMAIL:
            return provider == GMAIL_PROVIDER
        if kind is SourceKind.WHATSAPP:
            return provider == WHATSAPP_PROVIDER
        if kind is SourceKind.TELEGRAM:
            return provider == TELEGRAM_PROVIDER
        # Any message source: every connection that is not a calendar, the control chat or the local
        # owner connection (the interface identity, never a source).
        return (
            provider not in self._calendar
            and provider != TELEGRAM_PROVIDER
            and provider != LOCAL_OWNER_PROVIDER
        )

    def _has_data(self, ctx: TrustedContext, connection_id: object) -> bool:
        """Has this connection published a sync or stored an event? Both mean its first sync ran."""
        try:
            with self._store.db.reader() as conn:
                row = conn.execute(
                    "SELECT EXISTS (SELECT 1 FROM source_cursors WHERE owner_id = ?"
                    " AND connection_id = ?) OR EXISTS (SELECT 1 FROM source_events"
                    " WHERE owner_id = ? AND connection_id = ?)",
                    (ctx.owner_id, connection_id, ctx.owner_id, connection_id),
                ).fetchone()
        except sqlite3.Error:
            return True  # cannot tell: do not claim the source is unsynced
        return bool(row[0])


__all__ = [
    "CALENDAR_PROVIDERS",
    "CONNECT_COMMANDS",
    "GMAIL_PROVIDER",
    "TELEGRAM_PROVIDER",
    "WHATSAPP_PROVIDER",
    "SourceKind",
    "SourceReport",
    "SourceState",
    "SourceStatus",
    "SourceStatusReader",
]
