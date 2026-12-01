"""One-use confirmation codes for chat-channel site changes (D5.7, owner rule of 28 October).

A chat request never registers or removes a site. It becomes a *proposal* held here under a short
code; the change happens only when the owner sends that code back from the same chat. The book is
a pure in-memory service: no I/O, an injected clock, an injected code source.

Properties, each covered by a test:

* a code is bound to (owner, channel, chat). The owner comes from the transport, never from text,
  and a code presented from another chat, channel or owner does not confirm and is not consumed
  (the right chat can still use it) but counts as a wrong attempt;
* a code is valid for 10 minutes and for one redemption; a reused or expired code confirms nothing;
* five wrong attempts for one owner inside the window void every pending code of that owner and
  lock redemption until the window has passed, so a code cannot be guessed (31^8 values anyway);
* codes are held as hashes and compared in constant time; the book holds the exact proposal, so
  what runs on confirmation is what was shown, not what the confirming message says;
* a newer proposal for the same subject replaces the older one (from any interface, keeping the
  item's ID), and each interface holds at most five;
* every pending proposal is also an *item* with an opaque ID, bound to (owner, digest) and not to
  a channel (AD-38 R5.3): `take` decides it from any interface that can show it, once, under the
  book's lock, and the button or typed code of the issuing channel (`redeem`) stops working.

A restart forgets pending codes. That is deliberate: an unconfirmed proposal is not state worth
keeping, and the owner just asks again.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from pa.core.clock import Clock
from pa.core.models import OwnerInterface
from pa.core.results import ErrorCategory, PaError

CODE_TTL = timedelta(minutes=10)
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # pragma: allowlist secret  # no 0/O, 1/I/L
CODE_LENGTH = 8
MAX_PENDING_PER_INTERFACE = 5  # per (owner, interface that asked); it was per chat
MAX_PENDING_PER_CHAT = MAX_PENDING_PER_INTERFACE  # the old name, kept for its tests
MAX_WRONG_ATTEMPTS = 5
MAX_TOMBSTONES = 1_000
ITEM_PREFIX = "cnf_"

_INVALID = "That code is not valid. Ask for a new one."
_EXPIRED = "That code has expired. Ask for a new one."
_LOCKED = "Too many wrong codes. Wait a few minutes, then ask for a new one."
_CHANGED = "That proposal changed. Ask again."


@dataclass(frozen=True, slots=True)
class Binding:
    """Where a proposal was made. All three come from the trusted transport."""

    owner_id: str
    channel: str
    chat_ref: str


@dataclass(frozen=True, slots=True)
class Issued:
    code: str = field(repr=False)  # display form, XXXX-XXXX; a secret, never in a repr or a log
    expires_at: datetime
    item_id: str = ""  # the opaque `cnf_` ID of the item; never derived from the code or digest


@dataclass(frozen=True, slots=True)
class Redeemed[T]:
    payload: T = field(repr=False)  # the held change may hold the owner's text
    digest: str
    subject: str


@dataclass(frozen=True, slots=True)
class HeldItem[T]:
    """A live item as a lister sees it: never a code or its hash. `binding` is where the issuing
    channel showed it, `asked_in` the interface that asked."""

    item_id: str
    payload: T = field(repr=False)
    digest: str
    subject: str
    asked_in: OwnerInterface
    binding: Binding
    expires_at: datetime
    turn_id: str


@dataclass(frozen=True, slots=True)
class Decided:
    """The tombstone of a decided item: who decided it (an interface name) and the answer
    (`yes` or `no`), never text. Kept for the item's remaining life plus one TTL."""

    decider: str
    answer: str
    decided_at: datetime


@dataclass(slots=True)
class _Entry[T]:
    binding: Binding
    code_hash: bytes = field(repr=False)
    payload: T = field(repr=False)
    digest: str
    subject: str
    expires_at: datetime
    item_id: str
    asked_in: OwnerInterface
    turn_id: str = ""
    shown: bool = True  # False while the notice that carries the code is still in flight


def new_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def normalise_code(text: str) -> str | None:
    """The canonical form of a typed code (case, spaces and hyphens ignored), or None when it
    cannot be a code at all."""
    cleaned = "".join(ch for ch in text.upper() if ch not in " -")
    if len(cleaned) != CODE_LENGTH or any(ch not in CODE_ALPHABET for ch in cleaned):
        return None
    return cleaned


def _hash(code: str) -> bytes:
    return hashlib.sha256(code.encode("ascii")).digest()


def display(code: str) -> str:
    return f"{code[:4]}-{code[4:]}"


class ConfirmationBook[T]:
    """Every public method holds one lock and does no I/O under it: the Telegram poller thread, the
    supervisor's worker threads and (H1b-C) the app server's worker threads all reach one book."""

    def __init__(
        self,
        clock: Clock,
        *,
        ttl: timedelta = CODE_TTL,
        code_source: Callable[[], str] = new_code,
    ) -> None:
        self._clock = clock
        self._ttl = ttl
        self._code_source = code_source
        self._entries: list[_Entry[T]] = []
        self._wrong: dict[str, list[datetime]] = {}
        self._decided: OrderedDict[tuple[str, str], tuple[Decided, datetime]] = OrderedDict()
        self._lock = threading.Lock()

    # --- issuing ---

    def issue(
        self,
        binding: Binding,
        payload: T,
        *,
        digest: str,
        subject: str,
        asked_in: OwnerInterface = OwnerInterface.TELEGRAM,
        turn_id: str = "",
        shown: bool = True,
    ) -> Issued:
        """Hold `payload` under a fresh code. A pending item of the same owner and `subject` (for
        example "add:docs.example.org"), from any interface, is replaced: the newer proposal keeps
        the item's ID with its own digest, code and expiry, and the older code stops working.

        `shown=False` keeps the item out of `held` and `take` until `mark_shown`: a notice that is
        still in flight, or that fails, must never be listed or decided from another interface."""
        with self._lock:
            return self._issue(binding, payload, digest, subject, asked_in, turn_id, shown)

    def _issue(
        self,
        binding: Binding,
        payload: T,
        digest: str,
        subject: str,
        asked_in: OwnerInterface,
        turn_id: str,
        shown: bool,
    ) -> Issued:
        now = self._clock.now()
        self._sweep(now)
        item_id = ""
        kept: list[_Entry[T]] = []
        for e in self._entries:
            if e.binding.owner_id == binding.owner_id and e.subject == subject:
                item_id = e.item_id
            else:
                kept.append(e)
        self._entries = kept
        mine = [
            e
            for e in self._entries
            if e.binding.owner_id == binding.owner_id and e.asked_in is asked_in
        ]
        while len(mine) >= MAX_PENDING_PER_INTERFACE:
            oldest = mine.pop(0)
            self._entries.remove(oldest)
        code = self._fresh_code()
        expires_at = now + self._ttl
        item_id = item_id or ITEM_PREFIX + secrets.token_urlsafe(16)
        self._entries.append(
            _Entry(
                binding,
                _hash(code),
                payload,
                digest,
                subject,
                expires_at,
                item_id,
                asked_in,
                turn_id,
                shown,
            )
        )
        return Issued(display(code), expires_at, item_id)

    def _fresh_code(self) -> str:
        for _ in range(20):
            code = self._code_source()
            if normalise_code(code) == code and not any(
                hmac.compare_digest(e.code_hash, _hash(code)) for e in self._entries
            ):
                return code
        raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "no free confirmation code")

    # --- redeeming: the code of the issuing channel ---

    def redeem(
        self,
        binding: Binding,
        typed: str,
        *,
        count_wrong: bool = True,
        decider: str | None = None,
        answer: str = "yes",
    ) -> Redeemed[T]:
        """Consume the code and return the proposal it was issued for.

        `count_wrong=False` is for a button tap: the token was issued by this book, so a stale
        one (replaced, used or expired) is not a guess and must not lock the owner out. A typed
        code always counts. `decider` and `answer` go on the tombstone; the decider defaults to
        the interface that asked, which is the only one whose binding can redeem.

        Raises `PaError`: `RATE_LIMITED` while locked, `APPROVAL_EXPIRED` for a code of this chat
        that ran out, `PERMISSION_DENIED` for anything else (wrong, reused, another chat). The
        text of the denial is the same for every cause that is not expiry, so a refusal says
        nothing about which codes exist.
        """
        with self._lock:
            return self._redeem(binding, typed, count_wrong, decider, answer)

    def _redeem(
        self,
        binding: Binding,
        typed: str,
        count_wrong: bool,
        decider: str | None,
        answer: str,
    ) -> Redeemed[T]:
        now = self._clock.now()
        self._sweep(now, keep_expired=True)
        recent = self._recent_wrong(binding.owner_id, now)
        if len(recent) >= MAX_WRONG_ATTEMPTS:
            raise PaError(ErrorCategory.RATE_LIMITED, _LOCKED)
        code = normalise_code(typed)
        digest = _hash(code) if code is not None else None
        match = None
        if digest is not None:
            for entry in self._entries:
                if entry.binding.owner_id == binding.owner_id and hmac.compare_digest(
                    entry.code_hash, digest
                ):
                    match = entry
        if match is None or match.binding != binding:
            if count_wrong:
                self._record_wrong(binding.owner_id, now)
            raise PaError(ErrorCategory.PERMISSION_DENIED, _INVALID)
        if match.expires_at <= now:
            self._entries.remove(match)
            raise PaError(ErrorCategory.APPROVAL_EXPIRED, _EXPIRED)
        self._entries.remove(match)  # one use: gone before the caller acts on it
        self._tombstone(match, decider or match.asked_in.value, answer, now)
        return Redeemed(match.payload, match.digest, match.subject)

    # --- taking: the item, from any interface that can show it ---

    def take(
        self,
        owner_id: str,
        item_id: str,
        digest: str,
        *,
        decider: str,
        answer: str = "yes",
    ) -> Redeemed[T]:
        """Decide one item by its opaque ID, bound to the owner and to the exact change (`digest`,
        compared in constant time). The item is removed before it is returned, under the lock, so
        exactly one of any number of concurrent deciders (a `take`, a `redeem`) gets it.

        Raises `PaError`: `PERMISSION_DENIED` for an ID that is not a live item of this owner (the
        same text as a wrong code, so another owner's ID reads as unknown), `APPROVAL_EXPIRED` for
        one that ran out (it is dropped), `STALE_REVISION` for another digest (the item stays,
        because the owner saw a different change). A wrong ID is not a guess to budget: it holds
        122 random bits."""
        with self._lock:
            now = self._clock.now()
            self._sweep(now, keep_expired=True)
            match = next(
                (
                    e
                    for e in self._entries
                    if e.binding.owner_id == owner_id
                    and e.shown
                    and hmac.compare_digest(e.item_id.encode(), item_id.encode())
                ),
                None,
            )
            if match is None:
                raise PaError(ErrorCategory.PERMISSION_DENIED, _INVALID)
            if match.expires_at <= now:
                self._entries.remove(match)
                raise PaError(ErrorCategory.APPROVAL_EXPIRED, _EXPIRED)
            if not hmac.compare_digest(match.digest.encode(), digest.encode()):
                raise PaError(ErrorCategory.STALE_REVISION, _CHANGED)
            self._entries.remove(match)
            self._tombstone(match, decider, answer, now)
            return Redeemed(match.payload, match.digest, match.subject)

    def held(self, owner_id: str, now: datetime | None = None) -> tuple[HeldItem[T], ...]:
        """The owner's live items, oldest first. Never a code or its hash."""
        with self._lock:
            at = self._clock.now() if now is None else now
            return tuple(
                self._view(e)
                for e in self._entries
                if e.binding.owner_id == owner_id and e.shown and e.expires_at > at
            )

    def decided(self, owner_id: str, item_id: str) -> Decided | None:
        """Who decided the item and how, while its tombstone lives (its remaining life plus one
        TTL); None for an item never decided here, and after a restart."""
        with self._lock:
            self._forget_old(self._clock.now())
            found = self._decided.get((owner_id, item_id))
            return None if found is None else found[0]

    def mark_shown(self, owner_id: str, item_id: str, digest: str) -> bool:
        """List the item: its notice was shown. Only the proposal that was held with this digest
        is marked, so a newer proposal that reused the ID is not listed by an older notice."""
        with self._lock:
            for e in self._entries:
                if (
                    e.binding.owner_id == owner_id
                    and e.item_id == item_id
                    and hmac.compare_digest(e.digest.encode(), digest.encode())
                ):
                    e.shown = True
                    return True
            return False

    def discard(self, owner_id: str, item_id: str, digest: str) -> bool:
        """Drop an item without a decision (its notice was never shown). No tombstone. Only the
        proposal with this digest goes: a newer proposal that reused the ID stays."""
        with self._lock:
            kept = [
                e
                for e in self._entries
                if not (
                    e.binding.owner_id == owner_id
                    and e.item_id == item_id
                    and hmac.compare_digest(e.digest.encode(), digest.encode())
                )
            ]
            dropped = len(kept) != len(self._entries)
            self._entries = kept
            return dropped

    def purge(self, owner_id: str, drop: Callable[[HeldItem[T]], bool]) -> int:
        """Remove the owner's live items for which `drop` is true and return how many went.
        `drop` runs outside the lock (it may read the store); an item replaced meanwhile (its
        digest changed) is left, so a newer proposal is never lost to an older verdict."""
        verdicts = [(item, drop(item)) for item in self.held(owner_id)]
        gone = {(item.item_id, item.digest) for item, dropped in verdicts if dropped}
        if not gone:
            return 0
        with self._lock:
            kept = [
                e
                for e in self._entries
                if not (e.binding.owner_id == owner_id and (e.item_id, e.digest) in gone)
            ]
            removed = len(self._entries) - len(kept)
            self._entries = kept
            return removed

    def pending(self, binding: Binding) -> int:
        with self._lock:
            self._sweep(self._clock.now())
            return sum(1 for e in self._entries if e.binding == binding)

    # --- bookkeeping (callers hold the lock) ---

    @staticmethod
    def _view(e: _Entry[T]) -> HeldItem[T]:
        return HeldItem(
            e.item_id,
            e.payload,
            e.digest,
            e.subject,
            e.asked_in,
            e.binding,
            e.expires_at,
            e.turn_id,
        )

    def _tombstone(self, e: _Entry[T], decider: str, answer: str, now: datetime) -> None:
        key = (e.binding.owner_id, e.item_id)
        self._decided.pop(key, None)
        self._decided[key] = (Decided(decider, answer, now), max(e.expires_at, now) + self._ttl)
        while len(self._decided) > MAX_TOMBSTONES:
            self._decided.popitem(last=False)

    def _forget_old(self, now: datetime) -> None:
        for key in [k for k, (_, until) in self._decided.items() if until <= now]:
            del self._decided[key]

    def _recent_wrong(self, owner_id: str, now: datetime) -> list[datetime]:
        window = [t for t in self._wrong.get(owner_id, []) if t + self._ttl > now]
        if window:
            self._wrong[owner_id] = window
        else:
            self._wrong.pop(owner_id, None)
        return window

    def _record_wrong(self, owner_id: str, now: datetime) -> None:
        window = self._recent_wrong(owner_id, now)
        window.append(now)
        self._wrong[owner_id] = window
        if len(window) >= MAX_WRONG_ATTEMPTS:
            self._entries = [e for e in self._entries if e.binding.owner_id != owner_id]

    def _sweep(self, now: datetime, *, keep_expired: bool = False) -> None:
        """Drop entries that expired long ago. A just-expired one is kept for one more `ttl`
        when `keep_expired`, so redeeming it says "expired" instead of "not valid"."""
        grace = self._ttl if keep_expired else timedelta(0)
        self._entries = [e for e in self._entries if e.expires_at + grace > now]
        self._forget_old(now)
