"""What John AI can see and use, as plain entries (D11.7a, design section 4).

The Tools area has one source of truth: the entries built here. The terminal screens
(`pa.cli.screens`) and the Telegram text (`pa.channel.tools_text`) both draw from the same
`ToolsOverview`, so the two channels cannot say different things. Everything is a pure read of
state that already exists (connections, the trusted sites, the skill listing, the first-party MCP
server's descriptions); nothing here is changed, fetched, or read from a provider.

An entry holds a `code` and its `args`, never a sentence: the words come from
`pa.channel.tools_text`, which has the English and Portuguese catalogue, so the Telegram text
follows the owner's language and the terminal says it in English. A task title, a message body,
an event title, a token or an MCP description never reaches an entry: rows hold counts, ages and
the names of providers and skills (the privacy rule of 4.9).

An account with no connection row is "not connected" with the fix from the one setup table
(`pa.ops.setup_steps`), and it is listed in `ToolsOverview.unseen` (P9).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path

from pa.channel.status import age_text
from pa.core.clock import Clock
from pa.core.models import TrustedContext
from pa.db.store import Store
from pa.ops.setup_steps import DEMO_ACCOUNTS_FIX, SETUP_STEPS, command_for_source


class Mark(StrEnum):
    """How a row is drawn. `NONE` is an account that is not connected: it needs no attention."""

    OK = "ok"
    WARN = "warn"
    FAIL = "fail"
    OFF = "off"
    NONE = "none"


@dataclass(frozen=True, slots=True)
class SourceEntry:
    key: str  # what the owner types: gmail, calendar, whatsapp, sites, web_search, telegram
    group: str  # accounts, web, control
    label: str  # a proper name; the web rows are named by `key` in the text catalogue
    mark: Mark
    code: str  # connected, waiting, not_connected, disconnected, paused, failing, sites, ...
    args: tuple[str, ...] = ()
    fix: str | None = None  # a command, written once in the setup table
    provider: str | None = None
    connection_id: str | None = None
    state: str | None = None  # the stored connection state, None without a connection

    @property
    def needs_attention(self) -> bool:
        return self.mark in {Mark.WARN, Mark.FAIL}


@dataclass(frozen=True, slots=True)
class SkillEntry:
    name: str
    origin: str  # built_in, by_john, installed
    on: bool
    note: str = ""  # a code: "no_key" (web search has no key) or "web_off" (PA_WEB_SEARCH=off)


@dataclass(frozen=True, slots=True)
class McpToolEntry:
    """One tool of an owner-added server, as the screens list it. `label` is the owner's own
    "use it for" words; nothing a program wrote reaches an entry."""

    name: str
    state: str  # off, on, changed, refused, gone
    looks_like: str  # reads, changes
    label: str | None = None
    refusal: str | None = None  # a code of the read gate (`changes_by_name`, `takes_address`, ...)
    refusal_token: str | None = None  # the word of the gate's own list that caused it


@dataclass(frozen=True, slots=True)
class McpServerEntry:
    """The built-in server (`builtin`, always on) or one the owner added (D11.7e). The rows come
    from the registry and hold names, states, counts and times; the program's own text (its
    description, its output) is never in an entry."""

    name: str
    builtin: bool
    tools: tuple[str, ...]
    key: str = ""  # what the owner types after `/mcp`: `context` or the name they chose
    state: str = "ready"  # ready, changed (the program is a different file), off (john mcp off)
    off_since: datetime | None = None
    tool_entries: tuple[McpToolEntry, ...] = ()
    program: str | None = None
    args: tuple[str, ...] = ()
    says_it_is: tuple[str, str] | None = None  # (name, version), sanitised and clipped
    secret_env: tuple[str, ...] = ()
    added_at: datetime | None = None
    last_start: datetime | None = None
    last_start_ms: int | None = None
    calls_7d: int = 0
    folder: str | None = None

    @property
    def tools_on(self) -> int:
        return sum(1 for t in self.tool_entries if t.state == "on")

    @property
    def tools_changed(self) -> int:
        return sum(1 for t in self.tool_entries if t.state == "changed")

    @property
    def needs_attention(self) -> bool:
        return not self.builtin and (self.state == "changed" or self.tools_changed > 0)

    @property
    def fix(self) -> str | None:
        return f"john mcp review {self.key}" if self.needs_attention else None


@dataclass(frozen=True, slots=True)
class ToolsOverview:
    mode: str
    owner: str
    sources: tuple[SourceEntry, ...]
    skills: tuple[SkillEntry, ...]
    mcp: tuple[McpServerEntry, ...]
    # P9: (label, what it would read) of each account John AI cannot see, `what` a text code.
    unseen: tuple[tuple[str, str], ...] = ()

    @property
    def attention(self) -> int:
        return sum(1 for s in self.sources if s.needs_attention) + sum(
            1 for m in self.mcp if m.needs_attention
        )

    @property
    def first_fix(self) -> str | None:
        fix = next((s.fix for s in self.sources if s.needs_attention and s.fix), None)
        return fix or next((m.fix for m in self.mcp if m.fix), None)

    def source(self, key: str) -> SourceEntry | None:
        return next((s for s in self.sources if s.key == key), None)


@dataclass(frozen=True, slots=True)
class ConnectionRow:
    connection_id: str
    provider: str
    state: str
    last_published_at: datetime | None
    sync_failures: int = 0


@dataclass(frozen=True, slots=True)
class CatalogInputs:
    mode: str
    owner: str
    now: datetime
    connections: tuple[ConnectionRow, ...]
    telegram_paired: bool
    bot_username: str | None
    sites: int
    pages: int
    web_search: str | None  # on, off, no_key or no_keyring (`WebSearchState` values), None: unknown
    shipped_skills: tuple[str, ...]
    chat_skills: tuple[str, ...]
    mcp_tools: tuple[str, ...]
    mcp_servers: tuple[McpServerEntry, ...] = ()
    chat_skills_off: tuple[str, ...] = ()  # the chat skills among them that the owner turned off


# key, provider, label, what John AI cannot see without it (a text code). WhatsApp has no row in
# a fresh install, so this table (not the database) says which accounts exist.
ACCOUNTS: tuple[tuple[str, str, str, str], ...] = (
    ("gmail", "gmail", "Gmail", "mail"),
    ("calendar", "google_calendar", "Google Calendar", "calendar"),
    ("whatsapp", "whatsapp", "WhatsApp", "chats"),
)
_SOURCE_KIND = {"gmail": "email", "calendar": "calendar", "whatsapp": "whatsapp"}
KEYS = frozenset({"gmail", "calendar", "whatsapp", "sites", "web_search", "telegram"})
# One accepted spelling per source besides its key.
ALIASES = {
    "mail": "gmail",
    "google_calendar": "calendar",
    "web": "web_search",
    "web-search": "web_search",
    "site": "sites",
}


def source_key(typed: str) -> str | None:
    """The key a typed word names, or None. Case and surrounding space do not matter."""
    word = typed.strip().lower()
    word = ALIASES.get(word, word)
    return word if word in KEYS else None


def _account_entry(
    key: str,
    provider: str,
    label: str,
    what: str,
    rows: Sequence[ConnectionRow],
    now: datetime,
    *,
    demo: bool = False,
) -> SourceEntry:
    mine = [r for r in rows if r.provider == provider and r.state != "forgotten"]
    kind = _SOURCE_KIND[key]
    # `john onboard google` refuses in demo mode; `john whatsapp pair` still links (probe mode).
    fix = DEMO_ACCOUNTS_FIX if demo and kind != "whatsapp" else command_for_source(kind)
    if not mine:
        return SourceEntry(
            key, "accounts", label, Mark.NONE, "not_connected", (what,), fix, provider
        )
    row = mine[-1]
    common = {"provider": provider, "connection_id": row.connection_id, "state": row.state}

    def entry(mark: Mark, code: str, *args: str, fix: str | None = None) -> SourceEntry:
        return SourceEntry(key, "accounts", label, mark, code, args, fix, **common)

    if row.state == "revoked":
        return entry(Mark.OFF, "disconnected", fix=fix)
    if row.state == "paused":
        return entry(Mark.OFF, "paused", fix=f"/resume {key}")
    if row.sync_failures:
        return entry(Mark.WARN, "failing", fix="john logs")
    if row.last_published_at is None:
        return entry(Mark.OK, "waiting")
    return entry(Mark.OK, "connected", age_text(now - row.last_published_at))


def _web_entries(i: CatalogInputs) -> list[SourceEntry]:
    sites = (
        SourceEntry("sites", "web", "", Mark.OK, "sites", (str(i.sites), str(i.pages)))
        if i.sites
        else SourceEntry("sites", "web", "", Mark.OFF, "no_sites")
    )
    fix = SETUP_STEPS["web"].command
    state = i.web_search
    if state == "on":
        search = SourceEntry("web_search", "web", "", Mark.OK, "search_on")
    elif state == "no_key":
        # Optional, like an account that is not connected: no key is a choice, not a fault, and
        # `john status` already draws it as an optional step.
        search = SourceEntry("web_search", "web", "", Mark.NONE, "search_no_key", fix=fix)
    elif state == "no_keyring":
        search = SourceEntry("web_search", "web", "", Mark.FAIL, "search_no_key", fix=fix)
    else:
        search = SourceEntry("web_search", "web", "", Mark.OFF, "search_off")
    return [sites, search]


def _search_note(state: str | None) -> str:
    """Why the web-search skill is off: `PA_WEB_SEARCH=off`, or no key to search with."""
    return "web_off" if state == "off" else "no_key"


def build_overview(i: CatalogInputs) -> ToolsOverview:
    sources: list[SourceEntry] = [
        _account_entry(key, provider, label, what, i.connections, i.now, demo=i.mode == "fixture")
        for key, provider, label, what in ACCOUNTS
    ]
    sources += _web_entries(i)
    if i.telegram_paired:
        sources.append(
            SourceEntry(
                "telegram",
                "control",
                "Telegram",
                Mark.OK,
                "paired",
                (i.bot_username,) if i.bot_username else (),
            )
        )
    else:
        sources.append(
            SourceEntry(
                "telegram",
                "control",
                "Telegram",
                Mark.NONE,
                "no_telegram",
                fix=SETUP_STEPS["telegram"].command,
            )
        )
    searching = i.web_search == "on"
    skills = [
        SkillEntry(
            name,
            "built_in",
            on=searching or name != "web-search",
            note="" if searching or name != "web-search" else _search_note(i.web_search),
        )
        for name in i.shipped_skills
    ]
    skills += [SkillEntry(name, "by_john", name not in i.chat_skills_off) for name in i.chat_skills]
    mcp = (
        McpServerEntry("John AI context", True, i.mcp_tools, key="context"),
        *i.mcp_servers,
    )
    unseen = tuple(
        (e.label, what)
        for key, _provider, _label, what in ACCOUNTS
        if (e := next(s for s in sources if s.key == key)).mark in {Mark.NONE, Mark.OFF}
        and e.state != "paused"
    )
    return ToolsOverview(i.mode, i.owner, tuple(sources), tuple(skills), mcp, unseen)


def owner_mcp_entries(
    store: Store, ctx: TrustedContext, now: datetime, data_dir: Path | None = None
) -> tuple[McpServerEntry, ...]:
    """The servers the owner added, from the registry (a database read; no program is started and
    no file is read)."""
    from pa.mcp_client.registry import McpRegistry, server_folder

    registry = McpRegistry(store)
    week_ago = now - timedelta(days=7)
    entries: list[McpServerEntry] = []
    for server in registry.servers(ctx):
        tools = registry.tools(ctx, server.name)
        says = (
            (server.server_name, server.server_version or "")
            if server.server_name is not None
            else None
        )
        entries.append(
            McpServerEntry(
                name=server.name,
                builtin=False,
                tools=tuple(t.name for t in tools),
                key=server.name,
                state="changed"
                if server.state == "changed"
                else ("ready" if server.enabled else "off"),
                off_since=server.off_since,
                tool_entries=tuple(
                    McpToolEntry(t.name, t.state, t.looks_like, t.label, t.refusal, t.refusal_token)
                    for t in tools
                ),
                program=server.program,
                args=server.args,
                says_it_is=says,
                secret_env=server.secret_env,
                added_at=server.added_at,
                last_start=server.last_start_at,
                last_start_ms=server.last_start_ms,
                calls_7d=registry.calls_since(ctx, week_ago, server.name),
                folder=None if data_dir is None else str(server_folder(data_dir, server.name)),
            )
        )
    return tuple(entries)


def builtin_mcp_tools() -> tuple[str, ...]:
    """The tools of the first-party context server, from its own descriptions (so a tool added
    there appears here, and nothing is written twice). Imported late: the server pulls in the
    model libraries, which the Tools screens do not otherwise need."""
    from pa.mcp_servers.context import DESCRIPTIONS

    return tuple(sorted(DESCRIPTIONS))


def gather_inputs(
    store: Store,
    ctx: TrustedContext,
    now: datetime,
    *,
    mode: str,
    clock: Clock,
    telegram_paired: bool,
    bot_username: str | None = None,
    web_search: Callable[[], str | None] = lambda: None,
    data_dir: Path | None = None,
) -> CatalogInputs:
    """Read the state the entries need. Only counts, names and states are read."""
    from pa.agents.shipped_skills import shipped_skills
    from pa.channel.status import read_status
    from pa.skills.registry import SkillRegistry
    from pa.web.registry import SiteRegistry

    with store.db.reader() as conn:
        providers = {
            r["connection_id"]: r["provider"]
            for r in conn.execute(
                "SELECT connection_id, provider FROM connections WHERE owner_id = ?",
                (ctx.owner_id,),
            )
        }
    rows = tuple(
        ConnectionRow(
            c.connection_id,
            providers.get(c.connection_id, "source"),
            c.state.value,
            c.last_published_at,
            c.sync_failures,
        )
        for c in read_status(store, ctx, now).connections
    )
    stats = SiteRegistry(store).stats(ctx)
    chat = SkillRegistry(store, clock).chat_skills(ctx)
    return CatalogInputs(
        mode=mode,
        owner=ctx.owner_id,
        now=now,
        connections=rows,
        telegram_paired=telegram_paired,
        bot_username=bot_username,
        sites=len(stats),
        pages=sum(s.pages for s in stats),
        web_search=web_search(),
        shipped_skills=tuple(s.name for s in shipped_skills()),
        chat_skills=tuple(s.name for s in chat),
        chat_skills_off=tuple(s.name for s in chat if not s.enabled),
        mcp_tools=builtin_mcp_tools(),
        mcp_servers=owner_mcp_entries(store, ctx, now, data_dir),
    )
