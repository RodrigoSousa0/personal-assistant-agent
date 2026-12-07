"""Erasure and retention of source bodies, and the retention smoke test (existing schema only).

**Erasure** deletes an event's text from `source_bodies` and marks the event row `erased`; the row
stays as a tombstone so identity, dedup and job history keep working and a redelivery of the same
revision is still recognised as a duplicate instead of bringing the text back. Bodies are stored
once per (owner, content hash), so the text goes only when no other retained event of that owner
shares it. The `erased` mark also fires the triggers that remove everything derived from the
event (chunks, facts, aliases, obligation text, notes). This is not the full deletion manifest
across derivative stores (D4/D11).

**Retention** (D3.21, AD-31) drops only the text. `drop_processed_bodies` deletes the body of a
message that was processed and is older than its provider's grace period, and leaves the event
row `retained`, with its IDs, hashes, sender and time, and everything derived from it: chunks,
facts, obligations and notes. A retained event with no body row is how "text no longer kept" is
recorded, so no schema or core type changes; `dropped_text_notes` reads it back.

*Processed* means two things are both finished, computed from stored rows on every pass so a
crash between processing and deletion needs no repair:

* its triage: it was routed, and either needs no model (a calendar change, a skipped duplicate)
  or its window closed and the window's job reached a final state (a failed triage is final: the
  text must not wait for ever for a retry that will not come), or its own job was cancelled;
* its digest (chat providers only): the window's digest run is completed, or failed
  `MAX_DIGEST_ATTEMPTS` times (D3.21, the AD-31 clarification: the chat is input, its information
  is kept as digest notes, so the text must not go before they exist);
* its chunking: it has chunks, or it can never be chunked (blank or oversized text, a connection
  that is not active, a retracted message).

The grace period counts from when the text was stored (`observed_at`); a message that was still
waiting after that is dropped as soon as both steps finish. The chunk text is kept: it is the
derived, searchable memory (erasure still removes it).

For a chat provider (`drop_chunks`) the raw-text chunks of the message go with its body, with
their FTS rows and vectors: after the grace period a chat is searchable only through what was
extracted from it. Within the grace period the raw text stays searchable.
"""

from __future__ import annotations

import re
import sqlite3
import tempfile
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EventId, OwnerId, new_id
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    RetentionState,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import event_from_row, to_text
from pa.db.staged_research import research_event_ids
from pa.db.store import Store, open_store

SMOKE_BODY = "synthetic retention smoke text"


def erase_event_body(store: Store, ctx: TrustedContext, event_id: EventId) -> bool:
    """Erase one event's body and keep the event as a tombstone, and every other revision of the
    same provider object with it, and what a flight preparation staged from it.

    A provider can edit or re-add a message as a new revision (Gmail `readded:<historyId>`), and
    the manifest lists the object as a whole, so the siblings go in the same flow: one
    transaction, the scrub, then the manifest lines. Nothing waits for the next open.

    A flight preparation stages its typed search and the read it made as source events of the
    task's connection (`pa_research:`). They are derived from the obligation, and so from the
    messages the obligation cites or the chat it came from: erasing a message erases them in the
    same transaction (D6.8), found from the obligations the erasure reaches, by the IDs their
    revisions give them.

    Returns True when this call removed a body row, False when there was nothing to remove
    (already erased, or the text is still needed by another retained event). Repeating it is
    harmless. An event that does not exist for this owner is `invalid_input`.
    """
    with store.writer.transaction() as conn:
        removed, lines = _erase_one(conn, ctx, event_id)
    _after_commit(store, ctx, lines)
    return removed > 0


def _erase_one(
    conn: sqlite3.Connection, ctx: TrustedContext, event_id: EventId
) -> tuple[int, list[tuple[str, str, str]]]:
    """The scrub of one event inside the caller's transaction: `(bodies removed, manifest
    lines)`. An event that does not exist for this owner is `invalid_input`."""
    removed = 0
    lines: list[tuple[str, str, str]] = []
    row = conn.execute(
        "SELECT connection_id, provider_id, resource_id FROM source_events"
        " WHERE owner_id = ? AND event_id = ?",
        (ctx.owner_id, event_id),
    ).fetchone()
    if row is None:
        raise PaError(ErrorCategory.INVALID_INPUT, "unknown event for this owner")
    # The obligations this erasure reaches (the same set the erasure trigger redacts: those
    # citing the event, and those of the same chat), read before the event is marked.
    derived = _staged_research_of(conn, ctx, event_id, row)
    count, found = _erase_group(conn, ctx, event_id, row["connection_id"], row["provider_id"])
    removed += count
    lines.extend(found)
    for staged_id in derived:
        staged = conn.execute(
            "SELECT connection_id, provider_id FROM source_events"
            " WHERE owner_id = ? AND event_id = ? AND retention = ?",
            (ctx.owner_id, staged_id, RetentionState.RETAINED.value),
        ).fetchone()
        if staged is None:
            continue
        count, found = _erase_group(
            conn, ctx, staged_id, staged["connection_id"], staged["provider_id"]
        )
        removed += count
        lines.extend(found)
    return removed, lines


def _after_commit(store: Store, ctx: TrustedContext, lines: list[tuple[str, str, str]]) -> None:
    """One checkpoint, then the manifest lines: after the commit and the scrub, so a failure here
    never leaves text readable. The lines are only the external record: a crash before they are
    written is repaired by reconcile on open."""
    # A busy result is recorded by the writer (maintenance flag) and retried at close.
    store.writer.checkpoint()
    if store.deletion_manifest is not None:
        store.deletion_manifest.record_events_erased(
            ctx.owner_id, sorted(set(lines)), datetime.now(UTC)
        )


def erase_chat(
    store: Store, ctx: TrustedContext, connection_id: ConnectionId, resource_id: str
) -> int:
    """Erase every retained message of one chat: the owner's "forget this chat".

    Each event is scrubbed as `erase_event_body` does, so the text (if retention has not already
    dropped it), the chunks, facts, aliases, notes and the obligation text derived from the chat
    all go, whether or not the bodies were dropped first. The whole chat is one transaction, one
    checkpoint and one manifest append (a long chat is not a transaction per message); the
    database is scrubbed first and the manifest written after, as for one event. Returns how many
    events were still retained; repeating it returns 0. Only the named connection's chat is
    touched."""
    with store.db.reader() as conn:
        ids = chat_event_ids(conn, ctx, connection_id, resource_id)
    if not ids:
        return 0
    erased = 0
    lines: list[tuple[str, str, str]] = []
    with store.writer.transaction() as conn:
        for event_id in ids:
            state = conn.execute(
                "SELECT retention FROM source_events WHERE owner_id = ? AND event_id = ?",
                (ctx.owner_id, event_id),
            ).fetchone()
            if state is None or state["retention"] == RetentionState.ERASED.value:
                continue  # an earlier erase in this batch took this revision with its siblings
            lines.extend(_erase_one(conn, ctx, event_id)[1])
            erased += 1
    if erased:
        _after_commit(store, ctx, lines)
    return erased


# --- retention (D3.21, AD-31) ------------------------------------------------------------------

# Events the application staged or the owner typed are not provider text: observed web pages have
# their own lifetime (the observation cache) and owner commands are never indexed.
_STAGED_PREFIXES = ("pa_research:*", "owner_command:*")
_ASCII_SPACE = "' ' || char(9) || char(10) || char(11) || char(12) || char(13)"

# Failed digest runs after which a window counts as digested: a window the model cannot read must
# not hold its text for ever.
MAX_DIGEST_ATTEMPTS = 3
# A digest run that read only part of its window (the rest did not fit the budget) is completed
# but records this prefix as its stage. It does not count as digested: the messages that never
# reached the model keep their text.
PARTIAL_STAGE = "partial:"
# A failed digest run whose answer the model gave but code rejected (invalid JSON, failed
# validation) is final: the same unchanged prompt is never sent again (AGENTS.md).
FINAL_STAGE = "final:"
_VERSION = re.compile(r"[A-Za-z0-9._-]{1,80}")


def digest_done_sql(window: str, version: str) -> str:
    """SQL for "the digest of window `window` (a table alias) is finished". The version is a
    code constant (the template hash) and is checked before it is written into the text."""
    if _VERSION.fullmatch(version) is None:
        raise PaError(ErrorCategory.INVALID_INPUT, "the digest prompt version is malformed")
    runs = (
        f"FROM runs d WHERE d.owner_id = {window}.owner_id AND d.window_id = {window}.window_id"
        f" AND d.prompt_version = '{version}'"
    )
    return (
        f"(EXISTS (SELECT 1 {runs} AND d.status = 'completed'"
        f" AND COALESCE(d.failure_stage, '') NOT LIKE '{PARTIAL_STAGE}%')"
        f" OR EXISTS (SELECT 1 {runs} AND d.status = 'failed'"
        f" AND COALESCE(d.failure_stage, '') LIKE '{FINAL_STAGE}%')"
        f" OR (SELECT COUNT(*) {runs} AND d.status IN ('failed', 'budget_exhausted'))"
        f" >= {MAX_DIGEST_ATTEMPTS})"
    )


@dataclass(frozen=True, slots=True)
class BodyRule:
    """How long a provider's message text is kept after it was stored, and what else goes.

    `digest_version`: a window must have a finished digest under this prompt version first.
    `drop_chunks`: the raw-text chunks go with the body."""

    days: int
    digest_version: str | None = None
    drop_chunks: bool = False


# The event's triage has finished (or none will ever happen).
def _triage_finished(digest_version: str | None) -> str:
    # Only a window whose triage *succeeded* is digested (the digest follows a successful
    # triage), so only a succeeded one waits for it: a failed or cancelled window would wait for
    # a digest that never comes.
    digested = (
        ""
        if digest_version is None
        else f" AND (t.state <> 'succeeded' OR {digest_done_sql('w', digest_version)})"
    )
    return (
        "EXISTS (SELECT 1 FROM event_routes r WHERE r.owner_id = e.owner_id"  # noqa: S608 - code-owned fragments, checked version
        " AND r.event_id = e.event_id AND (r.route <> 'triage'"
        # Its own intake job was cancelled (the connection moved on): it will not be triaged.
        " OR EXISTS (SELECT 1 FROM jobs j WHERE j.owner_id = e.owner_id"
        " AND j.kind = 'triage_source_event' AND j.source_event_id = e.event_id"
        " AND j.state IN ('failed', 'cancelled'))"
        # Its window closed and the window's job is in a final state. The job names the window's
        # last event, so the join goes through the window's last position.
        " OR EXISTS (SELECT 1 FROM window_events m"
        " JOIN conversation_windows w ON w.owner_id = m.owner_id AND w.window_id = m.window_id"
        " JOIN jobs t ON t.owner_id = w.owner_id AND t.kind = 'triage_window'"
        " AND t.source_event_id = (SELECT x.event_id FROM window_events x"
        " WHERE x.window_id = w.window_id ORDER BY x.position DESC LIMIT 1)"
        " WHERE m.owner_id = e.owner_id AND m.event_id = e.event_id AND w.state = 'closed'"
        f" AND t.state IN ('succeeded', 'failed', 'cancelled'){digested}))) "
    )


def _chunking_finished(max_chars: int, retracted: str) -> str:
    """Chunks exist, or the text can never be chunked. The conditions mirror what
    `ChunkIndex.index_missing_personal` selects, so a message it will still index is waited for."""
    return (
        "(EXISTS (SELECT 1 FROM retrieval_chunks c WHERE c.owner_id = e.owner_id"  # noqa: S608 - code-owned fragments and integers
        " AND c.event_id = e.event_id)"
        " OR NOT (k.state = 'active' AND k.generation = e.connection_generation"
        f" AND k.provider_principal = e.provider_principal AND {retracted})"
        f" OR e.event_kind = 'delete' OR length(b.body) NOT BETWEEN 1 AND {max_chars}"
        f" OR instr(b.body, char(0)) > 0 OR trim(b.body, {_ASCII_SPACE}) = '')"
    )


@dataclass(frozen=True, slots=True)
class BodyDropReport:
    """Counts only: `events` messages whose text went, `bodies` stored texts removed (identical
    messages share one)."""

    events: int
    bodies: int


@dataclass(frozen=True, slots=True)
class DroppedText:
    """What the owner is told about a message whose text retention dropped."""

    observed_at: datetime
    sender: str | None


def _release_text(conn: sqlite3.Connection, ctx: TrustedContext, event_id: str) -> None:
    """The event no longer owns its text. A later message with the same words stores the body
    again, and without this mark the old event would read it, search it and have it re-chunked
    (audit finding 5)."""
    conn.execute(
        "UPDATE source_events SET body_ref = 'dropped' WHERE owner_id = ? AND event_id = ?"
        " AND body_ref IS NOT 'dropped'",
        (ctx.owner_id, event_id),
    )


def drop_processed_bodies(
    store: Store,
    ctx: TrustedContext,
    now: datetime,
    rules: Mapping[str, BodyRule],
    *,
    limit: int = 500,
    excluded: Mapping[str, Collection[str]] | None = None,
) -> BodyDropReport:
    """Drop the text of processed messages older than their provider's grace period.

    The due events are read without a row limit: a text that cannot go yet (a sharer is not due)
    must not fill a window and starve the texts behind it. `limit` caps the events dropped per
    pass, counted in whole texts so a text shared by more than `limit` messages still goes.

    `rules` maps a provider (`whatsapp`, `gmail`) to its `BodyRule`; a provider with no entry
    keeps its text (the calendar's events are read from their text). Selection and
    deletion share one transaction, so a message that is not processed cannot be caught by a
    race, and a crash leaves either nothing or the whole batch dropped. Nothing is written to
    the deletion manifest: this is retention, not erasure, and the derived items stay.

    A stored text is shared by every message of the owner with the same words, so it goes only
    when each of those messages is processed and due. The rest wait for a later pass.

    `excluded` maps a provider to the resources (chats) the owner said must never be read. The
    digest never runs for them, so waiting for it would keep their text for ever and leave it
    searchable (review B, M4). Their text is therefore due at once: no grace period, no triage or
    digest wait. Their chunks go even when another chat shares the words. The derived items stay;
    erasing those is "forget this chat", a separate act."""
    from pa.memory.chunk_index import MAX_SOURCE_CHARS, RETRACTED_EVENT  # cycle: memory imports db

    if limit < 1:
        raise PaError(ErrorCategory.INVALID_INPUT, "the drop limit must be positive")
    if any(rule.days < 0 for rule in rules.values()):
        raise PaError(ErrorCategory.INVALID_INPUT, "a grace period cannot be negative")
    chunked = _chunking_finished(MAX_SOURCE_CHARS, RETRACTED_EVENT)
    skip_staged = " AND ".join("e.provider_id NOT GLOB ?" for _ in _STAGED_PREFIXES)
    due: dict[str, set[str]] = {}  # content hash -> due event IDs
    chunk_drop: set[str] = set()  # due events whose raw-text chunks go with the body
    with store.writer.transaction() as conn:
        excluded_events: set[str] = set()
        for provider, chats in (excluded or {}).items():
            if provider not in rules or not chats:
                continue
            ordered = sorted(chats)
            for start in range(0, len(ordered), 400):
                part = ordered[start : start + 400]
                marks = ", ".join("?" for _ in part)
                for row in conn.execute(
                    "SELECT e.event_id, e.content_hash FROM source_events e"  # noqa: S608 - placeholders only
                    " JOIN connections k ON k.owner_id = e.owner_id"
                    " AND k.connection_id = e.connection_id"
                    " JOIN source_bodies b ON b.owner_id = e.owner_id"
                    " AND b.content_hash = e.content_hash"
                    " WHERE e.owner_id = ? AND k.provider = ? AND e.retention = ?"
                    f" AND {skip_staged} AND e.resource_id IN ({marks})"
                    " ORDER BY e.seq",
                    (
                        ctx.owner_id,
                        provider,
                        RetentionState.RETAINED.value,
                        *_STAGED_PREFIXES,
                        *part,
                    ),
                ).fetchall():
                    due.setdefault(row["content_hash"], set()).add(row["event_id"])
                    excluded_events.add(row["event_id"])
                    chunk_drop.add(row["event_id"])
        # An excluded chat is released at once, whatever `limit` is: the owner's exclusion must
        # not wait behind a backlog, and its text is gone from the chunks and the event now.
        for event_id in excluded_events:
            conn.execute(
                "DELETE FROM retrieval_chunks WHERE owner_id = ? AND event_id = ?"
                " AND corpus = 'personal'",
                (ctx.owner_id, event_id),
            )
            _release_text(conn, ctx, event_id)
        for provider, rule in rules.items():
            cutoff = to_text(now - timedelta(days=rule.days))
            triaged = _triage_finished(rule.digest_version)
            rows = conn.execute(
                "SELECT e.event_id, e.content_hash FROM source_events e"  # noqa: S608 - code-owned fragments, bound values
                " JOIN connections k ON k.owner_id = e.owner_id"
                " AND k.connection_id = e.connection_id"
                " JOIN source_bodies b ON b.owner_id = e.owner_id"
                " AND b.content_hash = e.content_hash"
                " WHERE e.owner_id = ? AND k.provider = ? AND e.retention = ?"
                " AND e.body_ref IS NOT 'dropped'"  # a dropped text is not due again
                f" AND {skip_staged} AND e.observed_at <= ?"
                f" AND {triaged} AND {chunked}"
                " ORDER BY e.seq",
                (
                    ctx.owner_id,
                    provider,
                    RetentionState.RETAINED.value,
                    *_STAGED_PREFIXES,
                    cutoff,
                ),
            ).fetchall()
            for row in rows:
                due.setdefault(row["content_hash"], set()).add(row["event_id"])
                if rule.drop_chunks:
                    chunk_drop.add(row["event_id"])
        events = bodies = 0
        for digest, ready in due.items():
            if events >= limit:
                break  # a soft cap: a text goes with all its sharers, so a pass may pass it
            sharing = {
                row["event_id"]
                for row in conn.execute(
                    "SELECT event_id FROM source_events WHERE owner_id = ? AND content_hash = ?"
                    " AND retention = ? AND body_ref IS NOT 'dropped'",
                    (ctx.owner_id, digest, RetentionState.RETAINED.value),
                )
            }
            if not sharing <= ready:
                continue  # another message with these words is not processed or not due
            bodies += conn.execute(
                "DELETE FROM source_bodies WHERE owner_id = ? AND content_hash = ?",
                (ctx.owner_id, digest),
            ).rowcount
            events += len(ready)
            for event_id in ready:
                _release_text(conn, ctx, event_id)
            for event_id in ready & chunk_drop:
                # The raw words of a chat message are not memory: their chunks go (the FTS rows by
                # trigger, the vectors by cascade). A copy staged by a sync batch that is over
                # goes too; one still staging belongs to its publication.
                conn.execute(
                    "DELETE FROM retrieval_chunks WHERE owner_id = ? AND event_id = ?"
                    " AND corpus = 'personal'",
                    (ctx.owner_id, event_id),
                )
            if chunk_drop & ready:
                conn.execute(
                    "DELETE FROM sync_staged_events WHERE owner_id = ? AND content_hash = ?"
                    " AND batch_id IN (SELECT batch_id FROM sync_batches WHERE owner_id = ?"
                    " AND state IN ('published', 'abandoned'))",
                    (ctx.owner_id, digest, ctx.owner_id),
                )
    if bodies:
        store.writer.checkpoint()  # secure_delete is on; the freed pages should not linger in WAL
    return BodyDropReport(events=events, bodies=bodies)


def dropped_text_notes(
    store: Store, ctx: TrustedContext, event_ids: Sequence[EventId]
) -> dict[EventId, DroppedText]:
    """For each retained message among `event_ids` whose text retention dropped: when it was
    sent (its own time when the source gave one) and by whom. A message that still has its text,
    an unknown ID and an erased message are absent. Never an error."""
    wanted = tuple(dict.fromkeys(event_ids))
    found: dict[EventId, DroppedText] = {}
    with store.db.reader() as conn:
        for start in range(0, len(wanted), 500):
            batch = wanted[start : start + 500]
            marks = ", ".join("?" for _ in batch)
            for row in conn.execute(
                "SELECT e.* FROM source_events e LEFT JOIN source_bodies b"  # noqa: S608 - placeholders only
                " ON b.owner_id = e.owner_id AND b.content_hash = e.content_hash"
                f" WHERE e.owner_id = ? AND e.event_id IN ({marks}) AND e.retention = ?"
                " AND e.event_kind <> 'delete'"
                " AND (b.content_hash IS NULL OR e.body_ref IS 'dropped')",
                (ctx.owner_id, *batch, RetentionState.RETAINED.value),
            ):
                event = event_from_row(row)
                found[event.event_id] = DroppedText(
                    observed_at=event.anchor.at or event.observed_at, sender=event.author_handle
                )
    return found


# --- the selections an erasure makes, held once (H5a part B1) ---------------------------------
# The forget preview counts what an erasure will change with these same functions and fragments,
# so a rule held in Python has one place. Nothing here changes what an erasure selects or writes.

# The most identities one statement binds, as `dropped_text_notes` does.
CHUNK = 500


def provider_object_group(
    conn: sqlite3.Connection,
    ctx: TrustedContext,
    event_id: EventId,
    connection_id: str,
    provider_id: str,
) -> list[sqlite3.Row]:
    """Every revision of one provider object an erasure of `event_id` marks: the named event
    always (so its manifest line is written even when it is already erased), the siblings only
    while still retained."""
    return conn.execute(
        "SELECT content_hash, revision FROM source_events WHERE owner_id = ?"
        " AND connection_id = ? AND provider_id = ? AND (event_id = ? OR retention = ?)",
        (ctx.owner_id, connection_id, provider_id, event_id, RetentionState.RETAINED.value),
    ).fetchall()


# "No retained event of the owner shares this text": a body row goes only when this holds.
# Placeholders: owner, content hash, retained value (the erasure binds them in that order).
UNSHARED_BODY = (
    "NOT EXISTS (SELECT 1 FROM source_events WHERE owner_id = ?"
    " AND content_hash = ? AND retention = ? AND body_ref IS NOT 'dropped')"
)


def retained_sharers(
    conn: sqlite3.Connection, ctx: TrustedContext, hashes: Collection[str]
) -> dict[str, set[str]]:
    """For each content hash, the retained events of the owner that carry it: the rows
    `UNSHARED_BODY` looks for, read in chunks for a set of hashes. A hash with no retained event is
    absent from the result."""
    wanted = tuple(dict.fromkeys(hashes))
    found: dict[str, set[str]] = {}
    for start in range(0, len(wanted), CHUNK):
        batch = wanted[start : start + CHUNK]
        marks = ", ".join("?" for _ in batch)
        for row in conn.execute(
            "SELECT content_hash, event_id FROM source_events WHERE owner_id = ?"  # noqa: S608 - placeholders only
            f" AND retention = ? AND body_ref IS NOT 'dropped' AND content_hash IN ({marks})",
            (ctx.owner_id, RetentionState.RETAINED.value, *batch),
        ):
            found.setdefault(row["content_hash"], set()).add(row["event_id"])
    return found


@dataclass(frozen=True, slots=True)
class Swept:
    """The result of an owner-wide sweep that can be applied or only counted: how many rows it
    changes, and (only when counted) their identities."""

    count: int
    keys: tuple[tuple[object, ...], ...] = ()


_OBSERVATION_CHUNKS_WHERE = "owner_id = ? AND corpus = 'observation'"
_STEP_SNAPSHOTS_WHERE = "owner_id = ?"


@dataclass(frozen=True, slots=True)
class ObservationSweep:
    """What the owner-wide observation sweep removes: row counts, and (only when counted rather
    than applied) the identities, so the vectors that follow by cascade can be counted."""

    chunks: int
    snapshots: int
    chunk_ids: tuple[str, ...] = ()
    snapshot_keys: tuple[tuple[str, int], ...] = ()


def sweep_observation_caches(
    conn: sqlite3.Connection, ctx: TrustedContext, *, apply: bool
) -> ObservationSweep:
    """Every observation chunk and every honing snapshot of the owner (D5.6f, D5.6c). With
    `apply` the two deletes run, exactly as `_erase_group` always ran them; without it the same
    two selections are read and nothing is written."""
    if apply:
        chunks = conn.execute(
            "DELETE FROM retrieval_chunks WHERE " + _OBSERVATION_CHUNKS_WHERE,  # noqa: S608 - constants
            (ctx.owner_id,),
        ).rowcount
        snapshots = conn.execute(
            "DELETE FROM workflow_step_snapshots WHERE " + _STEP_SNAPSHOTS_WHERE,  # noqa: S608 - constants
            (ctx.owner_id,),
        ).rowcount
        return ObservationSweep(chunks=chunks, snapshots=snapshots)
    chunk_ids = tuple(
        r["chunk_id"]
        for r in conn.execute(
            "SELECT chunk_id FROM retrieval_chunks WHERE " + _OBSERVATION_CHUNKS_WHERE,  # noqa: S608 - constants
            (ctx.owner_id,),
        )
    )
    keys = tuple(
        (r["run_id"], int(r["step_index"]))
        for r in conn.execute(
            "SELECT run_id, step_index FROM workflow_step_snapshots WHERE "  # noqa: S608 - constants
            + _STEP_SNAPSHOTS_WHERE,
            (ctx.owner_id,),
        )
    )
    return ObservationSweep(len(chunk_ids), len(keys), chunk_ids, keys)


def chat_event_ids(
    conn: sqlite3.Connection, ctx: TrustedContext, connection_id: str, resource_id: str
) -> list[EventId]:
    """The retained events of one chat, oldest first: what `erase_chat` erases."""
    return [
        EventId(row["event_id"])
        for row in conn.execute(
            "SELECT event_id FROM source_events WHERE owner_id = ? AND connection_id = ?"
            " AND resource_id = ? AND retention = ? ORDER BY seq",
            (ctx.owner_id, connection_id, resource_id, RetentionState.RETAINED.value),
        )
    ]


def obligations_reached(
    conn: sqlite3.Connection, ctx: TrustedContext, event_id: EventId, row: sqlite3.Row
) -> list[sqlite3.Row]:
    """`(obligation_id, revision)` of every obligation the erasure of this event reaches: those
    that cite it and those of its chat that the owner did not create. `row` carries the event's
    `connection_id` and `resource_id`. The chat-wide part is the view the erasure triggers read
    (migration 040), so there is no second spelling of the owner-task rule."""
    return conn.execute(
        "SELECT obligation_id, revision FROM obligations WHERE owner_id = ? AND ("
        # The chat-wide part is the view the erasure triggers read (migration 040): every
        # obligation of this chat that is not a task the owner created.
        " obligation_id IN (SELECT obligation_id FROM chat_erasable_obligations"
        "  WHERE owner_id = ? AND connection_id = ? AND resource_id = ?)"
        " OR EXISTS ("
        "  SELECT 1 FROM json_each(obligations.evidence_json) AS evidence"
        "  WHERE json_extract(evidence.value, '$.source_event_id') = ?))",
        (ctx.owner_id, ctx.owner_id, row["connection_id"], row["resource_id"], event_id),
    ).fetchall()


@dataclass(slots=True)
class ReachedObligation:
    """One obligation an erasure of a set of events reaches, and why: the chats of the set it
    belongs to (and the owner did not create it) and the events of the set it cites."""

    obligation_id: str
    revision: int
    chats: set[tuple[str, str]]
    cited: set[str]


def obligations_reached_many(
    conn: sqlite3.Connection,
    ctx: TrustedContext,
    chats: Collection[tuple[str, str]],
    event_ids: Collection[str],
) -> dict[str, ReachedObligation]:
    """`obligations_reached` for a whole set of events in a number of statements that grows with
    the chunks, not the events: the same two clauses (the chat-wide part through the
    `chat_erasable_obligations` view, and the citation part), bound by chunks of identities."""
    found: dict[str, ReachedObligation] = {}

    def entry(row: sqlite3.Row) -> ReachedObligation:
        return found.setdefault(
            row["obligation_id"],
            ReachedObligation(row["obligation_id"], int(row["revision"]), set(), set()),
        )

    by_connection: dict[str, list[str]] = {}
    for connection_id, resource_id in dict.fromkeys(chats):
        by_connection.setdefault(connection_id, []).append(resource_id)
    for connection_id, resources in by_connection.items():
        for start in range(0, len(resources), CHUNK):
            batch = resources[start : start + CHUNK]
            marks = ", ".join("?" for _ in batch)
            for row in conn.execute(
                "SELECT c.obligation_id, c.revision, c.resource_id"  # noqa: S608 - placeholders only
                " FROM chat_erasable_obligations c WHERE c.owner_id = ? AND c.connection_id = ?"
                f" AND c.resource_id IN ({marks})",
                (ctx.owner_id, connection_id, *batch),
            ):
                entry(row).chats.add((connection_id, row["resource_id"]))
    wanted = tuple(dict.fromkeys(event_ids))
    for start in range(0, len(wanted), CHUNK):
        batch = wanted[start : start + CHUNK]
        marks = ", ".join("?" for _ in batch)
        for row in conn.execute(
            "SELECT o.obligation_id, o.revision,"  # noqa: S608 - placeholders only
            " json_extract(evidence.value, '$.source_event_id') AS cited"
            " FROM obligations o, json_each(o.evidence_json) AS evidence WHERE o.owner_id = ?"
            f" AND json_extract(evidence.value, '$.source_event_id') IN ({marks})",
            (ctx.owner_id, *batch),
        ):
            entry(row).cited.add(row["cited"])
    return found


def _staged_research_of(
    conn: sqlite3.Connection, ctx: TrustedContext, event_id: EventId, row: sqlite3.Row
) -> list[EventId]:
    """The IDs of the research events staged for every revision of every obligation that cites
    this event or belongs to its chat. Only the IDs: whether they exist is checked by the caller."""
    found: list[EventId] = []
    for obligation in obligations_reached(conn, ctx, event_id, row):
        for revision in range(1, int(obligation["revision"]) + 1):
            _, search_id, read_id = research_event_ids(
                ctx.owner_id, obligation["obligation_id"], revision
            )
            found.extend((search_id, read_id))
    return found


def _erase_group(
    conn: sqlite3.Connection,
    ctx: TrustedContext,
    event_id: EventId,
    connection_id: str,
    provider_id: str,
) -> tuple[int, list[tuple[str, str, str]]]:
    """Mark one provider object erased (every revision), derive the bodies nobody else needs and
    return `(bodies removed, manifest lines)`; the caller owns the transaction."""
    # The named event is always listed (even if already erased, so the manifest line is still
    # written); the siblings only when still retained.
    group = provider_object_group(conn, ctx, event_id, connection_id, provider_id)
    conn.execute(
        "UPDATE source_events SET retention = ? WHERE owner_id = ? AND connection_id = ?"
        " AND provider_id = ? AND retention <> ?",
        (
            RetentionState.ERASED.value,
            ctx.owner_id,
            connection_id,
            provider_id,
            RetentionState.ERASED.value,
        ),
    )
    # Rows an adapter set aside for this object (a poison edit, a revoke it could not read) name
    # it by provider ID and carry no hash or real revision, so the trigger that removes the rows
    # of the erased revision cannot match them. They would keep recording that the erased message
    # existed (D3.20b).
    conn.execute(
        "DELETE FROM sync_quarantine WHERE owner_id = ? AND connection_id = ?"
        " AND provider_id = ? AND content_hash IS NULL",
        (ctx.owner_id, connection_id, provider_id),
    )
    # What a site showed for a request built from the owner's words is a cache that costs one
    # browser run to rebuild: an erase empties it (D5.6f). The workflow index holds code-owned
    # text no message produced, so it stays. Vectors cascade, the FTS copy goes by trigger.
    # The accessibility regions that replays kept for honing are page text of the same kind.
    sweep_observation_caches(conn, ctx, apply=True)
    removed = 0
    for body_hash in {g["content_hash"] for g in group}:
        removed += conn.execute(
            "DELETE FROM source_bodies WHERE owner_id = ? AND content_hash = ? AND "  # noqa: S608 - constant fragment
            + UNSHARED_BODY,
            (
                ctx.owner_id,
                body_hash,
                ctx.owner_id,
                body_hash,
                RetentionState.RETAINED.value,
            ),
        ).rowcount
    return removed, [(connection_id, provider_id, g["revision"]) for g in group]


def _smoke_event(owner: OwnerId, connection_id: ConnectionId, now: datetime) -> SourceEvent:
    return SourceEvent(
        event_id=EventId(new_id("evt")),
        owner_id=owner,
        connection_id=connection_id,
        connection_generation=1,
        provider_id="smoke_message",
        revision="1",
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.MESSAGE,
        provider_principal="smoke_principal",
        resource_id="smoke_thread",
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.CONVENTION,
            at=now,
            zone="Europe/Brussels",
        ),
        observed_at=now,
        content_hash=content_hash(SMOKE_BODY),
    )


def _smoke(store: Store) -> None:
    owner = OwnerId(new_id("owner"))
    connection_id = ConnectionId(new_id("conn"))
    now = datetime.now(UTC)
    ctx = issue_trusted_context(owner, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    store.connections.register_connection(
        ctx,
        Connection(
            connection_id=connection_id,
            owner_id=owner,
            provider="smoke",
            provider_principal="smoke_principal",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        now,
    )
    event = _smoke_event(owner, connection_id, now)
    store.events.record_source_event(ctx, event, SMOKE_BODY)
    if store.events.get_body(ctx, event.event_id) != SMOKE_BODY:
        raise PaError(ErrorCategory.VERIFIER_FAILED, "retention smoke: body was not stored")

    erase_event_body(store, ctx, event.event_id)
    if store.events.get_body(ctx, event.event_id) is not None:
        raise PaError(ErrorCategory.VERIFIER_FAILED, "retention smoke: body survived erasure")
    tombstone = store.events.get_event(ctx, event.event_id)
    if tombstone is None or tombstone.retention is not RetentionState.ERASED:
        raise PaError(
            ErrorCategory.VERIFIER_FAILED, "retention smoke: tombstone missing or not erased"
        )
    erase_event_body(store, ctx, event.event_id)  # repeating must not raise or resurrect
    if store.events.get_body(ctx, event.event_id) is not None:
        raise PaError(ErrorCategory.VERIFIER_FAILED, "retention smoke: body returned on repeat")


def run_retention_smoke(directory: Path | None = None) -> None:
    """Record, erase and re-erase one synthetic event in a throwaway store; raise if it fails.

    The store lives in a temporary directory (under `directory` when given, for tests) and is
    deleted afterwards. Any unexpected error counts as a failed smoke, never a pass.
    """
    with tempfile.TemporaryDirectory(dir=directory, prefix="pa-retention-smoke-") as tmp:
        try:
            with open_store(Path(tmp) / "smoke.db") as store:
                _smoke(store)
        except PaError:
            raise
        except Exception as exc:
            raise PaError(
                ErrorCategory.VERIFIER_FAILED, f"retention smoke crashed ({type(exc).__name__})"
            ) from None
