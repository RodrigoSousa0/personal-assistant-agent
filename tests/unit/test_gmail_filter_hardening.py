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


def test_a_second_writer_waits_for_the_lock_and_gives_up_with_a_typed_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gmail_filter, "LOCK_WAIT_S", 0.15)
    (tmp_path / "excluded-senders.json.lock").write_bytes(b"")  # another writer holds it
    with pytest.raises(PaError) as caught:
        SenderExclusions(tmp_path).add("@shop.example.test")
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert not (tmp_path / "excluded-senders.json").exists()  # nothing was written


def test_a_crashed_holders_old_lock_is_broken(tmp_path: Path) -> None:
    lock = tmp_path / "excluded-senders.json.lock"
    lock.write_bytes(b"")
    old = time.time() - 3600
    os.utime(lock, (old, old))
    assert SenderExclusions(tmp_path).add("@shop.example.test") == ("@shop.example.test", True)
    assert not lock.exists()  # released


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
    assert sorted(p.name for p in tmp_path.iterdir()) == ["excluded-senders.json"]


def test_the_unreadable_file_message_says_which_file_to_fix(tmp_path: Path) -> None:
    (tmp_path / "excluded-senders.json").write_bytes(b"{broken")
    with pytest.raises(PaError) as caught:
        SenderExclusions(tmp_path).read()
    assert "excluded-senders.json" in caught.value.failure.message
    assert "edit or delete" in caught.value.failure.message
