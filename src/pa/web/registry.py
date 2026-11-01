"""The owner's registered web sites (D5.7, AD-26): the only list of hosts John may read.

Storage is two tables from migration 028 (`web_sites`, `web_site_pages`). The registry never
contacts a site and never reads page text; it records what the owner approved and what was last
seen, and it erases by identity: a site's chunks and a page's chunks go in the same transaction as
their row, with the SQL triggers of the migration as a backstop.

Who may call it: only code holding a `TrustedContext`. The model has no path here; the command
service (`pa.web.commands`) decides which transport may register or remove a site.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal

from pydantic import Field

from pa.core.clock import UtcDatetime
from pa.core.models import Record, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text, opt_from_text, to_text
from pa.db.store import Store
from pa.memory.chunk_index import LIVE_REFERENCE_SITE
from pa.web.crawl import CrawlScope
from pa.web.urls import SiteTarget

DEFAULT_REFRESH_HOURS = 24
MAX_REFRESH_HOURS = 720
RETRY_AFTER = timedelta(hours=1)


class RefreshStatus(StrEnum):
    OK = "ok"
    PARTIAL = "partial"
    FAILED = "failed"


class SiteRecord(Record):
    host: str
    scheme: Literal["https", "http"]
    start_path: str
    prefixes: tuple[str, ...] = Field(min_length=1, max_length=8)
    refresh_hours: int = Field(ge=1, le=MAX_REFRESH_HOURS)
    added_at: UtcDatetime
    last_refresh_at: UtcDatetime | None = None
    last_refresh_status: RefreshStatus | None = None

    def scope(self) -> CrawlScope:
        return CrawlScope(self.scheme, self.host, self.start_path, self.prefixes)

    def due(self, now: datetime) -> bool:
        """A site that never refreshed is due; an ok one after its interval; one that came back
        partial or failed after an hour (a short retry, never a hot loop)."""
        if self.last_refresh_at is None:
            return True
        wait = (
            timedelta(hours=self.refresh_hours)
            if self.last_refresh_status is RefreshStatus.OK
            else min(RETRY_AFTER, timedelta(hours=self.refresh_hours))
        )
        return now >= self.last_refresh_at + wait


class SiteStats(Record):
    site: SiteRecord
    pages: int
    chunks: int


class PageState(Record):
    ref: str
    content_hash: str
    changed_at: UtcDatetime
    checked_at: UtcDatetime


@dataclass(frozen=True, slots=True)
class RemovalReport:
    pages: int
    chunks: int


@dataclass(frozen=True, slots=True)
class RefreshRequest:
    """What asking for a refresh did: sites newly marked due, sites that already waited for their
    next read, and sites read too recently to queue again."""

    queued: int
    waiting: int
    recent: int


def _site(row: sqlite3.Row) -> SiteRecord:
    return SiteRecord(
        host=row["host"],
        scheme=row["scheme"],
        start_path=row["start_path"],
        prefixes=tuple(json.loads(row["prefixes_json"])),
        refresh_hours=row["refresh_hours"],
        added_at=from_text(row["added_at"]),
        last_refresh_at=opt_from_text(row["last_refresh_at"]),
        last_refresh_status=row["last_refresh_status"],
    )


def _host_chunks(conn: sqlite3.Connection, owner_id: str, host: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM retrieval_chunks WHERE owner_id=? AND corpus='reference' "
        "AND substr(source_ref, 1, ?)=?",
        (owner_id, len(host) + 1, host + "/"),
    ).fetchone()
    return int(row[0])


def _delete_host_chunks(conn: sqlite3.Connection, owner_id: str, host: str) -> int:
    return conn.execute(
        "DELETE FROM retrieval_chunks WHERE owner_id=? AND corpus='reference' "
        "AND substr(source_ref, 1, ?)=?",
        (owner_id, len(host) + 1, host + "/"),
    ).rowcount


class SiteRegistry:
    def __init__(self, store: Store) -> None:
        self._store = store

    # --- reads ---

    def get(self, ctx: TrustedContext, host: str) -> SiteRecord | None:
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT * FROM web_sites WHERE owner_id=? AND host=?", (ctx.owner_id, host)
            ).fetchone()
        return None if row is None else _site(row)

    def stats(self, ctx: TrustedContext) -> tuple[SiteStats, ...]:
        """Every registered site with its page and chunk counts (counts only, no text)."""
        with self._store.db.reader() as conn:
            conn.execute("BEGIN")
            try:
                rows = conn.execute(
                    "SELECT * FROM web_sites WHERE owner_id=? ORDER BY host", (ctx.owner_id,)
                ).fetchall()
                stats = []
                for row in rows:
                    pages = conn.execute(
                        "SELECT COUNT(*) FROM web_site_pages WHERE owner_id=? AND host=?",
                        (ctx.owner_id, row["host"]),
                    ).fetchone()[0]
                    stats.append(
                        SiteStats(
                            site=_site(row),
                            pages=pages,
                            chunks=_host_chunks(conn, ctx.owner_id, row["host"]),
                        )
                    )
            finally:
                conn.execute("ROLLBACK")
        return tuple(stats)

    def due(self, ctx: TrustedContext, now: datetime) -> tuple[SiteRecord, ...]:
        return tuple(s.site for s in self.stats(ctx) if s.site.due(now))

    def count(self, ctx: TrustedContext) -> int:
        with self._store.db.reader() as conn:
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM web_sites WHERE owner_id=?", (ctx.owner_id,)
                ).fetchone()[0]
            )

    def pages(self, ctx: TrustedContext, host: str) -> dict[str, PageState]:
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT ref, content_hash, changed_at, checked_at FROM web_site_pages "
                "WHERE owner_id=? AND host=?",
                (ctx.owner_id, host),
            ).fetchall()
        return {
            row["ref"]: PageState(
                ref=row["ref"],
                content_hash=row["content_hash"],
                changed_at=from_text(row["changed_at"]),
                checked_at=from_text(row["checked_at"]),
            )
            for row in rows
        }

    def total_chunks(self, ctx: TrustedContext) -> int:
        with self._store.db.reader() as conn:
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM retrieval_chunks WHERE owner_id=? AND corpus='reference'",
                    (ctx.owner_id,),
                ).fetchone()[0]
            )

    def request_refresh(
        self, ctx: TrustedContext, host: str | None, *, now: datetime, min_gap: timedelta
    ) -> RefreshRequest:
        """Mark `host` (or every site) due for the next pass of the refresh task.

        A site that never refreshed is due already. One read less than `min_gap` ago is left as
        it is. The marker is the site's own refresh time, cleared: it needs no table, survives a
        restart and works from a process that is not the one running the refresh."""
        queued = waiting = recent = 0
        with self._store.writer.transaction() as conn:
            rows = conn.execute(
                "SELECT host, last_refresh_at FROM web_sites "
                "WHERE owner_id=? AND (? IS NULL OR host=?)",
                (ctx.owner_id, host, host),
            ).fetchall()
            for row in rows:
                if row["last_refresh_at"] is None:
                    waiting += 1
                elif from_text(row["last_refresh_at"]) + min_gap > now:
                    recent += 1
                else:
                    conn.execute(
                        "UPDATE web_sites SET last_refresh_at=NULL, last_refresh_status=NULL "
                        "WHERE owner_id=? AND host=?",
                        (ctx.owner_id, row["host"]),
                    )
                    queued += 1
        return RefreshRequest(queued=queued, waiting=waiting, recent=recent)

    def checkpoint(self) -> bool:
        """Copy the WAL into the database file so erased or replaced text is not left in it."""
        return self._store.writer.checkpoint()

    # --- registration ---

    def add(
        self,
        ctx: TrustedContext,
        target: SiteTarget,
        *,
        refresh_hours: int,
        now: datetime,
        max_sites: int,
    ) -> SiteRecord:
        """Register a validated target. The cap and the duplicate check run inside the write
        transaction, so two confirmations cannot both slip past the cap."""
        if not 1 <= refresh_hours <= MAX_REFRESH_HOURS:
            raise PaError(ErrorCategory.INVALID_INPUT, "refresh interval is out of range")
        host = target.host.ascii
        with self._store.writer.transaction() as conn:
            if conn.execute(
                "SELECT 1 FROM web_sites WHERE owner_id=? AND host=?", (ctx.owner_id, host)
            ).fetchone():
                raise PaError(
                    ErrorCategory.AMBIGUOUS,
                    "That site is already registered. Remove it first to change its paths.",
                )
            count = conn.execute(
                "SELECT COUNT(*) FROM web_sites WHERE owner_id=?", (ctx.owner_id,)
            ).fetchone()[0]
            if count >= max_sites:
                raise PaError(
                    ErrorCategory.BUDGET_EXHAUSTED,
                    f"At most {max_sites} trusted sites can be registered. Remove one first.",
                )
            conn.execute(
                "INSERT INTO web_sites (owner_id, host, scheme, start_path, prefixes_json, "
                "refresh_hours, added_at) VALUES (?,?,?,?,?,?,?)",
                (
                    ctx.owner_id,
                    host,
                    target.scheme,
                    target.start_path,
                    json.dumps(list(target.prefixes)),
                    refresh_hours,
                    to_text(now),
                ),
            )
            row = conn.execute(
                "SELECT * FROM web_sites WHERE owner_id=? AND host=?", (ctx.owner_id, host)
            ).fetchone()
        return _site(row)

    def remove(self, ctx: TrustedContext, host: str) -> RemovalReport:
        """Unregister a site and erase its chunks, vectors and page rows in one transaction."""
        with self._store.writer.transaction() as conn:
            if not conn.execute(
                "SELECT 1 FROM web_sites WHERE owner_id=? AND host=?", (ctx.owner_id, host)
            ).fetchone():
                raise PaError(ErrorCategory.INVALID_INPUT, "No registered site matches that host.")
            pages = conn.execute(
                "SELECT COUNT(*) FROM web_site_pages WHERE owner_id=? AND host=?",
                (ctx.owner_id, host),
            ).fetchone()[0]
            chunks = _delete_host_chunks(conn, ctx.owner_id, host)
            conn.execute("DELETE FROM web_sites WHERE owner_id=? AND host=?", (ctx.owner_id, host))
        self._store.writer.checkpoint()  # the erased text must not linger in the WAL
        return RemovalReport(pages=pages, chunks=chunks)

    def erase_stray_chunks(self, ctx: TrustedContext, host: str) -> int:
        """Delete reference chunks of `host` when the site is no longer registered (a refresh that
        was still running when the owner removed it). Does nothing for a registered site."""
        with self._store.writer.transaction() as conn:
            if conn.execute(
                "SELECT 1 FROM web_sites WHERE owner_id=? AND host=?", (ctx.owner_id, host)
            ).fetchone():
                return 0
            erased = _delete_host_chunks(conn, ctx.owner_id, host)
        if erased:
            self._store.writer.checkpoint()
        return erased

    def sweep_unaccounted(self, ctx: TrustedContext) -> int:
        """Delete every reference chunk of the owner that no registered site accounts for (its host
        is not registered, or the page lies outside every registered prefix): what a crash between
        a site's removal and its erasure, or an older version, left behind. Search already never
        serves such a chunk; this removes the text. Returns how many chunks went."""
        with self._store.writer.transaction() as conn:
            erased = conn.execute(
                "DELETE FROM retrieval_chunks AS c WHERE c.owner_id=? AND c.corpus='reference' "  # noqa: S608 - a constant clause, bound values
                f"AND NOT {LIVE_REFERENCE_SITE}",
                (ctx.owner_id,),
            ).rowcount
        if erased:
            self._store.writer.checkpoint()
        return erased

    def erase_all_reference(self, ctx: TrustedContext) -> int:
        """Delete every reference chunk of the owner, registered or not (a forget)."""
        with self._store.writer.transaction() as conn:
            erased = conn.execute(
                "DELETE FROM retrieval_chunks WHERE owner_id=? AND corpus='reference'",
                (ctx.owner_id,),
            ).rowcount
        if erased:
            self._store.writer.checkpoint()
        return erased

    def erase_unrecorded_chunks(self, ctx: TrustedContext, host: str, refs: Sequence[str]) -> int:
        """Delete reference chunks of `refs` that no page row of `host` accounts for: what a
        refresh wrote for a site that was removed and registered again while it ran."""
        erased = 0
        with self._store.writer.transaction() as conn:
            for ref in refs:
                if conn.execute(
                    "SELECT 1 FROM web_site_pages WHERE owner_id=? AND host=? AND ref=?",
                    (ctx.owner_id, host, ref),
                ).fetchone():
                    continue
                erased += conn.execute(
                    "DELETE FROM retrieval_chunks WHERE owner_id=? AND corpus='reference' "
                    "AND source_ref=?",
                    (ctx.owner_id, ref),
                ).rowcount
        if erased:
            self._store.writer.checkpoint()
        return erased

    # --- refresh bookkeeping ---

    def apply_refresh(
        self,
        ctx: TrustedContext,
        host: str,
        *,
        upserts: Sequence[PageState],
        removed: Sequence[str],
        now: datetime,
        status: RefreshStatus,
        expected_added_at: datetime,
    ) -> bool:
        """Record one refresh: page states, forgotten pages (their chunks go too) and the site's
        status, in one transaction. False when the site was removed in the meantime, or removed
        and registered again (a different `added_at`: other paths, other consent)."""
        with self._store.writer.transaction() as conn:
            if not conn.execute(
                "SELECT 1 FROM web_sites WHERE owner_id=? AND host=? AND added_at=?",
                (ctx.owner_id, host, to_text(expected_added_at)),
            ).fetchone():
                return False
            for ref in removed:
                conn.execute(
                    "DELETE FROM retrieval_chunks WHERE owner_id=? AND corpus='reference' "
                    "AND source_ref=?",
                    (ctx.owner_id, ref),
                )
                conn.execute(
                    "DELETE FROM web_site_pages WHERE owner_id=? AND host=? AND ref=?",
                    (ctx.owner_id, host, ref),
                )
            for page in upserts:
                conn.execute(
                    "INSERT INTO web_site_pages (owner_id, host, ref, content_hash, changed_at, "
                    "checked_at) VALUES (?,?,?,?,?,?) ON CONFLICT (owner_id, host, ref) DO UPDATE "
                    "SET content_hash=excluded.content_hash, changed_at=excluded.changed_at, "
                    "checked_at=excluded.checked_at",
                    (
                        ctx.owner_id,
                        host,
                        page.ref,
                        page.content_hash,
                        to_text(page.changed_at),
                        to_text(page.checked_at),
                    ),
                )
            conn.execute(
                "UPDATE web_sites SET last_refresh_at=?, last_refresh_status=? "
                "WHERE owner_id=? AND host=?",
                (to_text(now), status.value, ctx.owner_id, host),
            )
        return True

    # --- caps ---

    def enforce_caps(self, ctx: TrustedContext, *, site_cap: int, total_cap: int, host: str) -> int:
        """Drop pages until `host` holds at most `site_cap` chunks and all reference chunks at most
        `total_cap`. Returns how many pages were dropped.

        Within one site the oldest page (by last change) goes first. Across sites, the total cap
        takes from the site that holds the most pages, its oldest first, and asks again: a site
        whose pages change often (a fresh `changed_at` on every page) cannot push another site's
        stable pages out, because it is the one that gives them up."""
        dropped = 0
        with self._store.writer.transaction() as conn:
            dropped += self._trim(conn, ctx.owner_id, site_cap, host)
            dropped += self._trim(conn, ctx.owner_id, total_cap, None)
        if dropped:
            self._store.writer.checkpoint()
        return dropped

    @staticmethod
    def _trim(conn: sqlite3.Connection, owner_id: str, cap: int, host: str | None) -> int:
        rows = conn.execute(
            "SELECT p.host, p.ref, p.changed_at, (SELECT COUNT(*) FROM retrieval_chunks c "
            "WHERE c.owner_id=p.owner_id AND c.corpus='reference' AND c.source_ref=p.ref) AS n "
            "FROM web_site_pages p WHERE p.owner_id=? AND (? IS NULL OR p.host=?) "
            "ORDER BY p.changed_at, p.ref",
            (owner_id, host, host),
        ).fetchall()
        total = sum(row["n"] for row in rows)
        dropped = 0
        # Each site's pages, oldest first. A single site's cap takes its own oldest; the total cap
        # takes from whichever site holds the most pages (then the most chunks, then the name).
        by_site: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            by_site.setdefault(row["host"], []).append(row)
        while total > cap and by_site:
            giver = max(
                by_site,
                key=lambda h: (len(by_site[h]), sum(r["n"] for r in by_site[h]), h),
            )
            row = by_site[giver].pop(0)
            if not by_site[giver]:
                del by_site[giver]
            conn.execute(
                "DELETE FROM retrieval_chunks WHERE owner_id=? AND corpus='reference' "
                "AND source_ref=?",
                (owner_id, row["ref"]),
            )
            conn.execute(
                "DELETE FROM web_site_pages WHERE owner_id=? AND host=? AND ref=?",
                (owner_id, row["host"], row["ref"]),
            )
            total -= row["n"]
            dropped += 1
        return dropped
