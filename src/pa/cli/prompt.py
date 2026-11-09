"""The interactive prompt of the John AI session (v2 section 2, D11.9c): prompt_toolkit.

`PtPrompt` is the session's line editor on a terminal: the `john` prompt, a `/` completion menu
with a one-line description per command, ghost text, history that works on Windows, the bottom
toolbar and the key bindings of section 2.8. It imports prompt_toolkit, so `program.py` imports
this module only when the terminal can run it; without it the session keeps its `input()` path.

What is shown comes from the session through `PromptSource`: the commands from `voice.COMMANDS` (the
one registry the router and `/help` use), the task, approval and source candidates of
`Session._candidates`, and the toolbar facts of `pa.cli.toolbar`. Completion runs in a background
thread (`ThreadedCompleter`, as Hermes does) and reads the database and the run-status file only,
so typing never waits and nothing here calls Ollama or the network.

The behaviours follow what v2 section 7 describes of Hermes Agent (a slash-command completer with
a meta column, ghost text from the first row, a threaded completer, history). They are written from
that description and from prompt_toolkit's own API: no Hermes file was read or copied for this
module, so it adds no row to `docs/upstream-reuse.md`.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

from prompt_toolkit import PromptSession
from prompt_toolkit.application import get_app
from prompt_toolkit.auto_suggest import AutoSuggest, Suggestion
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import CompleteEvent, Completer, Completion, ThreadedCompleter
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import History
from prompt_toolkit.input import Input, create_input
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.key_binding.key_processor import KeyPress
from prompt_toolkit.keys import Keys
from prompt_toolkit.output import ColorDepth, Output
from prompt_toolkit.styles import Style

from pa.cli.session import history_allowed
from pa.cli.theme import Profile, Role, prompt_style, strip_paste_markers
from pa.cli.toolbar import Segment, ToolbarFacts, build_toolbar
from pa.cli.uiports import CompletionItem, PromptSource

__all__ = [
    "HISTORY_LINES",
    "KeyWatcher",
    "OwnerHistory",
    "PtPrompt",
    "SlashAutoSuggest",
    "SlashCompleter",
    "style_table",
]

HISTORY_LINES = 200
TOOLBAR_TTL_S = 5.0  # the toolbar's values are read at most this often (v2 section 2.6)
MENU_ROWS = 8

_TOOLBAR_CLASS = {
    Role.OK: "bottom-toolbar.ok",
    Role.WARN: "bottom-toolbar.warn",
    Role.ERROR: "bottom-toolbar.error",
    Role.MUTED: "bottom-toolbar.muted",
    Role.ACCENT: "bottom-toolbar.accent",
}


def style_table(profile: Profile) -> dict[str, str]:
    """The prompt_toolkit classes of the profile: one table with the Rich theme (`theme.py`)."""
    return prompt_style(profile.skin, profile.polarity, profile.color_system)


def _color_depth(profile: Profile) -> ColorDepth:
    if not profile.color:
        return ColorDepth.DEPTH_1_BIT
    if profile.legacy or profile.color_system == "standard":
        return ColorDepth.DEPTH_4_BIT
    return ColorDepth.TRUE_COLOR if profile.color_system == "truecolor" else ColorDepth.DEPTH_8_BIT


# --- history -------------------------------------------------------------------------------------


class OwnerHistory(History):
    """The history file (`<data dir>/cli_history`) with the v1 filter: only slash commands that
    carry no secret are kept, never `/approve`, `/correct`, `/reissue`, free text or a line with a
    pairing or confirmation code (`session.history_allowed`). At most 200 lines, written with
    owner-only permissions. A file that cannot be read or written is ignored silently. A line the
    filter refuses is not stored and is not recalled either, so a code never comes back with the
    up arrow."""

    def __init__(
        self,
        path: Path | None,
        allowed: Callable[[str], bool] = history_allowed,
        limit: int = HISTORY_LINES,
    ) -> None:
        super().__init__()
        self._path = path
        self._allowed = allowed
        self._limit = limit

    def load_history_strings(self) -> Iterable[str]:
        """Newest first, which is the order prompt_toolkit loads in."""
        lines = self._read()
        for line in reversed(lines[-self._limit :]):
            if self._allowed(line):
                yield line

    def append_string(self, string: str) -> None:
        if self._allowed(string):
            super().append_string(string)

    def store_string(self, string: str) -> None:
        if self._path is None or not self._allowed(string) or "\n" in string:
            return
        kept = [*self._read(), string][-self._limit :]
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            # Owner-only from the first byte: create it with the mode, then write into it.
            os.close(os.open(self._path, os.O_WRONLY | os.O_CREAT, 0o600))
            with contextlib.suppress(
                OSError
            ):  # Windows ignores the mode; the folder is the owner's
                self._path.chmod(0o600)
            self._path.write_text("\n".join(kept) + "\n", encoding="utf-8", newline="\n")
        except OSError:
            return

    def _read(self) -> list[str]:
        if self._path is None:
            return []
        try:
            text = self._path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return []
        return [line for line in text.splitlines() if line.strip()]


# --- completion and ghost text -------------------------------------------------------------------


def _word(text_before_cursor: str) -> str:
    """The piece being completed: what follows the last space (the whole line for a command)."""
    return text_before_cursor.lstrip().rsplit(" ", 1)[-1]


def _matches(items: Iterable[CompletionItem], word: str) -> list[CompletionItem]:
    needle = word.casefold()
    return [item for item in items if item.text.casefold().startswith(needle)]


class SlashCompleter(Completer):
    """`/` commands with a one-line description, and the IDs a command takes. Only a line that
    starts with `/` completes: free text is never completed."""

    def __init__(self, source: Callable[[str], Iterable[CompletionItem]]) -> None:
        self._source = source

    def get_completions(
        self, document: Document, complete_event: CompleteEvent
    ) -> Iterator[Completion]:
        before = document.text_before_cursor
        if not before.lstrip().startswith("/"):
            return
        word = _word(before)
        for item in _matches(self._source(before), word):
            yield Completion(
                item.text,
                start_position=-len(word),
                display=item.text,
                display_meta=item.meta,
            )


class SlashAutoSuggest(AutoSuggest):
    """Ghost text: the rest of the first completion row, so Tab, the right arrow and the menu
    always agree. It
    is shown for commands and IDs only, never from history or free text."""

    def __init__(self, source: Callable[[str], Iterable[CompletionItem]]) -> None:
        self._source = source

    def get_suggestion(self, buffer: Buffer, document: Document) -> Suggestion | None:
        before = document.text_before_cursor
        if not before.lstrip().startswith("/") or document.text_after_cursor:
            return None
        word = _word(before)
        for item in _matches(self._source(before), word):
            rest = item.text[len(word) :]
            return Suggestion(rest) if rest else None
        return None


# --- the prompt ----------------------------------------------------------------------------------


def _one_line(text: str) -> str:
    """A pasted text with line breaks becomes one line, and bracketed-paste markers are removed
    (as `strip_paste_markers` does for the `input()` path)."""
    flat = strip_paste_markers(text).replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    return flat


class PtPrompt:
    """The `PromptPort` of prompt_toolkit. `input` and `output` are for tests (a pipe and a dummy
    output); a real session leaves them None. `monotonic` and `spawn` are seams for the toolbar's
    5 s cache and its background refresh."""

    def __init__(
        self,
        profile: Profile,
        *,
        history_path: Path | None,
        input: Input | None = None,
        output: Output | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        spawn: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        self._profile = profile
        self._input = input
        self._output = output
        self._monotonic = monotonic
        self._spawn = spawn or _spawn_thread
        self._history = OwnerHistory(history_path)
        self._source: PromptSource | None = None
        self._session: PromptSession[str] | None = None
        self._facts: ToolbarFacts | None = None
        self._facts_at = float("-inf")
        self._refreshing = False
        self._lock = threading.Lock()

    # --- the port ----------------------------------------------------------------------------

    def attach(self, source: PromptSource) -> None:
        self._source = source
        self._session = None

    def restyle(self, profile: Profile) -> None:
        self._profile = profile
        self._session = None  # rebuilt with the new style at the next prompt

    def read(self, prefill: str = "") -> str:
        session = self._session or self._build()
        self._session = session
        return session.prompt(self._message(), default=prefill)

    # --- the toolbar -------------------------------------------------------------------------

    def toolbar_fragments(self, width: int) -> list[tuple[str, str]]:
        """The bar as (class, text) pairs for `width` columns; empty when there is nothing."""
        facts = self._current_facts()
        if facts is None:
            return []
        return [
            (_toolbar_class(seg), seg.text)
            for seg in build_toolbar(facts, width, self._profile.glyphs)
        ]

    def _current_facts(self) -> ToolbarFacts | None:
        """The facts of at most 5 s ago. The first call reads them; a stale value is shown at once
        and refreshed in the background, so drawing the bar never waits for the database."""
        source = self._source
        if source is None:
            return None
        now = self._monotonic()
        with self._lock:
            if self._facts is None:
                self._facts = _safe(source.toolbar_facts)
                self._facts_at = now
            elif now - self._facts_at >= TOOLBAR_TTL_S and not self._refreshing:
                self._refreshing = True
                self._facts_at = now
                self._spawn(self._refresh)
            return self._facts

    def _refresh(self) -> None:
        source = self._source
        fresh = _safe(source.toolbar_facts) if source is not None else None
        with self._lock:
            if fresh is not None:
                self._facts = fresh
            self._refreshing = False
        with contextlib.suppress(Exception):  # no application running: nothing to redraw
            get_app().invalidate()

    # --- building the session ----------------------------------------------------------------

    def _message(self) -> FormattedText:
        return FormattedText([("class:prompt", f"john {self._profile.glyphs.prompt} ")])

    def _items(self, buffer: str) -> list[CompletionItem]:
        source = self._source
        return [] if source is None else list(source.completion_items(buffer))

    def _build(self) -> PromptSession[str]:
        profile = self._profile
        table = style_table(profile)
        bindings = self._bindings()
        reader = not profile.screen_reader
        return PromptSession(
            history=self._history,
            completer=ThreadedCompleter(SlashCompleter(self._items)),
            auto_suggest=SlashAutoSuggest(self._items),
            complete_while_typing=True,
            reserve_space_for_menu=MENU_ROWS,
            style=Style.from_dict(table),
            color_depth=_color_depth(profile),
            key_bindings=bindings,
            bottom_toolbar=self._toolbar if reader else None,
            refresh_interval=TOOLBAR_TTL_S if reader else 0,
            placeholder=FormattedText(
                [("class:placeholder", "Ask John AI, or type / for commands")]
            ),
            input=self._input,
            output=self._output,
            erase_when_done=False,
            mouse_support=False,
            enable_suspend=False,
        )

    def _toolbar(self) -> FormattedText:
        width = get_app().output.get_size().columns
        return FormattedText(self.toolbar_fragments(width))

    def _bindings(self) -> KeyBindings:
        bindings = KeyBindings()

        def highlighted() -> bool:
            state = get_app().current_buffer.complete_state
            return state is not None and state.current_completion is not None

        def menu_open() -> bool:
            return get_app().current_buffer.complete_state is not None

        @bindings.add("enter", filter=Condition(highlighted))
        def _(event: KeyPressEvent) -> None:
            # A highlighted completion is already in the line: Enter keeps it and closes the menu,
            # and a second Enter sends. Accepting a completion never runs a command.
            event.current_buffer.complete_state = None

        @bindings.add("escape", filter=Condition(menu_open), eager=True)
        def _(event: KeyPressEvent) -> None:
            event.current_buffer.complete_state = None

        @bindings.add(Keys.BracketedPaste)
        def _(event: KeyPressEvent) -> None:
            event.current_buffer.insert_text(_one_line(event.data))

        return bindings


def _toolbar_class(segment: Segment) -> str:
    if segment.key:
        return "class:bottom-toolbar.key"
    name = _TOOLBAR_CLASS.get(segment.role) if segment.role is not None else None
    return f"class:{name}" if name else "class:bottom-toolbar"


def _safe(read: Callable[[], ToolbarFacts]) -> ToolbarFacts | None:
    """The bar is a convenience: a fault while reading it leaves the last value, never an error."""
    try:
        return read()
    except Exception:
        return None


def _spawn_thread(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="john-toolbar", daemon=True).start()


# --- Esc while the model answers -----------------------------------------------------------------


class KeyWatcher:
    """Esc or Ctrl-C while the model answers (v2 section 2.7): a helper thread reads keys with
    prompt_toolkit's own input (raw mode, so Ctrl-C arrives as a key) and sets an event. The
    prompt is not shown while a turn runs, so the two never read the terminal at once."""

    def __init__(self, *, input: Input | None = None) -> None:
        self._input = input

    @contextlib.contextmanager
    def watch(self) -> Iterator[threading.Event]:
        stop = threading.Event()
        done = threading.Event()
        thread = threading.Thread(
            target=self._listen, args=(stop, done), name="john-keys", daemon=True
        )
        thread.start()
        try:
            yield stop
        finally:
            done.set()
            thread.join(1.0)

    def _listen(self, stop: threading.Event, done: threading.Event) -> None:
        try:
            asyncio.run(self._read(stop, done))
        except Exception:  # no usable terminal input: the answer simply cannot be stopped by key
            return

    async def _read(self, stop: threading.Event, done: threading.Event) -> None:
        keys_input = self._input or create_input()

        def scan(found: list[KeyPress]) -> None:
            if any(press.key in {Keys.Escape, Keys.ControlC} for press in found):
                stop.set()

        def ready() -> None:
            scan(keys_input.read_keys())

        with keys_input.raw_mode(), keys_input.attach(ready):
            while not done.is_set():
                await asyncio.sleep(0.05)
                scan(keys_input.flush_keys())  # a lone Esc waits in the parser until flushed
