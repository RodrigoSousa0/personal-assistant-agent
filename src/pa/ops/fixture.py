"""Fixture-only process admission; no personal runtime or provider access."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from pa.core.results import ErrorCategory, PaError
from pa.ops.file_lock import try_lock


@contextmanager
def fixture_replay_lock(db_path: Path) -> Iterator[Path]:
    """Hold an OS lock across inference so only dead replay workers can be recovered.

    Closing the descriptor, including after process death, releases the lock. The file stays
    in place: unlinking it could let two processes lock different files for the same database.
    """
    path = db_path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(path.name + ".replay.lock").open("a+b") as stream:
        try:
            try_lock(stream)
        except OSError as exc:
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, "another fixture replay holds this database"
            ) from exc
        yield path
