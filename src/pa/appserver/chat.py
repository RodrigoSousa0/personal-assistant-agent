"""The chat routes of the app API (AD-38 H1a part E, `docs/slices/APP-api-v1.md`, "Chat").

`POST /api/v1/chat/messages` takes one line the owner typed. It checks the session and its `POST`
rate, the body, a replay of the same `client_id`, the structural secret shapes and the line's kind
through the owner router's grammar (`pa.channel.api_lines`); a question is then stored by one call,
`ConversationLog.record_interface_question`, which applies the caps and the idempotency in one
writer transaction. This module never runs a model, a command or a tool: the supervisor's ask step
answers the stored turn, and the two `GET` routes only read it back. A poll stores nothing, wakes
nothing and counts against no cap.

Owner identity is `ChatDeps.ctx`, never a request field. The interface and the origin of a line
are the session's, never the body's: the transport message ID the server derives from them
(`app:<client_id>`, `app:lan:<client_id>`, `terminal:<client_id>`) is how a stored turn is told
apart later. Nothing here logs or returns a request's text except the reads of the owner's own
conversation, which run every question and reply through `mask_secrets`.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol
from zoneinfo import ZoneInfo

import anyio
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from pa.appserver.api import (
    BlockingRunner,
    error_response,
    header_values,
    json_document,
    json_response,
    utc_text,
)
from pa.appserver.auth import MAX_SESSIONS, SessionOrigin, Sessions, bearer_token
from pa.channel.api_lines import (
    LineKind,
    describe_line,
    lan_may_run,
    mask_secrets,
    secret_shaped,
)
from pa.channel.commands import clean_line
from pa.cli import voice
from pa.core.clock import OWNER_TIMEZONE, Clock
from pa.core.ids import ConnectionId
from pa.core.models import OwnerInterface, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text
from pa.db.store import Store
from pa.memory.conversation import (
    API_APP_PREFIX,
    API_TERMINAL_PREFIX,
    APP_CHAT_ID,
    CLI_CHAT_ID,
    ERASED_TEXT,
    LAN_APP_PREFIX,
    MAX_TURN_CHARS,
    ConversationLog,
    QuestionCaps,
    QuestionResult,
    Turn,
    TurnView,
)

SESSION_POSTS_PER_MINUTE = 20
RECORD_TTL = timedelta(hours=24)
MAX_RECORDS = 10_000
MAX_CITATIONS = 20
MAX_LABEL = 120
MAX_HISTORY = 50
DEFAULT_HISTORY = 20
QUEUE_MAX = 5
MAX_TURN_DIGITS = 18
LANGUAGES = ("en", "pt")
# A server built with no command runner answers a command with this fixed sentence (the
# supervisor always wires one; a bare test server may not).
COMMANDS_OFF = "Commands are not available here."
WAIT_SECONDS = 5.0  # how long a duplicate post waits for the first one's outcome
APPROVE_ON_CARD = "Approve it with the code on the approval card."
_ZONE = ZoneInfo(OWNER_TIMEZONE)
_LOWER_HEX = frozenset("0123456789abcdef")
_DASHES = (8, 13, 18, 23)
_KIND_OF_REF = {
    "event": "message",
    "obligation": "task",
    "fact": "fact",
    "note": "note",
    "reference": "reference",
    "mcp_call": "tool",
}
# The stored plan's outcome -> (state, category) of the turn JSON. Anything else is an older reply
# the owner already saw.
_REFUSALS = {
    "budget_exhausted": "budget_exhausted",
    "model_unavailable": "source_unavailable",
    "unreliable": "verifier_failed",
}


class InterfaceState(StrEnum):
    """What the supervisor found for the connection app and terminal questions are stored on."""

    OK = "ok"
    NONE = "none"  # no Telegram connection at all
    PAUSED = "paused"  # one exists, none is active
    AMBIGUOUS = "ambiguous"  # several are active and no open channel says which


@dataclass(frozen=True, slots=True)
class InterfaceConnection:
    state: InterfaceState
    connection_id: ConnectionId | None = None


@dataclass(frozen=True, slots=True)
class _Record:
    digest: str
    kind: str  # "question", "command" or "held"
    category: str | None
    turn_id: str | None
    at: datetime
    executed: bool = False  # a command's first outcome
    item_id: str | None = None  # a held command's desk item


class ChatRecords:
    """The in-memory replay record, keyed by transport message ID. It keeps the SHA-256 of the
    text and the first outcome, never text, for 24 hours and at most 10,000 entries (oldest
    dropped first). It holds stored questions and command replies only: never a refusal, a cap, a
    409, a 400 or a 503, so no cached refusal can block a later retry. It is a convenience
    that saves a read, never the guarantee: two posts of one question can both miss it, and the
    database transaction of `record_interface_question` is what makes them one turn."""

    def __init__(self) -> None:
        self._seen: OrderedDict[str, _Record] = OrderedDict()

    def get(self, key: str, now: datetime) -> _Record | None:
        found = self._seen.get(key)
        if found is None:
            return None
        if now - found.at >= RECORD_TTL:
            del self._seen[key]
            return None
        return found

    def put(self, key: str, record: _Record) -> None:
        self._seen[key] = record
        self._seen.move_to_end(key)
        while len(self._seen) > MAX_RECORDS:
            self._seen.popitem(last=False)

    def __len__(self) -> int:
        return len(self._seen)


class SessionRates:
    """A sliding window of `POST` times per session, keyed by the token's hash. Each entry keeps at
    most 20 instants and drops those older than a minute on every `POST`; the map holds at most
    `MAX_SESSIONS` entries (oldest dropped first), so dropping one only resets that session's
    minute. An entry is removed at sign-out. `GET`s never come here."""

    def __init__(self) -> None:
        self._times: OrderedDict[str, deque[datetime]] = OrderedDict()

    def exceeded(self, token: str, now: datetime) -> bool:
        key = hashlib.sha256(token.encode("utf-8")).hexdigest()
        window = self._times.get(key)
        if window is None:
            window = deque(maxlen=SESSION_POSTS_PER_MINUTE)
            self._times[key] = window
        self._times.move_to_end(key)
        while window and now - window[0] >= timedelta(minutes=1):
            window.popleft()
        while len(self._times) > MAX_SESSIONS:
            self._times.popitem(last=False)
        if len(window) >= SESSION_POSTS_PER_MINUTE:
            return True
        window.append(now)
        return False

    def forget(self, token: str | None) -> None:
        if token:
            self._times.pop(hashlib.sha256(token.encode("utf-8")).hexdigest(), None)

    def __len__(self) -> int:
        return len(self._times)


class CommandResult(Protocol):
    """What one command line came to (`pa.channel.api_commands.CommandOutcome` satisfies it). The
    app server never imports the module that runs commands: it holds this port only."""

    @property
    def executed(self) -> bool: ...
    @property
    def category(self) -> str | None: ...
    @property
    def reply(self) -> str | None: ...
    @property
    def confirmation_id(self) -> str | None: ...
    @property
    def replayed(self) -> bool: ...


class CommandPort(Protocol):
    """The supervisor's one command runner (blocking: it reads and writes the store)."""

    def run(
        self,
        line: str,
        *,
        interface: OwnerInterface,
        origin: str,
        message_id: str,
        language: str | None,
        minimal: bool,
    ) -> CommandResult: ...


@dataclass(frozen=True, slots=True)
class ChatDeps:
    """What the chat routes need, injected so a test needs no supervisor. `connection` and
    `recovering` read the store (blocking); `wake` and `note_language` are called on the event
    loop's thread after the store returns."""

    log: ConversationLog
    store: Store
    ctx: TrustedContext
    clock: Clock
    connection: Callable[[], InterfaceConnection]
    recovering: Callable[[], bool]
    wake: Callable[[], None]
    note_language: Callable[[str, str | None], None]
    minimal: Callable[[], bool]
    per_hour: int
    cap_window: timedelta
    queue_window: timedelta
    stale_after: timedelta
    expired_after: timedelta
    ask_wired: bool = True
    commands: CommandPort | None = None
    # The activity line of the turn being answered, by turn ID; None for any other (H2b).
    activity: Callable[[str], dict[str, object] | None] = lambda _turn_id: None
    # One flight per transport ID being run, so a duplicate post waits for the first (H1c).
    flights: dict[str, tuple[anyio.Event, str]] = field(default_factory=dict)
    records: ChatRecords = field(default_factory=ChatRecords)
    rates: SessionRates = field(default_factory=SessionRates)


# --- the body ----------------------------------------------------------------------------------


def _client_id_ok(value: object) -> bool:
    """36 characters, lowercase hex and hyphens at positions 8, 13, 18 and 23, checked one
    character at a time."""
    return (
        isinstance(value, str)
        and len(value) == 36
        and all((c == "-") if i in _DASHES else (c in _LOWER_HEX) for i, c in enumerate(value))
    )


def _text_ok(value: object) -> bool:
    if not isinstance(value, str) or not value.strip() or not 1 <= len(value) <= MAX_TURN_CHARS:
        return False
    if "\x00" in value:
        return False
    try:
        value.encode("utf-8")  # a lone surrogate cannot be stored or logged
    except UnicodeEncodeError:
        return False
    return True


def _parse_body(raw: bytes) -> tuple[str, str, str | None] | None:
    """`(client_id, text, language)` from exactly the three fields, else None."""
    try:
        document = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    if not isinstance(document, dict) or set(document) != {"client_id", "text", "language"}:
        return None
    client_id, text, language = document["client_id"], document["text"], document["language"]
    if not _client_id_ok(client_id) or not _text_ok(text):
        return None
    if language is not None and language not in LANGUAGES:
        return None
    return client_id, text, language


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _transport_id(interface: OwnerInterface, origin: SessionOrigin, client_id: str) -> str:
    if interface is OwnerInterface.TERMINAL:
        return f"{API_TERMINAL_PREFIX}{client_id}"
    if origin is SessionOrigin.LAN:
        return f"{LAN_APP_PREFIX}{client_id}"
    return f"{API_APP_PREFIX}{client_id}"


# --- turns as JSON -----------------------------------------------------------------------------


def _poll_after(state: str, asked_at: datetime, now: datetime) -> int | None:
    if state != "queued":
        return None
    waited = now - asked_at
    if waited < timedelta(minutes=2):
        return 1_000
    if waited < timedelta(minutes=10):
        return 3_000
    return 10_000


def _state(d: ChatDeps, view: TurnView, now: datetime) -> tuple[str, str | None]:
    """The turn's state and category, from the stored reply's plan outcome. A turn with no reply
    is `queued`, unless it will never be answered: a `CliAsk` terminal turn older than the stale
    window (its process answers in-line or not at all), and any other turn older than the day past
    which no apology is stored. A turn never reads `queued` forever."""
    reply = view.reply
    if reply is not None:
        outcome = (reply.plan or {}).get("outcome")
        if isinstance(outcome, str) and outcome in _REFUSALS:
            return "refused", _REFUSALS[outcome]
        if outcome == "expired":
            return "expired", None
        if outcome == "stopped":
            return "stopped", None  # the owner sent /stop (AD-38 H3)
        if outcome == "erased":
            return "erased", None
        return "answered", None
    owner = view.owner
    age = now - owner.created_at
    own_process = owner.resource_id == CLI_CHAT_ID and not (
        owner.provider_message_id or ""
    ).startswith(API_TERMINAL_PREFIX)
    if age > (d.stale_after if own_process else d.expired_after):
        return "expired", None
    return "queued", None


def _date_label(moment: datetime) -> str:
    local = moment.astimezone(_ZONE)
    return f"{local.day} {local:%b}"


def _owner_label(text: str) -> str:
    """The owner's own words as a label: controls go first (a zero-width character could split a
    hash so the masker misses it and the cleaner then joins it), then secret shapes are hidden on
    the whole text, and only then is it clipped (a hash cut short is no longer recognised)."""
    whole = clean_line(text, len(text) + 1)
    return clean_line(mask_secrets(whole), MAX_LABEL)


def _label(
    d: ChatDeps, conn: sqlite3.Connection, kind: str, ident: str
) -> tuple[str | None, str | None]:
    """`(label, task_id)` of one reference, from reader queries. Message labels are the source's
    name and date, never its handle (R14); a task's title and a note's text are the owner's own
    words. None when nothing exists. `conn` is the page's one reader."""
    owner = d.ctx.owner_id
    if kind == "event":
        row = conn.execute(
            "SELECT c.provider AS provider, e.observed_at AS at FROM source_events e"
            " JOIN connections c ON c.owner_id = e.owner_id"
            " AND c.connection_id = e.connection_id"
            " WHERE e.owner_id = ? AND e.event_id = ?",
            (owner, ident),
        ).fetchone()
        if row is None:
            return None, None
        return (
            f"{voice.source_name(row['provider'])}, {_date_label(from_text(row['at']))}",
            None,
        )
    if kind == "obligation":
        row = conn.execute(
            "SELECT title FROM obligations WHERE owner_id = ? AND obligation_id = ?",
            (owner, ident),
        ).fetchone()
        return (None if row is None else _owner_label(row["title"])), ident
    if kind == "note":
        row = conn.execute(
            "SELECT text FROM owner_notes WHERE owner_id = ? AND note_id = ?", (owner, ident)
        ).fetchone()
        return None if row is None else _owner_label(row["text"]), None
    if kind == "fact":
        row = conn.execute(
            "SELECT predicate FROM fact_changes WHERE owner_id = ? AND fact_id = ?",
            (owner, ident),
        ).fetchone()
        return (
            None if row is None else _owner_label(row["predicate"].replace("_", " ")),
            None,
        )
    if kind == "reference":
        host = ident.split("/", 1)[0]
        return (clean_line(host, MAX_LABEL) if host else None), None
    if kind == "mcp_call":
        server = ident.split(":", 1)[0]
        return (clean_line(server, MAX_LABEL) if server else None), None
    return None, None


def _citations(
    d: ChatDeps, conn: sqlite3.Connection, reply: Turn, hidden: bool
) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for ref in reply.cited:
        if len(out) >= MAX_CITATIONS:
            break
        raw_kind, _, ident = ref.partition(":")
        kind = _KIND_OF_REF.get(raw_kind)
        if kind is None or not d.log.live_cited(d.ctx, (ref,), conn):
            continue
        label, task_id = (
            (None, ident if kind == "task" else None)
            if hidden
            else _label(d, conn, raw_kind, ident)
        )
        if label is not None:
            label = mask_secrets(label)  # a note or a title may hold a code or a hash
        out.append(
            {
                "kind": kind,
                "label": label,
                "task_id": task_id if kind == "task" else None,
            }
        )
    return out


def _cited(
    d: ChatDeps, conn: sqlite3.Connection | None, reply: Turn, hidden: bool
) -> list[dict[str, object]]:
    if conn is not None:
        return _citations(d, conn, reply, hidden)
    with d.store.db.reader() as own:
        return _citations(d, own, reply, hidden)


def _activity(d: ChatDeps, turn_id: str) -> dict[str, object]:
    """The contract's activity line: the supervisor's fields for the turn it is answering, else
    `waiting` with every other field unknown. Closed values only, never text from a source."""
    found = d.activity(turn_id)
    if found is None:
        return {
            "stage": "waiting",
            **dict.fromkeys(("tool", "calls_used", "calls_cap", "seconds", "since")),
        }
    since = found.get("since")
    return found | {"since": utc_text(since) if isinstance(since, datetime) else None}


def turn_json(
    d: ChatDeps,
    view: TurnView,
    now: datetime,
    *,
    full: bool,
    conn: sqlite3.Connection | None = None,
) -> dict[str, object]:
    """One owner turn and its reply as the contract's JSON. `full` adds `activity` and
    `poll_after_ms` (the single-turn read). Question and reply go through `mask_secrets`; under
    minimal replies only the citation labels hide. `conn` is a reader the caller shares
    across a page; without one the citations open a single reader of their own."""
    owner, reply = view.owner, view.reply
    state, category = _state(d, view, now)
    hidden = d.minimal()
    question = None if owner.text == ERASED_TEXT else mask_secrets(owner.text)
    reply_body: dict[str, object] | None = None
    if reply is not None and state != "erased":
        refused = state in {"refused", "expired"}
        reply_body = {
            "at": utc_text(reply.created_at),
            "text": mask_secrets(reply.text),
            "citations": [] if refused else _cited(d, conn, reply, hidden),
        }
    body: dict[str, object] = {
        "turn_id": owner.turn_id,
        "interface": (owner.interface or OwnerInterface.TELEGRAM).value,
        "asked_at": utc_text(owner.created_at),
        "question": question,
        "state": state,
        "category": category,
        "reply": reply_body,
    }
    if full:
        body["activity"] = _activity(d, owner.turn_id) if state == "queued" else None
        body["poll_after_ms"] = _poll_after(state, owner.created_at, now)
    return body


def _turn_seq(text: str) -> int | None:
    """`turn_` and 1 to 18 digits, else None (the same 404 for every other shape)."""
    head, _, digits = text.partition("_")
    if head != "turn" or not 1 <= len(digits) <= MAX_TURN_DIGITS or not digits.isascii():
        return None
    return int(digits) if digits.isdigit() else None


# --- the routes --------------------------------------------------------------------------------


def _unwired_routes(sessions: Sessions) -> list[Route]:
    """The three routes of a server with no ask path: registered all the same (so the app's probe
    is a 503 and not a 404), a question answers `no_ask`, and there is nothing to read."""

    async def post_message(request: Request) -> Response:
        token = bearer_token(header_values(request.scope, b"authorization"))
        if token is None or sessions.info(token) is None:
            return error_response(401, "signin")
        content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type != "application/json":
            return error_response(415, "type")
        if _parse_body(await request.body()) is None:
            return error_response(400, "bad_body")
        return error_response(503, "no_ask")

    async def get_turn(request: Request) -> Response:
        return error_response(404, "not_found")

    async def list_turns(request: Request) -> Response:
        return json_response(200, json_document({"schema": 1, "turns": [], "more": False}))

    return [
        Route("/api/v1/chat/messages", post_message, methods=["POST"]),
        Route("/api/v1/chat/turns/{turn_id}", get_turn, methods=["GET"]),
        Route("/api/v1/chat/turns", list_turns, methods=["GET"]),
    ]


def chat_routes(
    *, deps: ChatDeps | None, sessions: Sessions, blocking: BlockingRunner
) -> list[Route]:
    if deps is None:
        return _unwired_routes(sessions)
    d = deps

    def question_reply(
        status: int,
        turn_id: str,
        state: str,
        repeated: bool,
        poll: int | None,
    ) -> Response:
        return json_response(
            status,
            json_document(
                {
                    "schema": 1,
                    "kind": "question",
                    "turn_id": turn_id,
                    "state": state,
                    "repeated": repeated,
                    "poll_after_ms": poll,
                }
            ),
        )

    def command_reply(
        category: str | None, reply: str | None, repeated: bool, *, executed: bool = False
    ) -> Response:
        return json_response(
            200,
            json_document(
                {
                    "schema": 1,
                    "kind": "command",
                    "executed": executed,
                    "category": category,
                    "reason": None,
                    "repeated": repeated,
                    "reply": reply,
                }
            ),
        )

    def held_reply(item_id: str, repeated: bool, reply: str | None = None) -> Response:
        return json_response(
            200,
            json_document(
                {
                    "schema": 1,
                    "kind": "held",
                    "confirmation_id": item_id,
                    "repeated": repeated,
                    "reply": None if repeated else reply,
                }
            ),
        )

    def replayed(seen: _Record) -> Response:
        """A repeated command or held command, from the record: no text, never run again."""
        if seen.kind == "held" and seen.item_id is not None:
            return held_reply(seen.item_id, True)
        return command_reply(seen.category, None, True, executed=seen.executed)

    async def run_command(
        text: str,
        digest: str,
        transport: str,
        info_interface: OwnerInterface,
        origin: str,
        language: str | None,
        secret: bool,
    ) -> Response:
        """Run one command line through the supervisor's runner. A second post of the same
        transport ID waits for the first and answers `repeated`; a replay after a restart is
        refused by the router's durable store and answers `repeated` too."""
        runner = d.commands
        if runner is None:
            return command_reply("source_unavailable", COMMANDS_OFF, False)
        flight = d.flights.get(transport)
        if flight is not None:
            event, first_digest = flight
            if first_digest != digest:
                return error_response(409, "ambiguous")  # the same ID for other text
            with anyio.move_on_after(WAIT_SECONDS) as waited:
                await event.wait()
            if waited.cancelled_caught:
                return error_response(503, "busy")  # the first is still running: not a replay
            first = d.records.get(transport, d.clock.now())
            if first is not None and first.digest == digest:
                return replayed(first)
            return error_response(503, "busy")  # the first raised: nothing settled to repeat
        mine = anyio.Event()
        d.flights[transport] = (mine, digest)
        try:
            outcome = await blocking(
                lambda: runner.run(
                    text,
                    interface=info_interface,
                    origin=origin,
                    message_id=transport,
                    language=language,
                    minimal=d.minimal(),
                )
            )
        finally:
            d.flights.pop(transport, None)
            mine.set()
        now = d.clock.now()
        if outcome.replayed:
            if not secret:
                d.records.put(
                    transport, _Record(digest, "command", "permission_denied", None, now, False)
                )
            return command_reply("permission_denied", None, True)
        if outcome.confirmation_id is not None:
            d.records.put(
                transport,
                _Record(digest, "held", None, None, now, False, outcome.confirmation_id),
            )
            return held_reply(outcome.confirmation_id, False, outcome.reply)
        if not secret:
            # A terminal `/approve` is secret-shaped: no digest of its id, hash and nonce is kept
            # in memory either, so its replay is the router's, and evaluated again.
            d.records.put(
                transport,
                _Record(digest, "command", outcome.category, None, now, outcome.executed),
            )
        return command_reply(outcome.category, outcome.reply, False, executed=outcome.executed)

    async def post_message(request: Request) -> Response:
        try:
            return await _post(request)
        except sqlite3.Error:
            return error_response(503, "store_busy")
        except PaError as exc:
            # The store refused for a reason the lookups did not see (the control connection was
            # forgotten between them and the write, a source erased meanwhile): a typed 503, never
            # a 500. A vanished connection is "the connection changed"; anything else is busy.
            moved = exc.category is ErrorCategory.SOURCE_UNAVAILABLE
            return error_response(503, "connection_moved" if moved else "store_busy")

    async def _post(request: Request) -> Response:
        token = bearer_token(header_values(request.scope, b"authorization"))
        info = sessions.info(token)  # re-read: the session may have closed since the guard
        if token is None or info is None:
            return error_response(401, "signin")
        if info.interface is OwnerInterface.TERMINAL and info.origin is SessionOrigin.LAN:
            return error_response(403, "origin")  # no such session is opened; refused if it is
        now = d.clock.now()
        if d.rates.exceeded(token, now):
            return error_response(429, "session_rate")
        content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type != "application/json":
            return error_response(415, "type")
        parsed = _parse_body(await request.body())
        if parsed is None:
            return error_response(400, "bad_body")
        client_id, text, language = parsed
        if info.origin is SessionOrigin.LAN and not lan_may_run(text, d.ctx.owner_id, d.clock):
            # A phone on the home Wi-Fi changes nothing (S1): refused before any read, and before
            # the runner, the router, the store and the desk are touched.
            return error_response(403, "lan_read_only")
        transport = _transport_id(info.interface, info.origin, client_id)
        digest = _digest(text)
        # The replay: memory first, then the log through the control connection.
        seen = d.records.get(transport, now)
        if seen is not None:
            if seen.digest != digest:
                return error_response(409, "ambiguous")
            if seen.kind in {"command", "held"}:
                return replayed(seen)
        # A stored question's replay lasts as long as its turn, whatever the connection's state
        # is now: the record's turn ID first, then the log through the control connection.
        view = None
        if seen is not None and seen.turn_id is not None:
            seq = _turn_seq(seen.turn_id)
            if seq is not None:
                view = await blocking(lambda: d.log.turn_view(d.ctx, seq))
        if view is None and d.ask_wired:
            lookup = await blocking(d.connection)
            if lookup.state is InterfaceState.OK and lookup.connection_id is not None:
                where = str(lookup.connection_id)
                found = await blocking(
                    lambda: d.log.find_transport_message(
                        d.ctx, connection_id=where, provider_message_id=transport
                    )
                )
                if found is not None:
                    view = await blocking(lambda: d.log.turn_view(d.ctx, found.seq))
        if view is not None:
            if _digest(view.owner.text) != digest:
                return error_response(409, "ambiguous")
            state, _ = _state(d, view, now)
            return question_reply(
                202,
                view.owner.turn_id,
                state,
                True,
                _poll_after(state, view.owner.created_at, now),
            )
        verdict = describe_line(text, d.ctx.owner_id, d.clock)
        terminal = info.interface is OwnerInterface.TERMINAL
        if verdict.kind is LineKind.APPROVE and not terminal:
            return command_reply("permission_denied", APPROVE_ON_CARD, False)  # not recorded
        if secret_shaped(text) and not (terminal and verdict.kind is LineKind.APPROVE):
            return error_response(403, "secret_shaped")  # not stored, logged or recorded
        if verdict.kind is not LineKind.QUESTION:
            if verdict.refusal is not None:
                if not secret_shaped(text):
                    d.records.put(
                        transport,
                        _Record(digest, "command", "invalid_input", None, now, False),
                    )
                return command_reply("invalid_input", verdict.refusal, False)
            return await run_command(
                text,
                digest,
                transport,
                info.interface,
                info.origin.value,
                language,
                secret_shaped(text),
            )
        # A question: the checks that make a typed 503 of a store that cannot take it.
        if not d.ask_wired:
            return error_response(503, "no_ask")
        if await blocking(d.recovering):
            return error_response(503, "recovery")
        lookup = await blocking(d.connection)
        if lookup.state is InterfaceState.PAUSED:
            return error_response(503, "interface_paused")
        if lookup.state is not InterfaceState.OK or lookup.connection_id is None:
            return error_response(503, "no_telegram")
        connection_id = str(lookup.connection_id)
        caps = QuestionCaps(
            per_hour=d.per_hour,
            cap_window=d.cap_window,
            queue_window=d.queue_window,
            queue_max=QUEUE_MAX,
            now=now,
        )
        chat_id = CLI_CHAT_ID if terminal else APP_CHAT_ID
        outcome = await blocking(
            lambda: d.log.record_interface_question(
                d.ctx,
                connection_id=connection_id,
                chat_id=chat_id,
                provider_message_id=transport,
                text=text,
                caps=caps,
            )
        )
        match outcome.result:
            case QuestionResult.CONFLICT:
                return error_response(409, "ambiguous")
            case QuestionResult.ERASED:
                return error_response(400, "forgotten")
            case QuestionResult.PAUSED:
                return error_response(503, "interface_paused")
            case QuestionResult.MOVED:
                return error_response(503, "connection_moved")
            case QuestionResult.HOURLY_CAP:
                return error_response(429, "hourly_cap")
            case QuestionResult.INTERFACE_CAP:
                return error_response(429, "interface_cap")
            case QuestionResult.QUEUE_FULL:
                return error_response(429, "queue_full")
            case QuestionResult.EXISTING | QuestionResult.STORED:
                turn = outcome.turn
                if turn is None:
                    return error_response(503, "store_busy")
                stored = outcome.result is QuestionResult.STORED
                d.records.put(transport, _Record(digest, "question", None, turn.turn_id, now))
                if stored:
                    d.note_language(transport, language)
                    d.wake()
                    return question_reply(202, turn.turn_id, "queued", False, 1_000)
                view = await blocking(lambda: d.log.turn_view(d.ctx, turn.seq))
                state = "queued" if view is None else _state(d, view, now)[0]
                return question_reply(
                    202, turn.turn_id, state, True, _poll_after(state, turn.created_at, now)
                )
        return error_response(503, "store_busy")

    async def get_turn(request: Request) -> Response:
        seq = _turn_seq(request.path_params["turn_id"])
        if seq is None:
            return error_response(404, "not_found")  # not a turn ID: no read, the same answer

        def read() -> dict[str, object] | None:
            view = d.log.turn_view(d.ctx, seq)
            if view is None:
                return None
            return turn_json(d, view, d.clock.now(), full=True)

        try:
            body = await blocking(read)
        except sqlite3.Error:
            return error_response(503, "busy")
        if body is None:
            return error_response(404, "not_found")
        return json_response(200, json_document({"schema": 1, **body}))

    async def list_turns(request: Request) -> Response:
        params = request.query_params
        limit = DEFAULT_HISTORY
        if "limit" in params:
            raw = params["limit"]
            if not raw.isascii() or not raw.isdigit() or not 1 <= int(raw) <= MAX_HISTORY:
                return error_response(400, "bad_body")
            limit = int(raw)
        before: int | None = None
        if "before" in params:
            before = _turn_seq(params["before"])
            if before is None:
                return error_response(400, "bad_body")

        everything = params.get("scope") == "all"  # `/new` starts an empty thread; this opts out

        def read() -> dict[str, object]:
            views, more = d.log.history(d.ctx, before, limit, current_session_only=not everything)
            now = d.clock.now()
            with d.store.db.reader() as conn:  # one connection for the whole page
                turns = [turn_json(d, v, now, full=False, conn=conn) for v in views]
            return {"schema": 1, "turns": turns, "more": more}

        try:
            body = await blocking(read)
        except sqlite3.Error:
            return error_response(503, "busy")
        return json_response(200, json_document(body))

    return [
        Route("/api/v1/chat/messages", post_message, methods=["POST"]),
        Route("/api/v1/chat/turns/{turn_id}", get_turn, methods=["GET"]),
        Route("/api/v1/chat/turns", list_turns, methods=["GET"]),
    ]


__all__ = [
    "ChatDeps",
    "ChatRecords",
    "InterfaceConnection",
    "InterfaceState",
    "SessionRates",
    "chat_routes",
    "turn_json",
]
