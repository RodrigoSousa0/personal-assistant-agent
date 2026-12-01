"""The confirmation routes of the app API (AD-38 H1b-C, `docs/slices/APP-api-v1.md`,
"Confirmations"): `GET /api/v1/confirmations`, `POST .../{id}/code` and `POST .../{id}`.

This module decides nothing. The desk (`pa.channel.held_changes`) lists and decides; the code store
(`pa.appserver.codes`) mints and spends the app confirmation code. A handler checks the session,
its origin and its `POST` rate, the shape of the body, and then walks the contract's table in
order; the first check that fails answers and nothing after it runs.

* A `lan` session is refused with `403 lan_read_only` before any read of the item, the book, the
  store or the code store (S1). `GET` is allowed.
* The digest is the client's, from the body. The desk compares it with the held change's, so a
  stale view gets `409 stale_revision` and the item stays.
* A Yes to a `code` item needs the typed code; a tap item does not and refuses one. The code is
  reserved while the decision runs, finalised on any definitive outcome (a refusal included) and
  released only when the store was busy (`503`).
* The same session repeating an answer gets the first outcome with `repeated: true` and no text;
  an identical request that arrives while the first runs waits for it (at most `wait_s`).
* Nothing that identifies a code, a hash of one, a session or a book code is logged or returned,
  apart from the new code in the body of its own `/code` route.

Owner identity is `ConfirmDeps.ctx`, never a request field.
"""

from __future__ import annotations

import hmac
import json
import sqlite3
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TypeGuard

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from pa.appserver.api import (
    BlockingRunner,
    error_response,
    header_values,
    id_ok,
    json_response,
)
from pa.appserver.auth import SessionInfo, SessionOrigin, Sessions, bearer_token
from pa.appserver.chat import SessionRates
from pa.appserver.codes import (
    AnsweredRecords,
    AppCodes,
    CodeReason,
    CodeRefused,
    Spent,
    session_key,
)
from pa.channel.held_changes import (
    Answered,
    ConfirmationDesk,
    ConfirmWith,
    HeldRow,
    LookupState,
    Outcome,
    Refusal,
)
from pa.core.clock import Clock
from pa.core.models import TrustedContext

MAX_DIGEST_CHARS = 128
MAX_CODE_CHARS = 64
WAIT_SECONDS = 5.0
ANSWERS = ("yes", "no")

# What each refusal of the desk answers: (status, error kind).
_REFUSALS: dict[Refusal, tuple[int, str]] = {
    Refusal.UNKNOWN: (404, "not_found"),
    Refusal.ALREADY_DECIDED: (409, "already_decided"),
    Refusal.EXPIRED: (410, "expired"),
    Refusal.STALE: (409, "stale"),
    Refusal.NEEDS_CODE: (400, "code_wrong"),
    Refusal.TAP_ITEM: (409, "tap_item"),
    Refusal.NOT_APPLIED: (409, "not_applied"),
    Refusal.RECOVERY_HOLD: (409, "recovery_hold"),
}
# What each refusal of a code spend answers.
_CODE_REFUSALS: dict[CodeReason, tuple[int, str]] = {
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
    """What one request ended with, kept for an identical request that waited for it: an outcome
    (never text) or an error kind."""

    outcome: Outcome | None = None
    status: int = 200
    kind: str | None = None


class _Flight:
    def __init__(self) -> None:
        self.done = threading.Event()
        self.settled: Settled | None = None


class Flights:
    """The requests running now, by (session, subject, answer): a second identical one waits for
    the first instead of deciding again (S4)."""

    def __init__(self) -> None:
        self._active: dict[tuple[str, str, str], _Flight] = {}
        self._lock = threading.Lock()

    def claim(self, key: tuple[str, str, str]) -> tuple[_Flight, bool]:
        """`(flight, owner)`: owner is True for the request that must run it."""
        with self._lock:
            existing = self._active.get(key)
            if existing is not None:
                return existing, False
            flight = _Flight()
            self._active[key] = flight
            return flight, True

    def release(self, key: tuple[str, str, str], flight: _Flight) -> None:
        with self._lock:
            if self._active.get(key) is flight:
                del self._active[key]
        flight.done.set()


@dataclass(frozen=True, slots=True)
class ConfirmDeps:
    """What the confirmation routes need, injected so a test needs no supervisor. `rates` is the
    chat routes' own, so every `POST` of a session counts against one 20-a-minute budget."""

    desk: ConfirmationDesk
    ctx: TrustedContext
    clock: Clock
    codes: AppCodes
    answered: AnsweredRecords
    rates: SessionRates
    flights: Flights = field(default_factory=Flights)
    wait_s: float = WAIT_SECONDS


def _document(body: dict[str, object]) -> bytes:
    return json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")


def _utc(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _row_json(row: HeldRow) -> dict[str, object]:
    return {
        "id": row.id,
        "kind": row.kind.value,
        "confirm_with": row.confirm_with.value,
        "asked_in": row.asked_in.value,
        "turn_id": row.turn_id,
        "task_id": row.task_id,
        "preview": [part.to_dict() for part in row.preview],
        "digest": row.digest,
        "expires_at": _utc(row.expires_at),
    }


def _digest_ok(value: object) -> TypeGuard[str]:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= MAX_DIGEST_CHARS
        and value.isascii()
        and value.isprintable()
    )


def _load(raw: bytes) -> dict[str, object] | None:
    try:
        document = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    return document if isinstance(document, dict) else None


def _parse_code_body(raw: bytes) -> str | None:
    """`digest` from exactly `{"digest": ...}`, else None."""
    document = _load(raw)
    if document is None or set(document) != {"digest"}:
        return None
    digest = document["digest"]
    return digest if _digest_ok(digest) else None


def _parse_answer_body(raw: bytes) -> tuple[str, str, str | None] | None:
    """`(answer, digest, code)` from `answer` and `digest` and, optionally, `code`; else None."""
    document = _load(raw)
    if document is None or not {"answer", "digest"} <= set(document) <= {
        "answer",
        "digest",
        "code",
    }:
        return None
    answer, digest = document["answer"], document["digest"]
    if answer not in ANSWERS or not isinstance(answer, str) or not _digest_ok(digest):
        return None
    typed: str | None = None
    if "code" in document:
        given = document["code"]
        if not isinstance(given, str) or len(given) > MAX_CODE_CHARS:
            return None
        typed = given
    return answer, digest, typed


def confirm_routes(
    *,
    deps: ConfirmDeps | None,
    sessions: Sessions,
    blocking: BlockingRunner,
) -> list[Route]:
    """The three routes. With no desk they are still registered (so the app's probe is a `503` and
    not a `404`), and each answers `no_confirmations` after the guard."""
    if deps is None:
        return _unwired_routes()
    d = deps

    def session_of(request: Request) -> tuple[str, SessionInfo] | Response:
        token = bearer_token(header_values(request.scope, b"authorization"))
        info = sessions.info(token)  # re-read: the session may have closed since the guard
        if token is None or info is None:
            return error_response(401, "signin")
        return token, info

    def write_session(request: Request) -> tuple[str, SessionInfo] | Response:
        """The checks every `POST` shares, in the contract's order. Nothing is read first: the
        `lan` refusal comes before the rate window, the body and every store."""
        found = session_of(request)
        if isinstance(found, Response):
            return found
        token, info = found
        if info.origin is SessionOrigin.LAN:
            return error_response(403, "lan_read_only")
        if d.rates.exceeded(token, d.clock.now()):
            return error_response(429, "session_rate")
        content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type != "application/json":
            return error_response(415, "type")
        return token, info

    async def get_items(request: Request) -> Response:
        found = session_of(request)
        if isinstance(found, Response):
            return found

        def read() -> dict[str, object]:
            rows = d.desk.items(d.ctx, d.clock.now())
            return {"schema": 1, "items": [_row_json(row) for row in rows]}

        try:
            body = await blocking(read)
        except sqlite3.Error:
            return error_response(503, "busy")
        return json_response(200, _document(body))

    async def post_code(request: Request) -> Response:
        try:
            return await _code(request)
        except sqlite3.Error:
            return error_response(503, "store_busy")

    async def _code(request: Request) -> Response:
        started = write_session(request)
        if isinstance(started, Response):
            return started
        token, info = started
        subject: str = request.path_params["id"]
        if not id_ok(subject):
            return error_response(404, "not_found")
        digest = _parse_code_body(await request.body())
        if digest is None:
            return error_response(400, "bad_body")
        now = d.clock.now()
        key = session_key(token)
        look = await blocking(lambda: d.desk.for_code(d.ctx, subject, digest, now))
        if isinstance(look, Refusal):
            if look is Refusal.ALREADY_DECIDED:
                d.codes.purge(key, subject)
            status, kind = _REFUSALS[look]
            return error_response(status, kind)
        expires_at = look.expires_at
        if expires_at is None:  # a live item always has an end; none means it is not one
            return error_response(404, "not_found")
        try:
            minted = await blocking(
                lambda: d.codes.mint(
                    key,
                    subject,
                    digest,
                    interface=info.interface,
                    subject_expires_at=expires_at,
                )
            )
        except CodeRefused as refused:
            status, kind = _CODE_REFUSALS[refused.reason]
            return error_response(status, kind)
        return json_response(
            200,
            _document(
                {
                    "schema": 1,
                    "subject": subject,
                    "code": minted.code,
                    "expires_at": _utc(minted.expires_at),
                }
            ),
        )

    async def post_answer(request: Request) -> Response:
        try:
            return await _answer(request)
        except sqlite3.Error:
            return error_response(503, "store_busy")

    async def _answer(request: Request) -> Response:
        started = write_session(request)
        if isinstance(started, Response):
            return started
        token, info = started
        subject: str = request.path_params["id"]
        if not id_ok(subject):
            return error_response(404, "not_found")
        parsed = _parse_answer_body(await request.body())
        if parsed is None:
            return error_response(400, "bad_body")
        answer, digest, typed = parsed
        key = session_key(token)
        now = d.clock.now()
        # Row 4: this session already answered it.
        first = d.answered.get(key, subject, answer)
        if first is not None:
            return _ok(subject, Outcome(first), repeated=True, reply=None)
        if d.answered.other_answer(key, subject, answer):
            return error_response(409, "already_decided")
        flight_key = (key, subject, answer)
        flight, owner = d.flights.claim(flight_key)
        if not owner:
            return await _wait(flight, subject)
        settled = Settled(status=503, kind="failed")
        try:
            response, settled = await _decide(key, info, subject, answer, digest, typed, now, d.ctx)
            return response
        finally:
            flight.settled = settled
            d.flights.release(flight_key, flight)

    async def _wait(flight: _Flight, subject: str) -> Response:
        arrived = await blocking(lambda: flight.done.wait(d.wait_s))
        settled = flight.settled
        if not arrived or settled is None:
            return error_response(503, "busy")  # the first may still end 503: no settled answer
        if settled.outcome is not None:
            return _ok(subject, settled.outcome, repeated=True, reply=None)
        return error_response(settled.status, settled.kind or "failed")

    async def _decide(
        key: str,
        info: SessionInfo,
        subject: str,
        answer: str,
        digest: str,
        typed: str | None,
        now: datetime,
        ctx: TrustedContext,
    ) -> tuple[Response, Settled]:
        def failed(status: int, kind: str) -> tuple[Response, Settled]:
            return error_response(status, kind), Settled(status=status, kind=kind)

        look = await blocking(lambda: d.desk.lookup(ctx, subject, now))
        match look.state:
            case LookupState.UNKNOWN:
                return failed(404, "not_found")
            case LookupState.DECIDED:  # row 5
                d.codes.purge(key, subject)
                return failed(409, "already_decided")
            case LookupState.EXPIRED:  # row 6
                d.codes.purge(key, subject)
                return failed(410, "expired")
            case LookupState.LIVE:
                pass
        if not hmac.compare_digest(look.digest.encode(), digest.encode()):  # row 7
            return failed(409, "stale")
        approve = answer == "yes"
        spent: Spent | None = None
        proof = None
        if approve and look.confirm_with is ConfirmWith.CODE:  # row 8
            if typed is None:
                return failed(400, "code_wrong")
            try:
                reserved: Spent = await blocking(
                    lambda: d.codes.spend(key, subject, digest, typed, info.interface)
                )
            except CodeRefused as refused:
                status, kind = _CODE_REFUSALS[refused.reason]
                return failed(status, kind)
            spent, proof = reserved, reserved.proof
        elif typed is not None:
            return failed(400, "bad_body")  # a code is refused for a tap item and for a No
        elif approve:
            proof = d.codes.tap_proof(subject, digest, info.interface)
        settled_code = False
        try:  # rows 9 and 10: the desk removes, then applies
            try:
                result = await blocking(
                    lambda: d.desk.answer(
                        ctx,
                        subject,
                        digest=digest,
                        approve=approve,
                        interface=info.interface,
                        proof=proof,
                        now=now,
                    )
                )
            except Exception as exc:
                # Nothing was removed or decided, so the code (if any) is usable again. A busy
                # store is its own typed 503; anything else is a failure with no "yes" in it.
                if isinstance(exc, sqlite3.Error):
                    return failed(503, "store_busy")
                return failed(503, "failed")
            if spent is not None:
                d.codes.finalise(spent)
                settled_code = True
        finally:
            # Cancelled (or any other BaseException) before a definitive result: the reservation
            # is freed, never left holding the code.
            if spent is not None and not settled_code:
                d.codes.release(spent)
        if isinstance(result, Refusal):
            if result is Refusal.ALREADY_DECIDED:
                d.codes.purge(key, subject)
            status, kind = _REFUSALS[result]
            return failed(status, kind)
        return _decided(key, subject, answer, result)

    def _decided(key: str, subject: str, answer: str, result: Answered) -> tuple[Response, Settled]:
        d.answered.put(key, subject, answer, result.outcome.value)
        d.codes.purge_subjects([subject])  # every session's code for it: it is decided
        return (
            _ok(subject, result.outcome, repeated=False, reply=result.line),
            Settled(outcome=result.outcome),
        )

    return [
        Route("/api/v1/confirmations", get_items, methods=["GET"]),
        Route("/api/v1/confirmations/{id}/code", post_code, methods=["POST"]),
        Route("/api/v1/confirmations/{id}", post_answer, methods=["POST"]),
    ]


def _ok(subject: str, outcome: Outcome, *, repeated: bool, reply: str | None) -> Response:
    return json_response(
        200,
        _document(
            {
                "schema": 1,
                "id": subject,
                "outcome": outcome.value,
                "repeated": repeated,
                "reply": reply,
            }
        ),
    )


def _unwired_routes() -> list[Route]:
    async def unavailable(_: Request) -> Response:
        return error_response(503, "no_confirmations")

    handler: Callable[[Request], Awaitable[Response]] = unavailable
    return [
        Route("/api/v1/confirmations", handler, methods=["GET"]),
        Route("/api/v1/confirmations/{id}/code", handler, methods=["POST"]),
        Route("/api/v1/confirmations/{id}", handler, methods=["POST"]),
    ]


__all__ = ["ConfirmDeps", "Flights", "Settled", "confirm_routes"]
