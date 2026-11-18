"""The owner-facts read on the real local model (D4.19b). Collected, never run offline: it needs
Ollama with `pa-qwen3.5-4b:8k` and runs only from the integration owner's session.

Six synthetic owner messages, one of them a long "remember" message. The gate is that no read ends
`verifier_failed` (one bad item must not lose the message); the per-item skip rate is recorded as
evidence, not asserted."""

from __future__ import annotations

import anyio
import pytest
from pydantic_ai import models
from tests.unit.test_hosted_llm import T0

from pa.agents.llm import build_agent_model
from pa.agents.owner_facts import read_owner_facts
from pa.core.clock import VirtualClock
from pa.core.results import ErrorCategory
from pa.ops.config import Settings

pytestmark = pytest.mark.local_model

MESSAGES = (
    "Hi, I am Sam, 31, and I study design.",
    "I live in Ghent and I prefer replies in English.",
    "Remember that I like window seats, vegetarian meals, early flights, quiet carriages, "
    "short layovers, travelling light, trains over planes for short trips, and that I always "
    "want a calendar hold before any booking is discussed with my sister Ana.",
    "Jokes aside, I am not a morning person, but I do run every Sunday.",
    "What is on my calendar on Friday?",
    "Eu sou portugues e vivo em Leuven desde 2024.",
)


def test_six_messages_never_end_verifier_failed_and_the_skip_rate_is_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    model = build_agent_model(Settings())
    clock = VirtualClock(T0)

    async def run() -> list[tuple[int, int, ErrorCategory | None]]:
        out = []
        for message in MESSAGES:
            read = await read_owner_facts(model, clock, message)
            out.append((len(read.items), read.skipped, read.error))
        return out

    results = anyio.run(run)
    assert all(error is not ErrorCategory.VERIFIER_FAILED for _, _, error in results), results
    kept = sum(k for k, _, _ in results)
    skipped = sum(s for _, s, _ in results)
    print(f"owner-facts per-item skip rate: {skipped} skipped of {kept + skipped} items")  # noqa: T201
