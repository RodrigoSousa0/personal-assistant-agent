"""S0a: the shared token estimator (AD-30 section 4).

Qwen's tokenizer is byte-level BPE, so a string never costs more tokens than it has UTF-8 bytes
(after NFC). The estimator charges bytes for everything outside a short measured safe list. The
evidence here has four parts: the safe-list rules and weights; the byte bound as a property of
random text; `token_fixtures/qwen_token_counts.json`, synthetic texts with their real Qwen3.5 and
Qwen3 token counts (measured offline with the real tokenizers, which are not a dependency); and
the request-level counting. Calibration is in `test_token_calibration.py`.
"""

from __future__ import annotations

import json
import math
import random
import unicodedata
from pathlib import Path
from typing import Any

import pytest

from pa.agents import tokens
from pa.agents.tokens import (
    LONG_RUN,
    MESSAGE_OVERHEAD,
    REQUEST_OVERHEAD,
    RUN_WEIGHTS,
    WORD_BASE,
    WORD_SLOPE,
    Calibration,
    Script,
    estimate_text,
    estimate_tokens,
    estimate_wire,
    script_units,
)
from pa.ops.probes import needle_prompt

TABLE = json.loads(
    (Path(__file__).parent / "token_fixtures" / "qwen_token_counts.json").read_text(
        encoding="ascii"
    )
)["rows"]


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


def utf8(text: str) -> int:
    """Bytes the tokenizer can see: the longer of the text and its NFC form."""
    return max(
        len(text.encode("utf-8", "surrogatepass")),
        len(unicodedata.normalize("NFC", text).encode("utf-8", "surrogatepass")),
    )


@pytest.fixture
def fresh() -> Calibration:
    return Calibration()


# --- the safe list: ASCII and Latin words ------------------------------------------------------


def test_a_word_that_is_one_token_in_the_real_vocabulary_costs_one() -> None:
    assert estimate_tokens("the") == 1
    assert estimate_tokens("The") == 1
    assert estimate_tokens(" ".join(["the", "and", "with"] * 40)) == 120  # spaces are free


def test_an_ordinary_word_follows_the_measured_formula() -> None:
    word = "synthetic"
    assert word not in tokens.COMMON_WORDS
    assert estimate_tokens(word) == math.ceil(WORD_SLOPE * len(word) + WORD_BASE)
    assert estimate_tokens(word.upper()) == estimate_tokens(word)
    assert estimate_tokens(word.capitalize()) == estimate_tokens(word)


def test_a_single_space_before_a_word_is_free_but_a_run_of_spaces_is_not() -> None:
    assert not {"synthetic", "quarterly"} & tokens.COMMON_WORDS
    one = "synthetic quarterly"
    two = "synthetic  quarterly"
    words = WORD_SLOPE * 9 + WORD_BASE + WORD_SLOPE * 9 + WORD_BASE
    assert estimate_tokens(one) == math.ceil(words)
    assert estimate_tokens(two) == math.ceil(words + 2)  # a run of spaces: each is a byte


def test_a_word_never_costs_more_than_its_bytes() -> None:
    rng = random.Random(3)  # noqa: S311 - synthetic
    for _ in range(300):
        length = rng.randint(1, 24)
        word = "".join(rng.choice("aeioubcdfgklmnprst") for _ in range(length))
        assert estimate_tokens(word) <= length


@pytest.mark.parametrize(
    "text",
    [
        "xkcdqwrt",  # no vowel
        "strengths",  # five consonants in a row
        "getUserName",  # camelCase
        "iPhone",
        "McDonald",
        "a3f9c0d1",  # hex
        "item7",  # a digit next to it
        "7item",
        "snake_case",  # underscores
        "abcdefghijklmnopqrstuvwxy",  # 25 letters
        "A" * 30,
        "aeiouaeiou",  # five vowels in a row
    ],
)
def test_what_does_not_read_as_a_word_costs_its_bytes(text: str) -> None:
    assert estimate_tokens(text) == len(text)


def test_an_accented_letter_costs_its_two_bytes() -> None:
    assert estimate_tokens("café") <= len("café".encode())
    assert estimate_tokens("é") == 2
    assert estimate_tokens("ñandú") <= 7
    # not free after a space: it does not merge with it
    assert estimate_tokens("x é") >= estimate_tokens("x") + 2


# --- the safe list: scripts in long runs -------------------------------------------------------

_RUN_SAMPLE = {
    "cyrillic": "ж",
    "greek": "λ",
    "arabic": "ع",
    "hebrew": "א",
    "thai": "ก",
    "devanagari": "क",
    "cjk": "漢",
    "kana": "あ",
    "hangul": "한",
}


@pytest.mark.parametrize("block", sorted(RUN_WEIGHTS))
def test_a_long_run_costs_the_measured_weight_and_a_short_one_its_bytes(block: str) -> None:
    char = _RUN_SAMPLE[block]
    width = len(char.encode())
    assert estimate_tokens(char * LONG_RUN) == math.ceil(LONG_RUN * min(RUN_WEIGHTS[block], width))
    assert estimate_tokens(char * (LONG_RUN - 1)) == (LONG_RUN - 1) * width
    assert estimate_tokens(char * LONG_RUN) < LONG_RUN * width  # the point of the weight


def test_the_run_is_counted_per_string_not_per_script_across_a_request() -> None:
    """Splitting a text over many short messages does not get the cheaper rate."""
    char = "ж"
    many = body(*[user(char * (LONG_RUN - 1)) for _ in range(5)])
    one = body(user(char * (LONG_RUN - 1) * 5))
    assert estimate_wire(many).total > estimate_wire(one).total


# --- everything else costs its bytes -----------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "1234567890" * 5,
        "\n" * 50,
        "!@#$%^&*()" * 5,
        "\t \n" * 20,
        "\U00012000" * 20,  # cuneiform
        "\U00013000" * 20,  # hieroglyphs
        "\U00010000" * 20,  # Linear B
        "⠀⠁⣿" * 10,  # Braille
        "ꀀ" * 20,  # Yi
        "ᠠ" * 20,  # Mongolian
        "️\U000e0100" * 20,  # variation selectors
        "\U00020000" * 20,  # CJK extension B
        "\U0001d400\U0001d7ce" * 10,  # mathematical alphanumerics
        "①Ⓐ" * 10,  # enclosed alphanumerics
        "à́̂" * 10,  # combining marks
        "‮‭⁦​‍" * 6,  # bidi and zero width
        "\x01\x02\x03\x07" * 10,  # control characters
        "\U0001f468‍\U0001f469‍\U0001f467" * 8,  # emoji with joiners
        "" * 10,  # private use
        "͸͹" * 10,  # unassigned
        "\u3000\u00a0\u2003" * 10,  # unusual spaces
    ],
)
def test_the_rest_costs_exactly_its_bytes(text: str) -> None:
    assert estimate_tokens(text) == utf8(text)


def test_text_that_grows_when_normalised_is_charged_on_the_longer_form() -> None:
    text = "̈́क़ཱི" * 10
    assert utf8(text) > len(text.encode())
    assert estimate_tokens(text) == utf8(text)


def test_a_lone_surrogate_is_charged_not_a_crash() -> None:
    assert estimate_tokens("a\ud800b") >= 3


def test_the_estimate_never_exceeds_the_byte_count() -> None:
    """The bound that makes the estimator safe whatever the text: tokens <= bytes."""
    rng = random.Random(20261101)  # noqa: S311 - synthetic
    pieces = [
        "the", "synthetic", "Material", "x", "42", "\n", "  ", "{\"a\":", "éè", "ж" * 30,
        "漢" * 30, "\U0001f600", "́", "a3f9c0", "getUser", "_", "-", "!!", "한" * 25,
    ]  # fmt: skip
    for _ in range(400):
        text = rng.choice(["", " ", "\n"]).join(
            rng.choice(pieces) for _ in range(rng.randint(1, 40))
        )
        assert estimate_tokens(text) <= utf8(text) + 1, text


def test_a_raised_factor_cannot_push_a_class_past_its_bytes(fresh: Calibration) -> None:
    text = "synthetic material and 漢字" * 8 + "ж" * 40
    sample = body(user(text))
    estimate = estimate_wire(sample, calibration=fresh)
    fresh.observe(estimate, estimate.total * 4)
    assert estimate_tokens(text, calibration=fresh) <= utf8(text) + 1


# --- real counts -------------------------------------------------------------------------------


def test_the_table_covers_what_the_security_review_named() -> None:
    names = {row["name"] for row in TABLE}
    for wanted in (
        "cuneiform", "hieroglyphs", "linear_b", "braille", "yi", "mongolian",
        "variation_selectors", "cjk_extension_b", "math_alphanumerics", "enclosed_alphanumerics",
        "digits", "newlines", "hex", "base64", "uuids", "ulids", "zalgo", "bidi_and_zero_width",
        "control_characters", "whitespace_runs", "json_evidence", "en_chat_lines", "nfc_expanding",
    ):  # fmt: skip
        assert wanted in names, wanted
    assert len(TABLE) >= 30
    assert {row["kind"] for row in TABLE} == {"realistic", "adversarial"}


@pytest.mark.parametrize("row", TABLE, ids=lambda row: row["name"])
def test_the_estimate_never_undercounts_the_real_qwen_count(row: dict[str, Any]) -> None:
    real = max(row["qwen35"], row["qwen3"])
    assert estimate_tokens(row["text"]) >= real, (row["name"], real)


@pytest.mark.parametrize("row", TABLE, ids=lambda row: row["name"])
def test_the_real_count_obeys_the_byte_bound_the_estimator_rests_on(row: dict[str, Any]) -> None:
    assert max(row["qwen35"], row["qwen3"]) <= utf8(row["text"])


def test_realistic_text_is_not_charged_absurdly_more_than_it_costs() -> None:
    for row in TABLE:
        if row["kind"] != "realistic":
            continue
        real = max(row["qwen35"], row["qwen3"])
        assert estimate_tokens(row["text"]) <= 3.5 * real, row["name"]


def test_latin_prose_keeps_most_of_the_window() -> None:
    """The reason for the whole change: English and the Latin-script languages cost about twice
    their real count, not the three to four times the byte rule charged."""
    for row in TABLE:
        if row["name"] in {"en_prose", "pt_prose", "fr_prose", "de_prose", "es_prose", "nl_prose"}:
            assert estimate_tokens(row["text"]) <= 2.2 * max(row["qwen35"], row["qwen3"])


def test_the_estimate_is_never_below_the_counts_measured_on_this_model() -> None:
    """docs/probes/results.md: the needle prompts of 20 and 80 filler sentences (the probe's own
    generator, seed 2026) were counted at 444 and 1,683 prompt tokens by Ollama, native route."""
    rng = random.Random(2026)  # noqa: S311 - the probe's own synthetic seed
    measured = {20: 444, 80: 1683}
    for sentences, actual in measured.items():
        code, seed = str(rng.randint(100_000, 999_999)), rng.randint(0, 2**31)
        prompt = needle_prompt(sentences, code, seed)
        estimate = estimate_wire(body(user(prompt))).total
        assert estimate >= actual, (sentences, estimate, actual)
        assert estimate < 0.6 * (len(prompt.encode()) + 256)  # the old guard charged all of it


# --- a request ---------------------------------------------------------------------------------


def _ceil(value: float) -> int:
    return math.ceil(round(value, 6))


def test_escaping_does_not_change_the_estimate() -> None:
    """The body "ä" and the body "\\u00e4" decode to the same text, so they cost the same."""
    value = body(user('Grüße aus Köln: ä ö ü — 你好 🙂 "quoted" \\ back\nline'))
    raw = json.loads(json.dumps(value, ensure_ascii=True))
    loose = json.loads(json.dumps(value, ensure_ascii=False))
    assert json.dumps(value, ensure_ascii=True) != json.dumps(value, ensure_ascii=False)
    assert estimate_wire(raw).total == estimate_wire(loose).total
    assert estimate_wire(body(user("ä"))).total == estimate_wire(body(user("ä"))).total


def test_message_contents_are_counted_with_framing() -> None:
    text = "synthetic quarterly"
    cost = WORD_SLOPE * 9 + WORD_BASE + WORD_SLOPE * 9 + WORD_BASE
    one = estimate_wire(body(user(text)))
    assert one.total == _ceil(cost + REQUEST_OVERHEAD + MESSAGE_OVERHEAD)
    two = estimate_wire(body(user(text), {"role": "assistant", "content": text}))
    assert two.total == _ceil(2 * cost + REQUEST_OVERHEAD + 2 * MESSAGE_OVERHEAD)


def test_content_given_as_parts_is_counted_too() -> None:
    parts = body({"role": "user", "content": [{"type": "text", "text": "x" * 240}]})
    assert estimate_wire(parts).total >= 240 + REQUEST_OVERHEAD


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
    assert (
        with_tool.total - plain.total > estimate_text(json.dumps(schema, ensure_ascii=False)) // 2
    )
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
    assert full - base > 900  # both the arguments and the result are charged by their bytes


def test_unknown_message_fields_with_text_are_not_free() -> None:
    plain = estimate_wire(body(user("hi"))).total
    odd = estimate_wire(body({"role": "user", "content": "hi", "name": "n" * 480})).total
    assert odd - plain >= 480


def test_deep_nesting_is_counted_without_recursion() -> None:
    deep: Any = "x" * 240
    for _ in range(5000):
        deep = [deep]
    assert estimate_wire(body({"role": "user", "content": deep})).total >= 240


def test_a_top_level_field_the_sdk_never_sends_is_charged_by_its_size() -> None:
    """`extra_body` can add any field to the wire. It is not prompt, but nothing else bounds what
    a server might read from it, so it costs a token per byte, as the old rule charged all.
    """
    plain = estimate_wire(body()).total
    extra = estimate_wire(body(unexpected="x" * 7000)).total
    assert extra - plain >= 7000
    assert estimate_wire(body(temperature=0.2, seed=7, top_p=0.9)).total == plain  # real controls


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


def test_script_units_reports_cost_by_class() -> None:
    mixed = script_units("synthetic material 漢字 42")
    assert set(mixed) == {Script.LATIN, Script.BYTES}
    assert mixed[Script.BYTES] == len(" 漢字 42".encode())


def test_the_pure_core_estimator_is_the_agents_estimator_at_the_starting_weights() -> None:
    """`pa.core.tokens` is the one home of the text rules; `pa.agents.tokens` adds calibration to
    them and re-exports them, so with nothing learned the two agree on every text."""
    from pa.core import tokens as core

    assert tokens.Script is core.Script
    assert tokens.estimate_text is not core.estimate_text  # the agents one is the calibrated one
    for row in TABLE:
        assert core.estimate_tokens(row["text"]) == estimate_tokens(
            row["text"], calibration=Calibration()
        )
    raised = Calibration()
    sample = body(user("the and with that this from " * 12))
    estimate = estimate_wire(sample, calibration=raised)
    raised.observe(estimate, estimate.total * 2)
    text = "the and with that this from " * 12
    assert estimate_tokens(text, calibration=raised) > core.estimate_tokens(text)
    assert core.estimate_tokens(text, factors=raised.factors()) == estimate_tokens(
        text, calibration=raised
    )
