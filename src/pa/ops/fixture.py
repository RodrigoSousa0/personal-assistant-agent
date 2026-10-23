"""Fixture-only process admission; no personal runtime or provider access."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from pa.core.results import ErrorCategory, PaError

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl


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
            if sys.platform == "win32":
                if stream.seek(0, os.SEEK_END) == 0:
                    stream.write(b"\0")
                    stream.flush()
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, "another fixture replay holds this database"
            ) from exc
        yield path
