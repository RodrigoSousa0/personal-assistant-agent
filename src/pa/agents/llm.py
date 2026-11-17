"""Construct the fixed local model with final-wire admission and no hidden retries.

The profile preserves provider capabilities while explicitly passing thinking and max_tokens
through to Ollama. All model requests still pass the offline test guard in Pydantic AI.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from openai import APIConnectionError, AsyncOpenAI, DefaultAsyncHttpxClient
from pydantic_ai import ModelSettings, RunContext
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.models.ollama import OllamaModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.providers.ollama import OllamaProvider

from pa.agents.hosted_wait import HostedWait, LateHostedModel, wait_of
from pa.agents.request_guard import check_response_usage, request_hook, track_estimates
from pa.agents.tokens import calibration, calibration_file
from pa.core.results import ErrorCategory, PaError
from pa.ops.config import ModelProvider, Settings

# Ollama ignores the key, but the SDK requires one.
_UNUSED_API_KEY = "ollama-local"  # pragma: allowlist secret  (not a credential)


class _AdmittedOllamaModel(OllamaModel):
    """Keep typed admission failures visible across the SDK's connection-error wrapper."""

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        retries = (model_settings or {}).get(
            "max_retries", (self.settings or {}).get("max_retries")
        )
        if type(retries) is not int or retries != 0:
            raise PaError(ErrorCategory.INVALID_INPUT, "local model retries must remain disabled")
        try:
            with track_estimates() as estimates:
                response = await super().request(messages, model_settings, model_request_parameters)
        except (APIConnectionError, ModelAPIError) as exc:
            cause = exc.__cause__
            while cause is not None:
                if isinstance(cause, PaError):
                    raise cause from None
                cause = cause.__cause__
            raise
        # The one class that reaches Ollama, so every role (triage, orchestrator, specialist,
        # skill author, labeller) passes this check. Offline FunctionModel and TestModel report
        # synthetic usage and never reach it: the tripwire judges only provider-reported usage.
        check_response_usage(
            estimates[-1] if estimates else None,
            response.usage.input_tokens,
            response.usage.output_tokens,
        )
        return response

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: RunContext[Any] | None = None,
    ) -> AsyncIterator[StreamedResponse]:
        raise PaError(ErrorCategory.INVALID_INPUT, "local model output must be buffered")
        yield  # An async context manager must be an async generator, even when it always refuses.


def is_guarded_model(model: Model) -> bool:
    """True for the admitted local model (request guard, no retries, no streaming) or an offline
    test model. A hand-built OllamaModel would reach Ollama without the wire guard."""
    if isinstance(model, (_AdmittedOllamaModel, FunctionModel, TestModel)):
        return True
    # A hosted model can only exist once its module is loaded, so the default provider never
    # imports it (or the SDK) just to answer this.
    if type(model) is LateHostedModel:
        # Empty, it can send nothing. Built, it is guarded only if what it holds is.
        inner = model.inner
        return inner is None or is_guarded_model(inner)
    hosted = sys.modules.get("pa.agents.hosted_llm")
    return hosted is not None and hosted.is_guarded_hosted_model(model)


def is_real_model(model: Model) -> bool:
    """True for a guarded model that reaches a real model (the local Ollama model or the hosted
    one), False for an offline test model. Behaviour that only makes sense with a real model
    (the voice, D4.18) asks this, so a scripted test keeps the text code wrote."""
    return is_guarded_model(model) and not isinstance(model, (FunctionModel, TestModel))


def model_wait(model: Model) -> HostedWait | None:
    """Why this model would refuse a call now (`HostedWait`), or `None` when it takes calls.

    Provider-neutral and read-only: nothing is sent. A model that can wait says so with a
    `current_wait()` method (the hosted class and `LateHostedModel`); the local and the offline
    test models have none and never wait. A worker asks before it leases work, so a closed door
    spends no attempt."""
    return wait_of(model)


async def close_agent_model(model: Model) -> None:
    """Close the HTTP client of whichever admitted model `build_agent_model` returned."""
    if isinstance(model, OllamaModel):
        await model.client.close()
        return
    if isinstance(model, LateHostedModel):
        await model.aclose()
        return
    hosted = sys.modules.get("pa.agents.hosted_llm")
    if hosted is not None and type(model) is hosted.HostedAnthropicModel:
        await model.aclose()  # pyright: ignore[reportAttributeAccessIssue] - the hosted class


def bind_calibration(settings: Settings) -> None:
    """Persist the token estimator's calibration under the data folder (AD-30 section 4).

    A named seam: tests replace it so building a model never touches a real data folder."""
    calibration.bind(calibration_file(settings.data_dir))


def build_agent_model(settings: Settings) -> Model:
    """The agent model the owner chose: the local one (default) or, by opt-in, the hosted one.

    The two never back each other up (AD-34 section 2): a hosted failure is raised as it is.
    A caller that needs the local model's own attributes builds it with `build_local_model`."""
    if settings.model_provider is ModelProvider.ANTHROPIC:
        from pa.agents.hosted_llm import build_hosted_model

        return build_hosted_model(settings)
    return build_local_model(settings)


def build_local_model(settings: Settings) -> OllamaModel:
    """The local agent model, served by Ollama with the context fixed in its Modelfile."""
    bind_calibration(settings)
    client = AsyncOpenAI(
        base_url=settings.ollama_openai_url,
        api_key=_UNUSED_API_KEY,
        max_retries=0,
        # Redirects off: the SDK's client follows them by default, and the wire guard accepts
        # any loopback port, so a 3xx from whatever answers on the Ollama port would re-send
        # the whole prompt to another local listener. One request leaves, whatever the reply.
        http_client=DefaultAsyncHttpxClient(
            event_hooks={"request": [request_hook]}, trust_env=False, follow_redirects=False
        ),
    )
    provider = OllamaProvider(openai_client=client)
    profile: dict[str, object] = dict(provider.model_profile(settings.agent_model) or {})
    profile.update(supports_thinking=True, openai_chat_supports_max_completion_tokens=False)
    # The profile is the provider's TypedDict plus two known compatibility overrides.
    return _AdmittedOllamaModel(
        settings.agent_model,
        provider=provider,
        profile=profile,  # pyright: ignore[reportArgumentType] - TypedDict built from the provider dict above
        settings=role_settings(thinking=False, max_tokens=1024, timeout_s=120.0),
    )


def role_settings(*, thinking: bool, max_tokens: int, timeout_s: float) -> ModelSettings:
    """Per-call settings with explicit thinking and a caller-owned episode timeout."""
    if type(max_tokens) is not int or not 1 <= max_tokens <= 1024 or timeout_s <= 0:
        raise ValueError("max_tokens must be 1..1024 and timeout_s must be positive")
    return ModelSettings(
        thinking=thinking,
        max_tokens=max_tokens,
        temperature=0.0,
        timeout=timeout_s,
        max_retries=0,
    )
