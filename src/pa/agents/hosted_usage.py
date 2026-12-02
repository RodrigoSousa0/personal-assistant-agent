"""The hosted model's usage file and monthly budget (AD-34 section 4.6).

`hosted-usage.json` under the data folder holds the UTC month's calls, tokens and estimated spend.
Before each call the worst case of that call is written to it (a reservation); the reply's
reported usage replaces the reservation; an error status releases it; a crash or a reply without
usable usage leaves it, because a call that may have been billed must count. The file is re-read
before every check, so a second process sees the first one's spend.

Everything is whole numbers: prices are nano-dollars per token and the budget is US cents. The
estimate can drift from the invoice; the Console spend limit is the one that holds. Every update
and the summary read take a lock on a file beside it, so two processes never lose an update, and
on Windows a reader never holds the file open while a writer replaces it.

No request content, key or reply text is read or stored here, only counts.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC
from pathlib import Path

from pa.agents.request_guard import strict_json_loads
from pa.core.clock import Clock
from pa.core.results import ErrorCategory, PaError
from pa.ops.file_lock import LockBusy, exclusive_file_lock

logger = logging.getLogger("pa.hosted")

USAGE_FILE = "hosted-usage.json"
MAX_USAGE_BYTES = 4096
LOCK_SUFFIX = ".lock"
LOCK_WAIT_S = 2  # seconds; one update takes milliseconds, and after this the call is refused
SUMMARY_LOCK_WAIT_S = 1  # a status read waits less: busy is not damage, it just reads on
REPLACE_TRIES = 5  # Windows refuses a replace while an indexer or scanner has the file open
REPLACE_PAUSE_MS = 50
NANO_PER_CENT = 10_000_000  # one US cent in nano-dollars
_VERSION = 1
_MAX_COUNT = 10**18  # far past any real month; keeps a hand-edited file from becoming a bignum
_FIELDS = frozenset({"version", "month", "calls", "input_tokens", "output_tokens", "spend_nano"})

PRICES_AS_OF = "2026-11-15"


@dataclass(frozen=True, slots=True)
class Price:
    """Nano-dollars per token. Cache reads and writes are charged at the input price: a
    deliberate overestimate, since this slice sends no cache markers."""

    prefix: str
    input_nano: int
    output_nano: int


# Dollars per million tokens times 1,000: the base tier of the price data installed with the
# model library (`genai-prices`) on PRICES_AS_OF. The base tier is the right one because a request
# here is capped at 6,144 input tokens, and the dearer tiers start at 100,000 tokens or more.
# Matched by the longest prefix, so a dated snapshot takes its family's row. A test compares
# every row with the installed data.
_PRICES = (
    Price("claude-haiku-5-5", 100, 500),
    Price("claude-sonnet-5-5", 2_000, 10_000),
    Price("claude-sonnet-5", 2_000, 10_000),
    Price("claude-opus-5-5", 4_000, 20_000),
    Price("claude-opus-5", 5_000, 25_000),
    Price("claude-opus-4-8", 5_000, 25_000),
    Price("claude-opus-4-7", 5_000, 25_000),
    Price("claude-opus-4-6", 5_000, 25_000),
    Price("claude-opus-4-5", 5_000, 25_000),
    Price("claude-opus-4-1", 15_000, 75_000),
    Price("claude-opus-4-0", 15_000, 75_000),
    Price("claude-haiku-4-5", 1_000, 5_000),
    Price("claude-sonnet-4-6", 3_000, 15_000),
    Price("claude-sonnet-4-5", 3_000, 15_000),
    Price("claude-sonnet-4-0", 3_000, 15_000),
)
# A model this table does not know is charged as the dearest one, so a new model never makes the
# estimate smaller than the truth.
_DEAREST = Price("", max(p.input_nano for p in _PRICES), max(p.output_nano for p in _PRICES))


def price_for(model: str) -> Price:
    matches = [p for p in _PRICES if model.startswith(p.prefix)]
    if not matches:
        return _DEAREST
    return max(matches, key=lambda p: len(p.prefix))


@dataclass(frozen=True, slots=True)
class _State:
    month: str
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    spend_nano: int = 0


@dataclass(frozen=True, slots=True)
class Reservation:
    """What one call has put on the file, so the same amount can be replaced or released."""

    month: str
    input_tokens: int
    output_tokens: int
    spend_nano: int


@dataclass(frozen=True, slots=True)
class MonthSummary:
    month: str
    calls: int
    input_tokens: int
    output_tokens: int
    estimated_cents: int
    budget_cents: int
    damaged: bool
    # The same estimate before rounding up to a cent: a month of a few calls on a cheap model is
    # less than one cent, and a status line that said `$0.01` or `$0.00` would mislead. Last and
    # defaulted, so a summary built from whole cents alone is still valid.
    spend_nano: int = 0


def _month_of(clock: Clock) -> str:
    now = clock.now().astimezone(UTC)
    return f"{now.year:04d}-{now.month:02d}"


def _valid_month(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 7
        and value[4] == "-"
        and value[:4].isascii()
        and value[:4].isdigit()
        and value[5:].isascii()
        and value[5:].isdigit()
        and 1 <= int(value[5:]) <= 12
    )


def _count(value: object) -> int | None:
    if type(value) is int and 0 <= value <= _MAX_COUNT:
        return value
    return None


_DAMAGED_MESSAGE = (
    f"{USAGE_FILE} is damaged: fix or delete it to count from zero; calls are refused"
)


class _Damaged(Exception):
    """The file exists but is not a usable usage file."""


def _parse(path: Path) -> _State | None:
    """The state the file holds, `None` when there is no file, `_Damaged` when it is unusable.

    An `OSError` other than a missing file means the folder itself is unusable and surfaces as a
    budget refusal: a call whose cost cannot be recorded is not sent."""
    try:
        status = path.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "hosted usage file is unreadable") from None
    if not path.is_file() or path.is_symlink() or status.st_size > MAX_USAGE_BYTES:
        raise _Damaged
    try:
        document = strict_json_loads(path.read_bytes().decode("utf-8"))
    except (ValueError, UnicodeError, RecursionError):
        raise _Damaged from None
    except OSError:
        raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "hosted usage file is unreadable") from None
    if not isinstance(document, dict) or set(document) != _FIELDS:
        raise _Damaged
    counts = [
        _count(document[name]) for name in ("calls", "input_tokens", "output_tokens", "spend_nano")
    ]
    if (
        document["version"] != _VERSION
        or type(document["version"]) is not int
        or not _valid_month(document["month"])
        or any(c is None for c in counts)
    ):
        raise _Damaged
    calls, tokens_in, tokens_out, spend = (c for c in counts if c is not None)
    return _State(document["month"], calls, tokens_in, tokens_out, spend)


class UsageStore:
    """Reads and writes the usage file for one hosted model. Synchronous on purpose: the check
    and the reservation must follow each other with no `await` between them."""

    def __init__(self, data_dir: Path, clock: Clock, *, model: str, budget_cents: int) -> None:
        self._dir = data_dir
        self._path = data_dir / USAGE_FILE
        self._clock = clock
        self._price = price_for(model)
        self._budget_nano = budget_cents * NANO_PER_CENT

    def _load(self) -> _State:
        """The current month's state, fresh from disk.

        A damaged file fails closed: it is left exactly where it is and every call is refused,
        because resetting the count would let a corrupted file reopen the budget. A missing file
        is a fresh start, which is also how the owner resets the count on purpose."""
        try:
            state = _parse(self._path)
        except _Damaged:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, _DAMAGED_MESSAGE) from None
        month = _month_of(self._clock)
        if state is None:
            return _State(month)
        if state.month < month:
            return _State(month)  # a new month starts at zero; a later one in the file is kept
        return state

    def _write(self, state: _State) -> None:
        document = (
            json.dumps(
                {
                    "version": _VERSION,
                    "month": state.month,
                    "calls": state.calls,
                    "input_tokens": state.input_tokens,
                    "output_tokens": state.output_tokens,
                    "spend_nano": state.spend_nano,
                },
                sort_keys=True,
            )
            + "\n"
        )
        name: str | None = None
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", newline="\n", dir=self._dir, delete=False, suffix=".tmp"
            ) as handle:
                name = handle.name
                handle.write(document)
                handle.flush()
                os.fsync(handle.fileno())
            for attempt in range(REPLACE_TRIES):
                try:
                    Path(name).replace(self._path)
                    break
                except PermissionError:
                    if attempt == REPLACE_TRIES - 1:
                        raise
                    time.sleep(REPLACE_PAUSE_MS / 1000)
            name = None
        except OSError:
            raise PaError(
                ErrorCategory.BUDGET_EXHAUSTED, "hosted usage could not be recorded"
            ) from None
        finally:
            if name is not None:
                Path(name).unlink(missing_ok=True)

    @contextmanager
    def _one_writer(self) -> Iterator[None]:
        """Read, change and write as one step among every process that uses the file.

        `john run`, the `john` terminal and `john probe claude` each have a store on the same
        file. Unlocked, two updates made at the same moment kept one, and the reservation of
        the other was later subtracted from spend it was never added to: the month read low
        by a whole worst case. A lock that cannot be had in time refuses, like a write that
        fails: an unrecorded call is not sent."""
        try:
            held = exclusive_file_lock(
                self._path.with_name(self._path.name + LOCK_SUFFIX), timeout_s=LOCK_WAIT_S
            )
            held.__enter__()
        except LockBusy:
            raise PaError(
                ErrorCategory.BUDGET_EXHAUSTED, "hosted usage could not be recorded"
            ) from None
        try:
            yield
        finally:
            held.__exit__(None, None, None)

    def cost_nano(self, input_tokens: int, output_tokens: int) -> int:
        return input_tokens * self._price.input_nano + output_tokens * self._price.output_nano

    def reserve(self, *, input_tokens: int, max_output_tokens: int) -> Reservation:
        """Write the worst case of one call to the file, or refuse it.

        Month spend plus the worst case above the budget is `BUDGET_EXHAUSTED`; equal is allowed.
        A refusal writes nothing. A failed write refuses too: an unrecorded call is not sent."""
        worst = self.cost_nano(input_tokens, max_output_tokens)
        with self._one_writer():
            state = self._load()
            if state.spend_nano + worst > self._budget_nano:
                raise PaError(
                    ErrorCategory.BUDGET_EXHAUSTED, "hosted monthly budget would be passed"
                )
            self._write(
                _State(
                    state.month,
                    state.calls + 1,
                    state.input_tokens + input_tokens,
                    state.output_tokens + max_output_tokens,
                    state.spend_nano + worst,
                )
            )
        return Reservation(state.month, input_tokens, max_output_tokens, worst)

    def settle(self, reservation: Reservation, *, input_tokens: int, output_tokens: int) -> None:
        """Replace a reservation by the usage the provider reported. Never raises: the reply is
        already paid for, and the reservation, larger or equal in practice, stays if this fails."""
        try:
            self._replace(reservation, input_tokens, output_tokens, calls=0)
        except PaError:
            logger.warning("hosted usage could not be settled; the reservation stands")

    def release(self, reservation: Reservation) -> None:
        """Take a reservation back after an error status: the provider did no work for it."""
        try:
            self._replace(reservation, 0, 0, calls=-1)
        except PaError:
            logger.warning("hosted usage could not be released; the reservation stands")

    def _replace(
        self, reservation: Reservation, input_tokens: int, output_tokens: int, *, calls: int
    ) -> None:
        actual = self.cost_nano(input_tokens, output_tokens)
        with self._one_writer():
            state = self._load()
            if state.month != reservation.month:
                return  # the month turned meanwhile: the new month does not inherit this call
            self._write(
                _State(
                    state.month,
                    max(0, state.calls + calls),
                    max(0, state.input_tokens - reservation.input_tokens + input_tokens),
                    max(0, state.output_tokens - reservation.output_tokens + output_tokens),
                    max(0, state.spend_nano - reservation.spend_nano + actual),
                )
            )


def month_summary(data_dir: Path, clock: Clock, budget_cents: int) -> MonthSummary:
    """This month's calls, tokens and estimated cents (rounded up), and whether the file is
    damaged: unusable or unreadable, so every call is refused. Read-only: nothing is moved,
    repaired or written."""
    month = _month_of(clock)
    damaged = False
    path = data_dir / USAGE_FILE
    try:
        if not path.exists():
            state = _parse(path)
        else:
            try:  # a read while a writer replaces the file makes the replace fail on Windows
                with exclusive_file_lock(
                    path.with_name(path.name + LOCK_SUFFIX), timeout_s=SUMMARY_LOCK_WAIT_S
                ):
                    state = _parse(path)
            except LockBusy:  # a writer is busy or the folder is read-only: not damage
                state = _parse(path)
    except (_Damaged, PaError):
        # Unreadable counts as damaged too: calls are refused in both cases, and a summary
        # that showed a clean month of zero spend would hide why.
        state = None
        damaged = True
    if state is None or state.month < month:
        state = _State(month)
    return MonthSummary(
        month=state.month,
        calls=state.calls,
        input_tokens=state.input_tokens,
        output_tokens=state.output_tokens,
        estimated_cents=-(-state.spend_nano // NANO_PER_CENT),
        spend_nano=state.spend_nano,
        budget_cents=budget_cents,
        damaged=damaged,
    )
