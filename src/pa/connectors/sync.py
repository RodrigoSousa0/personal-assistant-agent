"""`SyncRunner`: drives one `SourceAdapter` through a bounded slice of pages (D3.1; AD-3, H-15).

All provider I/O happens in `adapter.fetch_page`, between the repository's short transactions,
never inside one. The runner decides nothing about obligations: it moves pages into a staged
batch and asks the repository to publish it. A run that cannot finish its batch returns None and
leaves the cursor where it was; a failure is a typed `PaError`, never an empty success.
"""

from __future__ import annotations

from datetime import datetime

from pa.core.ids import ConnectionId
from pa.core.models import (
    SYNC_SLICE_MAX_PAGES,
    BatchState,
    CursorExpired,
    PublishReceipt,
    SyncBatch,
    SyncMode,
    TrustedContext,
)
from pa.core.ports import SourceAdapter
from pa.core.results import ErrorCategory, PaError
from pa.db.jobs import JobRepository
from pa.db.sync import SyncRepository


class SyncRunner:
    def __init__(self, sync: SyncRepository, jobs: JobRepository) -> None:
        self._sync = sync
        self._jobs = jobs

    async def run_once(
        self,
        ctx: TrustedContext,
        adapter: SourceAdapter,
        connection_id: ConnectionId,
        now: datetime,
    ) -> PublishReceipt | None:
        """Resume or begin one batch, fetch at most `SYNC_SLICE_MAX_PAGES` pages, and publish
        when the last page arrived. Returns None when the slice ended early (the batch stays
        STAGING for the next run) or when the provider expired the cursor (the next run
        rebuilds). Jobs are materialized after publication, in their own transaction."""
        fingerprint = adapter.query_fingerprint()
        batch = self._sync.resume_batch(ctx, connection_id, fingerprint, now)
        if batch is None:
            batch = self._sync.begin_batch(ctx, connection_id, fingerprint, now)
        token = self._start_token(ctx, batch, now)

        fetched = 0
        while batch.state is BatchState.STAGING:
            if fetched >= SYNC_SLICE_MAX_PAGES:
                return None
            fetched += 1
            try:
                page = await adapter.fetch_page(batch, token, batch.next_page)
            except PaError:
                self._sync.abandon_batch(ctx, batch.batch_id, now)
                raise
            except Exception as exc:
                # The cursor is untouched and the staged text is gone. The adapter's own
                # message is not echoed: it may carry provider or source content.
                self._sync.abandon_batch(ctx, batch.batch_id, now)
                raise PaError(
                    ErrorCategory.SOURCE_UNAVAILABLE,
                    f"{adapter.provider} adapter failed ({type(exc).__name__})",
                ) from exc
            if isinstance(page, CursorExpired):
                self._sync.abandon_batch(ctx, batch.batch_id, now)
                self._sync.mark_rebuild_required(ctx, connection_id, fingerprint, now)
                return None
            try:
                batch = self._sync.stage_page(ctx, batch.batch_id, page, now)
            except PaError:
                self._sync.abandon_batch(ctx, batch.batch_id, now)  # idempotent
                raise

        receipt = self._sync.publish_batch(ctx, batch.batch_id, now)
        self._jobs.materialize_jobs(ctx, now)
        return receipt

    def _start_token(self, ctx: TrustedContext, batch: SyncBatch, now: datetime) -> str | None:
        """None for a rebuild; the published cursor's token for an incremental batch."""
        if batch.mode is SyncMode.REBUILD:
            return None
        cursor = self._sync.get_cursor(ctx, batch.connection_id, batch.query_fingerprint)
        if cursor is None or cursor.token is None:
            # An incremental batch is only begun from a complete cursor; reaching here means
            # the cursor vanished (forget) after the batch began.
            self._sync.abandon_batch(ctx, batch.batch_id, now)
            raise PaError(ErrorCategory.STALE_REVISION, "the cursor changed since the batch began")
        return cursor.token
