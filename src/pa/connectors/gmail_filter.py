"""Bulk and marketing mail is filtered before John reads it (D3.x; owner requirement, 8 Nov 2026).

The owner's rule: mail from social media apps, shops and the like is useless. Gmail's Promotions
and Social categories were already left out of the query; this module adds the structural gate
for what still gets through (Updates, Primary, a newsletter filed by a rule) and the owner's own
exclude list of senders.

**Structure, never wording.** A message is bulk when a header says so, by presence or by a value
from a closed set. Nothing here reads a subject, a body or a phrase, so it cannot be argued with
by the text of a message and it has no language. Each signal and why it is safe:

* `List-Unsubscribe` or `List-Id` present: RFC 2369 and RFC 2919 list headers. They exist because
  the sender sends the same mail to many people, and mail clients and Gmail itself require
  `List-Unsubscribe` from bulk senders. A person writing to the owner does not set them. (A mailing
  list the owner chose to follow is filtered too: the owner's rule is "bulk is useless".)
* `Precedence: bulk | list | junk`: the de-facto marker of list software and mass mailers
  (RFC 2076). A closed set of three values; any other value, including no header, passes.
* `Auto-Submitted` with a value other than `no`: RFC 3834 says a human-written message is `no`
  or has no such header; `auto-generated` and `auto-replied` mean a machine wrote it.
* `X-Auto-Response-Suppress` with `all`, `oof` or `autoreply`: Exchange's marker on automated
  mail that no auto-reply should answer. Gmail returns every header, so it is visible.

The owner's own mail is never filtered: a message from the mailbox's own address that Gmail
labels SENT (the same test that makes it owner-authored). An inbound message that only writes the
owner's address in From is a spoof, not the owner, and gets no exemption.

A filtered message is not staged and its body is never stored; only a content-free counter per
reason is kept (`FilterCounters`). The gate runs where the adapter stages a fetched message, so a
rebuild, an incremental read and a label re-add all agree.

The exclude list (`SenderExclusions`) holds exact addresses and `@domain` entries, normalised to
lowercase with the domain as punycode, in a file beside the other Gmail state. It is written only
by the owner's typed commands and fails closed: a file that exists but cannot be read stops the
Gmail read (nothing is staged) instead of reading mail the owner excluded.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from pa.core.clock import Clock, to_owner_local
from pa.core.results import ErrorCategory, PaError

__all__ = [
    "NO_BULK_HEADERS",
    "BulkHeaders",
    "BulkReason",
    "FilterCounters",
    "SenderExclusions",
    "classify_bulk",
    "excluded_by",
    "gmail_dir",
    "normalise_sender",
    "sender_key",
    "summary",
]

GMAIL_DIR_NAME = "gmail"
EXCLUDED_SENDERS_FILE = "excluded-senders.json"
FILTER_COUNTS_FILE = "filtered-mail.json"
MAX_FILE_BYTES = 256 * 1024
MAX_EXCLUDED_SENDERS = 2000
KEEP_DAYS = 14
_MAX_ADDRESS = 254


def gmail_dir(data_dir: Path) -> Path:
    return data_dir / GMAIL_DIR_NAME


class BulkReason(StrEnum):
    """Why a message was not read. The values are the counter names and the words of the log."""

    LIST_UNSUBSCRIBE = "list_unsubscribe"
    LIST_ID = "list_id"
    PRECEDENCE = "precedence"
    AUTO_SUBMITTED = "auto_submitted"
    AUTO_RESPONSE_SUPPRESS = "auto_response_suppress"
    EXCLUDED_SENDER = "excluded_sender"


@dataclass(frozen=True, slots=True)
class BulkHeaders:
    """The five headers the gate reads, as the provider sent them (None: header absent). The
    values are sender-written and are only compared against the closed sets below."""

    list_unsubscribe: str | None = None
    list_id: str | None = None
    precedence: str | None = None
    auto_submitted: str | None = None
    auto_response_suppress: str | None = None


NO_BULK_HEADERS = BulkHeaders()

# The header names a metadata-only read asks for (the full format returns every header).
BULK_HEADER_NAMES = (
    "From",
    "List-Unsubscribe",
    "List-Id",
    "Precedence",
    "Auto-Submitted",
    "X-Auto-Response-Suppress",
)
_BULK_PRECEDENCE = frozenset({"bulk", "list", "junk"})
_SUPPRESS_BULK = frozenset({"all", "oof", "autoreply"})


def bulk_headers_from(found: Mapping[str, str]) -> BulkHeaders:
    """Pick the gate's headers out of a lower-cased header map."""
    return BulkHeaders(
        list_unsubscribe=found.get("list-unsubscribe"),
        list_id=found.get("list-id"),
        precedence=found.get("precedence"),
        auto_submitted=found.get("auto-submitted"),
        auto_response_suppress=found.get("x-auto-response-suppress"),
    )


def _token(value: str) -> str:
    """The first token of a header value, lower-cased: `auto-replied; foo=bar` is `auto-replied`."""
    return value.split(";", 1)[0].strip().lower()


def classify_bulk(headers: BulkHeaders) -> BulkReason | None:
    """The first reason this message is bulk, or None. One reason per message, in a fixed order,
    so the counters add up to the number of messages. Presence is "the header exists", so an
    empty `List-Unsubscribe:` counts: a sender that writes the header is a list."""
    if headers.list_unsubscribe is not None:
        return BulkReason.LIST_UNSUBSCRIBE
    if headers.list_id is not None:
        return BulkReason.LIST_ID
    if headers.precedence is not None and _token(headers.precedence) in _BULK_PRECEDENCE:
        return BulkReason.PRECEDENCE
    if headers.auto_submitted is not None and _token(headers.auto_submitted) != "no":
        return BulkReason.AUTO_SUBMITTED
    if headers.auto_response_suppress is not None:
        wanted = {part.strip().lower() for part in headers.auto_response_suppress.split(",")}
        if not wanted.isdisjoint(_SUPPRESS_BULK):
            return BulkReason.AUTO_RESPONSE_SUPPRESS
    return None


# --- addresses ---------------------------------------------------------------------------------


def _clean(text: str) -> str | None:
    """NFKC and lower case, or None when it holds a control, format or whitespace character (a
    handle that could look like another)."""
    folded = unicodedata.normalize("NFKC", text).strip().lower()
    for char in folded:
        if char.isspace() or unicodedata.category(char).startswith("C"):
            return None
    return folded


def _domain(text: str) -> str | None:
    if not text or text.startswith(".") or text.endswith(".") or ".." in text:
        return None
    try:
        ascii_domain = text.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    if not ascii_domain or len(ascii_domain) > 253 or "@" in ascii_domain:
        return None
    return ascii_domain


def normalise_sender(text: str) -> str:
    """`user@domain` or `@domain`, lower case, the domain as punycode. Anything else is
    `invalid_input` (the owner typed it, so the message may say what was wrong)."""
    cleaned = _clean(text)
    if cleaned is None or len(cleaned) > _MAX_ADDRESS or cleaned.count("@") != 1:
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            "give an address (name@example.org) or a domain (@example.org)",
        )
    local, _, domain = cleaned.partition("@")
    ascii_domain = _domain(domain)
    if ascii_domain is None or "." not in ascii_domain:
        raise PaError(ErrorCategory.INVALID_INPUT, "that domain does not look right")
    return f"{local}@{ascii_domain}"


def sender_key(address: str | None) -> str | None:
    """The normalised form of a sender address read from a header, or None when it has none."""
    if address is None:
        return None
    try:
        key = normalise_sender(address)
    except PaError:
        return None
    return None if key.startswith("@") else key


def excluded_by(address: str | None, excluded: Iterable[str]) -> bool:
    """Whether the normalised sender is an excluded address or in an excluded domain. A domain
    entry covers that domain only, not its subdomains."""
    key = sender_key(address)
    if key is None:
        return False
    wanted = excluded if isinstance(excluded, (set, frozenset)) else set(excluded)
    return key in wanted or "@" + key.partition("@")[2] in wanted


# --- the owner's exclude list ------------------------------------------------------------------


def _atomic_write(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8", newline="\n")
    temp.replace(path)


class SenderExclusions:
    """The senders and domains the owner said John AI must never read, kept in
    `<data dir>/gmail/excluded-senders.json`. Re-read when the file's stamp changes, so a command
    typed while `john run` is up takes effect at the next page. Only the owner's commands write it
    (nothing a message says can reach `add`).

    Fail closed: `read()` raises `source_unavailable` for a file that exists but is unreadable,
    malformed or over the cap; the Gmail adapter then reads nothing."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._stamp: tuple[int, int] | None = None
        self._last: frozenset[str] = frozenset()

    @property
    def path(self) -> Path:
        return self.folder / EXCLUDED_SENDERS_FILE

    def read(self) -> frozenset[str]:
        try:
            info = self.path.stat()
        except FileNotFoundError:
            self._stamp, self._last = None, frozenset()
            return self._last
        except OSError:
            raise self._unreadable() from None
        stamp = (info.st_mtime_ns, info.st_size)
        if stamp == self._stamp:
            return self._last
        try:
            with self.path.open("rb") as stream:
                raw = stream.read(MAX_FILE_BYTES + 1)
            if len(raw) > MAX_FILE_BYTES:
                raise ValueError("too large")
            data = json.loads(raw.decode("utf-8"))
            items = data.get("senders") if isinstance(data, dict) else None
            if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
                raise ValueError("malformed")
            found = frozenset(normalise_sender(i) for i in items)
        except (OSError, ValueError, PaError):
            raise self._unreadable() from None
        self._stamp, self._last = stamp, found
        return found

    @staticmethod
    def _unreadable() -> PaError:
        return PaError(
            ErrorCategory.SOURCE_UNAVAILABLE,
            "the excluded-senders file cannot be read; Gmail is not read until it is fixed "
            "(john sources senders)",
        )

    def senders(self) -> tuple[str, ...]:
        return tuple(sorted(self.read()))

    def add(self, text: str) -> tuple[str, bool]:
        """Returns the normalised entry and whether it was new."""
        entry = normalise_sender(text)
        current = self.read()
        if entry in current:
            return entry, False
        if len(current) >= MAX_EXCLUDED_SENDERS:
            raise PaError(ErrorCategory.INVALID_INPUT, "the excluded-senders list is full")
        self._write(current | {entry})
        return entry, True

    def remove(self, text: str) -> tuple[str, bool]:
        entry = normalise_sender(text)
        current = self.read()
        if entry not in current:
            return entry, False
        self._write(current - {entry})
        return entry, True

    def _write(self, entries: frozenset[str]) -> None:
        _atomic_write(self.path, {"senders": sorted(entries)})
        self._stamp = None  # re-read: the stamp is the file's own


# --- content-free counters ---------------------------------------------------------------------


class FilterCounters:
    """How many messages were left out, per reason and per owner-local day, in
    `<data dir>/gmail/filtered-mail.json`. A counter and a reason name only: no ID, sender or
    text. A page that is read again after a failure counts again; the number is "decisions made",
    not a promise about distinct messages. A counter file that cannot be read is empty (it is a
    statement, not a safeguard)."""

    def __init__(self, folder: Path, clock: Clock) -> None:
        self.folder = folder
        self._clock = clock

    @property
    def path(self) -> Path:
        return self.folder / FILTER_COUNTS_FILE

    @staticmethod
    def _day(now: datetime) -> str:
        return to_owner_local(now).date().isoformat()

    def _load(self) -> dict[str, dict[str, int]]:
        try:
            with self.path.open("rb") as stream:
                raw = stream.read(MAX_FILE_BYTES + 1)
            if len(raw) > MAX_FILE_BYTES:
                return {}
            data = json.loads(raw.decode("utf-8"))
        except (OSError, ValueError):
            return {}
        days = data.get("days") if isinstance(data, dict) else None
        if not isinstance(days, dict):
            return {}
        known = {reason.value for reason in BulkReason}
        clean: dict[str, dict[str, int]] = {}
        for day, counts in days.items():
            if isinstance(day, str) and isinstance(counts, dict):
                clean[day] = {
                    k: v
                    for k, v in counts.items()
                    if k in known and isinstance(v, int) and not isinstance(v, bool) and v > 0
                }
        return clean

    def record(self, counts: Mapping[BulkReason, int]) -> None:
        """Add one page's counts. Never raises: a full disk must not stop mail from being read."""
        wanted = {r.value: n for r, n in counts.items() if n > 0}
        if not wanted:
            return
        try:
            days = self._load()
            today = days.setdefault(self._day(self._clock.now()), {})
            for reason, n in wanted.items():
                today[reason] = today.get(reason, 0) + n
            newest = sorted(days)[-KEEP_DAYS:]
            _atomic_write(self.path, {"days": {d: days[d] for d in newest}})
        except OSError:
            return

    def today(self, now: datetime | None = None) -> dict[str, int]:
        return dict(self._load().get(self._day(now or self._clock.now()), {}))

    def total_today(self) -> int:
        return sum(self.today().values())


def summary(folder: Path, clock: Clock, now: datetime | None = None) -> tuple[dict[str, int], int]:
    """(today's counts per reason, number of excluded senders) for the status screens. An
    unreadable exclude list counts as zero here; the adapter is what fails closed."""
    counts = FilterCounters(folder, clock).today(now)
    try:
        senders = len(SenderExclusions(folder).read())
    except PaError:
        senders = 0
    return counts, senders
