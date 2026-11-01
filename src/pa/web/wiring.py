"""How the trusted-site pieces are put together for a running process (D5.7 part 2).

`Settings` holds the owner's limits (`PA_WEB_*`); `ReferenceLimits` is what the web code takes.
`WebServices` is the set a process shares: one `SitesService` (its pending confirmation codes live
in it, so the Telegram loop, the plain-language `add_site` action and the John AI session of one
process must all use the same instance), the registry, and the `ReferenceIndex` that the refresh
task of `john run` drives.

The chunk index given to the `ReferenceIndex` is built **without** a dense lane. Embedding is a
GPU job, and the supervisor does it itself under the shared model lock after a refresh has
written text (`Supervisor._web_step`); letting `index_texts` embed would run it on a worker thread
outside that lock. A process that has no refresh task (the `john` session, `john sites`) never
fetches or embeds anything: it only needs the registry and the service.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import anyio

from pa.core.clock import Clock
from pa.db.store import Store
from pa.memory.chunk_index import ChunkIndex
from pa.ops.config import Settings
from pa.web.commands import SitesService
from pa.web.crawl import CrawlLimits, SiteCrawler
from pa.web.fetch import Fetcher
from pa.web.reference import ReferenceIndex, ReferenceLimits
from pa.web.registry import SiteRegistry

__all__ = ["WebServices", "build_sites_service", "build_web_services", "reference_limits"]


def reference_limits(settings: Settings) -> ReferenceLimits:
    """The limits the owner set (`PA_WEB_*`), validated by `Settings`. The site chunk cap never
    exceeds the total cap, so a per-site allowance larger than the whole is not a promise."""
    return ReferenceLimits(
        max_sites=settings.web_max_sites,
        default_refresh_hours=settings.web_refresh_hours,
        ttl_hours=settings.web_ttl_hours,
        site_chunk_cap=min(settings.web_site_chunk_cap, settings.web_total_chunk_cap),
        total_chunk_cap=settings.web_total_chunk_cap,
    )


def build_sites_service(store: Store, clock: Clock, settings: Settings) -> SitesService:
    """The command service alone: no fetcher, no crawler, nothing that touches the network."""
    return SitesService(SiteRegistry(store), clock, limits=reference_limits(settings))


@dataclass(frozen=True, slots=True)
class WebServices:
    sites: SitesService
    registry: SiteRegistry
    reference: ReferenceIndex
    chunks: ChunkIndex
    limits: ReferenceLimits


def build_web_services(
    store: Store,
    clock: Clock,
    settings: Settings,
    fetcher: Fetcher,
    *,
    sites: SitesService | None = None,
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
) -> WebServices:
    """Everything the refresh task needs, over `fetcher` (the production `HttpxFetcher`, or a
    fake in a test). `sites` is the process's shared service when it has one already. The crawl
    limits are the registered defaults: depth 2, 50 pages, 2 MB and 10 s per page, one request per
    second per host."""
    limits = reference_limits(settings)
    registry = SiteRegistry(store)
    chunks = ChunkIndex(store)  # no dense lane: the supervisor embeds under the model lock
    crawler = SiteCrawler(fetcher, limits=CrawlLimits(), clock=clock, sleep=sleep)
    return WebServices(
        sites=sites if sites is not None else SitesService(registry, clock, limits=limits),
        registry=registry,
        reference=ReferenceIndex(registry, chunks, crawler, clock=clock, limits=limits),
        chunks=chunks,
        limits=limits,
    )
