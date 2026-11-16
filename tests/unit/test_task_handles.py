"""D11.10: the short task handle (`#859af5`) the owner reads and types, and how a typed
reference resolves to one obligation ID. Pure logic; the channel renderers are covered in
`tests/integration/test_task_handles.py`."""

from __future__ import annotations

import pytest

from pa.channel.owner_text import task_handle, task_handles
from pa.channel.task_refs import task_ref_start

LONG_A = "obl_859af54122b84437ae1ba0872ae7dbbd"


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
    [LONG_A, "#859af5", "859af5", "#859af54", "obl_859af5", "#859AF5"],
)
def test_a_full_id_a_handle_or_a_longer_start_reads_as_the_start_of_an_id(typed: str) -> None:
    start = task_ref_start(typed)
    assert start is not None and LONG_A[4:].startswith(start)


@pytest.mark.parametrize(
    "typed", ["#", "", "#859af", "859af", "#zzzzzz", "#85 9af5", "obl_", "#859af5\n", "#859af5%"]
)
def test_what_is_not_an_identifier_start_reads_as_nothing(typed: str) -> None:
    assert task_ref_start(typed) is None


def test_a_list_grows_only_the_handles_that_collide_within_it() -> None:
    clash = "obl_859af5ffffffffffffffffffffffffff"
    other = "obl_0123456789abcdef0123456789abcdef"

    shown = task_handles([LONG_A, clash, other, LONG_A])

    assert shown == {LONG_A: "#859af541", clash: "#859af5ff", other: "#012345"}
    assert task_handles([LONG_A]) == {LONG_A: "#859af5"}  # alone, it stays short
