"""`Store`: the database plus its repositories, opened from an explicit path.

The path is always an argument. This slice never reads `Settings().data_dir`; the caller (a
later CLI or worker slice) decides where the file lives.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING

from pa.core.models import ActionPayload, RuntimeMode
from pa.core.results import ErrorCategory, PaError
from pa.db.connection import UPDATE_RESTART_TEXT, Database
from pa.db.jobs import JobRepository
from pa.db.repositories import ConnectionRepository, EventRepository
from pa.db.sync import SyncRepository
from pa.db.writer import Writer
from pa.ops.recovery import RecoveryService

if TYPE_CHECKING:
    from pa.ops.deletion_manifest import DeletionManifest


_LOG = logging.getLogger(__name__)
# A notice -> how to say it in the voice's words, or None to send it as code wrote it.
NoticeVoice = Callable[[ActionPayload], Callable[[], ActionPayload] | None]


class Store:
    def __init__(self, db: Database, deletion_manifest: DeletionManifest | None = None) -> None:
        self.db = db
        # The external record of what the owner erased (AD-27 item 8). None means this store was
        # opened without one: erasure then leaves no external trace and intake is not checked.
        self.deletion_manifest = deletion_manifest
        self.connections = ConnectionRepository(db, deletion_manifest)
        self.events = EventRepository(db, deletion_manifest)
        self.jobs = JobRepository(db)
        self.sync = SyncRepository(db, self.events)
        self.recovery = RecoveryService(db)
        # How an owner notice is put in the model's words before it is proposed (D4.18): set by
        # `pa run` when the voice is on, read by `ActionService.propose`. None: code text.
        self.notice_voice: NoticeVoice | None = None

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


def open_store(
    path: Path,
    *,
    now: datetime | None = None,
    deletion_manifest: DeletionManifest | None = None,
    mode: RuntimeMode = RuntimeMode.FIXTURE,
) -> Store:
    """Open (creating if needed) the database at `path`; a new or empty file is migrated.

    A database at an older schema is refused with the restart sentence and left untouched: the
    upgrade belongs to `open_runtime_store`.

    Before returning, the database's instance ID is compared with `<name>.instance.id` in the same
    folder; a database that is not this instance's live one is in recovery (plan 24.7) before
    any caller can lease a job or dispatch. `now` is for tests; the default is the wall clock.

    With a `deletion_manifest`, the open also writes the manifest lines a crash left missing and
    erases anything the manifest lists that the database still holds, so no copy of the database
    can bring erased text back by being opened (`mode` only labels the owner contexts it issues).
    """
    existing = path.exists() and path.stat().st_size > 0
    db = Database(path, migrate=False)
    if db.pending is not None:
        # Only `open_runtime_store`, which holds the instance lock and the deletion manifest, may
        # upgrade an existing database, and only after a backup (DR1c, finding F8). Anything else
        # that migrated here would break the running copy, whose connections refuse a newer schema.
        db.close()
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, UPDATE_RESTART_TEXT, owner_visible=True)
    store = Store(db, deletion_manifest)
    stamp = now if now is not None else datetime.now(UTC)
    try:
        store.recovery.verify_identity(existing=existing, now=stamp)
        if deletion_manifest is not None:
            if deletion_manifest.unusable_entries:
                _LOG.warning(
                    "the deletion manifest key was replaced: %d earlier entries no longer match,"
                    " so erased text can return from an older backup",
                    deletion_manifest.unusable_entries,
                )
            from pa.ops.deletion_manifest import synchronise_on_open

            synchronise_on_open(store, deletion_manifest, mode, stamp)
    except BaseException:
        store.close()
        raise
    return store
