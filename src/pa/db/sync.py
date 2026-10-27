"""Staged provider synchronization (D3.1; AD-3, H-15; plan section 6 `SyncBatch`).

A batch stages provider pages, each in its own short transaction, and publishes its events and
the advanced cursor in ONE transaction guarded by a compare-and-set: the batch is complete, the
connection is still active at the batch's generation and the cursor still has the batch's base
version. So a crash, a pause, a competing batch or an expired token leaves the published events
and the cursor exactly as they were, and nothing staged is ever visible before publication.

No network, adapter or model call belongs here; the runner fetches pages between transactions.
Staged rows hold source text, so every end of a batch deletes them in the same transaction as the
state change (migration 013 deletes them on a generation change and on forget as well).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from pa.core.ids import BatchId, ConnectionId, new_id
from pa.core.models import (
    OWNER_COMMAND_PROVIDER_PREFIX,
    SYNC_BATCH_MAX_BYTES,
    SYNC_BATCH_MAX_ITEMS,
    BatchState,
    ConnectionState,
    CursorCoverage,
    ProviderPage,
    PublishReceipt,
    SourceCursor,
    SyncBatch,
    SyncMode,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import (
    batch_from_row,
    cursor_from_row,
    staged_event_from_row,
    to_text,
)
from pa.db.connection import Database
from pa.db.repositories import EventRepository

_OPEN = (BatchState.STAGING.value, BatchState.COMPLETE.value)


class SyncRepository:
    def __init__(self, db: Database, events: EventRepository) -> None:
        self._db = db
        self._events = events
        # Items dropped because the external deletion manifest lists them, per batch. In memory
        # only: it is a report for the run that staged them, not a record.
        self._suppressed: dict[BatchId, int] = {}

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
            with self._db.writer.transaction() as conn:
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
                    if self._events.is_listed_forgotten(event):
                        # The owner erased this identity (AD-27 item 8). Staging it would only
                        # keep its text and make publication fail, and a raise here would wedge
                        # the source on one message forever; drop it and count it.
                        suppressed += 1
                        continue
                    event_json = event.model_dump_json()
                    added_bytes += len(item.body.encode("utf-8")) + len(event_json.encode("utf-8"))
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

        Conflicting content for an existing revision rolls the whole publication back with
        `invalid_input`; the batch stays COMPLETE and the cursor does not move."""
        stamp = to_text(now)
        with self._db.writer.transaction() as conn:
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
        new = duplicate = suppressed = 0
        for row in rows:
            staged = staged_event_from_row(row)
            if self._events.is_listed_forgotten(staged.event):
                # Staged before the owner erased it: skip instead of rolling the batch back, so
                # the cursor still advances. Direct `record_source_event` keeps the raise.
                suppressed += 1
                continue
            # The one path for dedupe, the content-hash check and the live-connection check.
            if self._events._record_in(conn, ctx, staged.event, staged.body):
                new += 1
            else:
                duplicate += 1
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
            batch_id=batch.batch_id, cursor=cursor, events_new=new, events_duplicate=duplicate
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
