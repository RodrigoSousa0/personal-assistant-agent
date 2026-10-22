"""Model construction. Every agent gets its model from here, so tests can swap it."""

from __future__ import annotations

from pydantic_ai.models.ollama import OllamaModel
from pydantic_ai.providers.ollama import OllamaProvider

from pa.ops.config import Settings


def build_agent_model(settings: Settings) -> OllamaModel:
    """The local agent model, served by Ollama with the context fixed in its Modelfile."""
    provider = OllamaProvider(base_url=settings.ollama_openai_url)
    return OllamaModel(settings.agent_model, provider=provider)
