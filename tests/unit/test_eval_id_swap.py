"""D11.3b: a reminder carries its task's ID inside a sentence, so the evaluation's comparison of
two runs must renumber an ID that sits inside a string, not only a string that is one."""

from __future__ import annotations

from pa.evaluation.harness import _swap  # pyright: ignore[reportPrivateUsage] - the unit under test

TASK = "obl_" + "a" * 32


def test_an_id_inside_a_sentence_is_renumbered_like_a_bare_one() -> None:
    aliases = {TASK: "obligation#0"}
    value = {"text": f"Reminder\nDone? /done {TASK} · Later? /snooze {TASK} <when>"}

    assert _swap(value, aliases) == {
        "text": "Reminder\nDone? /done obligation#0 · Later? /snooze obligation#0 <when>"
    }
    assert _swap(TASK, aliases) == "obligation#0"
    assert _swap("obl_other", aliases) == "obl_other"
