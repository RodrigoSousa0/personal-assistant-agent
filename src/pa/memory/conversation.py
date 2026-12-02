"""The owner's conversation with John AI, kept in the context database (D4.11, migration 025).

Every message the owner types in the control chat is stored twice, in one writer transaction: as
an owner-command source event (the path `/correct` uses, so a fact the owner states can cite it and
erasing the event erases the text) and as an 'owner' turn row. John's reply is an 'assistant' turn
linked to the message it answers. A reply is model output: it is never evidence, so nothing here
returns it as support, and `live_cited` drops a reply whose own sources have since been erased
or retracted rather than replaying it.

Retrieval is owner-scoped and code-built: the newest turns of a session, and the owner turns whose
words match a new message (SQLite FTS5 over the owner turns only; the match expression is built
from alphanumeric words only, so owner text cannot inject FTS syntax). A past session stays
retrievable; `/new` only changes which turns count as "recent".

No model, network or file I/O happens in these methods. Question and reply text is returned to the
caller and is never logged here.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from pa.core.canonical import content_hash, stable_key
from pa.core.clock import OWNER_TIMEZONE, Clock, ensure_utc
from pa.core.ids import ConnectionId, EventId, JobId, new_id
from pa.core.models import (
    LOCAL_OWNER_CONNECTION_ID,
    LOCAL_OWNER_PRINCIPAL,
    LOCAL_OWNER_PROVIDER,
    OWNER_COMMAND_PROVIDER_PREFIX,
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    Job,
    JobKind,
    JobState,
    OwnerInterface,
    RetentionState,
    RevisionAuthority,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text, to_text
from pa.db.jobs import JobRepository
from pa.db.retention import Swept, _after_commit, _erase_one  # pyright: ignore[reportPrivateUsage]
from pa.db.store import Store
from pa.memory.evidence import require_owner_channel

MAX_TURN_CHARS = 4096
MAX_SEARCH_TERMS = 6
MAX_RECENT = 12
MAX_RELATED = 8
MAX_UNANSWERED = 50
# The most references one reply may list. It has to hold everything a turn can show the model
# (the pack plus the lines of its tool results): at 32 a turn that read a busy month kept the
# newest 32 and dropped the pack's notes, so forgetting such a note left John's reply in place.
MAX_CITED = 256
MAX_CITED_CHARS = 200
# Set in a reply's plan when the turn used more references than `MAX_CITED`. No later forget
# could find such a reply through the ones that were left out, so its text is not kept.
CITED_TRUNCATED = "cited_truncated"
ERASED_TEXT = "[erased]"
# The kinds of source a reply may cite: exactly the ones `live_cited` can check. A reply that cited
# anything else could never be shown to still exist, so it is refused when it is written.
CITED_KINDS = frozenset({"event", "obligation", "fact", "note", "reference", "mcp_call"})


def check_cited(cited: tuple[str, ...]) -> None:
    """Refuse a reply's reference list that is too long, has an empty or oversized reference, or
    names a kind of source `live_cited` cannot check (fail closed, on the write side)."""
    if len(cited) > MAX_CITED or any(not c or len(c) > MAX_CITED_CHARS for c in cited):
        raise PaError(ErrorCategory.INVALID_INPUT, "a reply cites too many or invalid sources")
    if any(c.partition(":")[0] not in CITED_KINDS for c in cited):
        raise PaError(ErrorCategory.INVALID_INPUT, "a reply cites a kind of source it cannot track")


def _storable(
    text: str, cited: tuple[str, ...], plan: dict[str, object] | None
) -> tuple[str, tuple[str, ...], dict[str, object] | None]:
    """What is stored for a reply: the reply, or the erased placeholder when its plan says the
    reference list was cut (`CITED_TRUNCATED`). The erasure triggers find a reply through the
    references it lists, so one that is missing some could keep a forgotten source's text."""
    if plan is not None and plan.get(CITED_TRUNCATED):
        return ERASED_TEXT, (), {"outcome": "erased", "reason": CITED_TRUNCATED}
    return text, cited, plan


CHAT_PROVIDER_PREFIX = f"{OWNER_COMMAND_PROVIDER_PREFIX}chat:"
_SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
# Words that match nearly every past message add noise, not relevance (English and Portuguese).
_STOPWORDS = frozenset(
    re.findall(
        r"\S+",
        """the and for are but not you your with from that this what when where who which how why
    have has had was were will would could should can did does about into than then them they
    there their our out any all one just also over some more most very much many too
    que para com uma uns umas dos das nos nas por mais como mas foi são era tem têm seu sua
    meu minha qual quando onde quem quê tudo isso isto esse essa este esta ele ela eles elas
    mim ainda sobre entre até depois antes já só também""",
    )
)

OWNER = "owner"
ASSISTANT = "assistant"
CLI_CHAT_ID = "john-cli"  # the resource of the owner's terminal messages; not a Telegram chat
APP_CHAT_ID = "john-app"  # the resource of the owner's messages from the John AI app (AD-38 R1)


def interface_of(resource_id: str) -> OwnerInterface:
    """The interface an owner turn came from, read from its `source_events.resource_id` (AD-38
    R1). The terminal and the app each store their turns under one fixed resource; every other
    value is the paired Telegram control chat, whose ID is numeric, so neither fixed resource can
    collide with it. The match is exact: the resource is written by code, never typed by anyone.
    A reply's interface is its question's."""
    if resource_id == CLI_CHAT_ID:
        return OwnerInterface.TERMINAL
    if resource_id == APP_CHAT_ID:
        return OwnerInterface.APP
    return OwnerInterface.TELEGRAM


# The transport message IDs the app server builds (AD-38 D2). Written by code from the session,
# never by a request field, so the shape of an ID is how a turn's origin is read back.
API_APP_PREFIX = "app:"
API_TERMINAL_PREFIX = "terminal:"
LAN_APP_PREFIX = "app:lan:"
_UUID_LENGTH = 36
_UUID_DASHES = (8, 13, 18, 23)
_LOWER_HEX = frozenset("0123456789abcdef")
# The same shape as SQL: `app:` and a 36-character lowercase UUID (GLOB is case-sensitive).
_UUID_GLOB = "-".join(["[0-9a-f]" * n for n in (8, 4, 4, 4, 12)])
_LOOPBACK_APP_SQL = (
    f"(substr(o.provider_message_id, 1, {len(API_APP_PREFIX)}) = '{API_APP_PREFIX}'"
    f" AND o.provider_message_id GLOB '{API_APP_PREFIX}{_UUID_GLOB}')"
)
# An app turn that is not loopback-shaped (a `lan` turn, or any shape this code does not know) is
# left out of the owner-facts pass and the skill learner: text that came over plain HTTP is not
# learned from (AD-38 N1). Fail closed: only the exact loopback shape passes.
_NOT_LAN_SQL = (
    "NOT EXISTS (SELECT 1 FROM source_events x WHERE x.owner_id = o.owner_id"  # noqa: S608  # fixed fragments and constants only
    f" AND x.event_id = o.event_id AND x.resource_id = '{APP_CHAT_ID}'"
    f" AND NOT {_LOOPBACK_APP_SQL})"
)


def _is_uuid_shape(text: str) -> bool:
    return len(text) == _UUID_LENGTH and all(
        (c == "-") if i in _UUID_DASHES else (c in _LOWER_HEX) for i, c in enumerate(text)
    )


@dataclass(frozen=True, slots=True)
class Turn:
    seq: int
    session_id: str
    role: str
    text: str
    created_at: datetime
    event_id: EventId | None = None
    provider_message_id: str | None = None
    reply_to_seq: int | None = None
    cited: tuple[str, ...] = ()
    plan: dict[str, object] | None = None
    # Filled by the readers that join `source_events` (`unanswered`, `expired_unanswered` and the
    # API readers); None for one that did not. Left out of equality so a turn compares as before.
    resource_id: str | None = field(default=None, compare=False)
    connection_id: str | None = field(default=None, compare=False)

    @property
    def turn_id(self) -> str:
        return f"turn_{self.seq}"

    @property
    def interface(self) -> OwnerInterface | None:
        """Which interface asked, or None when the reader did not join the event (such a turn is
        never sent anywhere: fail closed)."""
        return None if self.resource_id is None else interface_of(self.resource_id)


def turn_origin(turn: Turn) -> str | None:
    """`"loopback"`, `"lan"` or None (a Telegram turn, or one whose reader did not join).

    An app turn is loopback only when its transport ID is `app:` and a 36-character lowercase
    UUID; any other shape (`app:lan:...`, a wrong length, uppercase) is `lan`, so a parse that
    fails closes the turn to writes. A terminal turn is loopback."""
    interface = turn.interface
    if interface is OwnerInterface.TERMINAL:
        return "loopback"
    if interface is not OwnerInterface.APP:
        return None
    pmid = turn.provider_message_id or ""
    if pmid.startswith(API_APP_PREFIX) and _is_uuid_shape(pmid[len(API_APP_PREFIX) :]):
        return "loopback"
    return "lan"


@dataclass(frozen=True, slots=True)
class Exchange:
    """An owner message and John's reply to it, if one was recorded."""

    owner: Turn
    reply: Turn | None


@dataclass(frozen=True, slots=True)
class TurnView:
    """An owner turn joined to its event (so it knows its interface) and its reply, if any."""

    owner: Turn
    reply: Turn | None


class QuestionResult(StrEnum):
    """What `record_interface_question` decided, by explicit reads and never by an error's
    category (`_insert_owner_turn` raises `INVALID_INPUT` for a conflict and for an erased
    message alike)."""

    STORED = "stored"
    EXISTING = "existing"  # the same question, stored before: a replay, never counted
    CONFLICT = "conflict"  # the message ID was used for other text
    ERASED = "erased"  # the message was forgotten since
    PAUSED = "paused"  # the control connection is not active
    MOVED = "moved"  # its generation changed between the read and the transaction
    HOURLY_CAP = "hourly_cap"
    INTERFACE_CAP = "interface_cap"
    QUEUE_FULL = "queue_full"


@dataclass(frozen=True, slots=True)
class QuestionCaps:
    """The limits a stored app or terminal question is checked against, all read from the
    database inside the writer transaction that stores it: `per_hour` owner questions in
    `cap_window` (any interface), half of that for the app and the terminal together, and at
    most `queue_max` of their questions waiting newer than `queue_window`."""

    per_hour: int
    cap_window: timedelta
    queue_window: timedelta
    queue_max: int
    now: datetime


@dataclass(frozen=True, slots=True)
class QuestionOutcome:
    result: QuestionResult
    turn: Turn | None = None


def _turn(row: sqlite3.Row) -> Turn:
    plan = None if row["plan_json"] is None else json.loads(row["plan_json"])
    return Turn(
        seq=row["seq"],
        session_id=row["session_id"],
        role=row["role"],
        text=row["text"],
        created_at=from_text(row["created_at"]),
        event_id=None if row["event_id"] is None else EventId(row["event_id"]),
        provider_message_id=row["provider_message_id"],
        reply_to_seq=row["reply_to_seq"],
        cited=tuple(json.loads(row["cited_json"])) if row["cited_json"] else (),
        plan=plan if isinstance(plan, dict) else None,
        resource_id=row["resource_id"] if "resource_id" in row.keys() else None,  # noqa: SIM118 - sqlite3.Row has no `in`
        connection_id=row["connection_id"] if "connection_id" in row.keys() else None,  # noqa: SIM118 - sqlite3.Row has no `in`
    )


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[^\W_]{3,40}", text.casefold()) if w not in _STOPWORDS]


def recall_terms(text: str) -> tuple[str, ...]:
    """The words the log searches `text` by: its own term builder, distinct and in order, before
    the cap. A caller that has to tell "no searchable words" from "nothing matched" (the chat
    pack's earlier lane) reads them here instead of building a second reader."""
    return tuple(dict.fromkeys(_words(text)))


class ConversationLog:
    def __init__(self, store: Store, clock: Clock) -> None:
        self._store = store
        self._clock = clock

    # --- sessions --------------------------------------------------------------------------

    def start_session(self, ctx: TrustedContext) -> str:
        """`/new`: begin a fresh session. Earlier turns stay stored and retrievable; only the
        "recent turns" window restarts. The new session is current at once, so it survives a
        restart before the next message."""
        require_owner_channel(ctx)
        with self._store.writer.transaction() as conn:
            return self._new_session(conn, ctx)

    def current_session(self, ctx: TrustedContext) -> str | None:
        with self._store.db.reader() as conn:
            return self._latest_session(conn, ctx)

    @staticmethod
    def _latest_session(conn: sqlite3.Connection, ctx: TrustedContext) -> str | None:
        row = conn.execute(
            "SELECT session_id FROM conversation_sessions WHERE owner_id = ?"
            " ORDER BY seq DESC LIMIT 1",
            (ctx.owner_id,),
        ).fetchone()
        return None if row is None else row["session_id"]

    def _new_session(self, conn: sqlite3.Connection, ctx: TrustedContext) -> str:
        session_id = new_id("sess")
        conn.execute(
            "INSERT INTO conversation_sessions (owner_id, session_id, started_at) VALUES (?, ?, ?)",
            (ctx.owner_id, session_id, to_text(self._clock.now())),
        )
        return session_id

    # --- writing ---------------------------------------------------------------------------

    def record_owner_message(
        self,
        ctx: TrustedContext,
        *,
        connection_id: str,
        chat_id: str,
        provider_message_id: str,
        text: str,
        session_id: str | None = None,
        sent_at: datetime | None = None,
    ) -> Turn:
        """Store the message as an owner-command event and an owner turn, atomically, in the
        current session (or `session_id` when given). The same transport message stored again
        returns the turn it already has; the same message ID with other text, or a message that
        was erased since, is refused rather than stored again.

        `sent_at` is when the transport says the owner sent it. The turn is dated by it (clamped
        to now, never later), so "today" in a question is the day it was asked and not the day it
        was processed. Without it the turn is dated by the time it was stored."""
        event, at = self._owner_event(
            ctx,
            connection_id=connection_id,
            chat_id=chat_id,
            provider_message_id=provider_message_id,
            text=text,
            session_id=session_id,
            sent_at=sent_at,
        )
        with self._store.writer.transaction() as conn:
            return self._insert_owner_turn(
                conn, ctx, event, text, provider_message_id, session_id, at
            )

    def record_exchange(
        self,
        ctx: TrustedContext,
        *,
        connection_id: str,
        chat_id: str,
        provider_message_id: str,
        text: str,
        reply: str,
        sent_at: datetime | None = None,
        cited: tuple[str, ...] = (),
        plan: dict[str, object] | None = None,
    ) -> tuple[Turn, Turn]:
        """Store the owner's message and John's reply to it in ONE writer transaction.

        For a question that was answered before it was stored (the John AI CLI composes first):
        no reader, and in particular no running `pa run`, can see the question without its
        reply, so nothing is ever left unanswered. Both rows exist or neither does. Refuses what
        `record_owner_message` and `record_reply` refuse; an already stored message ID returns
        its turn and raises, because a reply to a stored message is not this method's to add."""
        if not reply.strip() or "\x00" in reply:
            raise PaError(ErrorCategory.INVALID_INPUT, "a reply has text")
        check_cited(cited)
        reply, cited, plan = _storable(reply, cited, plan)
        event, at = self._owner_event(
            ctx,
            connection_id=connection_id,
            chat_id=chat_id,
            provider_message_id=provider_message_id,
            text=text,
            session_id=None,
            sent_at=sent_at,
        )
        with self._store.writer.transaction() as conn:
            existing = conn.execute(
                "SELECT 1 FROM conversation_turns WHERE owner_id = ? AND event_id = ?",
                (ctx.owner_id, event.event_id),
            ).fetchone()
            if existing is not None:
                raise PaError(ErrorCategory.AMBIGUOUS, "this message was already stored")
            owner_turn = self._insert_owner_turn(
                conn, ctx, event, text, provider_message_id, None, at
            )
            cursor = conn.execute(
                "INSERT INTO conversation_turns (owner_id, session_id, role, text, reply_to_seq,"
                " cited_json, plan_json, created_at) VALUES (?, ?, 'assistant', ?, ?, ?, ?, ?)",
                (
                    ctx.owner_id,
                    owner_turn.session_id,
                    reply[:MAX_TURN_CHARS],
                    owner_turn.seq,
                    json.dumps(list(cited)),
                    None if plan is None else json.dumps(plan, sort_keys=True),
                    to_text(self._clock.now()),
                ),
            )
            row = conn.execute(
                "SELECT * FROM conversation_turns WHERE seq = ?", (cursor.lastrowid,)
            ).fetchone()
        return owner_turn, _turn(row)

    def _owner_event(
        self,
        ctx: TrustedContext,
        *,
        connection_id: str,
        chat_id: str,
        provider_message_id: str,
        text: str,
        session_id: str | None,
        sent_at: datetime | None,
    ) -> tuple[SourceEvent, datetime]:
        """The validated owner-command event for a message, and when it is dated."""
        if (
            not text.strip()
            or len(text) > MAX_TURN_CHARS
            or "\x00" in text
            or not provider_message_id
            or (session_id is not None and not _SESSION_ID.fullmatch(session_id))
        ):
            raise PaError(ErrorCategory.INVALID_INPUT, "the message is empty, too long or invalid")
        digest = stable_key("owner_chat", ctx.owner_id, connection_id, provider_message_id)[:32]
        event_id = EventId(f"evt_ownerchat_{digest}")
        connection = self._store.connections.get_connection(ctx, ConnectionId(connection_id))
        if connection is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the control connection is unavailable")
        observed = self._clock.now()
        at = observed if sent_at is None else min(ensure_utc(sent_at), observed)
        event = SourceEvent(
            event_id=event_id,
            owner_id=ctx.owner_id,
            connection_id=connection.connection_id,
            connection_generation=connection.generation,
            provider_id=f"{CHAT_PROVIDER_PREFIX}{digest}",
            revision="1",
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=EventKind.MESSAGE,
            provider_principal=connection.provider_principal,
            resource_id=chat_id,
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=(
                    AnchorProvenance.TRANSPORT_RECEIVED
                    if sent_at is None
                    else AnchorProvenance.PROVIDER_TIMESTAMP
                ),
                at=at,
                zone=OWNER_TIMEZONE,
            ),
            observed_at=observed,
            content_hash=content_hash(text),
        )
        return event, at

    def _insert_owner_turn(
        self,
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        event: SourceEvent,
        text: str,
        provider_message_id: str,
        session_id: str | None,
        at: datetime,
    ) -> Turn:
        event_id = event.event_id
        existing = conn.execute(
            "SELECT * FROM conversation_turns WHERE owner_id = ? AND event_id = ?",
            (ctx.owner_id, event_id),
        ).fetchone()
        if existing is not None:
            if existing["text"] != text:
                raise PaError(
                    ErrorCategory.INVALID_INPUT,
                    "this message ID was already used for different text",
                )
            return _turn(existing)
        self._store.events.record_owner_command_event(conn, ctx, event, text)
        stored = conn.execute(
            "SELECT retention FROM source_events WHERE owner_id = ? AND event_id = ?",
            (ctx.owner_id, event_id),
        ).fetchone()
        if stored is None or stored["retention"] != RetentionState.RETAINED.value:
            # A redelivery of a message the owner had erased must not bring its text back.
            raise PaError(ErrorCategory.INVALID_INPUT, "this message was erased")
        # Like a correction, the message must never be triaged as source content: a cancelled
        # job with the dedupe key it would use keeps materialisation from making a runnable one.
        JobRepository.insert_job(
            conn,
            Job(
                job_id=JobId(new_id("job")),
                owner_id=ctx.owner_id,
                kind=JobKind.TRIAGE_SOURCE_EVENT,
                dedupe_key=stable_key(
                    JobKind.TRIAGE_SOURCE_EVENT,
                    ctx.owner_id,
                    event.connection_id,
                    event.provider_id,
                    event.revision,
                ),
                source_event_id=event.event_id,
                connection_id=event.connection_id,
                connection_generation=event.connection_generation,
                run_at=at,
                state=JobState.CANCELLED,
                created_at=at,
            ),
        )
        if session_id is None:
            session_id = self._latest_session(conn, ctx) or self._new_session(conn, ctx)
        else:
            conn.execute(
                "INSERT OR IGNORE INTO conversation_sessions (owner_id, session_id, started_at)"
                " VALUES (?, ?, ?)",
                (ctx.owner_id, session_id, to_text(at)),
            )
        cursor = conn.execute(
            "INSERT INTO conversation_turns (owner_id, session_id, role, text, event_id,"
            " provider_message_id, created_at) VALUES (?, ?, 'owner', ?, ?, ?, ?)",
            (ctx.owner_id, session_id, text, event_id, provider_message_id, to_text(at)),
        )
        row = conn.execute(
            "SELECT * FROM conversation_turns WHERE seq = ?", (cursor.lastrowid,)
        ).fetchone()
        return _turn(row)

    def record_reply(
        self,
        ctx: TrustedContext,
        owner_turn: Turn,
        text: str,
        *,
        cited: tuple[str, ...] = (),
        plan: dict[str, object] | None = None,
    ) -> Turn | None:
        """Store John's reply to `owner_turn` (clipped to the turn cap); None when that turn
        already has a reply or is not this owner's. `cited` names what the reply was built from
        (`event:`, `obligation:`, `fact:`, `note:`, `reference:` references) so `live_cited`
        can drop it later.

        A reply whose plan says its reference list was cut (`CITED_TRUNCATED`) is stored as the
        erased placeholder: the triggers erase a reply through the references it lists, so one
        that is missing some could keep a forgotten source's text. The caller still has the text
        and delivers it; only the stored copy and its replay to the model are given up."""
        if not text.strip() or "\x00" in text:
            raise PaError(ErrorCategory.INVALID_INPUT, "a reply has text")
        check_cited(cited)
        text, cited, plan = _storable(text, cited, plan)
        with self._store.writer.transaction() as conn:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO conversation_turns (owner_id, session_id, role, text,"
                " reply_to_seq, cited_json, plan_json, created_at)"
                " SELECT owner_id, session_id, 'assistant', ?, seq, ?, ?, ? FROM conversation_turns"
                " WHERE owner_id = ? AND seq = ? AND role = 'owner'",
                (
                    text[:MAX_TURN_CHARS],
                    json.dumps(list(cited)),
                    None if plan is None else json.dumps(plan, sort_keys=True),
                    to_text(self._clock.now()),
                    ctx.owner_id,
                    owner_turn.seq,
                ),
            )
            if cursor.rowcount != 1:
                return None
            row = conn.execute(
                "SELECT * FROM conversation_turns WHERE seq = ?", (cursor.lastrowid,)
            ).fetchone()
        return _turn(row)

    def erase_reply(self, ctx: TrustedContext, owner_turn: Turn) -> bool:
        """Replace John's reply to `owner_turn` with the placeholder an erased source leaves
        (the question stays answered). For a reply whose source went away while it was being
        written; the triggers in migration 025 cover the sources that go later."""
        with self._store.writer.transaction() as conn:
            cursor = conn.execute(
                "UPDATE conversation_turns SET text = '[erased]', cited_json = '[]',"
                " plan_json = '{\"outcome\":\"erased\"}' WHERE owner_id = ? AND role = 'assistant'"
                " AND reply_to_seq = ?",
                (ctx.owner_id, owner_turn.seq),
            )
        return cursor.rowcount == 1

    # --- reading ---------------------------------------------------------------------------

    def recent(
        self, ctx: TrustedContext, session_id: str, limit: int, *, before_seq: int | None = None
    ) -> tuple[Exchange, ...]:
        """The newest `limit` (at most MAX_RECENT) exchanges of a session before `before_seq`,
        oldest first."""
        limit = max(0, min(limit, MAX_RECENT))
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT o.seq FROM conversation_turns o WHERE o.owner_id = ? AND o.session_id = ?"
                " AND o.role = 'owner' AND o.seq < ? ORDER BY o.seq DESC LIMIT ?",
                (
                    ctx.owner_id,
                    session_id,
                    before_seq if before_seq is not None else 1 << 62,
                    limit,
                ),
            ).fetchall()
            return self._pairs(conn, ctx, sorted(r["seq"] for r in rows))

    def related(
        self,
        ctx: TrustedContext,
        text: str,
        limit: int,
        *,
        exclude: frozenset[int] = frozenset(),
        before_seq: int | None = None,
    ) -> tuple[Exchange, ...]:
        """Past owner messages whose words overlap `text`, best first, from any session. Only
        owner turns are indexed, so John's replies are never found on their own."""
        terms = list(recall_terms(text))[:MAX_SEARCH_TERMS]
        limit = min(limit, MAX_RELATED)
        if not terms or limit < 1:
            return ()
        # Alphanumeric words only, each quoted: FTS operators, column filters and NEAR() in the
        # owner's text stay literal strings.
        expression = " OR ".join(f'"{term}"' for term in terms)
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT t.seq FROM conversation_turns_fts f JOIN conversation_turns t"
                " ON t.seq = f.rowid WHERE conversation_turns_fts MATCH ? AND t.owner_id = ?"
                " AND t.role = 'owner' AND t.seq < ? ORDER BY bm25(conversation_turns_fts),"
                " t.seq DESC LIMIT ?",
                (
                    expression,
                    ctx.owner_id,
                    before_seq if before_seq is not None else 1 << 62,
                    limit + len(exclude),
                ),
            ).fetchall()
            seqs = [r["seq"] for r in rows if r["seq"] not in exclude][:limit]
            return self._pairs(conn, ctx, seqs)

    # --- the owner-facts pass (D4.17f) ------------------------------------------------------

    def facts_pending(
        self, ctx: TrustedContext, *, since: datetime, limit: int = 1
    ) -> tuple[Turn, ...]:
        """The owner's own chat messages, answered, newer than `since`, whose facts the background
        pass has not read yet, oldest first. Only owner turns of the control chat are ever here
        (a source message is not a conversation turn), and a message whose source event was erased
        or retracted is not (its turn is deleted with it, and a retraction hides it). The mark
        lives in the reply's plan (`owner_facts`), so no schema changes and a message is read
        once."""
        require_owner_channel(ctx)
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT o.* FROM conversation_turns o JOIN conversation_turns a"  # noqa: S608  # fixed fragments only
                " ON a.owner_id = o.owner_id AND a.reply_to_seq = o.seq AND a.role = 'assistant'"
                " WHERE o.owner_id = ? AND o.role = 'owner' AND o.event_id IS NOT NULL"
                " AND o.created_at >= ? AND json_extract(a.plan_json, '$.owner_facts') IS NULL"
                f" AND {_NOT_LAN_SQL}"
                " AND COALESCE(json_extract(a.plan_json, '$.outcome'), '') <> 'erased'"
                # A turn in which the chat model already handled memory is not read again, and
                # neither is anything the owner said before a forget (it could save the forgotten
                # text again): the trace holds tool names only, `forgot` is a flag.
                " AND NOT EXISTS (SELECT 1 FROM json_each(a.plan_json, '$.tool_trace') j"
                " WHERE json_extract(j.value, '$[0]') = 'memory')"
                " AND NOT EXISTS (SELECT 1 FROM conversation_turns f WHERE f.owner_id = o.owner_id"
                " AND f.role = 'assistant' AND f.reply_to_seq >= o.seq"
                " AND json_extract(f.plan_json, '$.forgot') = 1)"
                " AND EXISTS (SELECT 1 FROM source_events e WHERE e.owner_id = o.owner_id"
                " AND e.event_id = o.event_id AND e.retention = ? AND NOT EXISTS ("
                " SELECT 1 FROM source_retractions r WHERE r.owner_id = e.owner_id"
                " AND r.event_id = e.event_id))"
                " ORDER BY o.seq LIMIT ?",
                (
                    ctx.owner_id,
                    to_text(ensure_utc(since)),
                    RetentionState.RETAINED.value,
                    max(1, min(limit, MAX_RECENT)),
                ),
            ).fetchall()
        return tuple(_turn(row) for row in rows)

    def facts_mark(
        self,
        ctx: TrustedContext,
        owner_turn: Turn,
        *,
        state: str,
        saved: int = 0,
        updated: int = 0,
        evicted: int = 0,
        skipped: int = 0,
        reason: str | None = None,
    ) -> bool:
        """Mark the reply to `owner_turn` as read by the pass (`done` or `failed`), with counts, a
        fixed `reason` code (`budget_exhausted`, `verifier_failed`, `given_up`) and the time, never
        any text. False when the turn has no reply any more."""
        require_owner_channel(ctx)
        mark = json.dumps(
            {
                "state": state,
                "saved": saved,
                "updated": updated,
                "evicted": evicted,
                "skipped": skipped,
                "reason": reason,
                "at": to_text(ensure_utc(self._clock.now())),
            },
            sort_keys=True,
        )
        with self._store.writer.transaction() as conn:
            cursor = conn.execute(
                "UPDATE conversation_turns SET plan_json = json_set(COALESCE(plan_json, '{}'),"
                " '$.owner_facts', json(?)) WHERE owner_id = ? AND role = 'assistant'"
                " AND reply_to_seq = ?",
                (mark, ctx.owner_id, owner_turn.seq),
            )
        return cursor.rowcount == 1

    def facts_unmark(self, ctx: TrustedContext, owner_turn: Turn) -> bool:
        """Take back an `attempting` mark so the message is read again (the model was down)."""
        require_owner_channel(ctx)
        with self._store.writer.transaction() as conn:
            cursor = conn.execute(
                "UPDATE conversation_turns SET plan_json = json_remove(plan_json, '$.owner_facts')"
                " WHERE owner_id = ? AND role = 'assistant' AND reply_to_seq = ?"
                " AND json_extract(plan_json, '$.owner_facts.state') = 'attempting'",
                (ctx.owner_id, owner_turn.seq),
            )
        return cursor.rowcount == 1

    def facts_reads_since(self, ctx: TrustedContext, since: datetime) -> int:
        """How many messages the pass read since `since`: its share of the day's model work."""
        require_owner_channel(ctx)
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM conversation_turns WHERE owner_id = ? AND role = 'assistant'"
                " AND json_extract(plan_json, '$.owner_facts.at') >= ?",
                (ctx.owner_id, to_text(ensure_utc(since))),
            ).fetchone()
        return int(row[0])

    # --- the skill learner (D4.17j) ---------------------------------------------------------

    def learn_turns(self, ctx: TrustedContext, *, since: datetime, limit: int) -> tuple[Turn, ...]:
        """The owner's own answered chat messages newer than `since`, oldest first, that the
        skill learner may read: the newest `limit` of them. A turn is left out when its reply
        says third-party text entered it (`tainted`), when it was erased, expired or never really
        answered, and when its source event was erased or retracted. The words are the owner's;
        nothing from a source event or another chat is ever here."""
        require_owner_channel(ctx)
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT o.* FROM conversation_turns o JOIN conversation_turns a"  # noqa: S608  # fixed fragments only
                " ON a.owner_id = o.owner_id AND a.reply_to_seq = o.seq AND a.role = 'assistant'"
                " WHERE o.owner_id = ? AND o.role = 'owner' AND o.event_id IS NOT NULL"
                " AND o.created_at >= ?"
                f" AND {_NOT_LAN_SQL}"
                " AND COALESCE(json_extract(a.plan_json, '$.outcome'), '')"
                " NOT IN ('erased', 'expired', 'unreliable')"
                " AND json_extract(a.plan_json, '$.tainted') = 0"  # the key must be there
                " AND EXISTS (SELECT 1 FROM source_events e WHERE e.owner_id = o.owner_id"
                " AND e.event_id = o.event_id AND e.retention = ? AND NOT EXISTS ("
                " SELECT 1 FROM source_retractions r WHERE r.owner_id = e.owner_id"
                " AND r.event_id = e.event_id))"
                " ORDER BY o.seq DESC LIMIT ?",
                (
                    ctx.owner_id,
                    to_text(ensure_utc(since)),
                    RetentionState.RETAINED.value,
                    max(1, limit),
                ),
            ).fetchall()
        return tuple(_turn(row) for row in reversed(rows))

    def learn_mark(
        self, ctx: TrustedContext, owner_turn: Turn, *, state: str, learned: int = 0
    ) -> bool:
        """Mark the reply to `owner_turn` as the point where the learner last looked (`attempting`,
        `done`, `failed` or `skipped`), with a time and a count, never any text. False when the
        turn has no reply any more."""
        require_owner_channel(ctx)
        mark = json.dumps(
            {"state": state, "learned": learned, "at": to_text(ensure_utc(self._clock.now()))},
            sort_keys=True,
        )
        with self._store.writer.transaction() as conn:
            cursor = conn.execute(
                "UPDATE conversation_turns SET plan_json = json_set(COALESCE(plan_json, '{}'),"
                " '$.skill_learner', json(?)) WHERE owner_id = ? AND role = 'assistant'"
                " AND reply_to_seq = ?",
                (mark, ctx.owner_id, owner_turn.seq),
            )
        return cursor.rowcount == 1

    def learn_unmark(self, ctx: TrustedContext, owner_turn: Turn) -> bool:
        """Take back an `attempting` mark (the model was down): the look did not happen."""
        require_owner_channel(ctx)
        with self._store.writer.transaction() as conn:
            cursor = conn.execute(
                "UPDATE conversation_turns SET plan_json = json_remove(plan_json,"
                " '$.skill_learner') WHERE owner_id = ? AND role = 'assistant'"
                " AND reply_to_seq = ? AND json_extract(plan_json, '$.skill_learner.state')"
                " = 'attempting'",
                (ctx.owner_id, owner_turn.seq),
            )
        return cursor.rowcount == 1

    def learn_last_look(self, ctx: TrustedContext) -> datetime | None:
        """When the learner last looked at the conversation (any mark), or None."""
        require_owner_channel(ctx)
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT MAX(json_extract(plan_json, '$.skill_learner.at')) FROM conversation_turns"
                " WHERE owner_id = ? AND role = 'assistant'",
                (ctx.owner_id,),
            ).fetchone()
        return None if row[0] is None else from_text(row[0])

    def learn_calls_since(self, ctx: TrustedContext, since: datetime) -> int:
        """How many model calls the learner made since `since`: its share of the day's work. A
        look that was skipped before any call is not one."""
        require_owner_channel(ctx)
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM conversation_turns WHERE owner_id = ? AND role = 'assistant'"
                " AND json_extract(plan_json, '$.skill_learner.state') <> 'skipped'"
                " AND json_extract(plan_json, '$.skill_learner.at') >= ?",
                (ctx.owner_id, to_text(ensure_utc(since))),
            ).fetchone()
        return int(row[0])

    def _unreplied(
        self,
        ctx: TrustedContext,
        where: str,
        params: tuple[object, ...],
        limit: int,
        exclude_chats: tuple[str, ...],
        routed: bool,
        telegram: bool,
    ) -> tuple[Turn, ...]:
        """Owner turns with no reply that match `where`, oldest first, joined to their event so
        each carries its resource and connection (`Turn.interface`). `exclude_chats` leaves out
        those resources; `routed` selects what the supervisor answers: an app turn, a terminal
        turn the app server stored (`terminal:` transport ID) and, while `telegram` is true, any
        other resource. A `CLI_CHAT_ID` turn with another ID is the in-process `CliAsk`'s own."""
        clauses: list[str] = []
        bound: list[object] = []
        if exclude_chats:
            clauses.append(f"ev.resource_id NOT IN ({', '.join('?' for _ in exclude_chats)})")
            bound.extend(exclude_chats)
        if routed:
            choices = [
                "ev.resource_id = ?",
                "(ev.resource_id = ? AND substr(o.provider_message_id, 1, ?) = ?)",
            ]
            bound.extend([APP_CHAT_ID, CLI_CHAT_ID, len(API_TERMINAL_PREFIX), API_TERMINAL_PREFIX])
            if telegram:
                choices.append("ev.resource_id NOT IN (?, ?)")
                bound.extend([APP_CHAT_ID, CLI_CHAT_ID])
            clauses.append("(" + " OR ".join(choices) + ")")
        extra = "".join(f" AND {c}" for c in clauses)
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT o.*, ev.resource_id AS resource_id, ev.connection_id AS connection_id"  # noqa: S608  # `where` and `extra` hold only fixed fragments and "?" marks
                " FROM conversation_turns o JOIN source_events ev ON ev.owner_id = o.owner_id"
                " AND ev.event_id = o.event_id WHERE o.owner_id = ? AND o.role = 'owner'"
                f" AND {where} AND NOT EXISTS (SELECT 1 FROM conversation_turns r"
                f" WHERE r.reply_to_seq = o.seq){extra} ORDER BY o.seq LIMIT ?",
                (ctx.owner_id, *params, *bound, max(0, min(limit, MAX_UNANSWERED))),
            ).fetchall()
        return tuple(_turn(r) for r in rows)

    def unanswered(
        self,
        ctx: TrustedContext,
        since: datetime,
        limit: int = MAX_UNANSWERED,
        *,
        exclude_chats: tuple[str, ...] = (),
        routed: bool = False,
        telegram: bool = True,
    ) -> tuple[Turn, ...]:
        """Owner turns newer than `since` that have no reply yet, oldest first: the questions a
        crash left behind. A question older than `since` is not answered late. Each turn carries
        its resource and connection.

        `exclude_chats` leaves out the turns that came from those chats (the John AI CLI answers
        its own questions in the terminal). `routed=True` is the supervisor's queue across the
        three interfaces (see `_unreplied`); `telegram=False` leaves the Telegram ones out while
        no channel is open."""
        return self._unreplied(
            ctx, "o.created_at >= ?", (to_text(since),), limit, exclude_chats, routed, telegram
        )

    def expired_unanswered(
        self,
        ctx: TrustedContext,
        *,
        before: datetime,
        since: datetime,
        limit: int = MAX_UNANSWERED,
        exclude_chats: tuple[str, ...] = (),
        routed: bool = False,
        telegram: bool = True,
    ) -> tuple[Turn, ...]:
        """Owner turns with no reply that are too old to answer (older than `before`) but not
        older than `since`, oldest first: the questions `unanswered` no longer offers, which the
        supervisor apologises for once instead of leaving them in silence. The turns stay in
        the log; a reply makes them answered. `exclude_chats`, `routed` and `telegram` are as for
        `unanswered`."""
        return self._unreplied(
            ctx,
            "o.created_at < ? AND o.created_at >= ?",
            (to_text(before), to_text(since)),
            limit,
            exclude_chats,
            routed,
            telegram,
        )

    def record_interface_question(
        self,
        ctx: TrustedContext,
        *,
        connection_id: str,
        chat_id: str,
        provider_message_id: str,
        text: str,
        caps: QuestionCaps,
    ) -> QuestionOutcome:
        """Store a question the app or the terminal asked, with its caps, in ONE writer
        transaction (the app server's only write). Validates like `record_owner_message`, then
        decides by explicit reads: a replay of the same text is `EXISTING` (never counted against a
        cap), other text under the same message ID is `CONFLICT`, an erased message is `ERASED`, a
        connection that is not active or whose generation moved is `PAUSED` or `MOVED`, then the
        hourly, the interface and the queue caps in that order, else the turn is inserted
        (`STORED`). Two concurrent calls at the last free slot store exactly one, because the
        writer transaction serialises the count and the insert."""
        event, at = self._owner_event(
            ctx,
            connection_id=connection_id,
            chat_id=chat_id,
            provider_message_id=provider_message_id,
            text=text,
            session_id=None,
            sent_at=None,
        )
        with self._store.writer.transaction() as conn:
            seen = conn.execute(
                "SELECT retention, content_hash FROM source_events WHERE owner_id = ?"
                " AND event_id = ?",
                (ctx.owner_id, event.event_id),
            ).fetchone()
            if seen is not None:
                if seen["retention"] != RetentionState.RETAINED.value:
                    return QuestionOutcome(QuestionResult.ERASED)
                if seen["content_hash"] != event.content_hash:
                    return QuestionOutcome(QuestionResult.CONFLICT)
                row = conn.execute(
                    "SELECT * FROM conversation_turns WHERE owner_id = ? AND event_id = ?"
                    " AND role = 'owner'",
                    (ctx.owner_id, event.event_id),
                ).fetchone()
                if row is not None:
                    return QuestionOutcome(
                        QuestionResult.EXISTING, self._joined_turn(conn, ctx, row["seq"])
                    )
            now_row = conn.execute(
                "SELECT state, generation FROM connections WHERE owner_id = ?"
                " AND connection_id = ?",
                (ctx.owner_id, connection_id),
            ).fetchone()
            if now_row is None or now_row["state"] != "active":
                return QuestionOutcome(QuestionResult.PAUSED)
            if now_row["generation"] != event.connection_generation:
                return QuestionOutcome(QuestionResult.MOVED)
            refused = self._cap_refusal(conn, ctx, caps)
            if refused is not None:
                return QuestionOutcome(refused)
            turn = self._insert_owner_turn(conn, ctx, event, text, provider_message_id, None, at)
            return QuestionOutcome(QuestionResult.STORED, self._joined_turn(conn, ctx, turn.seq))

    @staticmethod
    def _cap_refusal(
        conn: sqlite3.Connection, ctx: TrustedContext, caps: QuestionCaps
    ) -> QuestionResult | None:
        """The first cap the next question would break, in order, or None."""
        since = to_text(ensure_utc(caps.now - caps.cap_window))
        total = conn.execute(
            "SELECT count(*) FROM conversation_turns WHERE owner_id = ? AND role = 'owner'"
            " AND created_at >= ?",
            (ctx.owner_id, since),
        ).fetchone()[0]
        if total >= caps.per_hour:
            return QuestionResult.HOURLY_CAP
        api = conn.execute(
            "SELECT count(*) FROM conversation_turns o JOIN source_events ev"
            " ON ev.owner_id = o.owner_id AND ev.event_id = o.event_id"
            " WHERE o.owner_id = ? AND o.role = 'owner' AND o.created_at >= ?"
            " AND ev.resource_id IN (?, ?)",
            (ctx.owner_id, since, APP_CHAT_ID, CLI_CHAT_ID),
        ).fetchone()[0]
        if api >= max(1, caps.per_hour // 2):
            return QuestionResult.INTERFACE_CAP
        waiting = conn.execute(
            "SELECT count(*) FROM conversation_turns o JOIN source_events ev"
            " ON ev.owner_id = o.owner_id AND ev.event_id = o.event_id"
            " WHERE o.owner_id = ? AND o.role = 'owner' AND o.created_at >= ?"
            " AND NOT EXISTS (SELECT 1 FROM conversation_turns r WHERE r.reply_to_seq = o.seq)"
            " AND (ev.resource_id = ? OR (ev.resource_id = ?"
            " AND substr(o.provider_message_id, 1, ?) = ?))",
            (
                ctx.owner_id,
                to_text(ensure_utc(caps.now - caps.queue_window)),
                APP_CHAT_ID,
                CLI_CHAT_ID,
                len(API_TERMINAL_PREFIX),
                API_TERMINAL_PREFIX,
            ),
        ).fetchone()[0]
        if waiting >= caps.queue_max:
            return QuestionResult.QUEUE_FULL
        return None

    @staticmethod
    def _joined_turn(conn: sqlite3.Connection, ctx: TrustedContext, seq: int) -> Turn:
        row = conn.execute(
            "SELECT o.*, ev.resource_id AS resource_id, ev.connection_id AS connection_id"
            " FROM conversation_turns o JOIN source_events ev ON ev.owner_id = o.owner_id"
            " AND ev.event_id = o.event_id WHERE o.owner_id = ? AND o.seq = ?",
            (ctx.owner_id, seq),
        ).fetchone()
        return _turn(row)

    def find_transport_message(
        self, ctx: TrustedContext, *, connection_id: str, provider_message_id: str
    ) -> Turn | None:
        """`find_message`'s digest lookup, joined to the event: the owner turn stored for this
        transport message ID on this control connection, if any. A transport message ID is
        therefore unique per control connection."""
        digest = stable_key("owner_chat", ctx.owner_id, connection_id, provider_message_id)[:32]
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT seq FROM conversation_turns WHERE owner_id = ? AND event_id = ?"
                " AND role = 'owner'",
                (ctx.owner_id, f"evt_ownerchat_{digest}"),
            ).fetchone()
            return None if row is None else self._joined_turn(conn, ctx, row["seq"])

    def turn_view(self, ctx: TrustedContext, seq: int) -> TurnView | None:
        """The owner turn `seq` of this owner (a reply row's seq, another owner's and an unknown
        one give None), joined to its event, with its reply."""
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT seq FROM conversation_turns WHERE owner_id = ? AND seq = ?"
                " AND role = 'owner' AND event_id IS NOT NULL",
                (ctx.owner_id, seq),
            ).fetchone()
            if row is None:
                return None
            return self._view(conn, ctx, [seq])[0]

    def history(
        self, ctx: TrustedContext, before_seq: int | None, limit: int
    ) -> tuple[tuple[TurnView, ...], bool]:
        """The owner's turns from all interfaces: the newest `limit` older than `before_seq`,
        oldest first, and whether an older one exists. A new session hides nothing."""
        limit = max(1, min(limit, 50))
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT seq FROM conversation_turns WHERE owner_id = ? AND role = 'owner'"
                " AND event_id IS NOT NULL AND seq < ? ORDER BY seq DESC LIMIT ?",
                (ctx.owner_id, before_seq if before_seq is not None else 1 << 62, limit + 1),
            ).fetchall()
            more = len(rows) > limit
            seqs = sorted(r["seq"] for r in rows[:limit])
            return tuple(self._view(conn, ctx, seqs)), more

    def _view(
        self, conn: sqlite3.Connection, ctx: TrustedContext, seqs: list[int]
    ) -> list[TurnView]:
        out: list[TurnView] = []
        for seq in seqs:
            owner = self._joined_turn(conn, ctx, seq)
            reply = conn.execute(
                "SELECT * FROM conversation_turns WHERE owner_id = ? AND reply_to_seq = ?"
                " AND role = 'assistant'",
                (ctx.owner_id, seq),
            ).fetchone()
            out.append(TurnView(owner, None if reply is None else _turn(reply)))
        return out

    def owner_questions_since(self, ctx: TrustedContext, since: datetime) -> int:
        """How many questions the owner asked since `since`, in any channel: the hourly cap that
        `pa run` and the John AI CLI share through the database."""
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT count(*) FROM conversation_turns WHERE owner_id = ? AND role = 'owner'"
                " AND created_at >= ?",
                (ctx.owner_id, to_text(since)),
            ).fetchone()
        return int(row[0])

    def find_message(
        self, ctx: TrustedContext, *, connection_id: str, provider_message_id: str
    ) -> Turn | None:
        """The owner turn stored for this transport message, if any: how the inbound loop tells a
        redelivered question it already holds from a message that was never stored."""
        digest = stable_key("owner_chat", ctx.owner_id, connection_id, provider_message_id)[:32]
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT * FROM conversation_turns WHERE owner_id = ? AND event_id = ?"
                " AND role = 'owner'",
                (ctx.owner_id, f"evt_ownerchat_{digest}"),
            ).fetchone()
        return None if row is None else _turn(row)

    def count(self, ctx: TrustedContext) -> int:
        with self._store.db.reader() as conn:
            return conn.execute(
                "SELECT count(*) FROM conversation_turns WHERE owner_id = ?", (ctx.owner_id,)
            ).fetchone()[0]

    @staticmethod
    def _pairs(
        conn: sqlite3.Connection, ctx: TrustedContext, seqs: list[int]
    ) -> tuple[Exchange, ...]:
        if not seqs:
            return ()
        marks = ",".join("?" * len(seqs))  # placeholders only; every value is bound
        owners = {
            r["seq"]: r
            for r in conn.execute(
                f"SELECT * FROM conversation_turns WHERE owner_id = ? AND seq IN ({marks})",  # noqa: S608 - placeholders only
                (ctx.owner_id, *seqs),
            )
        }
        replies = {
            r["reply_to_seq"]: r
            for r in conn.execute(
                "SELECT * FROM conversation_turns WHERE owner_id = ?"  # noqa: S608 - placeholders only
                f" AND reply_to_seq IN ({marks})",
                (ctx.owner_id, *seqs),
            )
        }
        return tuple(
            Exchange(_turn(owners[seq]), None if seq not in replies else _turn(replies[seq]))
            for seq in seqs
            if seq in owners
        )

    def live_cited(
        self,
        ctx: TrustedContext,
        refs: tuple[str, ...],
        conn: sqlite3.Connection | None = None,
    ) -> bool:
        """True while everything a reply was built from still exists. A reply that cited an
        erased or retracted source, or a note that was forgotten or erased, is not replayed to the
        model. Fails closed: a reference of a kind this code does not know cannot be shown to
        exist, so the reply is not replayed. The writers refuse such a kind (`check_cited`), so
        only a row written by other code can reach that branch. A caller that checks many replies
        passes its own reader `conn` (one connection per page, not one per reference)."""
        if conn is not None:
            return self._all_live(conn, ctx, refs)
        with self._store.db.reader() as own:
            return self._all_live(own, ctx, refs)

    def _all_live(
        self, conn: sqlite3.Connection, ctx: TrustedContext, refs: tuple[str, ...]
    ) -> bool:
        for ref in refs:
            kind, _, ident = ref.partition(":")
            if kind == "event":
                ok = conn.execute(
                    "SELECT 1 FROM source_events e WHERE e.owner_id = ? AND e.event_id = ?"
                    " AND e.retention = ? AND e.body_ref IS NOT 'dropped'"
                    " AND NOT EXISTS (SELECT 1 FROM source_retractions r"
                    " WHERE r.owner_id = e.owner_id AND r.event_id = e.event_id)",
                    (ctx.owner_id, ident, RetentionState.RETAINED.value),
                ).fetchone()
            elif kind == "obligation":
                ok = conn.execute(
                    "SELECT 1 FROM obligations o WHERE o.owner_id = ? AND o.obligation_id = ?"
                    " AND NOT EXISTS (SELECT 1 FROM obligation_redactions d"
                    " WHERE d.owner_id = o.owner_id AND d.obligation_id = o.obligation_id)",
                    (ctx.owner_id, ident),
                ).fetchone()
            elif kind == "fact":
                # An asserted fact that still has its payload and has not been replaced: a
                # superseded version is history, not what a reply may rest on (an owner
                # profile line is cited by its head fact, so a newer statement of the same
                # section must not keep an older version's reply alive).
                ok = conn.execute(
                    "SELECT 1 FROM fact_changes f WHERE f.owner_id = ? AND f.fact_id = ?"
                    " AND f.operation = 'assert' AND f.erased = 0"
                    " AND f.payload_json IS NOT NULL AND NOT EXISTS ("
                    "SELECT 1 FROM fact_supersessions s WHERE s.owner_id = f.owner_id"
                    " AND s.target_fact_id = f.fact_id)",
                    (ctx.owner_id, ident),
                ).fetchone()
            elif kind == "note":
                ok = conn.execute(
                    "SELECT 1 FROM owner_notes WHERE owner_id = ? AND note_id = ?",
                    (ctx.owner_id, ident),
                ).fetchone()
            elif kind == "reference":
                # A page of a trusted web site (D5.7): the reply is replayable while the page
                # is still indexed and has not expired. Removing the site, a forget or the
                # time to live ends it; a changed page keeps its source ref, so a reply that
                # quoted the older text is shown only as an earlier reply, never as evidence.
                ok = conn.execute(
                    "SELECT 1 FROM retrieval_chunks WHERE owner_id = ? AND corpus = 'reference'"
                    " AND source_ref = ? AND (expires_at IS NULL OR expires_at > ?) LIMIT 1",
                    (ctx.owner_id, ident, to_text(self._clock.now())),
                ).fetchone()
            elif kind == "mcp_call":
                # An answer of an owner-added program (D11.7f): `mcp_call:<server>:<call>`.
                # Forgetting the server removes its call rows (and, by trigger, the replies).
                server, _, call_id = ident.partition(":")
                ok = conn.execute(
                    "SELECT 1 FROM mcp_calls WHERE owner_id = ? AND server = ? AND call_id = ?",
                    (ctx.owner_id, server, call_id),
                ).fetchone()
            else:
                ok = None
            if ok is None:
                return False
        return True

    # --- erasure ---------------------------------------------------------------------------

    def forget_all(self, ctx: TrustedContext) -> int:
        """Erase every stored owner chat message through the existing erasure path (body scrub
        and the deletion manifest). The 025 trigger removes the turns and their replies, and the
        existing triggers redact the facts and pages that cited those events. Returns the number
        of messages erased.

        Messages are found by the reserved chat provider prefix, not through the turn table, so
        a message whose turn row is already gone is still scrubbed."""
        require_owner_channel(ctx)
        with self._store.db.reader() as conn:
            ids = owner_chat_event_ids(conn, ctx)
        # One transaction, one checkpoint and one manifest append, as `erase_chat` does: a long
        # chat is not a checkpoint per message.
        lines: list[tuple[str, str, str]] = []
        erased = 0
        with self._store.writer.transaction() as conn:
            for event_id in ids:
                state = conn.execute(
                    "SELECT retention FROM source_events WHERE owner_id = ? AND event_id = ?",
                    (ctx.owner_id, event_id),
                ).fetchone()
                if state is None or state["retention"] == RetentionState.ERASED.value:
                    continue  # an earlier erase in this batch took this revision with it
                lines.extend(_erase_one(conn, ctx, event_id)[1])
                erased += 1
            # Belt and braces: the trigger already removed these; nothing of the conversation
            # may remain if a turn somehow outlived its event.
            sweep_owner_turns(conn, ctx, apply=True)
        if erased:
            _after_commit(self._store, ctx, lines)
        return len(ids)


def owner_chat_event_ids(conn: sqlite3.Connection, ctx: TrustedContext) -> list[EventId]:
    """The retained events of the owner's chat (the reserved provider prefix), in storage order:
    what `/forget chat` erases one by one. Held here once so the forget preview selects the same
    events."""
    return [
        EventId(r["event_id"])
        for r in conn.execute(
            "SELECT event_id FROM source_events WHERE owner_id = ? AND retention = ?"
            " AND substr(provider_id, 1, ?) = ?",
            (
                ctx.owner_id,
                RetentionState.RETAINED.value,
                len(CHAT_PROVIDER_PREFIX),
                CHAT_PROVIDER_PREFIX,
            ),
        ).fetchall()
    ]


def sweep_owner_turns(conn: sqlite3.Connection, ctx: TrustedContext, *, apply: bool) -> Swept:
    """Every conversation turn of the owner, whatever its event (`/forget chat`'s last step).
    With `apply` the delete runs as it always did; without it the same rows are read as
    `(seq, role)` keys and nothing is written."""
    if apply:
        return Swept(
            conn.execute(
                "DELETE FROM conversation_turns WHERE owner_id = ?", (ctx.owner_id,)
            ).rowcount
        )
    keys = tuple(
        (r["seq"], r["role"])
        for r in conn.execute(
            "SELECT seq, role FROM conversation_turns WHERE owner_id = ?", (ctx.owner_id,)
        )
    )
    return Swept(len(keys), keys)


def ensure_local_owner_connection(store: Store, ctx: TrustedContext, clock: Clock) -> Connection:
    """The owner's one local owner connection (H1a-2), created when it is not there yet.

    Every app and terminal turn is stored on it, so an owner without Telegram can ask and a later
    pairing, re-pairing or unpairing never moves or erases that history. The ID, provider and
    principal are code constants: no model output, message or request field reaches them. Safe to
    call from two places at once (the loser of the insert race reads the winner's row) and after a
    restart: a found row is returned as it is, so its generation never moves. The caller checks
    the state; a row that is not active (a hand-edited database) is never re-activated here."""
    found = store.connections.get_connection(ctx, LOCAL_OWNER_CONNECTION_ID)
    if found is None:
        try:
            store.connections.register_connection(
                ctx,
                Connection(
                    connection_id=LOCAL_OWNER_CONNECTION_ID,
                    owner_id=ctx.owner_id,
                    provider=LOCAL_OWNER_PROVIDER,
                    provider_principal=LOCAL_OWNER_PRINCIPAL,
                    state=ConnectionState.ACTIVE,
                    generation=1,
                ),
                ensure_utc(clock.now()),
            )
        except PaError as exc:
            if exc.category is not ErrorCategory.INVALID_INPUT:
                raise
        found = store.connections.get_connection(ctx, LOCAL_OWNER_CONNECTION_ID)
    if found is None:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the local owner connection is missing")
    return found
