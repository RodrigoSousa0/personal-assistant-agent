"""Render the real John AI terminal screens into one self-contained HTML page.

Run: `uv run python scripts/render_cli_gallery.py [--out PATH]`. The screens are drawn by the
production code (`pa.cli.screens`, `Ui`, the toolbar and the onboarding console) from synthetic
fixtures, in three profiles (ember dark, ember light, harbor dark); each escape sequence is then
turned into a styled span. Nothing here reads personal data, a database or the network.
"""

# ruff: noqa: RUF001, T201 - the screens use the design's exact glyphs; a script prints its result
from __future__ import annotations

import argparse
import html
import io
import re
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests.cli_support import (  # noqa: E402  # the path above makes `tests` importable
    NOW,
    healthy_inputs,
    make_profile,
    make_ui,
    problem_inputs,
)

from pa import __version__  # noqa: E402  # after the path line above, like the imports below
from pa.agents.hosted_usage import MonthSummary  # noqa: E402
from pa.channel.owner_text import Mark as TextMark  # noqa: E402
from pa.channel.owner_text import RecordLine, Span  # noqa: E402
from pa.cli import parser, screens, voice, words  # noqa: E402
from pa.cli.activity import activity_line  # noqa: E402
from pa.cli.console import RichConsole  # noqa: E402
from pa.cli.main import run_doctor, run_status  # noqa: E402
from pa.cli.render import Ui, mask_id, shorten  # noqa: E402
from pa.cli.session import skill_picker_rows, task_picker_rows  # noqa: E402
from pa.cli.theme import build_console  # noqa: E402
from pa.cli.toolbar import ModelState, ToolbarFacts, build_toolbar, plain  # noqa: E402
from pa.cli.views import (  # noqa: E402
    InboxEntry,
    InboxView,
    TaskItem,
    TasksView,
    build_banner_view,
)
from pa.ops.config import Settings  # noqa: E402
from pa.ops.doctor import Check, Status, attach_fixes  # noqa: E402
from pa.ops.onboard import (  # noqa: E402
    Opening,
    SetupSummary,
    StepState,
    SummaryRow,
    numbered_sections,
)
from pa.ops.tools_catalog import (  # noqa: E402
    Mark,
    McpServerEntry,
    SkillEntry,
    SourceEntry,
    ToolsOverview,
)

PROFILES = (
    ("ember80", "Ember, dark", "#16161b", "#e8e6e1"),
    ("ember_light80", "Ember, light", "#fbf8f2", "#2a2824"),
    ("harbor80", "Harbor, dark", "#10181f", "#dfe7ec"),
)
VERSION = __version__  # the banner and `john --help` both read the package version
SGR = re.compile(r"\x1b\[([0-9;]*)m")
ANSI16 = [
    "#000000", "#cd3131", "#0dbc79", "#e5e510", "#2472c8", "#bc3fbc", "#11a8cd", "#e5e5e5",
    "#666666", "#f14c4c", "#23d18b", "#f5f543", "#3b8eea", "#d670d6", "#29b8db", "#ffffff",
]  # fmt: skip


def _xterm(n: int) -> str:
    if n < 16:
        return ANSI16[n]
    if n >= 232:
        v = 8 + (n - 232) * 10
        return f"#{v:02x}{v:02x}{v:02x}"
    n -= 16
    steps = [0, 95, 135, 175, 215, 255]
    return f"#{steps[n // 36]:02x}{steps[(n // 6) % 6]:02x}{steps[n % 6]:02x}"


def ansi_to_html(text: str) -> str:
    """Turn the SGR sequences Rich writes into spans (bold, dim, italic, underline, colours)."""
    out: list[str] = []
    state: dict[str, str] = {}
    open_span = False
    pos = 0

    def style() -> str:
        css = []
        if "fg" in state:
            css.append(f"color:{state['fg']}")
        if "bg" in state:
            css.append(f"background:{state['bg']}")
        if "bold" in state:
            css.append("font-weight:700")
        if "dim" in state:
            css.append("opacity:.7")
        if "italic" in state:
            css.append("font-style:italic")
        if "underline" in state:
            css.append("text-decoration:underline")
        return ";".join(css)

    for match in SGR.finditer(text):
        out.append(html.escape(text[pos : match.start()]))
        pos = match.end()
        codes = [int(c) if c else 0 for c in match.group(1).split(";")]
        i = 0
        while i < len(codes):
            c = codes[i]
            if c == 0:
                state.clear()
            elif c == 1:
                state["bold"] = "1"
            elif c == 2:
                state["dim"] = "1"
            elif c == 3:
                state["italic"] = "1"
            elif c == 4:
                state["underline"] = "1"
            elif c == 22:
                state.pop("bold", None)
                state.pop("dim", None)
            elif 30 <= c <= 37:
                state["fg"] = ANSI16[c - 30]
            elif 90 <= c <= 97:
                state["fg"] = ANSI16[c - 82]
            elif c == 39:
                state.pop("fg", None)
            elif 40 <= c <= 47:
                state["bg"] = ANSI16[c - 40]
            elif c == 49:
                state.pop("bg", None)
            elif c in (38, 48):
                key = "fg" if c == 38 else "bg"
                if codes[i + 1 : i + 2] == [2]:
                    r, g, b = codes[i + 2 : i + 5]
                    state[key] = f"#{r:02x}{g:02x}{b:02x}"
                    i += 4
                elif codes[i + 1 : i + 2] == [5]:
                    state[key] = _xterm(codes[i + 2])
                    i += 2
            i += 1
        if open_span:
            out.append("</span>")
            open_span = False
        css = style()
        if css:
            out.append(f'<span style="{css}">')
            open_span = True
    out.append(html.escape(text[pos:]))
    if open_span:
        out.append("</span>")
    return "".join(out)


# --- fixtures (synthetic) -----------------------------------------------------------------------

MODEL = (
    "Saturday evening is free from 18:00. Dinner with Mark is on Friday at 19:00 and has guests, "
    "so I need your OK before I move it."
)
MOVED = RecordLine(
    "✅ Moved: Dinner with Mark · 2026-10-31 19:00–21:00", (Span(TextMark.STRONG, 9, 25),)
)
WAITING = RecordLine("\U0001f449 Waiting for you: confirm the move")


def tasks_view() -> TasksView:
    def task(n: int, state: str, due: date | None, title: str) -> TaskItem:
        return TaskItem(f"obl_3f2a9c{n:02d}", state, due, "", False, title)

    return TasksView(
        (
            task(1, "waiting_user", date(2026, 10, 27), "Reply to the school about pickup"),
            task(2, "active", date(2026, 10, 30), "Book the Christmas flights to Lisbon"),
            task(3, "active", None, "Renew the library card"),
        ),
        (task(4, "proposed", date(2026, 11, 3), "Send Mark the dinner address"),),
        3,
        2,
        False,
        NOW,
    )


def overview() -> ToolsOverview:
    sources = (
        SourceEntry("gmail", "accounts", "Gmail", Mark.OK, "connected", ("6 min",)),
        SourceEntry("calendar", "accounts", "Google Calendar", Mark.OK, "connected", ("6 min",)),
        SourceEntry(
            "whatsapp",
            "accounts",
            "WhatsApp",
            Mark.NONE,
            "not_connected",
            ("chats",),
            fix="john onboard whatsapp",
        ),
        SourceEntry("web_search", "web", "", Mark.OK, "search_on"),
        SourceEntry("telegram", "control", "Telegram", Mark.OK, "paired", ("john_example_bot",)),
    )
    skills = (
        SkillEntry("travel", "built_in", True),
        SkillEntry("calendar", "built_in", True),
        SkillEntry("gift ideas", "by_john", True),
        SkillEntry("web search", "built_in", False, "no_key"),
    )
    mcp = (
        McpServerEntry(
            "John AI context", True, ("calendar_busy", "current_context"), key="context"
        ),
    )
    return ToolsOverview("personal", "owner_demo", sources, skills, mcp, (("WhatsApp", "chats"),))


def onboarding(profile: str) -> tuple[RichConsole, io.StringIO]:
    buffer = io.StringIO()
    prof = make_profile(profile)
    console = RichConsole(
        Ui(build_console(prof, buffer), prof),
        sections=numbered_sections(autostart=False),
        read=lambda prompt: "",
        read_secret=lambda prompt: "",
    )
    return console, buffer


def onboard_welcome(profile: str) -> str:
    console, buffer = onboarding(profile)
    console.opening(Opening("personal", "owner_demo", 2, 4, True))
    return buffer.getvalue()


def onboard_step(profile: str) -> str:
    console, buffer = onboarding(profile)
    console.opening(Opening("personal", "owner_demo", 0, 4, True))
    buffer.seek(0)
    buffer.truncate()
    console.step("telegram", StepState.START)
    console.step("telegram: bot", StepState.DONE, "@john_example_bot found")
    return buffer.getvalue()


def onboard_summary(profile: str) -> str:
    console, buffer = onboarding(profile)
    buffer.seek(0)
    buffer.truncate()
    rows = (
        SummaryRow("settings", "Settings", True, True, "personal mode, owner_demo", None),
        SummaryRow("telegram", "Telegram", True, True, "@john_example_bot paired", None),
    )
    console.summary(
        SetupSummary(
            "personal", "owner_demo", ".env", "data", "pa.db", rows, "@john_example_bot", False, ()
        )
    )
    return buffer.getvalue()


def draw_on(profile: str, draw: Callable[[Ui], object], *, session: bool = False) -> str:
    ui, buffer = make_ui(profile, in_session=session)
    draw(ui)
    return buffer.getvalue()


def session_start(ui: Ui) -> None:
    screens.draw_banner(ui, build_banner_view(healthy_inputs()), tab_hint=True, version=VERSION)
    ui.blank()
    ui.line("› what is on this week?")
    ui.blank()
    for tool, category in (("calendar_read", None), ("memory", None)):
        line = activity_line(tool, category)
        ui.activity(line.family, line.phrase)
    ui.blank()
    try:
        ui.reply(MODEL, NOW)
    except TypeError:  # an older checkout (the "before" copy) has no timestamp
        ui.reply(MODEL)
    ui.blank()
    ui.records((MOVED, WAITING))


def hosted_inputs() -> Any:
    """The same healthy fixture with the Claude API as the provider (AD-34): the model, a stored
    key and this month's usage. Nothing here is a request to the provider."""
    return replace(
        healthy_inputs(),
        hosted=True,
        claude_model="claude-haiku-5-5",
        hosted_key=True,
        usage=MonthSummary("2026-10", 42, 61_200, 9_800, 3, 500, False, 2_400_000_000),
    )


def hosted_banner(ui: Ui) -> None:
    screens.draw_banner(ui, build_banner_view(hosted_inputs()), tab_hint=True, version=VERSION)


def hosted_status(ui: Ui) -> int:
    return run_status(
        ui, hosted_inputs(), mask=lambda uid: mask_id(uid, ui.glyphs), out=lambda text: None
    )


def hosted_doctor(ui: Ui) -> int:
    """The checks a hosted run returns: the local-model checks are not applicable, and one row
    covers the provider, the host and the model."""
    checks = [
        Check("python", Status.OK, "3.12.13 (project pins 3.12)"),
        Check("time zone", Status.OK, "Europe/Brussels, 25 Oct 2026 DST change correct (tzdata)"),
        Check("sqlite", Status.OK, "3.53.1, FTS5, WAL, foreign keys, WAL-reset fix"),
        Check("data dir", Status.OK, r"C:\Users\demo\AppData\Local\personal-assistant-agent"),
        Check("mode", Status.OK, "personal (admitted only if the checks below pass)"),
        Check("secret store", Status.OK, "Windows Credential Manager works"),
        Check("storage", Status.OK, "encrypted volume"),
        Check(
            "hosted model",
            Status.OK,
            "provider anthropic, host api.anthropic.com, model claude-haiku-5-5; key stored "
            "(not tested: this check sends nothing to the provider)",
        ),
    ]
    return run_doctor(
        ui,
        attach_fixes(checks, Settings(_env_file=None)),  # pyright: ignore[reportCallIssue] - runtime-only argument
        load=False,
        mode="personal",
        ollama_url="http://127.0.0.1:11434",
        out=lambda text: None,
        terminal=True,
        hosted=True,
    )


def slash_menu(ui: Ui) -> None:
    ui.rule()
    ui.line("/")
    specs = voice.COMMANDS[:7]
    width = max(len(s.name) + len(s.arg) + 2 for s in specs)
    for index, spec in enumerate(specs):
        name = f"/{spec.name}" + (f" {spec.arg}" if spec.arg else "")
        mark = ui.glyphs.pointer if index == 0 else " "
        ui.line(f" {mark} {name.ljust(width + 2)} {spec.short or spec.summary}")


def confirm_card(ui: Ui) -> None:
    ui.panel(
        ["Move: Dinner with Mark", "From: Fri 30 Oct 19:00", "To:   Sat 31 Oct 19:00", "Guests: 2"],
        title=words.card_title("en"),
    )
    ui.line("  > No     Yes")


def picker(ui: Ui, title: str, rows: list[str]) -> None:
    ui.line(title)
    for index, row in enumerate(rows):
        ui.line(f" {ui.glyphs.pointer if index == 0 else ' '} {index + 1}  {row}")
    ui.line("  up/down move · enter opens · esc closes")


def tasks_picker(ui: Ui) -> None:
    view = tasks_view()
    items = [*view.open, *view.proposed]
    # the session's own rows (handle, state, due as the list words it, title), clipped to the line
    rows = [shorten(row, 72, ui.glyphs) for row in task_picker_rows(items, NOW, ui, minimal=False)]
    picker(ui, "Your tasks (3) · proposed (1)", rows)


def skills_picker(ui: Ui) -> None:
    skills = overview().skills
    rows = skill_picker_rows(skills, ui.glyphs)  # the session's own rows, words and columns
    picker(ui, f"Skills {ui.glyphs.sep} {sum(1 for s in skills if s.on)} on", rows)


def inbox(ui: Ui) -> None:
    entry = InboxEntry("act_5d19e0", "Move Dinner with Mark", NOW + timedelta(minutes=9), True)
    screens.draw_inbox(ui, InboxView((entry,), 1, 0, False, NOW))


def screens_for(profile: str) -> list[tuple[str, str, str]]:
    """(group, title, text) for one profile."""
    glyphs = make_profile(profile).glyphs

    def mask(uid: int) -> str:
        return mask_id(uid, glyphs)

    checks = attach_fixes(
        [
            # What a run without `--load` returns: every check before the model check runs.
            Check("python", Status.OK, "3.12.13 (project pins 3.12)"),
            Check(
                "time zone",
                Status.OK,
                "Europe/Brussels, 25 Oct 2026 DST change correct (tzdata)",
            ),
            Check("sqlite", Status.OK, "3.53.1, FTS5, WAL, foreign keys, WAL-reset fix"),
            Check("data dir", Status.OK, r"C:\Users\demo\AppData\Local\personal-assistant-agent"),
            Check("mode", Status.OK, "personal (admitted only if the checks below pass)"),
            Check("secret store", Status.OK, "Windows Credential Manager works"),
            Check("storage", Status.OK, "encrypted volume"),
            Check("ollama host", Status.OK, "http://127.0.0.1:11434 (loopback)"),
            Check("ollama server", Status.OK, "version 0.40.6"),
            Check("agent model", Status.FAIL, "pa-qwen3.5-4b:8k not found"),
        ],
        Settings(_env_file=None),  # pyright: ignore[reportCallIssue] - runtime-only argument
    )
    facts = ToolbarFacts("owner_demo", True, ModelState.READY, 2, (), None)

    def status(inputs):  # type: ignore[no-untyped-def]
        return lambda ui: run_status(ui, inputs, mask=mask, out=lambda text: None)

    def doctor(ui: Ui) -> None:
        run_doctor(
            ui,
            checks,
            load=False,
            mode="personal",
            ollama_url="http://127.0.0.1:11434",
            out=lambda t: None,
            terminal=True,
        )

    def error(ui: Ui) -> None:
        ui.error_card(
            "Telegram does not answer.",
            "This computer has no connection.",
            ui.fix_copy("Check your connection, then run `john onboard telegram`"),
            category="source_unavailable",
        )

    def toolbar(ui: Ui) -> None:
        ui.line(plain(build_toolbar(facts, 80, ui.glyphs)))

    def john_help(ui: Ui) -> None:
        screens.draw_john_help(ui, parser.john_help(), [name for name, _ in parser.help_rows()])

    items: list[tuple[str, str, Callable[[Ui], object], bool]] = [
        ("Session", "john: start, one turn", session_start, True),
        (
            "Session",
            "toolbar",
            lambda ui: ui.line(plain(build_toolbar(facts, 80, ui.glyphs))),
            True,
        ),
        ("Session", "hosted: session banner", hosted_banner, True),
        ("Session", "the / menu", slash_menu, True),
        ("Session", "confirmation card", confirm_card, True),
        ("Commands", "john status", status(healthy_inputs()), False),
        ("Commands", "john status, with problems", status(problem_inputs()), False),
        ("Commands", "john doctor", doctor, False),
        ("Commands", "hosted: john status", hosted_status, False),
        ("Commands", "hosted: john doctor", hosted_doctor, False),
        ("Commands", "john tools", lambda ui: screens.draw_tools(ui, overview()), False),
        ("Commands", "john sources", lambda ui: screens.draw_sources(ui, overview()), False),
        ("Lists", "/tasks", lambda ui: screens.draw_tasks(ui, tasks_view()), False),
        ("Lists", "/tasks picker", tasks_picker, False),
        ("Lists", "/inbox", inbox, False),
        ("Lists", "/skills picker", skills_picker, False),
        ("Errors", "error card", error, False),
        ("Help", "/help", screens.draw_help, False),
        ("Help", "john --help", john_help, False),
    ]
    out = [
        (group, title, draw_on(profile, draw, session=session))
        for group, title, draw, session in items
    ]
    out.append(("Onboard", "john onboard: welcome (resumed)", onboard_welcome(profile)))
    out.append(("Onboard", "john onboard: a step", onboard_step(profile)))
    out.append(("Onboard", "john onboard: summary", onboard_summary(profile)))
    return out


CSS = """
:root{color-scheme:dark light;--page:#0e0e11;--ink:#e8e6e1;--mute:#9a968c;--line:#2b2b33}
@media (prefers-color-scheme:light){
:root{--page:#f1eee8;--ink:#23211d;--mute:#6d685e;--line:#d6d1c6}}
body{margin:0;background:var(--page);color:var(--ink);font:15px/1.5 system-ui,sans-serif}
main{max-width:980px;margin:0 auto;padding:24px 16px 64px}
h1{font-size:24px;margin:0 0 4px}p.lead{color:var(--mute);margin:0 0 20px}
nav{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 24px}
nav button{background:none;border:1px solid var(--line);color:var(--ink);padding:6px 12px;
border-radius:6px;cursor:pointer;font:inherit}
nav button[aria-pressed=true]{background:var(--ink);color:var(--page)}
h2{font-size:13px;letter-spacing:.08em;text-transform:uppercase;color:var(--mute);
margin:32px 0 8px;border-bottom:1px solid var(--line);padding-bottom:4px}
figure{margin:0 0 20px}figcaption{font-size:13px;color:var(--mute);margin:0 0 4px}
.win{border:1px solid var(--line);border-radius:8px;overflow:hidden}
.bar{height:22px;padding:0 10px;display:flex;align-items:center;gap:6px;background:#0003}
.bar i{width:9px;height:9px;border-radius:50%;background:#8886;display:block}
pre{margin:0;padding:12px 14px;overflow-x:auto;font:13px/1.35 ui-monospace,"Cascadia Mono",
Menlo,Consolas,monospace;white-space:pre}
.set{display:none}.set.on{display:block}
"""

SCRIPT = (
    "document.querySelectorAll('nav button').forEach(function(b){b.onclick=function(){"
    "document.querySelectorAll('nav button').forEach(function(x){x.setAttribute('aria-pressed',"
    "x===b?'true':'false')});document.querySelectorAll('.set').forEach(function(s){"
    "s.classList.toggle('on',s.id===b.dataset.k)})}})"
)


def build(out: Path) -> None:
    sets = []
    buttons = []
    for index, (key, label, bg, fg) in enumerate(PROFILES):
        sections = []
        last = ""
        for group, title, text in screens_for(key):
            if group != last:
                sections.append(f"<h2>{html.escape(group)}</h2>")
                last = group
            body = ansi_to_html(text.rstrip("\n"))
            sections.append(
                f"<figure><figcaption>{html.escape(title)}</figcaption><div class=win>"
                f"<div class=bar><i></i><i></i><i></i></div>"
                f'<pre style="background:{bg};color:{fg}">{body}</pre></div></figure>'
            )
        on = index == 0
        buttons.append(
            f'<button data-k="{key}" aria-pressed="{str(on).lower()}">{html.escape(label)}</button>'
        )
        sets.append(f'<div class="set{" on" if on else ""}" id="{key}">{"".join(sections)}</div>')
    page = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>John AI terminal screens</title><style>{CSS}</style></head><body><main>"
        "<h1>John AI terminal screens</h1>"
        '<p class="lead">The current output of the real code, drawn from synthetic data at 80 '
        "columns. Pick a colour profile.</p>"
        f"<nav>{''.join(buttons)}</nav>{''.join(sets)}</main><script>{SCRIPT}</script></body></html>"
    )
    out.write_text(page + "\n", encoding="utf-8", newline="\n")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--out", type=Path, default=ROOT / "docs" / "delivery" / "john-cli-v2-screens.html"
    )
    args = ap.parse_args()
    build(args.out)
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
