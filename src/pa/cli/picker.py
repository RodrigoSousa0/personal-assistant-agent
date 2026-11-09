"""The keyboard pickers of the session and of `john onboard` (v2 section 3, D11.9d).

One widget, four shapes, drawn by prompt_toolkit inline under the prompt (never full screen, so the
transcript stays): a list (arrows, Enter, the numbers 1 to 9, letters to filter a long list), a
choice bar (the words side by side), a confirmation bar with **No** focused, and a checklist. A
picker returns an index and runs nothing: the session turns the answer into the typed command line
and runs that through its one dispatcher (P14), so a menu can never do what typing cannot.

prompt_toolkit is imported here and in `pa.cli.prompt` only, and only when the terminal can run
them (`program.py` decides). Colours come from `theme.prompt_style` (one role table), the markers
and key hints from `theme.Glyphs`; this module holds no literal colour or glyph.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from prompt_toolkit.application import Application
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.input import Input
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import FormattedTextControl, HSplit, Layout, Window
from prompt_toolkit.output import Output
from prompt_toolkit.styles import BaseStyle, Style

from pa.cli.theme import Glyphs, Profile, prompt_style

__all__ = ["PtMenus", "picker_style"]

PAGE = 8  # rows shown at once; a longer list scrolls and says how many are below
FILTER_FROM = 10  # a list longer than the nine numbered rows can be filtered by typing
ESCAPE_WAIT_S = 0.05  # how long a lone Esc waits to see whether it starts an arrow sequence


def picker_style(table: dict[str, str]) -> BaseStyle:
    """The prompt_toolkit style for the pickers: the classes of `theme.prompt_style`."""
    return Style.from_dict(table)


@dataclass(slots=True)
class _State:
    focus: int = 0
    first: int = 0  # the first visible row of a scrolling list
    query: str = ""
    marks: set[int] = field(default_factory=set)


class PtMenus:
    """The `MenuPort` of prompt_toolkit. `input` and `output` are for tests (a pipe and a dummy);
    a real session leaves them None so prompt_toolkit uses the terminal."""

    def __init__(
        self,
        glyphs: Glyphs,
        style: dict[str, str],
        *,
        input: Input | None = None,
        output: Output | None = None,
    ) -> None:
        self._glyphs = glyphs
        self._style = picker_style(style)
        self._input = input
        self._output = output

    def _hints(self, *parts: str) -> str:
        """Key hints joined by the glyph set's separator."""
        return f" {self._glyphs.sep} ".join(parts)

    def restyle(self, profile: Profile) -> None:
        """Rebuild the glyphs and colours after `/skin` or `/theme`."""
        self._glyphs = profile.glyphs
        self._style = picker_style(
            prompt_style(profile.skin, profile.polarity, profile.color_system)
        )

    # --- shapes ------------------------------------------------------------------------------

    def pick_one(
        self, title: str, rows: Sequence[str], *, hint: str = "", focus: int = 0
    ) -> int | None:
        if not rows:
            return None
        state = _State(focus=min(max(focus, 0), len(rows) - 1))
        filterable = len(rows) >= FILTER_FROM

        def visible() -> list[int]:
            if not state.query:
                return list(range(len(rows)))
            needle = state.query.casefold()
            return [i for i, row in enumerate(rows) if needle in row.casefold()]

        def body() -> StyleAndTextTuples:
            shown = visible()
            out: StyleAndTextTuples = []
            if not shown:
                return [("class:picker.hint", "  (nothing matches)\n")]
            state.focus = min(state.focus, len(shown) - 1)
            state.first = _scroll(state.first, state.focus, len(shown))
            window = shown[state.first : state.first + PAGE]
            width = max(len(rows[i]) for i in window)
            for offset, index in enumerate(window):
                here = state.first + offset
                number = f"{here + 1}" if here < 9 else " "
                text = f"{number}  {rows[index]}".ljust(width + 3)
                if here == state.focus:
                    out.append(("class:picker.sel", f"  {self._glyphs.pointer} {text} \n"))
                else:
                    out.append(("class:picker", f"    {text} \n"))
            below = len(shown) - (state.first + len(window))
            if below > 0:
                out.append(("class:picker.hint", f"  {self._glyphs.more_down} {below} more\n"))
            return out

        def header() -> StyleAndTextTuples:
            keys = self._hints(f"{self._glyphs.updown} move", "Enter choose", "Esc close")
            extra = "  type to filter" if filterable else ""
            if hint:
                keys = self._hints(hint, keys)
            fragments: StyleAndTextTuples = [("class:picker.header", title)]
            fragments.append(("class:picker.hint", f"   {keys}{extra}"))
            if state.query:
                fragments.append(("class:picker.hint", f"   [{state.query}]"))
            return fragments

        bindings = KeyBindings()

        def move(step: int) -> Callable[[KeyPressEvent], None]:
            def go(event: KeyPressEvent) -> None:
                count = len(visible())
                if count:
                    state.focus = (state.focus + step) % count

            return go

        bindings.add("up")(move(-1))
        bindings.add("s-tab")(move(-1))
        bindings.add("down")(move(1))
        bindings.add("tab")(move(1))

        @bindings.add("enter")
        def _(event: KeyPressEvent) -> None:
            shown = visible()
            event.app.exit(result=shown[state.focus] if shown else None)

        for number in range(1, 10):

            def choose_number(event: KeyPressEvent, number: int = number) -> None:
                shown = visible()
                if not state.query and number <= len(shown):
                    event.app.exit(result=shown[number - 1])
                elif filterable:
                    state.query += str(number)
                    state.focus = state.first = 0

            bindings.add(str(number))(choose_number)

        if filterable:

            @bindings.add(Keys.Any)
            def _(event: KeyPressEvent) -> None:
                data = event.data
                if len(data) == 1 and data.isprintable() and not data.isdigit():
                    state.query += data
                    state.focus = state.first = 0

            @bindings.add("backspace")
            def _(event: KeyPressEvent) -> None:
                state.query = state.query[:-1]
                state.focus = state.first = 0

        return self._run(header, body, bindings, None)

    def choose(self, prompt: str, words: Sequence[str], *, focus: int = 0) -> int | None:
        if not words:
            return None
        state = _State(focus=min(max(focus, 0), len(words) - 1))
        return self._bar(prompt, words, state, default_on_escape=None)

    def confirm(self, yes_word: str, no_word: str, *, yes_keys: Sequence[str]) -> bool:
        """`[No, Yes]` with No focused. Only the yes word (moved to, then Enter) or a yes key
        confirms; Enter on the default, Esc, Ctrl-C and every other key decline."""
        keys = tuple(k.casefold() for k in yes_keys if len(k) == 1)
        picked = self._bar(
            "",
            (no_word, yes_word),
            _State(focus=0),
            default_on_escape=0,
            yes_keys=keys,
            yes_index=1,
            no_index=0,
        )
        return picked == 1

    def check_many(
        self, title: str, rows: Sequence[str], *, hint: str = ""
    ) -> tuple[int, ...] | None:
        if not rows:
            return ()
        state = _State()

        def body() -> StyleAndTextTuples:
            state.first = _scroll(state.first, state.focus, len(rows))
            window = range(state.first, min(state.first + PAGE, len(rows)))
            width = max(len(rows[i]) for i in window)
            out: StyleAndTextTuples = []
            for index in window:
                box = "[x]" if index in state.marks else "[ ]"
                number = f"{index + 1}" if index < 9 else " "
                text = f"{box} {number}  {rows[index]}".ljust(width + 7)
                if index == state.focus:
                    out.append(("class:picker.sel", f"  {self._glyphs.pointer} {text} \n"))
                else:
                    out.append(("class:picker", f"    {text} \n"))
            below = len(rows) - (state.first + len(window))
            if below > 0:
                out.append(("class:picker.hint", f"  {self._glyphs.more_down} {below} more\n"))
            return out

        def header() -> StyleAndTextTuples:
            keys = hint or self._hints(
                "Space marks a row", "Enter confirms", "Esc leaves every row in"
            )
            return [
                ("class:picker.header", title),
                ("class:picker.hint", f"   {self._hints(f'{self._glyphs.updown} move', keys)}"),
            ]

        bindings = KeyBindings()

        def move(step: int) -> Callable[[KeyPressEvent], None]:
            def go(event: KeyPressEvent) -> None:
                state.focus = (state.focus + step) % len(rows)

            return go

        bindings.add("up")(move(-1))
        bindings.add("down")(move(1))

        def toggle(index: int) -> None:
            state.marks.symmetric_difference_update({index})

        @bindings.add("space")
        def _(event: KeyPressEvent) -> None:
            toggle(state.focus)

        for number in range(1, 10):

            def mark_number(event: KeyPressEvent, number: int = number) -> None:
                if number <= len(rows):
                    state.focus = number - 1
                    toggle(number - 1)

            bindings.add(str(number))(mark_number)

        @bindings.add("enter")
        def _(event: KeyPressEvent) -> None:
            event.app.exit(result=tuple(sorted(state.marks)))

        result = self._run(header, body, bindings, ())
        return result

    # --- the choice bar ----------------------------------------------------------------------

    def _bar(
        self,
        prompt: str,
        words: Sequence[str],
        state: _State,
        *,
        default_on_escape: int | None,
        yes_keys: Sequence[str] = (),
        yes_index: int = 0,
        no_index: int = 0,
    ) -> int | None:
        confirming = bool(yes_keys) or default_on_escape is not None

        def body() -> StyleAndTextTuples:
            out: StyleAndTextTuples = [("class:picker.header", f"{prompt}  ")] if prompt else []
            out.append(("", "  "))
            for index, word in enumerate(words):
                if index == state.focus:
                    out.append(("class:picker.sel", f" {self._glyphs.pointer} {word} "))
                else:
                    out.append(("class:picker", f"   {word} "))
                out.append(("", "  "))
            tail = self._hints(
                f"{self._glyphs.leftright} choose", "Enter", "y or n" if confirming else "Esc"
            )
            out.append(("class:picker.hint", f"  {tail}"))
            return out

        bindings = KeyBindings()

        def move(step: int) -> Callable[[KeyPressEvent], None]:
            def go(event: KeyPressEvent) -> None:
                state.focus = (state.focus + step) % len(words)

            return go

        for key, step in (("left", -1), ("s-tab", -1), ("right", 1), ("tab", 1)):
            bindings.add(key)(move(step))

        @bindings.add("enter")
        def _(event: KeyPressEvent) -> None:
            event.app.exit(result=state.focus)

        if yes_keys:
            for key in {*yes_keys, *(k.upper() for k in yes_keys)}:
                bindings.add(key)(lambda event: event.app.exit(result=yes_index))
            for key in ("n", "N"):
                if key.casefold() not in yes_keys:
                    bindings.add(key)(lambda event: event.app.exit(result=no_index))
        else:
            for number in range(1, 10):
                if number <= len(words):
                    bindings.add(str(number))(
                        lambda event, number=number: event.app.exit(result=number - 1)
                    )
        return self._run(lambda: [], body, bindings, default_on_escape, single_line=True)

    # --- the application ---------------------------------------------------------------------

    def _run(
        self,
        header: Callable[[], StyleAndTextTuples],
        body: Callable[[], StyleAndTextTuples],
        bindings: KeyBindings,
        on_cancel: Any,
        *,
        single_line: bool = False,
    ) -> Any:
        """Run one inline application and give back its result; Esc and Ctrl-C give `on_cancel`."""

        @bindings.add("escape", eager=True)
        @bindings.add("c-c", eager=True)
        def _(event: KeyPressEvent) -> None:
            event.app.exit(result=on_cancel)

        windows: list[Window] = []
        if not single_line:
            windows.append(Window(FormattedTextControl(header), height=1, dont_extend_height=True))
        windows.append(
            Window(
                FormattedTextControl(body, show_cursor=False),
                dont_extend_height=True,
                wrap_lines=False,
            )
        )
        application: Application[Any] = Application(
            layout=Layout(HSplit(windows)),
            key_bindings=bindings,
            style=self._style,
            full_screen=False,
            erase_when_done=True,
            input=self._input,
            output=self._output,
        )
        application.ttimeoutlen = ESCAPE_WAIT_S
        return application.run()


def _scroll(first: int, focus: int, count: int) -> int:
    """The first visible row so that `focus` is on screen."""
    if focus < first:
        return focus
    if focus >= first + PAGE:
        return focus - PAGE + 1
    return min(first, max(count - PAGE, 0))
