"""Test support for the John AI command line: profiles, a recording `Ui` and snapshots.

Every snapshot test fixes the clock (28 October 2026, 14:32 Brussels), the width, the profile, the
IDs, and uses synthetic data only (design spec section 6.3). A snapshot
lives in `tests/snapshots/cli/<name>.<profile>.txt`; `UPDATE_SNAPSHOTS=1` rewrites it.
"""

from __future__ import annotations

import io
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pa.cli.render import Ui
from pa.cli.theme import ASCII, UNICODE, Profile, build_console
from pa.cli.views import OllamaProbe, SourceInfo, StatusInputs, TelegramInfo
from pa.ops.run_status import RuntimeView

NOW = datetime(2026, 10, 28, 13, 32, tzinfo=UTC)  # 14:32 in Brussels (CET)
SNAPSHOTS = Path(__file__).parent / "snapshots" / "cli"

PROFILES: dict[str, dict[str, object]] = {
    # v1: what a pipe gets (no art, no strip); the pinned plain-pipe snapshots live here.
    "plain80": {"unicode": True, "width": 80, "color": False},
    "ascii80": {"unicode": False, "width": 80, "color": False},
    "plain60": {"unicode": True, "width": 60, "color": False},
    "ascii60": {"unicode": False, "width": 60, "color": False},
    "color80": {"unicode": True, "width": 80, "color": True},
    # v2 (D11.9): a terminal, so art, title strips, rules, gutter and record bars are drawn.
    "strip80": {"unicode": True, "width": 80, "color": False, "decor": True},
    "strip60": {"unicode": True, "width": 60, "color": False, "decor": True},
    "mono80": {"unicode": True, "width": 80, "color": False, "decor": True, "styles": True},
    "ember80": {"unicode": True, "width": 80, "color": True, "decor": True, "skin": "ember"},
    "ember_light80": {
        "unicode": True,
        "width": 80,
        "color": True,
        "decor": True,
        "skin": "ember",
        "polarity": "light",
    },
    "harbor80": {"unicode": True, "width": 80, "color": True, "decor": True, "skin": "harbor"},
    "narrow60": {"unicode": True, "width": 60, "color": True, "decor": True, "skin": "ember"},
    "ansi80": {"unicode": True, "width": 80, "color": True, "decor": True, "skin": "ansi"},
    "emoji80": {
        "unicode": True,
        "width": 80,
        "color": True,
        "decor": True,
        "skin": "ember",
        "emoji": True,
    },
    "ascii79": {
        "unicode": False,
        "width": 79,
        "color": True,
        "decor": True,
        "skin": "ansi",
        "legacy": True,
    },
    "sr80": {"unicode": True, "width": 80, "color": False, "screen_reader": True},
}


def make_profile(name: str = "plain80", width: int | None = None) -> Profile:
    spec = PROFILES[name]
    w = width or int(str(spec["width"]))
    unicode_ok = bool(spec["unicode"])
    color = bool(spec["color"])
    skin = str(spec.get("skin", "ansi" if color else "mono"))
    named = skin in {"ember", "harbor"}
    return Profile(
        color=color,
        styles=bool(spec.get("styles", color)),
        unicode=unicode_ok,
        live=False,
        legacy=bool(spec.get("legacy", False)),
        width=w,
        compact=w < 72,
        glyphs=UNICODE if unicode_ok else ASCII,
        color_system="truecolor" if named else "standard",
        polarity=str(spec.get("polarity", "dark")) if named else None,
        skin=skin,
        emoji=bool(spec.get("emoji", False)),
        screen_reader=bool(spec.get("screen_reader", False)),
        decor=bool(spec.get("decor", False)),
    )


def make_ui(
    name: str = "plain80",
    width: int | None = None,
    *,
    verbose: bool = False,
    in_session: bool = False,
) -> tuple[Ui, io.StringIO]:
    buffer = io.StringIO()
    profile = make_profile(name, width)
    ui = Ui(
        build_console(profile, buffer),
        profile,
        in_session=in_session,
        verbose=verbose,
    )
    return ui, buffer


def assert_snapshot(name: str, text: str, profile: str = "plain80") -> None:
    """Compare `text` with the stored rendering, or write it when `UPDATE_SNAPSHOTS=1`."""
    path = SNAPSHOTS / f"{name}.{profile}.txt"
    text = text.replace("\x1b", "<ESC>")  # a coloured snapshot stays readable and diffable
    if os.environ.get("UPDATE_SNAPSHOTS") == "1" or not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        if not path.exists():  # pragma: no cover - defensive
            raise AssertionError(f"could not write {path}")
        if os.environ.get("UPDATE_SNAPSHOTS") != "1":
            raise AssertionError(
                f"snapshot {path.name} was missing and has been written; review it"
            )
        return
    expected = path.read_text(encoding="utf-8")
    assert text == expected, f"snapshot {path.name} differs"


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
