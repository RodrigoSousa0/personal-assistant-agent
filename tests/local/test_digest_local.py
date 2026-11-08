"""The chat digest on the real local model (D3.21). Collected, never run offline: it needs Ollama
with `pa-qwen3.5-4b:8k` and runs only from the integration owner's session (one GPU job at a time).

Multilingual synthetic chats: Portuguese (the Christmas flagship), English, Dutch and French. The
checks are about shape and budget, not wording: one call per window inside the episode budget,
a counted prompt under the input limit, typed items that cite real messages, a person named in the
chat found as a person, and nothing longer than a short line stored."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from pydantic_ai import models
from tests.integration.memory_support import T0, build_mem_world
from tests.integration.test_body_retention import triage

from pa.agents.llm import build_agent_model
from pa.ingest.digest import DigestOutcome, digest_next_window
from pa.memory.digest import DigestKind, digest_items
from pa.ops.config import Settings

pytestmark = pytest.mark.local_model

CHATS = {
    "pt": [
        "Vens cá a casa no Natal? A Ana, a tua irmã, também vem.",
        "Sim, depois dos exames. Vejo voos amanhã.",
    ],
    "en": [
        "Dinner with Mark from work on Friday at 7pm at the Italian place?",
        "Great, I'll book it. I'm allergic to nuts, remember.",
    ],
    "nl": [
        "Zullen we zaterdag naar oma gaan? Ze woont in Gent.",
        "Ja, ik neem de trein van 10 uur.",
    ],
    "fr": [
        "Tu viens au mariage de Camille en juin ? Elle est ma cousine.",
        "Oui, je préfère les vols directs.",
    ],
}


def test_the_digest_reads_multilingual_windows_within_budget_and_keeps_short_typed_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    model = build_agent_model(Settings())
    world = build_mem_world(tmp_path, dense=False)
    for number, lines in enumerate(CHATS.values()):
        for offset, text in enumerate(lines):
            event = world.message(
                text, at=T0 + timedelta(hours=number, minutes=offset), key=f"c{number}m{offset}"
            )
            with world.store.writer.transaction() as conn:
                conn.execute(
                    "UPDATE source_events SET resource_id = ? WHERE event_id = ?",
                    (f"chat_local_{number}", event),
                )
    triage(world, T0 + timedelta(days=1))

    outcomes = []
    import anyio

    async def run() -> None:
        for _ in range(len(CHATS) * 3):
            outcome = await digest_next_window(
                world.ctx, world.store, model, world.chat.clock, frozenset(), {"chat_fixture"}
            )
            if outcome is DigestOutcome.NONE:
                break
            outcomes.append(outcome)

    anyio.run(run)

    assert outcomes and DigestOutcome.UNAVAILABLE not in outcomes
    with world.store.db.reader() as conn:
        runs = conn.execute(
            "SELECT status, model_calls, estimated_input_tokens FROM runs"
            " WHERE prompt_version LIKE 'digest-agent-%'"
        ).fetchall()
    assert runs and all(r["model_calls"] <= 1 for r in runs)
    assert all((r["estimated_input_tokens"] or 0) <= 6144 for r in runs)
    items = digest_items(world.store, world.ctx, limit=100)
    assert all(len(i.text) <= 160 and i.derived_from for i in items)
    people = {i.text.casefold() for i in items if i.kind is DigestKind.PERSON}
    # At least one named person was found. On failure, show every kept item (synthetic data) so
    # a rerun says whether people were missing or only worded differently.
    shown = sorted((i.kind.value, i.text) for i in items)
    assert people & {"ana", "mark", "camille"}, shown
    world.store.close()
