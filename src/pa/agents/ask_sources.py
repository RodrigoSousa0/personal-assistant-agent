"""Which of the owner's sources a question needs, and whether each is connected (D4.16).

"I don't see that in your messages or calendar" is the wrong answer when the calendar was never
connected, is paused, or has not synced yet: it says nothing was found, when nothing was looked at.
This module reads the connection state from the store, in code (never the model), and writes the
fixed reply that names the source and the exact next step, in English or Portuguese.

Five kinds of source: the calendar, Gmail, WhatsApp, Telegram, and "messages" for a question that
names no particular one. A connection counts as ready when it is active and has either published a
sync or stored at least one event; active with neither is "not synced yet" (the first sync has not
run), so a fresh connection is never mistaken for an empty calendar. Reading is owner-bound and
uses only reader connections: it writes nothing and returns no message text.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from enum import StrEnum

from pa.agents.ask_text import fold
from pa.core.models import ConnectionState, TrustedContext
from pa.core.results import PaError
from pa.db.store import Store

# The providers that stand for each source. The fixture calendar is what demo mode and the tests
# connect; a test pins these two against the connector modules so they cannot drift.
CALENDAR_PROVIDERS = ("google_calendar", "calendar_fixture")
GMAIL_PROVIDER = "gmail"
WHATSAPP_PROVIDER = "whatsapp"
TELEGRAM_PROVIDER = "telegram"

ADVANCED_COMMAND = "`john onboard --flow advanced`"
TELEGRAM_COMMAND = "`john onboard telegram`"
WHATSAPP_COMMAND = "`uv run pa whatsapp pair`"


class SourceKind(StrEnum):
    CALENDAR = "calendar"
    EMAIL = "email"
    WHATSAPP = "whatsapp"
    TELEGRAM = "telegram"
    MESSAGES = "messages"  # any source of messages: the question named none in particular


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


_GMAIL = re.compile(r"\b(?:gmail|e ?mails?|mail|inbox)\b")
_WHATSAPP = re.compile(r"\bwhatsapp\b")
_TELEGRAM = re.compile(r"\btelegram\b")
_MESSAGES = re.compile(
    r"\b(?:messages?|mensagens?|chat|chats|conversa|conversas|mention(?:ed)?|mencionou|said|"
    r"told|wrote|disse|escreveu|replied|respondeu|anyone|anybody|someone|alguem)\b"
)


def sources_needed(question: str, *, owner_data: bool, agenda: bool) -> tuple[SourceKind, ...]:
    """The sources a question about the owner's own life can only be answered from.

    `owner_data` says the question is about the owner's data at all (a general question needs no
    source, whatever words it uses: "explain how the Gregorian calendar works" is not a calendar
    question). `agenda` is the plan's calendar flag. A question that names Gmail, WhatsApp or
    Telegram needs that one; one that only talks about messages needs any message source."""
    if not owner_data:
        return ()
    folded = fold(question)
    found: list[SourceKind] = []
    if agenda:
        found.append(SourceKind.CALENDAR)
    named = False
    for kind, pattern in (
        (SourceKind.EMAIL, _GMAIL),
        (SourceKind.WHATSAPP, _WHATSAPP),
        (SourceKind.TELEGRAM, _TELEGRAM),
    ):
        if pattern.search(folded):
            found.append(kind)
            named = True
    if not named and not agenda and _MESSAGES.search(folded):
        found.append(SourceKind.MESSAGES)
    return tuple(found)


class SourceStatusReader:
    """Reads the owner's connections and says which sources are ready."""

    def __init__(
        self, store: Store, *, calendar_providers: Collection[str] = CALENDAR_PROVIDERS
    ) -> None:
        self._store = store
        self._calendar = frozenset(calendar_providers)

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
        # Any message source: every connection that is not a calendar and not the control chat.
        return provider not in self._calendar and provider != TELEGRAM_PROVIDER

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


# --- the fixed replies ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Subject:
    """How a sentence names one source: English, Portuguese, and the agreement it needs."""

    en: str
    pt: str
    plural: bool = False
    feminine: bool = False
    # The sentence that connects it, English and Portuguese.
    connect_en: str = f"Run {ADVANCED_COMMAND} to connect it."
    connect_pt: str = f"Corre {ADVANCED_COMMAND} para o ligar."


_SUBJECTS = {
    SourceKind.CALENDAR: _Subject("Your Google Calendar", "O teu Google Calendar"),
    SourceKind.EMAIL: _Subject("Your Gmail", "O teu Gmail"),
    SourceKind.WHATSAPP: _Subject(
        "Your WhatsApp chats",
        "As tuas conversas do WhatsApp",
        plural=True,
        feminine=True,
        connect_en=f"Run {WHATSAPP_COMMAND}, then `uv run pa connect whatsapp`.",
        connect_pt=f"Corre {WHATSAPP_COMMAND}, depois `uv run pa connect whatsapp`.",
    ),
    SourceKind.TELEGRAM: _Subject(
        "Telegram",
        "O Telegram",
        connect_en=f"Run {TELEGRAM_COMMAND} to connect it.",
        connect_pt=f"Corre {TELEGRAM_COMMAND} para o ligar.",
    ),
    SourceKind.MESSAGES: _Subject(
        "Your message sources",
        "As tuas fontes de mensagens",
        plural=True,
        feminine=True,
        connect_en=f"Run {ADVANCED_COMMAND} to connect Gmail, or {WHATSAPP_COMMAND} for WhatsApp.",
        connect_pt=f"Corre {ADVANCED_COMMAND} para ligar o Gmail, ou {WHATSAPP_COMMAND} para o "
        "WhatsApp.",
    ),
}


def notice(report: SourceReport, language: str) -> str | None:
    """The reply that names a source that is not ready and says what to do next, or None when it
    is ready. Fixed text: nothing of the question or the owner's data is in it."""
    if report.ready:
        return None
    pt = language == "pt"
    subject = _SUBJECTS[report.kind]
    name = subject.pt if pt else subject.en
    resume = f"/resume {report.connection_id}"
    if report.state is SourceState.PAUSED:
        if pt:
            verb = "estão em pausa" if subject.plural else "está em pausa"
            back = "as voltar a ligar" if subject.feminine else "o voltar a ligar"
            return f"{name} {verb}. Envia {resume} para {back}."
        verb = "are paused" if subject.plural else "is paused"
        return f"{name} {verb}. Send {resume} to turn {'them' if subject.plural else 'it'} back on."
    if report.state is SourceState.NOT_SYNCED:
        if pt:
            verb = (
                "estão ligadas, mas ainda não sincronizaram"
                if subject.feminine and subject.plural
                else "está ligado, mas ainda não sincronizou"
            )
            return (
                f"{name} {verb}. A sincronização corre enquanto `john run` estiver a correr; "
                "pergunta outra vez daqui a pouco."
            )
        verb = (
            "are connected but haven't synced yet"
            if subject.plural
            else "is connected but hasn't synced yet"
        )
        return (
            f"{name} {verb}. Syncing runs while `john run` is running; ask again in a few minutes."
        )
    if report.kind is SourceKind.MESSAGES:
        # Nothing is connected at all, so the sentence is about the whole family of sources.
        return (
            f"Ainda não tens nenhuma fonte de mensagens ligada. {subject.connect_pt}"
            if pt
            else f"No message source is connected yet. {subject.connect_en}"
        )
    if pt:
        verb = "ainda não estão ligadas" if subject.plural else "ainda não está ligado"
        return f"{name} {verb}. {subject.connect_pt}"
    verb = "aren't connected yet" if subject.plural else "isn't connected yet"
    return f"{name} {verb}. {subject.connect_en}"


def notices(reports: Sequence[SourceReport], language: str) -> str:
    """The notices of several sources, one per line, in the order asked."""
    lines = [text for r in reports if (text := notice(r, language)) is not None]
    return "\n".join(lines)


__all__ = [
    "CALENDAR_PROVIDERS",
    "SourceKind",
    "SourceReport",
    "SourceState",
    "SourceStatusReader",
    "notice",
    "notices",
    "sources_needed",
]
