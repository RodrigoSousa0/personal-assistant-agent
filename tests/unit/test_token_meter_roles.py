"""S0a: every renderer and admission check uses the one shared, calibrated estimator.

A private copy of an estimator would ignore a raised calibration factor and keep its own byte
arithmetic. The lever below (a provider count above the estimate) moves the shared factors; a
role that really uses the shared estimator then reports a larger estimate for the same input.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from pydantic_ai.profiles.openai import OpenAIJsonSchemaTransformer
from tests.unit.test_ask_role import blocks, item
from tests.unit.test_prompt_compiler import _built, _compile  # pyright: ignore[reportPrivateUsage] - shared synthetic builders

from pa.agents import ask, intent, tokens, tool_slots
from pa.agents.ask import ASK_BUDGET, ChatTurn, ProfileLine, fit_prompt, render_prompt
from pa.core.models import Record
from pa.skills import learning
from pa.workflows import distill

NOW = datetime(2026, 10, 28, 9, 0, tzinfo=UTC)


class _Slots(Record):
    title: str | None = None


def _ask_estimate() -> int:
    return render_prompt("what is on tomorrow?", "en", NOW, blocks(), window=None).estimate


def _intent_estimate() -> int:
    return intent.estimate_request(intent.render_prompt("move my 3pm to 4pm"))


def _slots_estimate() -> int:
    prompt = tool_slots.render_prompt("1. read the title\n2. read the day", "add dentist", "x")
    return tool_slots.estimate_request(prompt, _Slots)


def _learning_estimate() -> int:
    return learning.admission_estimate("Adapt the procedure to these preferences. " * 10)


def _distill_estimate() -> int:
    return distill.admission_estimate(distill.LabelKind.RECORDS, ["title", "date"], [])


ROLES: dict[str, Callable[[], int]] = {
    "ask": _ask_estimate,
    "intent": _intent_estimate,
    "tool_slots": _slots_estimate,
    "learning": _learning_estimate,
    "labeller": _distill_estimate,
}


def _raise_the_factors() -> None:
    """A provider count well above the estimate for ordinary words: the Latin factor rises."""
    sample = {"messages": [{"role": "user", "content": "synthetic quarterly meeting " * 120}]}
    estimate = tokens.estimate_wire(sample)
    tokens.calibration.observe(estimate, estimate.total * 2)
    assert tokens.calibration.factor(tokens.Script.LATIN) > 1.0


@pytest.mark.parametrize("role", sorted(ROLES))
def test_the_role_follows_the_shared_calibration(role: str) -> None:
    before = ROLES[role]()
    assert before > 0
    _raise_the_factors()
    assert ROLES[role]() > before


def test_ask_uses_the_shared_helper_for_the_whole_request() -> None:
    rendered = render_prompt("what is on tomorrow?", "en", NOW, blocks(), window=None)
    schema = ask._schema()  # pyright: ignore[reportPrivateUsage] - the schema the request carries
    assert rendered.estimate == tokens.estimate_chat_request(
        ask.INSTRUCTIONS, rendered.prompt, schema=schema, name="AskAnswer"
    )


def test_intent_and_slots_use_the_shared_helper_for_the_whole_request() -> None:
    prompt = intent.render_prompt("move my 3pm to 4pm")
    schema = OpenAIJsonSchemaTransformer(intent.OwnerIntent.model_json_schema()).walk()
    assert intent.estimate_request(prompt) == tokens.estimate_chat_request(
        intent.INSTRUCTIONS, prompt, schema=schema, name="OwnerIntent"
    )
    slot_prompt = tool_slots.render_prompt("procedure", "add dentist", "x")
    slot_schema = OpenAIJsonSchemaTransformer(_Slots.model_json_schema()).walk()
    assert tool_slots.estimate_request(slot_prompt, _Slots) == tokens.estimate_chat_request(
        tool_slots.INSTRUCTIONS, slot_prompt, schema=slot_schema, name="_Slots"
    )


def test_a_full_size_ask_prompt_that_the_byte_rule_cut_now_fits_whole() -> None:
    """Every block at its size limit is over 6,144 bytes: the old rule dropped the related turns,
    the profile detail and older turns from it. In tokens it is about half the cap."""
    line = " ".join(["the design review moved to the second floor meeting room"] * 4)
    state = blocks(
        evidence=[item(n, f"calendar | slot {n} | title: {line}") for n in range(1, 11)],
        recent=[ChatTurn("owner", line, at=NOW) for _ in range(6)],
        related=[ChatTurn("owner", line, at=NOW, citable_ref=f"event:evt_r{n}") for n in range(3)],
        profile=[ProfileLine(line) for _ in range(12)],
    )
    rendered = render_prompt("q?", "en", NOW, state, window=None)
    old_rule = len(rendered.prompt.encode()) + len(ask.INSTRUCTIONS.encode()) + 256
    assert old_rule > 6_144  # the byte rule (without even the schema) would have cut this
    assert rendered.estimate < ASK_BUDGET.input_limit
    fitted = fit_prompt("q?", "en", NOW, state, window=None)
    assert fitted.dropped == ()
    assert "related-turns" in fitted.prompt and "owner-profile" in fitted.prompt


def test_the_ask_cap_is_the_guards_cap_in_tokens() -> None:
    from pa.agents.request_guard import INPUT_LIMIT

    assert ASK_BUDGET.input_limit == INPUT_LIMIT == 6144


def test_the_prompt_compiler_packs_the_same_whatever_this_machine_has_learned() -> None:
    """Unlike the other roles it must be deterministic: what it keeps and drops, and the numbers
    in its trace, come from the starting weights and never from the persisted calibration."""
    before = _compile(_built())
    _raise_the_factors()
    after = _compile(_built())
    assert after.trace.estimated_input_tokens == before.trace.estimated_input_tokens
    assert after.trace.costs == before.trace.costs
    assert after.selection == before.selection
    # while the real request the guard counts does follow the calibration
    wire = {"messages": [{"role": "user", "content": after.user_prompt}]}
    assert (
        tokens.estimate_wire(wire).total
        > tokens.estimate_wire(wire, calibration=tokens.BASELINE).total
    )
