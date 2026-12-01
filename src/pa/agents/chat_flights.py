"""Flight options in chat: the two tools of the `flight-search` shipped skill (AD-30, D4.17d).

`flight_search(destination, date[, return_date])` notes the owner's request as a task; the
preparation step (`pa.ops.prepare`, D5.6f) reads the options in the background and the owner gets
the one prepared notice. `offers(task)` reads the stored preparation of one of the owner's tasks
and hands the model its typed options.

**Progressive disclosure.** The core tool schemas are at the 2,000-token ceiling of the chat
profile, so these two tools are not in the prompt. They are offered only after the model has read
the `flight-search` skill in this turn (`skill view flight-search`, `TurnState.loaded_skills`),
which the pack announces with one index line. `skill_gate` is the `prepare` function that hides
them until then; the bodies check again, so a tool call that arrives some other way (a text call)
is refused too.

**The seam of D6.8.** `store_flight_task` turns a validated request into a stored task through
`pa.obligations.flight_tasks.create_flight_task`, the one place that writes the task and its typed
destination slot (closed place table, owner channel, idempotent per message). It adds the title and
the per-turn message ID and nothing else.

**Trust.** The offers are observed web data: typed fields only, the provider name reduced to
letters, digits and spaces, inside the turn's random data fence, and reading them taints the turn
(a calendar write after it asks for a tap). `offers` reads; it books and pays nothing, and there
is no tool that does.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, timedelta

from pydantic_ai import RunContext, Tool
from pydantic_ai.tools import ToolDefinition

from pa.agents.chat_context import local_text
from pa.agents.chat_tools import (
    ToolDeps,
    clip_lines,
    data_block,
    edits_required,
    guarded,
    parse_day,
    refuse_if_tainted,
    slim_schema,
)
from pa.agents.prepared_offers import stored_offers
from pa.channel.result_lines import object_line
from pa.core.clock import to_owner_local
from pa.core.models import FlightOption, TimeWindow
from pa.core.results import ErrorCategory, PaError
from pa.memory.places import airport_for
from pa.obligations import flight_tasks
from pa.obligations.service import is_owner_authored

SKILL = "flight-search"
TITLE_PREFIX = "Find flights to "  # the title is for the owner; research is driven by the slot
MAX_SHOWN_OFFERS = 5
MAX_DESTINATION_CHARS = 60


def _safe_provider(name: str) -> str:
    """Letters, digits and spaces of page text, nothing else (structure, not wording)."""
    return "".join(c for c in name if (c.isascii() and c.isalnum()) or c == " ")


PrepareFn = Callable[[RunContext[ToolDeps], ToolDefinition], Awaitable[ToolDefinition | None]]


# --- the gate ---------------------------------------------------------------------------------


def skill_gate(skill: str) -> PrepareFn:
    """A tool's `prepare`: the tool is in the request only once `skill` was read in this turn."""

    async def prepare(
        ctx: RunContext[ToolDeps], definition: ToolDefinition
    ) -> ToolDefinition | None:
        if skill not in ctx.deps.state.loaded_skills:
            return None
        return await slim_schema(ctx, definition)

    return prepare


def require_skill(deps: ToolDeps) -> None:
    """Defence in depth: the tool is hidden until the skill is read, and refuses without it."""
    if SKILL not in deps.state.loaded_skills:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED, f"read the {SKILL} skill first (skill view {SKILL})"
        )


# --- flight_search ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FlightRequest:
    """A validated request: the place as the owner named it, the outbound day and the optional
    return day. Every field was checked by code; the day is an ISO date from the date table."""

    destination: str
    day: date
    return_day: date | None


@dataclass(frozen=True, slots=True)
class FlightTask:
    """The task a request became: its ref (for an alias), its title, and whether it was new."""

    obligation_id: str
    title: str
    due: TimeWindow
    created: bool
    return_kept: bool


def store_flight_task(deps: ToolDeps, request: FlightRequest, seq: int) -> FlightTask:
    """Store the request through the one seam of D6.8 (`pa.obligations.flight_tasks`): an
    owner-authored task titled `Find flights to <place>`, due the outbound day, with the
    destination as a typed slot the preparation step researches. The place is looked up in the
    closed table in code. The slot has nowhere to keep a return day, so `return_kept` is False and
    the tool says the search is outbound only. Blocking.

    Refused (`invalid_input`) for a place the table does not know: a task that is never prepared
    would be a silent promise. A repeat of the same message makes no second task and writes the
    slot again if the first attempt stopped before it."""
    code = airport_for(request.destination)
    if code is None:
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            "John AI cannot search flights to that place yet; ask the owner for a nearby city"
            " or the nearest large airport",
        )
    state, env = deps.state, deps.env
    title = f"{TITLE_PREFIX}{request.destination}"
    made = flight_tasks.create_flight_task(
        env.store,
        env.clock,
        deps.ctx,
        owner_entity=env.owner_entity,
        control_connection_id=env.control_connection_id,
        control_chat_id=env.control_chat_id,
        message_id=f"{state.message_id}:flight{seq}",
        destination_code=code,
        day=request.day,
        title=title,
        at=state.sent_at,
        now=env.clock.now(),
    )
    return FlightTask(
        made.obligation.obligation_id, title, made.obligation.due, made.created, False
    )


def _request(deps: ToolDeps, destination: str, day_text: str, return_text: str) -> FlightRequest:
    place = " ".join(destination.split())
    if not 2 <= len(place) <= MAX_DESTINATION_CHARS:
        raise PaError(ErrorCategory.INVALID_INPUT, "destination is the place, 2 to 60 characters")
    day = parse_day(day_text, "date")
    today = to_owner_local(deps.state.sent_at).date()
    if day < today:
        raise PaError(ErrorCategory.INVALID_INPUT, "that date is already in the past")
    if day > today + timedelta(days=366):
        raise PaError(ErrorCategory.INVALID_INPUT, "that date is more than a year away")
    back = None
    if return_text.strip():
        back = parse_day(return_text, "return_date")
        if back < day:
            raise PaError(
                ErrorCategory.INVALID_INPUT, "the return date is before the outbound date"
            )
    return FlightRequest(place, day, back)


async def flight_search(
    ctx: RunContext[ToolDeps], destination: str, date: str, return_date: str = ""
) -> str:
    deps = ctx.deps
    args: dict[str, object] = {"d": destination, "t": date, "r": return_date}

    async def body() -> str:
        require_skill(deps)
        refuse_if_tainted(
            deps,
            "note a flight search",
            "tell the owner it was not noted and that the search itself is not affected",
        )
        edits_required(deps)
        request = _request(deps, destination, date, return_date)
        seq = deps.state.next_seq("flight_search")
        task = await deps.env.blocking(lambda: store_flight_task(deps, request, seq))
        ref = f"obligation:{task.obligation_id}"
        alias = deps.state.alias_for(ref, f"due {request.day.isoformat()} {task.title}"[:96])
        deps.state.supply(ref)
        deps.state.add_effect(
            object_line("task_added", task.title, deps.state.language, due_day=request.day)
        )
        note = (
            ""
            if task.return_kept or request.return_day is None
            else (" The search covers the outbound flight only; the return date was not kept.")
        )
        return (
            f"ok: task {alias} {'created' if task.created else 'already existed'}. John AI reads"
            " the options in the background and tells the owner; nothing is booked." + note
        )

    return await guarded(ctx, "flight_search", args, body, effect=True)


# --- offers -----------------------------------------------------------------------------------


def _money(option: FlightOption) -> str:
    """`120.00 EUR`: minor units in two decimals, the convention of the prepared notice."""
    minor = option.price.amount_minor
    return f"{minor // 100}.{minor % 100:02d} {option.price.currency}"


def offer_line(number: int, option: FlightOption) -> str:
    """One typed option: airports, owner-zone times, stops, price and when it was observed. The
    provider is page text, so only letters, digits and spaces of it are kept."""
    provider = _safe_provider(option.provider).strip()[:24] or "airline"
    stops = "direct" if option.stops == 0 else f"{option.stops} stop(s)"
    return (
        f"{number}. {provider}, {option.departure_airport} to {option.arrival_airport},"
        f" {local_text(option.departure_at)} to {to_owner_local(option.arrival_at):%H:%M},"
        f" {stops}, {_money(option)}, observed {local_text(option.observed_at)}"
    )


async def offers(ctx: RunContext[ToolDeps], task: str) -> str:
    deps = ctx.deps

    async def body() -> str:
        require_skill(deps)
        state, env = deps.state, deps.env
        ref = state.resolve(task, "obligation")
        oid = ref.partition(":")[2]
        obligation = await env.blocking(lambda: env.obligations.get_obligation(deps.ctx, oid))
        if obligation is None:
            raise PaError(ErrorCategory.STALE_REVISION, "that task no longer exists")
        if not is_owner_authored(obligation):
            raise PaError(
                ErrorCategory.INVALID_INPUT, "options are read for the owner's own tasks only"
            )
        found = await env.blocking(lambda: stored_offers(env.store, deps.ctx, obligation))
        if found is None:
            return (
                "no prepared options for that task yet: John AI reads them in the background"
                " and tells the owner when they are ready. Say so; do not guess any."
            )
        state.taint("offers returned observed web data")
        lines = [f"offers for {task}: {len(found)} (availability not confirmed; nothing booked)"]
        lines.extend(offer_line(n, o) for n, o in enumerate(found[:MAX_SHOWN_OFFERS], 1))
        return data_block(deps, "offers", clip_lines(lines))

    return await guarded(ctx, "offers", {"t": task}, body)


# --- the closed list --------------------------------------------------------------------------

_SPEC: tuple[tuple[str, Callable[..., Awaitable[str]], str, bool], ...] = (
    ("flight_search", flight_search, "Note a flight search as a task.", False),
    ("offers", offers, "Read prepared flight options of T#.", True),
)
SKILL_TOOL_NAMES: tuple[str, ...] = tuple(name for name, _, _, _ in _SPEC)
SKILL_READ_TOOLS: frozenset[str] = frozenset(name for name, _, _, read in _SPEC if read)
# The skill that offers each tool: the text-call fallback checks it before it runs a read tool.
SKILL_OF: dict[str, str] = dict.fromkeys(SKILL_TOOL_NAMES, SKILL)


def skill_tools(*, edits: bool = True) -> list[Tool[ToolDeps]]:
    """The tools of the shipped skills, each hidden until its skill was read. With `edits=False`
    (an evaluation mode) only the read tool exists."""
    tools: list[Tool[ToolDeps]] = []
    gate = skill_gate(SKILL)
    for name, function, description, read in _SPEC:
        if not read and not edits:
            continue
        tools.append(
            Tool(
                function,
                takes_ctx=True,
                name=name,
                description=description,
                max_retries=1 if read else 0,
                sequential=True,
                prepare=gate,
            )
        )
    return tools


__all__ = [
    "SKILL",
    "SKILL_OF",
    "SKILL_READ_TOOLS",
    "SKILL_TOOL_NAMES",
    "FlightRequest",
    "FlightTask",
    "offer_line",
    "skill_gate",
    "skill_tools",
    "store_flight_task",
]
