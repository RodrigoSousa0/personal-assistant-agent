"""The approval routes of the app API (AD-38 H1b-D, `docs/slices/APP-api-v1.md`, "Exact approval
of a background proposal"): `GET /api/v1/approvals/{action_id}`, `POST .../code`, `POST .../{id}`
and `POST .../deny`.

A background proposal is an `exact` action. R5.1 has no one-tap approve: the owner asks for an app
confirmation code on the card, reads it there and types it back, and only then does this module call
`ApprovalService.approve_exact_by_code` with the proof the code store returned. The route never
reads a nonce, a stored approval line or a reissue, and never dispatches: the action goes `ready`
and the supervisor's next outbox pass sends it once.

* A `lan` session is refused with `403 lan_approve` before any read, on every `POST` (S1).
* Every read of the action and its hash is `pa.channel.interface_approvals`; there is no SQL here.
* The proof comes only from `AppCodes.spend` (`ProofVia.CODE`). This module never names the tap
  proof, the proof's constructor or `ProofVia`: a tap cannot approve a background proposal.
* The code is reserved while the decision runs, finalised on any definitive result (a typed
  refusal included) and released only when the store was busy or the call failed before any
  decision (`503`). Once the decision returned, nothing here reads the store again, so a decided
  approval is never reported as a failure.
* The same session repeating an answer gets the first result with `repeated: true` and no text;
  an identical request that arrives while the first runs waits for it (at most `wait_s`).
* Nothing that identifies a code, a hash of one, a session or a payload hash is logged.

Owner identity is `ApprovalDeps.ctx`, never a request field.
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

from pa.actions.approvals import ApprovalService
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
from pa.channel.interface_approvals import ApprovalState, InterfaceApprovals
from pa.core.clock import Clock
from pa.core.models import ApprovalReceipt, TrustedContext

MAX_HASH_CHARS = 128
MAX_CODE_CHARS = 64
WAIT_SECONDS = 5.0
APPROVED_REPLY = "Approved; it goes out on the next pass."
DENIED_REPLY = "Not approved. John AI will not propose this again."

# What each refusal of the decision methods answers, by the refusal's string value.
_REFUSALS: dict[str, tuple[int, str]] = {
    "stale": (409, "stale"),
    "expired": (410, "expired"),
    "already_decided": (409, "superseded_or_decided"),
    "reserved": (409, "superseded_or_decided"),
    "recovery_hold": (409, "recovery_hold"),
    "hash_mismatch": (409, "hash_mismatch"),
    "unknown": (404, "not_found"),
    "wrong_mode": (404, "not_found"),
}
# What each refusal of a code mint or spend answers.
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
    """What one request ended with, kept for an identical request that waited for it: the
    action's state (never text) or an error kind."""

    state: str | None = None
    status: int = 200
    kind: str | None = None


class _Flight:
    def __init__(self) -> None:
        self.done = threading.Event()
        self.settled: Settled | None = None


class Flights:
    """The requests running now, by (session, action, answer): a second identical one waits for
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
class ApprovalDeps:
    """What the approval routes need, injected so a test needs no supervisor. `codes`, `answered`
    and `rates` are the confirmation routes' own (one code store and one 20-a-minute `POST`
    budget per session)."""

    approvals: InterfaceApprovals
    service: ApprovalService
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


def _hash_ok(value: object) -> TypeGuard[str]:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= MAX_HASH_CHARS
        and value.isascii()
        and value.isprintable()
    )


def _load(raw: bytes) -> dict[str, object] | None:
    try:
        document = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    return document if isinstance(document, dict) else None


def _parse_hash_body(raw: bytes) -> str | None:
    """`payload_hash` from exactly `{"payload_hash": ...}`, else None (a `nonce` is a bad body)."""
    document = _load(raw)
    if document is None or set(document) != {"payload_hash"}:
        return None
    given = document["payload_hash"]
    return given if _hash_ok(given) else None


def _parse_approve_body(raw: bytes) -> tuple[str, str] | None:
    """`(payload_hash, code)` from exactly those two fields, else None."""
    document = _load(raw)
    if document is None or set(document) != {"payload_hash", "code"}:
        return None
    given, typed = document["payload_hash"], document["code"]
    if not _hash_ok(given) or not isinstance(typed, str) or len(typed) > MAX_CODE_CHARS:
        return None
    return given, typed


def approval_routes(
    *,
    deps: ApprovalDeps | None,
    sessions: Sessions,
    blocking: BlockingRunner,
) -> list[Route]:
    """The four routes. With no deps they are still registered (the app's probe is a `503`, not a
    `404`) and each answers `no_confirmations` after the guard."""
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
            return error_response(403, "lan_approve")
        if d.rates.exceeded(token, d.clock.now()):
            return error_response(429, "session_rate")
        content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type != "application/json":
            return error_response(415, "type")
        return token, info

    # --- the card ----------------------------------------------------------------------------

    async def get_card(request: Request) -> Response:
        found = session_of(request)
        if isinstance(found, Response):
            return found
        action_id: str = request.path_params["action_id"]
        if not id_ok(action_id):
            return error_response(404, "not_found")
        try:
            card = await blocking(lambda: d.approvals.card(d.ctx, action_id, d.clock.now()))
        except sqlite3.Error:
            return error_response(503, "busy")
        if card is None:
            return error_response(404, "not_found")
        return json_response(
            200,
            _document(
                {
                    "schema": 1,
                    "action_id": card.action_id,
                    "label": card.label,
                    "task_id": card.task_id,
                    "preview": [part.to_dict() for part in card.preview],
                    "payload_hash": card.payload_hash,
                    "expires_at": _utc(card.expires_at),
                }
            ),
        )

    # --- the code ----------------------------------------------------------------------------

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
        action_id: str = request.path_params["action_id"]
        if not id_ok(action_id):
            return error_response(404, "not_found")
        payload_hash = _parse_hash_body(await request.body())
        if payload_hash is None:
            return error_response(400, "bad_body")
        now = d.clock.now()
        key = session_key(token)
        look = await blocking(lambda: d.approvals.lookup(d.ctx, action_id, now))
        match look.state:
            case ApprovalState.UNKNOWN:
                return error_response(404, "not_found")
            case ApprovalState.DECIDED:
                d.codes.purge(key, action_id)
                return error_response(409, "already_decided")
            case ApprovalState.EXPIRED:
                await blocking(lambda: d.approvals.close_if_late(d.ctx, action_id, now))
                d.codes.purge(key, action_id)
                return error_response(410, "expired")
            case ApprovalState.LIVE:
                pass
        expires_at = look.expires_at
        if expires_at is None:  # a live action always has an end; none means it is not one
            return error_response(404, "not_found")
        if not hmac.compare_digest(look.payload_hash.encode(), payload_hash.encode()):
            return error_response(409, "hash_mismatch")
        try:
            minted = await blocking(
                lambda: d.codes.mint(
                    key,
                    action_id,
                    payload_hash,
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
                    "subject": action_id,
                    "code": minted.code,
                    "expires_at": _utc(minted.expires_at),
                }
            ),
        )

    # --- approve and deny, which share the replay and flight handling --------------------------

    async def post_approve(request: Request) -> Response:
        try:
            return await _answer(request, "yes")
        except sqlite3.Error:
            return error_response(503, "store_busy")

    async def post_deny(request: Request) -> Response:
        try:
            return await _answer(request, "no")
        except sqlite3.Error:
            return error_response(503, "store_busy")

    async def _answer(request: Request, answer: str) -> Response:
        started = write_session(request)
        if isinstance(started, Response):
            return started
        token, info = started
        action_id: str = request.path_params["action_id"]
        if not id_ok(action_id):
            return error_response(404, "not_found")
        raw = await request.body()
        typed: str | None = None
        if answer == "yes":
            parsed = _parse_approve_body(raw)
            if parsed is None:
                return error_response(400, "bad_body")
            payload_hash, typed = parsed
        else:
            denied = _parse_hash_body(raw)
            if denied is None:
                return error_response(400, "bad_body")
            payload_hash = denied
        key = session_key(token)
        now = d.clock.now()
        # Row 4: this session already answered it.
        first = d.answered.get(key, action_id, answer)
        if first is not None:
            return _ok(action_id, first, repeated=True, reply=None)
        if d.answered.other_answer(key, action_id, answer):
            return error_response(409, "already_decided")
        flight_key = (key, action_id, answer)
        flight, owner = d.flights.claim(flight_key)
        if not owner:
            return await _wait(flight, action_id)
        settled = Settled(status=503, kind="failed")
        try:
            response, settled = await _decide(
                key, info, action_id, answer, payload_hash, typed, now
            )
            return response
        finally:
            flight.settled = settled
            d.flights.release(flight_key, flight)

    async def _wait(flight: _Flight, action_id: str) -> Response:
        arrived = await blocking(lambda: flight.done.wait(d.wait_s))
        settled = flight.settled
        if not arrived or settled is None:
            return error_response(503, "busy")  # the first may still end 503: no settled answer
        if settled.state is not None:
            return _ok(action_id, settled.state, repeated=True, reply=None)
        return error_response(settled.status, settled.kind or "failed")

    async def _decide(
        key: str,
        info: SessionInfo,
        action_id: str,
        answer: str,
        payload_hash: str,
        typed: str | None,
        now: datetime,
    ) -> tuple[Response, Settled]:
        def failed(status: int, kind: str) -> tuple[Response, Settled]:
            return error_response(status, kind), Settled(status=status, kind=kind)

        look = await blocking(lambda: d.approvals.lookup(d.ctx, action_id, now))
        match look.state:
            case ApprovalState.UNKNOWN:  # row 3
                return failed(404, "not_found")
            case ApprovalState.DECIDED:  # row 5
                d.codes.purge(key, action_id)
                return failed(409, "already_decided")
            case ApprovalState.EXPIRED:  # row 6: the action itself ends `expired`
                await blocking(lambda: d.approvals.close_if_late(d.ctx, action_id, now))
                d.codes.purge(key, action_id)
                return failed(410, "expired")
            case ApprovalState.LIVE:
                pass
        if answer == "no":
            return await _deny(key, info, action_id, payload_hash, now, failed)
        if typed is None:  # a parsed approve body always carries one
            return failed(400, "code_wrong")
        try:  # rows 7 to 11: the code store checks the session, the life, the hash, the typing
            reserved: Spent = await blocking(
                lambda: d.codes.spend(key, action_id, payload_hash, typed, info.interface)
            )
        except CodeRefused as refused:
            status, kind = _CODE_REFUSALS[refused.reason]
            return failed(status, kind)
        settled_code = False
        try:  # row 12: the exact approval, one writer transaction in the service
            try:
                result = await blocking(
                    lambda: d.service.approve_exact_by_code(d.ctx, reserved.proof, now)
                )
            except Exception as exc:
                # Nothing was decided (the service raised, or the store was busy), so the code is
                # usable again. A tap proof raises here too: a failure, never an answer.
                if isinstance(exc, sqlite3.Error):
                    return failed(503, "store_busy")
                return failed(503, "failed")
            d.codes.finalise(reserved)  # any definitive result, a typed refusal included
            settled_code = True
        finally:
            # Cancelled (or any other BaseException) before a definitive result: the reservation
            # is freed, never left holding the code.
            if not settled_code:
                d.codes.release(reserved)
        return _finish(key, action_id, answer, result, failed)

    async def _deny(
        key: str,
        info: SessionInfo,
        action_id: str,
        payload_hash: str,
        now: datetime,
        failed: Callable[[int, str], tuple[Response, Settled]],
    ) -> tuple[Response, Settled]:
        try:
            result = await blocking(
                lambda: d.service.deny_exact_here(
                    d.ctx,
                    action_id=action_id,
                    payload_hash=payload_hash,
                    interface=info.interface,
                    now=now,
                )
            )
        except Exception as exc:
            if isinstance(exc, sqlite3.Error):
                return failed(503, "store_busy")
            return failed(503, "failed")
        return _finish(key, action_id, "no", result, failed)

    def _finish(
        key: str,
        action_id: str,
        answer: str,
        result: object,
        failed: Callable[[int, str], tuple[Response, Settled]],
    ) -> tuple[Response, Settled]:
        """The decision returned: answer what it was, from memory only (no store read here)."""
        if not isinstance(result, ApprovalReceipt):
            refusal = str(result)
            if refusal in {"already_decided", "reserved"}:
                d.codes.purge(key, action_id)
            status, kind = _REFUSALS.get(refusal, (503, "failed"))
            return failed(status, kind)
        state = result.state.value
        d.answered.put(key, action_id, answer, state)
        d.codes.purge_subjects([action_id])  # every session's code for it: it is decided
        reply = APPROVED_REPLY if answer == "yes" else DENIED_REPLY
        return _ok(action_id, state, repeated=False, reply=reply), Settled(state=state)

    return [
        Route("/api/v1/approvals/{action_id}", get_card, methods=["GET"]),
        Route("/api/v1/approvals/{action_id}/code", post_code, methods=["POST"]),
        Route("/api/v1/approvals/{action_id}/deny", post_deny, methods=["POST"]),
        Route("/api/v1/approvals/{action_id}", post_approve, methods=["POST"]),
    ]


def _ok(action_id: str, state: str, *, repeated: bool, reply: str | None) -> Response:
    return json_response(
        200,
        _document(
            {
                "schema": 1,
                "action_id": action_id,
                "state": state,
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
        Route("/api/v1/approvals/{action_id}", handler, methods=["GET"]),
        Route("/api/v1/approvals/{action_id}", handler, methods=["POST"]),
        Route("/api/v1/approvals/{action_id}/code", handler, methods=["POST"]),
        Route("/api/v1/approvals/{action_id}/deny", handler, methods=["POST"]),
    ]


__all__ = ["ApprovalDeps", "Flights", "Settled", "approval_routes"]
