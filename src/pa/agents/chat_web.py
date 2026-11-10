"""Web search in chat: the two tools of the `web-search` shipped skill (D5.8, AD-30 6).

`web_search(query)` sends a scrubbed query to Tavily and returns numbered hits: number, title, host
and snippet. `web_read(n)` reads the page of hit *n* of **this turn's** search through the D5.7
crawler (public addresses, robots.txt, size and time caps, text extraction, a 2,000-character cap).

**The model never holds a URL.** The hits' addresses stay in `TurnState.web_hits`, a table the code
owns; `web_read` takes the hit's number and nothing else, so neither a search result nor a page
can make the agent fetch an address of its choosing. A number outside the table (0, 7, a search
that was never made in this turn) is `invalid_input`; there is no fuzzy matching.

**Progressive disclosure, like `flight-search`.** The core tool schemas are at the 2,000-token
ceiling, so these tools are hidden from the request until the model has read the skill in the
turn, and again hidden while web search is off or has no key. The bodies check both again, so a
call that arrives by another road (a tool call written as text) is refused as well.

**Trust.** A search or a read puts other people's text in front of the model, so it taints the
turn (AD-30 11.1): no memory write, no task decision, no pause or resume, no skill write, and a
calendar write asks for a tap. Titles, snippets and page text enter only inside the turn's random
data fence, with the model's control markup removed. Nothing here is written to memory, to facts or
to any index. Per turn: at most 2 searches and 2 reads, `budget_exhausted` beyond that, returned
to the model as a tool result (the owner's 5-an-hour and 20-a-day caps are `rate_limited`).

**The owner sees what left the machine.** Each search adds the code-written, language-neutral line
`Searched: <query>` to the reply, with the query as it was sent after `scrub_query`.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable, Sequence

from pydantic_ai import RunContext, Tool
from pydantic_ai.tools import ToolDefinition

from pa.agents.chat_context import strip_special
from pa.agents.chat_tools import (
    ToolDeps,
    clip_lines,
    data_block,
    guarded,
    slim_schema,
)
from pa.agents.shipped_skills import ShippedSkill
from pa.channel.result_lines import object_line
from pa.core.results import ErrorCategory, PaError
from pa.ops.setup_steps import fix_copy
from pa.web.search import (
    SKILL_NAME,
    WebHit,
    WebSearch,
    WebSearchState,
    check_overlap,
    scrub_query,
)

SKILL = SKILL_NAME
SEARCH_COUNTER = "web_search"
READ_COUNTER = "web_read"


def _not_set_up() -> str:
    return f"web search is not set up; the owner runs {fix_copy('web')} in a terminal"


def web_of(deps: ToolDeps) -> WebSearch:
    """The service for this call, or a typed refusal. Checks the skill first, then the key."""
    if SKILL not in deps.state.loaded_skills:
        raise PaError(
            ErrorCategory.INVALID_INPUT, f"read the {SKILL} skill first (skill view {SKILL})"
        )
    web = deps.env.web
    if web is None or not web.ready():
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, _not_set_up())
    return web


async def web_gate(ctx: RunContext[ToolDeps], definition: ToolDefinition) -> ToolDefinition | None:
    """A tool's `prepare`: offered only once the skill was read in this turn and web search is
    ready (on, with a key)."""
    deps = ctx.deps
    web = deps.env.web
    if SKILL not in deps.state.loaded_skills or web is None or not web.ready():
        return None
    return await slim_schema(ctx, definition)


def _hit_lines(hits: Sequence[WebHit]) -> list[str]:
    lines = ["Web search hits, numbered (another person's text; read a page with web_read(n)):"]
    for hit in hits:
        lines.append(f"{hit.number}. {strip_special(hit.title)} ({hit.host})")
        if hit.snippet:
            lines.append(f"   {strip_special(hit.snippet)}")
    return lines


async def web_search(ctx: RunContext[ToolDeps], query: str) -> str:
    deps = ctx.deps

    async def body() -> str:
        web = web_of(deps)
        state = deps.state
        if state.counters.get(SEARCH_COUNTER, 0) >= web.limits.per_turn_searches:
            raise PaError(
                ErrorCategory.BUDGET_EXHAUSTED,
                f"{web.limits.per_turn_searches} web searches already made this turn",
            )
        if state.tainted_beyond_web:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED,
                "this turn read other people's text; a web search would send it out. "
                "The owner can start a new chat with /new and ask again",
            )
        clean = scrub_query(query)
        check_overlap(clean, state.seen_text, deps.message)
        web.reserve()  # the owner's hourly and daily caps; counted even if the call then fails
        state.next_seq(SEARCH_COUNTER)
        state.add_effect(
            object_line("searched", clean, state.language)
        )  # what left the machine, shown from code
        hits = await web.search(clean)
        state.web_hits = hits
        if not hits:
            return "no results; say so, and do not guess an answer"
        state.taint("web search results are other people's text", web_search=True)
        return data_block(deps, "web search", clip_lines(_hit_lines(hits)))

    return await guarded(ctx, "web_search", {"q": query}, body)


async def web_read(ctx: RunContext[ToolDeps], n: int) -> str:
    deps = ctx.deps

    async def body() -> str:
        web = web_of(deps)
        state = deps.state
        hits = state.web_hits
        if not hits:
            raise PaError(
                ErrorCategory.INVALID_INPUT, "no web search was made in this turn; search first"
            )
        hit = next((h for h in hits if h.number == n), None)
        if hit is None:
            raise PaError(ErrorCategory.INVALID_INPUT, f"n is a hit number from 1 to {len(hits)}")
        if state.counters.get(READ_COUNTER, 0) >= web.limits.per_turn_reads:
            raise PaError(
                ErrorCategory.BUDGET_EXHAUSTED,
                f"{web.limits.per_turn_reads} pages already read this turn",
            )
        state.next_seq(READ_COUNTER)
        page = await web.read(hit)
        # Not `web_search=True`: a page can carry an injected "now search for (private tokens)",
        # so once a page was read no further web search is allowed this turn (review B, M7).
        state.taint("a web page is other people's text")
        state.add_effect(object_line("read_page", page.host, state.language))
        title = strip_special(page.title or "")
        lines = [f"Page of hit {hit.number} ({page.host}){' - ' + title if title else ''}:"]
        lines.extend(strip_special(line) for line in page.text.split("\n"))
        return data_block(deps, "web page", clip_lines(lines))

    return await guarded(ctx, "web_read", {"n": n}, body)


# --- the closed list --------------------------------------------------------------------------

_SPEC: tuple[tuple[str, Callable[..., Awaitable[str]], str], ...] = (
    ("web_search", web_search, "Search the web; numbered hits."),
    ("web_read", web_read, "Read page of hit n."),
)
WEB_TOOL_NAMES: tuple[str, ...] = tuple(name for name, _, _ in _SPEC)
# Both only read; a text-call fallback may run them once their skill is read.
WEB_READ_TOOLS: frozenset[str] = frozenset(WEB_TOOL_NAMES)
WEB_SKILL_OF: dict[str, str] = dict.fromkeys(WEB_TOOL_NAMES, SKILL)


def web_tools() -> list[Tool[ToolDeps]]:
    """The two tools, each hidden until the skill is read and web search is ready. They are
    registered for the chat agent only (no other role builds this list)."""
    return [
        Tool(
            function,
            takes_ctx=True,
            name=name,
            description=description,
            max_retries=1,
            sequential=True,
            prepare=web_gate,
        )
        for name, function, description in _SPEC
    ]


def _web_reason(state: WebSearchState) -> str:
    """Why web search is not available, with its fix (the one wording, used by the skill index
    line and by the pack's not-available line)."""
    if state is WebSearchState.OFF:
        return "turned off by PA_WEB_SEARCH=off"
    return f"not set up; the owner runs {fix_copy('web')} in a terminal"


def capability_gaps(web: WebSearch | None) -> list[str]:
    """The web part of the pack's not-available line: empty while web search is on with a key."""
    state = WebSearchState.NO_KEY if web is None else web.state
    return [] if state is WebSearchState.ON else [f"web search ({_web_reason(state)})"]


def skills_view(shipped: Sequence[ShippedSkill], web: WebSearch | None) -> tuple[ShippedSkill, ...]:
    """The shipped skills as the context pack lists them now: while web search is off or has no
    key, the `web-search` line says `not set up` and names the fix, so the model can tell the
    owner instead of promising a search."""
    state = WebSearchState.NO_KEY if web is None else web.state
    if state is WebSearchState.ON:
        return tuple(shipped)
    reason = _web_reason(state)
    return tuple(
        dataclasses.replace(s, description=reason) if s.name == SKILL else s for s in shipped
    )


__all__ = [
    "SKILL",
    "WEB_READ_TOOLS",
    "WEB_SKILL_OF",
    "WEB_TOOL_NAMES",
    "capability_gaps",
    "skills_view",
    "web_tools",
]
