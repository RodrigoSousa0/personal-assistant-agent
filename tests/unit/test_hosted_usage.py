"""The hosted usage file and the monthly budget (D1.7a items 18 to 22). Offline, no sleep: every
time comes from an injected clock."""

from __future__ import annotations

import ast
import json
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.agents import hosted_usage
from pa.agents.hosted_usage import (
    LOCK_SUFFIX,
    NANO_PER_CENT,
    USAGE_FILE,
    Reservation,
    UsageStore,
    month_summary,
    price_for,
)
from pa.core.clock import VirtualClock
from pa.core.results import ErrorCategory, PaError
from pa.ops.file_lock import exclusive_file_lock

MODEL = "claude-haiku-5-5"


def clock_at(*args: int) -> VirtualClock:
    return VirtualClock(datetime(*args, tzinfo=UTC))  # pyright: ignore[reportArgumentType] - ints


def store_for(
    folder: Path, clock: VirtualClock, *, budget_cents: int = 10_000, model: str = MODEL
) -> UsageStore:
    return UsageStore(folder, clock, model=model, budget_cents=budget_cents)


def read(folder: Path) -> dict[str, object]:
    return json.loads((folder / USAGE_FILE).read_text(encoding="utf-8"))


def kept(folder: Path) -> list[str]:
    """What is in the folder apart from the lock file, which stays there by design."""
    return sorted(p.name for p in folder.iterdir() if p.name != USAGE_FILE + LOCK_SUFFIX)


def write(folder: Path, **fields: object) -> None:
    document: dict[str, object] = {
        "version": 1,
        "month": "2026-11",
        "calls": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "spend_nano": 0,
        **fields,
    }
    (folder / USAGE_FILE).write_text(json.dumps(document), encoding="utf-8")


def test_module_has_no_float_arithmetic() -> None:
    """Item 18: whole numbers only, anywhere in the module."""
    source = Path(hosted_usage.__file__).read_text(encoding="utf-8")
    assert "float" not in source
    tree = ast.parse(source)
    # A path join is a Div too, so only a Div whose left side is not a name or attribute counts.
    divisions = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.BinOp)
        and isinstance(node.op, ast.Div)
        and not isinstance(node.left, ast.Name | ast.Attribute)
    ]
    literals = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and type(node.value) is float
    ]
    assert divisions == [] and literals == []


def test_price_table_matches_by_longest_prefix_and_unknown_is_dearest() -> None:
    """Item 20: a dated snapshot is a prefix of its family row; an unknown model costs the most."""
    assert price_for("claude-haiku-5-5-20260101") == price_for("claude-haiku-5-5")
    assert price_for("claude-opus-5-5") != price_for("claude-opus-5")
    assert price_for("claude-opus-5-5-20260301") == price_for("claude-opus-5-5")
    dearest = max(
        (price_for(name) for name in ("claude-haiku-5-5", "claude-opus-5-5", "claude-opus-4-1")),
        key=lambda p: p.output_nano + p.input_nano,
    )
    unknown = price_for("claude-unheard-of-9")
    assert unknown.input_nano >= dearest.input_nano
    assert unknown.output_nano >= dearest.output_nano
    assert type(unknown.input_nano) is int and type(unknown.output_nano) is int


def test_reservation_is_written_before_the_call_and_replaced_by_the_reported_usage(
    tmp_path: Path,
) -> None:
    """Item 19: worst case first, then what the provider reported."""
    store = store_for(tmp_path, clock_at(2026, 11, 15, 12))
    price = price_for(MODEL)
    reservation = store.reserve(input_tokens=500, max_output_tokens=1024)
    held = read(tmp_path)
    assert held["calls"] == 1
    assert held["input_tokens"] == 500
    assert held["output_tokens"] == 1024
    assert held["spend_nano"] == 500 * price.input_nano + 1024 * price.output_nano
    store.settle(reservation, input_tokens=321, output_tokens=7)
    settled = read(tmp_path)
    assert settled["calls"] == 1
    assert settled["input_tokens"] == 321
    assert settled["output_tokens"] == 7
    assert settled["spend_nano"] == 321 * price.input_nano + 7 * price.output_nano


def test_release_removes_the_reservation_of_an_error_status(tmp_path: Path) -> None:
    store = store_for(tmp_path, clock_at(2026, 11, 15, 12))
    keep = store.reserve(input_tokens=100, max_output_tokens=10)
    store.settle(keep, input_tokens=100, output_tokens=10)
    failed = store.reserve(input_tokens=900, max_output_tokens=1024)
    store.release(failed)
    after = read(tmp_path)
    assert (after["calls"], after["input_tokens"], after["output_tokens"]) == (1, 100, 10)


def test_a_crash_between_the_two_writes_leaves_the_reservation_for_the_next_process(
    tmp_path: Path,
) -> None:
    """Item 19: nothing settles it, so a second model on the same folder pays for it."""
    clock = clock_at(2026, 11, 15, 12)
    store_for(tmp_path, clock).reserve(input_tokens=600, max_output_tokens=1000)
    summary = month_summary(tmp_path, clock, 10_000)
    assert (summary.calls, summary.input_tokens, summary.output_tokens) == (1, 600, 1000)
    again = store_for(tmp_path, clock).reserve(input_tokens=1, max_output_tokens=1)
    assert read(tmp_path)["calls"] == 2
    del again


def test_a_second_process_sees_the_spend_of_the_first(tmp_path: Path) -> None:
    """Item 20: the file is re-read before every check, never cached."""
    clock = clock_at(2026, 11, 15, 12)
    price = price_for(MODEL)
    first = store_for(tmp_path, clock, budget_cents=1)
    second = store_for(tmp_path, clock, budget_cents=1)
    # 1 cent = 10_000_000 nano; one call that costs 6_000_000 leaves room for no second one.
    out = 6_000_000 // price.output_nano
    first.settle(
        first.reserve(input_tokens=0, max_output_tokens=out), input_tokens=0, output_tokens=out
    )
    with pytest.raises(PaError) as exc:
        second.reserve(input_tokens=0, max_output_tokens=out)
    assert exc.value.category is ErrorCategory.BUDGET_EXHAUSTED


def test_two_processes_writing_at_once_lose_no_call_and_no_spend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`john run`, the `john` terminal and `john probe claude` each have a store on the one file.
    Unlocked, two updates made at the same moment kept one of them, and the settle of the lost
    one then subtracted its reservation from spend it was never added to. Eight writers, each
    with a store of its own: every call is counted and the spend is the sum of what was used."""
    # Eight writers in a tight loop queue for longer than two real processes ever would; the
    # wait is not what this test is about.
    monkeypatch.setattr(hosted_usage, "LOCK_WAIT_S", 60)
    clock = clock_at(2026, 11, 15, 12)
    errors: list[BaseException] = []
    rounds, writers = 12, 8

    def worker() -> None:
        try:
            store = store_for(tmp_path, clock)
            for _ in range(rounds):
                held = store.reserve(input_tokens=1000, max_output_tokens=500)
                store.settle(held, input_tokens=900, output_tokens=100)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(writers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    calls = rounds * writers
    one = store_for(tmp_path, clock).cost_nano(900, 100)
    assert read(tmp_path) == {
        "version": 1,
        "month": "2026-11",
        "calls": calls,
        "input_tokens": 900 * calls,
        "output_tokens": 100 * calls,
        "spend_nano": one * calls,
    }


def test_a_usage_file_another_writer_holds_refuses_the_call_instead_of_guessing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hosted_usage, "LOCK_WAIT_S", 0)
    store = store_for(tmp_path, clock_at(2026, 11, 15, 12))
    with (
        exclusive_file_lock(tmp_path / (USAGE_FILE + LOCK_SUFFIX), timeout_s=1),
        pytest.raises(PaError) as refused,
    ):
        store.reserve(input_tokens=1, max_output_tokens=1)
    assert refused.value.category is ErrorCategory.BUDGET_EXHAUSTED
    assert not (tmp_path / USAGE_FILE).exists()  # nothing was recorded, so nothing is sent


def test_budget_boundary_is_exact_to_one_nano_dollar(tmp_path: Path) -> None:
    """Item 20: month spend plus the worst case greater than the budget refuses; equal passes."""
    clock = clock_at(2026, 11, 15, 12)
    price = price_for(MODEL)
    worst = 100 * price.input_nano + 50 * price.output_nano
    budget_nano = 3 * NANO_PER_CENT
    write(tmp_path, spend_nano=budget_nano - worst, calls=1)
    store_for(tmp_path, clock, budget_cents=3).reserve(input_tokens=100, max_output_tokens=50)
    write(tmp_path, spend_nano=budget_nano - worst + 1, calls=1)
    with pytest.raises(PaError) as exc:
        store_for(tmp_path, clock, budget_cents=3).reserve(input_tokens=100, max_output_tokens=50)
    assert exc.value.category is ErrorCategory.BUDGET_EXHAUSTED
    assert read(tmp_path)["spend_nano"] == budget_nano - worst + 1  # a refusal writes nothing


def test_a_reply_of_a_trillion_tokens_closes_the_budget(tmp_path: Path) -> None:
    clock = clock_at(2026, 11, 15, 12)
    store = store_for(tmp_path, clock)
    reservation = store.reserve(input_tokens=10, max_output_tokens=10)
    store.settle(reservation, input_tokens=10**12, output_tokens=10**12)
    assert read(tmp_path)["input_tokens"] == 10**12
    with pytest.raises(PaError) as exc:
        store.reserve(input_tokens=1, max_output_tokens=1)
    assert exc.value.category is ErrorCategory.BUDGET_EXHAUSTED


@pytest.mark.parametrize(
    ("now", "kept"),
    [
        ((2026, 1, 31, 23, 59, 59), True),
        ((2026, 2, 1, 0, 0, 0), False),
        ((2026, 10, 31, 23, 30, 0), True),  # November in Brussels, still October in UTC
    ],
)
def test_the_month_turns_at_midnight_utc(tmp_path: Path, now: tuple[int, ...], kept: bool) -> None:
    """Item 21: the count resets at 1 February 00:00:00 UTC, not at Brussels midnight."""
    month = {1: "2026-01", 2: "2026-01", 10: "2026-10"}[now[1]]
    write(tmp_path, month=month, calls=4, input_tokens=40, output_tokens=8, spend_nano=99)
    store_for(tmp_path, clock_at(*now)).reserve(input_tokens=1, max_output_tokens=1)
    document = read(tmp_path)
    assert document["calls"] == (5 if kept else 1)
    assert document["month"] == f"2026-{now[1]:02d}"


def test_a_file_from_a_later_month_is_kept_not_reset(tmp_path: Path) -> None:
    """Item 21: a clock that went backwards must not erase a month's spend."""
    write(tmp_path, month="2026-12", calls=9, input_tokens=90, spend_nano=5)
    store_for(tmp_path, clock_at(2026, 11, 15, 12)).reserve(input_tokens=1, max_output_tokens=1)
    document = read(tmp_path)
    assert document["month"] == "2026-12"
    assert document["calls"] == 10


def damage_not_json(folder: Path) -> None:
    (folder / USAGE_FILE).write_text("{not json", encoding="utf-8")


def damage_duplicate_key(folder: Path) -> None:
    (folder / USAGE_FILE).write_text(
        '{"version":1,"month":"2026-11","calls":1,"calls":2,"input_tokens":0,'
        '"output_tokens":0,"spend_nano":0}',
        encoding="utf-8",
    )


def damage_negative(folder: Path) -> None:
    write(folder, calls=-1)


def damage_fractional(folder: Path) -> None:
    write(folder, input_tokens=1.5)


def damage_bool(folder: Path) -> None:
    write(folder, output_tokens=True)


def damage_oversized(folder: Path) -> None:
    write(folder, month="2026-11" + " " * 10_000)


def damage_directory(folder: Path) -> None:
    (folder / USAGE_FILE).mkdir()


@pytest.mark.parametrize(
    "damage",
    [
        damage_not_json,
        damage_duplicate_key,
        damage_negative,
        damage_fractional,
        damage_bool,
        damage_oversized,
        damage_directory,
    ],
)
def test_a_damaged_file_fails_closed_and_is_left_in_place(
    tmp_path: Path, damage: Callable[[Path], None]
) -> None:
    """Item 22 (amended): nothing resets the count silently and nothing is moved aside. Deleting
    the file is the explicit reset."""
    damage(tmp_path)
    path = tmp_path / USAGE_FILE
    before = None if path.is_dir() else path.read_bytes()
    clock = clock_at(2026, 11, 15, 12)
    for _ in range(2):
        with pytest.raises(PaError) as exc:
            store_for(tmp_path, clock).reserve(input_tokens=5, max_output_tokens=5)
        assert exc.value.category is ErrorCategory.BUDGET_EXHAUSTED
        assert USAGE_FILE in str(exc.value)  # the message names the file
    assert kept(tmp_path) == [USAGE_FILE]
    assert path.is_dir() if before is None else path.read_bytes() == before
    summary = month_summary(tmp_path, clock, 10_000)
    assert summary.damaged is True and summary.calls == 0
    assert kept(tmp_path) == [USAGE_FILE]  # the summary wrote nothing
    # Settling or releasing a held reservation cannot repair it either.
    if before is not None:
        stale = Reservation("2026-11", 1, 1, 1)
        store_for(tmp_path, clock).release(stale)
        assert path.read_bytes() == before


def test_deleting_a_damaged_file_is_the_reset(tmp_path: Path) -> None:
    damage_not_json(tmp_path)
    clock = clock_at(2026, 11, 15, 12)
    with pytest.raises(PaError):
        store_for(tmp_path, clock).reserve(input_tokens=1, max_output_tokens=1)
    (tmp_path / USAGE_FILE).unlink()
    assert month_summary(tmp_path, clock, 10_000).damaged is False
    store_for(tmp_path, clock).reserve(input_tokens=1, max_output_tokens=1)
    assert read(tmp_path)["calls"] == 1


def test_a_folder_that_cannot_be_written_refuses_every_call(tmp_path: Path) -> None:
    """Item 22 and 18: the write fails, the call is refused, nothing was sent."""
    blocked = tmp_path / "not-a-folder"
    blocked.write_text("a file where the data folder should be", encoding="utf-8")
    store = store_for(blocked, clock_at(2026, 11, 15, 12))
    for _ in range(2):
        with pytest.raises(PaError) as exc:
            store.reserve(input_tokens=1, max_output_tokens=1)
        assert exc.value.category is ErrorCategory.BUDGET_EXHAUSTED


def test_a_failed_write_leaves_the_old_file_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 18: atomic write. The temporary file replaces the old one only when complete."""
    clock = clock_at(2026, 11, 15, 12)
    store = store_for(tmp_path, clock)
    store.settle(
        store.reserve(input_tokens=7, max_output_tokens=7), input_tokens=7, output_tokens=7
    )
    before = (tmp_path / USAGE_FILE).read_bytes()

    def broken_replace(self: Path, target: object) -> Path:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", broken_replace)
    with pytest.raises(PaError) as exc:
        store.reserve(input_tokens=1, max_output_tokens=1)
    assert exc.value.category is ErrorCategory.BUDGET_EXHAUSTED
    monkeypatch.undo()
    assert (tmp_path / USAGE_FILE).read_bytes() == before
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


def test_the_summary_reports_the_month_rounds_cents_up_and_writes_nothing(tmp_path: Path) -> None:
    """Item 22: the one read-only function."""
    clock = clock_at(2026, 11, 15, 12)
    price = price_for(MODEL)
    store = store_for(tmp_path, clock)
    store.settle(
        store.reserve(input_tokens=300, max_output_tokens=200), input_tokens=300, output_tokens=200
    )
    before = sorted((p.name, p.stat().st_mtime_ns) for p in tmp_path.iterdir())
    summary = month_summary(tmp_path, clock, 10_000)
    assert sorted((p.name, p.stat().st_mtime_ns) for p in tmp_path.iterdir()) == before
    nano = 300 * price.input_nano + 200 * price.output_nano
    assert summary.month == "2026-11"
    assert (summary.calls, summary.input_tokens, summary.output_tokens) == (1, 300, 200)
    assert summary.estimated_cents == -(-nano // NANO_PER_CENT)
    assert summary.spend_nano == nano  # exact, so a status line can show less than a cent
    assert 0 < summary.spend_nano < NANO_PER_CENT and summary.estimated_cents == 1
    assert summary.budget_cents == 10_000
    assert summary.damaged is False
    empty = month_summary(tmp_path / "missing", clock, 5)
    assert (empty.calls, empty.estimated_cents, empty.budget_cents) == (0, 0, 5)


def test_a_settle_after_the_month_turned_does_not_touch_the_new_month(tmp_path: Path) -> None:
    clock = clock_at(2026, 11, 30, 23, 59, 59)
    store = store_for(tmp_path, clock)
    reservation = store.reserve(input_tokens=10, max_output_tokens=10)
    clock.advance(timedelta(seconds=2))
    store.settle(reservation, input_tokens=1, output_tokens=1)
    fresh = store_for(tmp_path, clock).reserve(input_tokens=2, max_output_tokens=2)
    assert read(tmp_path)["calls"] == 1
    del fresh


# --- review round, 16 November -----------------------------------------------------------------


def _installed_base_prices() -> dict[str, tuple[int, int]]:
    """Input and output nano-dollars per token, base tier, from the installed price data."""
    genai_prices = pytest.importorskip("genai_prices")
    snapshot = genai_prices.data_snapshot.get_snapshot()
    provider = next(p for p in snapshot.providers if p.id == "anthropic")

    def base(value: Any) -> int:
        amount = getattr(value, "base", value)  # a tiered price carries its base tier
        return int(amount * 1000)

    found: dict[str, tuple[int, int]] = {}
    for model in provider.models:
        prices = model.prices
        if isinstance(prices, list):  # conditional prices: the first row is the standing one
            prices = prices[0].prices
        found[model.id] = (base(prices.input_mtok), base(prices.output_mtok))
    return found


def test_every_price_row_is_the_base_tier_of_the_installed_price_data() -> None:
    """The first table charged Haiku 5.5 at the tier for prompts over 100,000 tokens, five times
    the price of a request this project can send, and Opus 4.6 to 4.8 at three times theirs.
    Each row is checked against a source that is not this file."""
    installed = _installed_base_prices()
    rows = {p.prefix: (p.input_nano, p.output_nano) for p in hosted_usage._PRICES}  # pyright: ignore[reportPrivateUsage] - the table under test
    assert rows, "the price table is empty"
    for prefix, row in rows.items():
        assert prefix in installed, f"{prefix} is not a model ID in the installed price data"
        assert row == installed[prefix], prefix


def test_the_default_model_costs_what_the_decision_record_says() -> None:
    """AD-34 section 3: about 12 dollars for 10,000 calls of 4,000 input and 1,500 output tokens."""
    price = price_for("claude-haiku-5-5")
    month_nano = 10_000 * (4_000 * price.input_nano + 1_500 * price.output_nano)
    assert month_nano == 11_500_000_000  # 11.50 dollars


def test_a_model_family_without_a_row_is_charged_as_the_dearest() -> None:
    dearest = price_for("not-a-known-model")
    assert price_for("claude-haiku-5") == dearest  # there is no such model: no cheap guess
    assert price_for("claude-fable-5-2") == dearest
    assert dearest.input_nano == max(p.input_nano for p in hosted_usage._PRICES)  # pyright: ignore[reportPrivateUsage] - the table under test


def test_the_summary_says_damaged_when_the_file_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Calls are refused when the folder cannot be read, so the status must not show a clean
    month of zero spend."""
    (tmp_path / USAGE_FILE).write_text("{}", encoding="utf-8")
    real = Path.lstat

    def refuse(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.name == USAGE_FILE:
            raise PermissionError("no access")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", refuse)
    summary = month_summary(tmp_path, clock_at(2026, 11, 15, 12), 10_000)
    assert summary.damaged is True
    assert (summary.calls, summary.estimated_cents) == (0, 0)


def _summary_loop(folder: str, stop: Any, out: Any) -> None:
    clock = clock_at(2026, 11, 15, 12)
    damaged = 0
    while not stop.is_set():
        damaged += month_summary(Path(folder), clock, 10_000).damaged
    out.put(damaged)


def test_a_status_reader_in_another_process_never_makes_a_reserve_or_settle_fail(
    tmp_path: Path,
) -> None:
    """Audit2-19a: on Windows a replace onto a file another handle has open fails, which refused
    reserves and left worst cases standing. One process reserves and settles in a loop while
    another reads `month_summary` in a loop: nothing refused, nothing damaged, exact spend."""
    import multiprocessing as mp

    context = mp.get_context("spawn")
    stop, out = context.Event(), context.Queue()
    reader = context.Process(target=_summary_loop, args=(str(tmp_path), stop, out))
    reader.start()
    try:
        clock = clock_at(2026, 11, 15, 12)
        store = store_for(tmp_path, clock, budget_cents=10_000)
        rounds = 150
        for _ in range(rounds):
            held = store.reserve(input_tokens=1000, max_output_tokens=500)  # never refused
            store.settle(held, input_tokens=900, output_tokens=100)
    finally:
        stop.set()
        damaged = out.get(timeout=30)
        reader.join(30)
    assert damaged == 0
    assert read(tmp_path)["spend_nano"] == rounds * store.cost_nano(900, 100)


def test_a_replace_the_system_refuses_for_an_instant_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hosted_usage, "REPLACE_PAUSE_MS", 0)
    real, refusals = Path.replace, [2]

    def flaky(self: Path, target: Any) -> Any:
        if refusals[0]:
            refusals[0] -= 1
            raise PermissionError("held by a scanner")
        return real(self, target)

    monkeypatch.setattr(Path, "replace", flaky)
    store_for(tmp_path, clock_at(2026, 11, 15, 12)).reserve(input_tokens=1, max_output_tokens=1)
    assert read(tmp_path)["calls"] == 1 and refusals == [0]
