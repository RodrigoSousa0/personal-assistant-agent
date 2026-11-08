"""The structured reply of the ask path (v2 section 8.3 a): the model's words and the lines code
wrote, kept apart.

Telegram knows which lines code wrote (`owner_text.compose_blocks` draws them in a RECORD span);
the terminal must know it too, or it could not draw a record bar only for lines code wrote and
never for model text that imitates one (P13). `Reply` is a `str` holding exactly the text the ask
path returned before, so every caller that wants the joined text (the conversation log, the
parity tests, a script) is unchanged, and carries the parts as attributes for the one caller that
draws them (`Session._free_text`). It is the same trick as `owner_text.RecordLine`.

The split is by structure: the code-written lines are the turn's own effect list, and they are the
tail of the composed text, so the model's part is what comes before them. Nothing is read for
words.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Self

__all__ = ["Reply", "split_reply"]


class Reply(str):
    """The joined text of a turn, with its parts: `model` (the chat agent's words, untrusted),
    `records` (the result lines code wrote) and `private` (a one-use code for the owner alone,
    never in the log)."""

    model: str
    records: tuple[str, ...]
    private: str

    def __new__(
        cls,
        text: str,
        *,
        model: str | None = None,
        records: Sequence[str] = (),
        private: str = "",
    ) -> Self:
        reply = super().__new__(cls, text)
        reply.model = text if model is None else model
        reply.records = tuple(records)
        reply.private = private
        return reply


def split_reply(text: str, effects: Sequence[str]) -> tuple[str, tuple[str, ...]]:
    """The model's part of a composed reply and the code-written lines. The composed text is the
    model's text, one blank line, then the effect lines joined by newlines; when the text does not
    end with those lines (a reply shortened to the length limit) the whole text is the model's part
    and no line is claimed as code's."""
    lines = "\n".join(effects)
    if not lines:
        return text, ()
    if not text.endswith(lines):
        return text, ()
    return text[: len(text) - len(lines)].rstrip("\n"), tuple(effects)
