"""Staged provider synchronization (D3.1; AD-3, H-15; plan section 6 `SyncBatch`).

A batch stages provider pages, each in its own short transaction, and publishes its events and
the advanced cursor in ONE transaction guarded by a compare-and-set: the batch is complete, the
connection is still active at the batch's generation and the cursor still has the batch's base
version. So a crash, a pause, a competing batch or an expired token leaves the published events
and the cursor exactly as they were, and nothing staged is ever visible before publication.

No network, adapter or model call belongs here; the runner fetches pages between transactions.
Staged rows hold source text, so every end of a batch deletes them in the same transaction as the
state change (migration 013 deletes them on a generation change and on forget as well).

D3.9: publication records each event inside a SAVEPOINT. A revision that cannot be stored because
the store refuses it as `invalid_input` (other content for a stored revision, an unusable item)
becomes a content-free `sync_quarantine` row and the rest of the batch publishes; any other error
still rolls everything back. The per-(connection, query) sync state the supervisor schedules from
lives here too, in its own short transactions.
"""

from __future__ import annotations

import random
import sqlite3
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime, timedelta

from pa.core.canonical import content_hash as hash_content
from pa.core.ids import BatchId, ConnectionId, new_id
from pa.core.models import (
    OWNER_COMMAND_PROVIDER_PREFIX,
    SYNC_BATCH_MAX_BYTES,
    SYNC_BATCH_MAX_ITEMS,
    SYNC_PAGE_MAX_ITEMS,
    BatchState,
    ConnectionState,
    CursorCoverage,
    ProviderPage,
    PublishReceipt,
    QuarantineReason,
    QuarantineRecord,
    RejectedItem,
    SourceCursor,
    SourceEvent,
    SourceSyncState,
    SyncBatch,
    SyncMode,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import (
    batch_from_row,
    cursor_from_row,
    from_text,
    opt_from_text,
    opt_to_text,
    to_text,
)
from pa.db.connection import Database
from pa.db.repositories import EventRepository

_OPEN = (BatchState.STAGING.value, BatchState.COMPLETE.value)

# How a quarantine row says more than its reason, without a new reason (the reason column is
# constrained by migration 018, and the reasons are a shared core enum). Both are built by code
# from identifiers, never from provider text, and `/status` and `john status` read them.
#
# A provider ID that starts with this is not a provider object: it marks an area the adapter did
# not ingest (a rebuild stopped at the batch cap), so its row is a coverage gap, not a poison item.
COVERAGE_GAP_PREFIX = "coverage:"
# The one row every capped rebuild records ("older items exist that were not ingested"). It names
# no object, so it is content-free; no real event shares its ID, so it is never released.
COVERAGE_GAP_ID = f"{COVERAGE_GAP_PREFIX}rebuild-cap"
COVERAGE_GAP_REVISION = "rebuild-cap"
# A revision that starts with this belongs to a delete (a cancelled event, a revoked message) the
# adapter could not use. The delete is not applied, so the thing it would have removed may still
# be in use: that deserves its own line in the status, apart from unreadable content.
DELETE_REJECT_PREFIX = "delete-rejected:"

# Retry spacing after a failed run: base * 2**(failures - 1), capped, then scaled down by a
# random factor in [JITTER_FLOOR, 1]. Scaling down (never up) keeps the due time inside the cap,
# and a floor above one half keeps the steps strictly increasing despite the jitter.
SYNC_BACKOFF_BASE = timedelta(seconds=60)
SYNC_BACKOFF_CAP = timedelta(hours=1)
_JITTER_FLOOR = 0.75

# Circuit breaker on one publication: more than QUARANTINE_BREAKER_MAX refused by the store, or at
# least QUARANTINE_BREAKER_MIN of them and over 1/QUARANTINE_BREAKER_SHARE_DENOMINATOR of the
# staged events (a quarter), stops it. One or two poison items among many good ones still pass.
#
# Only the store's own refusals count (a revision stored with other content, an unusable body).
# What an adapter reported as unusable while staging (`ProviderPage.rejected`) never trips it
# (D3.20b): those items were never staged, so a share of the staged events says nothing about
# them, and six poison mails in a small incremental batch used to stop publication of the good
# ones for good. They stay visible as open quarantine rows, and the per-batch bound on rows
# (`SYNC_BATCH_MAX_ITEMS`, checked while staging) still applies.
QUARANTINE_BREAKER_MAX = 50
QUARANTINE_BREAKER_MIN = 5
QUARANTINE_BREAKER_SHARE_DENOMINATOR = 4


def _size_of(body: str, event_json: str) -> int:
    return len(body.encode("utf-8")) + len(event_json.encode("utf-8"))


def with_coverage_gap(rejected: tuple[RejectedItem, ...]) -> tuple[RejectedItem, ...]:
    """The rejected items of a page that ended at the batch cap, plus the coverage-gap row.

    A page holds at most `SYNC_PAGE_MAX_ITEMS` rejected items, and the gap row must always fit:
    were the page already full of them, the model would refuse the page and the rebuild would be
    abandoned, which is the loop the cap exists to end. The overflow is dropped from the end. What
    it names is data the cap leaves out anyway, and the gap row records exactly that."""
    gap = RejectedItem(
        provider_id=COVERAGE_GAP_ID,
        revision=COVERAGE_GAP_REVISION,
        reason=QuarantineReason.OVER_SIZE,
    )
    return (*rejected[: SYNC_PAGE_MAX_ITEMS - 1], gap)


def staged_size(body: str, event: SourceEvent) -> int:
    """The bytes one staged item counts against `SYNC_BATCH_MAX_BYTES`. An adapter that wants to
    stop a rebuild at the cap, instead of having the batch abandoned, measures with this, so the
    two can never disagree about what fits (D3.20b S2)."""
    return _size_of(body, event.model_dump_json())


class SyncRepository:
    def __init__(self, db: Database, events: EventRepository) -> None:
        self._db = db
        self._events = events
        # Items dropped because the external deletion manifest lists them, per batch. In memory
        # only: it is a report for the run that staged them, not a record.
        self._suppressed: dict[BatchId, int] = {}

    def _manifest_batch(self) -> AbstractContextManager[object]:
        """Answer one transaction's deletion-manifest lookups from one read of the file instead of
        a stat per lookup (about five per item, with the writer held). An erase by this process
        inside it is still seen; another process's waits for the next transaction."""
        manifest = self._events._manifest  # same package; the repository has no public accessor
        return nullcontext() if manifest is None else manifest.batch()

    def suppressed_count(self, batch_id: BatchId) -> int:
        """How many forgotten items this repository dropped from the batch (at staging, or at
        publication for one that was staged before it was erased)."""
        return self._suppressed.get(batch_id, 0)

    # --- reads -----------------------------------------------------------------------------

    def get_batch(self, ctx: TrustedContext, batch_id: BatchId) -> SyncBatch | None:
        with self._db.reader() as conn:
            row = conn.execute(
                "SELECT * FROM sync_batches WHERE owner_id = ? AND batch_id = ?",
                (ctx.owner_id, batch_id),
            ).fetchone()
        return None if row is None else batch_from_row(row)

    def get_cursor(
        self, ctx: TrustedContext, connection_id: ConnectionId, query_fingerprint: str
    ) -> SourceCursor | None:
        with self._db.reader() as conn:
            return self._cursor_in(conn, ctx, connection_id, query_fingerprint)

    # --- batch lifecycle -------------------------------------------------------------------

    def begin_batch(
        self,
        ctx: TrustedContext,
        connection_id: ConnectionId,
        query_fingerprint: str,
        now: datetime,
    ) -> SyncBatch:
        """Start a batch from the current cursor. INCREMENTAL only when a cursor with complete
        coverage exists; a first sync and a cursor marked REBUILD_REQUIRED are REBUILD."""
        stamp = to_text(now)
        with self._db.writer.transaction() as conn:
            generation = self._active_generation(conn, ctx, connection_id)
            mode, base = self._mode_and_base(conn, ctx, connection_id, query_fingerprint)
            batch_id = BatchId(new_id("batch"))
            conn.execute(
                "INSERT INTO sync_batches (batch_id, owner_id, connection_id,"
                " connection_generation, query_fingerprint, mode, base_version, state,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    batch_id,
                    ctx.owner_id,
                    connection_id,
                    generation,
                    query_fingerprint,
                    mode.value,
                    base,
                    BatchState.STAGING.value,
                    stamp,
                    stamp,
                ),
            )
            return self._batch_in(conn, ctx, batch_id)

    def resume_batch(
        self,
        ctx: TrustedContext,
        connection_id: ConnectionId,
        query_fingerprint: str,
        now: datetime,
    ) -> SyncBatch | None:
        """The newest open batch of this (connection, query) that can still publish, or None.

        Every other open batch of the pair (an older generation, a cursor that moved on, the
        wrong mode, a duplicate) is abandoned here, so its staged text does not linger. Among
        several current batches the one that has made the most progress wins: COMPLETE first,
        then the most staged items, then the newest."""
        stamp = to_text(now)
        with self._db.writer.transaction() as conn:
            row = conn.execute(
                "SELECT state, generation FROM connections WHERE owner_id = ?"
                " AND connection_id = ?",
                (ctx.owner_id, connection_id),
            ).fetchone()
            if row is None or row["state"] != ConnectionState.ACTIVE.value:
                return None
            mode, base = self._mode_and_base(conn, ctx, connection_id, query_fingerprint)
            found_rows = conn.execute(
                "SELECT * FROM sync_batches WHERE owner_id = ? AND connection_id = ?"
                " AND query_fingerprint = ? AND state IN (?, ?)"
                " ORDER BY (state = ?) DESC, staged_items DESC, created_at DESC, rowid DESC",
                (
                    ctx.owner_id,
                    connection_id,
                    query_fingerprint,
                    *_OPEN,
                    BatchState.COMPLETE.value,
                ),
            ).fetchall()
            keep: SyncBatch | None = None
            for found in found_rows:
                batch = batch_from_row(found)
                current = (
                    batch.connection_generation == row["generation"]
                    and batch.base_version == base
                    and batch.mode is mode
                )
                if keep is None and current:
                    keep = batch
                else:
                    self._abandon_in(conn, ctx, batch.batch_id, stamp)
            return keep

    def stage_page(
        self,
        ctx: TrustedContext,
        batch_id: BatchId,
        page: ProviderPage,
        now: datetime,
        *,
        requested_page: str | None,
    ) -> SyncBatch:
        """Append one provider page in a short transaction; the last page completes the batch.

        `requested_page` is the page token the adapter was asked for (None for the first page).
        It must equal the batch's `next_page`: a compare-and-set on the page position, so two
        runs that resumed the same batch cannot both append the same page. The loser gets
        `stale_revision` and nothing changes; the batch is not its to abandon.

        A batch over its item or byte cap is abandoned (staged text deleted) after the failed
        transaction rolled back, and the caller sees `budget_exhausted`."""
        stamp = to_text(now)
        try:
            with self._db.writer.transaction() as conn, self._manifest_batch():
                batch = self._batch_in(conn, ctx, batch_id)
                if batch.state is not BatchState.STAGING:
                    raise PaError(ErrorCategory.STALE_REVISION, f"batch is {batch.state.value}")
                self._require_current(conn, ctx, batch)
                if batch.next_page != requested_page:
                    raise PaError(
                        ErrorCategory.STALE_REVISION,
                        "the batch is not at the page this run fetched",
                    )
                rows: list[tuple[int, str, str, str]] = []
                added_bytes = 0
                suppressed = 0
                for item in page.items:
                    event = item.event
                    if (
                        event.owner_id != ctx.owner_id
                        or event.owner_id != batch.owner_id
                        or event.connection_id != batch.connection_id
                    ):
                        raise PaError(
                            ErrorCategory.PERMISSION_DENIED,
                            "staged item does not belong to this batch's owner and connection",
                        )
                    if event.provider_id.startswith(OWNER_COMMAND_PROVIDER_PREFIX):
                        # Reserved for the owner-command path; refusing it here ends the batch
                        # instead of leaving one that can never publish.
                        raise PaError(
                            ErrorCategory.PERMISSION_DENIED,
                            "a provider event cannot use the owner-command provider prefix",
                        )
                    if event.connection_generation != batch.connection_generation:
                        raise PaError(
                            ErrorCategory.STALE_REVISION,
                            "staged item carries another connection generation",
                        )
                    if self._events.is_listed_forgotten(event, conn):
                        # The owner erased this identity (AD-27 item 8). Staging it would only
                        # keep its text and make publication fail, and a raise here would wedge
                        # the source on one message forever; drop it and count it.
                        suppressed += 1
                        continue
                    event_json = event.model_dump_json()
                    added_bytes += _size_of(item.body, event_json)
                    rows.append(
                        (batch.staged_items + len(rows), event.content_hash, event_json, item.body)
                    )
                items = batch.staged_items + len(rows)
                total = batch.staged_bytes + added_bytes
                if items > SYNC_BATCH_MAX_ITEMS or total > SYNC_BATCH_MAX_BYTES:
                    raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "sync batch is over its cap")
                conn.executemany(
                    "INSERT INTO sync_staged_events (owner_id, batch_id, ordinal, content_hash,"
                    " event_json, body) VALUES (?, ?, ?, ?, ?, ?)",
                    [(ctx.owner_id, batch_id, *row) for row in rows],
                )
                for rejected in page.rejected:
                    if rejected.provider_id.startswith(OWNER_COMMAND_PROVIDER_PREFIX):
                        raise PaError(
                            ErrorCategory.PERMISSION_DENIED,
                            "a rejected item cannot use the owner-command provider prefix",
                        )
                    if self._events.is_rejected_object_forgotten(
                        ctx.owner_id,
                        batch.connection_id,
                        rejected.provider_id,
                        rejected.revision,
                        conn,
                    ):
                        # The owner erased this identity, or another revision of its object (an
                        # adapter's reject carries a made-up revision, so only the object can
                        # match): a row would only record that it existed, and a raise would
                        # wedge the source on it.
                        suppressed += 1
                        continue
                    # Identifiers and a reason only: the adapter has nothing else to say, and
                    # the row must not carry content. The batch carries on without the item.
                    self._quarantine_in(
                        conn,
                        batch,
                        provider_id=rejected.provider_id,
                        revision=rejected.revision,
                        reason=rejected.reason,
                        content_hash=rejected.content_hash,
                        stamp=stamp,
                    )
                if (
                    page.rejected
                    and self._batch_quarantine_count(conn, ctx, batch_id) > SYNC_BATCH_MAX_ITEMS
                ):
                    raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "sync batch is over its cap")
                last = page.final_token is not None
                conn.execute(
                    "UPDATE sync_batches SET staged_items = ?, staged_bytes = ?, state = ?,"
                    " next_page = ?, final_token = ?, updated_at = ?"
                    " WHERE owner_id = ? AND batch_id = ?",
                    (
                        items,
                        total,
                        (BatchState.COMPLETE if last else BatchState.STAGING).value,
                        None if last else page.next_page,
                        page.final_token,
                        # Only progress refreshes the batch: a provider that keeps sending empty
                        # middle pages must not keep it alive past `recover`'s age-out.
                        stamp if rows or last else to_text(batch.updated_at),
                        ctx.owner_id,
                        batch_id,
                    ),
                )
                staged = self._batch_in(conn, ctx, batch_id)
            if suppressed:
                self._suppressed[batch_id] = self._suppressed.get(batch_id, 0) + suppressed
            return staged
        except PaError as exc:
            if exc.category is ErrorCategory.BUDGET_EXHAUSTED:
                self.abandon_batch(ctx, batch_id, now)
            raise

    def publish_batch(
        self, ctx: TrustedContext, batch_id: BatchId, now: datetime
    ) -> PublishReceipt:
        """Record the staged events and advance the cursor in one transaction, or change nothing.

        A batch that is not COMPLETE (still staging, so possibly another run's; or already ended)
        gives `stale_revision` and is left as it is. A COMPLETE batch that cannot publish
        (connection paused or at another generation, cursor already moved by a competing batch)
        is abandoned in a follow-up transaction and the caller sees `stale_revision`.

        A revision the store refuses as `invalid_input` (conflicting content for a stored
        revision) is quarantined, content-free, and the other events publish with the cursor.
        Any other error rolls the whole publication back; the batch stays COMPLETE and the
        cursor does not move."""
        stamp = to_text(now)
        with self._db.writer.transaction() as conn, self._manifest_batch():
            batch = self._batch_in(conn, ctx, batch_id)
            if batch.state is not BatchState.COMPLETE:
                raise PaError(
                    ErrorCategory.STALE_REVISION, f"batch is {batch.state.value}, not complete"
                )
            blocker = self._publish_blocker(conn, ctx, batch)
            if blocker is None:
                return self._publish_in(conn, ctx, batch, stamp)
        self.abandon_batch(ctx, batch_id, now)
        raise PaError(ErrorCategory.STALE_REVISION, blocker)

    def abandon_batch(self, ctx: TrustedContext, batch_id: BatchId, now: datetime) -> None:
        """End a batch that has not published and delete its staged text. Idempotent; a
        published batch is left alone."""
        with self._db.writer.transaction() as conn:
            self._abandon_in(conn, ctx, batch_id, to_text(now))

    def mark_rebuild_required(
        self,
        ctx: TrustedContext,
        connection_id: ConnectionId,
        query_fingerprint: str,
        now: datetime,
        *,
        base_version: int,
    ) -> None:
        """The provider expired the token the batch with `base_version` started from. Keep the
        token, version and every published event; the next batch is a REBUILD, and an
        incremental batch already in flight cannot publish over it (it is abandoned here, and
        publication re-checks). If the cursor has moved past `base_version` (a newer batch
        published a healthy cursor), the expiry is stale news and nothing changes."""
        stamp = to_text(now)
        with self._db.writer.transaction() as conn:
            moved = conn.execute(
                "UPDATE source_cursors SET coverage = ? WHERE owner_id = ? AND connection_id = ?"
                " AND query_fingerprint = ? AND version = ?",
                (
                    CursorCoverage.REBUILD_REQUIRED.value,
                    ctx.owner_id,
                    connection_id,
                    query_fingerprint,
                    base_version,
                ),
            ).rowcount
            if moved == 0:
                return
            in_flight = conn.execute(
                "SELECT batch_id FROM sync_batches WHERE owner_id = ? AND connection_id = ?"
                " AND query_fingerprint = ? AND mode = ? AND state IN (?, ?)",
                (
                    ctx.owner_id,
                    connection_id,
                    query_fingerprint,
                    SyncMode.INCREMENTAL.value,
                    *_OPEN,
                ),
            ).fetchall()
            for row in in_flight:
                self._abandon_in(conn, ctx, BatchId(row["batch_id"]), stamp)

    def prune_batches(self, ctx: TrustedContext, older_than: datetime) -> int:
        """Delete finished batches (published or abandoned) last touched before `older_than`.

        Every run leaves a row, an empty one included, so the table grows by hundreds a day.
        Kept: every open batch (recovery owns those), every row newer than the cutoff, and for
        each connection and query the newest finished row and the newest published one (the
        record of the last publication). Staged text is already gone from finished batches.
        Returns how many rows were deleted."""
        cutoff = to_text(older_than)
        with self._db.writer.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM sync_batches WHERE owner_id = ? AND state NOT IN (?, ?)"
                " AND updated_at < ? AND batch_id NOT IN ("
                "  SELECT batch_id FROM ("
                "   SELECT batch_id, ROW_NUMBER() OVER (PARTITION BY connection_id,"
                "    query_fingerprint ORDER BY updated_at DESC, rowid DESC) AS newest,"
                "   state FROM sync_batches WHERE owner_id = ? AND state NOT IN (?, ?)"
                "  ) WHERE newest = 1"
                "  UNION"
                "  SELECT batch_id FROM ("
                "   SELECT batch_id, ROW_NUMBER() OVER (PARTITION BY connection_id,"
                "    query_fingerprint ORDER BY updated_at DESC, rowid DESC) AS newest"
                "   FROM sync_batches WHERE owner_id = ? AND state = ?"
                "  ) WHERE newest = 1"
                " )",
                (
                    ctx.owner_id,
                    *_OPEN,
                    cutoff,
                    ctx.owner_id,
                    *_OPEN,
                    ctx.owner_id,
                    BatchState.PUBLISHED.value,
                ),
            )
        return cursor.rowcount

    def recover(self, ctx: TrustedContext, now: datetime, max_age: timedelta) -> int:
        """Startup pass: abandon open batches whose connection moved to another generation or
        left ACTIVE, and those with no activity (`updated_at`) for longer than `max_age`.
        Returns how many were abandoned."""
        if max_age <= timedelta(0):
            raise PaError(ErrorCategory.INVALID_INPUT, "max_age must be positive")
        stamp = to_text(now)
        cutoff = to_text(now - max_age)
        with self._db.writer.transaction() as conn:
            rows = conn.execute(
                "SELECT b.batch_id FROM sync_batches b JOIN connections c"
                " ON c.owner_id = b.owner_id AND c.connection_id = b.connection_id"
                " WHERE b.owner_id = ? AND b.state IN (?, ?)"
                " AND (c.generation <> b.connection_generation OR c.state <> ?"
                " OR b.updated_at < ?)",
                (ctx.owner_id, *_OPEN, ConnectionState.ACTIVE.value, cutoff),
            ).fetchall()
            for row in rows:
                self._abandon_in(conn, ctx, BatchId(row["batch_id"]), stamp)
        return len(rows)

    # --- helpers (all run inside the caller's transaction or reader) ------------------------

    @staticmethod
    def _cursor_in(
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        connection_id: ConnectionId,
        query_fingerprint: str,
    ) -> SourceCursor | None:
        row = conn.execute(
            "SELECT * FROM source_cursors WHERE owner_id = ? AND connection_id = ?"
            " AND query_fingerprint = ?",
            (ctx.owner_id, connection_id, query_fingerprint),
        ).fetchone()
        return None if row is None else cursor_from_row(row)

    @staticmethod
    def _batch_in(conn: sqlite3.Connection, ctx: TrustedContext, batch_id: BatchId) -> SyncBatch:
        row = conn.execute(
            "SELECT * FROM sync_batches WHERE owner_id = ? AND batch_id = ?",
            (ctx.owner_id, batch_id),
        ).fetchone()
        if row is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown sync batch")
        return batch_from_row(row)

    @staticmethod
    def _active_generation(
        conn: sqlite3.Connection, ctx: TrustedContext, connection_id: ConnectionId
    ) -> int:
        row = conn.execute(
            "SELECT state, generation FROM connections WHERE owner_id = ? AND connection_id = ?",
            (ctx.owner_id, connection_id),
        ).fetchone()
        if row is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown connection for this owner")
        if row["state"] != ConnectionState.ACTIVE.value:
            raise PaError(ErrorCategory.PERMISSION_DENIED, f"connection is {row['state']}")
        return row["generation"]

    def _mode_and_base(
        self,
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        connection_id: ConnectionId,
        query_fingerprint: str,
    ) -> tuple[SyncMode, int]:
        cursor = self._cursor_in(conn, ctx, connection_id, query_fingerprint)
        if cursor is None:
            return SyncMode.REBUILD, 0
        incremental = cursor.coverage is CursorCoverage.COMPLETE
        return (SyncMode.INCREMENTAL if incremental else SyncMode.REBUILD), cursor.version

    @staticmethod
    def _require_current(conn: sqlite3.Connection, ctx: TrustedContext, batch: SyncBatch) -> None:
        row = conn.execute(
            "SELECT state, generation FROM connections WHERE owner_id = ? AND connection_id = ?",
            (ctx.owner_id, batch.connection_id),
        ).fetchone()
        if (
            row is None
            or row["state"] != ConnectionState.ACTIVE.value
            or row["generation"] != batch.connection_generation
        ):
            raise PaError(ErrorCategory.STALE_REVISION, "connection changed since the batch began")

    def _publish_blocker(
        self, conn: sqlite3.Connection, ctx: TrustedContext, batch: SyncBatch
    ) -> str | None:
        """Why this COMPLETE batch cannot publish now, or None. Texts hold no source content."""
        try:
            self._require_current(conn, ctx, batch)
        except PaError as exc:
            return exc.failure.message
        cursor = self._cursor_in(conn, ctx, batch.connection_id, batch.query_fingerprint)
        if (0 if cursor is None else cursor.version) != batch.base_version:
            return "the cursor moved since the batch began"
        if (
            cursor is not None
            and cursor.coverage is CursorCoverage.REBUILD_REQUIRED
            and batch.mode is SyncMode.INCREMENTAL
        ):
            return "the cursor needs a rebuild, not an incremental batch"
        return None

    def _publish_in(
        self, conn: sqlite3.Connection, ctx: TrustedContext, batch: SyncBatch, stamp: str
    ) -> PublishReceipt:
        rows = conn.execute(
            "SELECT * FROM sync_staged_events WHERE owner_id = ? AND batch_id = ? ORDER BY ordinal",
            (ctx.owner_id, batch.batch_id),
        ).fetchall()
        new = duplicate = suppressed = refused = 0
        for row in rows:
            # Not `StagedEvent`: its validator would raise a bare ValueError on a body that no
            # longer matches its hash and stop the whole publication. The store refuses that
            # as `invalid_input` below, and the event is quarantined like any refused item.
            event = SourceEvent.model_validate_json(row["event_json"])
            body: str = row["body"]
            if self._events.is_listed_forgotten(event, conn):
                # Staged before the owner erased it: skip instead of rolling the batch back, so
                # the cursor still advances. Direct `record_source_event` keeps the raise.
                suppressed += 1
                continue
            # One savepoint per event: a refused event is undone alone (including the body row
            # `_record_in` may have inserted first), while every other error leaves the
            # exception to roll the whole transaction back.
            conn.execute("SAVEPOINT sync_event")
            try:
                # The one path for dedupe, the content-hash check and the live-connection check.
                recorded = self._events._record_in(conn, ctx, event, body)
            except PaError as exc:
                conn.execute("ROLLBACK TO SAVEPOINT sync_event")
                conn.execute("RELEASE SAVEPOINT sync_event")
                if exc.category is not ErrorCategory.INVALID_INPUT:
                    raise
                reason = self._refusal_reason(conn, ctx, event, body)
                # A rebuild re-reads the window under the revisions it already stored, so new text
                # there is an extractor change (Gmail revisions are immutable), not a provider
                # fault: quarantined once, like a duplicate, and outside the breaker. An
                # incremental batch that conflicts on a stored revision still counts.
                rebuilt_text = (
                    reason is QuarantineReason.CONFLICTING_CONTENT
                    and batch.mode is SyncMode.REBUILD
                )
                if not rebuilt_text:
                    refused += 1
                self._quarantine_in(
                    conn,
                    batch,
                    provider_id=event.provider_id,
                    revision=event.revision,
                    reason=reason,
                    content_hash=event.content_hash,
                    stamp=stamp,
                )
                continue
            conn.execute("RELEASE SAVEPOINT sync_event")
            if recorded:
                new += 1
                self._release_gaps(conn, ctx, batch, event, stamp)
            else:
                duplicate += 1
        quarantined = self._batch_quarantine_count(conn, ctx, batch.batch_id)
        if refused > QUARANTINE_BREAKER_MAX or (
            refused >= QUARANTINE_BREAKER_MIN
            and refused * QUARANTINE_BREAKER_SHARE_DENOMINATOR > len(rows)
        ):
            # Quarantine is for the odd poison item. A publication that sets aside this many is
            # more likely a provider or adapter fault, and publishing it would move the cursor
            # past a mass loss that nothing reports. Roll back (the caller's transaction ends
            # with this raise): the runner records the failure, /status shows it.
            raise PaError(
                ErrorCategory.INVALID_INPUT, "too many refused items; publication stopped"
            )
        version = batch.base_version + 1
        conn.execute(
            "INSERT INTO source_cursors (owner_id, connection_id, query_fingerprint,"
            " connection_generation, version, token, coverage, published_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (owner_id, connection_id, query_fingerprint) DO UPDATE SET"
            " connection_generation = excluded.connection_generation,"
            " version = excluded.version, token = excluded.token,"
            " coverage = excluded.coverage, published_at = excluded.published_at",
            (
                ctx.owner_id,
                batch.connection_id,
                batch.query_fingerprint,
                batch.connection_generation,
                version,
                batch.final_token,
                CursorCoverage.COMPLETE.value,
                stamp,
            ),
        )
        conn.execute(
            "UPDATE sync_batches SET state = ?, published_version = ?, next_page = NULL,"
            " updated_at = ? WHERE owner_id = ? AND batch_id = ?",
            (BatchState.PUBLISHED.value, version, stamp, ctx.owner_id, batch.batch_id),
        )
        conn.execute(
            "DELETE FROM sync_staged_events WHERE owner_id = ? AND batch_id = ?",
            (ctx.owner_id, batch.batch_id),
        )
        cursor = self._cursor_in(conn, ctx, batch.connection_id, batch.query_fingerprint)
        if cursor is None:  # written a few lines above, in this transaction
            raise PaError(ErrorCategory.INVALID_INPUT, "cursor missing after publication")
        if suppressed:
            self._suppressed[batch.batch_id] = self._suppressed.get(batch.batch_id, 0) + suppressed
        return PublishReceipt(
            batch_id=batch.batch_id,
            cursor=cursor,
            events_new=new,
            events_duplicate=duplicate,
            quarantined_count=quarantined,
        )

    # --- quarantine ---------------------------------------------------------------------------

    @staticmethod
    def _release_gaps(
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        batch: SyncBatch,
        event: SourceEvent,
        stamp: str,
    ) -> None:
        """A revision was recorded as new, so close the gaps it heals.

        - Another revision of the object, quarantined by an EARLIER batch: a healthy later
          revision exists. A row set aside by this same batch is never released here, whatever
          the page order, because the batch shows the object still has a refused revision. (A
          re-sighting of an older row moves it to this batch and reopens it, so it stays open
          too.)
        - The same revision, when its row was never a content conflict: an `invalid_item` or
          `over_size` row the adapter reported was a false alarm, and this revision just
          stored cleanly."""
        conn.execute(
            "UPDATE sync_quarantine SET released_at = ? WHERE owner_id = ? AND connection_id = ?"
            " AND provider_id = ? AND released_at IS NULL AND ("
            "(revision <> ? AND batch_id <> ?) OR (revision = ? AND reason <> ?))",
            (
                stamp,
                ctx.owner_id,
                event.connection_id,
                event.provider_id,
                event.revision,
                batch.batch_id,
                event.revision,
                QuarantineReason.CONFLICTING_CONTENT.value,
            ),
        )

    @staticmethod
    def _refusal_reason(
        conn: sqlite3.Connection, ctx: TrustedContext, event: SourceEvent, body: str
    ) -> QuarantineReason:
        """Conflicting content only when the body really hashes to the event's hash and the
        store holds this revision with another hash; a body that does not match its own hash,
        or any other refusal (a reused event ID), is an unusable item. Read after the savepoint
        rolled back, so it sees only what was stored before. The refusal's own text is never
        read: it can echo content."""
        if hash_content(body) != event.content_hash:
            return QuarantineReason.INVALID_ITEM
        stored = conn.execute(
            "SELECT content_hash FROM source_events WHERE owner_id = ? AND connection_id = ?"
            " AND provider_id = ? AND revision = ?",
            (ctx.owner_id, event.connection_id, event.provider_id, event.revision),
        ).fetchone()
        if stored is not None and stored["content_hash"] != event.content_hash:
            return QuarantineReason.CONFLICTING_CONTENT
        return QuarantineReason.INVALID_ITEM

    @staticmethod
    def _quarantine_in(
        conn: sqlite3.Connection,
        batch: SyncBatch,
        *,
        provider_id: str,
        revision: str,
        reason: QuarantineReason,
        content_hash: str | None,
        stamp: str,
    ) -> None:
        """Write or refresh the one row per (owner, connection, provider id, revision).

        Every sighting counts once (`times_seen`), including a second sighting of the same
        revision inside one batch, and moves the row to this batch with the latest reason and
        content hash. A re-sighting always reopens the gap (`released_at` back to NULL): the
        refused revision is still being delivered, so the object is not healed for good."""
        conn.execute(
            "INSERT INTO sync_quarantine (owner_id, connection_id, connection_generation,"
            " batch_id, query_fingerprint, provider_id, revision, reason, error_category,"
            " content_hash, first_seen_at, last_seen_at, times_seen)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)"
            " ON CONFLICT (owner_id, connection_id, provider_id, revision) DO UPDATE SET"
            " connection_generation = excluded.connection_generation,"
            " batch_id = excluded.batch_id, query_fingerprint = excluded.query_fingerprint,"
            " reason = excluded.reason, content_hash = excluded.content_hash,"
            " last_seen_at = excluded.last_seen_at, times_seen = times_seen + 1,"
            " released_at = NULL",
            (
                batch.owner_id,
                batch.connection_id,
                batch.connection_generation,
                batch.batch_id,
                batch.query_fingerprint,
                provider_id,
                revision,
                reason.value,
                ErrorCategory.INVALID_INPUT.value,
                content_hash,
                stamp,
                stamp,
            ),
        )

    @staticmethod
    def _batch_quarantine_count(
        conn: sqlite3.Connection, ctx: TrustedContext, batch_id: BatchId
    ) -> int:
        """Open rows this batch set aside (a row released again since does not count)."""
        return conn.execute(
            "SELECT COUNT(*) FROM sync_quarantine WHERE owner_id = ? AND batch_id = ?"
            " AND released_at IS NULL",
            (ctx.owner_id, batch_id),
        ).fetchone()[0]

    def list_quarantine(
        self, ctx: TrustedContext, connection_id: ConnectionId | None = None
    ) -> tuple[QuarantineRecord, ...]:
        """The owner's quarantine rows, oldest first; `connection_id` narrows them."""
        # An empty connection_id matches no row, so None can mean "all" without a second query.
        with self._db.reader() as conn:
            found = conn.execute(
                "SELECT * FROM sync_quarantine WHERE owner_id = ?"
                " AND (? IS NULL OR connection_id = ?)"
                " ORDER BY first_seen_at, provider_id, revision",
                (ctx.owner_id, connection_id, connection_id),
            ).fetchall()
        return tuple(_quarantine_from_row(row) for row in found)

    # --- sync state ---------------------------------------------------------------------------

    def get_sync_state(
        self, ctx: TrustedContext, connection_id: ConnectionId, query_fingerprint: str
    ) -> SourceSyncState | None:
        with self._db.reader() as conn:
            return self._state_in(conn, ctx, connection_id, query_fingerprint)

    def record_sync_success(
        self,
        ctx: TrustedContext,
        connection_id: ConnectionId,
        query_fingerprint: str,
        now: datetime,
        *,
        published_version: int | None,
    ) -> None:
        """A run that ended without error: failures and the backoff reset. `published_version`
        is the cursor version it published; None for a run that only made progress (the batch
        is still staging), which does not count as a new success for freshness."""
        self._write_state(
            ctx,
            connection_id,
            query_fingerprint,
            now,
            failure=None,
            reset=True,
            published_version=published_version,
        )

    def record_sync_failure(
        self,
        ctx: TrustedContext,
        connection_id: ConnectionId,
        query_fingerprint: str,
        now: datetime,
        category: ErrorCategory,
        rng: random.Random,
    ) -> None:
        """A run that raised `category`: count it and schedule the retry with backoff and
        jitter. `rng` is passed in so a test can seed it. The category is the whole record; the
        message is never stored, because it can echo provider or source content."""
        self._write_state(
            ctx, connection_id, query_fingerprint, now, failure=category, rng=rng, reset=False
        )

    def record_sync_attempt(
        self,
        ctx: TrustedContext,
        connection_id: ConnectionId,
        query_fingerprint: str,
        now: datetime,
    ) -> None:
        """Only the attempt time: for a run that lost a compare-and-set race to another run,
        which says nothing about the source's health."""
        self._write_state(ctx, connection_id, query_fingerprint, now, failure=None, reset=False)

    def _write_state(
        self,
        ctx: TrustedContext,
        connection_id: ConnectionId,
        query_fingerprint: str,
        now: datetime,
        *,
        failure: ErrorCategory | None,
        reset: bool,
        rng: random.Random | None = None,
        published_version: int | None = None,
    ) -> None:
        with self._db.writer.transaction() as conn:
            live = conn.execute(
                "SELECT 1 FROM connections WHERE owner_id = ? AND connection_id = ?"
                " AND state <> 'forgotten'",
                (ctx.owner_id, connection_id),
            ).fetchone()
            if live is None:
                return  # unknown, or forgotten: its state rows go with it, none are recreated
            old = self._state_in(conn, ctx, connection_id, query_fingerprint)
            failures = 0 if old is None else old.consecutive_failures
            category = None if old is None else old.last_failure_category
            due = None if old is None else old.next_due_at
            last_success = None if old is None else old.last_success_at
            version = None if old is None else old.last_published_version
            if reset:
                failures, category, due = 0, None, None
            if published_version is not None:
                last_success, version = now, published_version
            if failure is not None:
                if rng is None:
                    raise ValueError("a failure needs the rng that draws its jitter")
                failures, category = failures + 1, failure
                due = now + _backoff(failures, rng)
            gaps = conn.execute(
                "SELECT COUNT(*), MIN(first_seen_at) FROM sync_quarantine WHERE owner_id = ?"
                " AND connection_id = ? AND query_fingerprint = ? AND released_at IS NULL",
                (ctx.owner_id, connection_id, query_fingerprint),
            ).fetchone()
            conn.execute(
                "INSERT OR REPLACE INTO source_sync_state (owner_id, connection_id,"
                " query_fingerprint, last_attempt_at, last_success_at, last_failure_category,"
                " consecutive_failures, next_due_at, quarantined_count, oldest_quarantine_at,"
                " last_published_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ctx.owner_id,
                    connection_id,
                    query_fingerprint,
                    to_text(now),
                    opt_to_text(last_success),
                    None if category is None else category.value,
                    failures,
                    opt_to_text(due),
                    gaps[0],
                    gaps[1],
                    version,
                ),
            )

    @staticmethod
    def _state_in(
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        connection_id: ConnectionId,
        query_fingerprint: str,
    ) -> SourceSyncState | None:
        row = conn.execute(
            "SELECT * FROM source_sync_state WHERE owner_id = ? AND connection_id = ?"
            " AND query_fingerprint = ?",
            (ctx.owner_id, connection_id, query_fingerprint),
        ).fetchone()
        if row is None:
            return None
        return SourceSyncState(
            owner_id=row["owner_id"],
            connection_id=row["connection_id"],
            query_fingerprint=row["query_fingerprint"],
            last_attempt_at=opt_from_text(row["last_attempt_at"]),
            last_success_at=opt_from_text(row["last_success_at"]),
            last_failure_category=(
                None
                if row["last_failure_category"] is None
                else ErrorCategory(row["last_failure_category"])
            ),
            consecutive_failures=row["consecutive_failures"],
            next_due_at=opt_from_text(row["next_due_at"]),
            quarantined_count=row["quarantined_count"],
            oldest_quarantine_at=opt_from_text(row["oldest_quarantine_at"]),
            last_published_version=row["last_published_version"],
        )

    @staticmethod
    def _abandon_in(
        conn: sqlite3.Connection, ctx: TrustedContext, batch_id: BatchId, stamp: str
    ) -> None:
        conn.execute(
            "UPDATE sync_batches SET state = ?, next_page = NULL, updated_at = ?"
            " WHERE owner_id = ? AND batch_id = ? AND state IN (?, ?)",
            (BatchState.ABANDONED.value, stamp, ctx.owner_id, batch_id, *_OPEN),
        )
        conn.execute(
            "DELETE FROM sync_staged_events WHERE owner_id = ? AND batch_id = ?",
            (ctx.owner_id, batch_id),
        )


def _backoff(failures: int, rng: random.Random) -> timedelta:
    """Delay before the next run after `failures` in a row: exponential from the base, capped at
    the cap, scaled by a jitter factor drawn from `rng` that never pushes it past the cap."""
    steps = min(failures - 1, 20)  # past the cap anyway; keeps the power small
    delay = min(SYNC_BACKOFF_CAP, SYNC_BACKOFF_BASE * (2**steps))
    return delay * rng.uniform(_JITTER_FLOOR, 1.0)


def _quarantine_from_row(row: sqlite3.Row) -> QuarantineRecord:
    return QuarantineRecord(
        owner_id=row["owner_id"],
        connection_id=row["connection_id"],
        connection_generation=row["connection_generation"],
        batch_id=row["batch_id"],
        query_fingerprint=row["query_fingerprint"],
        provider_id=row["provider_id"],
        revision=row["revision"],
        reason=QuarantineReason(row["reason"]),
        error_category=ErrorCategory(row["error_category"]),
        content_hash=row["content_hash"],
        first_seen_at=from_text(row["first_seen_at"]),
        last_seen_at=from_text(row["last_seen_at"]),
        times_seen=row["times_seen"],
        released_at=opt_from_text(row["released_at"]),
    )
