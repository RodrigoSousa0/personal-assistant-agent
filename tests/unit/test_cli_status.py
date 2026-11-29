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
from tests.cli_support import NOW, USER, assert_snapshot, healthy_inputs, make_ui, problem_inputs

from pa.cli.render import mask_id
from pa.cli.screens import draw_status
from pa.cli.theme import ASCII, UNICODE
from pa.cli.views import (
    OllamaProbe,
    SourceInfo,
    StatusInputs,
    TelegramInfo,
    build_status_view,
    fix_to_json,
    status_to_json,
)
from pa.ops.run_status import RuntimeView


def render(inputs: StatusInputs, profile: str = "plain80") -> str:
    ui, buffer = make_ui(profile)
    view = build_status_view(
        inputs, compact=ui.profile.compact, mask=lambda uid: mask_id(uid, ui.glyphs)
    )
    draw_status(ui, view)
    return buffer.getvalue()


HEALTHY_80 = """\
John AI · personal mode · owner_demo

✓ Healthy. 1 thing is waiting for you: john tasks

Runtime
  ✓ John AI            running, last tick 12 s ago
Model
  ✓ pa-qwen3.5-4b:8k   loaded, context 8192
  ✓ Search             finds your words and their meaning
Sources
  ✓ Gmail              last read 6 min ago
  ✓ Google Calendar    last read 6 min ago
Telegram
  ✓ @john_example_bot  paired with •••••4821, last poll 3 s ago
Tasks
  ✓ Open               2
  ! Proposed tasks     1 waiting for your decision
      → john tasks
  ✓ Approvals          none waiting
"""

PROBLEMS_80 = """\
John AI · personal mode · owner_demo

! 3 things need attention. Start with: john run

Runtime
  ○ John AI            not running, last seen 09:12 today
      → john run  (keep that window open)
Model
  ✓ pa-qwen3.5-4b:8k   installed, loads when needed
  ! Search             finds your words only (meaning needs the model)
      → ollama pull nomic-embed-text
Sources
  ! Gmail              Google is limiting requests (3 tries in a row)
      → Nothing to do: John AI retries on its own.
  ✓ Google Calendar    last read 6 min ago
Telegram
  ✓ @john_example_bot  paired with •••••4821, last poll 14 min ago
Tasks
  ✓ Open               2
  ✓ Proposed tasks     none waiting
  ! Approvals          1 outcome unknown (John AI will not retry)
      → Check the result yourself, then run john why 3f2a9c
"""

PROBLEMS_60 = """\
John AI · personal mode · owner_demo

! 3 things need attention. Start with: john run

Runtime
  ○ John AI            not running, last seen 09:12
      → john run
Model
  ✓ pa-qwen3.5-4b:8k   installed, loads when needed
  ! Search             finds your words only
      → ollama pull nomic-embed-text
Sources
  ! Gmail              Google is limiting requests
      → Nothing to do: John AI retries.
  ✓ Google Calendar    last read 6 min ago
Telegram
  ✓ @john_example_bot
      paired with •••••4821, last poll 14 min ago
Tasks
  ✓ Open               2
  ✓ Proposed tasks     none waiting
  ! Approvals          1 outcome unknown
      → Check it yourself: john why 3f2a9c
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
            "context is 4096, John AI needs 8192",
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
    assert "john resume gmail" in render(
        replace(healthy_inputs(), sources=(SourceInfo("c", "gmail", "paused", None),))
    )
    assert "disconnected" in render(
        replace(healthy_inputs(), sources=(SourceInfo("c", "gmail", "revoked", None),))
    )
    assert "Google no longer accepts the saved sign-in" in one(
        sync_failures=2, last_failure="permission_denied"
    )
    assert "John AI cannot reach Google (3 tries in a row)" in one(
        sync_failures=3, last_failure="source_unavailable"
    )
    unreadable = one(quarantined=2, oldest_gap_at=NOW - timedelta(days=3))
    assert "2 unreadable items, the oldest from 3 d ago" in unreadable
    # D3.20b: neither of these is an unreadable item.
    capped = one(coverage_gaps=1)
    assert "older mail not ingested (rebuild cap reached)" in capped
    assert "unreadable" not in capped and "last read" in capped
    undeleted = one(unapplied_deletes=2, quarantined=1, oldest_gap_at=NOW - timedelta(days=1))
    assert "2 deletes could not be applied" in undeleted and "unreadable" not in undeleted


def test_demo_mode_adds_the_block_and_the_warning_title() -> None:
    out = render(replace(healthy_inputs(), mode="fixture", env_path="C:\\Users\\demo\\john\\.env"))
    assert out.startswith("John AI · demo mode · owner_demo\n")
    assert "! Demo mode. John AI uses synthetic data and none of your accounts." in out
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
    # P6: a fix is a command and a note, never a sentence with a command buried in it.
    not_running = next(p for p in data["problems"] if p["code"] == "not_running")  # type: ignore[index, union-attr]
    assert not_running["fix"] == [{"command": "john run", "note": "keep that window open"}]
    assert fix_to_json("Check the result yourself, then run `john why obl_3f2a9c`") == {
        "command": "john why obl_3f2a9c",
        "note": "Check the result yourself, then run",
    }
    assert fix_to_json("Nothing to do: John AI retries on its own.") == {
        "command": None,
        "note": "Nothing to do: John AI retries on its own.",
    }
    assert fix_to_json("ollama create pa:8k -f models/Modelfile") == {
        "command": "ollama create pa:8k -f models/Modelfile",
        "note": None,
    }


def test_verbose_adds_internal_names_only_there() -> None:
    inputs = healthy_inputs()
    ui, buffer = make_ui("plain80", verbose=True)
    draw_status(ui, build_status_view(inputs, mask=lambda uid: str(uid)[-4:]))
    assert "con_gmail" in buffer.getvalue() and "generation" in buffer.getvalue()
    assert "con_gmail" not in render(inputs)


def test_glyph_sets_are_the_same_width_per_marker() -> None:
    for name in ("done", "failed", "attention", "todo", "skipped"):
        assert len(getattr(UNICODE, name)) == len(getattr(ASCII, name)) == 1


def test_an_unknown_outcome_is_never_called_sent() -> None:
    """`unknown` means nobody knows whether the effect happened (AGENTS.md: outcomes are
    `confirmed`, `known_not_sent` or `unknown`), so no terminal phrase for it may say "sent". The
    `/why` trail says "outcome unknown, not retried" and the screens around it must agree."""
    import re

    from pa.cli import voice
    from pa.cli.views import build_banner_view

    sent = re.compile(r"\bsent\b", re.IGNORECASE)
    phrases = [
        voice.ACTION_PHRASES["unknown"],
        voice.ACTION_LOG["unknown"][1],
        voice.ACTIVITY_PHRASES[("action", "unknown")][1],
    ]
    inputs = replace(problem_inputs(), unconfirmed=1, unconfirmed_by_hand=2)
    view = build_status_view(inputs)
    actions = [row for _, rows in view.blocks for row in rows if row.area == "actions"]
    assert {row.code for row in actions} >= {"unconfirmed", "unconfirmed_by_hand"}
    for row in actions:
        if row.code.startswith("unconfirmed"):
            phrases += [row.detail, row.detail_compact or ""]
    phrases += [row.text for row in build_banner_view(inputs).rows if "check by hand" in row.text]
    phrases += [row.text for row in build_banner_view(inputs).rows if "outcome" in row.text]
    assert len(phrases) == 3 + 4 + 2
    for phrase in phrases:
        assert "unknown" in phrase, phrase
        assert not sent.search(phrase), phrase
