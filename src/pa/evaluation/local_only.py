"""Evaluation runs on the local model only (AD-34 section 5, architecture H-9).

A hosted model has no digest and its behaviour can change behind the same model ID, so a
system-under-test freeze cannot pin it and a score would not be reproducible. Every model-backed
entry point of the evaluation refuses the hosted provider here, before a model is built.
"""

from __future__ import annotations

from pa.core.results import ErrorCategory, PaError
from pa.ops.config import ModelProvider, Settings

_MESSAGE = (
    "evaluation runs on the local model only: a hosted model has no digest and can change behind "
    "the same ID (PA_MODEL_PROVIDER must be ollama)"
)


def require_local_provider_value(provider: ModelProvider) -> None:
    if provider is not ModelProvider.OLLAMA:
        raise PaError(ErrorCategory.PERMISSION_DENIED, _MESSAGE)


def require_local_provider(settings: Settings) -> None:
    """Refuse (`permission_denied`) settings that name the hosted provider."""
    require_local_provider_value(settings.model_provider)


def environment_provider() -> ModelProvider:
    """The provider the environment would select; the freeze has no `Settings` of its own."""
    # _env_file is a runtime-only pydantic-settings argument, absent from the typed signature.
    return Settings(_env_file=None).model_provider  # pyright: ignore[reportCallIssue]
