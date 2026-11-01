"""S0a: the shared token estimator and its calibration (AD-30 section 4).

No real Qwen tokenizer is available offline, so the evidence is of three kinds: the per-script
weights (the contract), properties every estimator must have (monotone, never smaller than the
parts it is built from, independent of JSON escaping), and the two real counts that
`docs/probes/results.md` measured on this model (444 and 1,683 prompt tokens for the needle
prompts of 20 and 80 filler sentences). The calibration tests use fake provider counts.
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

import pytest

from pa.agents import tokens
from pa.agents.tokens import (
    MESSAGE_OVERHEAD,
    REQUEST_OVERHEAD,
    Calibration,
    Script,
    estimate_text,
    estimate_wire,
)
from pa.ops.probes import needle_prompt


def body(*messages: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "model": "pa-qwen3.5-4b:8k",
        "messages": list(messages) or [{"role": "user", "content": "hello"}],
        "max_tokens": 64,
        "reasoning_effort": "none",
        "stream": False,
        **extra,
    }


def user(text: str) -> dict[str, Any]:
    return {"role": "user", "content": text}


@pytest.fixture
def fresh() -> Calibration:
    return Calibration()


# --- the weights ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sample", "script", "per_token"),
    [
        ("a" * 240, Script.LATIN, 2.4),
        ("é" * 240, Script.LATIN, 2.4),
        ("ß" * 240, Script.LATIN, 2.4),
        ("7" * 150, Script.SYMBOL, 1.5),
        ("," * 150, Script.SYMBOL, 1.5),
        ("€" * 150, Script.SYMBOL, 1.5),
        ("漢" * 100, Script.WIDE, 1.0),
        ("あ" * 100, Script.WIDE, 1.0),
        ("カ" * 100, Script.WIDE, 1.0),
        ("한" * 100, Script.WIDE, 1.0),
        ("ж" * 160, Script.OTHER, 1.6),
        ("λ" * 160, Script.OTHER, 1.6),
        ("ع" * 160, Script.OTHER, 1.6),
        ("א" * 160, Script.OTHER, 1.6),
        ("क" * 160, Script.OTHER, 1.6),
        ("ก" * 160, Script.OTHER, 1.6),
        ("🙂" * 50, Script.EMOJI, 0.5),
    ],
)
def test_each_script_has_the_documented_weight(
    sample: str, script: Script, per_token: float
) -> None:
    assert tokens.script_counts(sample) == {script: len(sample)}
    assert estimate_text(sample) == 100  # 100 tokens at the documented characters per token


def test_a_text_is_charged_on_its_decoded_characters_not_on_utf8_bytes() -> None:
    assert len("é".encode()) == 2 and len("漢".encode()) == 3 and len("🙂".encode()) == 4
    assert estimate_text("é" * 24) == estimate_text("e" * 24) == 10
    assert estimate_text("漢" * 24) == 24


def test_combining_marks_and_joiners_are_never_free() -> None:
    family = "👨‍👩‍👧"  # three emoji and two zero-width joiners
    assert estimate_text(family) >= 3 * 2 + 2
    assert estimate_text("é" * 10) > estimate_text("é" * 10)  # decomposed accent: mark charged


def test_an_empty_text_costs_nothing_and_a_single_character_costs_one_token() -> None:
    assert estimate_text("") == 0
    assert estimate_text("a") == 1


# --- properties ---------------------------------------------------------------------------------


def _random_text(rng: random.Random) -> str:
    alphabet = 'abcXYZ 019,.;:é漢ж🙂\n"\\́‍€ä'
    return "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 80)))


def test_the_estimate_is_monotone_and_never_below_either_part() -> None:
    rng = random.Random(20261101)  # noqa: S311 - synthetic
    for _ in range(300):
        a, b = _random_text(rng), _random_text(rng)
        whole = estimate_text(a + b)
        assert whole >= estimate_text(a)
        assert whole >= estimate_text(b)
        assert whole <= estimate_text(a) + estimate_text(b)
        assert estimate_text(a + "x") >= estimate_text(a)


def test_a_more_expensive_script_never_makes_a_text_cheaper() -> None:
    n = 120
    order = [("a" * n), ("ж" * n), ("1" * n), ("漢" * n), ("🙂" * n)]  # 1/2.4, 1/1.6, 1/1.5, 1, 2
    costs = [estimate_text(text) for text in order]
    assert costs == sorted(costs)


# --- the wire -----------------------------------------------------------------------------------


def test_escaping_does_not_change_the_estimate() -> None:
    """The body "ä" and the body "\\u00e4" decode to the same text, so they cost the same."""
    value = body(user('Grüße aus Köln: ä ö ü — 你好 🙂 "quoted" \\ back\nline'))
    raw = json.loads(json.dumps(value, ensure_ascii=True))
    loose = json.loads(json.dumps(value, ensure_ascii=False))
    assert json.dumps(value, ensure_ascii=True) != json.dumps(value, ensure_ascii=False)
    assert estimate_wire(raw).total == estimate_wire(loose).total
    assert estimate_wire(body(user("ä"))).total == estimate_wire(body(user("ä"))).total


def test_message_contents_are_counted_with_framing() -> None:
    one = estimate_wire(body(user("a" * 240)))
    assert one.total == 100 + REQUEST_OVERHEAD + MESSAGE_OVERHEAD
    two = estimate_wire(body(user("a" * 240), {"role": "assistant", "content": "a" * 240}))
    assert two.total == 200 + REQUEST_OVERHEAD + 2 * MESSAGE_OVERHEAD


def test_content_given_as_parts_is_counted_too() -> None:
    parts = body({"role": "user", "content": [{"type": "text", "text": "a" * 240}]})
    assert estimate_wire(parts).total >= 100 + REQUEST_OVERHEAD


def test_tool_schemas_are_counted_as_prompt() -> None:
    plain = estimate_wire(body())
    schema = {
        "type": "function",
        "function": {
            "name": "calendar_lookup",
            "description": "Look up what is on the owner's calendar between two dates. " * 8,
            "parameters": {"type": "object", "properties": {"day": {"type": "string"}}},
        },
    }
    with_tool = estimate_wire(body(tools=[schema]))
    assert with_tool.total - plain.total > estimate_text(json.dumps(schema, ensure_ascii=False))
    bigger = {**schema, "function": {**schema["function"], "description": "x" * 2400}}
    assert estimate_wire(body(tools=[bigger])).total > with_tool.total + 500


def test_a_native_output_schema_is_counted_conservatively() -> None:
    plain = estimate_wire(body())
    schema = {"type": "object", "description": "word " * 400}
    with_format = estimate_wire(
        body(
            response_format={"type": "json_schema", "json_schema": {"name": "A", "schema": schema}}
        )
    )
    assert with_format.total - plain.total > 400


def test_tool_calls_and_results_are_counted() -> None:
    call = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "lookup", "arguments": json.dumps({"q": "x" * 480})},
            }
        ],
    }
    result = {"role": "tool", "tool_call_id": "call_1", "content": "y" * 480}
    base = estimate_wire(body(user("hi"))).total
    full = estimate_wire(body(user("hi"), call, result)).total
    assert full - base > 480 // 2.4 * 2  # both the arguments and the result are charged


def test_unknown_message_fields_with_text_are_not_free() -> None:
    plain = estimate_wire(body(user("hi"))).total
    odd = estimate_wire(body({"role": "user", "content": "hi", "name": "n" * 480})).total
    assert odd - plain >= 200


def test_deep_nesting_is_counted_without_recursion() -> None:
    deep: Any = "x" * 240
    for _ in range(5000):
        deep = [deep]
    assert estimate_wire(body({"role": "user", "content": deep})).total >= 100


# --- real counts ------------------------------------------------------------------------------


def test_the_estimate_is_never_below_the_counts_measured_on_this_model() -> None:
    """docs/probes/results.md: the needle prompts of 20 and 80 filler sentences (the probe's own
    generator, seed 2026) were counted at 444 and 1,683 prompt tokens by Ollama, native route.

    The estimate must not be below those, and must be well under the byte count that the
    old guard charged (it wasted most of the window)."""
    rng = random.Random(2026)  # noqa: S311 - the probe's own synthetic seed
    measured = {20: 444, 80: 1683}
    for sentences, actual in measured.items():
        code, seed = str(rng.randint(100_000, 999_999)), rng.randint(0, 2**31)
        prompt = needle_prompt(sentences, code, seed)
        estimate = estimate_wire(body(user(prompt))).total
        assert estimate >= actual, (sentences, estimate, actual)
        assert estimate <= 1.8 * actual, (sentences, estimate, actual)
        assert estimate < 0.6 * (len(prompt.encode()) + 256)  # the old guard charged all of it


# --- the shared helper for structured roles ----------------------------------------------------


def test_the_structured_helper_equals_the_wire_it_describes() -> None:
    schema = {"type": "object", "properties": {"a": {"type": "string"}}}
    helper = tokens.estimate_chat_request("rules " * 20, "ask " * 30, schema=schema, name="Answer")
    wire = body(
        {"role": "system", "content": "rules " * 20},
        user("ask " * 30),
        response_format={
            "type": "json_schema",
            "json_schema": {"name": "Answer", "strict": True, "schema": schema},
        },
    )
    assert helper == estimate_wire(wire).total


# --- calibration -------------------------------------------------------------------------------


def test_a_top_level_field_the_sdk_never_sends_is_charged_by_its_size() -> None:
    """`extra_body` can add any field to the wire. It is not prompt, but nothing else bounds what
    a server might read from it, so it costs a token per byte, as the old rule charged all.
    """
    plain = estimate_wire(body()).total
    extra = estimate_wire(body(unexpected="x" * 7000)).total
    assert extra - plain >= 7000
    assert estimate_wire(body(temperature=0.2, seed=7, top_p=0.9)).total == plain  # real controls


def test_a_provider_count_above_the_estimate_raises_the_factor(fresh: Calibration) -> None:
    sample = body(user("Привет" * 80))
    estimate = estimate_wire(sample, calibration=fresh)
    actual = estimate.total + 400
    result = fresh.observe(estimate, actual)
    assert result.raised and result.ratio == pytest.approx(actual / estimate.total)
    assert fresh.factor(Script.OTHER) > 1.0
    assert fresh.factor(Script.LATIN) == 1.0  # a script absent from the request is left alone
    assert estimate_wire(sample, calibration=fresh).total >= actual


def test_the_next_estimate_is_at_least_every_observed_count(fresh: Calibration) -> None:
    rng = random.Random(7)  # noqa: S311 - synthetic
    for _ in range(40):
        sample = body(user((_random_text(rng) + "abc ") * rng.randint(15, 30)))
        estimate = estimate_wire(sample, calibration=fresh)
        actual = estimate.total + rng.randint(1, 40)
        result = fresh.observe(estimate, actual)
        assert not result.capped  # the guarantee holds below the cap, and these stay well below it
        assert estimate_wire(sample, calibration=fresh).total >= actual


def test_a_count_below_the_estimate_never_lowers_a_factor(fresh: Calibration) -> None:
    sample = body(user("漢字" * 100))
    estimate = estimate_wire(sample, calibration=fresh)
    fresh.observe(estimate, estimate.total + 200)
    raised = fresh.factor(Script.WIDE)
    assert raised > 1.0
    again = estimate_wire(sample, calibration=fresh)
    result = fresh.observe(again, 10)  # a cache hit reports far fewer tokens
    assert not result.raised
    assert fresh.factor(Script.WIDE) == raised


def test_a_factor_never_drops_below_its_default(fresh: Calibration) -> None:
    sample = body(user("hello " * 50))
    estimate = estimate_wire(sample, calibration=fresh)
    for actual in (0, 1, estimate.total // 2, estimate.total):
        fresh.observe(estimate, actual)
    assert all(fresh.factor(script) >= 1.0 for script in Script)
    assert fresh.snapshot()["latin"] == 1.0


def test_calibration_is_persisted_and_only_ever_loaded_upwards(
    tmp_path: Path, fresh: Calibration
) -> None:
    path = tmp_path / "token_calibration.json"
    fresh.bind(path)
    estimate = estimate_wire(body(user("Привет " * 60)), calibration=fresh)
    fresh.observe(estimate, estimate.total + 300)
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["factors"]["other"] == pytest.approx(fresh.factor(Script.OTHER))

    later = Calibration()
    later.bind(path)
    assert later.factor(Script.OTHER) == pytest.approx(fresh.factor(Script.OTHER))

    path.write_text(json.dumps({"version": 1, "factors": {"latin": 0.1, "wide": 2.0}}))
    clamped = Calibration()
    clamped.bind(path)
    assert clamped.factor(Script.LATIN) == 1.0  # a hand-edited low value cannot loosen the guard
    assert clamped.factor(Script.WIDE) == 2.0


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "[]",
        json.dumps({"version": 1, "factors": {"latin": "high"}}),
        json.dumps({"version": 1, "factors": {"latin": float("nan")}}),
        json.dumps({"version": 1, "factors": {"latin": 1e12}}),
        json.dumps({"version": 1, "factors": []}),
    ],
)
def test_a_damaged_calibration_file_falls_back_to_the_defaults(
    tmp_path: Path, content: str
) -> None:
    path = tmp_path / "token_calibration.json"
    path.write_text(content, encoding="utf-8")
    loaded = Calibration()
    loaded.bind(path)
    assert all(loaded.factor(script) <= tokens.MAX_FACTOR for script in Script)
    assert all(loaded.factor(script) >= 1.0 for script in Script)
    assert loaded.factor(Script.OTHER) == 1.0


def test_a_factor_is_capped_so_one_odd_reply_cannot_wedge_every_request(
    fresh: Calibration,
) -> None:
    estimate = estimate_wire(body(user("hello " * 50)), calibration=fresh)
    result = fresh.observe(estimate, estimate.total * 1000)
    assert result.raised
    assert fresh.factor(Script.LATIN) == tokens.MAX_FACTOR


def test_calibration_logs_counts_and_ratio_never_text(
    fresh: Calibration, caplog: pytest.LogCaptureFixture
) -> None:
    private_text = "Hemmelig Inhalt 4711 " * 30
    estimate = estimate_wire(body(user(private_text)), calibration=fresh)
    with caplog.at_level("INFO", logger="pa.tokens"):
        fresh.observe(estimate, estimate.total + 50)
    assert caplog.records
    text = " ".join(record.getMessage() for record in caplog.records)
    assert "Hemmelig" not in text and "4711" not in text
    assert str(estimate.total) in text and str(estimate.total + 50) in text
