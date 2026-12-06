"""SF-b: the status view's weekly privacy line and its "waiting on others" count."""

from __future__ import annotations

from dataclasses import replace

import pytest
from tests.cli_support import healthy_inputs

from pa.cli.views import build_status_view


def rows_of(view: object, label: str) -> list[str]:
    return [
        row.detail
        for _, group in view.blocks  # type: ignore[attr-defined]  # test helper over a frozen view
        for row in group
        if row.label == label
    ]


@pytest.mark.parametrize(
    ("runs", "hosted", "text"),
    [
        (12, 0, "12 model runs, 0 left this computer"),
        (12, 3, "12 model runs, 3 on Claude"),
        (1, 0, "1 model run, 0 left this computer"),
        (0, 0, "0 model runs, 0 left this computer"),
    ],
)
def test_the_last_seven_days_line_says_how_many_runs_left_the_computer(
    runs: int, hosted: int, text: str
) -> None:
    view = build_status_view(replace(healthy_inputs(), runs_week=runs, runs_week_hosted=hosted))
    assert rows_of(view, "Last 7 days") == [text]


def test_no_line_where_the_runs_were_not_read() -> None:
    assert rows_of(build_status_view(healthy_inputs()), "Last 7 days") == []


def test_waiting_on_others_is_counted_only_when_there_are_some() -> None:
    assert rows_of(build_status_view(healthy_inputs()), "Waiting on others") == []
    view = build_status_view(replace(healthy_inputs(), waiting_others=2))
    assert rows_of(view, "Waiting on others") == ["2"]
    # Information only: it never turns the verdict into an attention.
    assert view.verdict == build_status_view(healthy_inputs()).verdict
