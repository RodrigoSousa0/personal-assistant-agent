"""The terminal as a client of the running harness (AD-38 R7, H2a).

While `john run` holds the instance lock, a terminal question goes to `john run`'s one model user
through the loopback app API, signed in through the terminal login slot: nothing is shown or typed.
A failure is one typed sentence (`PaError`), never a model and never a traceback. This module
never imports a model library, and the terminal's words are not read for meaning: code checks
structure (sizes, states, IDs) only.

Trust, in this order, before any text leaves the process: the app is on and `john run` holds the
lock (`find_running_app`); the login code was minted into the terminal slot and posted; the code
has left the slot (only John spends it); `GET /me` says `terminal` and `loopback`. A program that
merely listens on the port can do none of that, so it never receives the owner's words.

Secrets: the login code and the token live in local variables and in `self._token`, never in a log,
a `repr`, an exception or a file (the slot holds a hash only). No question text is logged.
"""

from __future__ import annotations

import contextlib
import json
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from pa.appserver.auth import LOGIN_TTL, LoginCodes, error_messages
from pa.appserver.files import HOST, find_running_app, read_listening, terminal_login_file
from pa.channel.result_lines import not_done
from pa.cli.render import strip_controls
from pa.cli.reply import Reply
from pa.core.clock import Clock, SystemClock
from pa.core.results import ErrorCategory, PaError
from pa.memory.conversation import MAX_TURN_CHARS
from pa.ops.file_lock import LockBusy, LockDenied, exclusive_file_lock

__all__ = ["CLIENT_SENTENCES", "SLOW", "STAGE", "HarnessClient", "not_listening"]

_DECLINED = not_done("declined")  # the reason `CliConfirmations` uses for a No
MAX_BODY_BYTES = 16 * 1024  # the server's cap (`pa.appserver.auth.MAX_BODY_BYTES`)
WAIT_CAP_S = 12 * 60  # Q9: how long one question is waited for
POLL_MIN_MS, POLL_MAX_MS = 250, 10_000
MAX_LATE = 5
SIGNIN_LOCK_S = 5.0
SIGN_OUT_TIMEOUT_S = 1.0
# The tool name `on_activity` is given for a stage change (H2b); the category is the label.
STAGE = "stage"
# Given once (category None) when the supervisor has not started on the question after
# `SLOW_AFTER_S` (the model is loading, busy or down): a terminal without a spinner says so instead
# of waiting in silence for up to `WAIT_CAP_S`.
SLOW = "slow"
SLOW_AFTER_S = 10.0
MAX_STAGE_WORD = 12  # the server's stage and tool words are short lowercase names

# The client's own sentences: `key -> (category, sentence)`. Fixed; the session shows a sentence
# only if it is in this table or in `auth.error_messages()` (`voice`), else the category's copy.
_LINES: dict[str, tuple[ErrorCategory, str]] = {
    "api_off": (
        ErrorCategory.SOURCE_UNAVAILABLE,
        "John AI is running but its app is off, so the terminal cannot reach it. "
        "Set PA_APP_ENABLED=true and restart john run.",
    ),
    "api_not_listening": (
        ErrorCategory.SOURCE_UNAVAILABLE,
        "John AI is running but its app is not answering. Try again in a moment.",
    ),
    "api_starting": (
        ErrorCategory.SOURCE_UNAVAILABLE,
        "John AI is starting or stopping. Try again in a moment.",
    ),
    "api_not_john": (
        ErrorCategory.SOURCE_UNAVAILABLE,
        "Something other than John AI answered on its port, so nothing was sent.",
    ),
    "signin_refused": (
        ErrorCategory.PERMISSION_DENIED,
        "The terminal could not sign in to John AI. Nothing was sent.",
    ),
    "signin_busy": (
        ErrorCategory.SOURCE_UNAVAILABLE,
        "Another terminal is signing in. Try again in a moment.",
    ),
    "api_lost": (
        ErrorCategory.SOURCE_UNAVAILABLE,
        "The connection to John AI was lost. The question may still be answered: ask again soon.",
    ),
    "not_received": (
        ErrorCategory.SOURCE_UNAVAILABLE,
        "John AI did not confirm that it received the question. Try again.",
    ),
    "too_long": (ErrorCategory.INVALID_INPUT, "That is too long to send. Shorten it."),
    "unreadable": (ErrorCategory.INVALID_INPUT, "That text cannot be sent."),
    "no_answer_in_time": (
        ErrorCategory.SOURCE_UNAVAILABLE,
        "John AI has not answered in 12 minutes. The question stays queued.",
    ),
    "answer_erased": (ErrorCategory.INVALID_INPUT, "That question or its answer was erased."),
    "question_forgotten": (ErrorCategory.INVALID_INPUT, "That question was forgotten."),
    "held_no_person": (
        ErrorCategory.PERMISSION_DENIED,
        "A change is held and expires in ten minutes. Decide it in the John AI app, or ask "
        "again at a terminal prompt.",
    ),
}
CLIENT_SENTENCES: frozenset[str] = frozenset(text for _c, text in _LINES.values())


def _word(value: object) -> bool:
    """One short lowercase ASCII word: the shape of a stage or tool family, checked by structure,
    so nothing else (text, markup) is ever put on the spinner line."""
    return (
        isinstance(value, str)
        and 0 < len(value) <= MAX_STAGE_WORD
        and value.isascii()
        and value.isalpha()
        and value.islower()
    )


def _fail(key: str) -> PaError:
    category, text = _LINES[key]
    return PaError(category, text)


def not_listening() -> PaError:
    """The refusal for a question that found `john run` but cannot reach its app: never a model."""
    return _fail("api_not_listening")


class HarnessClient:
    """One terminal's connection to the running app. One instance per session; `close` signs out."""

    reports_activity = True

    def __init__(
        self,
        settings: Any,
        db: Path,
        *,
        clock: Clock | None = None,
        language: Callable[[], str | None] = lambda: None,
        transport: httpx.BaseTransport | None = None,
        held: Callable[[Path], bool] | None = None,
        alive: Callable[[int], bool] | None = None,
        monotonic: Callable[[], float] | None = None,
        new_client_id: Callable[[], str] = lambda: str(uuid.uuid4()),
        prompt: Callable[[str], str] = input,
        interactive: bool = False,
        yes_answers: Callable[[str], tuple[str, ...]] = lambda _language: ("y", "yes"),
    ) -> None:
        self._yes_answers = yes_answers  # the program passes the closed table of the channel
        self._prompt, self._interactive = prompt, interactive
        self._answered_turn: str | None = None  # the turn whose held changes are decided next
        self._settings = settings
        self._db = db
        self._clock = clock or SystemClock()
        self._language = language
        self._held, self._alive = held, alive
        self._monotonic = monotonic or time.monotonic
        self._new_id = new_client_id
        self._transport = transport
        self._client: httpx.Client | None = None  # built on the first request, not at start-up
        self._token: str | None = None
        self._pinned: tuple[int, int | None] = (0, None)  # the listener of this question
        self._proven: tuple[int, int | None] | None = None  # the listener the token was proven on
        self._stop = threading.Event()
        self._late: deque[str] = deque(maxlen=MAX_LATE)
        self._last_turn: str | None = None
        self.pause: Callable[[float], bool] = self._stop.wait  # tests replace it

    # --- the port and the requests ------------------------------------------------------------

    def _begin(self) -> None:
        """Resolve the listener once for this question (or held-change step) and pin it: every
        request uses this port. A different port or process than the one the token was proven
        against drops the token, so a fresh sign-in and `/me` proof come before anything is sent."""
        port = find_running_app(self._settings, self._db, held=self._held, alive=self._alive)
        if port is None:
            raise _fail("api_off" if not self._settings.app_enabled else "api_not_listening")
        listening = read_listening(self._settings.data_dir)
        key = (port, None if listening is None else listening[1])
        if key != self._proven:
            self._token = None
        self._pinned = key

    def _send(
        self,
        method: str,
        path: str,
        body: dict[str, object] | bytes | None = None,
        *,
        token: str | None = None,
        timeout: float | None = None,
    ) -> httpx.Response:
        """One request to 127.0.0.1 on the file's port, re-read each time. Raises `httpx`
        transport errors to the caller, who decides whether a repeat is safe."""
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        content: bytes | None = None
        if isinstance(body, dict):
            content = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif body is not None:
            content = body
        if content is not None:
            headers["Content-Type"] = "application/json"
        extra: dict[str, Any] = {} if timeout is None else {"timeout": timeout}
        return self._http().request(
            method,
            f"http://{HOST}:{self._pinned[0]}{path}",
            content=content,
            headers=headers,
            **extra,
        )

    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(
                transport=self._transport,
                follow_redirects=False,
                trust_env=False,
                timeout=httpx.Timeout(10.0, connect=2.0),
            )
        return self._client

    @staticmethod
    def _document(response: httpx.Response) -> dict[str, Any]:
        """The JSON object of a reply of this API; anything else means it is not John."""
        if response.status_code in (421, 301, 302, 303, 307, 308):
            raise _fail("api_not_john")
        try:
            document = json.loads(response.content.decode("utf-8"))
        except (ValueError, RecursionError):
            raise _fail("api_not_john") from None
        if not isinstance(document, dict) or document.get("schema", 1) != 1:
            raise _fail("api_not_john")
        return document

    def _refusal(self, response: httpx.Response) -> PaError:
        """A server refusal as one typed result. The server's sentence is kept only when it is one
        of the closed set it can say; anything else is shown as the category's own copy."""
        if response.status_code == 413:
            return _fail("too_long")
        document = self._document(response)
        error = document.get("error")
        if not isinstance(error, dict):
            return _fail("api_not_john")
        try:
            category = ErrorCategory(error.get("category"))
        except ValueError:
            return _fail("api_not_john")
        message = error.get("message")
        if isinstance(message, str) and message in error_messages():
            return PaError(category, message)
        return PaError(category, category.value)

    # --- signing in ---------------------------------------------------------------------------

    def _sign_in(self) -> str:
        """A fresh token through the terminal slot. The lock spans mint, post and proof, so two
        terminals never spoil each other's code."""
        slot = LoginCodes(terminal_login_file(self._settings.data_dir), self._clock)
        lock = terminal_login_file(self._settings.data_dir).with_name("login-terminal.client.lock")
        try:
            with exclusive_file_lock(lock, timeout_s=SIGNIN_LOCK_S):
                try:
                    return self._sign_in_locked(slot)
                except PaError as exc:
                    if exc.failure.message == _LINES["api_not_john"][1]:
                        # A code a stranger may have captured must not stay spendable.
                        with contextlib.suppress(OSError):
                            terminal_login_file(self._settings.data_dir).unlink(missing_ok=True)
                    raise
        except (LockBusy, LockDenied):
            raise _fail("signin_busy") from None

    def _sign_in_locked(self, slot: LoginCodes) -> str:
        try:
            code = slot.mint()
        except (OSError, LockBusy):
            raise _fail("signin_refused") from None
        minted = self._clock.now()
        try:
            response = self._send("POST", "/api/v1/session", {"code": code})
        except httpx.TransportError:
            raise _fail("api_not_listening") from None
        except httpx.HTTPError:  # a reply that cannot be decoded is not this API's
            raise _fail("api_not_john") from None
        if response.status_code == 401:
            raise _fail("signin_refused")
        if response.status_code == 503:
            raise _fail("api_starting")
        document = self._document(response)
        token = document.get("token")
        if response.status_code != 200 or not isinstance(token, str) or not token:
            raise _fail("api_not_john")
        # The proof: the code must have left the slot (John spent it), then `/me` must agree.
        # A code that expired during a slow reply looks spent, so a listener could stall past the
        # two minutes and lie: the proof needs the whole exchange inside the code's life.
        expired = self._clock.now() - minted >= LOGIN_TTL
        if expired or slot.holds(code) or not self._me_is_terminal(token):
            self._sign_out(token)
            raise _fail("api_not_john")
        self._proven = self._pinned
        return token

    def _me_is_terminal(self, token: str) -> bool:
        try:
            response = self._send("GET", "/api/v1/me", token=token)
            me = self._document(response)
        except (httpx.HTTPError, PaError):
            return False
        return (
            response.status_code == 200
            and me.get("interface") == "terminal"
            and me.get("origin") == "loopback"
        )

    def _sign_out(self, token: str) -> None:
        with contextlib.suppress(httpx.HTTPError, PaError):  # the server may be gone
            self._send("DELETE", "/api/v1/session", token=token, timeout=SIGN_OUT_TIMEOUT_S)

    def _authed(
        self, method: str, path: str, body: dict[str, object] | None = None
    ) -> httpx.Response:
        """A request with the session token. A `401` is one fresh sign-in and one repeat; a second
        is `signin_refused`. A transport error is raised to the caller."""
        for attempt in range(2):
            if self._token is None:
                self._token = self._sign_in()
            response = self._send(method, path, body, token=self._token)
            if response.status_code != 401:
                return response
            self._token = None
            if attempt == 1:
                break
        raise _fail("signin_refused")

    def close(self) -> None:
        token, self._token = self._token, None
        try:
            if token is not None and self._proven == self._pinned:  # never to another listener
                self._sign_out(token)
        finally:
            if self._client is not None:
                self._client.close()

    # --- asking -------------------------------------------------------------------------------

    def usable(self) -> bool:
        """Is the app up for this terminal (Q13: otherwise approve and deny stay local)?"""
        return (
            find_running_app(self._settings, self._db, held=self._held, alive=self._alive)
            is not None
        )

    def stop_waiting(self) -> None:
        """Esc or Ctrl-C: end the wait, not the question."""
        self._stop.set()

    def _body(self, text: str) -> dict[str, object]:
        if len(text) > MAX_TURN_CHARS:
            raise _fail("too_long")
        language = self._language()
        client_id = self._new_id()
        body: dict[str, object] = {
            "client_id": client_id,
            "text": text,
            "language": language if language in ("en", "pt") else None,
        }
        try:
            encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError:  # a lone surrogate cannot be encoded, so it cannot be sent
            raise _fail("unreadable") from None
        if len(encoded) > MAX_BODY_BYTES:
            raise _fail("too_long")
        return body

    def answer(
        self, text: str, *, on_activity: Callable[[str, str | None], None] | None = None
    ) -> Reply:
        """Send one question and wait for its final state. Every failure is a `PaError`."""
        self._stop.clear()
        body = self._body(text)
        self._begin()  # no request at all unless the app is really there
        turn_id = self._post(body)
        self._last_turn = turn_id
        try:
            reply = self._wait(turn_id, on_activity)
            self._answered_turn = turn_id
            return reply
        except BaseException:
            if self._last_turn is not None:
                self._late.append(self._last_turn)  # read once before the next line
            raise
        finally:
            self._last_turn = None

    def _post(self, body: dict[str, object]) -> str:
        """One `POST`, repeated once with the same `client_id` only when no response arrived (the
        server answers a repeat with the same turn). A response received is never repeated."""
        for _ in range(2):
            try:
                response = self._authed("POST", "/api/v1/chat/messages", body)
            except httpx.TransportError:
                continue
            except httpx.HTTPError:
                raise _fail("api_lost") from None
            if response.status_code != 202:
                raise self._refusal(response)
            turn = self._document(response).get("turn_id")
            if not isinstance(turn, str) or not turn:
                raise _fail("api_not_john")
            return turn
        raise _fail("not_received")

    def _poll(self, turn_id: str) -> dict[str, Any]:
        for attempt in range(2):
            try:
                response = self._authed("GET", f"/api/v1/chat/turns/{turn_id}")
            except httpx.TransportError:
                if attempt == 0 and not self.pause(1.0):
                    continue
                raise _fail("api_lost") from None
            except httpx.HTTPError:
                raise _fail("api_lost") from None
            if response.status_code == 404:
                raise _fail("question_forgotten")
            if response.status_code != 200:
                raise self._refusal(response)
            return self._document(response)
        raise _fail("api_lost")

    @staticmethod
    def _stage_label(activity: object) -> str | None:
        """`model 2/8`, `tool calendar 3/8`, `writing`: built from the closed fields only, never
        from text. None when the server sent nothing usable."""
        if not isinstance(activity, dict) or not _word(activity.get("stage")):
            return None
        words = [str(activity["stage"])]
        if _word(activity.get("tool")):
            words.append(str(activity["tool"]))
        used, cap = activity.get("calls_used"), activity.get("calls_cap")
        if all(isinstance(n, int) and not isinstance(n, bool) for n in (used, cap)):
            words.append(f"{used}/{cap}")
        return " ".join(words)

    def _wait(
        self, turn_id: str, on_activity: Callable[[str, str | None], None] | None = None
    ) -> Reply:
        started = self._monotonic()
        shown: str | None = None
        told_slow = False
        while True:
            turn = self._poll(turn_id)
            state = turn.get("state")
            if state != "queued":
                return self._final(turn)
            label = self._stage_label(turn.get("activity"))
            if on_activity is not None and label is not None and label != shown:
                shown = label  # one call per change: the session replaces its one spinner line
                on_activity(STAGE, label)
            if (
                on_activity is not None
                and not told_slow
                and label == "waiting"
                and self._monotonic() - started >= SLOW_AFTER_S
            ):
                told_slow = True
                on_activity(SLOW, None)
            if self._monotonic() - started >= WAIT_CAP_S:
                raise _fail("no_answer_in_time")
            after = turn.get("poll_after_ms")
            wait_ms = after if isinstance(after, int) else 1000
            wait_ms = max(POLL_MIN_MS, min(POLL_MAX_MS, wait_ms))
            if self.pause(wait_ms / 1000) or self._stop.is_set():
                raise KeyboardInterrupt  # ended by the owner; the question stays on the server

    def _final(self, turn: dict[str, Any]) -> Reply:
        state = turn.get("state")
        reply = turn.get("reply")
        text = reply.get("text") if isinstance(reply, dict) else None
        if state in ("answered", "expired", "stopped") and isinstance(text, str):
            return Reply(text, model=text, records=())
        if state == "erased":
            raise _fail("answer_erased")
        if state == "refused":
            try:
                category = ErrorCategory(turn.get("category"))
            except ValueError:
                category = ErrorCategory.SOURCE_UNAVAILABLE
            raise PaError(category, category.value)
        raise _fail("api_not_john")

    def stop(self) -> str:
        """`/stop` through the chat route, as any command line goes (H3); the reply text, or one
        typed sentence. The turn ends at its next model call, never inside a tool."""
        try:
            self._begin()
            body = {"client_id": self._new_id(), "text": "/stop", "language": None}
            return self._reply_line(self._authed("POST", "/api/v1/chat/messages", body))
        except httpx.HTTPError:
            return _LINES["api_lost"][1]
        except PaError as exc:
            return exc.failure.message

    def late_answers(self) -> list[Reply]:
        """The answers of questions the owner stopped waiting for, each read once."""
        found: list[Reply] = []
        try:
            self._begin()
        except PaError:
            self._late.clear()
        while self._late:
            turn_id = self._late.popleft()
            try:
                response = self._authed("GET", f"/api/v1/chat/turns/{turn_id}")
                turn = self._document(response)
                if response.status_code == 200 and turn.get("state") in ("answered", "expired"):
                    found.append(self._final(turn))
            except (httpx.HTTPError, PaError):
                continue
        return found

    # --- held changes and approvals (part D) ------------------------------------------------------

    def _preview(self, parts: object) -> str:
        """The preview parts as code-written lines: fixed text as is, quoted text marked as
        quoted. Controls are stripped; nothing here is read for meaning."""
        if not isinstance(parts, list):
            return ""
        shown: list[str] = []
        for part in parts:
            if not isinstance(part, dict) or not isinstance(part.get("text"), str):
                continue
            text = strip_controls(part["text"])
            shown.append(f"“{text}”" if part.get("t") == "quoted" else text)
        return "".join(shown)

    def _yes(self, answer: str) -> bool:
        return answer.strip().casefold() in self._yes_answers(self._language() or "en")

    def confirm_pending(self) -> list[str]:
        """The changes this turn's answer held, decided here (Q14: only this turn's items).
        Interactive only: a script never answers one, so a piped `y` changes nothing (N7)."""
        turn, self._answered_turn = self._answered_turn, None
        if turn is None:
            return []
        try:
            self._begin()
            response = self._authed("GET", "/api/v1/confirmations")
            if response.status_code != 200:
                return []
            items = self._document(response).get("items")
        except (httpx.HTTPError, PaError):
            return []
        mine = [i for i in items or [] if isinstance(i, dict) and i.get("turn_id") == turn]
        if not mine:
            return []
        if not self._interactive:
            return [_LINES["held_no_person"][1]]
        return [self._decide(item) for item in mine]

    def _decide(self, item: dict[str, Any]) -> str:
        """One held item: the preview, then a y/N for a tap item or the app code read back for a
        code item. The item's own digest goes back unchanged; refusals are typed sentences."""
        item_id, digest = item.get("id"), item.get("digest")
        if not isinstance(item_id, str) or not isinstance(digest, str):
            return _LINES["api_not_john"][1]
        shown = self._preview(item.get("preview"))
        if not shown.strip():  # never a blind decision: nothing to show, nothing to ask
            return _LINES["held_no_person"][1]
        body: dict[str, object] = {"digest": digest}
        try:
            if item.get("confirm_with") == "code":
                code = self._mint_code(f"/api/v1/confirmations/{item_id}/code", body)
                typed = self._ask(
                    f"{shown}\nCode: {code}\nType the code to confirm (Enter cancels): "
                )
                if not typed.strip():
                    return _DECLINED
                body.update(answer="yes", code=typed.strip())
            else:
                yes = self._yes(self._ask(f"{shown}\nConfirm? [y/N] "))
                body.update(answer="yes" if yes else "no")
            response = self._authed("POST", f"/api/v1/confirmations/{item_id}", body)
        except httpx.HTTPError:
            return _LINES["api_lost"][1]
        except PaError as exc:
            return exc.failure.message
        return self._reply_line(response)

    def _ask(self, prompt: str) -> str:
        try:
            return self._prompt(prompt)
        except (EOFError, KeyboardInterrupt):
            return ""

    def _mint_code(self, path: str, body: dict[str, object]) -> str:
        response = self._authed("POST", path, body)
        if response.status_code != 200:
            raise self._refusal(response)
        code = self._document(response).get("code")
        if not isinstance(code, str):
            raise _fail("api_not_john")
        return code

    def _reply_line(self, response: httpx.Response) -> str:
        if response.status_code != 200:
            return self._refusal(response).failure.message
        reply = self._document(response).get("reply")
        return strip_controls(reply) if isinstance(reply, str) else _DECLINED

    def approve(self, action_id: str, *, deny: bool = False) -> str:
        """`/approve <id>` and `/deny <id>` while the app is up (H1b-D routes, Q13). The card's
        label and preview come first, so the owner never approves unseen; then the app code is
        printed and read back. Deny posts the card's hash, no code. A nonce, an `/approve` line
        and `reissue` have no part in it."""
        base = f"/api/v1/approvals/{action_id}"
        try:
            self._begin()
            card_response = self._authed("GET", base)
            if card_response.status_code != 200:
                raise self._refusal(card_response)
            card = self._document(card_response)
            digest = card.get("payload_hash")
            if not isinstance(digest, str):
                raise _fail("api_not_john")
            label = strip_controls(str(card.get("label", "")))
            preview = self._preview(card.get("preview"))
            shown = f"{label}\n{preview}"
            if not deny and not preview.strip():  # never approve unseen
                return _LINES["held_no_person"][1]
            if deny:
                return self._reply_line(
                    self._authed("POST", f"{base}/deny", {"payload_hash": digest})
                )
            code = self._mint_code(f"{base}/code", {"payload_hash": digest})
            typed = self._ask(f"{shown}\nCode: {code}\nType the code to approve (Enter cancels): ")
            if not typed.strip():
                return _DECLINED
            body: dict[str, object] = {"payload_hash": digest, "code": typed.strip()}
            return self._reply_line(self._authed("POST", base, body))
        except httpx.HTTPError:
            return _LINES["api_lost"][1]
        except PaError as exc:
            return exc.failure.message
