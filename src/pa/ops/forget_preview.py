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
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from pa.core.clock import to_owner_local
from pa.core.ids import ConnectionId, EventId
from pa.core.models import OwnerInterface, RuntimeMode, TrustedContext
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
    reach_of_note_sources,
    read_back,
)
from pa.db.retention import Swept, chat_event_ids, erase_chat, erase_event_body
from pa.db.store import Store
from pa.memory.conversation import interface_of, owner_chat_event_ids, sweep_owner_turns
from pa.memory.evidence import require_owner_channel
from pa.memory.owner_profile import sweep_owner_answers, sweep_profile_pages
from pa.ops.backup import BACKUP_KEEP
from pa.ops.deletion_manifest import EntryKind

if TYPE_CHECKING:
    from pa.memory.notes import OwnerNotes
    from pa.memory.owner_profile import OwnerProfile

# A Telegram reply is clipped at `MAX_REPLY_CHARS` (1,500) by the inbound loop; a preview is
# written under this limit itself so `clip_reply` never cuts its confirm line.
PREVIEW_LIMIT = 1500  # the worst case is 1,475 since AD-35 added four stores
_WORST = 9_999_999  # the largest count a report line is measured with
CONFIRM_CHAT = "Send /forget chat confirm to do it."
AGAIN_CHAT = "Send /forget chat confirm again to finish."
# Said after a forget that finished and read back clean (SF-c idea 6): `reapply_deletions` runs on a
# restored backup, so the restore does not bring the text back.
MANIFEST_KEEPS_LINE = "The deletion record keeps it erased if a backup is restored."


class ScopeKind(StrEnum):
    CHAT = "chat"
    CHAT_OF_SOURCE = "chat_of_source"
    NOTE = "note"
    NOTE_SOURCES = "note_sources"  # a note, then the owner's own messages it came from (H5b)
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
    # The members a combined preview may name; `_sources_preview` picks the true ones, so a member
    # that cannot apply (no Telegram message, no other source) is never claimed.
    ScopeKind.NOTE_SOURCES: (
        NotReached.BACKUPS,
        NotReached.TELEGRAM_COPY,
        NotReached.EXPORTS,
        NotReached.SOURCE_MESSAGE,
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
    # H5b, the note-and-messages scope only. `sources_offered` is also filled for a note forget (how
    # many of the owner's own messages the note came from). All are counts: no text.
    sources_offered: int = 0
    note_present: bool = False
    also: Mapping[ErasureStore, int] = field(default_factory=dict)
    also_pinned: Mapping[ErasureStore, int] = field(default_factory=dict)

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
    # The note-and-messages run stopped at the note (the record or the forget failed), so no
    # message was touched; `note_stored` says whether the note is still there.
    halted_at_note: bool = False
    note_stored: bool = False
    # Messages are still stored but no note leads to them any more: erasing one message deletes
    # every derivation row of every note that cites it, so a half-way stop strands the rest. The
    # report then says so instead of offering an again line that would find nothing.
    stranded: bool = False

    @property
    def left(self) -> Mapping[ErasureStore, int]:
        return self.read_back.left if self.read_back is not None else {}

    @property
    def erased_messages(self) -> int | None:
        """Messages erased, as read back; `None` when the read-back did not run (nothing is then
        known) or for a scope that has no messages to count (a note)."""
        if self.read_back is None or self.preview.kind is ScopeKind.NOTE:
            return None
        if self.halted_at_note:
            return 0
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
    *,
    sources_offered: int = 0,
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
        sources_offered=sources_offered,
    )


def _note_reach(
    store: Store,
    ctx: TrustedContext,
    notes: OwnerNotes,
    note_id: str,
    offered: list[int] | None = None,
) -> Callable[[sqlite3.Connection], ErasureReach]:
    """The note's reach, after two checks: an owner channel, and `notes` belongs to `store` (a
    preview read from one database must not be followed by a forget in another). When `offered`
    is given, the count of the owner's own messages the note came from is read inside the same
    snapshot (the `history` read runs there) and put in it."""
    require_owner_channel(ctx)
    if notes.store is not store:
        raise PaError(ErrorCategory.INVALID_INPUT, "the notes belong to a different store")

    def history(c: sqlite3.Connection) -> Swept:
        if offered is not None:
            offered[:] = [len(notes.owner_sources(c, ctx.owner_id, note_id))]
        return notes.forget_history(c, ctx.owner_id, note_id)

    return lambda conn: reach_of_note(conn, ctx, note_id, history=history)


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
    offer: Callable[[int], str] | None = None,
) -> ErasurePreview:
    """Forgetting one note. `offer` builds the caller's offer line from a message count; it is
    only measured here (the worst case must fit beside the preview). An unknown note is
    `invalid_input`, as `OwnerNotes.forget` says. `notes` gives the history selections `forget`
    itself uses and must belong to `store`; this module does not import `pa.memory.notes`, which
    `tests/policy/test_evaluation_closure.py` keeps out of what `pa.evaluation` reaches."""
    check_report_strings(
        ScopeKind.NOTE, confirm=confirm, offer=None if offer is None else offer(_WORST)
    )
    offered: list[int] = [0]
    reach = _read(store, _note_reach(store, ctx, notes, note_id, offered))
    return _preview(
        store,
        ctx,
        reach,
        ScopeKind.NOTE,
        ErasureScope(ScopeKind.NOTE, note_id=note_id),
        held,
        now or datetime.now(UTC),
        sources_offered=offered[0],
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
    offer: Callable[[int], str] | None = None,
) -> ForgetOutcome:
    """A note forget: preview again, `OwnerNotes.forget` unchanged, read back. Personal data is
    never forgotten without the deletion record (a restored backup would bring the note back), so
    in personal mode with no manifest attached this refuses before anything changes, as the memory
    view's `_NO_MANIFEST` does. The caller's lines are checked before anything runs."""
    check_report_strings(
        ScopeKind.NOTE, confirm, again, offer=None if offer is None else offer(_WORST)
    )
    if ctx.mode is RuntimeMode.PERSONAL and store.deletion_manifest is None:
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE,
            "the erasure record could not be opened, so nothing was forgotten",
        )
    offered: list[int] = [0]
    reach = _read(store, _note_reach(store, ctx, notes, note_id, offered))
    scope = ErasureScope(ScopeKind.NOTE, note_id=note_id)
    preview = _preview(
        store, ctx, reach, ScopeKind.NOTE, scope, held, clock(), sources_offered=offered[0]
    )
    return _run(
        store,
        ctx,
        preview,
        reach,
        lambda: notes.forget(ctx, note_id, turn_id=turn_id),
        None,
        clock,
    )


# --- a note and the owner's own messages it came from (H5b) -------------------------------------

_NOTE_STORES = (ErasureStore.NOTES, ErasureStore.PROFILE_LINES, ErasureStore.DIGEST_LINES)
STRANDED_LINE = (
    "The rest is no longer tied to a note; /forget chat shows what erasing all your messages "
    "reaches."
)
# What else rests on the messages (design 5): named in the "also built" line, never silently.
ALSO_STORES = (
    ErasureStore.NOTES,
    ErasureStore.PROFILE_LINES,
    ErasureStore.DIGEST_LINES,
    ErasureStore.FACTS,
    ErasureStore.CHAT_SKILLS,
    ErasureStore.SKILL_VERSIONS,
    ErasureStore.PAGES_ERASED,
    ErasureStore.TASKS_REDACTED,
)


def _check_known_note(ctx: TrustedContext, notes: OwnerNotes, note_id: str) -> None:
    """The note is one of the owner's current notes or a forgotten one whose derivations survive
    (`forgotten_with_sources`). Anything else is `invalid_input`: the same answer for a foreign,
    evicted, pruned or made-up ID."""
    try:
        known = any(n.note_id == note_id for n in notes.list(ctx)) or (
            note_id in notes.forgotten_with_sources(ctx)
        )
    except sqlite3.Error as exc:
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE, "the store could not be read; nothing was previewed"
        ) from exc
    if not known:
        raise PaError(ErrorCategory.INVALID_INPUT, "unknown note")


def _sources_reach(
    store: Store, ctx: TrustedContext, notes: OwnerNotes, note_id: str
) -> tuple[ErasureReach, int]:
    """The combined reach in one snapshot, and how many of the note's sources are not offered
    (read in the same snapshot)."""
    require_owner_channel(ctx)
    if notes.store is not store:
        raise PaError(ErrorCategory.INVALID_INPUT, "the notes belong to a different store")
    _check_known_note(ctx, notes, note_id)
    unoffered = [0]

    def sources(conn: sqlite3.Connection) -> list[str]:
        unoffered[0] = notes.unoffered_sources(conn, ctx.owner_id, note_id)
        return [str(e) for e in notes.owner_sources(conn, ctx.owner_id, note_id)]

    reach = _read(
        store,
        lambda conn: reach_of_note_sources(
            conn,
            ctx,
            note_id,
            sources,
            history=lambda c: notes.forget_history(c, ctx.owner_id, note_id),
        ),
    )
    return reach, unoffered[0]


def _sources_preview(
    store: Store,
    ctx: TrustedContext,
    reach: ErasureReach,
    note_id: str,
    unoffered: int,
    held: Held | None,
    now: datetime,
) -> ErasurePreview:
    counts = dict(reach.counts)
    present = any((note_id,) in reach.identities.get(s, frozenset()) for s in _NOTE_STORES)
    also: dict[ErasureStore, int] = {}
    for kind_store in ALSO_STORES:
        n = reach.count(kind_store)
        if present and (note_id,) in reach.identities.get(kind_store, frozenset()):
            n -= 1  # the note itself is not "other memory"
        if n > 0:
            also[kind_store] = n
    # A pin never protects a note from the erasure of its source: count the pinned ones in the
    # store each belongs to, so the line names the pin on the item it is on.
    pinned: dict[ErasureStore, int] = {}
    for kind_store in _NOTE_STORES:
        ids = {i[0] for i in reach.identities.get(kind_store, frozenset())} - {note_id}
        if ids & reach.pinned:
            pinned[kind_store] = len(ids & reach.pinned)
    state = ManifestState.AT_CONFIRM
    manifest = store.deletion_manifest
    if manifest is not None:
        state = ManifestState.NOW
        try:
            lines = _lines_to_write(store, ctx, reach)
            if present:
                digest = manifest.note_digest(ctx.owner_id, note_id)
                if manifest.would_append([(EntryKind.NOTE_FORGOTTEN, digest)]):
                    lines += 1
            if lines:
                counts[ErasureStore.MANIFEST_LINES] = lines
        except PaError:
            # An unreadable record must not stop a forget: the lines come at the next start.
            counts.pop(ErasureStore.MANIFEST_LINES, None)
            state = ManifestState.AT_CONFIRM
    offered = set(reach.named)
    telegram = any(
        f.event_id in offered and interface_of(f.resource_id) is OwnerInterface.TELEGRAM
        for f in reach.events
    )
    not_reached = tuple(
        item
        for item in _NOT_REACHED_BY_SCOPE[ScopeKind.NOTE_SOURCES]
        if (item is not NotReached.TELEGRAM_COPY or telegram)
        and (item is not NotReached.SOURCE_MESSAGE or unoffered > 0)
    )
    scope = ErasureScope(ScopeKind.NOTE_SOURCES, note_id=note_id)
    return ErasurePreview(
        kind=ScopeKind.NOTE_SOURCES,
        counts=counts,
        kept=reach.kept_counts,
        not_reached=not_reached,
        manifest=state,
        computed_at=now,
        held_confirmations=max(0, held(scope)) if held is not None else 0,
        sources_offered=len(reach.named),
        note_present=present,
        also=also,
        also_pinned=pinned,
    )


def preview_forget_note_sources(
    store: Store,
    ctx: TrustedContext,
    notes: OwnerNotes,
    note_id: str,
    *,
    held: Held | None = None,
    now: datetime | None = None,
    confirm: str | None = None,
) -> ErasurePreview:
    """Forgetting a note and erasing the owner's own messages it came from (`/memory forget <id>
    messages`): one read, nothing opened or written. A forgotten note (history row, derivations
    kept) is previewed without its removal."""
    require_owner_channel(ctx)
    check_report_strings(ScopeKind.NOTE_SOURCES, confirm=confirm)
    reach, unoffered = _sources_reach(store, ctx, notes, note_id)
    return _sources_preview(store, ctx, reach, note_id, unoffered, held, now or datetime.now(UTC))


def forget_note_sources_checked(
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
    """`/memory forget <id> messages confirm`: preview again, then the unchanged `OwnerNotes.forget`
    (when the note still exists), then `erase_event_body` on each offered message in the reach's
    order, stopping at the first failure; one final checkpoint whatever happened (a checkpoint that
    failed inside an erasure is retried here, and a repeat with nothing left still scrubs the WAL);
    then the read-back, whose rescan reads the note's offered messages again. Personal data is never
    forgotten without the deletion record, so personal mode without one refuses first."""
    require_owner_channel(ctx)
    check_report_strings(ScopeKind.NOTE_SOURCES, confirm, again)
    if ctx.mode is RuntimeMode.PERSONAL and store.deletion_manifest is None:
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE,
            "the erasure record could not be opened, so nothing was forgotten",
        )
    reach, unoffered = _sources_reach(store, ctx, notes, note_id)
    preview = _sources_preview(store, ctx, reach, note_id, unoffered, held, clock())
    failure: ErrorCategory | None = None
    halted = False
    late: list[str] = []
    # The checkpoint runs whatever happens above, an unexpected exception included (it then
    # propagates after the WAL is scrubbed): a retry must not leave erased text in the log.
    try:
        try:
            if preview.note_present:
                notes.forget(ctx, note_id, turn_id=turn_id)
        except (PaError, sqlite3.Error) as exc:
            failure, halted = _failure_of(exc), True
        if not halted:
            # A message the note gained after the preview is not erased (nobody saw it
            # listed), but it is read now, before the first erasure deletes the note's derivation
            # rows, so the read-back can still report it.
            try:
                with store.db.reader() as conn:
                    now = [str(e) for e in notes.owner_sources(conn, ctx.owner_id, note_id)]
                late = [e for e in now if e not in set(reach.named)]
                for event_id in reach.named:
                    try:
                        erase_event_body(store, ctx, EventId(event_id))
                    except (PaError, sqlite3.Error) as exc:
                        failure = _failure_of(exc)
                        break
            except sqlite3.Error as exc:
                failure = _failure_of(exc)
    finally:
        try:
            store.writer.checkpoint()
        except (PaError, sqlite3.Error) as exc:
            failure = failure or _failure_of(exc)
    back: ReadBack | None = None
    try:
        with store.db.reader() as conn:
            back = read_back(
                conn,
                ctx,
                reach,
                rescan=lambda c: [
                    *(str(e) for e in notes.owner_sources(c, ctx.owner_id, note_id)),
                    *late,
                ],
            )
    except sqlite3.Error:
        failure = failure or ErrorCategory.SOURCE_UNAVAILABLE
    if failure is None and back is not None and back.left:
        failure = ErrorCategory.VERIFIER_FAILED
    stranded = False
    if (
        back is not None
        and not halted
        and back.left.get(ErasureStore.MESSAGES, 0) + (back.stored_since_preview)
    ):
        try:
            with store.db.reader() as conn:
                stranded = not notes.owner_sources(conn, ctx.owner_id, note_id)
        except sqlite3.Error:
            # Whether anything leads to the rest is unknown: say the result could not be checked,
            # never that the messages are no longer tied to a note.
            back = None
            failure = failure or ErrorCategory.SOURCE_UNAVAILABLE
    stored = False
    if halted:
        try:
            stored = any(n.note_id == note_id for n in notes.list(ctx))
        except sqlite3.Error:
            stored = preview.note_present
    return ForgetOutcome(
        preview,
        back,
        failure,
        clock(),
        halted_at_note=halted,
        note_stored=stored,
        stranded=stranded,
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
            (ErasureStore.ACTION_WORKFLOW_CHUNKS, "learned chunks"),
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
            (ErasureStore.ACTION_TRACES, "traces"),
            (ErasureStore.ACTION_WORKFLOWS, "workflows"),
            (ErasureStore.ACTION_WORKFLOW_HISTORY, "workflow rows"),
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


def _messages(n: int) -> str:
    return f"{n} message" if n == 1 else f"{n} messages"


def _head_of(preview: ErasurePreview) -> str:
    if preview.kind is not ScopeKind.NOTE_SOURCES:
        return _HEADS[preview.kind]
    count = _messages(preview.sources_offered)
    if preview.note_present:
        return f"This forgets this note and erases the {count} of yours it came from. It reaches:"
    return f"This erases the {count} of yours that a forgotten note came from. It reaches:"


_ALSO_LABELS = (
    (ErasureStore.NOTES, "other notes"),
    (ErasureStore.PROFILE_LINES, "profile lines"),
    (ErasureStore.DIGEST_LINES, "digest lines"),
    (ErasureStore.FACTS, "facts"),
    (ErasureStore.CHAT_SKILLS, "skills I wrote"),
    (ErasureStore.SKILL_VERSIONS, "skill versions"),
    (ErasureStore.PAGES_ERASED, "pages"),
    (ErasureStore.TASKS_REDACTED, "tasks that lose their text"),
)


def _also_built_line(
    also: Mapping[ErasureStore, int], pinned: Mapping[ErasureStore, int]
) -> str | None:
    """What else rests on the messages and goes with them. A pin never protects a note from its
    source's erasure, so pinned ones are counted by name. Never cut by `_fit`."""
    parts = []
    for store, label in _ALSO_LABELS:
        n = also.get(store, 0)
        if n:
            held = min(n, pinned.get(store, 0))
            note = f" ({held} pinned)" if held else ""
            parts.append(f"{label} {n}{note}")
    if not parts:
        return None
    return "Also built on these messages, and erased with them: " + "; ".join(parts) + "."


def _erased_also(
    outcome: ForgetOutcome,
) -> tuple[dict[ErasureStore, int], dict[ErasureStore, int]]:
    """The `also` counts as erased: each store's count less what the read-back still found."""
    preview = outcome.preview
    erased = {
        s: max(0, n - outcome.left.get(s, 0))
        for s, n in preview.also.items()
        if max(0, n - outcome.left.get(s, 0))
    }
    pinned = {
        s: min(n, erased.get(s, 0)) for s, n in preview.also_pinned.items() if erased.get(s, 0)
    }
    return erased, pinned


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
    unit = {ScopeKind.NOTE: "notes", ScopeKind.NOTE_SOURCES: "entries"}.get(
        preview.kind, "messages"
    )
    if lines:
        # The note's text lines (one per source message) need the note's text, which a preview
        # never reads: the count is a floor.
        least = "at least " if preview.kind is ScopeKind.NOTE_SOURCES else ""
        return (_MANIFEST_RANK, f"· deletion record: {least}{lines} {unit} {word}")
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
    offer: str | None = None,
) -> str:
    """The preview as the owner reads it: a head, one line per store group above zero, the kept
    line, the not-reached line, and the confirm line (`CONFIRM_CHAT` for `/forget chat`). `offer`
    is the caller's line that points a note forget at the erasure of its messages; it stays above
    the confirm line, which the terminal's voice drops."""
    lines = _store_lines(preview.counts)
    manifest = _manifest_line(preview)
    if manifest:
        lines.append(manifest)
    tail = [
        line
        for line in (
            _kept_line(preview.kept),
            _also_built_line(preview.also, preview.also_pinned),
            _also_removed_line(also_removed),
            _not_reached_line(preview, also_removed),
            offer,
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
    return _fit([_head_of(preview)], lines, tail, limit)


def _erased_counts(outcome: ForgetOutcome) -> dict[ErasureStore, int]:
    counts = dict(outcome.preview.counts)
    for store, still in outcome.left.items():
        counts[store] = max(0, counts.get(store, 0) - still)
    return counts


def render_outcome(
    outcome: ForgetOutcome,
    again: str | None = None,
    *,
    limit: int = PREVIEW_LIMIT,
    also_removed: frozenset[NotReached] = frozenset(),
    offer: str | None = None,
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
        fixed = [
            *([also] if also else []),
            not_reached,
            *([offer] if offer else []),
            *([again_line] if again_line else []),
        ]
        return _fit(head, [], fixed, limit)
    if outcome.failure is None and preview.empty and back.clean:
        return f"Nothing was stored that this reaches, so nothing changed. ({day})"
    note = preview.kind is ScopeKind.NOTE
    sources = preview.kind is ScopeKind.NOTE_SOURCES
    tail: list[str] = []
    if outcome.failure is None:
        if note:
            head = [f"Forgot 1 note on {day}:"]
        elif sources:
            erased = _messages(outcome.erased_messages or 0)
            head = [
                f"Forgot 1 note and erased {erased} on {day}:"
                if preview.note_present
                else f"Erased {erased} on {day}:"
            ]
        elif preview.empty:
            head = [f"After the erasure ({day}):"]  # nothing was listed, so nothing is claimed
        else:
            head = [f"Erased on {day}:"]
        body = _store_lines(_erased_counts(outcome))
        manifest = _manifest_line(preview)
        if manifest:
            body.append(manifest)
    elif outcome.halted_at_note:
        # The record or the forget failed, so nothing else was touched: the read-back reads every
        # identity as left, which a body would print against this head.
        body = []
        what = (
            "1 note still stored; nothing else changed."
            if outcome.note_stored
            else "the note is already gone; nothing else changed."
        )
        head = [f"Not finished ({outcome.failure.value}): {what}"]
    else:
        body = _store_lines(back.left)
        built = " with what was built from {}:" if body else "."
        if sources:
            lead = "the note is forgotten; " if preview.note_present else ""
            total = preview.count(ErasureStore.MESSAGES)
            still = outcome.left.get(ErasureStore.MESSAGES, 0)
            if total:
                head = [
                    f"Not finished ({outcome.failure.value}): {lead}{total - still} of {total} "
                    f"messages erased; {still} still stored" + built.format("them")
                ]
            else:
                head = [
                    f"Not finished ({outcome.failure.value}): {lead}the erasure could not finish"
                    + built.format("them")
                ]
        elif note:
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
    if back.stored_since_preview and sources:
        many = back.stored_since_preview != 1
        tail.append(
            f"{_messages(back.stored_since_preview)} arrived meanwhile and "
            f"{'are' if many else 'is'} stored."
        )
    elif back.stored_since_preview and not note:
        tail.append(f"{back.stored_since_preview} messages arrived meanwhile and are stored.")
    elif outcome.failure is None and not back.left:
        tail.append("Checked afterwards: everything listed above is gone.")
    kept = _kept_line(back.kept)
    if kept:
        tail.append(kept)
    if outcome.complete and not preview.empty:
        tail.append(MANIFEST_KEEPS_LINE)
    if back.epoch_moved is False and not outcome.halted_at_note:
        tail.append("Prepared work was not set aside as expected.")
    if sources and not outcome.halted_at_note:
        erased_also, erased_pinned = _erased_also(outcome)
        also_built = _also_built_line(erased_also, erased_pinned)
        if also_built:
            tail.append(also_built)
    if also:
        tail.append(also)
    tail.append(not_reached)
    if offer:
        tail.append(offer)
    if outcome.stranded:
        tail.append(STRANDED_LINE)
    elif again_line and (outcome.failure is not None or back.stored_since_preview):
        tail.append(again_line)
    return _fit(head, body, tail, limit)


def _worst_preview(kind: ScopeKind, manifest: ManifestState) -> ErasurePreview:
    big = _WORST
    combined = kind is ScopeKind.NOTE_SOURCES
    return ErasurePreview(
        kind=kind,
        counts={s: big for s in ErasureStore},
        kept={r: big for r in KeptReason},
        not_reached=_NOT_REACHED_BY_SCOPE[kind] if combined else tuple(NotReached),
        manifest=manifest,
        computed_at=datetime.now(UTC),
        held_confirmations=big,
        sources_offered=big if combined else 0,
        note_present=combined,
        also={s: big for s in ALSO_STORES} if combined else {},
        also_pinned={s: big for s in _NOTE_STORES} if combined else {},
    )


def check_report_strings(
    kind: ScopeKind,
    confirm: str | None = None,
    again: str | None = None,
    also_removed: frozenset[NotReached] = frozenset(),
    offer: str | None = None,
) -> None:
    """Refuse (`invalid_input`) a confirm, again or offer line that cannot fit beside the worst-case
    report of this scope. Runs before an erasure so the report that follows it can always be
    written: a line too long would otherwise raise after the data was gone."""
    try:
        for state in ManifestState:
            preview = _worst_preview(kind, state)
            render_preview(preview, confirm, also_removed=also_removed, offer=offer)
            back = ReadBack(
                {s: _WORST for s in ErasureStore},
                {r: _WORST for r in KeptReason},
                _WORST,
                True,
            )
            worst = ForgetOutcome(preview, back, ErrorCategory.VERIFIER_FAILED, preview.computed_at)
            render_outcome(worst, again, also_removed=also_removed, offer=offer)
            if kind is ScopeKind.NOTE_SOURCES:
                # The other shapes of the combined report: finished, stopped at the note, and a
                # forgotten note (no note lines).
                clean = ReadBack({}, {r: _WORST for r in KeptReason}, _WORST, True)
                done = ForgetOutcome(preview, clean, None, preview.computed_at, stranded=True)
                render_outcome(done, again, also_removed=also_removed, offer=offer)
                halted = ForgetOutcome(
                    preview,
                    back,
                    ErrorCategory.VERIFIER_FAILED,
                    preview.computed_at,
                    halted_at_note=True,
                    note_stored=True,
                )
                render_outcome(halted, again, also_removed=also_removed, offer=offer)
                # Stopped half way with a full body, and `STRANDED_LINE` where the again line
                # would be: the longest failure shape.
                stranded = ForgetOutcome(
                    preview,
                    back,
                    ErrorCategory.SOURCE_UNAVAILABLE,
                    preview.computed_at,
                    stranded=True,
                )
                render_outcome(stranded, again, also_removed=also_removed, offer=offer)
                gone = replace(preview, note_present=False)
                render_preview(gone, confirm, also_removed=also_removed, offer=offer)
                render_outcome(
                    ForgetOutcome(gone, back, ErrorCategory.VERIFIER_FAILED, gone.computed_at),
                    again,
                    also_removed=also_removed,
                    offer=offer,
                )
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
