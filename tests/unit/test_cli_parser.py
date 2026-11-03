"""The words of the command line: the grouped `john --help`, and one sentence for a usage error.

Offline and pure: only the parser is built, nothing is opened.
"""

from __future__ import annotations

import argparse

import pytest

from pa import app
from pa.cli.parser import HIDDEN_VERBS, help_rows, john_help


def registered(prog: str) -> set[str]:
    parser = app.build_parser(prog)
    (sub,) = (a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    return set(sub.choices)


def test_the_help_lists_every_verb_a_person_uses_and_no_plumbing_verb() -> None:
    listed = {verb for _, rows in help_rows() for verb, _, _ in rows}
    verbs = registered("john")
    assert listed <= verbs, f"help names a verb that does not exist: {listed - verbs}"
    assert verbs - listed == HIDDEN_VERBS & verbs, "a verb is neither in the help nor hidden"
    text = john_help()
    for hidden in HIDDEN_VERBS:
        assert f"  {hidden} " not in text


def test_the_help_is_the_sessions_help_run_in_the_shell() -> None:
    """S4: one source. Every session command with a shell verb is there with its own summary."""
    from pa.cli import voice

    text = john_help()
    for spec in voice.COMMANDS:
        if spec.name in {"clear", "quit"}:
            continue
        assert spec.summary in text, spec.name
    for group in voice.GROUPS[:-1]:
        assert group in text


def test_the_help_is_plain_ascii_within_80_columns_and_says_the_exit_codes() -> None:
    text = john_help()
    assert text.isascii() and max(len(line) for line in text.splitlines()) <= 80
    assert "Exit codes: 0 done, 1 something needs attention or failed, 2 wrong usage," in text
    assert text.startswith("John AI CLI")
    for jargon in ("obligation", "nonce", "payload", "(D", "gate G0"):
        assert jargon not in text


def test_john_help_is_what_dash_h_prints_and_pa_keeps_the_developer_verbs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as caught:
        app.main(["--help"], prog="john")
    assert caught.value.code == 0
    assert capsys.readouterr().out == john_help()
    with pytest.raises(SystemExit):
        app.main(["--help"], prog="pa")
    out = capsys.readouterr().out
    assert "<command>" in out and "probe" in out and "{doctor" not in out


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["tsks"], 'John AI does not know "tsks". Did you mean "tasks"? john help lists'),
        (["zzzzzz"], 'John AI does not know "zzzzzz". john help lists the commands.'),
        (["approve"], "john approve needs an approval ID. john inbox lists them."),
        (["why"], "john why needs a task ID. john tasks lists them."),
        (["snooze"], "john snooze needs a task ID. john tasks lists them."),
        (
            ["snooze", "obl_1"],
            "john snooze needs a time. For example: john snooze <task> tomorrow 9am",
        ),
        (["pairing"], "john pairing needs list or approve."),
    ],
)
def test_a_usage_error_is_one_sentence_with_exit_2_and_no_python_names(
    argv: list[str], message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:
        app.main(argv, prog="john")
    assert caught.value.code == 2
    err = capsys.readouterr().err
    assert message in err
    assert "argument" not in err and "choose from" not in err and "usage:" not in err


def test_a_developer_verb_is_not_suggested_to_a_john_user(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        app.main(["fixtur"], prog="john")
    assert "Did you mean" not in capsys.readouterr().err  # `fixture` is not John AI's to offer
    with pytest.raises(SystemExit):
        app.main(["fixtur"], prog="pa")
    assert 'Did you mean "fixture"?' in capsys.readouterr().err


# --- developer commands under john (D4.17c) -------------------------------------------------------


def test_probe_and_eval_are_a_developer_section_of_the_help_not_hidden() -> None:
    assert "probe" not in HIDDEN_VERBS and "eval" not in HIDDEN_VERBS
    groups = dict(help_rows())
    assert [verb for verb, _, _ in groups["Developer"]] == ["probe", "eval"]
    assert list(groups)[-1] == "Developer"  # after the person's own groups
    text = john_help()
    head, _, developer = text.partition("\nDeveloper\n")
    assert "probe" not in head and "eval" not in head  # not mixed into the groups above
    for name in ("tokens", "tools", "runtime", "context", "thinking"):
        assert name in developer.split("Options")[0]
    assert max(len(line) for line in text.splitlines()) <= 80 and text.isascii()


def test_john_eval_hands_the_rest_of_the_line_to_the_harness_in_its_own_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess
    import sys

    from pa.cli import developer

    seen: list[tuple[list[str], str | None]] = []

    def fake_run(command: list[str], *, env: dict[str, str], check: bool) -> object:
        assert check is False
        seen.append((command, env.get(developer.PROG_ENV)))
        return type("Done", (), {"returncode": 7})()

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert app.main(["eval", "run", "work", "--json", "--limit", "2"], prog="john") == 7
    assert app.main(["eval", "--help"], prog="john") == 7  # `--help` is the harness's too
    assert app.main(["eval", "validate", "sim/development"], prog="pa") == 7  # `pa` is an alias
    module = [sys.executable, "-m", "pa.evaluation"]
    assert seen == [
        ([*module, "run", "work", "--json", "--limit", "2"], "john eval"),
        ([*module, "--help"], "john eval"),
        ([*module, "validate", "sim/development"], "pa eval"),
    ]


def test_john_eval_really_starts_the_harness_and_it_names_john(
    capfd: pytest.CaptureFixture[str],
) -> None:
    assert app.main(["eval", "--help"], prog="john") == 0
    out = capfd.readouterr().out
    assert out.startswith("usage: john eval ")
    for command in ("run", "validate", "dev-report", "freeze-sut", "timeline"):
        assert command in out
    assert "python -m" not in out
    assert app.main(["eval", "nonsense"], prog="john") == 2  # the harness's usage error


def test_the_harness_keeps_its_module_entry_and_a_run_process_stays_free_of_scoring(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pa.cli.developer import PROG_ENV
    from pa.evaluation.__main__ import PROG, _build_parser
    from pa.evaluation.__main__ import PROG_ENV as HARNESS_ENV

    assert HARNESS_ENV == PROG_ENV  # one name on both sides of the process boundary
    monkeypatch.delenv(PROG_ENV, raising=False)
    assert PROG == "python -m pa.evaluation"
    assert _build_parser(scoring=True).prog == PROG
    monkeypatch.setenv(PROG_ENV, "john eval")
    assert _build_parser(scoring=True).prog == "john eval"
    parser = _build_parser(scoring=False)
    (sub,) = (a for a in parser._actions if isinstance(a, argparse._SubParsersAction))  # pyright: ignore[reportPrivateUsage] - the registered commands
    assert "validate" not in sub.choices and "run" in sub.choices


def test_no_text_names_a_command_that_does_not_exist() -> None:
    """`john ask` was removed; the owner's text goes to the `john` session. Docs and comments
    must not send a person to it, and the demo must use `john`, not the old `pa` spelling."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    assert "ask" not in registered("john")
    files = [
        *(root / "src").rglob("*.py"),
        root / "docs" / "operations.md",
        root / "docs" / "demo.md",
    ]
    named = [str(f) for f in files if "john ask" in f.read_text(encoding="utf-8")]
    assert named == []
    assert "uv run pa " not in (root / "docs" / "demo.md").read_text(encoding="utf-8")
