"""The opt-in hosted model: one admitted `AnthropicModel`, reachable only through its wire guard.

`PA_MODEL_PROVIDER=anthropic` makes `build_agent_model` return `HostedAnthropicModel`. It talks to
`POST https://api.anthropic.com/v1/messages` and nothing else (`hosted_guard`), under the same
input cap as the local model, a daily call cap, a monthly budget kept in a usage file
(`hosted_usage`) and a pause after a 429. Retries, streaming and thinking are off, and a failed
call is a typed failure: this module never builds the local model (AD-34 section 2).

The key comes from the keyring through `read_api_key` when the model is built. The HTTP client is
built with the environment ignored, redirects off, an explicit base URL and no retries, so a
proxy, a certificate path, a base URL or a header in the environment cannot change where the key
goes. Failures are classified by HTTP status and the reply's `error.type`, never by message text,
and are raised outside the `except` block that caught them so that no exception chain carries the
provider's reply (which may echo the key).
"""

from __future__ import annotations

import logging
import os
from collections import deque
from collections.abc import AsyncIterator, Collection, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import BuiltinFunctionType, FunctionType, MethodType, ModuleType
from typing import Any, cast

import httpx2
from anthropic import AnthropicError, AsyncAnthropic
from pydantic_ai import ModelSettings, RunContext
from pydantic_ai.exceptions import (
    ModelAPIError,
    ModelConnectionError,
    UnexpectedModelBehavior,
)
from pydantic_ai.messages import (
    BinaryContent,
    FileUrl,
    ModelMessage,
    ModelResponse,
    UploadedFile,
)
from pydantic_ai.models import Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.profiles.anthropic import anthropic_model_profile
from pydantic_ai.providers.anthropic import AnthropicProvider

from pa.agents import tokens
from pa.agents.hosted_guard import admit_request
from pa.agents.hosted_usage import NANO_PER_CENT, Reservation, UsageStore, month_summary
from pa.agents.hosted_wait import HostedBuildRefused, HostedWait, WaitReason
from pa.agents.request_guard import INPUT_LIMIT, emit_admission, strict_json_loads
from pa.agents.tokens import Calibration, TokenEstimate, hosted_calibration_file
from pa.core.clock import Clock, SystemClock
from pa.core.results import ErrorCategory, PaError
from pa.ops.config import HOSTED_KEY_NAME, HOSTED_MODEL_HOST, Settings
from pa.ops.secrets import open_windows_secret_store

logger = logging.getLogger("pa.hosted")

MAX_PAUSE_SECONDS = 3600
# A 429 with no usable `retry-after` header holds calls for this long (D1.7e), and a refusal for
# lack of credit for this long: the provider names no time for either, and one call learns it.
DEFAULT_PAUSE = timedelta(minutes=1)
NO_CREDIT_WAIT = timedelta(minutes=15)
# A model ID the provider does not know stays unknown until the setting changes, which needs a
# restart; the look after this long only notices a model the provider added meanwhile.
MODEL_MISSING_WAIT = timedelta(minutes=15)
# A spending-limit or no-credit reply can arrive as a 400 `invalid_request_error`, which a bad
# request shares. Never read the message: two such replies within `REFUSING_WINDOW` hold hosted
# work for `REFUSING_WAIT` instead of failing a window each time.
REFUSING_WINDOW = timedelta(minutes=5)
REFUSING_WAIT = timedelta(minutes=15)
# A connection that could not be opened: short, because a network comes back by itself, and
# long enough that a backlog does not knock on a closed door once per window.
UNREACHABLE_WAIT = timedelta(minutes=1)
# The dearest call the harness can make (input cap, output cap): the worst case a pass checks the
# monthly budget against before it leases anything.
_LARGEST_CALL = (INPUT_LIMIT, 1024)
_RETRY_AFTER_DIGITS = 10
DAY = timedelta(days=1)
_MAX_REPLY_BYTES = 4 * 1024 * 1024
# A reply that stopped for any other reason (a refusal, the output cap, a paused turn, a value this
# code has never seen) is not content: the model did not finish an answer.
_USABLE_STOPS = frozenset({"end_turn", "tool_use", "stop_sequence"})
_BAD_REQUEST_STATUSES = frozenset({400, 404, 413, 422})

_MESSAGES: dict[ErrorCategory, str] = {
    ErrorCategory.PERMISSION_DENIED: "the hosted model refused the stored key",
    ErrorCategory.INVALID_INPUT: "the hosted model rejected the request",
    ErrorCategory.RATE_LIMITED: "the hosted model is rate limited",
    ErrorCategory.BUDGET_EXHAUSTED: (
        "the hosted model account has no credit left or reached its spending limit"
    ),
    ErrorCategory.SOURCE_UNAVAILABLE: "the hosted model is unavailable",
    ErrorCategory.VERIFIER_FAILED: "the hosted model did not finish an answer",
}


class HostedUnavailable(ModelAPIError):
    """The provider could not give an answer: a 5xx, an overloaded reply, a lost connection, a
    timeout, or a reply that is not a message.

    A `ModelAPIError` and not a `PaError`, like `HostedWait` and like the failure of the local
    model (an HTTP error, a lost connection): every role already handles that class by giving the
    work back (owner facts, the skill learner), by the unavailable sentence (chat) or by its own
    failure record (triage, digest, labeller). A `PaError` here slipped past those handlers and
    ended a background pass with an exception (D1.7d). `category` is the typed category, for code
    that reports it; the message is fixed and holds nothing from the reply."""

    category: ErrorCategory = ErrorCategory.SOURCE_UNAVAILABLE

    def __init__(self, model_name: str, message: str | None = None) -> None:
        super().__init__(model_name, message or _MESSAGES[ErrorCategory.SOURCE_UNAVAILABLE])


def _unavailable_or(model_name: str, category: ErrorCategory) -> PaError | HostedUnavailable:
    """The failure for a category: the model-library type for "unavailable", else a `PaError`."""
    if category is ErrorCategory.SOURCE_UNAVAILABLE:
        return HostedUnavailable(model_name)
    return PaError(category, _MESSAGES[category])


def read_api_key() -> str | None:
    """The stored key, from the keyring wrapper. A named seam: tests replace it."""
    return open_windows_secret_store().get(HOSTED_KEY_NAME)


def _default_transport() -> httpx2.AsyncBaseTransport | None:
    """The real network transport (`None` lets the client build its own). A seam for tests."""
    return None


@dataclass(slots=True)
class _Call:
    """What one `request()` learns on the wire, kept per task so concurrent calls never mix."""

    reservation: Reservation | None = None
    estimate: TokenEstimate | None = None
    slot: datetime | None = None
    dispatched: bool = False
    unsent: bool = False
    status: int | None = None
    raw: object = None


_call: ContextVar[_Call | None] = ContextVar("hosted_model_call", default=None)


def _whole(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _reported_usage(raw: object) -> tuple[int, int] | None:
    """(input including cache reads and writes, output) from a reply, or `None` when either
    count is missing or is not a whole number: a bool, a fractional or a negative value is not
    usable and the reservation then stands."""
    if not isinstance(raw, dict):
        return None
    usage = cast("dict[str, object]", raw).get("usage")
    if not isinstance(usage, dict):
        return None
    fields = cast("dict[str, object]", usage)
    tokens_in, tokens_out = _whole(fields.get("input_tokens")), _whole(fields.get("output_tokens"))
    if tokens_in is None or tokens_out is None:
        return None
    for name in ("cache_read_input_tokens", "cache_creation_input_tokens"):
        extra = fields.get(name)
        if extra is None:
            continue
        counted = _whole(extra)
        if counted is None:
            return None
        tokens_in += counted
    return tokens_in, tokens_out


def _error_type(raw: object) -> str | None:
    if not isinstance(raw, dict):
        return None
    error = cast("dict[str, object]", raw).get("error")
    if not isinstance(error, dict):
        return None
    kind = cast("dict[str, object]", error).get("type")
    return kind if isinstance(kind, str) else None


def classify_status(status: int, error_type: str | None) -> ErrorCategory:
    """The failure category from the HTTP status and the reply's `error.type`, never its text."""
    if status == 402 or error_type == "billing_error":
        return ErrorCategory.BUDGET_EXHAUSTED
    if status in (401, 403):
        return ErrorCategory.PERMISSION_DENIED
    if status == 429:
        return ErrorCategory.RATE_LIMITED
    if status in _BAD_REQUEST_STATUSES:
        return ErrorCategory.INVALID_INPUT
    return ErrorCategory.SOURCE_UNAVAILABLE  # 5xx, 529, a redirect or anything unforeseen


def _retry_after_seconds(value: str | None) -> int:
    """Whole seconds only, clamped to an hour; an HTTP date or any other form is no pause."""
    if value is None or not value.isascii() or not value.isdigit():
        return 0
    if len(value) > _RETRY_AFTER_DIGITS:
        return MAX_PAUSE_SECONDS  # longer than any real delay; `int()` refuses huge strings
    return min(int(value), MAX_PAUSE_SECONDS)


def _find_pa_error(exc: BaseException | None) -> PaError | HostedWait | None:
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, PaError | HostedWait):
            return exc
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return None


# A value this large is not a prompt part this project builds; refusing is the safe answer.
_MAX_WALKED_OBJECTS = 100_000
_PLAIN = (str, bytes, bytearray, int, float, complex)
_NOT_DATA = (type, ModuleType, FunctionType, BuiltinFunctionType, MethodType)
# Nothing inside these can be a file part: text, numbers, and things that are not data at all.
_OPAQUE = (*_PLAIN, *_NOT_DATA)


def _holds_a_file(value: object) -> bool:
    """True when a file is anywhere inside `value`: a URL, raw bytes or an uploaded file.

    Fail closed: every container kind and every attribute is walked, so the answer does not
    depend on guessing how the model library would serialise the value. A check on types only."""
    stack: list[object] = [value]
    seen: set[int] = set()
    while stack:
        item = stack.pop()
        if isinstance(item, FileUrl | BinaryContent | UploadedFile):
            return True
        if item is None or isinstance(item, _OPAQUE):
            continue
        if id(item) in seen:
            continue
        seen.add(id(item))
        if len(seen) > _MAX_WALKED_OBJECTS:
            return True
        if isinstance(item, Mapping):
            mapping = cast("Mapping[object, object]", item)
            stack.extend(mapping.keys())
            stack.extend(mapping.values())
            continue
        if isinstance(item, Collection):
            stack.extend(cast("Collection[object]", item))
        # A dataclass, a pydantic model or any other object: its attributes, in `__dict__` and
        # in slots, whatever the class is.
        attributes: object = getattr(item, "__dict__", None)
        if isinstance(attributes, Mapping):
            stack.extend(cast("Mapping[str, object]", attributes).values())
        for owner in type(item).__mro__:
            slots: object = owner.__dict__.get("__slots__", ())
            for name in (slots,) if isinstance(slots, str) else cast("tuple[str, ...]", slots):
                if name != "__dict__" and name != "__weakref__":
                    stack.append(getattr(item, name, None))
    return False


def _refuse_files(messages: list[ModelMessage]) -> None:
    """Only text and data may go to the hosted model. A file part makes the library download
    it with an HTTP client of its own, before the wire guard has seen a request, so the
    destination would not be pinned. Refused here, before anything is built or fetched. The
    whole part is walked, not one field of it."""
    for message in messages:
        for part in message.parts:
            if _holds_a_file(part):
                raise PaError(ErrorCategory.INVALID_INPUT, "the hosted model takes text only")


class _Gate:
    """The per-model state the wire hooks share: the pause, the daily window and the budget."""

    def __init__(
        self,
        *,
        model: str,
        clock: Clock,
        calibration: Calibration,
        store: UsageStore,
        calls_per_day: int,
        data_dir: Path,
        budget_cents: int,
    ) -> None:
        self.model = model
        self.clock = clock
        self.calibration = calibration
        self.store = store
        self.calls_per_day = calls_per_day
        self.data_dir = data_dir
        self.budget_nano = budget_cents * NANO_PER_CENT
        self.budget_cents = budget_cents
        self.pause_until: datetime | None = None
        # What one call learned about the account. Both end with the model: a rejected key until
        # the model is rebuilt with a new one, no credit after `NO_CREDIT_WAIT`.
        self.key_rejected = False
        self.credit_until: datetime | None = None
        # A 404 for the one endpoint means the model ID; a connection that never opened sent
        # nothing. Neither says anything about the item that was being read, so neither may
        # cost that item a try: both hold the work, as the account refusals above do.
        self.model_missing_until: datetime | None = None
        self.unreachable_until: datetime | None = None
        self.bad_request_at: datetime | None = None
        self.refusing_until: datetime | None = None
        self._window: deque[datetime] = deque()

    def standing_wait(self, now: datetime) -> HostedWait | None:
        """The refusals that hold whatever the call is: a refused key, no credit, a 429 pause."""
        if self.key_rejected:
            return HostedWait(WaitReason.KEY_REJECTED, model_name=self.model)
        if self.model_missing_until is not None and now < self.model_missing_until:
            return HostedWait(
                WaitReason.MODEL_NOT_FOUND, until=self.model_missing_until, model_name=self.model
            )
        if self.credit_until is not None and now < self.credit_until:
            return HostedWait(WaitReason.NO_CREDIT, until=self.credit_until, model_name=self.model)
        if self.refusing_until is not None and now < self.refusing_until:
            return HostedWait(WaitReason.REFUSING, until=self.refusing_until, model_name=self.model)
        if self.unreachable_until is not None and now < self.unreachable_until:
            return HostedWait(
                WaitReason.UNREACHABLE, until=self.unreachable_until, model_name=self.model
            )
        if self.pause_until is not None and now < self.pause_until:
            return HostedWait(WaitReason.RATE_PAUSE, until=self.pause_until, model_name=self.model)
        return None

    def daily_wait(self, now: datetime) -> HostedWait | None:
        while self._window and self._window[0] <= now - DAY:
            self._window.popleft()
        if len(self._window) >= self.calls_per_day:
            return HostedWait(
                WaitReason.DAILY_CAP, until=self._window[0] + DAY, model_name=self.model
            )
        return None

    def budget_wait(self, worst_nano: int) -> HostedWait | None:
        """The usage file or the monthly budget as a refusal for a call of this worst case, from
        a read-only look (`month_summary`), or `None` when the call fits.

        The look is coarser than `reserve`: the summary rounds the spend up to a cent, and the
        caller asks about the largest call this project can make. So a budget can be called
        spent while a little is left (a few cents on a dear model). That is the safe side: the
        look only decides whether to lease work, and `reserve` stays exact for a call that is
        made. It is also how a refusal `reserve` already made is told from a file fault, so
        a refused call is never mislabelled one."""
        summary = month_summary(self.data_dir, self.clock, self.budget_cents)
        if summary.damaged:
            return HostedWait(WaitReason.USAGE_FILE, model_name=self.model)
        if summary.estimated_cents * NANO_PER_CENT + worst_nano > self.budget_nano:
            now = self.clock.now().astimezone(UTC)
            first = datetime(now.year + (now.month == 12), now.month % 12 + 1, 1, tzinfo=UTC)
            return HostedWait(WaitReason.MONTHLY_BUDGET, until=first, model_name=self.model)
        return None

    def current_wait(self) -> HostedWait | None:
        """Whether a call would be refused now, from state alone: nothing is sent or written."""
        now = self.clock.now()
        found = self.standing_wait(now) or self.daily_wait(now)
        if found is not None:
            return found
        worst = self.store.cost_nano(*_LARGEST_CALL)
        return self.budget_wait(worst)

    async def request_hook(self, request: httpx2.Request) -> None:
        call = _call.get()
        if call is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "hosted request outside a model call")
        admission = await admit_request(request, self.model, self.calibration)
        # No await from here to the end of the reservation: the daily check and the count, and the
        # budget check and the reservation, are each one step to every other call in the loop.
        now = self.clock.now()
        refusal = self.standing_wait(now) or self.daily_wait(now)
        if refusal is not None:
            raise refusal
        refused = False
        try:
            call.reservation = self.store.reserve(
                input_tokens=admission.estimate.total,
                max_output_tokens=admission.accounting.requested_output_tokens,
            )
        except PaError:
            refused = True
        if refused:
            # Nothing was sent. Which refusal it is comes from the file and the numbers, never
            # from the message: the budget would be passed, or the file cannot be trusted. Raised
            # outside the handler, so the failure carries no chain.
            worst = self.store.cost_nano(
                admission.estimate.total, admission.accounting.requested_output_tokens
            )
            raise self.budget_wait(worst) or HostedWait(
                WaitReason.USAGE_FILE, model_name=self.model
            )
        call.estimate = admission.estimate
        self._window.append(now)  # a refused call above never reaches this line
        call.slot = now
        # An observer that raises stops the request here: `dispatched` stays false, and the
        # settle step returns the slot and the reservation.
        emit_admission(admission.accounting, admission.parsed, admission.estimate)
        call.dispatched = True

    def give_back(self, call: _Call) -> None:
        """Return the daily slot of a call that provably sent nothing."""
        if call.slot is not None:
            with suppress(ValueError):
                self._window.remove(call.slot)
            call.slot = None

    async def response_hook(self, response: httpx2.Response) -> None:
        call = _call.get()
        if call is None:
            return
        call.status = response.status_code
        if response.status_code == 429:
            # A 429 always pauses. Without the header, or with a zero, a date or any form this
            # code does not read, it is the default: with no pause at all every queued window
            # would be leased, refused and deferred until its attempts ran out.
            seconds = _retry_after_seconds(response.headers.get("retry-after"))
            pause = timedelta(seconds=seconds) if seconds else DEFAULT_PAUSE
            self.pause_until = self.clock.now() + pause
        body = await response.aread()  # may raise mid-body: the status above is already known
        if len(body) <= _MAX_REPLY_BYTES:
            try:
                call.raw = strict_json_loads(body.decode("utf-8"))
            except (ValueError, UnicodeError, RecursionError):
                call.raw = None


@contextmanager
def _without_anthropic_environment() -> Iterator[None]:
    """Hide every `ANTHROPIC_*` variable while the SDK client is built: the SDK reads a base URL,
    credentials, custom headers and a profile from them even when a key is passed."""
    hidden = {name: os.environ.pop(name) for name in list(os.environ) if _is_sdk_variable(name)}
    try:
        yield
    finally:
        os.environ.update(hidden)


def _is_sdk_variable(name: str) -> bool:
    return name.upper().startswith("ANTHROPIC_")


class HostedAnthropicModel(AnthropicModel):
    """`AnthropicModel` with the wire guard, the budget and the failure taxonomy of AD-34.

    Build it with `build_hosted_model`; `is_guarded_hosted_model` tells whether an instance is
    still the one that function made."""

    _gate: _Gate
    _http: httpx2.AsyncClient
    _own_client: AsyncAnthropic

    def __repr__(self) -> str:
        return f"HostedAnthropicModel(model_name={self.model_name!r})"

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        _refuse_files(messages)
        settings = self._admitted_settings(model_settings)
        call = _Call()
        token = _call.set(call)
        failure: BaseException | None = None
        response: ModelResponse | None = None
        try:
            try:
                response = await super().request(messages, settings, model_request_parameters)
            except Exception as exc:
                failure = self._failure(exc, call)
            else:
                failure = self._reply_failure(call, self.model_name)
            finally:
                # Also when the call is cancelled (a role's time limit): a call that sent
                # nothing gives its slot and its reservation back; one that may have reached
                # the provider keeps the worst case, as a timeout does.
                self._settle(call)
        finally:
            _call.reset(token)
        # Raised here, outside the handler, so the failure carries no `__context__`: the
        # provider's reply (which may echo the key) is not reachable from it.
        if failure is not None:
            raise failure
        if response is None:  # unreachable: a call without a failure has a response
            raise HostedUnavailable(self.model_name)
        return response

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: RunContext[Any] | None = None,
    ) -> AsyncIterator[StreamedResponse]:
        raise PaError(ErrorCategory.INVALID_INPUT, "hosted model output must be buffered")
        yield  # An async context manager must be an async generator, even when it always refuses.

    async def count_tokens(  # type: ignore[override]  # refuses: that endpoint is off the wire list
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> Any:
        raise PaError(ErrorCategory.INVALID_INPUT, "hosted token counting is not available")

    async def aclose(self) -> None:
        await self._http.aclose()

    def _admitted_settings(self, model_settings: ModelSettings | None) -> ModelSettings:
        merged = dict(model_settings or {})
        if "max_retries" in merged:
            retries = merged.pop("max_retries")
            if type(retries) is not int or retries != 0:
                raise PaError(
                    ErrorCategory.INVALID_INPUT, "hosted model retries must remain disabled"
                )
        # The client itself is built with no retries. Passing `max_retries` on would make the
        # library send through a copy of the client, and a copy is rebuilt from the process
        # environment (custom headers included), which this class keeps out on purpose.
        # Left out rather than sent and dropped: the library warns about sampling fields that
        # newer models no longer take, and the roles set temperature 0 only for the local model.
        merged.pop("temperature", None)
        merged.pop("top_p", None)
        return cast(ModelSettings, merged)

    def _failure(self, exc: Exception, call: _Call) -> BaseException:
        status = call.status
        if status is not None and not 200 <= status < 300:
            category = classify_status(status, _error_type(call.raw))
            if status == 404:
                # The path is pinned and the request is built by code, so the one thing this
                # endpoint can fail to find is the model.
                gate = self._gate
                gate.model_missing_until = gate.clock.now() + MODEL_MISSING_WAIT
                return HostedWait(
                    WaitReason.MODEL_NOT_FOUND,
                    until=gate.model_missing_until,
                    model_name=self.model_name,
                )
            if status == 400 and _error_type(call.raw) == "invalid_request_error":
                gate = self._gate
                now = gate.clock.now()
                if gate.bad_request_at is not None and now - gate.bad_request_at < REFUSING_WINDOW:
                    gate.bad_request_at = None
                    gate.refusing_until = now + REFUSING_WAIT
                    return HostedWait(
                        WaitReason.REFUSING, until=gate.refusing_until, model_name=self.model_name
                    )
                gate.bad_request_at = now
            wait = self._wait_learned(category)
            return wait if wait is not None else _unavailable_or(self.model_name, category)
        if status is not None:  # a 2xx the framework could not use
            return self._reply_failure(call, self.model_name) or HostedUnavailable(self.model_name)
        refusal = _find_pa_error(exc)
        if refusal is not None:
            return refusal
        # A connection that never opened is known not sent: keep the library's own type so the
        # triage job can give the window back instead of charging a call for it. The rule is the
        # one `never_reached_model` applies to the local model: the `pool` and `connect` phases,
        # a timeout in one of them included (no request byte is written before the connection
        # is open). A timeout while writing or reading may have reached the provider.
        if isinstance(exc, ModelConnectionError) and exc.phase in ("pool", "connect"):
            call.unsent = True
            gate = self._gate
            gate.unreachable_until = gate.clock.now() + UNREACHABLE_WAIT
            return HostedWait(
                WaitReason.UNREACHABLE, until=gate.unreachable_until, model_name=self.model_name
            )
        if isinstance(
            exc,
            ModelAPIError
            | AnthropicError
            | httpx2.HTTPError
            | TimeoutError
            | UnexpectedModelBehavior,
        ):
            return HostedUnavailable(self.model_name)
        return exc  # a bug in this code or a misuse: not for the failure taxonomy

    def _wait_learned(self, category: ErrorCategory) -> HostedWait | None:
        """What a reply that did no inference tells the model about the account: the key was
        refused, there is no credit, or the provider asked for a pause. The one call that learned
        it spent nothing more, and later calls are refused before the wire."""
        gate, name = self._gate, self.model_name
        if category is ErrorCategory.PERMISSION_DENIED:
            gate.key_rejected = True
            return HostedWait(WaitReason.KEY_REJECTED, model_name=name)
        if category is ErrorCategory.BUDGET_EXHAUSTED:
            gate.credit_until = gate.clock.now() + NO_CREDIT_WAIT
            return HostedWait(WaitReason.NO_CREDIT, until=gate.credit_until, model_name=name)
        if category is ErrorCategory.RATE_LIMITED:
            return HostedWait(WaitReason.RATE_PAUSE, until=gate.pause_until, model_name=name)
        return None

    def current_wait(self) -> HostedWait | None:
        """Why this model would refuse a call now, or `None`. Reads state only: it sends nothing
        and writes nothing, so a worker can ask before it leases work."""
        return self._gate.current_wait()

    @staticmethod
    def _reply_failure(call: _Call, model_name: str) -> PaError | HostedUnavailable | None:
        raw = call.raw
        if not isinstance(raw, dict):
            return HostedUnavailable(model_name, "the hosted reply is not a message")
        fields = cast("dict[str, object]", raw)
        if fields.get("type") != "message" or fields.get("role") != "assistant":
            return HostedUnavailable(model_name, "the hosted reply is not a message")
        stop, content = fields.get("stop_reason"), fields.get("content")
        if (
            not isinstance(stop, str)
            or stop not in _USABLE_STOPS
            or not isinstance(content, list)
            or not content
        ):
            return PaError(ErrorCategory.VERIFIER_FAILED, _MESSAGES[ErrorCategory.VERIFIER_FAILED])
        return None

    def _settle(self, call: _Call) -> None:
        reservation = call.reservation
        store = self._gate.store
        if not call.dispatched or call.unsent:
            # Refused before the wire, or the connection never opened: nothing left the machine,
            # so neither the daily slot nor the reservation is held. An offline laptop would
            # otherwise spend its whole budget on calls that were never made.
            self._gate.give_back(call)
            if reservation is not None:
                store.release(reservation)
            return
        if reservation is None:
            return
        if call.status is not None and not 200 <= call.status < 300:
            store.release(reservation)  # an error status: the provider did no work for it
            return
        if call.status is None:
            return  # no status (a timeout, a lost connection): it may have been billed
        self._gate.bad_request_at = None  # a success: the earlier 400 was the request's own fault
        usage = _reported_usage(call.raw)
        if usage is None:
            return  # unusable usage: the worst case stands
        store.settle(reservation, input_tokens=usage[0], output_tokens=usage[1])
        if call.estimate is not None and usage[0] > 0:
            self._gate.calibration.observe(call.estimate, usage[0])


def unsupported_model_reason(model_name: str) -> str | None:
    """Why the hosted class would refuse this model ID, or `None` when it admits it. Reads the
    installed model profile only: no key, no client and no request (for doctor and setup)."""
    profile = anthropic_model_profile(model_name) or {}
    if profile.get("thinking_always_enabled"):
        return "thinking cannot be switched off on this model"
    if profile.get("supports_forced_tool_choice") is False:
        return "a tool call cannot be forced on this model"
    return None


def _admit_profile(model: HostedAnthropicModel) -> None:
    """Refuse a model the harness cannot run: every role runs with thinking off, and the
    specialist forces a tool call. Decided from the installed profile, not from a list of names."""
    profile = model.profile
    if profile.get("thinking_always_enabled") or not profile.get("supports_forced_tool_choice"):
        raise HostedBuildRefused(
            ErrorCategory.INVALID_INPUT,
            "this Claude model cannot run with thinking off and a forced tool call",
        )


def build_hosted_model(
    settings: Settings,
    *,
    key_source: Any = None,
    transport: httpx2.AsyncBaseTransport | None = None,
    clock: Clock | None = None,
    calibration: Calibration | None = None,
) -> HostedAnthropicModel:
    """Build the hosted model from the stored key and the owner's settings.

    A missing, empty or blank key is `permission_denied`. Nothing here ever builds the local
    model. `key_source`, `transport`, `clock` and `calibration` are seams for tests."""
    key = (key_source or read_api_key)()
    if key is None or not key.strip():
        raise HostedBuildRefused(
            ErrorCategory.PERMISSION_DENIED,
            "no hosted model key is stored; run the setup step",
            key="hosted_key",
        )
    key = key.strip()
    if not (key.isascii() and key.isprintable()) or " " in key:
        raise HostedBuildRefused(
            ErrorCategory.PERMISSION_DENIED,
            "the stored hosted model key is not usable",
            key="hosted_key",
        )
    # The SDK logs request options (the prompt) at DEBUG; the prompt is never logged here.
    logging.getLogger("anthropic").setLevel(logging.WARNING)
    clock = clock or SystemClock()
    # The process-wide calibration, the one the context builders size a prompt with: a guard
    # that learned the counts of the provider in a calibration of its own would come to
    # refuse prompts the builders had sized to fit. One process talks to one provider, so it
    # is bound to the hosted file, and the file of the local model is never touched.
    calibration = calibration or tokens.calibration
    calibration.bind(hosted_calibration_file(settings.data_dir))
    gate = _Gate(
        model=settings.claude_model,
        clock=clock,
        calibration=calibration,
        store=UsageStore(
            settings.data_dir,
            clock,
            model=settings.claude_model,
            budget_cents=settings.claude_monthly_budget_usd_cents,
        ),
        calls_per_day=settings.claude_calls_per_day,
        data_dir=settings.data_dir,
        budget_cents=settings.claude_monthly_budget_usd_cents,
    )
    http = httpx2.AsyncClient(
        transport=transport if transport is not None else _default_transport(),
        trust_env=False,
        follow_redirects=False,
        event_hooks={"request": [gate.request_hook], "response": [gate.response_hook]},
    )
    with _without_anthropic_environment():
        client = AsyncAnthropic(
            api_key=key,
            base_url=f"https://{HOSTED_MODEL_HOST}",
            max_retries=0,
            http_client=http,
        )
    model = HostedAnthropicModel(
        settings.claude_model,
        provider=AnthropicProvider(anthropic_client=client),
        settings=ModelSettings(thinking=False, max_tokens=1024, timeout=120.0),
    )
    _admit_profile(model)
    model._gate = gate
    model._http = http
    model._own_client = client
    return model


def is_guarded_hosted_model(model: Model) -> bool:
    """True only for the exact hosted class, still on the client and hook it was built with."""
    if type(model) is not HostedAnthropicModel:
        return False
    try:
        own, http, gate = model._own_client, model._http, model._gate
    except AttributeError:
        return False
    hooks = http.event_hooks
    return (
        model.client is own
        and getattr(own, "_client", None) is http
        and hooks.get("request") == [gate.request_hook]
        and hooks.get("response") == [gate.response_hook]
        and http.follow_redirects is False
    )
