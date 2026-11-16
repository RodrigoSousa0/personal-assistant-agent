"""One writer at a time on a small state file, between threads and between processes.

An exclusive operating-system lock (`msvcrt` on Windows, `fcntl` elsewhere) on a lock file kept
beside the file it guards. Two rules make it safe where a lock file created and deleted is not:

* **The lock file stays.** Nothing deletes it, so two writers can never hold "the lock" on two
  different files, and Windows never answers "access denied" for a file whose deletion is still
  in progress.
* **A dead holder holds nothing.** The operating system drops the lock with the handle, so no
  writer has to guess from a file's age that a lock is stale, and no writer can break a lock
  that somebody still holds.

`john run`, the `john` terminal and a one-off command are separate processes that read, change
and write the same files (the excluded-senders list, the hosted usage file, the deletion
manifest); without the lock one of two updates made at the same moment is lost.
"""

from __future__ import annotations

import contextlib
import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

POLL_S = 0.02


class LockBusy(Exception):
    """Another writer held the lock for the whole wait."""


class LockDenied(LockBusy):
    """The lock file cannot be opened: its folder cannot be written."""


def try_lock(stream: BinaryIO) -> None:
    """Take the lock now or raise `OSError`. On Windows the lock is on the first byte, which
    must exist."""
    if sys.platform == "win32":
        if stream.seek(0, os.SEEK_END) == 0:
            stream.write(b"\0")
            stream.flush()
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def unlock(stream: BinaryIO) -> None:
    with contextlib.suppress(OSError):
        if sys.platform == "win32":
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


@contextmanager
def exclusive_file_lock(lock_file: Path, *, timeout_s: float) -> Iterator[None]:
    """Hold the lock on `lock_file` for the body. Polled until `timeout_s`, then `LockBusy`;
    `LockDenied` when the lock file cannot be opened at all. The caller turns either into its
    own typed failure."""
    try:
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        stream = lock_file.open("a+b")
    except OSError:
        raise LockDenied from None
    with stream:
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                try_lock(stream)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise LockBusy from None
                time.sleep(POLL_S)
        try:
            yield
        finally:
            unlock(stream)


__all__ = ["LockBusy", "LockDenied", "exclusive_file_lock", "try_lock", "unlock"]
