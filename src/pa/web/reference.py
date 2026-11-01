"""Refresh of the `reference` corpus from the registered sites (D5.7, AD-26).

One refresh of one site: crawl it (`pa.web.crawl`), compare each page with what was indexed last
time, write the changes through the public `ChunkIndex.index_texts` API, then record the page
states and forget the pages that are gone. The order is the crash-safe one: chunks first, page
state second. A crash between the two leaves chunks without a state row, and the next refresh sees
"hash differs", rewrites identical chunks (a no-op) and records the state.

Change detection. A page whose extracted text hashes the same as last time is *unchanged*: its
chunks are not rewritten, only their expiry is extended (the same text under the same `at` leaves
every row alone, so the vectors stay valid). A changed page replaces its chunks inside one writer
transaction (`index_texts`), and the vectors are cut with the old chunks by the foreign key; the
new ones are embedded after that transaction closes. A page that returned 404 or 410, turned
`noindex`, or now redirects elsewhere is removed with its chunks. A page that merely failed to load
is left alone.

Freshness. Every successful visit sets `expires_at` to now plus the time to live, so a site that
stays unreachable for longer than that stops answering (`ChunkIndex.search` never returns an
expired chunk, and `purge_expired` removes the rows).

What is stored per chunk is built by the chunk index from fields code owns: the site (host), the
page title (cleaned and capped there) and the fetch date, plus the ingestion scan flags. This
module passes the page text through unchanged; it never rewrites or filters it. Logs carry counts
only.

The embedding that `index_texts` triggers runs in a worker thread, like the other model calls, and
follows whatever `ChunkIndex` the caller built: pass one with `embed_on_index=False` to keep
embedding in the supervisor's own GPU-locked step.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import timedelta
from functools import partial

import anyio

from pa.core.clock import OWNER_TIMEZONE, Clock
from pa.core.models import TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.memory.chunk_index import ChunkIndex, TextItem
from pa.memory.chunks import Corpus
from pa.web.crawl import CrawlResult, SiteCrawler, StopReason
from pa.web.registry import (
    DEFAULT_REFRESH_HOURS,
    PageState,
    RefreshStatus,
    RemovalReport,
    SiteRegistry,
)

_LOG = logging.getLogger(__name__)
SOURCE_KIND = "web"


@dataclass(frozen=True, slots=True)
class ReferenceLimits:
    """Settings the owner can change (`PA_WEB_*`; `pa.web.wiring.reference_limits`)."""

    max_sites: int = 20
    default_refresh_hours: int = DEFAULT_REFRESH_HOURS
    ttl_hours: int = 168
    site_chunk_cap: int = 1500
    total_chunk_cap: int = 4000


@dataclass(frozen=True, slots=True)
class RefreshReport:
    """Counts only: no URL, title or text."""

    host: str
    status: RefreshStatus
    fetched: int = 0
    indexed: int = 0
    unchanged: int = 0
    removed: int = 0
    capped: int = 0
    requests: int = 0
    stopped: str | None = None
    skipped: dict[str, int] = field(default_factory=dict)
    hidden_chars: int = 0


def _status(result: CrawlResult) -> RefreshStatus:
    if result.stopped in (None, StopReason.PAGE_CAP):
        return RefreshStatus.OK
    return RefreshStatus.PARTIAL if result.pages else RefreshStatus.FAILED


class ReferenceIndex:
    def __init__(
        self,
        registry: SiteRegistry,
        chunks: ChunkIndex,
        crawler: SiteCrawler,
        *,
        clock: Clock,
        limits: ReferenceLimits | None = None,
    ) -> None:
        self._registry = registry
        self._chunks = chunks
        self._crawler = crawler
        self._clock = clock
        self._limits = limits or ReferenceLimits()

    @property
    def registry(self) -> SiteRegistry:
        return self._registry

    @property
    def limits(self) -> ReferenceLimits:
        return self._limits

    async def refresh_due(self, ctx: TrustedContext) -> tuple[RefreshReport, ...]:
        """Refresh every site whose interval has passed, one after the other (one request per
        second per host is a per-site rule; sites are not crawled in parallel)."""
        reports = []
        for site in self._registry.due(ctx, self._clock.now()):
            reports.append(await self.refresh_site(ctx, site.host))
        return tuple(reports)

    async def refresh_site(self, ctx: TrustedContext, host: str) -> RefreshReport:
        site = self._registry.get(ctx, host)
        if site is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "No registered site matches that host.")
        known = self._registry.pages(ctx, host)
        result = await self._crawler.crawl(site.scope(), known_refs=tuple(known))
        now = self._clock.now()
        expires = now + timedelta(hours=self._limits.ttl_hours)

        items: list[TextItem] = []
        for page in result.pages:
            previous = known.get(page.ref)
            same = previous is not None and previous.content_hash == page.content_hash
            items.append(
                TextItem(
                    source_kind=SOURCE_KIND,
                    source_ref=page.ref,
                    text=page.text,
                    label=host,
                    title=page.title,
                    # An unchanged page keeps the date it last changed, so its rows stay as they
                    # are and only the expiry moves.
                    at=previous.changed_at if same and previous is not None else now,
                    expires_at=expires,
                    zone=OWNER_TIMEZONE,
                )
            )

        # The owner may have removed the site (or removed it and registered it again with other
        # paths) while the crawl ran: write nothing then.
        current = self._registry.get(ctx, host)
        if current is None:
            self._registry.erase_stray_chunks(ctx, host)
            raise PaError(ErrorCategory.STALE_REVISION, "The site was removed during the refresh.")
        if current.added_at != site.added_at or current.prefixes != site.prefixes:
            raise PaError(ErrorCategory.STALE_REVISION, "The site changed during the refresh.")

        indexed = unchanged = 0
        skipped_refs: set[str] = set()
        if items:
            report = await anyio.to_thread.run_sync(
                partial(self._chunks.index_texts, ctx, Corpus.REFERENCE, items)
            )
            indexed, unchanged = report.indexed, report.unchanged
            skipped_refs = set(report.skipped)

        upserts = [
            PageState(
                ref=page.ref,
                content_hash=page.content_hash,
                changed_at=item.at,
                checked_at=now,
            )
            for page, item in zip(result.pages, items, strict=True)
            if page.ref not in skipped_refs
        ]
        applied = self._registry.apply_refresh(
            ctx,
            host,
            upserts=upserts,
            removed=result.removed,
            now=now,
            status=_status(result),
            expected_added_at=site.added_at,
        )
        if not applied:  # removed, or removed and registered again, since the check above
            self._registry.erase_stray_chunks(ctx, host)
            self._registry.erase_unrecorded_chunks(ctx, host, [item.source_ref for item in items])
            raise PaError(ErrorCategory.STALE_REVISION, "The site changed during the refresh.")
        capped = self._registry.enforce_caps(
            ctx,
            host=host,
            site_cap=self._limits.site_chunk_cap,
            total_cap=self._limits.total_chunk_cap,
        )
        if indexed or result.removed:
            # Replaced and forgotten text must not linger in the WAL (traceability note, D4.8).
            await anyio.to_thread.run_sync(self._registry.checkpoint)
        _LOG.info(
            "reference refresh: fetched=%d indexed=%d unchanged=%d removed=%d capped=%d "
            "requests=%d hidden_chars=%d stopped=%s",
            len(result.pages),
            indexed,
            unchanged,
            len(result.removed),
            capped,
            result.requests,
            result.hidden_chars,
            result.stopped.value if result.stopped else "none",
        )
        return RefreshReport(
            host=host,
            status=_status(result),
            fetched=len(result.pages),
            indexed=indexed,
            unchanged=unchanged,
            removed=len(result.removed),
            capped=capped,
            requests=result.requests,
            stopped=result.stopped.value if result.stopped else None,
            skipped=dict(result.skipped),
            hidden_chars=result.hidden_chars,
        )

    def remove_site(self, ctx: TrustedContext, host: str) -> RemovalReport:
        """Unregister `host` and erase everything fetched from it."""
        return self._registry.remove(ctx, host)

    def forget_all(self, ctx: TrustedContext) -> RemovalReport:
        """Unregister every site of the owner and erase all reference text (`pa forget`)."""
        pages = chunks = 0
        for stats in self._registry.stats(ctx):
            report = self._registry.remove(ctx, stats.site.host)
            pages += report.pages
            chunks += report.chunks
        # Whatever remains was written by a refresh that raced a removal, or by an older version.
        chunks += self._registry.erase_all_reference(ctx)
        return RemovalReport(pages=pages, chunks=chunks)
