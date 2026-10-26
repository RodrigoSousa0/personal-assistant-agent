"""`Store`: the database plus its repositories, opened from an explicit path.

The path is always an argument. This slice never reads `Settings().data_dir`; the caller (a
later CLI or worker slice) decides where the file lives.
"""

from __future__ import annotations

from pathlib import Path
from types import TracebackType

from pa.db.connection import Database
from pa.db.jobs import JobRepository
from pa.db.repositories import ConnectionRepository, EventRepository
from pa.db.sync import SyncRepository
from pa.db.writer import Writer


class Store:
    def __init__(self, db: Database) -> None:
        self.db = db
        self.connections = ConnectionRepository(db)
        self.events = EventRepository(db)
        self.jobs = JobRepository(db)
        self.sync = SyncRepository(db, self.events)

    @property
    def writer(self) -> Writer:
        return self.db.writer

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


def open_store(path: Path) -> Store:
    """Open (creating if needed) and migrate the database at `path`."""
    return Store(Database(path))
