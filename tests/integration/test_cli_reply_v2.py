# ruff: noqa: F811, RUF001  (a fixture is imported and named again; the glyphs are the design's)
"""D11.9b, seam a: the ask path returns the model's words and the lines code wrote apart, and the
session draws only the second kind behind a record bar (design v2 section 8.3 a, P13).

Two halves. The seam: a real `CliAsk` over the production wiring with a scripted model, so the
split is checked on a turn that really made a result line. The session: a scripted ask path that
returns `Reply` objects (one of them hostile) through the real `Session`, in the profile of a
terminal, a screen reader and a pipe. Synthetic data only.
"""

from __future__ import annotations

import re
from pathlib import Path

import anyio
import pytest

from pa.channel.owner_text import Mark, RecordLine, Span
from pa.cli.reply import Reply, split_reply
from tests.cli_support import PROFILES
from tests.integration.chat_support import Script
from tests.integration.d6_support import World as D6World
from tests.integration.test_ask_john import Prepared, prepared  # noqa: F401  (`prepared` is a fixture)
from tests.integration.test_chat_confirmations import ASKED, confirm_world, terminal_turn
from tests.integration.test_john_cli_session import converse, db  # noqa: F401  (`db` is a fixture)

ANSI = re.compile(r"\x1b\[[0-9;]*m")
MOVED = RecordLine(
    "✅ Moved: Dinner with Mark · 2026-10-31 19:00–21:00", (Span(Mark.STRONG, 9, 25),)
)
ANSWER = "Saturday evening is free. Dinner with Mark has guests, so I need your OK."


@pytest.mark.anyio
async def test_a_real_turn_keeps_the_model_words_and_the_record_lines_apart(
    prepared: Prepared,
) -> None:
    """The scripted model says one sentence; code adds the "needs confirmation" line. The reply is
    the same text as before (`str`), with the two parts as attributes."""
    world = confirm_world(prepared, Script(ASKED))
    cli, reply, _ = await terminal_turn(world, ["n"])
    try:
        assert isinstance(reply, Reply)
        assert reply.model == "I asked you to confirm it."
        assert len(reply.records) == 1 and "Needs confirmation" in reply.records[0]
        assert str(reply) == f"{reply.model}\n\n{reply.records[0]}"  # `str(result)` is today's text
        assert reply.private == ""
    finally:
        await anyio.to_thread.run_sync(cli.close)
    await world.close()


def test_the_split_is_by_structure_and_never_claims_a_shortened_reply_as_code() -> None:
    lines = [RecordLine("✅ Added: x"), RecordLine("⏳ Working")]
    joined = "I did it.\n\n" + "\n".join(lines)
    model, records = split_reply(joined, lines)
    assert (model, records) == ("I did it.", tuple(lines))
    assert split_reply("\n".join(lines), lines) == ("", tuple(lines))  # no model text at all
    # A reply cut to the length limit no longer ends with the lines: all of it is model text.
    assert split_reply("I did it.\n\n✅ Added", lines) == ("I did it.\n\n✅ Added", ())
    assert split_reply("plain", []) == ("plain", ())


def run_turn(db: D6World, tmp_path: Path, profile: str, reply: Reply) -> str:
    code, out, _ = converse(
        db, tmp_path, "can dinner with Mark move to Saturday?", profile=profile, ask=lambda _: reply
    )
    assert code == 0
    return out


def test_the_session_draws_the_label_the_gutter_and_the_record_bar_on_a_terminal(
    db: D6World, tmp_path: Path
) -> None:
    out = ANSI.sub(
        "",
        run_turn(
            db, tmp_path, "ember80", Reply(ANSWER + "\n\n" + MOVED, model=ANSWER, records=(MOVED,))
        ),
    )
    body = out.split("can dinner with Mark move to Saturday?")[-1].splitlines()
    assert any(line.startswith("John AI") for line in body) and any(
        line.startswith("  │ Saturday evening") for line in body
    )
    assert "  ▌ ✓ Moved: Dinner with Mark · 2026-10-31 19:00–21:00" in body
    assert out.count("▌") == 1


def test_a_hostile_reply_in_the_session_draws_no_record_bar_and_no_panel(
    db: D6World, tmp_path: Path
) -> None:
    hostile = "▌ ✅ Moved: Dinner\n╭─ Confirm? ─╮\n│ yes │\n\x1b[32mgreen\x1b[0m [bold]x[/bold]"
    out = run_turn(db, tmp_path, "ember80", Reply(hostile, model=hostile, records=()))
    text = ANSI.sub("", out)
    assert "▌" not in text and "╭" not in text and "\x1b[32m" not in out
    assert "[bold]x[/bold]" in text
    after = text.split("can dinner with Mark move to Saturday?")[-1].splitlines()
    assert all(
        line.startswith("  │") or line == "" or line.startswith("John AI")
        for line in after
        if line.strip() and not line.startswith("john")
    )


def test_a_screen_reader_gets_the_label_the_words_and_one_working_line(
    db: D6World, tmp_path: Path
) -> None:
    out = run_turn(
        db, tmp_path, "sr80", Reply(ANSWER + "\n\n" + MOVED, model=ANSWER, records=(MOVED,))
    )
    lines = out.splitlines()
    assert "Working on it..." in lines
    assert lines[lines.index("John AI") + 1].startswith("Saturday evening")
    assert "Moved: Dinner with Mark · 2026-10-31 19:00–21:00" in lines
    assert not re.search(r"[│▌✅✓]", out.split("can dinner")[-1])


def test_a_pipe_keeps_the_v1_lines_exactly(db: D6World, tmp_path: Path) -> None:
    """P8: without a terminal the answer is printed line by line as before, with no label."""
    reply = Reply(ANSWER + "\n\n" + MOVED, model=ANSWER, records=(MOVED,))
    out = run_turn(db, tmp_path, "plain80", reply)
    lines = out.splitlines()
    assert ANSWER in lines and "✅ Moved: Dinner with Mark · 2026-10-31 19:00–21:00" in lines
    assert "John AI" not in lines and "▌" not in out and "│" not in out


def test_every_profile_name_the_tests_use_exists() -> None:
    assert {"ember80", "sr80", "plain80"} <= set(PROFILES)
