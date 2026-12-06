"""A site's deadline row with invisible, private-use or unassigned characters is dropped (audit
S2): bidi overrides and tag characters can hide instructions in a title the owner never sees."""

from __future__ import annotations

import pytest

from pa.workflows.interpreter import _bad_fields  # pyright: ignore[reportPrivateUsage]
from pa.workflows.model import build_leho_item

DUE = "2026-11-03T12:00:00+01:00"


def row(title: str = "Synthetic lab report", course: str = "Synthetic Course A") -> dict[str, str]:
    return {"item_id": "a101", "title": title, "due": DUE, "course": course}


@pytest.mark.parametrize(
    ("field", "text"),
    [
        ("title", "Lab report ‮exe.tropeR"),  # right-to-left override (Cf)
        ("title", "Lab report \U000e0069\U000e0067\U000e006e"),  # tag characters (Cf)
        ("title", "Lab​report"),  # zero-width space (Cf)
        ("title", "Lab report "),  # private use (Co)
        ("title", "Lab report \U000e0080"),  # unassigned (Cn)
        ("course", "Course ⁦A⁩"),  # bidi isolates (Cf)
    ],
)
def test_a_row_with_hidden_characters_is_refused_by_field(field: str, text: str) -> None:
    with pytest.raises(ValueError) as refused:
        build_leho_item(row(**{field: text}))
    assert _bad_fields(refused.value) == {field}  # counted as a dropped row, field named


def test_plain_and_accented_text_still_builds() -> None:
    built = build_leho_item(row("Relatório  de laboratório", "Curso Sintético"))
    assert built.title == "Relatório de laboratório" and built.course == "Curso Sintético"


@pytest.mark.parametrize(
    ("field", "text"),
    [
        ("item_id", "a1\x1b[2Jb"),  # SEC-250 F3: an ESC sequence in the id (Cc)
        ("title", "Lab \x1b[31mreport"),  # and in the title (Cc)
        ("item_id", "a" * 101),  # the id is capped
    ],
)
def test_control_characters_and_a_long_id_are_refused(field: str, text: str) -> None:
    with pytest.raises(ValueError) as refused:
        build_leho_item({**row(), field: text})
    assert _bad_fields(refused.value) == {field}
