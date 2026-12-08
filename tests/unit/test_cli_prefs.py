"""D11.9a: `cli.json`, the owner's saved look (design v2 section 8.3 d), and the two verbs.

Round trip, fail-safe on a corrupt, oversized, newer or half-valid file, owner-only write, and the
two verbs end to end through the program (no database needed).
"""

from __future__ import annotations

import io
import json
import os
import stat
from pathlib import Path

import pytest

from pa import app
from pa.cli.prefs import MAX_BYTES, PREFS_FILE, SCHEMA, CliPrefs, load_prefs, prefs_path, save_prefs
from pa.cli.program import ProgramSeams


def test_a_missing_file_is_the_defaults_without_a_problem(tmp_path: Path) -> None:
    loaded = load_prefs(tmp_path)
    assert loaded.prefs == CliPrefs() and loaded.problem is None
    assert CliPrefs() == CliPrefs(skin=None, theme="auto", screen_reader=False, menus=True)


def test_round_trip_and_the_file_holds_only_the_schema_and_four_keys(tmp_path: Path) -> None:
    prefs = CliPrefs(skin="harbor", theme="light", screen_reader=True, menus=False)
    save_prefs(tmp_path, prefs)
    assert load_prefs(tmp_path) == type(load_prefs(tmp_path))(prefs, None)
    document = json.loads(prefs_path(tmp_path).read_text(encoding="utf-8"))
    assert document == {
        "schema": SCHEMA,
        "skin": "harbor",
        "theme": "light",
        "screen_reader": True,
        "menus": False,
    }


def test_saving_creates_the_folder_and_leaves_no_temporary_file(tmp_path: Path) -> None:
    folder = tmp_path / "data" / "john"
    save_prefs(folder, CliPrefs(skin="ember"))
    assert sorted(p.name for p in folder.iterdir()) == [PREFS_FILE]


@pytest.mark.skipif(os.name == "nt", reason="Windows ignores POSIX modes")
def test_the_file_is_owner_only(tmp_path: Path) -> None:
    save_prefs(tmp_path, CliPrefs())
    mode = stat.S_IMODE(prefs_path(tmp_path).stat().st_mode)
    assert mode & 0o077 == 0


@pytest.mark.parametrize(
    "content",
    [
        b"{not json",
        b"",
        b"\xff\xfe\x00",  # not UTF-8
        b"[]",
        b'"skin"',
        b"null",
        b'{"skin": "ember"}',  # no schema
        b'{"schema": "1"}',
        b'{"schema": true}',
        b'{"schema": 0}',
    ],
)
def test_a_corrupt_file_gives_the_defaults_and_a_problem(tmp_path: Path, content: bytes) -> None:
    prefs_path(tmp_path).write_bytes(content)
    loaded = load_prefs(tmp_path)
    assert loaded.prefs == CliPrefs()
    assert loaded.problem == "invalid"


def test_an_oversized_file_is_not_read(tmp_path: Path) -> None:
    prefs_path(tmp_path).write_bytes(b"{" + b" " * (MAX_BYTES + 10) + b"}")
    loaded = load_prefs(tmp_path)
    assert loaded.prefs == CliPrefs() and loaded.problem == "invalid"


def test_a_newer_schema_gives_the_defaults_and_says_so(tmp_path: Path) -> None:
    prefs_path(tmp_path).write_text(json.dumps({"schema": SCHEMA + 1, "skin": "ember"}))
    loaded = load_prefs(tmp_path)
    assert loaded.prefs == CliPrefs() and loaded.problem == "newer"


def test_a_value_this_version_does_not_know_is_defaulted_and_the_rest_is_kept(
    tmp_path: Path,
) -> None:
    prefs_path(tmp_path).write_text(
        json.dumps({"schema": 1, "skin": "neon", "theme": "light", "menus": "yes"})
    )
    loaded = load_prefs(tmp_path)
    assert loaded.prefs == CliPrefs(skin=None, theme="light", screen_reader=False, menus=True)
    assert loaded.problem == "invalid"


def test_unknown_keys_are_ignored_and_never_written_back(tmp_path: Path) -> None:
    prefs_path(tmp_path).write_text(json.dumps({"schema": 1, "skin": "mono", "token": "x"}))
    loaded = load_prefs(tmp_path)
    assert loaded.prefs.skin == "mono" and loaded.problem is None
    save_prefs(tmp_path, loaded.prefs)
    assert "token" not in prefs_path(tmp_path).read_text(encoding="utf-8")


def test_a_path_that_cannot_be_read_is_unreadable_not_a_crash(tmp_path: Path) -> None:
    prefs_path(tmp_path).mkdir()  # a directory where the file should be
    loaded = load_prefs(tmp_path)
    assert loaded.prefs == CliPrefs() and loaded.problem in {None, "unreadable"}


# --- the verbs, through the program ---------------------------------------------------------------


class Out(io.StringIO):
    def isatty(self) -> bool:
        return False


def run(tmp_path: Path, *argv: str, env: dict[str, str] | None = None) -> tuple[int, str]:
    out = Out()
    seams = ProgramSeams(
        stdout=out,
        env={"COLUMNS": "80", **(env or {})},
        env_path=tmp_path / ".env",
        stdin_tty=lambda: False,
        history=False,
    )
    # `PA_DATA_DIR` is read by the settings, so the verb writes inside the temporary folder.
    previous = os.environ.get("PA_DATA_DIR")
    os.environ["PA_DATA_DIR"] = str(tmp_path / "data")
    try:
        code = app.main(list(argv), prog="john", seams=seams)
    finally:
        if previous is None:
            del os.environ["PA_DATA_DIR"]
        else:
            os.environ["PA_DATA_DIR"] = previous
    return code, out.getvalue()


def test_skin_lists_the_four_and_marks_the_chosen_one(tmp_path: Path) -> None:
    code, out = run(tmp_path, "skin")
    assert code == 0
    for name in ("ember", "harbor", "ansi", "mono"):
        assert name in out
    assert "ember" in out.split("chosen")[0].splitlines()[-1]  # the default is the chosen one


def test_skin_saves_the_choice_and_theme_the_polarity(tmp_path: Path) -> None:
    code, out = run(tmp_path, "skin", "harbor")
    assert code == 0 and "Skin set to harbor." in out
    code, out = run(tmp_path, "theme", "light")
    assert code == 0 and "Background set to light." in out
    loaded = load_prefs(tmp_path / "data")
    assert (loaded.prefs.skin, loaded.prefs.theme, loaded.problem) == ("harbor", "light", None)
    _, shown = run(tmp_path, "theme")
    assert "light" in shown


def test_an_unknown_skin_or_theme_is_one_sentence_with_the_fix_and_exit_1(tmp_path: Path) -> None:
    code, out = run(tmp_path, "skin", "neon")
    assert code == 1 and "no skin called neon" in out and "john skin" in out
    code, out = run(tmp_path, "theme", "pink")
    assert code == 1 and "dark, light or auto" in out
    assert not prefs_path(tmp_path / "data").exists()


def test_an_environment_override_is_named_after_saving(tmp_path: Path) -> None:
    code, out = run(tmp_path, "skin", "harbor", env={"JOHN_SKIN": "ansi"})
    assert code == 0 and "JOHN_SKIN is set" in out
    assert load_prefs(tmp_path / "data").prefs.skin == "harbor"  # saved anyway


def test_a_corrupt_file_is_replaced_by_the_next_choice(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    prefs_path(tmp_path / "data").write_text("{broken")
    code, _ = run(tmp_path, "skin", "mono")
    assert code == 0
    loaded = load_prefs(tmp_path / "data")
    assert loaded.prefs.skin == "mono" and loaded.problem is None


def test_skin_with_colour_turned_off_says_so_instead_of_blaming_the_terminal(
    tmp_path: Path,
) -> None:
    """With NO_COLOR the list shows mono; "this terminal has 16 colours" would be a wrong reason."""
    code, out = run(tmp_path, "skin", env={"NO_COLOR": "1", "TERM": "xterm-256color"})
    assert code == 0
    assert "Colour is turned off here" in out
    assert "has 16 colours" not in out
