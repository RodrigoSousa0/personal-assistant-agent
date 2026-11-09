"""Scripted stand-ins for the keyboard layer (D11.9c, D11.9d): a prompt, menus and a key watcher.

The session talks to `pa.cli.uiports` protocols only, so its logic is tested here with these fakes
(fast, deterministic) and the real prompt_toolkit widgets are tested with a pipe and a dummy output
in `tests/unit/test_cli_picker.py` and `tests/unit/test_cli_prompt.py`.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field

from pa.cli.theme import Profile
from pa.cli.uiports import PromptSource


@dataclass(slots=True)
class FakePrompt:
    """Returns scripted lines; an empty script is Ctrl-D. A line may be an exception class."""

    lines: list[str | type[BaseException]]
    attached: PromptSource | None = None
    prefills: list[str] = field(default_factory=list)
    restyled: list[Profile] = field(default_factory=list)

    def attach(self, source: PromptSource) -> None:
        self.attached = source

    def read(self, prefill: str = "") -> str:
        self.prefills.append(prefill)
        if not self.lines:
            raise EOFError
        item = self.lines.pop(0)
        if isinstance(item, type):
            raise item
        return item

    def restyle(self, profile: Profile) -> None:
        self.restyled.append(profile)


@dataclass(slots=True)
class FakeMenus:
    """Scripted menu answers, recording what was shown. `answers` is consumed in order: an index
    (or None) for a list or a bar, a bool for a confirmation, a tuple for a checklist."""

    answers: list[object]
    shown: list[tuple[str, str, tuple[str, ...]]] = field(default_factory=list)  # kind, title, rows
    yes_keys: list[tuple[str, ...]] = field(default_factory=list)
    restyled: list[Profile] = field(default_factory=list)

    def _next(self, kind: str) -> object:
        if not self.answers:
            raise AssertionError(f"a {kind} was opened and the script has no answer for it")
        return self.answers.pop(0)

    def pick_one(
        self, title: str, rows: Sequence[str], *, hint: str = "", focus: int = 0
    ) -> int | None:
        self.shown.append(("list", title, tuple(rows)))
        answer = self._next("list")
        assert answer is None or isinstance(answer, int)
        return answer

    def choose(self, prompt: str, words: Sequence[str], *, focus: int = 0) -> int | None:
        self.shown.append(("bar", prompt, tuple(words)))
        answer = self._next("bar")
        assert answer is None or isinstance(answer, int)
        return answer

    def confirm(self, yes_word: str, no_word: str, *, yes_keys: Sequence[str]) -> bool:
        self.shown.append(("confirm", "", (no_word, yes_word)))
        self.yes_keys.append(tuple(yes_keys))
        answer = self._next("confirm")
        assert isinstance(answer, bool)
        return answer

    def check_many(
        self, title: str, rows: Sequence[str], *, hint: str = ""
    ) -> tuple[int, ...] | None:
        self.shown.append(("checklist", title, tuple(rows)))
        answer = self._next("checklist")
        assert answer is None or isinstance(answer, tuple)
        return answer

    def restyle(self, profile: Profile) -> None:
        self.restyled.append(profile)


class FakeStop:
    """A key watcher whose event is set by the test (`press`), or by itself after `after_s`."""

    def __init__(self, after_s: float | None = None) -> None:
        self._after = after_s
        self.event = threading.Event()
        self.watching = 0

    def press(self) -> None:
        self.event.set()

    @contextmanager
    def watch(self) -> Iterator[threading.Event]:
        self.watching += 1
        self.event = threading.Event()
        timer = None
        if self._after is not None:
            timer = threading.Timer(self._after, self.event.set)
            timer.start()
        try:
            yield self.event
        finally:
            if timer is not None:
                timer.cancel()


def calendar_confirmation_text() -> str:
    """What `CliConfirmations` hands its prompt for a calendar change: the stored preview, then the
    code-written question (synthetic event and times)."""
    return (
        "Move: Dinner with Mark\n"
        "2026-10-30 19:00\u201321:00 \u2192 2026-10-31 19:00\u201321:00\n"
        "It has guests. One-use, valid for 10 minutes.\n"
        "Confirm? [y/N] "
    )
