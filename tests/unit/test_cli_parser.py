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


def test_the_help_lists_every_verb_a_person_uses_and_no_developer_verb() -> None:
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
