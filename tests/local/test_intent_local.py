"""The real local model as the `intent` role (D4.12).

Never offline CI. The integration owner runs it, one at a time (single GPU):
`uv run pytest -m local_model -k intent_local -s`.

Ten synthetic owner messages, English and Portuguese, go through `classify_intent` exactly as the
ask step sends them: one tool-free, thinking-off call on the admitted local client, validated by
code. At least eight must come back with the expected label. The confusion table (expected label
against what code accepted, with a clarification or an error shown as such) is printed whatever
the result, so a miss can be read and the card tuned. A request that is refused for its size, or
whose answer is unusable, counts as a miss; nothing is retried.
"""

from __future__ import annotations

import sys
from collections import Counter
from datetime import UTC, datetime

import pytest
from pydantic_ai import models

from pa.agents.intent import IntentLabel, classify_intent
from pa.agents.llm import build_agent_model
from pa.core.clock import ModelReplayClock
from pa.ops.config import Settings

pytestmark = [pytest.mark.local_model, pytest.mark.anyio]

SENT_AT = datetime(2026, 10, 28, 8, 30, tzinfo=UTC)  # 09:30 in Brussels
MINIMUM_CORRECT = 8

CASES: tuple[tuple[str, IntentLabel], ...] = (
    ("remind me to call the dentist Friday at 10", IntentLabel.CREATE_TASK),
    ("lembra-me de pagar a renda amanhã às 9", IntentLabel.CREATE_TASK),
    ("accept that task", IntentLabel.DECIDE_TASK),
    ("aceita a segunda tarefa", IntentLabel.DECIDE_TASK),
    ("mark the report as done", IntentLabel.COMPLETE_TASK),
    ("já terminei o relatório", IntentLabel.COMPLETE_TASK),
    ("move my 3pm to 4pm", IntentLabel.CALENDAR_CHANGE),
    ("pausa o calendário", IntentLabel.PAUSE),
    ("what is the reminder for the dentist?", IntentLabel.QUESTION),
    ("send an email to Ana saying I will be late", IntentLabel.UNSUPPORTED),
)


async def test_the_real_model_classifies_ten_owner_phrasings_in_english_and_portuguese(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    # BaseSettings supports _env_file; its synthesized signature omits that private option.
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    model = build_agent_model(settings)
    clock = ModelReplayClock(SENT_AT)

    confusion: Counter[tuple[str, str]] = Counter()
    correct = 0
    for text, expected in CASES:
        result = await classify_intent(model, clock, text)
        if result.intent is not None:
            got = result.intent.label.value
        elif result.clarify is not None:
            got = f"clarify:{result.clarify.value}"
        else:
            got = f"error:{result.error.value if result.error else 'none'}"
        confusion[(expected.value, got)] += 1
        if got == expected.value:
            correct += 1
        assert result.model_calls <= 1
        assert result.episode is None or result.episode.active_ms_used <= 120_000

    lines = ["", "intent confusion (expected -> got): count"]
    for (expected_label, got_label), n in sorted(confusion.items()):
        mark = "ok  " if expected_label == got_label else "MISS"
        lines.append(f"  {mark} {expected_label:16} -> {got_label:28} {n}")
    lines.append(f"intent correct: {correct}/{len(CASES)} (minimum {MINIMUM_CORRECT})")
    with capsys.disabled():
        sys.stdout.write("\n".join(lines) + "\n")

    assert correct >= MINIMUM_CORRECT
