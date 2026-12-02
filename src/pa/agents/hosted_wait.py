"""When the hosted provider is not taking calls, work waits (AD-34 sections 2 and 4, D1.7e).

A refusal that happens before any inference (the monthly budget, the daily cap, a 429 pause, no
key, a refused key, no credit, a usage file that cannot be trusted) says nothing about the item
that met it. `HostedWait` carries the reason and, when time ends it, the instant. The workers ask
`model_wait` before they lease anything, and `never_reached_model` treats a raised `HostedWait`
as a call that never left, so a window is neither failed nor consumed by a closed door.

This module must not import the Anthropic SDK: the default provider loads it (through `llm`)
without ever loading the hosted class. `LateHostedModel` takes the builder as a callable for that
reason.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, cast

from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.models import Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.models.wrapper import WrapperModel

from pa.core.clock import Clock
from pa.core.results import ErrorCategory, PaError

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from pydantic_ai import ModelSettings, RunContext
    from pydantic_ai.messages import ModelMessage, ModelResponse


class WaitReason(StrEnum):
    MONTHLY_BUDGET = "monthly_budget"
    DAILY_CAP = "daily_cap"
    RATE_PAUSE = "rate_pause"
    NO_KEY = "no_key"
    KEY_REJECTED = "key_rejected"
    NO_CREDIT = "no_credit"
    USAGE_FILE = "usage_file"
    MODEL_NOT_FOUND = "model_not_found"
    UNREACHABLE = "unreachable"
    REFUSING = "refusing"


# The sentence the owner reads for each reason: a key of `pa.channel.fallback_text.FALLBACK`.
FALLBACK_KEY: dict[WaitReason, str] = {
    WaitReason.MONTHLY_BUDGET: "hosted_budget",
    WaitReason.DAILY_CAP: "hosted_cap",
    WaitReason.RATE_PAUSE: "hosted_pause",
    WaitReason.NO_KEY: "hosted_key",
    WaitReason.KEY_REJECTED: "hosted_key",
    WaitReason.NO_CREDIT: "hosted_credit",
    WaitReason.USAGE_FILE: "hosted_usage",
    WaitReason.MODEL_NOT_FOUND: "hosted_model",
    WaitReason.UNREACHABLE: "hosted_unreachable",
    # The usual cause is an account limit or credit: the same advice (look in the Console).
    WaitReason.REFUSING: "hosted_credit",
}

# The category each reason had before it became a wait (D1.7a): kept so a caller that still
# sorts by `ErrorCategory` reads the same value.
CATEGORY: dict[WaitReason, ErrorCategory] = {
    WaitReason.MONTHLY_BUDGET: ErrorCategory.BUDGET_EXHAUSTED,
    WaitReason.DAILY_CAP: ErrorCategory.RATE_LIMITED,
    WaitReason.RATE_PAUSE: ErrorCategory.RATE_LIMITED,
    WaitReason.NO_KEY: ErrorCategory.PERMISSION_DENIED,
    WaitReason.KEY_REJECTED: ErrorCategory.PERMISSION_DENIED,
    WaitReason.NO_CREDIT: ErrorCategory.BUDGET_EXHAUSTED,
    WaitReason.USAGE_FILE: ErrorCategory.BUDGET_EXHAUSTED,
    WaitReason.MODEL_NOT_FOUND: ErrorCategory.INVALID_INPUT,
    WaitReason.UNREACHABLE: ErrorCategory.SOURCE_UNAVAILABLE,
    WaitReason.REFUSING: ErrorCategory.BUDGET_EXHAUSTED,
}


class HostedWait(ModelAPIError):
    """The hosted model is not taking calls and no inference ran for this one.

    `until` is an aware UTC instant, or `None` when only the owner can end the wait (store a key,
    add credit, repair the usage file). The text names a reason code only: no content, no key."""

    reason: WaitReason
    until: datetime | None
    category: ErrorCategory

    def __init__(
        self,
        reason: WaitReason,
        *,
        until: datetime | None = None,
        model_name: str = "hosted",
    ) -> None:
        self.reason = reason
        self.until = until
        self.category = CATEGORY[reason]
        super().__init__(model_name, f"the hosted model is not taking calls: {reason.value}")

    def __reduce__(self) -> tuple[Any, ...]:
        return _rebuild, (self.reason, self.until, self.model_name)


def _rebuild(reason: WaitReason, until: datetime | None, model_name: str) -> HostedWait:
    return HostedWait(reason, until=until, model_name=model_name)


class HostedBuildRefused(PaError):
    """The hosted model could not be built: no usable key, or a Claude model the class cannot run.

    `key` names the catalogue sentence (`FALLBACK`) for the owner's language, or is `None` when
    the message itself, which this code wrote and which holds nothing from outside, is what to
    show. The terminal (`pa.cli.lazy_ask`) finds this class through `sys.modules`, so it never
    loads the model libraries to tell a refusal from any other failure."""

    def __init__(self, category: ErrorCategory, message: str, *, key: str | None = None) -> None:
        super().__init__(category, message)
        self.key = key


def wait_of(model: object) -> HostedWait | None:
    """What a model says about whether it takes calls: its `current_wait()` if it has one (the
    hosted class and `LateHostedModel`), else `None`. Reads state only; nothing is sent."""
    reporter = getattr(model, "current_wait", None)
    if not callable(reporter):
        return None
    found = reporter()
    return found if isinstance(found, HostedWait) else None


RETRY_BUILD_S = 60.0


class LateHostedModel(WrapperModel):
    """The hosted model for a start with no key: it is built the first time a key is found.

    `john run` must start without a key (the owner stores it later); the passes ask
    `current_wait`, which tries to build at most once a `RETRY_BUILD_S` and answers `no_key`
    until it succeeds. `build` is the real builder (`build_hosted_model` with its seams), passed
    in so this module never imports the SDK. Any other failure of the builder than a missing or
    unusable key is a configuration fault and surfaces as it is."""

    def __init__(self, build: Callable[[], Model], clock: Clock, model_name: str) -> None:
        # `WrapperModel.__init__` needs a model; this one has none yet.
        Model.__init__(self)
        self._build = build
        self._clock = clock
        self._name = model_name
        self._inner: Model | None = None
        self._next_try: datetime | None = None
        self._fault: tuple[ErrorCategory, str] | None = None

    # `WrapperModel` is a dataclass over `wrapped`, which raises while there is no key: the
    # generated `repr` and `eq` would raise with it.
    def __repr__(self) -> str:
        return f"LateHostedModel(model_name={self._name!r}, built={self._inner is not None})"

    def __eq__(self, other: object) -> bool:
        return self is other

    def __hash__(self) -> int:
        return id(self)

    @property
    def inner(self) -> Model | None:
        return self._inner

    def current_wait(self) -> HostedWait | None:
        inner = self._ready()
        if inner is None:
            return HostedWait(WaitReason.NO_KEY, model_name=self._name)
        return wait_of(inner)

    def _ready(self) -> Model | None:
        if self._inner is not None:
            return self._inner
        if self._fault is not None:
            # The settings do not change while the process runs, so neither does this answer.
            # Raised on every look: reported once and then as `no_key` it would send the owner
            # to store a key that is already there.
            category, message = self._fault
            raise PaError(category, message)
        now = self._clock.now()
        if self._next_try is not None and now < self._next_try:
            return None
        self._next_try = now + timedelta(seconds=RETRY_BUILD_S)
        try:
            self._inner = self._build()
        except PaError as exc:
            if exc.category is not ErrorCategory.PERMISSION_DENIED:
                self._fault = (exc.category, exc.failure.message)
                raise
            return None
        return self._inner

    @property  # pyright: ignore[reportIncompatibleVariableOverride] - a property over the field
    def wrapped(self) -> Model:  # type: ignore[override]  # the model exists only once built
        inner = self._ready()
        if inner is None:
            raise HostedWait(WaitReason.NO_KEY, model_name=self._name)
        return inner

    @property
    def model_name(self) -> str:
        return self._name

    @property
    def system(self) -> str:
        return "anthropic"

    @property
    def model_id(self) -> str:
        return f"anthropic:{self._name}"

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        return await self.wrapped.request(messages, model_settings, model_request_parameters)

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: RunContext[Any] | None = None,
    ) -> AsyncIterator[StreamedResponse]:
        async with self.wrapped.request_stream(
            messages, model_settings, model_request_parameters, run_context
        ) as stream:
            yield stream

    async def aclose(self) -> None:
        closer = getattr(self._inner, "aclose", None)
        if closer is not None:
            await cast("Callable[[], Awaitable[None]]", closer)()
