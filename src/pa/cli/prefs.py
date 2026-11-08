"""The owner's saved look of the command line: `<data dir>/cli.json` (v2 section 8.3 d).

Four keys and a schema number, nothing else: the skin, the background polarity, whether a screen
reader is in use and whether menus are on. It is owner-local and holds no secret, no name and no
token, so a copy of it tells nobody anything. It is separate from `.env` because it is a person's
taste, not a setting of the assistant.

Reading never raises and never blocks the command: a missing file gives the defaults, and a file
that cannot be read, is not an object, has a newer schema or holds a value this version does not
know gives the defaults for what is wrong and says so in `PrefsLoad.problem`, which `john doctor`
shows as a warning. The file is written whole and moved into place, so a crash cannot leave half
of it.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from pa.cli.theme import SKIN_NAMES

__all__ = [
    "PREFS_FILE",
    "SCHEMA",
    "CliPrefs",
    "PrefsLoad",
    "load_prefs",
    "prefs_path",
    "save_prefs",
]

PREFS_FILE = "cli.json"
SCHEMA = 1
THEMES = ("dark", "light", "auto")
MAX_BYTES = 4096  # four short keys: anything larger is not this file


@dataclass(frozen=True, slots=True)
class CliPrefs:
    skin: str | None = None  # None: the default skin
    theme: str = "auto"
    screen_reader: bool = False
    menus: bool = True


@dataclass(frozen=True, slots=True)
class PrefsLoad:
    prefs: CliPrefs
    problem: str | None = None  # unreadable, invalid or newer: the defaults are in use


def prefs_path(data_dir: Path) -> Path:
    return data_dir / PREFS_FILE


def load_prefs(data_dir: Path) -> PrefsLoad:
    path = prefs_path(data_dir)
    try:
        if not path.is_file():
            return PrefsLoad(CliPrefs())
        with path.open("rb") as handle:
            raw = handle.read(MAX_BYTES + 1)
    except OSError:
        return PrefsLoad(CliPrefs(), "unreadable")
    if len(raw) > MAX_BYTES:
        return PrefsLoad(CliPrefs(), "invalid")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return PrefsLoad(CliPrefs(), "invalid")
    if not isinstance(data, dict):
        return PrefsLoad(CliPrefs(), "invalid")
    schema = data.get("schema")
    if not isinstance(schema, int) or isinstance(schema, bool):  # `true` is not schema 1
        return PrefsLoad(CliPrefs(), "invalid")
    if schema > SCHEMA:
        return PrefsLoad(CliPrefs(), "newer")
    if schema != SCHEMA:
        return PrefsLoad(CliPrefs(), "invalid")
    defaults = CliPrefs()
    problem: str | None = None

    skin = data.get("skin", defaults.skin)
    if skin is not None and skin not in SKIN_NAMES:
        skin, problem = defaults.skin, "invalid"
    theme = data.get("theme", defaults.theme)
    if theme not in THEMES:
        theme, problem = defaults.theme, "invalid"
    screen_reader = data.get("screen_reader", defaults.screen_reader)
    if not isinstance(screen_reader, bool):
        screen_reader, problem = defaults.screen_reader, "invalid"
    menus = data.get("menus", defaults.menus)
    if not isinstance(menus, bool):
        menus, problem = defaults.menus, "invalid"
    return PrefsLoad(CliPrefs(skin, theme, screen_reader, menus), problem)


def save_prefs(data_dir: Path, prefs: CliPrefs) -> None:
    """Write the four keys and the schema. Raises `OSError` when the folder cannot be written; the
    caller says so in words."""
    document = {
        "schema": SCHEMA,
        "skin": prefs.skin,
        "theme": prefs.theme,
        "screen_reader": prefs.screen_reader,
        "menus": prefs.menus,
    }
    data_dir.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=data_dir, prefix=".cli-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as out:
            out.write(json.dumps(document, indent=2, sort_keys=True) + "\n")
        with contextlib.suppress(OSError):  # Windows ignores the mode; the folder is the owner's
            Path(temporary).chmod(0o600)
        Path(temporary).replace(prefs_path(data_dir))
    except BaseException:
        with contextlib.suppress(OSError):
            Path(temporary).unlink()
        raise
