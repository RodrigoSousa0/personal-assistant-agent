"""Test support for the John AI command line: profiles, a recording `Ui` and snapshots.

Every snapshot test fixes the clock (28 October 2026, 14:32 Brussels), the width, the profile, the
IDs and `JOHN_CMD_PREFIX=""`, and uses synthetic data only (design spec section 6.3). A snapshot
lives in `tests/snapshots/cli/<name>.<profile>.txt`; `UPDATE_SNAPSHOTS=1` rewrites it.
"""

from __future__ import annotations

import io
import os
from datetime import UTC, datetime
from pathlib import Path

from pa.cli.render import Ui
from pa.cli.theme import ASCII, UNICODE, Profile, build_console

NOW = datetime(2026, 10, 28, 13, 32, tzinfo=UTC)  # 14:32 in Brussels (CET)
SNAPSHOTS = Path(__file__).parent / "snapshots" / "cli"

PROFILES: dict[str, dict[str, object]] = {
    "plain80": {"unicode": True, "width": 80, "color": False},
    "ascii80": {"unicode": False, "width": 80, "color": False},
    "plain60": {"unicode": True, "width": 60, "color": False},
    "ascii60": {"unicode": False, "width": 60, "color": False},
    "color80": {"unicode": True, "width": 80, "color": True},
}


def make_profile(name: str = "plain80", width: int | None = None) -> Profile:
    spec = PROFILES[name]
    w = width or int(str(spec["width"]))
    unicode_ok = bool(spec["unicode"])
    color = bool(spec["color"])
    return Profile(
        color=color,
        styles=color,
        unicode=unicode_ok,
        live=False,
        legacy=False,
        width=w,
        compact=w < 72,
        glyphs=UNICODE if unicode_ok else ASCII,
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
        prog="john",
        prefix="",
        in_session=in_session,
        verbose=verbose,
    )
    return ui, buffer


def assert_snapshot(name: str, text: str, profile: str = "plain80") -> None:
    """Compare `text` with the stored rendering, or write it when `UPDATE_SNAPSHOTS=1`."""
    path = SNAPSHOTS / f"{name}.{profile}.txt"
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
