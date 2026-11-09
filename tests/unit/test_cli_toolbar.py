"""D11.9c: the session toolbar (v2 section 2.6): its values, its width tiers and its sources.

Pure data, no terminal: `toolbar_facts` reads the same `StatusInputs` as the banner, `build_toolbar`
fits it to a width. The mock-ups of the design are the expected text.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from itertools import pairwise

import pytest
from tests.cli_support import NOW, assert_snapshot, healthy_inputs, problem_inputs

from pa.channel.quiet_hours import QuietHours
from pa.cli.render import Marker
from pa.cli.theme import ASCII, UNICODE, Role
from pa.cli.toolbar import (
    ModelState,
    Segment,
    SourceNote,
    ToolbarFacts,
    build_toolbar,
    plain,
    toolbar_facts,
)
from pa.cli.views import SourceInfo, StatusInputs
from pa.ops.run_status import RuntimeView

QUIET = QuietHours(time(22, 0), time(8, 0))
OWNER = "owner_demo"


def _facts(
    inputs: StatusInputs | None = None,
    *,
    quiet: QuietHours | None = QUIET,
    now: datetime = NOW,
    model: str | None = "resident",
) -> ToolbarFacts:
    inputs = inputs or healthy_inputs()
    runtime = replace(inputs.runtime, model=model)
    return toolbar_facts(replace(inputs, runtime=runtime), owner=OWNER, quiet=quiet, now=now)


def _whatsapp_gone(inputs: StatusInputs) -> StatusInputs:
    gone = SourceInfo("con_wa", "whatsapp", "revoked", None)
    return replace(inputs, sources=(*inputs.sources, gone))


# --- the design's mock-ups ---------------------------------------------------------------------


def test_wide_bar_is_the_design_text() -> None:
    facts = _facts(_whatsapp_gone(healthy_inputs()))
    assert plain(build_toolbar(facts, 80, UNICODE)) == (
        " owner_demo │ ● running │ model ✓ │ ○ WhatsApp not connected │ quiet from 22:00 "
    )


def test_compact_bar_drops_the_owner_and_shortens_the_source() -> None:
    now = datetime(2026, 10, 28, 22, 30, tzinfo=UTC)  # 23:30 in Brussels: inside the window
    facts = _facts(_whatsapp_gone(healthy_inputs()), now=now)
    bar = plain(build_toolbar(facts, 60, UNICODE))
    assert bar == " ● running │ model ✓ │ ○ WhatsApp │ quiet until 08:00 "
    assert len(bar) <= 60


def test_minimal_bar_is_running_the_count_and_a_hint() -> None:
    facts = _facts(_whatsapp_gone(healthy_inputs()))
    bar = plain(build_toolbar(facts, 44, UNICODE))
    assert bar == " ● running · ○ 1 not connected · /help "
    assert len(bar) <= 44


@pytest.mark.parametrize("width", [100, 80, 60, 44])
def test_the_bar_never_exceeds_the_width(width: int) -> None:
    for inputs in (healthy_inputs(), problem_inputs(), _whatsapp_gone(problem_inputs())):
        for glyphs in (UNICODE, ASCII):
            assert len(plain(build_toolbar(_facts(inputs), width, glyphs))) <= width


# --- what is dropped first ---------------------------------------------------------------------


def test_owner_goes_first_then_quiet_hours_then_the_model() -> None:
    facts = replace(
        _facts(_whatsapp_gone(healthy_inputs())),
        problems=(SourceNote(Marker.ATTENTION, "Google Calendar of the family", "limited"),),
    )
    seen: list[tuple[bool, bool, bool]] = []
    for width in range(100, 75, -1):  # the wide tier: owner, then quiet hours, then the model
        bar = plain(build_toolbar(facts, width, UNICODE))
        assert len(bar) <= width
        assert "running" in bar and "Google" in bar  # running and the sources always stay
        seen.append(("owner_demo" in bar, "quiet" in bar, "model" in bar))
    # a segment that is gone never comes back as the terminal narrows, and the order of loss is
    # the owner, then quiet hours, then the model
    for earlier, later in pairwise(seen):
        assert all(not (a is False and b is True) for a, b in zip(earlier, later, strict=True))
    gone = {
        name: next((i for i, row in enumerate(seen) if not row[k]), len(seen))
        for k, name in enumerate(("owner", "quiet", "model"))
    }
    assert gone["owner"] < gone["quiet"] <= gone["model"]
    for width in range(75, 51, -1):  # the compact tier has no owner and keeps the rest if it fits
        bar = plain(build_toolbar(facts, width, UNICODE))
        assert len(bar) <= width and "owner_demo" not in bar
        assert "running" in bar and "Google" in bar


def test_a_long_owner_name_is_the_first_to_go() -> None:
    facts = _facts(_whatsapp_gone(healthy_inputs()))
    long_owner = replace(facts, owner="o" * 40)
    bar = plain(build_toolbar(long_owner, 80, UNICODE))
    assert "ooo" not in bar and "quiet" in bar and "model" in bar


def test_running_and_sources_survive_the_narrowest_bar() -> None:
    facts = _facts(_whatsapp_gone(problem_inputs()))
    bar = plain(build_toolbar(facts, 30, UNICODE))
    assert len(bar) <= 30 and bar.lstrip().startswith("○ not running")


# --- values ------------------------------------------------------------------------------------


def test_the_owner_is_the_argument_not_anything_typed() -> None:
    facts = toolbar_facts(healthy_inputs(), owner="owner_demo", quiet=QUIET, now=NOW)
    assert facts.owner == "owner_demo"
    assert plain(build_toolbar(facts, 100, UNICODE)).count("owner_demo") == 1


def test_running_and_not_running_use_different_markers() -> None:
    up = plain(build_toolbar(_facts(), 100, UNICODE))
    down = plain(build_toolbar(_facts(problem_inputs()), 100, UNICODE))
    assert "● running" in up and "○ not running" in down


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("resident", ModelState.READY),
        ("loading", ModelState.LOADING),
        ("unavailable", ModelState.UNREACHABLE),
        (None, ModelState.UNKNOWN),
    ],
)
def test_model_state_comes_from_the_run_status_record(
    model: str | None, expected: ModelState
) -> None:
    assert _facts(model=model).model is expected


def test_model_is_unknown_when_nothing_is_running_even_if_a_record_is_left() -> None:
    inputs = problem_inputs()  # runtime stopped
    stale = replace(inputs, runtime=RuntimeView(False, "running", NOW, (), "resident", NOW))
    assert toolbar_facts(stale, owner=OWNER, quiet=QUIET, now=NOW).model is ModelState.UNKNOWN


@pytest.mark.parametrize(
    ("model", "text"),
    [
        ("resident", "model ✓"),
        ("loading", "model …"),
        ("unavailable", "model ✗"),
        (None, "model \u2013"),  # the en dash of the design
    ],
)
def test_model_marker_by_state(model: str | None, text: str) -> None:
    assert text in plain(build_toolbar(_facts(model=model), 100, UNICODE))


def test_all_sources_healthy_says_how_many() -> None:
    assert "2 sources ✓" in plain(build_toolbar(_facts(), 100, UNICODE))


def test_the_first_problem_is_named_and_the_rest_counted() -> None:
    inputs = _whatsapp_gone(problem_inputs())  # Gmail is rate limited, WhatsApp is not connected
    bar = plain(build_toolbar(_facts(inputs), 100, UNICODE))
    assert "! Gmail limited +1" in bar


def test_a_sign_in_problem_is_an_error_marker() -> None:
    gmail = SourceInfo(
        "con_gmail", "gmail", "active", NOW, sync_failures=2, last_failure="permission_denied"
    )
    bar = plain(build_toolbar(_facts(replace(healthy_inputs(), sources=(gmail,))), 100, UNICODE))
    assert "✗ Gmail sign-in" in bar


def test_no_source_at_all_is_not_connected() -> None:
    bar = plain(build_toolbar(_facts(replace(healthy_inputs(), sources=())), 100, UNICODE))
    assert "○ Google not connected" in bar


# --- quiet hours -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("utc", "expected"),
    [
        (datetime(2026, 10, 28, 20, 59, tzinfo=UTC), "quiet from 22:00"),  # 21:59 in Brussels
        (datetime(2026, 10, 28, 21, 1, tzinfo=UTC), "quiet until 08:00"),  # 22:01
        (datetime(2026, 10, 28, 7, 0, tzinfo=UTC), "quiet from 22:00"),  # 08:00, window just over
        # The night of 25 October 2026: 03:00 becomes 02:00; both 02:30s are inside the window.
        (datetime(2026, 10, 25, 0, 30, tzinfo=UTC), "quiet until 08:00"),  # 02:30 CEST
        (datetime(2026, 10, 25, 1, 30, tzinfo=UTC), "quiet until 08:00"),  # 02:30 CET
    ],
)
def test_quiet_hours_inside_and_outside_the_window(utc: datetime, expected: str) -> None:
    assert expected in plain(build_toolbar(_facts(now=utc), 100, UNICODE))


def test_quiet_hours_off_leaves_the_segment_out() -> None:
    assert "quiet" not in plain(build_toolbar(_facts(quiet=None), 100, UNICODE))


def test_inside_the_window_the_segment_is_in_accent() -> None:
    inside = _facts(now=NOW + timedelta(hours=8))  # 22:32 Brussels
    segment = next(s for s in build_toolbar(inside, 100, UNICODE) if "quiet" in s.text)
    assert segment.role is Role.ACCENT


# --- roles and the ASCII tier ------------------------------------------------------------------


def test_markers_keep_their_role_colours() -> None:
    bar = build_toolbar(_facts(_whatsapp_gone(healthy_inputs())), 100, UNICODE)
    by_text = {s.text: s.role for s in bar}
    assert by_text["●"] is Role.OK and by_text["✓"] is Role.OK and by_text["○"] is Role.MUTED
    assert next(s for s in bar if s.text == "owner_demo").key


def test_ascii_tier_has_no_unicode() -> None:
    facts = _facts(_whatsapp_gone(healthy_inputs()))
    for width in (100, 60, 44):
        assert plain(build_toolbar(facts, width, ASCII)).isascii()


def test_segment_defaults() -> None:
    assert Segment("x") == Segment("x", None, False)


def test_facts_are_a_plain_record() -> None:
    facts = _facts()
    assert isinstance(facts, ToolbarFacts) and facts.sources_ok == 2 and not facts.problems


# --- snapshots across the profiles' widths -----------------------------------------------------


@pytest.mark.parametrize("width", [100, 80, 60, 44])
def test_toolbar_snapshots(width: int) -> None:
    lines = []
    for label, inputs in (
        ("healthy", healthy_inputs()),
        ("whatsapp", _whatsapp_gone(healthy_inputs())),
        ("problems", _whatsapp_gone(problem_inputs())),
    ):
        facts = _facts(inputs)
        lines.append(f"{label:9}|{plain(build_toolbar(facts, width, UNICODE))}|")
        lines.append(f"{'ascii':9}|{plain(build_toolbar(facts, width, ASCII))}|")
    assert_snapshot("toolbar", "\n".join(lines) + "\n", f"w{width}")
