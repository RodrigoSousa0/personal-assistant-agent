"""`SyncRunner`: drives one `SourceAdapter` through a bounded slice of pages (D3.1; AD-3, H-15).

All provider I/O happens in `adapter.fetch_page`, between the repository's short transactions,
never inside one. The runner decides nothing about obligations: it moves pages into a staged
batch and asks the repository to publish it. A run that cannot finish its batch returns None and
leaves the cursor where it was; a failure is a typed `PaError`, never an empty success.
"""

from __future__ import annotations

from datetime import datetime, timedelta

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

# Failures that make a batch unpublishable on its own: end it. Everything else (rate limits,
# an unavailable provider, a lost race) leaves the batch for the next run or for `recover`.
_ABANDONING = frozenset({ErrorCategory.PERMISSION_DENIED, ErrorCategory.INVALID_INPUT})
# An open batch with no progress for this long is ended (and its staged text deleted) at the
# start of the next run, so text kept for resumption after a transient failure cannot linger.
SYNC_STAGING_MAX_AGE = timedelta(hours=24)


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
        self._sync.recover(ctx, now, SYNC_STAGING_MAX_AGE)
        batch = self._sync.resume_batch(ctx, connection_id, fingerprint, now)
        if batch is None:
            batch = self._sync.begin_batch(ctx, connection_id, fingerprint, now)
        token = self._start_token(ctx, batch)

        fetched = 0
        while batch.state is BatchState.STAGING:
            if fetched >= SYNC_SLICE_MAX_PAGES:
                return None
            fetched += 1
            requested = batch.next_page
            try:
                page = await adapter.fetch_page(batch, token, requested)
            except PaError as exc:
                if exc.category in _ABANDONING:
                    self._sync.abandon_batch(ctx, batch.batch_id, now)
                raise
            except Exception as exc:
                # A transient failure keeps the batch STAGING at its next_page, so the next run
                # resumes instead of refetching. The staged text left behind stays erasable
                # (migration 013 triggers) and `recover` ends the batch if it ages out. The
                # adapter's own message is not echoed: it may carry provider or source content.
                raise PaError(
                    ErrorCategory.SOURCE_UNAVAILABLE,
                    f"{adapter.provider} adapter failed ({type(exc).__name__})",
                ) from exc
            if isinstance(page, CursorExpired):
                self._sync.abandon_batch(ctx, batch.batch_id, now)
                self._sync.mark_rebuild_required(
                    ctx, connection_id, fingerprint, now, base_version=batch.base_version
                )
                return None
            try:
                batch = self._sync.stage_page(
                    ctx, batch.batch_id, page, now, requested_page=requested
                )
            except PaError as exc:
                if exc.category in _ABANDONING:
                    self._sync.abandon_batch(ctx, batch.batch_id, now)
                raise  # stale_revision: the batch may be another run's, so it is not ours to end

        receipt = self._sync.publish_batch(ctx, batch.batch_id, now)
        self._jobs.materialize_jobs(ctx, now)
        return receipt

    def _start_token(self, ctx: TrustedContext, batch: SyncBatch) -> str | None:
        """None for a rebuild; the published cursor's token for an incremental batch."""
        if batch.mode is SyncMode.REBUILD:
            return None
        cursor = self._sync.get_cursor(ctx, batch.connection_id, batch.query_fingerprint)
        if cursor is None or cursor.token is None:
            # An incremental batch is only begun from a complete cursor; reaching here means
            # the cursor vanished (forget, which also ended the batch) after the batch began.
            raise PaError(ErrorCategory.STALE_REVISION, "the cursor changed since the batch began")
        return cursor.token
