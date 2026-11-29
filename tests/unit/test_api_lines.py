"""The line checks the app server relies on (AD-38 S5, H1a part B): the structural secret shapes
and the line kind read through the router's own grammar. Synthetic values only."""

from __future__ import annotations

import ast
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pa.channel import inbound
from pa.channel.api_lines import (
    HIDDEN,
    LineKind,
    line_kind,
    mask_secrets,
    secret_shaped,
)
from pa.core.clock import VirtualClock
from pa.core.ids import OwnerId
from pa.core.results import ErrorCategory, PaError

OWNER = OwnerId("owner_test")
CLOCK = VirtualClock(datetime(2026, 11, 27, 9, 0, tzinfo=UTC))
HEX = "ab" * 32  # 64 lowercase hex characters
HEX_UPPER = HEX.upper()


@pytest.mark.parametrize(
    "text",
    [
        f"/approve act_1 sha256:{HEX} nonce_value_123",
        f"please send /approve act_1 sha256:{HEX} nonce_value_123 now",
        f"sha256:{HEX}",
        f"sha256:{HEX_UPPER}",
        f"look: sha256:{HEX_UPPER} done",
        "/sites confirm ABC123",
        "/sources confirm ABC123",
        "first line\n/sites confirm ABC123\nthird",
        "text in the middle /sources confirm ABCD-EFGH and more",
        "/sites confirm ABCD EFGH",
    ],
)
def test_b1_the_secret_shapes_are_hits(text: str) -> None:
    assert secret_shaped(text) is True
    assert HIDDEN in mask_secrets(text)


@pytest.mark.parametrize(
    "text",
    [
        f"sha256:{HEX[:-1]}",  # 63 hex
        f"sha256:{HEX[:-1]}g",  # a non-hex character in the 64th place
        f"sha256 {HEX}",
        f"sha25:{HEX}",
        "sites confirm ABC123",  # no slash
        "sources confirm ABC123",
        "/sites confirm",  # no token
        "/sites confirm ",
        "/sites list",
        "what time is it",
    ],
)
def test_b1_near_misses_are_not_hits(text: str) -> None:
    assert secret_shaped(text) is False
    assert mask_secrets(text) == text


def test_b1_the_mask_replaces_each_hit_and_only_the_hit() -> None:
    text = (
        f"a sha256:{HEX} b\n/sites confirm ABCD-EFGH c /sources confirm XYZ789 d sha256:{HEX_UPPER}"
    )

    assert mask_secrets(text) == f"a {HIDDEN} b\n{HIDDEN} c {HIDDEN} d {HIDDEN}"


def test_b1_a_whole_confirmation_code_with_a_middle_space_is_masked_with_its_second_half() -> None:
    assert mask_secrets("go /sites confirm ABCD EFGH now") == f"go {HIDDEN} now"


def test_b1_an_approve_line_is_masked_whole_with_its_nonce() -> None:
    line = f"/approve act_1 sha256:{HEX} nonce_value_123"

    assert mask_secrets(f"before {line} after") == f"before {HIDDEN} after"
    on_lines = "before\n" + line + "\nafter"
    assert mask_secrets(on_lines) == "before\n" + HIDDEN + "\nafter"
    assert mask_secrets(f"/approve act_1 sha256:{HEX_UPPER}") == HIDDEN  # no nonce typed
    assert mask_secrets("/approve act_1 and nothing else") == "/approve act_1 and nothing else"


@pytest.mark.parametrize(
    "line",
    [
        f"/APPROVE act_1 SHA256:{HEX} nonce_value_123",
        f"/Approve act_1 sha256:{HEX}\tnonce_value_123",
        f"/approve   act_1   sha256:{HEX}   nonce_value_123",
        f"/approve act_1 sha256:{HEX}\nnonce_value_123",
        f"/approve act_1 sha256:{HEX_UPPER}\u00a0nonce_value_123",
        f"/approve act_1 sha256:{HEX},nonce_value_123",  # punctuation, not a space
        "/SITES CONFIRM ABCD-EFGH",
        "/Sources   Confirm\tABC123",
        "/sites\nconfirm ABCD EFGH",
        "/sites confirm\tABCD\tEFGH",
    ],
)
def test_b1_echoed_variants_are_masked_whole_and_the_two_functions_agree(line: str) -> None:
    text = "she wrote: " + line + " end"

    assert secret_shaped(text) is True
    assert mask_secrets(text) == "she wrote: " + HIDDEN + " end"


def test_b1_a_longer_hex_run_is_masked_whole() -> None:
    assert mask_secrets(f"sha256:{HEX}ff end") == f"{HIDDEN} end"


@pytest.mark.parametrize(
    "text",
    [
        "/done obl_x",
        "/rename obl_x New",
        "/resume #ab12cd",
        "/step obl_x 2 done",
        "/new",
        "/help",
        "/frobnicate",
        "  /done obl_x",
        chr(0xFF0F) + "done obl_x",  # a fullwidth slash
        "/done obl_x\x0b",
        "/approve",
        f"/approve act_1 sha256:{HEX_UPPER} nonce_value_123",  # uppercase hex is not the grammar
        "/tasks",
    ],
)
def test_b2_commands_and_disguised_commands_are_commands(text: str) -> None:
    assert line_kind(text, OWNER, CLOCK) is LineKind.COMMAND


def test_b2_the_exact_approve_line_is_approve() -> None:
    assert line_kind(f"/approve act_1 sha256:{HEX} nonce_value_123", OWNER, CLOCK) is (
        LineKind.APPROVE
    )


@pytest.mark.parametrize("text", ["what time is it", "approve that", "hello", "yes"])
def test_b2_plain_words_are_questions(text: str) -> None:
    assert line_kind(text, OWNER, CLOCK) is LineKind.QUESTION


def test_b2_classifying_a_line_twice_gives_the_same_answer() -> None:
    """Each call has its own throwaway seen-store: a line is not 'already handled' the second
    time."""
    line = f"/approve act_1 sha256:{HEX} nonce_value_123"

    assert line_kind(line, OWNER, CLOCK) is line_kind(line, OWNER, CLOCK) is LineKind.APPROVE


def test_b2_the_routers_refusal_sentence_is_public() -> None:
    sentence = inbound.refusal_for(PaError(ErrorCategory.INVALID_INPUT, "unknown command"))

    assert isinstance(sentence, str) and sentence
    assert "unknown command" not in sentence  # never str(exc)
    assert inbound._refusal_for is inbound.refusal_for


def test_b3_api_lines_imports_no_re_and_holds_exactly_the_three_shapes() -> None:
    source = (Path(inbound.__file__).parent / "api_lines.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported = {
        alias.name.split(".")[0]
        for n in ast.walk(tree)
        if isinstance(n, ast.Import)
        for alias in n.names
    } | {
        n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module
    }
    docstrings = {
        id(n.body[0].value)
        for n in ast.walk(tree)
        if isinstance(n, ast.Module | ast.FunctionDef | ast.ClassDef)
        and n.body
        and isinstance(n.body[0], ast.Expr)
        and isinstance(n.body[0].value, ast.Constant)
    }
    strings = {
        n.value
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant)
        and isinstance(n.value, str)
        and id(n) not in docstrings
        and len(n.value) > 3
    }

    assert not imported & {"re", "fnmatch", "difflib", "regex"}
    # The three shapes: the whole approve line, a bare hash and the confirm codes.
    markers = {s for s in strings if "confirm" in s or "sha256" in s}
    assert markers == {"sha256:", "confirm"}
    assert {"/approve", "/sites", "/sources"} <= strings
