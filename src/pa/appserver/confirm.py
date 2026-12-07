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
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, TypeGuard

import anyio
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from pa.appserver import codes
from pa.appserver.api import (
    BlockingRunner,
    error_response,
    id_ok,
    json_document,
    json_response,
    load_object,
    utc_text,
)
from pa.appserver.auth import SessionInfo, Sessions
from pa.appserver.chat import SessionRates
from pa.appserver.codes import (
    CODE_REFUSALS,
    AnsweredRecords,
    AppCodes,
    CodeRefused,
    Flight,
    Flights,
    Settled,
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
        "expires_at": utc_text(row.expires_at),
    }


def _digest_ok(value: object) -> TypeGuard[str]:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= MAX_DIGEST_CHARS
        and value.isascii()
        and value.isprintable()
    )


def _parse_code_body(raw: bytes) -> str | None:
    """`digest` from exactly `{"digest": ...}`, else None."""
    document = load_object(raw)
    if document is None or set(document) != {"digest"}:
        return None
    digest = document["digest"]
    return digest if _digest_ok(digest) else None


def _parse_answer_body(raw: bytes) -> tuple[str, str, str | None] | None:
    """`(answer, digest, code)` from `answer` and `digest` and, optionally, `code`; else None."""
    document = load_object(raw)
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

    def desk_for(key: str) -> Any:
        """A held setup change belongs to the session that asked for it."""
        from pa.appserver.setup import (
            SetupDesk,
        )  # imported here: setup imports this family's helpers

        return d.desk.for_session(key) if isinstance(d.desk, SetupDesk) else d.desk

    def session_of(request: Request) -> tuple[str, SessionInfo] | Response:
        return codes.session_of(sessions, request)

    def write_session(request: Request) -> tuple[str, SessionInfo] | Response:
        return codes.write_session(sessions, d.rates, d.clock, request, "lan_read_only")

    async def get_items(request: Request) -> Response:
        found = session_of(request)
        if isinstance(found, Response):
            return found
        desk = desk_for(session_key(found[0]))

        def read() -> dict[str, object]:
            rows = desk.items(d.ctx, d.clock.now())
            return {"schema": 1, "items": [_row_json(row) for row in rows]}

        try:
            body = await blocking(read)
        except sqlite3.Error:
            return error_response(503, "busy")
        return json_response(200, json_document(body))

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
        look = await blocking(lambda: desk_for(key).for_code(d.ctx, subject, digest, now))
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
            status, kind = CODE_REFUSALS[refused.reason]
            return error_response(status, kind)
        return json_response(
            200,
            json_document(
                {
                    "schema": 1,
                    "subject": subject,
                    "code": minted.code,
                    "expires_at": utc_text(minted.expires_at),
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

    async def _wait(flight: Flight, subject: str) -> Response:
        # Poll the flight's threading.Event on the loop: a thread-pool wait would hold a worker
        # (shared with the supervisor) for up to wait_s. Flight lives in codes.py.
        arrived = False
        with anyio.move_on_after(d.wait_s):
            while not flight.done.is_set():  # noqa: ASYNC110 - Flight.done is a threading.Event (codes.py)
                await anyio.sleep(0.01)
            arrived = True
        settled = flight.settled
        if not arrived or settled is None:
            return error_response(503, "busy")  # the first may still end 503: no settled answer
        if settled.state is not None:
            return _ok(subject, settled.state, repeated=True, reply=None)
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

        look = await blocking(lambda: desk_for(key).lookup(ctx, subject, now))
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
                status, kind = CODE_REFUSALS[refused.reason]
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
                    lambda: desk_for(key).answer(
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
            Settled(state=result.outcome.value),
        )

    return [
        Route("/api/v1/confirmations", get_items, methods=["GET"]),
        Route("/api/v1/confirmations/{id}/code", post_code, methods=["POST"]),
        Route("/api/v1/confirmations/{id}", post_answer, methods=["POST"]),
    ]


def _ok(subject: str, outcome: str, *, repeated: bool, reply: str | None) -> Response:
    return json_response(
        200,
        json_document(
            {
                "schema": 1,
                "id": subject,
                "outcome": outcome,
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
