"""Model construction. Every agent gets its model from here, so tests can swap it.

Three library defaults are wrong for this project and are overridden here (checked against
pydantic-ai 2.59, openai 3.36 and Ollama 0.40.6):

- The OpenAI SDK retries a failed request twice on its own. Hidden retries are forbidden
  (AGENTS.md); the caller decides, under the episode budget, whether anything is repeated.
- The provider profile matches qwen models by name prefix only, so for `pa-qwen3.5-4b:8k` a
  `thinking` setting was silently dropped. The profile now says the model supports thinking, so
  `ModelSettings(thinking=False)` reaches Ollama as `reasoning_effort: "none"`.
- The default output cap field `max_completion_tokens` is not one Ollama 0.40.6 reads; the
  profile switches to `max_tokens`.
"""

from __future__ import annotations

from openai import AsyncOpenAI
from pydantic_ai import ModelSettings
from pydantic_ai.models.ollama import OllamaModel
from pydantic_ai.providers.ollama import OllamaProvider

from pa.ops.config import Settings

# Ollama ignores the key, but the SDK requires one.
_UNUSED_API_KEY = "ollama-local"  # pragma: allowlist secret  (not a credential)


def build_agent_model(settings: Settings) -> OllamaModel:
    """The local agent model, served by Ollama with the context fixed in its Modelfile."""
    client = AsyncOpenAI(
        base_url=settings.ollama_openai_url, api_key=_UNUSED_API_KEY, max_retries=0
    )
    provider = OllamaProvider(openai_client=client)
    profile: dict[str, object] = dict(provider.model_profile(settings.agent_model) or {})
    profile.update(supports_thinking=True, openai_chat_supports_max_completion_tokens=False)
    # The profile is a TypedDict in 2.59; this is the provider's own dict plus two known keys.
    return OllamaModel(settings.agent_model, provider=provider, profile=profile)  # pyright: ignore[reportArgumentType]


def role_settings(*, thinking: bool, max_tokens: int, timeout_s: float) -> ModelSettings:
    """Per-call settings. Thinking is always explicit (qwen3.5 thinks by default), and the
    timeout must not exceed what is left of the episode budget."""
    if max_tokens < 1 or timeout_s <= 0:
        raise ValueError("max_tokens and timeout_s must be positive")
    return ModelSettings(
        thinking=thinking,
        max_tokens=max_tokens,
        temperature=0.0,
        timeout=timeout_s,
        max_retries=0,
    )
