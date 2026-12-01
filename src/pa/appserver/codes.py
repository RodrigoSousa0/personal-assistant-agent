"""The app confirmation code (AD-38 R5.1, S2, S4, S11; H1b-C): the one deliberate typed act.

The owner asks for a code on a card, reads it there and types it back. A code is six characters,
lives two minutes (or until its subject's own window ends, if sooner) and is used once. It is bound
to the session that asked for it, to the subject (a confirmation ID or an action ID) and to the
digest the app sent, and only its SHA-256 is kept, in memory. A restart forgets every code.

The store is one lock around plain dictionaries: nothing inside it waits on I/O. A spend is a
*reservation*: the code is marked, the proof is returned, and the caller either finalises it (any
definitive outcome, a refusal included) or releases it (the decision hit an infrastructure
failure, so the owner may try again with the same code). Guessing is budgeted per session (nine
failures in ten minutes across codes), and each refusal writes one content-free activity line
that holds a reason and nothing else: never a code, a hash, a session or a subject.

`AppCodes` is the only place that builds an `InterfaceCodeProof` (a policy test pins it): with
`ProofVia.CODE` after the typed code matched and was spent, and with `ProofVia.TAP` by `tap_proof`
for a tap kind, which holds no code.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, NoReturn

from starlette.requests import Request
from starlette.responses import Response

from pa.actions.approvals import InterfaceCodeProof, ProofVia
from pa.appserver.api import error_response, header_values
from pa.appserver.auth import MAX_SESSIONS, SessionInfo, SessionOrigin, Sessions, bearer_token
from pa.core.clock import Clock
from pa.core.models import OwnerInterface
from pa.ops.logging import log_activity

if TYPE_CHECKING:
    from pa.appserver.chat import SessionRates

CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # pragma: allowlist secret  # no 0, O, 1, I, L
CODE_LENGTH = 6
CODE_TTL = timedelta(minutes=2)
MAX_LIVE_PER_SESSION = 5
MAX_ISSUED = 10
ISSUE_WINDOW = timedelta(minutes=10)
MAX_WRONG_PER_CODE = 3
MAX_FAILURES = 9
FAILURE_WINDOW = timedelta(minutes=10)
ANSWERED_TTL = timedelta(hours=24)
ANSWERED_PER_SESSION = 1_000
ANSWERED_TOTAL = 10_000


def new_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def session_key(token: str) -> str:
    """The key a session is known by here: the SHA-256 of its bearer token, as `SessionRates`
    keys it. The token itself is never kept."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _normalise(typed: str) -> str | None:
    """Case, spaces and hyphens ignored; None when it cannot be a code at all."""
    cleaned = "".join(ch for ch in typed.upper() if ch not in " -")
    if len(cleaned) != CODE_LENGTH or any(ch not in CODE_ALPHABET for ch in cleaned):
        return None
    return cleaned


def _hash(code: str) -> bytes:
    return hashlib.sha256(code.encode("ascii")).digest()


def _display(code: str) -> str:
    return f"{code[:3]}-{code[3:]}"


class CodeReason(StrEnum):
    """Why a mint or a spend was refused. The route maps each to its fixed answer; the value is
    also the activity line's code, so every one is lower-case letters and underscores."""

    NONE = "none"  # no live code for this session and subject (also: another session's)
    WRONG = "wrong"  # a live code, and the typed one did not match
    EXPIRED = "expired"
    HASH_MISMATCH = "hash_mismatch"
    RATE = "code_rate"
    TOO_MANY = "too_many_codes"
    RESERVED = "reserved"  # another request of this session is spending it right now


class CodeRefused(Exception):  # a typed refusal, not an error condition
    def __init__(self, reason: CodeReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Minted:
    code: str = field(repr=False)  # shown once, in the body of the code route
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class Spent:
    """A reserved spend: the proof, and what `finalise` or `release` needs to find the code."""

    proof: InterfaceCodeProof = field(repr=False)
    session: str = field(repr=False)
    subject: str = field(repr=False)
    # The entry this spend reserved. `finalise` and `release` act on it by identity only, so a code
    # that expired and was minted again meanwhile is never burnt or freed by a late caller.
    # Required: with no entry, `finalise` would find "no code" identical to "None" and delete.
    entry: _Entry = field(repr=False)


@dataclass(slots=True, repr=False)
class _Entry:
    code_hash: bytes
    digest: str
    interface: OwnerInterface
    expires_at: datetime
    wrong: int = 0
    reserved: bool = False

    def __repr__(self) -> str:
        return "_Entry()"


@dataclass(slots=True, repr=False)
class _Session:
    codes: dict[str, _Entry] = field(default_factory=dict)  # by subject
    issued: deque[datetime] = field(default_factory=deque)
    failures: deque[datetime] = field(default_factory=deque)

    def __repr__(self) -> str:
        return "_Session()"


class AppCodes:
    def __init__(self, clock: Clock, *, code_source: Callable[[], str] = new_code) -> None:
        self._clock = clock
        self._code_source = code_source
        self._sessions: OrderedDict[str, _Session] = OrderedDict()
        self._lock = threading.Lock()

    def __repr__(self) -> str:
        return f"AppCodes(sessions={len(self._sessions)})"

    # --- minting -----------------------------------------------------------------------------

    def mint(
        self,
        session: str,
        subject: str,
        digest: str,
        *,
        interface: OwnerInterface,
        subject_expires_at: datetime,
    ) -> Minted:
        """A new code for (session, subject, digest), replacing any older one for that pair.
        Raises `CodeRefused`: `RATE` (ten issued in ten minutes), `TOO_MANY` (five live), `EXPIRED`
        (the subject's window has already ended)."""
        with self._lock:
            now = self._clock.now()
            self._sweep(now)
            state = self._state(session)
            held = state.codes.get(subject)
            if held is not None and held.reserved:
                self._refuse(CodeReason.RESERVED)  # a spend is running: replace nothing
            while state.issued and now - state.issued[0] >= ISSUE_WINDOW:
                state.issued.popleft()
            if len(state.issued) >= MAX_ISSUED:
                self._refuse(CodeReason.RATE)
            if subject not in state.codes and len(state.codes) >= MAX_LIVE_PER_SESSION:
                self._refuse(CodeReason.TOO_MANY)
            expires_at = min(now + CODE_TTL, subject_expires_at)
            if expires_at <= now:
                self._refuse(CodeReason.EXPIRED)
            code = self._fresh()
            state.codes[subject] = _Entry(_hash(code), digest, interface, expires_at)
            state.issued.append(now)
            return Minted(_display(code), expires_at)

    def _fresh(self) -> str:
        for _ in range(20):
            drawn = self._code_source()
            clean = _normalise(drawn)
            if clean is not None and hmac.compare_digest(clean.encode(), drawn.encode()):
                return drawn
        raise RuntimeError("the code source gave no valid code")

    # --- spending ----------------------------------------------------------------------------

    def spend(
        self,
        session: str,
        subject: str,
        digest: str,
        typed: str,
        interface: OwnerInterface,
    ) -> Spent:
        """Reserve the code and return its proof, or raise `CodeRefused`. The order is the
        contract's rows 7 to 10: a live code for this session and subject, not expired, the digest
        it was issued for, then the typed code in constant time. A wrong try counts against the
        code (the third purges it) and against the session's budget."""
        with self._lock:
            now = self._clock.now()
            state = self._state(session)
            while state.failures and now - state.failures[0] >= FAILURE_WINDOW:
                state.failures.popleft()
            if len(state.failures) >= MAX_FAILURES:
                self._refuse(CodeReason.RATE)
            entry = state.codes.get(subject)
            if entry is None or entry.interface is not interface:
                state.failures.append(now)
                self._refuse(CodeReason.NONE)
            if entry.expires_at <= now:
                del state.codes[subject]
                self._refuse(CodeReason.EXPIRED)
            if entry.reserved:
                self._refuse(CodeReason.RESERVED)
            if not hmac.compare_digest(entry.digest.encode(), digest.encode()):
                del state.codes[subject]
                self._refuse(CodeReason.HASH_MISMATCH)
            normalised = _normalise(typed)
            matched = normalised is not None and hmac.compare_digest(
                entry.code_hash, _hash(normalised)
            )
            if not matched:
                entry.wrong += 1
                state.failures.append(now)
                if entry.wrong >= MAX_WRONG_PER_CODE:
                    del state.codes[subject]
                self._refuse(CodeReason.WRONG)
            entry.reserved = True
            proof = InterfaceCodeProof(subject, entry.digest, interface, via=ProofVia.CODE)
            return Spent(proof, session, subject, entry)

    def finalise(self, spent: Spent) -> None:
        """A definitive outcome: the code is gone."""
        with self._lock:
            state = self._sessions.get(spent.session)
            if state is not None and state.codes.get(spent.subject) is spent.entry:
                del state.codes[spent.subject]

    def release(self, spent: Spent) -> None:
        """The decision hit an infrastructure failure: the code is usable again."""
        with self._lock:
            state = self._sessions.get(spent.session)
            entry = None if state is None else state.codes.get(spent.subject)
            if entry is not None and entry is spent.entry:
                entry.reserved = False

    @staticmethod
    def tap_proof(subject: str, digest: str, interface: OwnerInterface) -> InterfaceCodeProof:
        """The proof of an authenticated loopback tap on a tap kind (a held edit, a calendar write,
        a skill undo): `ProofVia.TAP`, no code exists or is spent. The route calls it only after
        the session, the live item and the digest were checked; a `code` kind refuses it."""
        return InterfaceCodeProof(subject, digest, interface, via=ProofVia.TAP)

    # --- purges ------------------------------------------------------------------------------

    def purge_subjects(self, subjects: Iterable[str]) -> int:
        """Every session's code for each of these subjects (a decision elsewhere, an erasure)."""
        gone = set(subjects)
        removed = 0
        with self._lock:
            for state in self._sessions.values():
                for subject in gone & state.codes.keys():
                    del state.codes[subject]
                    removed += 1
        return removed

    def purge(self, session: str, subject: str) -> None:
        with self._lock:
            state = self._sessions.get(session)
            if state is not None:
                state.codes.pop(subject, None)

    def forget_session(self, session: str) -> None:
        """Sign-out: the session's codes, budgets and windows go."""
        with self._lock:
            self._sessions.pop(session, None)

    # --- reads for tests and the route -------------------------------------------------------

    def live(self, session: str) -> int:
        with self._lock:
            now = self._clock.now()
            state = self._sessions.get(session)
            if state is None:
                return 0
            return sum(1 for e in state.codes.values() if e.expires_at > now)

    def entries(self) -> tuple[object, ...]:
        with self._lock:
            return tuple(e for s in self._sessions.values() for e in s.codes.values())

    # --- bookkeeping (callers hold the lock) --------------------------------------------------

    def _state(self, session: str) -> _Session:
        state = self._sessions.get(session)
        if state is None:
            state = _Session()
            self._sessions[session] = state
            while len(self._sessions) > MAX_SESSIONS:
                self._sessions.popitem(last=False)
        else:
            self._sessions.move_to_end(session)
        return state

    def _sweep(self, now: datetime) -> None:
        for state in self._sessions.values():
            for subject in [s for s, e in state.codes.items() if e.expires_at <= now]:
                del state.codes[subject]

    @staticmethod
    def _refuse(reason: CodeReason) -> NoReturn:
        """One content-free line, then the typed refusal. Nothing the request said is logged."""
        log_activity("app_code", reason.value)
        raise CodeRefused(reason)


class AnsweredRecords:
    """The "this session already answered it" record behind `repeated: true`. It keeps the
    outcome only (never a code, its hash or text), keyed by (session, subject, answer), for 24
    hours, at most 1,000 per session and 10,000 in all (oldest dropped first). Dropping one only
    turns a later replay into a fresh request, which finds the decision and answers 409."""

    def __init__(
        self,
        clock: Clock,
        *,
        per_session: int = ANSWERED_PER_SESSION,
        total: int = ANSWERED_TOTAL,
    ) -> None:
        self._clock = clock
        self._per_session = per_session
        self._total = total
        self._seen: OrderedDict[tuple[str, str, str], tuple[str, datetime]] = OrderedDict()
        self._counts: dict[str, int] = {}
        self._lock = threading.Lock()

    def __len__(self) -> int:
        with self._lock:
            return len(self._seen)

    def get(self, session: str, subject: str, answer: str) -> str | None:
        with self._lock:
            return self._live(session, subject, answer)

    def other_answer(self, session: str, subject: str, answer: str) -> bool:
        """Did this session answer the subject with the other answer?"""
        with self._lock:
            other = "no" if answer == "yes" else "yes"
            return self._live(session, subject, other) is not None

    def put(self, session: str, subject: str, answer: str, outcome: str) -> None:
        with self._lock:
            now = self._clock.now()
            key = (session, subject, answer)
            if key in self._seen:
                self._drop(key)
            self._seen[key] = (outcome, now)
            self._counts[session] = self._counts.get(session, 0) + 1
            while self._counts[session] > self._per_session:
                oldest = next(k for k in self._seen if k[0] == session)
                self._drop(oldest)
            while len(self._seen) > self._total:
                self._drop(next(iter(self._seen)))

    def forget_session(self, session: str) -> None:
        with self._lock:
            for key in [k for k in self._seen if k[0] == session]:
                self._drop(key)

    def _live(self, session: str, subject: str, answer: str) -> str | None:
        key = (session, subject, answer)
        found = self._seen.get(key)
        if found is None:
            return None
        if self._clock.now() - found[1] >= ANSWERED_TTL:
            self._drop(key)
            return None
        return found[0]

    def _drop(self, key: tuple[str, str, str]) -> None:
        del self._seen[key]
        left = self._counts.get(key[0], 1) - 1
        if left > 0:
            self._counts[key[0]] = left
        else:
            self._counts.pop(key[0], None)


# --- what the confirmation and approval routes share (AD-38) -------------------------------------

# What each refusal of a code mint or spend answers: (status, error kind). One map, so a new
# `CodeReason` cannot be answered by one route and be a `KeyError` in the other.
CODE_REFUSALS: dict[CodeReason, tuple[int, str]] = {
    CodeReason.NONE: (400, "code_wrong"),
    CodeReason.WRONG: (400, "code_wrong"),
    CodeReason.EXPIRED: (410, "code_expired"),
    CodeReason.HASH_MISMATCH: (409, "hash_mismatch"),
    CodeReason.RATE: (429, "code_rate"),
    CodeReason.TOO_MANY: (429, "too_many_codes"),
    CodeReason.RESERVED: (409, "already_decided"),
}


@dataclass(frozen=True, slots=True)
class Settled:
    """What one request ended with, kept for an identical request that waited for it: the decided
    state (an outcome or action state, never text) or an error kind."""

    state: str | None = None
    status: int = 200
    kind: str | None = None


class Flight:
    def __init__(self) -> None:
        self.done = threading.Event()
        self.settled: Settled | None = None


class Flights:
    """The requests running now, by (session, subject, answer): a second identical one waits for
    the first instead of deciding again (S4)."""

    def __init__(self) -> None:
        self._active: dict[tuple[str, str, str], Flight] = {}
        self._lock = threading.Lock()

    def claim(self, key: tuple[str, str, str]) -> tuple[Flight, bool]:
        """`(flight, owner)`: owner is True for the request that must run it."""
        with self._lock:
            existing = self._active.get(key)
            if existing is not None:
                return existing, False
            flight = Flight()
            self._active[key] = flight
            return flight, True

    def release(self, key: tuple[str, str, str], flight: Flight) -> None:
        with self._lock:
            if self._active.get(key) is flight:
                del self._active[key]
        flight.done.set()


def session_of(sessions: Sessions, request: Request) -> tuple[str, SessionInfo] | Response:
    token = bearer_token(header_values(request.scope, b"authorization"))
    info = sessions.info(token)  # re-read: the session may have closed since the guard
    if token is None or info is None:
        return error_response(401, "signin")
    return token, info


def write_session(
    sessions: Sessions,
    rates: SessionRates,
    clock: Clock,
    request: Request,
    lan_kind: str,
) -> tuple[str, SessionInfo] | Response:
    """The checks every `POST` shares, in the contract's order. Nothing is read first: the `lan`
    refusal (`lan_kind`, which differs per route family) comes before the rate window, the body
    and every store."""
    found = session_of(sessions, request)
    if isinstance(found, Response):
        return found
    token, info = found
    if info.origin is SessionOrigin.LAN:
        return error_response(403, lan_kind)
    if rates.exceeded(token, clock.now()):
        return error_response(429, "session_rate")
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "application/json":
        return error_response(415, "type")
    return token, info


__all__ = [
    "ANSWERED_PER_SESSION",
    "ANSWERED_TOTAL",
    "CODE_ALPHABET",
    "CODE_LENGTH",
    "CODE_REFUSALS",
    "CODE_TTL",
    "AnsweredRecords",
    "AppCodes",
    "CodeReason",
    "CodeRefused",
    "Flight",
    "Flights",
    "Minted",
    "Settled",
    "Spent",
    "new_code",
    "session_key",
    "session_of",
    "write_session",
]
