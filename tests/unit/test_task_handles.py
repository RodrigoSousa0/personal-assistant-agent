"""D11.10: the short task handle (`#859af5`) the owner reads and types, and how a typed
reference resolves to one obligation ID. Pure logic; the channel renderers are covered in
`tests/integration/test_task_handles.py`."""

from __future__ import annotations

import pytest

from pa.channel.owner_text import task_handle
from pa.channel.task_refs import TaskRefMatch, resolve_task_ref

LONG_A = "obl_859af54122b84437ae1ba0872ae7dbbd"
LONG_B = "obl_859af99999999999999999999999999f"
LONG_C = "obl_0123456789abcdef0123456789abcdef"
IDS = [LONG_A, LONG_B, LONG_C]


def test_a_real_id_shows_six_characters_after_the_prefix() -> None:
    assert task_handle(LONG_A) == "#859af5"


@pytest.mark.parametrize(
    ("full", "shown"),
    [("obl_aaa", "#aaa"), ("obl_seed_1", "#seed_1"), ("obl_", "#"), ("obl_seed_12345", "#seed_1")],
)
def test_a_short_seed_shows_what_there_is(full: str, shown: str) -> None:
    assert task_handle(full) == shown


@pytest.mark.parametrize(
    "typed",
    [
        LONG_A,
        "#859af5",
        "859af5",
        "#859af54",
        "859af54122b8",  # pragma: allowlist secret
        "obl_859af5",
        "#859AF5",
    ],
)
def test_the_full_id_a_handle_and_a_longer_prefix_resolve(typed: str) -> None:
    assert resolve_task_ref(typed, IDS) == TaskRefMatch.found(LONG_A)


def test_five_characters_are_not_enough() -> None:
    assert resolve_task_ref("#859af", IDS) == TaskRefMatch.none()
    assert resolve_task_ref("859af", IDS) == TaskRefMatch.none()


def test_two_matches_are_ambiguous_and_never_guessed() -> None:
    both = resolve_task_ref("#859af5", [LONG_A, "obl_859af5ffffffffffffffffffffffffff"])
    assert both.ambiguous is True and both.full is None
    # A longer prefix tells them apart again.
    assert resolve_task_ref("#859af54", [LONG_A, "obl_859af5ffffffffffffffffffffffffff"]).full == (
        LONG_A
    )


@pytest.mark.parametrize("typed", ["#", "", "#zzzzzz", "#85 9af5", "obl_", "#859af5\n"])
def test_what_is_not_an_identifier_matches_nothing(typed: str) -> None:
    assert resolve_task_ref(typed, IDS) == TaskRefMatch.none()


def test_an_exact_full_id_wins_even_when_it_is_not_hex() -> None:
    assert resolve_task_ref("obl_seed_1", ["obl_seed_1", "obl_seed_2"]) == TaskRefMatch.found(
        "obl_seed_1"
    )
