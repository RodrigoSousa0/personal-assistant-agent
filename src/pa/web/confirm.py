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
* a newer proposal for the same subject replaces the older one, and each chat holds at most five.

A restart forgets pending codes. That is deliberate: an unconfirmed proposal is not state worth
keeping, and the owner just asks again.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from pa.core.clock import Clock
from pa.core.results import ErrorCategory, PaError

CODE_TTL = timedelta(minutes=10)
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # pragma: allowlist secret  # no 0/O, 1/I/L
CODE_LENGTH = 8
MAX_PENDING_PER_CHAT = 5
MAX_WRONG_ATTEMPTS = 5

_INVALID = "That code is not valid. Ask for a new one."
_EXPIRED = "That code has expired. Ask for a new one."
_LOCKED = "Too many wrong codes. Wait a few minutes, then ask for a new one."


@dataclass(frozen=True, slots=True)
class Binding:
    """Where a proposal was made. All three come from the trusted transport."""

    owner_id: str
    channel: str
    chat_ref: str


@dataclass(frozen=True, slots=True)
class Issued:
    code: str  # display form, XXXX-XXXX
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class Redeemed[T]:
    payload: T
    digest: str
    subject: str


@dataclass(slots=True)
class _Entry[T]:
    binding: Binding
    code_hash: bytes
    payload: T
    digest: str
    subject: str
    expires_at: datetime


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

    # --- issuing ---

    def issue(self, binding: Binding, payload: T, *, digest: str, subject: str) -> Issued:
        """Hold `payload` under a fresh code. A pending proposal with the same `subject` (for
        example "add:docs.example.org") in the same chat is replaced."""
        now = self._clock.now()
        self._sweep(now)
        self._entries = [
            e for e in self._entries if not (e.binding == binding and e.subject == subject)
        ]
        mine = [e for e in self._entries if e.binding == binding]
        while len(mine) >= MAX_PENDING_PER_CHAT:
            oldest = mine.pop(0)
            self._entries.remove(oldest)
        code = self._fresh_code()
        expires_at = now + self._ttl
        self._entries.append(_Entry(binding, _hash(code), payload, digest, subject, expires_at))
        return Issued(display(code), expires_at)

    def _fresh_code(self) -> str:
        for _ in range(20):
            code = self._code_source()
            if normalise_code(code) == code and not any(
                hmac.compare_digest(e.code_hash, _hash(code)) for e in self._entries
            ):
                return code
        raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "no free confirmation code")

    # --- redeeming ---

    def redeem(self, binding: Binding, typed: str, *, count_wrong: bool = True) -> Redeemed[T]:
        """Consume the code and return the proposal it was issued for.

        `count_wrong=False` is for a button tap: the token was issued by this book, so a stale
        one (replaced, used or expired) is not a guess and must not lock the owner out. A typed
        code always counts.

        Raises `PaError`: `RATE_LIMITED` while locked, `APPROVAL_EXPIRED` for a code of this chat
        that ran out, `PERMISSION_DENIED` for anything else (wrong, reused, another chat). The
        text of the denial is the same for every cause that is not expiry, so a refusal says
        nothing about which codes exist.
        """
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
        return Redeemed(match.payload, match.digest, match.subject)

    def pending(self, binding: Binding) -> int:
        self._sweep(self._clock.now())
        return sum(1 for e in self._entries if e.binding == binding)

    # --- bookkeeping ---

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
