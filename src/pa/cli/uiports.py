"""The seams between the session and the keyboard layer (D11.9c and D11.9d).

`session.py` never imports prompt_toolkit: it talks to these protocols, and `program.py` hands it
the real implementations (`pa.cli.prompt`, `pa.cli.picker`) only when the terminal can run them.
Without them (a pipe, a screen reader, `TERM=dumb`, a failed import) the session keeps its
`input()` path and its numbered picks, word for word. Tests hand it scripted fakes.

The pieces are data: a completion item is a text and a code-written meta line; a menu row is the
text the session composed; a menu answer is an index. A menu never carries a command's effect. The
session turns the answer back into the typed line (parity, P14) and runs it through its one
dispatcher.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from threading import Event
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from pa.cli.theme import Profile
    from pa.cli.toolbar import ToolbarFacts

__all__ = [
    "CompletionItem",
    "Keyboard",
    "MenuPort",
    "PromptPort",
    "PromptRelay",
    "PromptSource",
    "StopPort",
]


@dataclass(frozen=True, slots=True)
class CompletionItem:
    """One row of the completion menu: what is inserted and the one-line description beside it
    (written by code: a command's summary, or the state and due date of a task)."""

    text: str
    meta: str = ""


class PromptSource(Protocol):
    """What the prompt asks of the session: candidates and toolbar values. Both read the database
    and the run-status file only, and both are called off the typing thread."""

    def completion_items(self, buffer: str) -> Sequence[CompletionItem]: ...

    def toolbar_facts(self) -> ToolbarFacts: ...


class PromptPort(Protocol):
    """The line editor of the session (`pa.cli.prompt.PtPrompt`)."""

    def attach(self, source: PromptSource) -> None: ...

    def read(self, prefill: str = "") -> str:
        """One line. Raises `EOFError` (Ctrl-D at an empty line) and `KeyboardInterrupt`
        (Ctrl-C), as `input()` does."""
        ...

    def restyle(self, profile: Profile) -> None:
        """Rebuild the prompt's colours after `/skin` or `/theme`."""
        ...


class StopPort(Protocol):
    """Esc or Ctrl-C while the model answers (`pa.cli.prompt.KeyWatcher`)."""

    def watch(self) -> AbstractContextManager[Event]:
        """While the block runs the returned event is set when the owner asked to stop."""
        ...


class MenuPort(Protocol):
    """The keyboard pickers (`pa.cli.picker.PtMenus`). Every method returns what was chosen or
    None when the owner closed the menu; none of them runs anything."""

    def restyle(self, profile: Profile) -> None:
        """Rebuild the colours after `/skin` or `/theme`."""
        ...

    def pick_one(
        self, title: str, rows: Sequence[str], *, hint: str = "", focus: int = 0
    ) -> int | None:
        """A list: arrows, Enter, the numbers 1 to 9, letters to filter a long list, Esc."""
        ...

    def choose(self, prompt: str, words: Sequence[str], *, focus: int = 0) -> int | None:
        """A choice bar: the words side by side, one focused."""
        ...

    def confirm(self, yes_word: str, no_word: str, *, yes_keys: Sequence[str]) -> bool:
        """The choice bar of a confirmation, **No focused**. True only for the yes word chosen or
        one of `yes_keys` pressed; Enter on the default, Esc and Ctrl-C decline."""
        ...

    def check_many(
        self, title: str, rows: Sequence[str], *, hint: str = ""
    ) -> tuple[int, ...] | None:
        """A checklist: Space marks a row, Enter confirms, Esc leaves every row unmarked."""
        ...


@dataclass(frozen=True, slots=True)
class Keyboard:
    """What an interactive terminal adds to the session. Any part may be None; with none of them
    the session is today's `input()` session."""

    prompt: PromptPort | None = None
    menus: MenuPort | None = None
    stop: StopPort | None = None


class PromptRelay:
    """The `y/N` question of a change the chat agent asked the owner to confirm
    (`CliConfirmations`) goes through here. The ask path is built before the session exists, so it
    is given this relay; the session installs a card with No focused in `card` while its keyboard
    is live, and until then (and in every fallback) the question goes to `fallback`, the `input()`
    of today, word for word."""

    def __init__(self, fallback: Callable[[str], str]) -> None:
        self._fallback = fallback
        self.card: Callable[[str], str] | None = None

    def __call__(self, text: str) -> str:
        return (self.card or self._fallback)(text)
