"""Hardening of the sender list and header reading (D3.x security review), synthetic data."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest

from pa.connectors import gmail_filter
from pa.connectors.gmail_filter import (
    BulkHeaders,
    SenderExclusions,
    bulk_headers_from,
    classify_bulk,
)
from pa.core.results import ErrorCategory, PaError
from pa.ops.file_lock import exclusive_file_lock


@pytest.mark.parametrize(
    ("found", "expected"),
    [
        # A harmless first copy must not hide a bulk later one.
        ({"precedence": ["first-class", "bulk"]}, "bulk"),
        ({"precedence": ["bulk", "first-class"]}, "bulk"),
        ({"auto-submitted": ["no", "auto-generated"]}, "auto-generated"),
        ({"auto-submitted": ["auto-replied", "no"]}, "auto-replied"),
    ],
)
def test_every_occurrence_of_a_header_counts_not_only_the_first(
    found: dict[str, list[str]], expected: str
) -> None:
    headers = bulk_headers_from(found)
    assert classify_bulk(headers) is not None
    assert expected in {headers.precedence, headers.auto_submitted}


def test_a_repeated_list_id_and_all_harmless_copies_behave() -> None:
    assert classify_bulk(bulk_headers_from({"list-id": ["<a>", "<b>"]})) is not None
    harmless = bulk_headers_from(
        {"precedence": ["first-class", "normal"], "auto-submitted": ["no"]}
    )
    assert classify_bulk(harmless) is None
    assert classify_bulk(bulk_headers_from({})) is None
    assert harmless == BulkHeaders(precedence="first-class", auto_submitted="no")


# --- the sender list: lock, unique temp file, fix-it message --------------------------------------


LOCK = "excluded-senders.json.lock"


def test_a_second_writer_waits_for_the_lock_and_gives_up_with_a_typed_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gmail_filter, "LOCK_WAIT_S", 0.15)
    with (
        exclusive_file_lock(tmp_path / LOCK, timeout_s=1),  # another writer holds it
        pytest.raises(PaError) as caught,
    ):
        SenderExclusions(tmp_path).add("@shop.example.test")
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert "being changed" in str(caught.value)
    assert not (tmp_path / "excluded-senders.json").exists()  # nothing was written
    # Released, the next writer goes in.
    assert SenderExclusions(tmp_path).add("@shop.example.test") == ("@shop.example.test", True)


def test_a_lock_file_a_crashed_holder_left_holds_nothing(tmp_path: Path) -> None:
    """The lock is the operating system's, on the file; the file alone is not a lock. A holder
    that died left the file and no lock, so nobody has to guess from its age that it is stale
    (two writers that both guessed so used to break it and both go in)."""
    lock = tmp_path / LOCK
    lock.write_bytes(b"\0")
    old = time.time() - 3600
    os.utime(lock, (old, old))
    assert SenderExclusions(tmp_path).add("@shop.example.test") == ("@shop.example.test", True)
    fresh = tmp_path / "fresh"
    assert SenderExclusions(fresh).add("@shop.example.test") == ("@shop.example.test", True)
    assert (fresh / LOCK).exists()  # the lock file stays: deleting it is what let two in


def test_a_folder_that_cannot_be_written_ends_typed_and_says_so(tmp_path: Path) -> None:
    """Not "somebody else is changing the list": nobody is. And not an untyped `OSError`."""
    not_a_folder = tmp_path / "gmail"
    not_a_folder.write_text("a file where the folder should be", encoding="utf-8")
    started = time.monotonic()
    with pytest.raises(PaError) as caught:
        SenderExclusions(not_a_folder).add("@shop.example.test")
    assert time.monotonic() - started < 3
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert "cannot be written" in str(caught.value)


def test_two_writers_are_never_inside_at_once_even_with_an_old_lock_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Eight writers start behind a lock file that looks an hour old. With the lock that was
    created and deleted, two of them could break it and both read, change and write."""
    lock = tmp_path / LOCK
    lock.write_bytes(b"\0")
    old = time.time() - 3600
    os.utime(lock, (old, old))
    inside = 0
    most = 0
    guard = threading.Lock()
    real_write = gmail_filter._atomic_write

    def slow_write(path: Path, payload: object) -> None:
        nonlocal inside, most
        with guard:
            inside += 1
            most = max(most, inside)
        time.sleep(0.01)
        real_write(path, payload)
        with guard:
            inside -= 1

    monkeypatch.setattr(gmail_filter, "_atomic_write", slow_write)
    errors: list[BaseException] = []

    def worker(n: int) -> None:
        try:
            SenderExclusions(tmp_path).add(f"w{n}@shop.example.test")
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == [] and most == 1
    assert len(SenderExclusions(tmp_path).senders()) == 8


def test_concurrent_writers_lose_no_update(tmp_path: Path) -> None:
    errors: list[BaseException] = []

    def worker(n: int) -> None:
        try:
            store = SenderExclusions(tmp_path)  # one instance each, like the CLI and the bot
            for i in range(6):
                store.add(f"w{n}x{i}@shop.example.test")
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert len(SenderExclusions(tmp_path).senders()) == 48


def test_a_write_leaves_no_temp_file_and_uses_a_name_of_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    real_replace = Path.replace

    def spy(self: Path, target: Path) -> Path:
        seen.append(self.name)
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", spy)
    store = SenderExclusions(tmp_path)
    store.add("@a.example.test")
    store.add("@b.example.test")

    assert len(set(seen)) == 2 and all(name.endswith(".tmp") for name in seen)  # unique per write
    # No temp file is left; the lock file stays by design.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["excluded-senders.json", LOCK]


def test_the_unreadable_file_message_says_which_file_to_fix(tmp_path: Path) -> None:
    (tmp_path / "excluded-senders.json").write_bytes(b"{broken")
    with pytest.raises(PaError) as caught:
        SenderExclusions(tmp_path).read()
    assert "excluded-senders.json" in caught.value.failure.message
    assert "edit or delete" in caught.value.failure.message
