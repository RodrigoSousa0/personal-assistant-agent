"""S0a: the estimator's calibration, its file, and what a hostile message or file can do to it.

The provider's own prompt count is compared with the estimate after each call. A shortfall raises
a factor in memory at once; the file changes only after three consistent shortfalls (or when the
owner adopts a probe report); a factor is capped at 2.0 and can never push a class past its bytes;
a damaged, oversized or non-regular file is ignored; and the write is durable.
"""

from __future__ import annotations

import json
import os
import random
import stat
from pathlib import Path
from typing import Any

import pytest

from pa.agents import tokens
from pa.agents.tokens import (
    MAX_FACTOR,
    MAX_FILE_BYTES,
    MAX_FRAMING_FACTOR,
    PERSIST_AFTER,
    Calibration,
    Script,
    estimate_tokens,
    estimate_wire,
)


def body(text: str) -> dict[str, Any]:
    return {"messages": [{"role": "user", "content": text}]}


# A Russian text of 120 letters: a class the factors can scale (OTHER), in one string.
RUSSIAN = "Напомни мне в четверг утром забронировать билет и найди свободные выходные " * 2
# Common words cost one token each but three or four bytes, so their factor has room to rise.
LISTED = "the and with that this from " * 12


@pytest.fixture
def fresh() -> Calibration:
    return Calibration()


@pytest.fixture
def bound(tmp_path: Path) -> tuple[Calibration, Path]:
    path = tmp_path / "token_calibration.json"
    cal = Calibration()
    cal.bind(path)
    return cal, path


def short_by(cal: Calibration, text: str, extra: int) -> tokens.Observation:
    estimate = estimate_wire(body(text), calibration=cal)
    return cal.observe(estimate, estimate.total + extra)


# --- raising a factor --------------------------------------------------------------------------


def test_a_provider_count_above_the_estimate_raises_the_factor_at_once(fresh: Calibration) -> None:
    estimate = estimate_wire(body(RUSSIAN), calibration=fresh)
    result = fresh.observe(estimate, estimate.total + 60)
    assert result.raised and result.ratio == pytest.approx((estimate.total + 60) / estimate.total)
    assert fresh.factor(Script.OTHER) > 1.0
    assert fresh.factor(Script.WIDE) == 1.0 and fresh.factor(Script.LATIN) == 1.0
    assert estimate_wire(body(RUSSIAN), calibration=fresh).total >= estimate.total + 60


def test_the_next_estimate_is_at_least_every_observed_count(fresh: Calibration) -> None:
    rng = random.Random(7)  # noqa: S311 - synthetic
    for _ in range(40):
        cal = Calibration()  # each shortfall on its own: the guarantee is per observation
        text = RUSSIAN + "synthetic quarterly " * rng.randint(1, 8)
        estimate = estimate_wire(body(text), calibration=cal)
        actual = estimate.total + rng.randint(1, 25)
        result = cal.observe(estimate, actual)
        assert not result.capped
        assert estimate_wire(body(text), calibration=cal).total >= actual


def test_a_count_below_the_estimate_never_lowers_a_factor(fresh: Calibration) -> None:
    short_by(fresh, RUSSIAN, 60)
    raised = fresh.factor(Script.OTHER)
    again = estimate_wire(body(RUSSIAN), calibration=fresh)
    result = fresh.observe(again, 10)  # a cache hit reports far fewer tokens
    assert not result.raised
    assert fresh.factor(Script.OTHER) == raised


def test_a_factor_never_drops_below_its_default(fresh: Calibration) -> None:
    estimate = estimate_wire(body(RUSSIAN), calibration=fresh)
    for actual in (0, 1, estimate.total // 2, estimate.total):
        fresh.observe(estimate, actual)
    assert all(fresh.factor(script) == 1.0 for script in Script)


def test_text_that_is_charged_by_bytes_is_never_scaled(fresh: Calibration) -> None:
    estimate = estimate_wire(body("1234567890" * 40), calibration=fresh)
    fresh.observe(estimate, estimate.total + 100)
    assert fresh.factor(Script.BYTES) == 1.0
    assert estimate_tokens("1234567890" * 40, calibration=fresh) == 400


def test_an_unexplained_shortfall_goes_to_the_framing_within_its_own_lower_cap(
    fresh: Calibration,
) -> None:
    """Bytes cannot be too low, so a shortfall on a bytes-only request is the template overhead:
    it raises the framing factor, but only as far as MAX_FRAMING_FACTOR, and nothing else."""
    estimate = estimate_wire(body("1234567890" * 40), calibration=fresh)
    result = fresh.observe(estimate, estimate.total * 3)
    assert result.capped
    assert fresh.factor(Script.FRAMING) == MAX_FRAMING_FACTOR
    assert MAX_FRAMING_FACTOR < MAX_FACTOR
    assert all(fresh.factor(s) == 1.0 for s in (Script.LATIN, Script.OTHER, Script.WIDE))


def test_a_factor_is_capped_at_two_so_one_odd_reply_cannot_wedge_every_request(
    fresh: Calibration,
) -> None:
    result = short_by(fresh, LISTED, 10_000)
    assert result.raised and result.capped
    assert fresh.factor(Script.LATIN) == MAX_FACTOR == 2.0
    assert estimate_tokens(LISTED, calibration=fresh) <= len(LISTED.encode())


def test_a_factor_cannot_take_a_class_past_its_bytes(fresh: Calibration) -> None:
    """Russian costs at most two bytes a letter, so however large the shortfall, its factor stops
    where the class reaches its bytes: a token is never more than a byte."""
    short_by(fresh, RUSSIAN, 10_000)
    assert 1.0 < fresh.factor(Script.OTHER) < MAX_FACTOR
    assert estimate_tokens(RUSSIAN, calibration=fresh) <= len(RUSSIAN.encode())


# --- what outlives the process -----------------------------------------------------------------


def test_one_hostile_shortfall_protects_this_process_but_writes_nothing(
    bound: tuple[Calibration, Path],
) -> None:
    cal, path = bound
    result = short_by(cal, RUSSIAN, 200)
    assert result.raised and not result.persisted
    assert cal.factor(Script.OTHER) > 1.0  # this process is protected at once
    assert not path.exists()
    restarted = Calibration()
    restarted.bind(path)
    assert restarted.factor(Script.OTHER) == 1.0  # a restart forgets it: no permanent damage


def test_the_file_changes_only_after_three_consistent_shortfalls(
    bound: tuple[Calibration, Path],
) -> None:
    cal, path = bound
    results = [short_by(cal, LISTED, 30) for _ in range(PERSIST_AFTER)]
    assert [r.persisted for r in results] == [False, False, True]
    stored = json.loads(path.read_text(encoding="utf-8"))["factors"]
    assert 1.0 < stored["latin"] <= cal.factor(Script.LATIN) <= MAX_FACTOR
    assert stored["other"] == 1.0


def test_an_estimate_that_held_in_between_breaks_the_run(bound: tuple[Calibration, Path]) -> None:
    cal, path = bound
    short_by(cal, LISTED, 30)
    short_by(cal, LISTED, 30)
    held = estimate_wire(body(LISTED), calibration=Calibration())  # at the starting weights
    cal.observe(held, held.total - 5)  # fine this time
    short_by(cal, LISTED, 30)
    short_by(cal, LISTED, 30)
    assert not path.exists()  # two, a break, two: never three in a row


def test_what_is_written_is_the_smallest_of_the_three_proposals(
    bound: tuple[Calibration, Path],
) -> None:
    cal, path = bound
    base = Calibration()
    for extra in (20, 60, 40):
        estimate = estimate_wire(body(LISTED), calibration=base)
        cal.observe(estimate, estimate.total + extra)
    stored = json.loads(path.read_text(encoding="utf-8"))["factors"]["latin"]
    assert (
        1.0 < stored < cal.factor(Script.LATIN)
    )  # memory keeps the largest, the file the smallest


def test_the_stored_factor_is_loaded_and_used_by_the_next_run(
    bound: tuple[Calibration, Path],
) -> None:
    cal, path = bound
    for _ in range(PERSIST_AFTER):
        short_by(cal, LISTED, 30)
    later = Calibration()
    later.bind(path)
    assert later.factor(Script.LATIN) > 1.0
    assert later.stored_snapshot()["latin"] == later.factor(Script.LATIN)


def test_the_owner_adopting_a_probe_report_is_written_at_once(
    bound: tuple[Calibration, Path],
) -> None:
    cal, path = bound
    taken = cal.adopt({"other": 1.4, "wide": 9.0, "latin": 0.2, "framing": 3.0, "bytes": 5.0})
    assert taken == {"other": 1.4, "wide": MAX_FACTOR, "latin": 1.0, "framing": MAX_FRAMING_FACTOR}
    stored = json.loads(path.read_text(encoding="utf-8"))["factors"]
    assert stored["other"] == 1.4 and stored["bytes"] == 1.0
    assert cal.adopt({"other": "high", "latin": float("nan")}) == {}


def test_forgetting_the_stored_calibration_deletes_the_file_and_resets(
    bound: tuple[Calibration, Path],
) -> None:
    cal, path = bound
    cal.adopt({"other": 1.5})
    assert path.exists()
    assert cal.forget_stored() is True
    assert not path.exists() and cal.factor(Script.OTHER) == 1.0
    assert cal.forget_stored() is False


# --- a damaged or hostile file (S3) ------------------------------------------------------------


def bind_text(tmp_path: Path, content: bytes) -> tuple[Calibration, Path]:
    path = tmp_path / "token_calibration.json"
    path.write_bytes(content)
    cal = Calibration()
    cal.bind(path)  # must never raise
    return cal, path


@pytest.mark.parametrize(
    "content",
    [
        b"not json",
        b"[]",
        b"\xff\xfe\x00",
        b'{"version":1,"factors":{"other":' + b"9" * 400 + b"}}",  # an integer too big for float()
        b'{"version":1,"factors":{"other":1e999}}',
        b'{"version":1,"factors":{"other":"high"}}',
        b'{"version":1,"factors":{"other":NaN}}',
        b'{"version":1,"factors":{"other":[1]}}',
        b'{"version":1,"factors":{"other":-3}}',
        b'{"version":1,"factors":[]}',
        b"[" * 3000 + b"]" * 3000,  # deep nesting
        b'{"a":' * 900 + b"1" + b"}" * 900,
        b"",
    ],
    ids=lambda c: c[:24].decode("latin-1") + f"..{len(c)}",
)
def test_a_damaged_file_is_the_defaults_and_never_a_crash(tmp_path: Path, content: bytes) -> None:
    cal, _ = bind_text(tmp_path, content)
    assert cal.factor(Script.OTHER) == 1.0
    assert all(cal.factor(s) >= 1.0 for s in Script)


def test_a_huge_integer_value_does_not_raise_overflow(tmp_path: Path) -> None:
    cal, _ = bind_text(tmp_path, b'{"factors":{"latin":' + b"7" * 300 + b',"wide":1.5}}')
    assert cal.factor(Script.LATIN) == 1.0 and cal.factor(Script.WIDE) == 1.5


def test_a_file_over_the_size_cap_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    padding = b" " * (MAX_FILE_BYTES + 10)
    content = b'{"factors":{"other":1.5}}' + padding
    reads: list[int] = []
    real_read = os.read

    def counting_read(descriptor: int, count: int) -> bytes:
        reads.append(count)
        return real_read(descriptor, count)

    monkeypatch.setattr(os, "read", counting_read)
    cal, _ = bind_text(tmp_path, content)
    assert cal.factor(Script.OTHER) == 1.0
    assert all(count <= MAX_FILE_BYTES + 1 for count in reads)  # never read past the cap


def test_a_value_above_the_cap_is_ignored_not_trusted(tmp_path: Path) -> None:
    cal, _ = bind_text(tmp_path, b'{"factors":{"other":2.5,"wide":1.9}}')
    assert cal.factor(Script.OTHER) == 1.0 and cal.factor(Script.WIDE) == 1.9


def test_a_symlink_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "elsewhere.json"
    real.write_text('{"factors":{"other":1.9}}', encoding="utf-8")
    link = tmp_path / "token_calibration.json"
    try:
        link.symlink_to(real)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here")
    cal = Calibration()
    cal.bind(link)
    assert cal.factor(Script.OTHER) == 1.0


def test_a_directory_or_pipe_in_its_place_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "token_calibration.json"
    folder.mkdir()
    cal = Calibration()
    cal.bind(folder)
    assert cal.factor(Script.OTHER) == 1.0
    # getattr, not os.mkfifo: Windows has no mkfifo, and pyright checks this file there too.
    mkfifo = getattr(os, "mkfifo", None)
    if mkfifo is not None:
        pipe = tmp_path / "pipe.json"
        mkfifo(pipe)
        assert not stat.S_ISREG(pipe.lstat().st_mode)
        other = Calibration()
        other.bind(pipe)  # would block forever if it opened the pipe
        assert other.factor(Script.OTHER) == 1.0


def test_nothing_is_written_over_a_non_regular_file(tmp_path: Path) -> None:
    folder = tmp_path / "token_calibration.json"
    folder.mkdir()
    cal = Calibration()
    cal.bind(folder)
    cal.adopt({"other": 1.5})
    assert folder.is_dir()


def test_ignoring_a_file_logs_a_reason_and_counts_never_its_content(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("WARNING", logger="pa.tokens"):
        bind_text(tmp_path, b'{"factors":{"other":"sk-live-hunter2-private"}} junk')
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "reason=" in text
    assert "hunter2" not in text and "sk-live" not in text


def test_a_clean_file_logs_nothing(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("WARNING", logger="pa.tokens"):
        bind_text(tmp_path, b'{"factors":{"other":1.5}}')
    assert not caplog.records


def test_a_stored_value_below_the_default_is_raised_to_it(tmp_path: Path) -> None:
    cal, _ = bind_text(tmp_path, b'{"factors":{"latin":0.1,"wide":2.0}}')
    assert cal.factor(Script.LATIN) == 1.0 and cal.factor(Script.WIDE) == 2.0


# --- the write (N5) ----------------------------------------------------------------------------


def test_the_write_is_fsynced_before_it_is_renamed(
    bound: tuple[Calibration, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    cal, path = bound
    order: list[str] = []
    real_fsync, real_replace = os.fsync, Path.replace

    def fsync(descriptor: int) -> None:
        order.append("fsync")
        real_fsync(descriptor)

    def replace(self: Path, target: Any) -> Any:
        order.append("replace")
        return real_replace(self, target)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(Path, "replace", replace)
    cal.adopt({"other": 1.5})
    assert order == ["fsync", "replace"]
    assert json.loads(path.read_text(encoding="utf-8"))["factors"]["other"] == 1.5


def test_a_failed_write_leaves_no_temporary_file_and_no_exception(
    bound: tuple[Calibration, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cal, path = bound

    def refuse(self: Path, target: Any) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", refuse)
    cal.adopt({"other": 1.5})  # logged, not raised
    assert not path.exists()
    assert list(tmp_path.glob("*.tmp")) == []
    assert cal.factor(Script.OTHER) == 1.5  # this process is still protected


def test_a_failed_fsync_also_cleans_up(
    bound: tuple[Calibration, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cal, _path = bound

    def broken(descriptor: int) -> None:
        raise OSError("io error")

    monkeypatch.setattr(os, "fsync", broken)
    cal.adopt({"other": 1.5})
    assert list(tmp_path.glob("*.tmp")) == []


def test_the_file_is_written_while_the_lock_is_held(
    bound: tuple[Calibration, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    cal, _ = bound
    held: list[bool] = []
    real = tokens._write  # pyright: ignore[reportPrivateUsage] - the function under test

    def watching(path: Path, document: dict[str, Any]) -> None:
        held.append(cal._lock.locked())  # pyright: ignore[reportPrivateUsage] - what is asserted
        real(path, document)

    monkeypatch.setattr(tokens, "_write", watching)
    cal.adopt({"other": 1.5})
    for _ in range(PERSIST_AFTER):
        short_by(cal, LISTED, 30)
    assert len(held) >= 2 and all(held)
