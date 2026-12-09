"""What an erasure will change, store by store, counted without changing anything (H5a part B1).

An owner act that forgets (`/forget chat`, a chat's erasure, a note, a connection) fans out by
trigger far beyond the rows it names. `reach_of_events`, `reach_of_note` and
`reach_of_connection` follow that fan-out on a read-only snapshot and keep the **identity** of every
row that will change, per `ErasureStore`, never any text. `read_back` runs after the erasure and
checks the same identities (and the scope's own selector) again, so "erased" is only said for what
was read back.

The rules come from one place each. Selections the erasure makes in Python are the shared functions
of `pa.db.retention`, `pa.memory.conversation`, `pa.memory.owner_profile` and `pa.memory.notes`;
the two rules that lived only inside trigger SQL are the views of migration 041
(`unsent_owner_notices`, `memory_page_eligible_sources`); the owner-task rule is the view
`chat_erasable_obligations`, reached only through `obligations_reached_many`. Everything else is an
identity key a trigger names (an event ID, a fact support, a derivation, a `cited_json`
reference), which is not a rule.

**Order.** SQLite fires the triggers of one event newest first, so inside one event the action
redaction of migration 040 comes before the notice triggers, and a notice in `known_not_sent` that
the 040 trigger reaches first ends redacted in that state while every other unsent notice ends
`cancelled`. The reach numbers the events in the order the erasure marks them and resolves each
action by the first event at which something touches it (`_resolve_actions`).

**Counting.** A row counts only when its state will change (a task already titled `Source erased`,
an already redacted action or an already erased fact is not counted again); `ErasureStore`
documents what each member counts.

**Read-only and set-based.** The functions run one `BEGIN` on the autocommit reader and a `COMMIT`:
one snapshot. Every lookup binds identities in chunks of at most `CHUNK`, or takes a set
difference in Python, so the number of statements grows only with the number of chunks; no
temporary table (the reader is `query_only`). Every statement binds the owner.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from pa.core.models import RetentionState, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.retention import (
    CHUNK,
    Swept,
    obligations_reached_many,
    retained_sharers,
    sweep_observation_caches,
)
from pa.db.staged_research import research_event_ids

# --- the vocabulary ------------------------------------------------------------------------------


class ErasureStore(StrEnum):
    """One member per store an erasure changes. A count is the number of rows whose state changes
    in that store (identities, not text)."""

    MESSAGES = "messages"  # source events marked erased (not research events)
    STAGED_RESEARCH = "staged_research"  # what a flight preparation staged from the chat
    MESSAGE_TEXTS = "message_texts"  # body rows deleted (not shared with a retained message)
    QUARANTINE_ROWS = "quarantine_rows"
    CHUNKS = "chunks"  # personal search chunks of the erased events
    OBSERVATION_CHUNKS = "observation_chunks"  # owner-wide, once anything is erased
    WORKFLOW_CHUNKS = "workflow_chunks"  # owner-wide, connection forget only
    MEMORY_ENTRIES = "memory_entries"  # memory index entries of erased facts, redacted tasks
    REFERENCE_CHUNKS = "reference_chunks"  # trusted-site pages, connection forget only
    VECTORS = "vectors"  # one row per chunk and vector generation, removed with the chunk
    PAGE_REGIONS = "page_regions"  # step snapshots (owner-wide)
    EVIDENCE_INDEX_ROWS = "evidence_index_rows"
    TURNS = "turns"  # owner chat turns deleted
    REPLIES_DELETED = "replies_deleted"  # John's replies deleted with their question
    REPLIES_BLANKED = "replies_blanked"  # replies kept but blanked (they cited an erased thing)
    FACTS = "facts"
    ALIASES = "aliases"
    NOTES = "notes"
    PROFILE_LINES = "profile_lines"
    DIGEST_LINES = "digest_lines"
    DIGEST_LINES_SHARED = "digest_lines_shared"  # digest lines also resting on other chats
    HISTORY_ROWS = "history_rows"  # note history rows whose text goes
    CHAT_SKILLS = "chat_skills"
    SKILLS_SUSPENDED = "skills_suspended"
    SKILL_VERSIONS = "skill_versions"  # every version citing an erased event: body and manifest go
    ACTION_TRACES = "action_traces"  # AD-35: the trace of a turn in an erased message
    ACTION_WORKFLOWS = "action_workflows"  # every version of a workflow made from erased messages
    ACTION_WORKFLOW_HISTORY = "action_workflow_history"  # history rows whose text goes
    ACTION_WORKFLOW_CHUNKS = "action_workflow_chunks"  # the `awf:` index chunks of those workflows
    TASKS_REDACTED = "tasks_redacted"
    STEP_LABELS = "step_labels"
    RUN_OUTPUTS = "run_outputs"
    PAGES_ERASED = "pages_erased"
    ANSWERS_CANCELLED = "answers_cancelled"  # unsent owner answers
    COMMAND_REPLIES_CANCELLED = "command_replies_cancelled"  # unsent command replies
    BRIEFINGS_CANCELLED = "briefings_cancelled"
    ACTIONS_CANCELLED = "actions_cancelled"  # other unsent actions that lose their text
    ACTIONS_REDACTED = "actions_redacted"  # actions that lose their text and keep their state
    STAGED_COPIES = "staged_copies"
    CALENDAR_SLOTS = "calendar_slots"
    WEB_SITES = "web_sites"
    MANIFEST_LINES = "manifest_lines"  # deletion-record identities that will be written


class KeptReason(StrEnum):
    """What the scope touches but the rules keep."""

    OWNER_TASK = "owner_task"  # a task the owner created in the same chat (DR1a-2)
    SHARED_TEXT = "shared_text"  # a text a retained message of the owner still shares
    PAGE_STILL_SUPPORTED = "page_still_supported"  # a page that rests on another eligible source
    DISPATCHING = "dispatching"  # a notice already handed to the channel keeps its state


class UncountedClass(StrEnum):
    """Effects a trigger has that are named, not counted as rows the owner would recognise."""

    EPOCH = "epoch"  # the context epoch counter itself
    REBUILT_CACHES = "rebuilt_caches"  # D10: buffers, preparations, ready pages, specialist output
    BOOKKEEPING = "bookkeeping"  # derivation rows, audit rows, full-text mirrors, cursors, jobs
    NOT_ERASURE = "not_erasure"  # fires on an update but erases nothing (workflow rules, FTS)


# The provider prefix of the events a flight preparation stages. It is `OBSERVED_PROVIDER_PREFIX` of
# `pa.memory.evidence`, repeated here because `pa.db` does not import `pa.memory`; a test pins them.
RESEARCH_PROVIDER_PREFIX = "pa_research:"

# Written by an erasure itself: the action states the triggers cancel.
_CANCELLABLE = ("proposed", "awaiting_approval", "ready")

# The firing positions. `_AFTER_EVENTS` is the owner-wide sweeps that run after every event; every
# real event index is below it.
_AFTER_EVENTS = 10**8
_NEVER = 10**9


# --- a read-only snapshot ------------------------------------------------------------------------


class Snapshot:
    """`BEGIN` on an autocommit reader, a hook after the first select, `COMMIT` at the end.

    SQLite fixes the WAL snapshot at the first read, not at `BEGIN`, so `after_first_select` (a
    test seam, called once) runs right after it: whatever commits there must not be seen."""

    def __init__(
        self, conn: sqlite3.Connection, after_first_select: Callable[[], None] | None = None
    ) -> None:
        self.conn = conn
        self._hook = after_first_select

    def __enter__(self) -> Snapshot:
        self.conn.execute("BEGIN")
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        if self.conn.in_transaction:
            self.conn.execute("ROLLBACK" if exc_type is not None else "COMMIT")

    def selected(self) -> None:
        """A select has run on the connection: fire the hook the first time."""
        hook, self._hook = self._hook, None
        if hook is not None:
            hook()

    def all(self, sql: str, params: Sequence[object] = ()) -> list[sqlite3.Row]:
        rows = self.conn.execute(sql, tuple(params)).fetchall()
        self.selected()
        return rows

    def chunked(
        self,
        sql: str,
        values: Iterable[object],
        *,
        before: Sequence[object] = (),
        after: Sequence[object] = (),
    ) -> Iterator[sqlite3.Row]:
        """Run `sql` once per chunk of `values`; `{marks}` is replaced by the placeholders."""
        wanted = tuple(dict.fromkeys(values))
        for start in range(0, len(wanted), CHUNK):
            batch = wanted[start : start + CHUNK]
            marks = ", ".join("?" for _ in batch)
            yield from self.all(sql.replace("{marks}", marks), (*before, *batch, *after))


# --- records -------------------------------------------------------------------------------------

Identity = tuple[object, ...]


@dataclass(frozen=True, slots=True)
class _Spec:
    """Where a store's rows live and when one is still "not erased yet". `keys` identify a row
    inside the owner; `pending` is the SQL condition for "this row will still change"."""

    table: str
    keys: tuple[str, ...]
    pending: str = "1 = 1"


_BLANKABLE = "cited_json IS NOT NULL AND cited_json <> '[]'"
_TASK_PENDING = (
    "(title <> 'Source erased' OR next_action IS NOT NULL"
    " OR due_json <> json_set(due_json, '$.label', json('null')))"
)

SPECS: dict[ErasureStore, _Spec] = {
    ErasureStore.MESSAGES: _Spec("source_events", ("event_id",), "retention = 'retained'"),
    ErasureStore.STAGED_RESEARCH: _Spec("source_events", ("event_id",), "retention = 'retained'"),
    ErasureStore.MESSAGE_TEXTS: _Spec("source_bodies", ("content_hash",)),
    ErasureStore.QUARANTINE_ROWS: _Spec(
        "sync_quarantine", ("connection_id", "provider_id", "revision")
    ),
    ErasureStore.CHUNKS: _Spec("retrieval_chunks", ("chunk_id",)),
    ErasureStore.OBSERVATION_CHUNKS: _Spec("retrieval_chunks", ("chunk_id",)),
    ErasureStore.WORKFLOW_CHUNKS: _Spec("retrieval_chunks", ("chunk_id",)),
    ErasureStore.MEMORY_ENTRIES: _Spec("retrieval_chunks", ("chunk_id",)),
    ErasureStore.REFERENCE_CHUNKS: _Spec("retrieval_chunks", ("chunk_id",)),
    ErasureStore.VECTORS: _Spec("chunk_vectors", ("generation_id", "chunk_id")),
    ErasureStore.PAGE_REGIONS: _Spec("workflow_step_snapshots", ("run_id", "step_index")),
    ErasureStore.EVIDENCE_INDEX_ROWS: _Spec("retrieval_documents", ("event_seq",)),
    ErasureStore.TURNS: _Spec("conversation_turns", ("seq",)),
    ErasureStore.REPLIES_DELETED: _Spec("conversation_turns", ("seq",)),
    ErasureStore.REPLIES_BLANKED: _Spec("conversation_turns", ("seq",), _BLANKABLE),
    ErasureStore.FACTS: _Spec("fact_changes", ("fact_id",), "erased = 0"),
    ErasureStore.ALIASES: _Spec("identity_aliases", ("connection_id", "handle")),
    ErasureStore.NOTES: _Spec("owner_notes", ("note_id",)),
    ErasureStore.PROFILE_LINES: _Spec("owner_notes", ("note_id",)),
    ErasureStore.DIGEST_LINES: _Spec("owner_notes", ("note_id",)),
    ErasureStore.DIGEST_LINES_SHARED: _Spec("owner_notes", ("note_id",)),
    ErasureStore.HISTORY_ROWS: _Spec(
        "owner_note_history", ("seq",), "(before_text IS NOT NULL OR after_text IS NOT NULL)"
    ),
    ErasureStore.CHAT_SKILLS: _Spec("chat_skills", ("skill_id",)),
    ErasureStore.SKILLS_SUSPENDED: _Spec("skill_pointers", ("name",), "active_version IS NOT NULL"),
    ErasureStore.SKILL_VERSIONS: _Spec("skill_versions", ("name", "version"), "state <> 'erased'"),
    ErasureStore.ACTION_TRACES: _Spec("action_traces", ("trace_id",)),
    ErasureStore.ACTION_WORKFLOWS: _Spec("action_workflows", ("workflow_id", "version")),
    ErasureStore.ACTION_WORKFLOW_HISTORY: _Spec(
        "action_workflow_history", ("seq",), "detail_text IS NOT NULL"
    ),
    ErasureStore.ACTION_WORKFLOW_CHUNKS: _Spec("retrieval_chunks", ("chunk_id",)),
    ErasureStore.TASKS_REDACTED: _Spec("obligations", ("obligation_id",), _TASK_PENDING),
    ErasureStore.STEP_LABELS: _Spec(
        "obligation_steps", ("step_id",), "kind = 'custom' AND label <> 'Source erased'"
    ),
    ErasureStore.RUN_OUTPUTS: _Spec("runs", ("run_id",), "output_json IS NOT NULL"),
    ErasureStore.PAGES_ERASED: _Spec("memory_pages", ("page_id",), "state <> 'erased'"),
    ErasureStore.ANSWERS_CANCELLED: _Spec("actions", ("action_id",), "redacted = 0"),
    ErasureStore.COMMAND_REPLIES_CANCELLED: _Spec("actions", ("action_id",), "redacted = 0"),
    ErasureStore.BRIEFINGS_CANCELLED: _Spec("actions", ("action_id",), "redacted = 0"),
    # Cancelled by an erasure (redacted) or by trigger 020 (a forgotten connection: not redacted):
    # either way it must no longer be in a state a gateway may send.
    ErasureStore.ACTIONS_CANCELLED: _Spec(
        "actions",
        ("action_id",),
        "state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')",
    ),
    ErasureStore.ACTIONS_REDACTED: _Spec("actions", ("action_id",), "redacted = 0"),
    ErasureStore.STAGED_COPIES: _Spec("sync_staged_events", ("batch_id", "ordinal")),
    ErasureStore.CALENDAR_SLOTS: _Spec(
        "calendar_slots", ("connection_id", "provider_id", "occurrence_key")
    ),
    ErasureStore.WEB_SITES: _Spec("web_sites", ("host",)),
}

KEPT_SPECS: dict[KeptReason, _Spec] = {
    KeptReason.OWNER_TASK: _Spec("obligations", ("obligation_id",)),
    KeptReason.SHARED_TEXT: _Spec("source_bodies", ("content_hash",)),
    KeptReason.PAGE_STILL_SUPPORTED: _Spec("memory_pages", ("page_id",), "state <> 'erased'"),
    KeptReason.DISPATCHING: _Spec("actions", ("action_id",), "redacted = 0"),
}

# Counted outside the database snapshot (the deletion record is a file).
_FILE_STORES = frozenset({ErasureStore.MANIFEST_LINES})

_NOTE_STORE = {
    "note": ErasureStore.NOTES,
    "profile": ErasureStore.PROFILE_LINES,
    "info": ErasureStore.DIGEST_LINES,
}


@dataclass(frozen=True, slots=True)
class FiredEvent:
    """One source event the erasure marks, in the order it marks them."""

    event_id: str
    seq: int
    connection_id: str
    provider_id: str
    revision: str
    resource_id: str
    content_hash: str


@dataclass(frozen=True, slots=True)
class ReachExtras:
    """The owner-wide sweeps `/forget chat` runs besides the events (design 1): every turn, the
    profile pages and every non-dispatching owner answer."""

    turns: Swept | None = None
    pages: Swept | None = None
    answers: Swept | None = None


@dataclass(frozen=True, slots=True)
class ErasureReach:
    """The rows one erasure will change, by store, as identities. No field is text."""

    scope: str
    identities: Mapping[ErasureStore, frozenset[Identity]]
    kept: Mapping[KeptReason, frozenset[Identity]]
    events: tuple[FiredEvent, ...] = ()
    manifest_lines: tuple[tuple[str, str, str], ...] = ()
    epoch_before: int | None = None
    named: tuple[str, ...] = ()
    # Note IDs among the reached notes that are pinned (`owner_stated`): a pin never protects a
    # note from the erasure of its source, so a preview of the combined scope names them.
    pinned: frozenset[str] = frozenset()

    def count(self, store: ErasureStore) -> int:
        return len(self.identities.get(store, ()))

    @property
    def counts(self) -> dict[ErasureStore, int]:
        return {s: len(v) for s, v in self.identities.items() if v}

    @property
    def kept_counts(self) -> dict[KeptReason, int]:
        return {r: len(v) for r, v in self.kept.items() if v}

    @property
    def empty(self) -> bool:
        return not any(self.identities.values())


@dataclass(frozen=True, slots=True)
class ReadBack:
    """What is still stored after an erasure. `left` counts, per store, the identities of the
    reach that are still in their earlier state; `kept` counts what the rules keep, as read now;
    `stored_since_preview` counts scope events stored after the preview that are still retained."""

    left: Mapping[ErasureStore, int]
    kept: Mapping[KeptReason, int]
    stored_since_preview: int
    epoch_moved: bool | None

    @property
    def clean(self) -> bool:
        return not self.left and not self.stored_since_preview


# --- trigger registry ----------------------------------------------------------------------------

# Every trigger that fires on an event erasure, a connection forget, a retraction, an obligation
# redaction, a fact erasure, a note or site or server removal, or the epoch counter, mapped to the
# store it counts or to a named uncounted class. `tests/policy/test_erasure_reach_registry.py`
# keeps this complete against the schema.
REACH_OF_TRIGGER: dict[str, ErasureStore | UncountedClass] = {
    # source_events.retention (17) and the other source_events update triggers
    "erase_memory_payloads": ErasureStore.FACTS,
    # Also nulls skill_versions.body and the manifest (SKILL_VERSIONS) and deletes learning_events
    # (named bookkeeping: rows that hold no text of their own).
    "erase_skill_derivatives": ErasureStore.SKILL_VERSIONS,
    "erase_event_chunks": ErasureStore.CHUNKS,
    "erase_quarantine_rows": ErasureStore.QUARANTINE_ROWS,
    "erase_calendar_slots": ErasureStore.CALENDAR_SLOTS,
    "erase_staged_copies": ErasureStore.STAGED_COPIES,
    "erase_conversation_turns": ErasureStore.TURNS,
    "erase_chat_skills_on_event_erasure": ErasureStore.CHAT_SKILLS,
    "erase_owner_notes_on_event_erasure": ErasureStore.NOTES,
    "erase_action_traces_on_event_erasure": ErasureStore.ACTION_TRACES,
    "erase_action_workflows_on_event_erasure": ErasureStore.ACTION_WORKFLOWS,
    "erase_memory_pages": ErasureStore.PAGES_ERASED,
    "erase_cited_replies_on_event_erasure": ErasureStore.REPLIES_BLANKED,
    "erase_cited_replies_on_text_drop": ErasureStore.REPLIES_BLANKED,
    "erase_unsent_briefing_notices": ErasureStore.BRIEFINGS_CANCELLED,
    "erase_unsent_owner_replies_on_event_erasure": ErasureStore.COMMAND_REPLIES_CANCELLED,
    "erase_obligation_and_run_text": ErasureStore.TASKS_REDACTED,
    "record_obligation_redaction": UncountedClass.BOOKKEEPING,
    "erase_action_payloads": ErasureStore.ACTIONS_REDACTED,
    "erase_obligation_step_labels": ErasureStore.STEP_LABELS,
    "retrieval_event_update": ErasureStore.EVIDENCE_INDEX_ROWS,
    "context_source_events_update": UncountedClass.EPOCH,
    # connections.state and connections.generation
    "forget_connection_memory": ErasureStore.FACTS,
    "forget_connection_sources": ErasureStore.MESSAGES,
    "sync_generation_moved": ErasureStore.STAGED_COPIES,
    "forget_connection_sync": ErasureStore.STAGED_COPIES,
    "forget_connection_chunks": ErasureStore.CHUNKS,
    "forget_connection_quarantine": ErasureStore.QUARANTINE_ROWS,
    "forget_connection_pages": ErasureStore.PAGES_ERASED,
    "retrieval_connection_invalidate": ErasureStore.EVIDENCE_INDEX_ROWS,
    "cancel_actions_on_connection_change": ErasureStore.ACTIONS_CANCELLED,
    "principal_calendar_slots": ErasureStore.CALENDAR_SLOTS,
    # source_retractions insert (the mail filter's retractions; not a forget scope)
    "retract_event_derivatives": ErasureStore.EVIDENCE_INDEX_ROWS,
    "retract_calendar_slots": ErasureStore.CALENDAR_SLOTS,
    "erase_chat_skills_on_retraction": ErasureStore.CHAT_SKILLS,
    "erase_owner_notes_on_retraction": ErasureStore.NOTES,
    "erase_action_traces_on_retraction": ErasureStore.ACTION_TRACES,
    "erase_action_workflows_on_retraction": ErasureStore.ACTION_WORKFLOWS,
    "erase_memory_chunks_source_retracted": ErasureStore.MEMORY_ENTRIES,
    "erase_cited_replies_on_retraction": ErasureStore.REPLIES_BLANKED,
    "erase_unsent_owner_replies_on_retraction": ErasureStore.COMMAND_REPLIES_CANCELLED,
    # obligation_redactions insert
    "erase_cited_replies_on_obligation_redaction": ErasureStore.REPLIES_BLANKED,
    "erase_unsent_owner_replies_on_obligation_redaction": ErasureStore.COMMAND_REPLIES_CANCELLED,
    # fact_changes.erased
    "erase_cited_replies_on_fact_erasure": ErasureStore.REPLIES_BLANKED,
    "erase_unsent_owner_replies_on_fact_erasure": ErasureStore.COMMAND_REPLIES_CANCELLED,
    "erase_memory_chunks_fact_erased": ErasureStore.MEMORY_ENTRIES,
    "context_fact_changes_update": UncountedClass.EPOCH,
    # owner_notes delete
    "erase_cited_replies_on_note_removal": ErasureStore.REPLIES_BLANKED,
    "erase_unsent_owner_replies_on_note_removal": ErasureStore.COMMAND_REPLIES_CANCELLED,
    # web_sites delete (028) and mcp_servers delete (033)
    "erase_web_site_replies": ErasureStore.REPLIES_BLANKED,
    "erase_web_site_chunks": ErasureStore.REFERENCE_CHUNKS,
    "erase_mcp_server_replies": ErasureStore.REPLIES_BLANKED,
    # obligations title (the memory index entry of a redacted task) and the epoch counter
    "erase_memory_chunks_obligation_title": ErasureStore.MEMORY_ENTRIES,
    "context_obligations_update": UncountedClass.EPOCH,
    "context_buffer_invalidate": UncountedClass.REBUILT_CACHES,
    "context_d4_derivatives": UncountedClass.REBUILT_CACHES,
    "context_specialist_derivatives": UncountedClass.REBUILT_CACHES,
    # 047: the epoch sets aside only a claim in flight; each erasure event wipes finished output
    **dict.fromkeys(
        (
            "erase_specialist_runs_on_event_update",
            "erase_specialist_runs_on_event_delete",
            "erase_specialist_runs_on_connection_change",
            "erase_specialist_runs_on_retraction",
            "erase_specialist_runs_on_obligation_redaction",
            "erase_specialist_runs_on_fact_erasure",
            "erase_specialist_runs_on_note_removal",
            "erase_specialist_runs_on_web_site_removal",
            "erase_specialist_runs_on_mcp_server_removal",
        ),
        UncountedClass.REBUILT_CACHES,
    ),
}


# --- the closure ---------------------------------------------------------------------------------


@dataclass(slots=True)
class _Plan:
    """The events an erasure marks, in the order it marks them, and what it lists for them."""

    fired: list[FiredEvent] = field(default_factory=list)
    lines: set[tuple[str, str, str]] = field(default_factory=set)
    hashes: set[str] = field(default_factory=set)
    processed: list[str] = field(default_factory=list)  # named events erase_event_body runs on
    group_providers: set[tuple[str, str]] = field(default_factory=set)
    # every event of the scope's connection, any retention, for a connection forget: facts, pages
    # and the evidence index follow the connection, not only the retained events
    all_events: list[tuple[str, int]] = field(default_factory=list)


_EVENT_COLUMNS = (
    "event_id, seq, connection_id, provider_id, revision, resource_id, content_hash, retention"
)


def _fired(row: sqlite3.Row) -> FiredEvent:
    return FiredEvent(
        row["event_id"],
        int(row["seq"]),
        row["connection_id"],
        row["provider_id"],
        row["revision"],
        row["resource_id"],
        row["content_hash"],
    )


def _plan_events(
    snap: Snapshot, ctx: TrustedContext, named: Sequence[str], *, skip_erased: bool
) -> _Plan:
    """Replay in memory what `erase_event_body` marks for each named event, in order: the
    provider object's group, then the group of each research event staged for the obligations the
    named event reaches (no recursion), as `_staged_research_of` and `_erase_group` select them."""
    plan = _Plan()
    by_id: dict[str, sqlite3.Row] = {
        r["event_id"]: r
        for r in snap.chunked(
            f"SELECT {_EVENT_COLUMNS} FROM source_events WHERE owner_id = ?"  # noqa: S608
            " AND event_id IN ({marks})",
            named,
            before=(ctx.owner_id,),
        )
    }
    groups: dict[tuple[str, str], list[sqlite3.Row]] = {}

    def load_groups(pairs: Collection[tuple[str, str]]) -> None:
        missing = [p for p in dict.fromkeys(pairs) if p not in groups]
        per_connection: dict[str, list[str]] = defaultdict(list)
        for pair in missing:
            groups[pair] = []
            per_connection[pair[0]].append(pair[1])
        for connection_id, providers in per_connection.items():
            for row in snap.chunked(
                f"SELECT {_EVENT_COLUMNS} FROM source_events WHERE owner_id = ?"  # noqa: S608
                " AND connection_id = ? AND provider_id IN ({marks})",
                providers,
                before=(ctx.owner_id, connection_id),
            ):
                groups[(connection_id, row["provider_id"])].append(row)

    load_groups([(r["connection_id"], r["provider_id"]) for r in by_id.values()])
    marked: set[str] = set()
    retained = RetentionState.RETAINED.value

    def erase_group(row: sqlite3.Row) -> None:
        pair = (row["connection_id"], row["provider_id"])
        plan.group_providers.add(pair)
        members = [
            m
            for m in sorted(groups[pair], key=lambda m: m["revision"])
            if m["event_id"] == row["event_id"]
            or (m["retention"] == retained and m["event_id"] not in marked)
        ]
        for m in members:
            plan.lines.add((m["connection_id"], m["provider_id"], m["revision"]))
            plan.hashes.add(m["content_hash"])
        for m in members:
            if m["retention"] == retained and m["event_id"] not in marked:
                marked.add(m["event_id"])
                plan.fired.append(_fired(m))

    to_run = [by_id[e] for e in named if e in by_id]
    # The obligations each of them reaches, for the staged research.
    reached = obligations_reached_many(
        snap.conn,
        ctx,
        {(r["connection_id"], r["resource_id"]) for r in to_run},
        [r["event_id"] for r in to_run],
    )
    snap.selected()
    by_chat: dict[tuple[str, str], list[str]] = defaultdict(list)
    by_cite: dict[str, list[str]] = defaultdict(list)
    for obligation_id, item in sorted(reached.items()):
        for chat in item.chats:
            by_chat[chat].append(obligation_id)
        for cited in item.cited:
            by_cite[cited].append(obligation_id)

    def research_of(obligation_ids: Iterable[str]) -> list[str]:
        found: list[str] = []
        for obligation_id in dict.fromkeys(obligation_ids):
            for revision in range(1, reached[obligation_id].revision + 1):
                _, search_id, read_id = research_event_ids(ctx.owner_id, obligation_id, revision)
                found.extend((search_id, read_id))
        return found

    # Worked out once per chat (and per cited event), not once per event: a chat of thousands of
    # messages reaches the same few obligations.
    per_chat = {chat: research_of(ids) for chat, ids in by_chat.items()}
    per_cite = {event: research_of(ids) for event, ids in by_cite.items()}
    derived: dict[str, list[str]] = {}
    for row in to_run:
        chat = (row["connection_id"], row["resource_id"])
        own = per_cite.get(row["event_id"], [])
        found = per_chat.get(chat, [])
        derived[row["event_id"]] = [*found, *own] if own else found
    wanted_research = {e for ids in per_chat.values() for e in ids} | {
        e for ids in per_cite.values() for e in ids
    }
    staged_rows: dict[str, sqlite3.Row] = {
        r["event_id"]: r
        for r in snap.chunked(
            f"SELECT {_EVENT_COLUMNS} FROM source_events WHERE owner_id = ?"  # noqa: S608
            " AND event_id IN ({marks})",
            sorted(wanted_research),
            before=(ctx.owner_id,),
        )
    }
    load_groups([(r["connection_id"], r["provider_id"]) for r in staged_rows.values()])
    for row in to_run:
        # `erase_chat` leaves an event an earlier group already erased; `forget_all` does not.
        if skip_erased and (row["retention"] != retained or row["event_id"] in marked):
            continue
        plan.processed.append(row["event_id"])
        erase_group(row)
        for staged_id in derived[row["event_id"]]:
            staged = staged_rows.get(staged_id)
            if staged is None or staged["retention"] != retained or staged_id in marked:
                continue
            erase_group(staged)
    return plan


def _pending(
    snap: Snapshot, ctx: TrustedContext, spec: _Spec, identities: Collection[Identity]
) -> set[Identity]:
    """The identities that exist in the table and are still in their earlier state."""
    wanted = tuple(dict.fromkeys(identities))
    width = len(spec.keys)
    size = max(1, CHUNK // width)
    cols = ", ".join(spec.keys)
    found: set[Identity] = set()
    for start in range(0, len(wanted), size):
        batch = wanted[start : start + size]
        if width == 1:
            clause = f"{spec.keys[0]} IN ({', '.join('?' for _ in batch)})"
        else:
            one = "(" + ", ".join("?" for _ in spec.keys) + ")"
            clause = f"({cols}) IN (VALUES {', '.join(one for _ in batch)})"
        params: list[object] = [ctx.owner_id]
        for identity in batch:
            params.extend(identity)
        for row in snap.all(
            f"SELECT {cols} FROM {spec.table} WHERE owner_id = ? AND {spec.pending}"  # noqa: S608
            f" AND {clause}",
            params,
        ):
            found.add(tuple(row[k] for k in spec.keys))
    return found


def _one(values: Iterable[object]) -> set[Identity]:
    return {(v,) for v in values}


def _close(
    snap: Snapshot,
    ctx: TrustedContext,
    plan: _Plan,
    *,
    extras: ReachExtras,
    connection_id: str | None = None,
    note_id: str | None = None,
    history: Swept | None = None,
    note_at: int = 1,
    merge_history: bool = False,
) -> tuple[dict[ErasureStore, set[Identity]], dict[KeptReason, set[Identity]]]:
    """Follow the fan-out of the events in `plan` (and of the scope's own removal, for a note or a
    connection) to a fixed point and return the identities per store.

    A note removed together with events (H5b) needs two things the other scopes do not: the note's
    removal fires before the first event, so `note_at=0` puts it strictly before position 1 (the
    trigger of an unsent reply and the trigger of an erased event reach a `known_not_sent` notice
    in an order that decides its end state); and `merge_history` adds the history rows of every
    other note the events delete to the removed note's own scrub-and-prune keys, which `history`
    alone would hide."""
    owner = ctx.owner_id
    out: dict[ErasureStore, set[Identity]] = defaultdict(set)
    kept: dict[KeptReason, set[Identity]] = defaultdict(set)
    fired = plan.fired
    idx = {f.event_id: i + 1 for i, f in enumerate(fired)}  # firing position, 1-based
    fired_ids = list(idx)
    chat_first: dict[tuple[str, str], int] = {}
    for f in fired:
        chat_first.setdefault((f.connection_id, f.resource_id), idx[f.event_id])
    touch_ids = [e for e, _ in plan.all_events] or fired_ids
    touch_seqs = [s for _, s in plan.all_events] or [f.seq for f in fired]
    owner_wide = bool(plan.processed) or connection_id is not None

    # 1. the events themselves
    for f in fired:
        store = (
            ErasureStore.STAGED_RESEARCH
            if f.provider_id.startswith(RESEARCH_PROVIDER_PREFIX)
            else ErasureStore.MESSAGES
        )
        out[store].add((f.event_id,))

    # 2. texts: a body row goes only when no retained event outside the erased ones shares it
    if connection_id is not None:
        for row in snap.all(
            "SELECT b.content_hash FROM source_bodies b WHERE b.owner_id = ?"
            " AND NOT EXISTS (SELECT 1 FROM source_events e WHERE e.owner_id = b.owner_id"
            " AND e.content_hash = b.content_hash AND e.retention = 'retained'"
            " AND e.body_ref IS NOT 'dropped' AND e.connection_id <> ?)",
            (owner, connection_id),
        ):
            out[ErasureStore.MESSAGE_TEXTS].add((row["content_hash"],))
        for row in snap.all(
            "SELECT DISTINCT c.content_hash FROM source_events c WHERE c.owner_id = ?"
            " AND c.connection_id = ? AND c.retention = 'retained' AND EXISTS ("
            " SELECT 1 FROM source_bodies b WHERE b.owner_id = c.owner_id"
            " AND b.content_hash = c.content_hash) AND EXISTS ("
            " SELECT 1 FROM source_events e WHERE e.owner_id = c.owner_id"
            " AND e.content_hash = c.content_hash AND e.retention = 'retained'"
            " AND e.body_ref IS NOT 'dropped' AND e.connection_id <> ?)",
            (owner, connection_id, connection_id),
        ):
            kept[KeptReason.SHARED_TEXT].add((row["content_hash"],))
    else:
        existing = {
            r["content_hash"]
            for r in snap.chunked(
                "SELECT content_hash FROM source_bodies WHERE owner_id = ?"
                " AND content_hash IN ({marks})",
                plan.hashes,
                before=(owner,),
            )
        }
        sharers = retained_sharers(snap.conn, ctx, existing)
        fired_set = set(fired_ids)
        snap.selected()
        for h in existing:
            if sharers.get(h, set()) - fired_set:
                kept[KeptReason.SHARED_TEXT].add((h,))
            else:
                out[ErasureStore.MESSAGE_TEXTS].add((h,))

    # 3. quarantine rows
    if connection_id is not None:
        for row in snap.all(
            "SELECT connection_id, provider_id, revision FROM sync_quarantine"
            " WHERE owner_id = ? AND connection_id = ?",
            (owner, connection_id),
        ):
            out[ErasureStore.QUARANTINE_ROWS].add(
                (row["connection_id"], row["provider_id"], row["revision"])
            )
    else:
        revisions: dict[tuple[str, str], set[str]] = defaultdict(set)
        hashes_of: dict[tuple[str, str], set[str]] = defaultdict(set)
        for f in fired:
            revisions[(f.connection_id, f.provider_id)].add(f.revision)
            hashes_of[(f.connection_id, f.provider_id)].add(f.content_hash)
        providers_of: dict[str, set[str]] = defaultdict(set)
        for c, p in plan.group_providers | set(revisions):
            providers_of[c].add(p)
        for c, providers in sorted(providers_of.items()):
            for row in snap.chunked(
                "SELECT connection_id, provider_id, revision, content_hash FROM sync_quarantine"
                " WHERE owner_id = ? AND connection_id = ? AND provider_id IN ({marks})",
                sorted(providers),
                before=(owner, c),
            ):
                pair = (row["connection_id"], row["provider_id"])
                hit = (row["content_hash"] is None and pair in plan.group_providers) or (
                    row["revision"] in revisions.get(pair, ())
                    or row["content_hash"] in hashes_of.get(pair, ())
                )
                if hit:
                    out[ErasureStore.QUARANTINE_ROWS].add(
                        (row["connection_id"], row["provider_id"], row["revision"])
                    )

    # 4. chunks (personal by event; the owner-wide corpora) and the vectors that follow them
    chunk_ids: set[str] = set()
    if connection_id is not None:
        chunk_rows = [
            (r["chunk_id"], r["corpus"])
            for r in snap.all(
                "SELECT chunk_id, corpus FROM retrieval_chunks WHERE owner_id = ?"
                " AND (connection_id = ? OR corpus IN ('workflow', 'observation', 'reference'))",
                (owner, connection_id),
            )
        ]
        for row in snap.all(
            "SELECT run_id, step_index FROM workflow_step_snapshots WHERE owner_id = ?", (owner,)
        ):
            out[ErasureStore.PAGE_REGIONS].add((row["run_id"], int(row["step_index"])))
        for row in snap.all("SELECT host FROM web_sites WHERE owner_id = ?", (owner,)):
            out[ErasureStore.WEB_SITES].add((row["host"],))
    else:
        chunk_rows = [
            (r["chunk_id"], r["corpus"])
            for r in snap.chunked(
                "SELECT chunk_id, corpus FROM retrieval_chunks WHERE owner_id = ?"
                " AND event_id IN ({marks})",
                fired_ids,
                before=(owner,),
            )
        ]
        if owner_wide:
            sweep = sweep_observation_caches(snap.conn, ctx, apply=False)
            snap.selected()
            chunk_rows.extend((c, "observation") for c in sweep.chunk_ids)
            out[ErasureStore.PAGE_REGIONS].update(sweep.snapshot_keys)
    corpus_store = {
        "personal": ErasureStore.CHUNKS,
        "workflow": ErasureStore.WORKFLOW_CHUNKS,
        "observation": ErasureStore.OBSERVATION_CHUNKS,
        "reference": ErasureStore.REFERENCE_CHUNKS,
    }
    for chunk_id, corpus in chunk_rows:
        out[corpus_store[corpus]].add((chunk_id,))
        chunk_ids.add(chunk_id)

    # 5. the evidence index, by event seq (a connection forget drops every event of the connection)
    for row in snap.chunked(
        "SELECT event_seq FROM retrieval_documents WHERE owner_id = ? AND event_seq IN ({marks})",
        touch_seqs,
        before=(owner,),
    ):
        out[ErasureStore.EVIDENCE_INDEX_ROWS].add((int(row["event_seq"]),))

    # 6. conversation turns: the owner's turn by event, its reply by cascade
    turn_at: dict[int, int] = {}  # owner turn seq -> firing position of its event
    for row in snap.chunked(
        "SELECT seq, event_id FROM conversation_turns WHERE owner_id = ? AND role = 'owner'"
        " AND event_id IN ({marks})",
        fired_ids,
        before=(owner,),
    ):
        turn_at[int(row["seq"])] = idx[row["event_id"]]
    deleted_turns = set(turn_at)
    reply_del: dict[int, int] = {}  # reply seq -> position at which it is deleted
    for row in snap.chunked(
        "SELECT seq, reply_to_seq FROM conversation_turns WHERE owner_id = ?"
        " AND reply_to_seq IN ({marks})",
        list(turn_at),
        before=(owner,),
    ):
        reply_del[int(row["seq"])] = turn_at[int(row["reply_to_seq"])]
    if extras.turns is not None:  # `/forget chat`: every turn of the owner, orphans included
        for key in extras.turns.keys:
            seq, role = int(str(key[0])), key[1]  # the (seq, role) pairs `sweep_owner_turns` reads
            if role == "owner":
                deleted_turns.add(seq)
            else:
                reply_del.setdefault(seq, _AFTER_EVENTS)
    out[ErasureStore.TURNS].update(_one(deleted_turns))
    out[ErasureStore.REPLIES_DELETED].update(_one(reply_del))

    # 7. facts and aliases
    fact_first: dict[str, int] = {}
    for row in snap.chunked(
        "SELECT fact_id, source_event_id FROM fact_supports WHERE owner_id = ?"
        " AND source_event_id IN ({marks})",
        touch_ids,
        before=(owner,),
    ):
        at = idx.get(row["source_event_id"], _AFTER_EVENTS // 2)
        fact_first[row["fact_id"]] = min(fact_first.get(row["fact_id"], at), at)
    facts = _pending(snap, ctx, SPECS[ErasureStore.FACTS], _one(fact_first))
    out[ErasureStore.FACTS].update(facts)
    fact_refs = {f"fact:{i[0]}": fact_first[str(i[0])] for i in facts}
    if connection_id is not None:
        alias_rows = snap.all(
            "SELECT connection_id, handle FROM identity_aliases WHERE owner_id = ?"
            " AND connection_id = ?",
            (owner, connection_id),
        )
    else:
        alias_rows = list(
            snap.chunked(
                "SELECT a.connection_id, a.handle FROM alias_sources a JOIN identity_aliases i"
                " ON i.owner_id = a.owner_id AND i.connection_id = a.connection_id"
                " AND i.handle = a.handle WHERE a.owner_id = ? AND a.source_event_id IN ({marks})",
                fired_ids,
                before=(owner,),
            )
        )
    for row in alias_rows:
        out[ErasureStore.ALIASES].add((row["connection_id"], row["handle"]))

    # 8. notes, profile and digest lines, their history, chat skills and skill pointers
    event_refs = {f"event:{e}": i for e, i in idx.items()}
    note_first: dict[str, int] = {}
    for row in snap.chunked(
        "SELECT note_id, source_ref FROM owner_note_derivations WHERE owner_id = ?"
        " AND source_ref IN ({marks})",
        list(event_refs),
        before=(owner,),
    ):
        at = event_refs[row["source_ref"]]
        note_first[row["note_id"]] = min(note_first.get(row["note_id"], at), at)
    if note_id is not None:
        note_first[note_id] = note_at
    existing_notes = {
        r["note_id"]: r["kind"]
        for r in snap.chunked(
            "SELECT note_id, kind FROM owner_notes WHERE owner_id = ? AND note_id IN ({marks})",
            list(note_first),
            before=(owner,),
        )
    }
    for nid, kind in existing_notes.items():
        out[_NOTE_STORE[kind]].add((nid,))
    digest_ids = [n for n, k in existing_notes.items() if k == "info"]
    event_ref_set = set(event_refs)
    sources: dict[str, set[str]] = defaultdict(set)
    for row in snap.chunked(
        "SELECT note_id, source_ref FROM owner_note_derivations WHERE owner_id = ?"
        " AND note_id IN ({marks})",
        digest_ids,
        before=(owner,),
    ):
        sources[row["note_id"]].add(row["source_ref"])
    for nid in digest_ids:
        if sources[nid] - event_ref_set:  # a line that also rests on something not erased
            out[ErasureStore.DIGEST_LINES_SHARED].add((nid,))
    note_refs = {f"note:{n}": note_first[n] for n in existing_notes}
    if history is not None:
        history_keys: set[Identity] = set(history.keys)
        if merge_history:
            history_keys |= {
                (int(r["seq"]),)
                for r in snap.chunked(
                    "SELECT seq FROM owner_note_history WHERE owner_id = ?"
                    " AND note_id IN ({marks})",
                    [n for n in note_first if n != note_id],
                    before=(owner,),
                )
            }
    else:
        history_keys = {
            (int(r["seq"]),)
            for r in snap.chunked(
                "SELECT seq FROM owner_note_history WHERE owner_id = ? AND note_id IN ({marks})",
                list(note_first),
                before=(owner,),
            )
        }
    out[ErasureStore.HISTORY_ROWS].update(
        _pending(snap, ctx, SPECS[ErasureStore.HISTORY_ROWS], history_keys)
    )
    skill_ids = {
        r["skill_id"]
        for r in snap.chunked(
            "SELECT skill_id FROM chat_skill_derivations WHERE owner_id = ?"
            " AND source_ref IN ({marks})",
            list(event_refs),
            before=(owner,),
        )
    }
    for row in snap.chunked(
        "SELECT skill_id FROM chat_skills WHERE owner_id = ? AND skill_id IN ({marks})",
        sorted(skill_ids),
        before=(owner,),
    ):
        out[ErasureStore.CHAT_SKILLS].add((row["skill_id"],))
    out[ErasureStore.SKILL_VERSIONS].update(
        _pending(
            snap,
            ctx,
            SPECS[ErasureStore.SKILL_VERSIONS],
            {
                (r["name"], r["version"])
                for r in snap.chunked(
                    "SELECT DISTINCT name, version FROM skill_version_support WHERE owner_id = ?"
                    " AND source_event_id IN ({marks})",
                    fired_ids,
                    before=(owner,),
                )
            },
        )
    )
    for row in snap.chunked(
        "SELECT DISTINCT p.name FROM skill_pointers p JOIN skill_version_support s"
        " ON s.owner_id = p.owner_id AND s.name = p.name AND s.version = p.active_version"
        " WHERE p.owner_id = ? AND s.source_event_id IN ({marks})",
        fired_ids,
        before=(owner,),
    ):
        out[ErasureStore.SKILLS_SUSPENDED].add((row["name"],))
    _action_workflows(snap, ctx, event_refs, out, chunk_ids)

    # 9. obligations, their steps, cached runs and memory entries
    reached = obligations_reached_many(snap.conn, ctx, set(chat_first), fired_ids)
    snap.selected()
    ob_first: dict[str, int] = {}
    for oid, item in reached.items():
        ob_first[oid] = min(
            [chat_first[c] for c in item.chats] + [idx[e] for e in item.cited if e in idx]
        )
    out[ErasureStore.TASKS_REDACTED].update(
        _pending(snap, ctx, SPECS[ErasureStore.TASKS_REDACTED], _one(ob_first))
    )
    for row in snap.chunked(
        "SELECT step_id FROM obligation_steps WHERE owner_id = ? AND kind = 'custom'"
        " AND label <> 'Source erased' AND obligation_id IN ({marks})",
        list(ob_first),
        before=(owner,),
    ):
        out[ErasureStore.STEP_LABELS].add((row["step_id"],))
    resources_of: dict[str, list[str]] = defaultdict(list)
    for c, r in chat_first:
        resources_of[c].append(r)
    window_ids: list[str] = []
    for c, resources in resources_of.items():
        window_ids.extend(
            r["window_id"]
            for r in snap.chunked(
                "SELECT window_id FROM conversation_windows WHERE owner_id = ?"
                " AND connection_id = ? AND resource_id IN ({marks})",
                resources,
                before=(owner, c),
            )
        )
    for row in snap.chunked(
        "SELECT run_id FROM runs WHERE owner_id = ? AND output_json IS NOT NULL"
        " AND window_id IN ({marks})",
        window_ids,
        before=(owner,),
    ):
        out[ErasureStore.RUN_OUTPUTS].add((row["run_id"],))
    retitled = _pending(
        snap,
        ctx,
        _Spec("obligations", ("obligation_id",), "title <> 'Source erased'"),
        _one(ob_first),
    )
    memory_refs = [f"fact:{i[0]}" for i in facts] + [f"obligation:{i[0]}" for i in retitled]
    for row in snap.chunked(
        "SELECT chunk_id FROM retrieval_chunks WHERE owner_id = ? AND corpus = 'memory'"
        " AND source_ref IN ({marks})",
        memory_refs,
        before=(owner,),
    ):
        out[ErasureStore.MEMORY_ENTRIES].add((row["chunk_id"],))
        chunk_ids.add(row["chunk_id"])
    chat_tasks: set[str] = set()
    for c, resources in resources_of.items():
        chat_tasks.update(
            r["obligation_id"]
            for r in snap.chunked(
                "SELECT obligation_id FROM obligations WHERE owner_id = ? AND connection_id = ?"
                " AND resource_id IN ({marks})",
                resources,
                before=(owner, c),
            )
        )
    kept[KeptReason.OWNER_TASK].update(_one(chat_tasks - set(reached)))

    # the vectors that go with every chunk above
    for row in snap.chunked(
        "SELECT generation_id, chunk_id FROM chunk_vectors WHERE owner_id = ?"
        " AND chunk_id IN ({marks})",
        sorted(chunk_ids),
        before=(owner,),
    ):
        out[ErasureStore.VECTORS].add((int(row["generation_id"]), row["chunk_id"]))

    # 10. memory pages: erased when a source goes and no eligible source remains
    gone = set(touch_ids)
    page_touch = {
        r["page_id"]
        for r in snap.chunked(
            "SELECT DISTINCT page_id FROM memory_page_sources WHERE owner_id = ?"
            " AND source_event_id IN ({marks})",
            touch_ids,
            before=(owner,),
        )
    }
    supported: dict[str, set[str]] = defaultdict(set)
    for row in snap.chunked(
        "SELECT page_id, event_id FROM memory_page_eligible_sources WHERE owner_id = ?"
        " AND page_id IN ({marks})",
        sorted(page_touch),
        before=(owner,),
    ):
        supported[row["page_id"]].add(row["event_id"])
    erased_pages: set[Identity] = set()
    held_pages: set[Identity] = set()
    for page in page_touch:
        (held_pages if supported[page] - gone else erased_pages).add((page,))
    if extras.pages is not None:
        erased_pages.update(extras.pages.keys)
    out[ErasureStore.PAGES_ERASED].update(
        _pending(snap, ctx, SPECS[ErasureStore.PAGES_ERASED], erased_pages)
    )
    kept[KeptReason.PAGE_STILL_SUPPORTED].update(
        _pending(snap, ctx, KEPT_SPECS[KeptReason.PAGE_STILL_SUPPORTED], held_pages)
    )

    # 11. staged sync copies and calendar slots
    event_keys = {(f.connection_id, f.provider_id, f.revision) for f in fired}
    if connection_id is not None:
        for row in snap.all(
            "SELECT batch_id, ordinal FROM sync_staged_events WHERE owner_id = ?"
            " AND batch_id IN (SELECT batch_id FROM sync_batches WHERE owner_id = ?"
            " AND connection_id = ?)",
            (owner, owner, connection_id),
        ):
            out[ErasureStore.STAGED_COPIES].add((row["batch_id"], int(row["ordinal"])))
    for row in snap.chunked(
        "SELECT batch_id, ordinal, json_extract(event_json, '$.connection_id') AS c,"
        " json_extract(event_json, '$.provider_id') AS p,"
        " json_extract(event_json, '$.revision') AS r FROM sync_staged_events"
        " WHERE owner_id = ? AND json_extract(event_json, '$.provider_id') IN ({marks})",
        {p for _, p, _ in event_keys},
        before=(owner,),
    ):
        if (row["c"], row["p"], row["r"]) in event_keys:
            out[ErasureStore.STAGED_COPIES].add((row["batch_id"], int(row["ordinal"])))
    for row in snap.chunked(
        "SELECT connection_id, provider_id, occurrence_key FROM calendar_slots"
        " WHERE owner_id = ? AND event_id IN ({marks})",
        fired_ids,
        before=(owner,),
    ):
        out[ErasureStore.CALENDAR_SLOTS].add(
            (row["connection_id"], row["provider_id"], row["occurrence_key"])
        )

    # 12. replies that cite a reached thing, and the unsent notices that follow
    ref_at: dict[str, tuple[int, bool]] = {}  # ref -> (position, nested after the turn delete)
    ref_at.update({ref: (i, False) for ref, i in event_refs.items()})
    ref_at.update({f"obligation:{o}": (i, False) for o, i in ob_first.items()})
    ref_at.update({ref: (i, False) for ref, i in note_refs.items()})
    ref_at.update({ref: (i, True) for ref, i in fact_refs.items()})
    cites: list[tuple[int, int, bool]] = []  # (reply seq, position, nested)
    for row in snap.chunked(
        "SELECT t.seq, j.value AS ref FROM conversation_turns t, json_each(t.cited_json) j"
        " WHERE t.owner_id = ? AND t.role = 'assistant' AND t.cited_json IS NOT NULL"
        " AND j.value IN ({marks})",
        list(ref_at),
        before=(owner,),
    ):
        at, nested = ref_at[row["ref"]]
        cites.append((int(row["seq"]), at, nested))
    if connection_id is not None:  # a removed trusted site blanks the replies that cite its pages
        for (host,) in sorted(out[ErasureStore.WEB_SITES]):
            prefix = f"reference:{host}/"
            for row in snap.all(
                "SELECT DISTINCT t.seq FROM conversation_turns t, json_each(t.cited_json) j"
                " WHERE t.owner_id = ? AND t.role = 'assistant' AND t.cited_json IS NOT NULL"
                " AND substr(j.value, 1, ?) = ?",
                (owner, len(prefix), prefix),
            ):
                cites.append((int(row["seq"]), _AFTER_EVENTS, False))
    first_touch = _NEVER
    blanked: set[int] = set()
    for seq, at, nested in cites:
        gone_at = reply_del.get(seq)
        if gone_at is None:
            blanked.add(seq)
        if gone_at is None or gone_at > at or (gone_at == at and not nested):
            first_touch = min(first_touch, at)
    out[ErasureStore.REPLIES_BLANKED].update(_one(blanked))
    _resolve_actions(
        snap,
        ctx,
        out,
        kept,
        idx=idx,
        ob_first=ob_first,
        extras=extras,
        answer_touch=first_touch,
        reply_touch=(
            (note_at if note_id is not None else 1) if (fired or note_id is not None) else _NEVER
        ),
        briefing_touch=1 if fired else _NEVER,
    )
    if connection_id is not None:
        # Trigger 020: the connection's own unsent actions are cancelled (not redacted) when it is
        # forgotten, and that comes before any erasure trigger touches them.
        cancelled = {
            (r["action_id"],)
            for r in snap.all(
                "SELECT action_id FROM actions WHERE owner_id = ? AND target_connection_id = ?"
                " AND state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')",
                (owner, connection_id),
            )
        }
        for store in _ACTION_STORES:
            out[store] -= cancelled
        out[ErasureStore.ACTIONS_CANCELLED] |= cancelled
    return out, kept


_ACTION_STORES = (
    ErasureStore.ANSWERS_CANCELLED,
    ErasureStore.COMMAND_REPLIES_CANCELLED,
    ErasureStore.BRIEFINGS_CANCELLED,
    ErasureStore.ACTIONS_CANCELLED,
    ErasureStore.ACTIONS_REDACTED,
)


def _action_workflows(
    snap: Snapshot,
    ctx: TrustedContext,
    event_refs: Mapping[str, int],
    out: dict[ErasureStore, set[Identity]],
    chunk_ids: set[str],
) -> None:
    """Traces and workflows made from the erased messages (AD-35): their derivation rows name the
    message (`event:<id>`), the same identity the triggers of migration 042 delete by. A workflow
    is reached with every version, its history rows that still hold text, and its `awf:` chunk of
    the retrieval index (the vectors follow the chunk)."""
    owner = ctx.owner_id
    refs = list(event_refs)
    subjects: dict[str, set[str]] = {"trace": set(), "workflow": set()}
    for row in snap.chunked(
        "SELECT subject_kind, subject_id FROM action_workflow_derivations WHERE owner_id = ?"
        " AND source_ref IN ({marks})",
        refs,
        before=(owner,),
    ):
        subjects[row["subject_kind"]].add(row["subject_id"])
    for row in snap.chunked(
        "SELECT trace_id FROM action_traces WHERE owner_id = ? AND trace_id IN ({marks})",
        sorted(subjects["trace"]),
        before=(owner,),
    ):
        out[ErasureStore.ACTION_TRACES].add((row["trace_id"],))
    workflow_ids = sorted(subjects["workflow"])
    for row in snap.chunked(
        "SELECT workflow_id, version FROM action_workflows WHERE owner_id = ?"
        " AND workflow_id IN ({marks})",
        workflow_ids,
        before=(owner,),
    ):
        out[ErasureStore.ACTION_WORKFLOWS].add((row["workflow_id"], int(row["version"])))
    for row in snap.chunked(
        "SELECT seq FROM action_workflow_history WHERE owner_id = ? AND detail_text IS NOT NULL"
        " AND workflow_id IN ({marks})",
        workflow_ids,
        before=(owner,),
    ):
        out[ErasureStore.ACTION_WORKFLOW_HISTORY].add((int(row["seq"]),))
    for row in snap.chunked(
        "SELECT chunk_id FROM retrieval_chunks WHERE owner_id = ? AND corpus = 'workflow'"
        " AND source_ref IN ({marks})",
        [f"awf:{w}" for w in workflow_ids],
        before=(owner,),
    ):
        out[ErasureStore.ACTION_WORKFLOW_CHUNKS].add((row["chunk_id"],))
        # A connection forget also lists every `workflow` chunk owner-wide: count this one once.
        out[ErasureStore.WORKFLOW_CHUNKS].discard((row["chunk_id"],))
        chunk_ids.add(row["chunk_id"])


def _bucket(template: str | None) -> ErasureStore:
    return {
        "owner_answer": ErasureStore.ANSWERS_CANCELLED,
        "owner_reply": ErasureStore.COMMAND_REPLIES_CANCELLED,
        "briefing": ErasureStore.BRIEFINGS_CANCELLED,
        "briefing_item": ErasureStore.BRIEFINGS_CANCELLED,
    }.get(template or "", ErasureStore.ACTIONS_CANCELLED)


def _ends(
    out: dict[ErasureStore, set[Identity]], action_id: str, state: str, template: str | None
) -> None:
    """The 040 redaction: cancel what a gateway may still send, keep every other state."""
    if state in _CANCELLABLE:
        out[_bucket(template)].add((action_id,))
    else:
        out[ErasureStore.ACTIONS_REDACTED].add((action_id,))


def _resolve_actions(
    snap: Snapshot,
    ctx: TrustedContext,
    out: dict[ErasureStore, set[Identity]],
    kept: dict[KeptReason, set[Identity]],
    *,
    idx: Mapping[str, int],
    ob_first: Mapping[str, int],
    extras: ReachExtras,
    answer_touch: int,
    reply_touch: int,
    briefing_touch: int,
) -> None:
    """Which actions lose their text, and in which state they end. Two things can touch an action:
    migration 040's redaction (any state; it cancels only the three states a gateway may still
    send) and the unsent-notice triggers (they cancel every unsent state, `known_not_sent`
    included). Inside one event the 040 trigger fires first, so a `known_not_sent` notice that
    both would reach ends redacted in that state only if 040 reaches it at or before the first
    position at which a notice trigger does. `*_touch` is that position for each template
    (`_NEVER` when no trigger reaches it)."""
    owner = ctx.owner_id
    touched: dict[str, int] = {}
    info: dict[str, tuple[str, str | None]] = {}

    def note(row: sqlite3.Row, at: int) -> None:
        info[row["action_id"]] = (row["state"], row["template"])
        touched[row["action_id"]] = min(touched.get(row["action_id"], at), at)

    for row in snap.chunked(
        "SELECT a.action_id, a.state, json_extract(a.payload_json, '$.arguments.template')"
        " AS template, json_extract(e.value, '$.source_event_id') AS cited"
        " FROM actions a, json_each(a.evidence_json) AS e WHERE a.owner_id = ?"
        " AND a.redacted = 0 AND json_extract(e.value, '$.source_event_id') IN ({marks})",
        list(idx),
        before=(owner,),
    ):
        note(row, idx[row["cited"]])
    for row in snap.chunked(
        "SELECT action_id, state, json_extract(payload_json, '$.arguments.template') AS template,"
        " obligation_id FROM actions WHERE owner_id = ? AND redacted = 0"
        " AND obligation_id IN ({marks})",
        list(ob_first),
        before=(owner,),
    ):
        note(row, ob_first[row["obligation_id"]])
    sweep = {str(k[0]): str(k[1]) for k in (extras.answers.keys if extras.answers else ())}
    seen: set[str] = set()
    for row in snap.all(
        "SELECT n.action_id, a.state, n.template FROM unsent_owner_notices n JOIN actions a"
        " ON a.owner_id = n.owner_id AND a.action_id = n.action_id WHERE n.owner_id = ?",
        (owner,),
    ):
        action_id, template = row["action_id"], row["template"]
        seen.add(action_id)
        if template == "owner_answer":
            at = min(answer_touch, _AFTER_EVENTS if action_id in sweep else _NEVER)
        elif template == "owner_reply":
            at = reply_touch
        elif template in ("briefing", "briefing_item"):
            at = briefing_touch
        else:
            at = _NEVER
        first = touched.get(action_id, _NEVER)
        if min(first, at) == _NEVER:
            continue
        if first <= at:
            _ends(out, action_id, row["state"], template)
        else:
            out[_bucket(template)].add((action_id,))
    for action_id, (state, template) in info.items():
        if action_id not in seen:
            _ends(out, action_id, state, template)
    for action_id in sweep:
        if action_id not in touched and action_id not in seen:
            out[ErasureStore.ACTIONS_REDACTED].add(
                (action_id,)
            )  # settled copy: cleared, state kept
    for row in snap.all(
        "SELECT action_id, json_extract(payload_json, '$.arguments.template') AS template"
        " FROM actions WHERE owner_id = ? AND redacted = 0 AND capability = 'notify_owner'"
        " AND state = 'dispatching'",
        (owner,),
    ):
        template = row["template"]
        would = {
            "owner_answer": answer_touch < _NEVER or extras.answers is not None,
            "owner_reply": reply_touch < _NEVER,
            "briefing": briefing_touch < _NEVER,
            "briefing_item": briefing_touch < _NEVER,
        }.get(template, False)
        if would and row["action_id"] not in touched:
            kept[KeptReason.DISPATCHING].add((row["action_id"],))


# --- the public functions ---------------------------------------------------------------------

Targets = Sequence[str] | Callable[[sqlite3.Connection], Sequence[str]]


def _epoch(snap: Snapshot, ctx: TrustedContext) -> int | None:
    rows = snap.all("SELECT epoch FROM context_versions WHERE owner_id = ?", (ctx.owner_id,))
    return int(rows[0]["epoch"]) if rows else None


def _finish(
    scope: str,
    plan: _Plan,
    out: Mapping[ErasureStore, set[Identity]],
    kept: Mapping[KeptReason, set[Identity]],
    epoch: int | None,
    named: Sequence[str],
) -> ErasureReach:
    return ErasureReach(
        scope=scope,
        identities={s: frozenset(v) for s, v in out.items() if v},
        kept={r: frozenset(v) for r, v in kept.items() if v},
        events=tuple(plan.fired),
        manifest_lines=tuple(sorted(plan.lines)),
        epoch_before=epoch,
        named=tuple(named),
    )


def reach_of_events(
    conn: sqlite3.Connection,
    ctx: TrustedContext,
    targets: Targets,
    *,
    extras: ReachExtras | Callable[[sqlite3.Connection], ReachExtras] | None = None,
    skip_erased: bool = False,
    scope: str = "events",
    after_first_select: Callable[[], None] | None = None,
) -> ErasureReach:
    """The reach of `erase_event_body` run on each of `targets` in order (a list, or a function
    that selects them on this connection, inside the snapshot). `skip_erased` is `erase_chat`'s
    rule of skipping an event an earlier group already erased; `extras` are the owner-wide sweeps
    of `/forget chat` (a function runs inside the snapshot too). Writes nothing."""
    with Snapshot(conn, after_first_select) as snap:
        if callable(targets):
            named = list(targets(snap.conn))
            snap.selected()  # the selector's own select fixed the snapshot
        else:
            named = list(targets)
        if callable(extras):
            sweeps = extras(snap.conn)
            snap.selected()
        else:
            sweeps = extras or ReachExtras()
        epoch = _epoch(snap, ctx)
        plan = _plan_events(snap, ctx, named, skip_erased=skip_erased)
        out, kept = _close(snap, ctx, plan, extras=sweeps)
    return _finish(scope, plan, out, kept, epoch, named)


def reach_of_note(
    conn: sqlite3.Connection,
    ctx: TrustedContext,
    note_id: str,
    *,
    history: Callable[[sqlite3.Connection], Swept],
    after_first_select: Callable[[], None] | None = None,
) -> ErasureReach:
    """The reach of forgetting one note (`OwnerNotes.forget`): the note, its history rows (blanked
    by `_scrub_history`, deleted by `_prune_history`), the replies that cited it and the unsent
    notices the removal cancels. `history` reads, on the snapshot, the rows those two helpers would
    blank and delete (`pa.db` does not import `pa.memory`). An unknown note is `invalid_input`.
    Writes nothing."""
    with Snapshot(conn, after_first_select) as snap:
        rows = snap.all(
            "SELECT note_id FROM owner_notes WHERE owner_id = ? AND note_id = ?",
            (ctx.owner_id, note_id),
        )
        if not rows:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown note")
        epoch = _epoch(snap, ctx)
        rows_of_history = history(snap.conn)  # the note module's own scrub and prune selections
        snap.selected()
        plan = _Plan()
        out, kept = _close(
            snap, ctx, plan, extras=ReachExtras(), note_id=note_id, history=rows_of_history
        )
    return _finish("note", plan, out, kept, epoch, ())


def reach_of_note_sources(
    conn: sqlite3.Connection,
    ctx: TrustedContext,
    note_id: str,
    sources: Callable[[sqlite3.Connection], Sequence[str]],
    *,
    history: Callable[[sqlite3.Connection], Swept] | None,
    after_first_select: Callable[[], None] | None = None,
) -> ErasureReach:
    """The reach of forgetting a note and then erasing the messages it came from (H5b): the note's
    removal first (when it still exists), then `erase_event_body` on each of `sources` in order,
    in one snapshot. `sources` selects the offered event IDs on the snapshot; `history` is the note
    module's scrub-and-prune read (`None` for a note that is already gone, which has no removal).
    `named` holds the sources, so `read_back` can tell a source stored since the preview. Writes
    nothing."""
    with Snapshot(conn, after_first_select) as snap:
        exists = bool(
            snap.all(
                "SELECT note_id FROM owner_notes WHERE owner_id = ? AND note_id = ?",
                (ctx.owner_id, note_id),
            )
        )
        epoch = _epoch(snap, ctx)
        swept = history(snap.conn) if exists and history is not None else None
        named = [str(e) for e in sources(snap.conn)]
        snap.selected()
        plan = _plan_events(snap, ctx, named, skip_erased=False)
        out, kept = _close(
            snap,
            ctx,
            plan,
            extras=ReachExtras(),
            note_id=note_id if exists else None,
            history=swept,
            note_at=0,
            merge_history=swept is not None,
        )
        reached = [n for s in _NOTE_STORE.values() for (n,) in out.get(s, ())]
        pinned = {
            r["note_id"]
            for r in snap.chunked(
                "SELECT note_id FROM owner_notes WHERE owner_id = ? AND source = 'owner_stated'"
                " AND note_id IN ({marks})",
                [str(n) for n in reached if n != note_id],
                before=(ctx.owner_id,),
            )
        }
    finished = _finish("note_sources", plan, out, kept, epoch, named)
    return ErasureReach(
        scope=finished.scope,
        identities=finished.identities,
        kept=finished.kept,
        events=finished.events,
        manifest_lines=finished.manifest_lines,
        epoch_before=finished.epoch_before,
        named=finished.named,
        pinned=frozenset(pinned),
    )


def reach_of_connection(
    conn: sqlite3.Connection,
    ctx: TrustedContext,
    connection_id: str,
    *,
    after_first_select: Callable[[], None] | None = None,
) -> ErasureReach:
    """The reach of `set_connection_state(..., FORGOTTEN)`: every event of the connection (the
    triggers erase them one by one), the connection-wide and owner-wide corpora, the trusted
    sites and their replies. A connection that is already forgotten, or unknown, reaches nothing,
    as the state change then does nothing. Writes nothing."""
    with Snapshot(conn, after_first_select) as snap:
        state = snap.all(
            "SELECT state FROM connections WHERE owner_id = ? AND connection_id = ?",
            (ctx.owner_id, connection_id),
        )
        epoch = _epoch(snap, ctx)
        plan = _Plan()
        if not state or state[0]["state"] == "forgotten":
            return _finish("connection", plan, {}, {}, epoch, ())
        for row in snap.all(
            f"SELECT {_EVENT_COLUMNS} FROM source_events WHERE owner_id = ?"  # noqa: S608
            " AND connection_id = ? ORDER BY seq",
            (ctx.owner_id, connection_id),
        ):
            plan.all_events.append((row["event_id"], int(row["seq"])))
            if row["retention"] == RetentionState.RETAINED.value:
                plan.fired.append(_fired(row))
        out, kept = _close(snap, ctx, plan, extras=ReachExtras(), connection_id=connection_id)
    return _finish("connection", plan, out, kept, epoch, ())


def read_back(
    conn: sqlite3.Connection,
    ctx: TrustedContext,
    reach: ErasureReach,
    *,
    rescan: Callable[[sqlite3.Connection], Sequence[str]] | None = None,
    after_first_select: Callable[[], None] | None = None,
) -> ReadBack:
    """Read the identities of `reach` again, in one snapshot, after the erasure: how many are
    still in their earlier state per store, how many of what the rules keep are still there, and
    (with `rescan`, the scope's selector run again) how many events of the scope are still
    retained although the preview did not list them. Writes nothing."""
    left: dict[ErasureStore, int] = {}
    with Snapshot(conn, after_first_select) as snap:
        for store, identities in reach.identities.items():
            if store in _FILE_STORES or not identities:
                continue
            still = _pending(snap, ctx, SPECS[store], identities)
            if still:
                left[store] = len(still)
        kept_now: dict[KeptReason, int] = {}
        for reason, identities in reach.kept.items():
            present = _pending(snap, ctx, KEPT_SPECS[reason], identities)
            if present:
                kept_now[reason] = len(present)
        stray = 0
        if rescan is not None:
            known = {f.event_id for f in reach.events} | set(reach.named)
            ids = list(rescan(snap.conn))
            snap.selected()
            for row in snap.chunked(
                "SELECT event_id FROM source_events WHERE owner_id = ? AND retention = 'retained'"
                " AND event_id IN ({marks})",
                ids,
                before=(ctx.owner_id,),
            ):
                if row["event_id"] not in known:
                    stray += 1
        now = _epoch(snap, ctx)
    moved: bool | None = None
    if reach.epoch_before is not None and reach.events:
        moved = now is not None and now > reach.epoch_before
    return ReadBack(left, kept_now, stray, moved)
