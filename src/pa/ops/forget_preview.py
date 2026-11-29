"""What a forget will reach, said before it runs, and what is left, said after (H5a part B1).

Every owner forget by command (`/forget chat`, a chat of a source, a note, a connection) gets a
counts-only, owner-scoped dry run computed in one read transaction from the same selections the
erasure uses (`pa.db.erasure_reach`), and a runner that previews again just before it runs the
**unchanged** erasure, then reads the rows back. The counts are typed (`ErasureStore`), never text:
no body, note, digest line, reply, task title, handle or chat ID reaches a preview or an
after-report, so it is shown whatever the minimal-replies setting says (D8).

What an erasure cannot reach is named, never counted as erased (`NotReached`): backups keep the text
until they rotate out, Telegram keeps its own copy, an export file is outside erasure, and what the
app server holds for a confirmation is purged by H1b (the `held` seam).

The wording is written by code, in English, from closed vocabularies (AD-30): an erasure report is a
record, not a conversation. The transports show `render_preview` and `render_outcome` as they are.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from pa.core.clock import to_owner_local
from pa.core.ids import ConnectionId
from pa.core.models import RuntimeMode, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.erasure_reach import (
    ErasureReach,
    ErasureStore,
    KeptReason,
    ReachExtras,
    ReadBack,
    reach_of_connection,
    reach_of_events,
    reach_of_note,
    read_back,
)
from pa.db.retention import chat_event_ids, erase_chat
from pa.db.store import Store
from pa.memory.conversation import owner_chat_event_ids, sweep_owner_turns
from pa.memory.evidence import require_owner_channel
from pa.memory.owner_profile import sweep_owner_answers, sweep_profile_pages
from pa.ops.backup import BACKUP_KEEP
from pa.ops.deletion_manifest import EntryKind

if TYPE_CHECKING:
    from pa.memory.notes import OwnerNotes
    from pa.memory.owner_profile import OwnerProfile

# A Telegram reply is clipped at `MAX_REPLY_CHARS` (1,500) by the inbound loop; a preview is
# written under this limit itself so `clip_reply` never cuts its confirm line.
PREVIEW_LIMIT = 1400
CONFIRM_CHAT = "Send /forget chat confirm to do it."
AGAIN_CHAT = "Send /forget chat confirm again to finish."


class ScopeKind(StrEnum):
    CHAT = "chat"
    CHAT_OF_SOURCE = "chat_of_source"
    NOTE = "note"
    CONNECTION = "connection"


class ManifestState(StrEnum):
    """When the deletion record gets its lines: `now` (a record is attached), `at_next_start` (the
    terminal opens its store without one; `reconcile_manifest` writes the lines at the next open),
    `at_confirm` (a note forget opens the record itself and refuses without it)."""

    NOW = "now"
    AT_NEXT_START = "at_next_start"
    AT_CONFIRM = "at_confirm"


class NotReached(StrEnum):
    BACKUPS = "backups"
    TELEGRAM_COPY = "telegram_copy"
    EXPORTS = "exports"
    SOURCE_MESSAGE = "source_message"
    HELD_CONFIRMATIONS = "held_confirmations"
    CHAT_NAMES = "chat_names"
    CONTACT_NAMES = "contact_names"
    BRIDGE_LOG = "bridge_log"
    REBUILT_CACHES = "rebuilt_caches"


_NOT_REACHED_BY_SCOPE: dict[ScopeKind, tuple[NotReached, ...]] = {
    ScopeKind.CHAT: (
        NotReached.BACKUPS,
        NotReached.TELEGRAM_COPY,
        NotReached.EXPORTS,
        NotReached.CONTACT_NAMES,
        NotReached.HELD_CONFIRMATIONS,
        NotReached.REBUILT_CACHES,
    ),
    ScopeKind.CHAT_OF_SOURCE: (
        NotReached.BACKUPS,
        NotReached.CHAT_NAMES,
        NotReached.BRIDGE_LOG,
        NotReached.CONTACT_NAMES,
        NotReached.HELD_CONFIRMATIONS,
        NotReached.REBUILT_CACHES,
    ),
    ScopeKind.NOTE: (
        NotReached.BACKUPS,
        NotReached.EXPORTS,
        NotReached.SOURCE_MESSAGE,
        NotReached.HELD_CONFIRMATIONS,
    ),
    ScopeKind.CONNECTION: (
        NotReached.BACKUPS,
        NotReached.CONTACT_NAMES,
        NotReached.HELD_CONFIRMATIONS,
        NotReached.REBUILT_CACHES,
    ),
}


@dataclass(frozen=True, slots=True)
class ErasureScope:
    """What the `held` seam is asked about: the scope of one forget."""

    kind: ScopeKind
    connection_id: ConnectionId | None = None
    resource_id: str | None = None
    note_id: str | None = None


@dataclass(frozen=True, slots=True)
class ChatRef:
    """One chat of one connection (`john sources exclude <chat> --forget`)."""

    connection_id: ConnectionId
    resource_id: str


Held = Callable[[ErasureScope], int]


@dataclass(frozen=True, slots=True)
class ErasurePreview:
    """What a forget will change, as counts. No field is text read from the database."""

    kind: ScopeKind
    counts: Mapping[ErasureStore, int]
    kept: Mapping[KeptReason, int]
    not_reached: tuple[NotReached, ...]
    manifest: ManifestState
    computed_at: datetime
    held_confirmations: int = 0

    def count(self, store: ErasureStore) -> int:
        return self.counts.get(store, 0)

    @property
    def empty(self) -> bool:
        """Nothing would change. The deletion record alone does not make a forget worth running."""
        return not any(n for s, n in self.counts.items() if s is not ErasureStore.MANIFEST_LINES)


@dataclass(frozen=True, slots=True)
class ForgetOutcome:
    """What one forget did: the preview made just before it ran, what was read back after, and the
    typed failure if the erasure raised or the read-back found something it should not have."""

    preview: ErasurePreview
    read_back: ReadBack | None
    failure: ErrorCategory | None
    finished_at: datetime

    @property
    def left(self) -> Mapping[ErasureStore, int]:
        return self.read_back.left if self.read_back is not None else {}

    @property
    def erased_messages(self) -> int | None:
        """Messages erased, as read back; `None` when the read-back did not run (nothing is then
        known) or for a scope that has no messages to count (a note)."""
        if self.read_back is None or self.preview.kind is ScopeKind.NOTE:
            return None
        total = self.preview.count(ErasureStore.MESSAGES)
        return max(0, total - self.left.get(ErasureStore.MESSAGES, 0))

    @property
    def complete(self) -> bool:
        """Finished and read back clean. Without a read-back nothing is claimed."""
        return self.failure is None and self.read_back is not None and self.read_back.clean


# --- the scope functions -------------------------------------------------------------------------


def _read(store: Store, compute: Callable[[sqlite3.Connection], ErasureReach]) -> ErasureReach:
    try:
        with store.db.reader() as conn:
            return compute(conn)
    except sqlite3.Error as exc:
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE, "the store could not be read; nothing was previewed"
        ) from exc


def _lines_to_write(store: Store, ctx: TrustedContext, reach: ErasureReach) -> int:
    """How many of the revisions the erasure lists would add a line to the deletion record. A read
    of the file, after the snapshot has ended; the manifest is never attached or appended to, and
    `would_append` writes nothing (not even the high-water mark)."""
    manifest = store.deletion_manifest
    if manifest is None:
        return 0
    return sum(
        1
        for connection_id, provider_id, revision in reach.manifest_lines
        if manifest.would_append(
            manifest.event_items(ctx.owner_id, connection_id, provider_id, revision)
        )
    )


def _preview(
    store: Store,
    ctx: TrustedContext,
    reach: ErasureReach,
    kind: ScopeKind,
    scope: ErasureScope,
    held: Held | None,
    now: datetime,
) -> ErasurePreview:
    counts = dict(reach.counts)
    state = ManifestState.AT_NEXT_START
    try:
        if kind is ScopeKind.NOTE:
            state = ManifestState.AT_CONFIRM
            manifest = store.deletion_manifest
            if manifest is not None and reach.count(ErasureStore.NOTES):
                # Only the identity line: each source event's text line needs the note's text,
                # which a preview never reads. The confirm lists those too.
                digest = manifest.note_digest(ctx.owner_id, scope.note_id or "")
                if manifest.would_append([(EntryKind.NOTE_FORGOTTEN, digest)]):
                    counts[ErasureStore.MANIFEST_LINES] = 1
        elif store.deletion_manifest is not None:
            lines = _lines_to_write(store, ctx, reach)
            state = ManifestState.NOW
            if lines:
                counts[ErasureStore.MANIFEST_LINES] = lines
    except PaError:
        # An unreadable record must not stop a forget: the erasure runs first and records after
        # (`reconcile_manifest` repairs), so the preview says the lines come at the next start.
        counts.pop(ErasureStore.MANIFEST_LINES, None)
        if kind is not ScopeKind.NOTE:
            state = ManifestState.AT_NEXT_START
    return ErasurePreview(
        kind=kind,
        counts=counts,
        kept=reach.kept_counts,
        not_reached=_NOT_REACHED_BY_SCOPE[kind],
        manifest=state,
        computed_at=now,
        held_confirmations=max(0, held(scope)) if held is not None else 0,
    )


def _note_reach(
    store: Store, ctx: TrustedContext, notes: OwnerNotes, note_id: str
) -> Callable[[sqlite3.Connection], ErasureReach]:
    """The note's reach, after two checks: an owner channel, and `notes` belongs to `store` (a
    preview read from one database must not be followed by a forget in another)."""
    require_owner_channel(ctx)
    if notes.store is not store:
        raise PaError(ErrorCategory.INVALID_INPUT, "the notes belong to a different store")
    return lambda conn: reach_of_note(
        conn,
        ctx,
        note_id,
        history=lambda c: notes.forget_history(c, ctx.owner_id, note_id),
    )


def _forget_chat_reach(store: Store, ctx: TrustedContext) -> ErasureReach:
    return _read(
        store,
        lambda conn: reach_of_events(
            conn,
            ctx,
            lambda c: owner_chat_event_ids(c, ctx),
            extras=lambda c: ReachExtras(
                turns=sweep_owner_turns(c, ctx, apply=False),
                pages=sweep_profile_pages(c, ctx, apply=False),
                answers=sweep_owner_answers(c, ctx, apply=False),
            ),
            scope=ScopeKind.CHAT.value,
        ),
    )


def preview_forget_chat(
    store: Store,
    ctx: TrustedContext,
    *,
    held: Held | None = None,
    now: datetime | None = None,
    confirm: str | None = None,
) -> ErasurePreview:
    """`/forget chat`: every retained owner chat message and what is built from it, plus the two
    owner-wide sweeps `forget_chat` runs even when there is no message left."""
    require_owner_channel(ctx)
    check_report_strings(ScopeKind.CHAT, confirm=confirm)
    reach = _forget_chat_reach(store, ctx)
    return _preview(
        store,
        ctx,
        reach,
        ScopeKind.CHAT,
        ErasureScope(ScopeKind.CHAT),
        held,
        now or datetime.now(UTC),
    )


def _erase_chat_reach(store: Store, ctx: TrustedContext, chat: ChatRef) -> ErasureReach:
    return _read(
        store,
        lambda conn: reach_of_events(
            conn,
            ctx,
            lambda c: chat_event_ids(c, ctx, chat.connection_id, chat.resource_id),
            skip_erased=True,
            scope=ScopeKind.CHAT_OF_SOURCE.value,
        ),
    )


def preview_erase_chat(
    store: Store,
    ctx: TrustedContext,
    chat: ChatRef,
    *,
    held: Held | None = None,
    now: datetime | None = None,
    confirm: str | None = None,
) -> ErasurePreview:
    """`john sources exclude <chat> --forget` for one connection: every retained message of the
    chat (`erase_chat`) and what is built from it."""
    require_owner_channel(ctx)
    check_report_strings(ScopeKind.CHAT_OF_SOURCE, confirm=confirm)
    reach = _erase_chat_reach(store, ctx, chat)
    scope = ErasureScope(ScopeKind.CHAT_OF_SOURCE, chat.connection_id, chat.resource_id)
    return _preview(
        store, ctx, reach, ScopeKind.CHAT_OF_SOURCE, scope, held, now or datetime.now(UTC)
    )


def preview_forget_note(
    store: Store,
    ctx: TrustedContext,
    notes: OwnerNotes,
    note_id: str,
    *,
    held: Held | None = None,
    now: datetime | None = None,
    confirm: str | None = None,
) -> ErasurePreview:
    """Forgetting one note. An unknown note is `invalid_input`, as `OwnerNotes.forget` says. `notes`
    gives the history selections `forget` itself uses and must belong to `store`; this module does
    not import `pa.memory.notes`, which `tests/policy/test_evaluation_closure.py` keeps out of
    what `pa.evaluation` reaches."""
    check_report_strings(ScopeKind.NOTE, confirm=confirm)
    reach = _read(store, _note_reach(store, ctx, notes, note_id))
    return _preview(
        store,
        ctx,
        reach,
        ScopeKind.NOTE,
        ErasureScope(ScopeKind.NOTE, note_id=note_id),
        held,
        now or datetime.now(UTC),
    )


def preview_forget_connection(
    store: Store,
    ctx: TrustedContext,
    connection_id: ConnectionId,
    *,
    held: Held | None = None,
    now: datetime | None = None,
    confirm: str | None = None,
) -> ErasurePreview:
    """Forgetting a connection (`set_connection_state(..., FORGOTTEN)`). A reader only: no command
    runs it (D6)."""
    require_owner_channel(ctx)
    check_report_strings(ScopeKind.CONNECTION, confirm=confirm)
    reach = _read(store, lambda conn: reach_of_connection(conn, ctx, connection_id))
    return _preview(
        store,
        ctx,
        reach,
        ScopeKind.CONNECTION,
        ErasureScope(ScopeKind.CONNECTION, connection_id),
        held,
        now or datetime.now(UTC),
    )


# --- the runners ---------------------------------------------------------------------------------


def _failure_of(exc: BaseException) -> ErrorCategory:
    if isinstance(exc, PaError):
        return exc.category
    return ErrorCategory.SOURCE_UNAVAILABLE  # a store error: nothing else is known of it


def _run(
    store: Store,
    ctx: TrustedContext,
    preview: ErasurePreview,
    reach: ErasureReach,
    erase: Callable[[], object],
    rescan: Callable[[sqlite3.Connection], list[str]] | None,
    clock: Callable[[], datetime],
) -> ForgetOutcome:
    """Run the unchanged erasure, then read back. The erasure runs even when the preview found
    nothing: it is idempotent and ends with the WAL scrub, which a retry after a failure needs even
    if every row is already gone. The preview only feeds the report."""
    failure: ErrorCategory | None = None
    try:
        erase()
    except (PaError, sqlite3.Error) as exc:
        failure = _failure_of(exc)
    back: ReadBack | None = None
    try:
        with store.db.reader() as conn:
            back = read_back(conn, ctx, reach, rescan=rescan)
    except sqlite3.Error:
        failure = failure or ErrorCategory.SOURCE_UNAVAILABLE
    if failure is None and back is not None and back.left:
        failure = ErrorCategory.VERIFIER_FAILED  # something the erasure should have changed stands
    return ForgetOutcome(preview, back, failure, clock())


def forget_chat_checked(
    store: Store,
    ctx: TrustedContext,
    profile: OwnerProfile,
    *,
    held: Held | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    confirm: str | None = None,
    again: str | None = None,
) -> ForgetOutcome:
    """`/forget chat confirm`: preview again (a message stored since the ask is erased and
    counted), run `OwnerProfile.forget_chat` unchanged, read back. `confirm` and `again` are the
    lines the caller will print; they are checked against the worst case before anything runs."""
    require_owner_channel(ctx)
    check_report_strings(ScopeKind.CHAT, confirm, again)
    reach = _forget_chat_reach(store, ctx)
    preview = _preview(
        store, ctx, reach, ScopeKind.CHAT, ErasureScope(ScopeKind.CHAT), held, clock()
    )
    return _run(
        store,
        ctx,
        preview,
        reach,
        lambda: profile.forget_chat(ctx),
        lambda conn: [str(i) for i in owner_chat_event_ids(conn, ctx)],
        clock,
    )


def erase_chat_checked(
    store: Store,
    ctx: TrustedContext,
    chat: ChatRef,
    *,
    held: Held | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    confirm: str | None = None,
    again: str | None = None,
) -> ForgetOutcome:
    """`john sources exclude <chat> --forget` for one connection: preview again, `erase_chat`
    unchanged, read back. The caller's lines are checked before anything runs."""
    require_owner_channel(ctx)
    check_report_strings(ScopeKind.CHAT_OF_SOURCE, confirm, again)
    reach = _erase_chat_reach(store, ctx, chat)
    scope = ErasureScope(ScopeKind.CHAT_OF_SOURCE, chat.connection_id, chat.resource_id)
    preview = _preview(store, ctx, reach, ScopeKind.CHAT_OF_SOURCE, scope, held, clock())
    return _run(
        store,
        ctx,
        preview,
        reach,
        lambda: erase_chat(store, ctx, chat.connection_id, chat.resource_id),
        lambda conn: [
            str(i) for i in chat_event_ids(conn, ctx, chat.connection_id, chat.resource_id)
        ],
        clock,
    )


def forget_note_checked(
    store: Store,
    ctx: TrustedContext,
    notes: OwnerNotes,
    note_id: str,
    *,
    turn_id: str,
    held: Held | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    confirm: str | None = None,
    again: str | None = None,
) -> ForgetOutcome:
    """A note forget: preview again, `OwnerNotes.forget` unchanged, read back. Personal data is
    never forgotten without the deletion record (a restored backup would bring the note back), so
    in personal mode with no manifest attached this refuses before anything changes, as the memory
    view's `_NO_MANIFEST` does. The caller's lines are checked before anything runs."""
    check_report_strings(ScopeKind.NOTE, confirm, again)
    if ctx.mode is RuntimeMode.PERSONAL and store.deletion_manifest is None:
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE,
            "the erasure record could not be opened, so nothing was forgotten",
        )
    reach = _read(store, _note_reach(store, ctx, notes, note_id))
    scope = ErasureScope(ScopeKind.NOTE, note_id=note_id)
    preview = _preview(store, ctx, reach, ScopeKind.NOTE, scope, held, clock())
    return _run(
        store,
        ctx,
        preview,
        reach,
        lambda: notes.forget(ctx, note_id, turn_id=turn_id),
        None,
        clock,
    )


# --- the words -----------------------------------------------------------------------------------

# One line per group, in this order; a store is named only when its count is above zero. The
# labels are short on purpose: with every store at its largest the longest report still fits the
# limit without cutting a line (`tests/unit/test_forget_preview_render.py`).
_GROUPS: tuple[tuple[str, tuple[tuple[ErasureStore, str], ...]], ...] = (
    (
        "messages",
        (
            (ErasureStore.MESSAGES, "messages"),
            (ErasureStore.STAGED_RESEARCH, "web reads"),
            (ErasureStore.MESSAGE_TEXTS, "texts"),
            (ErasureStore.QUARANTINE_ROWS, "held items"),
            (ErasureStore.STAGED_COPIES, "copies"),
            (ErasureStore.CALENDAR_SLOTS, "calendar"),
        ),
    ),
    (
        "chat",
        (
            (ErasureStore.TURNS, "your turns"),
            (ErasureStore.REPLIES_DELETED, "replies deleted"),
            (ErasureStore.REPLIES_BLANKED, "replies blanked"),
        ),
    ),
    (
        "search",
        (
            (ErasureStore.CHUNKS, "chunks"),
            (ErasureStore.EVIDENCE_INDEX_ROWS, "index rows"),
            (ErasureStore.VECTORS, "vectors"),
            (ErasureStore.MEMORY_ENTRIES, "memory entries"),
            (ErasureStore.OBSERVATION_CHUNKS, "web chunks"),
            (ErasureStore.WORKFLOW_CHUNKS, "workflow chunks"),
            (ErasureStore.REFERENCE_CHUNKS, "site chunks"),
            (ErasureStore.PAGE_REGIONS, "snapshots"),
        ),
    ),
    (
        "memory",
        (
            (ErasureStore.NOTES, "notes"),
            (ErasureStore.PROFILE_LINES, "profile lines"),
            (ErasureStore.DIGEST_LINES, "digest lines"),
            (ErasureStore.DIGEST_LINES_SHARED, "shared digests"),
            (ErasureStore.HISTORY_ROWS, "history rows"),
            (ErasureStore.FACTS, "facts"),
            (ErasureStore.ALIASES, "handles"),
            (ErasureStore.PAGES_ERASED, "pages"),
            (ErasureStore.CHAT_SKILLS, "skills I wrote"),
            (ErasureStore.SKILLS_SUSPENDED, "skills off"),
            (ErasureStore.SKILL_VERSIONS, "skill versions"),
        ),
    ),
    (
        "tasks",
        (
            (ErasureStore.TASKS_REDACTED, "tasks"),
            (ErasureStore.STEP_LABELS, "steps"),
            (ErasureStore.RUN_OUTPUTS, "cached runs"),
        ),
    ),
    (
        "unsent",
        (
            (ErasureStore.ANSWERS_CANCELLED, "answers"),
            (ErasureStore.COMMAND_REPLIES_CANCELLED, "command replies"),
            (ErasureStore.BRIEFINGS_CANCELLED, "briefings"),
            (ErasureStore.ACTIONS_CANCELLED, "other changes"),
            (ErasureStore.ACTIONS_REDACTED, "cleared copies"),
        ),
    ),
    ("sites", ((ErasureStore.WEB_SITES, "trusted sites"),)),
)

_KEPT_WORDS = {
    KeptReason.OWNER_TASK: "your own tasks",
    KeptReason.SHARED_TEXT: "shared texts",
    KeptReason.PAGE_STILL_SUPPORTED: "pages with other sources",
    KeptReason.DISPATCHING: "notices in flight",
}

_NOT_REACHED_WORDS = {
    NotReached.BACKUPS: (
        f"backups made before now keep it until they rotate out (the newest {BACKUP_KEEP}, one a "
        "day by default)"
    ),
    NotReached.TELEGRAM_COPY: "the Telegram chat itself",
    NotReached.EXPORTS: "export files",
    NotReached.SOURCE_MESSAGE: "the note's source message",
    NotReached.HELD_CONFIRMATIONS: "app confirmations",
    NotReached.CHAT_NAMES: "saved chat names",
    NotReached.CONTACT_NAMES: "names you confirmed",
    NotReached.BRIDGE_LOG: "the bridge log",
    NotReached.REBUILT_CACHES: "prepared work (rebuilt)",
}

_MANIFEST_WORDS = {
    ManifestState.NOW: "listed now",
    ManifestState.AT_NEXT_START: "listed at the next start",
    ManifestState.AT_CONFIRM: "listed at confirm",
}

_HEADS = {
    ScopeKind.CHAT: "This erases everything I stored from our chat. It reaches:",
    ScopeKind.CHAT_OF_SOURCE: (
        "This erases the messages of this chat and what was built from them. It reaches:"
    ),
    ScopeKind.NOTE: "This forgets this note. It reaches:",
    ScopeKind.CONNECTION: "This forgets this connection and everything from it. It reaches:",
}

# Lines are dropped, when a report has to be cut, in this order: the least consequential group
# first (search entries and caches), the ones an owner cares most about (tasks, unsent answers,
# trusted sites, the deletion record) last.
_RANK = {
    "search": 0,
    "chat": 1,
    "messages": 2,
    "memory": 3,
    "tasks": 4,
    "unsent": 5,
    "sites": 6,
}
_MANIFEST_RANK = 7

Line = tuple[int, str]


def _store_lines(counts: Mapping[ErasureStore, int]) -> list[Line]:
    lines: list[Line] = []
    for head, members in _GROUPS:
        parts = [f"{label}: {counts[store]}" for store, label in members if counts.get(store, 0)]
        if parts:
            lines.append((_RANK[head], "· " + "; ".join(parts)))
    return lines


def _manifest_line(preview: ErasurePreview) -> Line | None:
    lines = preview.counts.get(ErasureStore.MANIFEST_LINES, 0)
    if not lines and preview.manifest is ManifestState.NOW:
        return None
    word = _MANIFEST_WORDS[preview.manifest]
    unit = "notes" if preview.kind is ScopeKind.NOTE else "messages"
    if lines:
        return (_MANIFEST_RANK, f"· deletion record: {lines} {unit} {word}")
    return (_MANIFEST_RANK, f"· deletion record: {word}")


def _kept_line(kept: Mapping[KeptReason, int]) -> str | None:
    parts = [f"{_KEPT_WORDS[r]}: {n}" for r, n in kept.items() if n]
    return "Kept: " + "; ".join(parts) if parts else None


# Local stores a caller removes besides the database (`john sources exclude --forget` blanks the
# logged text and removes the chat's saved name). Only these two can be named as removed.
_ALSO_WORDS = {
    NotReached.CHAT_NAMES: "the chat's saved name",
    NotReached.BRIDGE_LOG: "the logged text of this chat",
}


def _also_removed_line(removed: frozenset[NotReached]) -> str | None:
    parts = [word for item, word in _ALSO_WORDS.items() if item in removed]
    return "Also removed: " + "; ".join(parts) + "." if parts else None


def _not_reached_line(preview: ErasurePreview, removed: frozenset[NotReached] = frozenset()) -> str:
    parts = []
    for item in preview.not_reached:
        if item in removed:
            continue
        word = _NOT_REACHED_WORDS[item]
        if item is NotReached.HELD_CONFIRMATIONS and preview.held_confirmations:
            word = f"{word} ({preview.held_confirmations})"
        parts.append(word)
    return "Not reached: " + "; ".join(parts) + "."


def _fit(head: list[str], lines: list[Line], tail: list[str], limit: int) -> str:
    """Join the lines under `limit`. The head and the tail (kept, not reached, confirm or again)
    always stay; whole store lines go, least consequential first, and one line says how many. A
    head and tail that cannot fit are a programming error, so this raises rather than return more
    than the limit."""
    if len("\n".join([*head, *tail])) > limit:
        raise ValueError("the fixed lines of a forget report do not fit its limit")
    shown = list(range(len(lines)))
    drop_order = iter(sorted(range(len(lines)), key=lambda i: (lines[i][0], -i)))
    while True:
        dropped = len(lines) - len(shown)
        mid = [lines[i][1] for i in shown] + (
            [f"+{dropped} more lines not shown"] if dropped else []
        )
        text = "\n".join([*head, *mid, *tail])
        if len(text) <= limit:
            return text
        if not shown:
            raise ValueError("a forget report does not fit its limit even with every line cut")
        shown.remove(next(drop_order))


def render_preview(
    preview: ErasurePreview,
    confirm: str | None = None,
    *,
    limit: int = PREVIEW_LIMIT,
    also_removed: frozenset[NotReached] = frozenset(),
) -> str:
    """The preview as the owner reads it: a head, one line per store group above zero, the kept
    line, the not-reached line, and the confirm line (`CONFIRM_CHAT` for `/forget chat`)."""
    lines = _store_lines(preview.counts)
    manifest = _manifest_line(preview)
    if manifest:
        lines.append(manifest)
    tail = [
        line
        for line in (
            _kept_line(preview.kept),
            _also_removed_line(also_removed),
            _not_reached_line(preview, also_removed),
        )
        if line
    ]
    tail_confirm = (
        confirm
        if confirm is not None
        else (CONFIRM_CHAT if preview.kind is ScopeKind.CHAT else None)
    )
    if tail_confirm:
        tail.append(tail_confirm)
    return _fit([_HEADS[preview.kind]], lines, tail, limit)


def _erased_counts(outcome: ForgetOutcome) -> dict[ErasureStore, int]:
    counts = dict(outcome.preview.counts)
    for store, still in outcome.left.items():
        counts[store] = max(0, counts.get(store, 0) - still)
    return counts


_NOTE_STORES = (ErasureStore.NOTES, ErasureStore.PROFILE_LINES, ErasureStore.DIGEST_LINES)


def render_outcome(
    outcome: ForgetOutcome,
    again: str | None = None,
    *,
    limit: int = PREVIEW_LIMIT,
    also_removed: frozenset[NotReached] = frozenset(),
) -> str:
    """The after-report. Only what the read-back saw is stated: what was erased (counts, then the
    day in Europe/Brussels), what is left and why, and, when it did not finish, how to finish
    (`again`, the command that runs the forget once more; `AGAIN_CHAT` for `/forget chat`). When
    the read-back did not run, it says so and prints no number. `also_removed` names the local
    stores the caller really removed besides the database; only those are claimed, and they leave
    the not-reached line."""
    preview = outcome.preview
    day = to_owner_local(outcome.finished_at).date().isoformat()
    again_line = (
        again if again is not None else (AGAIN_CHAT if preview.kind is ScopeKind.CHAT else None)
    )
    back = outcome.read_back
    not_reached = _not_reached_line(preview, also_removed)
    also = _also_removed_line(also_removed)
    if back is None:
        why = f" ({outcome.failure.value})" if outcome.failure is not None else ""
        head = [
            f"Could not check afterwards{why}, so I cannot say what was erased "
            "or what is still stored."
        ]
        fixed = [*([also] if also else []), not_reached, *([again_line] if again_line else [])]
        return _fit(head, [], fixed, limit)
    if outcome.failure is None and preview.empty and back.clean:
        return f"Nothing was stored that this reaches, so nothing changed. ({day})"
    note = preview.kind is ScopeKind.NOTE
    tail: list[str] = []
    if outcome.failure is None:
        if note:
            head = [f"Forgot 1 note on {day}:"]
        elif preview.empty:
            head = [f"After the erasure ({day}):"]  # nothing was listed, so nothing is claimed
        else:
            head = [f"Erased on {day}:"]
        body = _store_lines(_erased_counts(outcome))
        manifest = _manifest_line(preview)
        if manifest:
            body.append(manifest)
    else:
        body = _store_lines(back.left)
        built = " with what was built from {}:" if body else "."
        if note:
            first = (
                "1 note still stored"
                if any(s in back.left for s in _NOTE_STORES)
                else ("the note is gone")
            )
            head = [f"Not finished ({outcome.failure.value}): {first}" + built.format("it")]
        else:
            total = preview.count(ErasureStore.MESSAGES)
            still = outcome.left.get(ErasureStore.MESSAGES, 0)
            if total:
                head = [
                    f"Not finished ({outcome.failure.value}): {total - still} of {total} "
                    f"messages erased; {still} still stored" + built.format("them")
                ]
            else:
                head = [
                    f"Not finished ({outcome.failure.value}): the erasure could not finish"
                    + built.format("them")
                ]
    if back.stored_since_preview and not note:
        tail.append(f"{back.stored_since_preview} messages arrived meanwhile and are stored.")
    elif outcome.failure is None and not back.left:
        tail.append("Checked afterwards: everything listed above is gone.")
    kept = _kept_line(back.kept)
    if kept:
        tail.append(kept)
    if back.epoch_moved is False:
        tail.append("Prepared work was not set aside as expected.")
    if also:
        tail.append(also)
    tail.append(not_reached)
    if again_line and (outcome.failure is not None or back.stored_since_preview):
        tail.append(again_line)
    return _fit(head, body, tail, limit)


def _worst_preview(kind: ScopeKind, manifest: ManifestState) -> ErasurePreview:
    big = 9_999_999
    return ErasurePreview(
        kind=kind,
        counts={s: big for s in ErasureStore},
        kept={r: big for r in KeptReason},
        not_reached=tuple(NotReached),
        manifest=manifest,
        computed_at=datetime.now(UTC),
        held_confirmations=big,
    )


def check_report_strings(
    kind: ScopeKind,
    confirm: str | None = None,
    again: str | None = None,
    also_removed: frozenset[NotReached] = frozenset(),
) -> None:
    """Refuse (`invalid_input`) a confirm or again line that cannot fit beside the worst-case report
    of this scope. Runs before an erasure so the report that follows it can always be written: a
    line too long would otherwise raise after the data was gone."""
    try:
        for state in ManifestState:
            preview = _worst_preview(kind, state)
            render_preview(preview, confirm, also_removed=also_removed)
            back = ReadBack(
                {s: 9_999_999 for s in ErasureStore},
                {r: 9_999_999 for r in KeptReason},
                9_999_999,
                True,
            )
            worst = ForgetOutcome(preview, back, ErrorCategory.VERIFIER_FAILED, preview.computed_at)
            render_outcome(worst, again, also_removed=also_removed)
    except ValueError as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, "a report line is too long to print") from exc


# --- the app ------------------------------------------------------------------------------------


def preview_parts(preview: ErasurePreview, confirm: str | None = None) -> list[dict[str, object]]:
    """The card parts of a held confirmation (APP-api-v1, S6): every line is code-written fixed
    text, with no origin and nothing altered."""
    return [
        {"t": "fixed", "origin": None, "altered": False, "text": line}
        for line in render_preview(preview, confirm).split("\n")
    ]


def preview_to_json(preview: ErasurePreview) -> dict[str, object]:
    """The view model of a preview: closed names and integers only."""
    return {
        "kind": preview.kind.value,
        "counts": {s.value: n for s, n in sorted(preview.counts.items()) if n},
        "kept": {r.value: n for r, n in sorted(preview.kept.items()) if n},
        "not_reached": [n.value for n in preview.not_reached],
        "manifest": preview.manifest.value,
        "held_confirmations": preview.held_confirmations,
        "computed_at": preview.computed_at.astimezone(UTC).isoformat(),
        "empty": preview.empty,
    }
