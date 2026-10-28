"""`john status`: the dashboard of design spec section 4d, drawn from plain inputs.

The expected texts are the plain mock-ups of the spec, character for character: this is the
"implement the screens as drawn" check. Inputs are built by hand, so every row of the catalogue
can be reached without a database, Ollama or Telegram.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta

import pytest
from tests.cli_support import NOW, assert_snapshot, make_ui

from pa.cli.render import mask_id
from pa.cli.screens import draw_status
from pa.cli.theme import ASCII, UNICODE
from pa.cli.views import (
    OllamaProbe,
    SourceInfo,
    StatusInputs,
    TelegramInfo,
    build_status_view,
    status_to_json,
)
from pa.ops.run_status import RuntimeView

USER = 1234564821  # masks to the last four digits only


def healthy_inputs() -> StatusInputs:
    return StatusInputs(
        mode="personal",
        owner="owner_demo",
        now=NOW,
        db_path="C:\\Users\\demo\\AppData\\Local\\personal-assistant-agent\\pa.db",
        runtime=RuntimeView(True, "running", NOW - timedelta(seconds=12), ()),
        sources=(
            SourceInfo("con_gmail", "gmail", "active", NOW - timedelta(minutes=6)),
            SourceInfo("con_cal", "google_calendar", "active", NOW - timedelta(minutes=6)),
        ),
        open_tasks=2,
        proposed_tasks=1,
        approvals_waiting=0,
        approvals_expired=0,
        ollama=OllamaProbe(True, True, True, 8192),
        telegram=TelegramInfo(
            True, "john_example_bot", USER, last_poll_at=NOW - timedelta(seconds=3)
        ),
        hybrid_search=True,
    )


def problem_inputs() -> StatusInputs:
    return replace(
        healthy_inputs(),
        runtime=RuntimeView(False, "stopped", NOW - timedelta(hours=5, minutes=20), ()),
        sources=(
            SourceInfo(
                "con_gmail",
                "gmail",
                "active",
                NOW - timedelta(minutes=2),
                sync_failures=3,
                last_failure="rate_limited",
            ),
            SourceInfo("con_cal", "google_calendar", "active", NOW - timedelta(minutes=6)),
        ),
        ollama=OllamaProbe(True, True, False),
        telegram=TelegramInfo(
            True, "john_example_bot", USER, last_poll_at=NOW - timedelta(minutes=14)
        ),
        proposed_tasks=0,
        unconfirmed=1,
        unconfirmed_obligation="obl_3f2a9c",
        search_degraded=True,
    )


def render(inputs: StatusInputs, profile: str = "plain80") -> str:
    ui, buffer = make_ui(profile)
    view = build_status_view(
        inputs, compact=ui.profile.compact, mask=lambda uid: mask_id(uid, ui.glyphs)
    )
    draw_status(ui, view)
    return buffer.getvalue()


HEALTHY_80 = """\
John AI · personal mode · owner_demo

✓ Healthy. 1 thing is waiting for you.

Runtime
  ✓ John               running, last tick 12 s ago
Model
  ✓ pa-qwen3.5-4b:8k   loaded, context 8192
  ✓ Search             exact words and meaning
Sources
  ✓ Gmail              last read 6 min ago
  ✓ Google Calendar    last read 6 min ago
Telegram
  ✓ @john_example_bot  paired with •••••4821, last poll 3 s ago
Tasks
  ✓ Open               2
  ! Proposed           1 waiting for your decision
      → john tasks
  ✓ Approvals          none waiting
"""

PROBLEMS_80 = """\
John AI · personal mode · owner_demo

! 3 things need attention. Start with: john run

Runtime
  ○ John               not running, last seen 09:12 today
      → john run  (keep that window open)
Model
  ✓ pa-qwen3.5-4b:8k   installed, loads when needed
  ! Search             exact words only (meaning search needs a model)
      → ollama pull nomic-embed-text
Sources
  ! Gmail              Google is limiting requests (3 tries in a row)
      → Nothing to do: John retries on its own.
  ✓ Google Calendar    last read 6 min ago
Telegram
  ✓ @john_example_bot  paired with •••••4821, last poll 14 min ago
Tasks
  ✓ Open               2
  ✓ Proposed           none waiting
  ! Approvals          1 sent but never confirmed (John will not retry)
      → Check the result yourself, then run john why obl_3f2a9c
"""

PROBLEMS_60 = """\
John AI · personal mode · owner_demo

! 3 things need attention.
  Start with: john run

Runtime
  ○ John               not running, last seen 09:12
      → john run
Model
  ✓ pa-qwen3.5-4b:8k   installed, loads when needed
  ! Search             exact words only (no meaning search)
      → ollama pull nomic-embed-text
Sources
  ! Gmail              Google is limiting requests
      → Nothing to do: John retries.
  ✓ Google Calendar    last read 6 min ago
Telegram
  ✓ @john_example_bot
      paired with •••••4821, last poll 14 min ago
Tasks
  ✓ Open               2
  ✓ Proposed           none waiting
  ! Approvals          1 sent, never confirmed
      → Check it yourself: john why obl_3f2a9c
"""

HEALTHY_ASCII = (
    HEALTHY_80.replace("✓", "+").replace("→", "->").replace("•", "*").replace(" · ", " | ")
)


def at_0912(inputs: StatusInputs) -> StatusInputs:
    """Brussels 09:12 on the day of NOW is 08:12 UTC."""
    return replace(
        inputs,
        runtime=RuntimeView(False, "stopped", NOW.replace(hour=8, minute=12), ()),
    )


def test_healthy_status_is_the_spec_mockup() -> None:
    assert render(healthy_inputs()) == HEALTHY_80


def test_status_with_problems_is_the_spec_mockup_at_80_and_60() -> None:
    inputs = at_0912(problem_inputs())
    assert render(inputs) == PROBLEMS_80
    assert render(inputs, "plain60") == PROBLEMS_60


def test_status_ascii_profile_is_the_healthy_mockup_in_ascii() -> None:
    text = render(healthy_inputs(), "ascii80")
    assert text == HEALTHY_ASCII
    assert text.isascii()


def test_status_snapshots_are_pinned() -> None:
    for profile in ("plain80", "ascii80", "plain60"):
        assert_snapshot("status_healthy", render(healthy_inputs(), profile), profile)
        assert_snapshot("status_problems", render(at_0912(problem_inputs()), profile), profile)


def test_verdict_counts_problems_and_ignores_self_healing_rows() -> None:
    view = build_status_view(at_0912(problem_inputs()))
    assert view.attention == 3  # runtime, search, unconfirmed; the Gmail retry heals itself
    assert view.first_fix == "john run"
    healthy = build_status_view(healthy_inputs())
    assert (healthy.attention, len(healthy.decisions), healthy.verdict) == (0, 1, "healthy")
    quiet = build_status_view(replace(healthy_inputs(), proposed_tasks=0))
    assert quiet.verdict == "all_good"


def test_every_problem_row_has_a_fix_line() -> None:
    """P1: the number of problem rows equals the number of fix lines (counting rows, not lines)."""
    for inputs in (healthy_inputs(), at_0912(problem_inputs())):
        view = build_status_view(inputs)
        for _, group in view.blocks:
            for row in group:
                if row.is_problem or row.is_decision:
                    assert row.fix, row.label


@pytest.mark.parametrize(
    ("change", "text", "fix"),
    [
        (dict(runtime=RuntimeView(False, None, None, ())), "never started", "john run"),
        (
            dict(ollama=OllamaProbe(False)),
            "not reachable at http://127.0.0.1:11434",
            "Start the Ollama app, then run john status",
        ),
        (dict(ollama=OllamaProbe(True, False)), "not installed", "ollama pull qwen3.5:4b"),
        (
            dict(ollama=OllamaProbe(True, True, True, 4096)),
            "context is 4096, John needs 8192",
            "ollama create pa-qwen3.5-4b:8k -f models/Modelfile",
        ),
        (
            dict(telegram=TelegramInfo(False)),
            "not set up",
            "john onboard telegram",
        ),
        (
            dict(telegram=TelegramInfo(True, "john_example_bot", USER, conflict=True)),
            "another program is polling this bot",
            "Stop the other program",
        ),
        (
            dict(telegram=TelegramInfo(True, "john_example_bot", USER, token_rejected=True)),
            "Telegram no longer accepts the saved token",
            "john onboard telegram",
        ),
        (dict(approvals_waiting=1, proposed_tasks=0), "1 waiting for you", "john inbox"),
    ],
)
def test_catalogue_rows_and_their_fixes(change: dict[str, object], text: str, fix: str) -> None:
    out = render(replace(healthy_inputs(), **change))  # type: ignore[arg-type]
    assert text in out
    assert fix in out


def test_source_rows_cover_the_catalogue() -> None:
    def one(**kw: object) -> str:
        source = SourceInfo("con_gmail", "gmail", "active", NOW - timedelta(minutes=6), **kw)  # type: ignore[arg-type]
        return render(replace(healthy_inputs(), sources=(source,)))

    assert "waiting for the first read" in render(
        replace(healthy_inputs(), sources=(SourceInfo("c", "gmail", "active", None),))
    )
    assert "paused" in render(
        replace(healthy_inputs(), sources=(SourceInfo("c", "gmail", "paused", None),))
    )
    assert "/resume gmail" in render(
        replace(healthy_inputs(), sources=(SourceInfo("c", "gmail", "paused", None),))
    )
    assert "disconnected" in render(
        replace(healthy_inputs(), sources=(SourceInfo("c", "gmail", "revoked", None),))
    )
    assert "Google no longer accepts the saved sign-in" in one(
        sync_failures=2, last_failure="permission_denied"
    )
    assert "John cannot reach Google (3 tries in a row)" in one(
        sync_failures=3, last_failure="source_unavailable"
    )
    unreadable = one(quarantined=2, oldest_gap_at=NOW - timedelta(days=3))
    assert "2 unreadable items, the oldest from 3 d ago" in unreadable


def test_demo_mode_adds_the_block_and_the_warning_title() -> None:
    out = render(replace(healthy_inputs(), mode="fixture", env_path="C:\\Users\\demo\\john\\.env"))
    assert out.startswith("John AI · demo mode · owner_demo\n")
    assert "! Demo mode. John uses synthetic data and none of your accounts." in out
    assert "→ To use your own accounts, set PA_MODE=personal in C:\\Users\\demo\\john\\.env" in out


def test_status_json_has_a_schema_and_no_content() -> None:
    data = status_to_json(build_status_view(at_0912(problem_inputs())))
    assert data["schema"] == 1
    assert data["attention"] == 3
    assert data["verdict"] == "attention"
    assert {p["code"] for p in data["problems"]} >= {"not_running", "search_degraded"}  # type: ignore[index, union-attr]
    text = json.dumps(data)
    assert "4821" not in text and "owner_demo" in text  # the owner name is not content
    assert "run" in text


def test_verbose_adds_internal_names_only_there() -> None:
    inputs = healthy_inputs()
    ui, buffer = make_ui("plain80", verbose=True)
    draw_status(ui, build_status_view(inputs, mask=lambda uid: str(uid)[-4:]))
    assert "con_gmail" in buffer.getvalue() and "generation" in buffer.getvalue()
    assert "con_gmail" not in render(inputs)


def test_glyph_sets_are_the_same_width_per_marker() -> None:
    for name in ("done", "failed", "attention", "todo", "skipped"):
        assert len(getattr(UNICODE, name)) == len(getattr(ASCII, name)) == 1
