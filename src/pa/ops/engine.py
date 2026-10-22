"""Facts about the local runtime that the plan treats as gates: SQLite engine and time-zone data.

Python's version says nothing about the SQLite engine it loads, and Windows has no system
IANA time-zone database, so both are read from the running interpreter instead of assumed.
"""

from __future__ import annotations

import sqlite3
import tempfile
import zoneinfo
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from importlib import metadata
from pathlib import Path

from pa.core.clock import OWNER_TIMEZONE

# SQLite WAL-reset bug: present from 3.7.0 to 3.51.2; fixed in 3.51.3 and backported to
# 3.44.6 and 3.50.7 (https://sqlite.org/wal.html#walresetbug).
WAL_RESET_FIXED_FROM = (3, 51, 3)
WAL_RESET_BACKPORTS = {(3, 44): 6, (3, 50): 7}


def version_tuple(text: str) -> tuple[int, int, int]:
    parts = [int(p) for p in text.split(".")[:3]]
    parts += [0] * (3 - len(parts))
    return parts[0], parts[1], parts[2]


def has_wal_reset_fix(version: tuple[int, int, int]) -> bool:
    if version >= WAL_RESET_FIXED_FROM:
        return True
    patch = WAL_RESET_BACKPORTS.get(version[:2])
    return patch is not None and version[2] >= patch


@dataclass(frozen=True, slots=True)
class SqliteProfile:
    version: str
    source_id: str
    fts5: bool
    wal: bool
    foreign_keys: bool
    wal_reset_fix: bool


def sqlite_profile() -> SqliteProfile:
    """Probe the engine Python actually loaded, using a throwaway file database."""
    with (
        tempfile.TemporaryDirectory() as tmp,
        closing(sqlite3.connect(Path(tmp) / "probe.db")) as db,
    ):
        source_id = str(db.execute("select sqlite_source_id()").fetchone()[0])
        wal = db.execute("pragma journal_mode=wal").fetchone()[0] == "wal"
        db.execute("pragma foreign_keys=on")
        foreign_keys = db.execute("pragma foreign_keys").fetchone()[0] == 1
        try:
            db.execute("create virtual table probe_fts using fts5(body)")
            fts5 = True
        except sqlite3.OperationalError:
            fts5 = False
        db.execute("pragma journal_mode=delete")
    version = sqlite3.sqlite_version
    return SqliteProfile(
        version=version,
        source_id=source_id,
        fts5=fts5,
        wal=wal,
        foreign_keys=foreign_keys,
        wal_reset_fix=has_wal_reset_fix(version_tuple(version)),
    )


@dataclass(frozen=True, slots=True)
class TimezoneProfile:
    key: str
    available: bool
    dst_transition_ok: bool
    source: str


def tz_source() -> str:
    try:
        tzdata = f"tzdata package {metadata.version('tzdata')}"
    except metadata.PackageNotFoundError:
        tzdata = "no tzdata package"
    system = f"system {zoneinfo.TZPATH[0]}" if zoneinfo.TZPATH else "no system database"
    return f"{system}; {tzdata}"


def owner_timezone_profile() -> TimezoneProfile:
    """Load Europe/Brussels and check the 25 October 2026 change from CEST to CET."""
    try:
        tz = zoneinfo.ZoneInfo(OWNER_TIMEZONE)
    except zoneinfo.ZoneInfoNotFoundError:
        return TimezoneProfile(OWNER_TIMEZONE, False, False, tz_source())
    before = datetime(2026, 10, 25, 0, 59, tzinfo=UTC).astimezone(tz).utcoffset()
    after = datetime(2026, 10, 25, 1, 0, tzinfo=UTC).astimezone(tz).utcoffset()
    ok = before == timedelta(hours=2) and after == timedelta(hours=1)
    return TimezoneProfile(OWNER_TIMEZONE, True, ok, tz_source())
