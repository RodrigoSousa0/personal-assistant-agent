"""Chat tools: what John AI does when the owner's plain words need a tool (D4.15, AD-28).

The flow of one owner message, for every channel (`pa.channel.plain_action` calls this):

1. **Offer.** `ChatTools.offer` pins this message's episode and reads the owner's *active* chat
   skills through the registry (`episode_skills`): only a skill the owner turned on, at the exact
   version and hash that was validated, is offered. The classifier sees one line per skill.
2. **Select.** The intent role's single call returns a skill name or none. The name is accepted
   only if it was offered (`validate_intent`); anything else changes nothing.
3. **Slots.** `fill_slots` gives the model that one skill's procedure and the message, and gets
   the tool's typed slots (`pa.agents.chat_slots`).
4. **Resolve and run, in code.** Every slot is checked to be a phrase of the owner's message;
   times, days and durations are resolved from the message's own sent time (the D4.10 resolver),
   the calendar and connection come from trusted state, the event ID is derived by code. A read
   tool answers from the owner's data. An effect tool becomes an `ActionProposal` with a code-built
   preview and the exact `/approve` line; nothing is sent, and "yes" approves nothing.

A skill never adds a tool, a slot or a capability: the tool list is `CHAT_TOOLS` in code, and a
stored skill of another name, family or capability is not offered. Event titles, mail and retrieved
text never reach the classifier; only the owner's own message does (the caller's duty).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

from pydantic_ai.models import Model

from pa.actions.calendar_events import calendar_create_payload, check_window
from pa.actions.proposals import ActionService
from pa.agents.ask_sources import SourceKind, SourceStatusReader, notice
from pa.agents.ask_text import clean_text, detect_language
from pa.agents.chat_slots import (
    CHAT_SKILL_FAMILY,
    CHAT_TOOLS,
    AgendaSlots,
    CreateEventSlots,
    FlightSlots,
    MoveEventSlots,
    TaskListSlots,
    ToolCatalog,
)
from pa.agents.intent import Clarify, IntentLabel, ValidIntent, clarification, without_time
from pa.agents.tool_slots import checked_phrase, fill_slots
from pa.channel.commands import clean_line, due_text
from pa.channel.nl_actions import (
    NlActions,
    NlReply,
    _anchor,  # pyright: ignore[reportPrivateUsage]  # one resolver, one set of time rules
    _is_past,  # pyright: ignore[reportPrivateUsage]
    _usable_reminder_time,  # pyright: ignore[reportPrivateUsage]
)
from pa.connectors.calendar import CALENDAR_PROVIDER
from pa.connectors.calendar_write import NO_WRITE_SCOPE_REPLY, NO_WRITE_SCOPE_REPLY_PT
from pa.core.clock import OWNER_TIMEZONE, Clock, ensure_utc
from pa.core.ids import ConnectionId
from pa.core.models import ConnectionState, EpisodeBudget, SkillVersion, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.runs import EpisodeRepository
from pa.db.store import Store
from pa.memory.agenda import AgendaReader, default_agenda_window
from pa.memory.calendar_projection import local_day_start
from pa.memory.conversation import Exchange, Turn
from pa.memory.temporal_resolve import (
    Reason,
    ResolvedPrecision,
    ResolvedTime,
    due_window,
    resolve_time,
)
from pa.skills.chat import ChatSkills, load_builtin_skills, shipped_content_hash
from pa.skills.context import SkillContext
from pa.skills.registry import SkillRegistry

PRIMARY_CALENDAR = "primary"  # what the calendar sync stores as `resource_id` (ops/sources.py)
DEFAULT_DURATION_MINUTES = 60
MAX_OVERLAPS_SHOWN = 3
MAX_AGENDA_LINES = 12
_BRUSSELS = ZoneInfo(OWNER_TIMEZONE)

# --- fixed texts, English then Portuguese ------------------------------------------------------

_TEXT: dict[str, tuple[str, str]] = {
    "event_title": (
        "What should I call the event? Say it like: add dentist Friday at 3pm.",
        "Como devo chamar ao evento? Diz por exemplo: marca dentista sexta às 15h.",
    ),
    "event_when": (
        "When is it? Say the day and the time, for example Friday at 3pm.",
        "Quando é? Diz o dia e a hora, por exemplo sexta às 15h.",
    ),
    "event_time_unclear": (
        "I could not tell the time for sure. Say it with am or pm, or in 24-hour time, for "
        "example Friday at 15:00.",
        "Não percebi com certeza a hora. Diz com am ou pm, ou em formato 24 horas, por exemplo "
        "sexta às 15:00.",
    ),
    "event_repeated_hour": (
        "That time happens twice that day because the clocks go back, so I won't guess which "
        "one. Tell me a different time.",
        "Essa hora acontece duas vezes nesse dia porque os relógios recuam, por isso não "
        "adivinho qual. Diz-me outra hora.",
    ),
    "event_skipped_hour": (
        "That time does not exist that day because the clocks go forward. Tell me a different "
        "time.",
        "Essa hora não existe nesse dia porque os relógios avançam. Diz-me outra hora.",
    ),
    "event_past": (
        "That time has already passed. Tell me a time that is still ahead.",
        "Essa hora já passou. Diz-me uma hora que ainda esteja por vir.",
    ),
    "event_duration": (
        "How long should it be? Say for example 30 minutes or 1 hour (from 5 minutes to 12 hours).",
        "Quanto tempo deve durar? Diz por exemplo 30 minutos ou 1 hora (de 5 minutos a 12 horas).",
    ),
    "no_calendar": (
        "I have no connected calendar to change. Run john onboard google first.",
        "Não tenho nenhum calendário ligado para alterar. Corre primeiro john onboard google.",
    ),
    "overlap": (
        "Heads-up: this overlaps with {what}.",
        "Atenção: isto sobrepõe-se a {what}.",
    ),
    "overlap_other": ("another event", "outro evento"),
    "changed_request": (
        "This is prepared from your message. To change anything, send a new message; I do not "
        "edit a request that is already prepared.",
        "Isto foi preparado a partir da tua mensagem. Para mudar alguma coisa, envia uma nova "
        "mensagem; não edito um pedido que já está preparado.",
    ),
    "agenda_day": (
        "Which day do you mean? Say for example Friday or tomorrow.",
        "Que dia queres ver? Diz por exemplo sexta ou amanhã.",
    ),
    "agenda_empty": (
        "Nothing in your calendar on {day}.",
        "Não tens nada no calendário em {day}.",
    ),
    "agenda_head": ("Your calendar on {day}:", "O teu calendário em {day}:"),
    # No day named: the next seven days, each line with its own date (D4.16).
    "agenda_empty_week": (
        "Nothing in your calendar for the next 7 days.",
        "Não tens nada no calendário para os próximos 7 dias.",
    ),
    "agenda_head_week": (
        "Your calendar for the next 7 days:",
        "O teu calendário para os próximos 7 dias:",
    ),
    "agenda_more": ("+{n} more", "+{n} mais"),
    "all_day": ("all day", "dia inteiro"),
    "flight_where": (
        "Where do you want to fly to? Say for example: find flights to Lisbon on the 20th.",
        "Para onde queres voar? Diz por exemplo: procura voos para Lisboa no dia 20.",
    ),
    "flight_when": (
        "When do you want to fly? Say the day, for example on the 20th.",
        "Quando queres voar? Diz o dia, por exemplo no dia 20.",
    ),
    "flight_noted": (
        "Noted as a task: {title}, due {when}. ID {oid}. I can't search for flights from chat "
        "yet, so nothing was searched, booked or paid. Send /done {oid} when you no longer need "
        "it.",
        "Registado como tarefa: {title}, para {when}. ID {oid}. Ainda não pesquiso voos por "
        "aqui, por isso nada foi pesquisado, reservado ou pago. Envia /done {oid} quando já não "
        "precisares.",
    ),
    "flight_duplicate": (
        "That is already noted as {oid}; I did not create another.",
        "Isso já está registado como {oid}; não criei outra.",
    ),
    "skill_off": (
        "John AI can't do that yet because that skill is off. Send /skills to see the skills and "
        "turn one on.",
        "O John AI ainda não faz isso porque essa capacidade está desligada. Envia /skills para "
        "ver as capacidades e ligar uma.",
    ),
    "calendar_blocked": (
        "I could not prepare that: the calendar connection is not available or you already "
        "refused this exact change.",
        "Não consegui preparar isso: a ligação ao calendário não está disponível ou já "
        "recusaste exatamente esta mudança.",
    ),
}


def _t(key: str, language: str, **values: str) -> str:
    english, portuguese = _TEXT[key]
    return (portuguese if language == "pt" else english).format(**values)


# --- durations ---------------------------------------------------------------------------------

_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3, "quatro": 4,
    "cinco": 5, "seis": 6, "sete": 7, "oito": 8, "nove": 9, "dez": 10,
}  # fmt: skip
_HOUR_UNIT = r"(?:h|hr|hrs|hour|hours|hora|horas)"
_MINUTE_UNIT = r"(?:m|min|mins|minute|minutes|minuto|minutos)"
_NUMBER = r"(\d{1,2}(?:[.,]\d)?|" + "|".join(_NUMBER_WORDS) + r")"
_H_M = re.compile(r"\b(\d{1,2})\s*h\s*(\d{1,2})\b")
_HOURS = re.compile(rf"\b{_NUMBER}\s*{_HOUR_UNIT}\b")
_MINUTES = re.compile(rf"\b{_NUMBER}\s*{_MINUTE_UNIT}\b")
_HALF_HOUR = re.compile(r"\b(?:half an hour|half hour|meia hora)\b")
_AN_HOUR = re.compile(r"\b(?:an hour|a hour|uma hora)\b")
_QUARTER = re.compile(r"\b(?:a quarter of an hour|um quarto de hora)\b")
_FILLER = frozenset({"for", "durante", "de", "and", "e", "about", "cerca", "por", "of", "a", "an"})


def _amount(text: str) -> float | None:
    if text in _NUMBER_WORDS:
        return float(_NUMBER_WORDS[text])
    try:
        return float(text.replace(",", "."))
    except ValueError:
        return None


def _plain(text: str) -> str:
    """Casefolded, accents removed, the decimal point kept (`fold` drops punctuation)."""
    decomposed = unicodedata.normalize("NFD", unicodedata.normalize("NFKC", text).casefold())
    return "".join(ch for ch in decomposed if not unicodedata.category(ch).startswith("M"))


def _scaled(text: str, factor: int) -> float | None:
    value = _amount(text)
    return None if value is None else value * factor


def parse_duration(text: str) -> int | None:
    """Minutes named by the owner's words ("30 minutes", "1h30", "2 hours", "meia hora"), or None
    when the words are not a plain duration. A guess is never made: leftover words are a no."""
    work = _plain(text)
    total = 0.0
    found = False

    def take(pattern: re.Pattern[str], minutes: Callable[[re.Match[str]], float | None]) -> None:
        nonlocal work, total, found
        for match in pattern.finditer(work):
            value = minutes(match)
            if value is None:
                continue
            total += value
            found = True
        work = pattern.sub(" ", work)

    take(_H_M, lambda m: int(m.group(1)) * 60 + int(m.group(2)))
    take(_QUARTER, lambda _m: 15)
    take(_HALF_HOUR, lambda _m: 30)
    take(_AN_HOUR, lambda _m: 60)
    take(_HOURS, lambda m: _scaled(m.group(1), 60))
    take(_MINUTES, lambda m: _scaled(m.group(1), 1))
    leftover = [w for w in re.findall(r"[a-z0-9]+", work) if w not in _FILLER]
    if not found or leftover or total <= 0:
        return None
    minutes = round(total)
    return minutes if minutes == total else None


# --- the offer ---------------------------------------------------------------------------------


class Blocking(Protocol):
    """Runs a database function off the event loop (`pa.ops.runtime.BlockingRunner`)."""

    def __call__[T](self, fn: Callable[[], T], /) -> Awaitable[T]: ...


@dataclass(frozen=True, slots=True)
class ChatOffer:
    """What one message may use: the active chat skills and this message's pinned procedures."""

    catalog: ToolCatalog
    skills: SkillContext


class ChatTools:
    """The chat tools of one owner's channel. Holds the same services the commands hold; every
    method takes the trusted context. `calendar_problem` says why calendar changes cannot be made
    right now (None: they can); None for the callable itself means "no check" (tests)."""

    def __init__(
        self,
        store: Store,
        clock: Clock,
        nl: NlActions,
        *,
        registry: SkillRegistry | None = None,
        calendar_problem: Callable[[], str | None] | None = None,
        calendar_id: str = PRIMARY_CALENDAR,
        calendar_provider: str = CALENDAR_PROVIDER,
        default_read_skills: bool = True,
    ) -> None:
        self._calendar_provider = calendar_provider
        self._shipped = {skill.name: skill for skill in load_builtin_skills()}
        self._store = store
        self._clock = clock
        self._nl = nl
        self._registry = registry or SkillRegistry(store, clock)
        self._calendar_problem = calendar_problem
        self._calendar_id = calendar_id
        self._episodes = EpisodeRepository(store.db)
        self._actions = ActionService(store)
        self._agenda = AgendaReader(store.db)
        self._status = SourceStatusReader(store, calendar_providers=(calendar_provider,))
        # The read skills (agenda, task list) are on for the owner from the start (D4.16). A test
        # that wants every skill off until it switches one on passes False.
        self._skills = ChatSkills(store, clock, self._registry)
        self._default_read_skills = default_read_skills
        self._defaulted: set[str] = set()

    # --- offer ---------------------------------------------------------------------------

    def _ensure_defaults(self, ctx: TrustedContext) -> None:
        """Once per owner and process, switch on the read skills the owner has never decided
        about (`ChatSkills.enable_defaults`). A context that is not an owner channel, or a store
        that refuses, leaves them as they are and is tried again with the next message."""
        if not self._default_read_skills or ctx.owner_id in self._defaulted:
            return
        try:
            self._skills.enable_defaults(ctx)
        except PaError:
            return
        self._defaulted.add(ctx.owner_id)

    def active_cues(self, ctx: TrustedContext) -> frozenset[str]:
        """The words of the owner's active chat skills, for the word gate. A message that no skill
        can take pins nothing and costs no call. The first call for an owner also switches on the
        read skills they have not decided about."""
        self._ensure_defaults(ctx)
        found: set[str] = set()
        for version in self._registry.active(ctx):
            tool = CHAT_TOOLS.get(version.manifest.name)
            if tool is not None and self._is_shipped(ctx, version):
                found |= tool.cues
        return frozenset(found)

    def _is_shipped(self, ctx: TrustedContext, version: SkillVersion) -> bool:
        """Is this stored version exactly the one John AI ships (name, version and content hash)?
        Name, family and capability are not enough: a learned or imported version can borrow all
        three and carry other text, and what a skill says reaches the model."""
        shipped = self._shipped.get(version.manifest.name)
        return (
            shipped is not None
            and version.manifest.family == CHAT_SKILL_FAMILY
            and version.manifest.version == shipped.version
            and version.content_hash == shipped_content_hash(ctx, shipped)
        )

    def offer(self, ctx: TrustedContext, turn: Turn) -> ChatOffer | None:
        """The active chat skills for this message, or None when the owner has none on (then
        nothing is pinned and the classifier sees no catalog)."""
        self._ensure_defaults(ctx)
        if not any(self._is_shipped(ctx, v) for v in self._registry.active(ctx)):
            return None
        key = f"chat:{self._nl.control_connection}:{turn.provider_message_id or turn.seq}"
        episode = self._episodes.get_or_create_keyed(ctx, key, self._clock.now())
        pinned = self._registry.episode_skills(ctx, episode.episode_id)
        usable: dict[str, str] = {}
        for version in pinned.versions:
            if not self._is_shipped(ctx, version):
                continue  # a stored skill that is not exactly the shipped one is never offered
            usable[version.manifest.name] = version.manifest.description
        entries = tuple(
            (summary.name, summary.description)
            for summary in pinned.context.index()
            if summary.name in usable
        )
        if not entries:
            return None
        return ChatOffer(ToolCatalog(entries), pinned.context)

    def skill_for_label(self, label: IntentLabel, offer: ChatOffer | None) -> str | None:
        """The skill a label that predates the catalog stands for (a calendar move), if active."""
        if label is IntentLabel.CALENDAR_CHANGE and offer is not None:
            return "calendar-move-event" if "calendar-move-event" in offer.catalog.names else None
        return None

    def off_reply(self, turn: Turn) -> NlReply:
        return NlReply(_t("skill_off", detect_language(turn.text)), "skill_off")

    # --- run -----------------------------------------------------------------------------

    async def run(
        self,
        model: Model,
        ctx: TrustedContext,
        turn: Turn,
        skill: str,
        offer: ChatOffer,
        episode: EpisodeBudget,
        *,
        blocking: Blocking,
        recent: Callable[[], Sequence[Exchange]],
    ) -> tuple[NlReply, EpisodeBudget]:
        """Run one tool for the owner's message: slot call, then code. Never raises for a refusal
        or a bad answer: those are replies."""
        tool = CHAT_TOOLS.get(skill)
        language = detect_language(turn.text)
        if tool is None or skill not in offer.catalog.names:
            return self.off_reply(turn), episode  # fail closed: not a tool, or not on
        if tool.effect:
            blocked = self._effect_blocked(ctx, language)
            if blocked is not None:
                return blocked, episode
        result = await fill_slots(
            model, self._clock, tool, offer.skills, turn.text, episode=episode
        )
        episode = result.episode
        slots = result.slots
        if slots is None or bool(getattr(slots, "ambiguous", True)):
            return NlReply(clarification(Clarify.UNCLEAR, turn.text), "clarify_unclear"), episode
        earlier = await blocking(lambda: tuple(recent()))
        reply = await blocking(lambda: self._execute(ctx, turn, slots, language, earlier))
        return reply, episode

    # --- effect gate -----------------------------------------------------------------------

    def _effect_blocked(self, ctx: TrustedContext, language: str) -> NlReply | None:
        """Why a calendar change cannot be prepared at all right now, before a model call is
        spent: no write consent, or no calendar connected. Nothing is queued."""
        problem = None if self._calendar_problem is None else self._calendar_problem()
        if problem is not None:
            text = (
                NO_WRITE_SCOPE_REPLY_PT
                if language == "pt" and problem == NO_WRITE_SCOPE_REPLY
                else problem
            )
            return NlReply(text, "calendar_not_enabled")
        if self._calendar_connection(ctx) is None:
            return NlReply(_t("no_calendar", language), "no_calendar")
        return None

    def _calendar_connection(self, ctx: TrustedContext) -> ConnectionId | None:
        active = [
            c
            for c in self._store.connections.list_connections(ctx, provider=self._calendar_provider)
            if c.state is ConnectionState.ACTIVE
        ]
        return active[0].connection_id if len(active) == 1 else None

    # --- the tools, in code ----------------------------------------------------------------

    def _execute(
        self,
        ctx: TrustedContext,
        turn: Turn,
        slots: object,
        language: str,
        earlier: Sequence[Exchange],
    ) -> NlReply:
        try:
            if isinstance(slots, CreateEventSlots):
                return self._create_event(ctx, turn, slots, language)
            if isinstance(slots, MoveEventSlots):
                return self._move_event(ctx, turn, slots, earlier)
            if isinstance(slots, AgendaSlots):
                return self._agenda_lookup(ctx, turn, slots, language)
            if isinstance(slots, TaskListSlots):
                return self._nl.list_tasks(ctx, turn)
            if isinstance(slots, FlightSlots):
                return self._flight_search(ctx, turn, slots, language)
        except PaError as exc:
            if exc.category in {ErrorCategory.STALE_REVISION, ErrorCategory.INVALID_INPUT}:
                return NlReply(_t("calendar_blocked", language), f"refused_{exc.category.value}")
            raise
        raise PaError(ErrorCategory.INVALID_INPUT, "no handler for this tool")

    # create ----------------------------------------------------------------------------------

    def _create_event(
        self, ctx: TrustedContext, turn: Turn, slots: CreateEventSlots, language: str
    ) -> NlReply:
        message = turn.text
        when = checked_phrase(slots.when_text, message, 80)
        title_raw = checked_phrase(slots.title, message, 120)
        if title_raw is None:
            return NlReply(_t("event_title", language), "clarify_event_title")
        title = without_time(title_raw, when)
        if when is None:
            return NlReply(_t("event_when", language), "clarify_event_when")
        sent_at = ensure_utc(turn.created_at)
        resolved = resolve_time(when, _anchor(sent_at))
        failure = _time_problem(resolved, sent_at)
        if failure is not None:
            return NlReply(_t(failure, language), f"clarify_{failure}")
        start = resolved.start
        if start is None:  # `_time_problem` returned None only for a resolved instant
            return NlReply(_t("event_when", language), "clarify_event_when")
        minutes = DEFAULT_DURATION_MINUTES
        duration = checked_phrase(slots.duration_text, message, 80)
        if slots.duration_text is not None:
            parsed = None if duration is None else parse_duration(duration)
            if parsed is None:
                return NlReply(_t("event_duration", language), "clarify_event_duration")
            minutes = parsed
        end = start + timedelta(minutes=minutes)
        try:
            check_window(start, end)
        except PaError:
            return NlReply(_t("event_duration", language), "clarify_event_duration")
        connection = self._calendar_connection(ctx)
        if connection is None:
            return NlReply(_t("no_calendar", language), "no_calendar")
        message_id = turn.provider_message_id or f"turn_{turn.seq}"
        # The connection is part of the key: a message ID that repeats on another connection (a
        # re-paired bot) is a new message, not the old proposal again.
        intent_key = f"chat_create:{self._nl.control_connection}:{message_id}"
        payload = calendar_create_payload(
            ctx.owner_id,
            calendar_id=self._calendar_id,
            intent_key=intent_key,
            title=title,
            start=start,
            end=end,
        )
        try:
            proposed = self._actions.propose(
                ctx,
                payload,
                intent_key=intent_key,  # this message again finds this proposal
                now=self._clock.now(),
                target_connection_id=connection,
            )
        except PaError as exc:
            if exc.category in {
                ErrorCategory.SOURCE_UNAVAILABLE,
                ErrorCategory.PERMISSION_DENIED,
                ErrorCategory.AMBIGUOUS,
                ErrorCategory.INVALID_INPUT,
            }:
                return NlReply(_t("calendar_blocked", language), "calendar_blocked")
            raise
        notes = self._overlap_notes(ctx, start, end, language)
        return self._nl.proposal_reply(
            proposed,
            language,
            what="a calendar event",
            outcome="event_proposed",
            notes=notes,
            footer=_t("changed_request", language),
        )

    def _overlap_notes(
        self, ctx: TrustedContext, start: datetime, end: datetime, language: str
    ) -> tuple[str, ...]:
        """Events already in the calendar that overlap the new one, named from the stored events.
        Their titles are the calendar's text, so they appear in the reply only (never in the
        payload or the preview) and not at all in minimal-reply mode."""
        try:
            found = self._agenda.events(ctx, start, end).events
        except PaError:
            return ()
        clashing = [e for e in found if e.status != "cancelled" and e.start < end and start < e.end]
        notes: list[str] = []
        for event in clashing[:MAX_OVERLAPS_SHOWN]:
            name = (
                _t("overlap_other", language)
                if self._nl.minimal
                else f"{clean_line(event.title, 60)} ({_hhmm(event.start)}-{_hhmm(event.end)})"
            )
            notes.append(_t("overlap", language, what=name))
        return tuple(notes)

    # move ------------------------------------------------------------------------------------

    def _move_event(
        self, ctx: TrustedContext, turn: Turn, slots: MoveEventSlots, earlier: Sequence[Exchange]
    ) -> NlReply:
        message = turn.text
        intent = ValidIntent(
            IntentLabel.CALENDAR_CHANGE,
            when_text=checked_phrase(slots.when_text, message, 80),
            old_when_text=checked_phrase(slots.old_when_text, message, 80),
            day_text=checked_phrase(slots.day_text, message, 80),
            target_text=checked_phrase(slots.target_text, message, 80),
        )
        return self._nl.execute(ctx, turn, intent, earlier)

    # agenda ----------------------------------------------------------------------------------

    def _agenda_lookup(
        self, ctx: TrustedContext, turn: Turn, slots: AgendaSlots, language: str
    ) -> NlReply:
        sent_at = ensure_utc(turn.created_at)
        anchor = _anchor(sent_at)
        day_text = checked_phrase(slots.day_text, turn.text, 80)
        day = None
        if day_text is not None:
            resolved = resolve_time(day_text, anchor)
            if (
                not resolved.resolved
                or resolved.precision is not ResolvedPrecision.DAY
                or resolved.start_day is None
                or resolved.end_day != resolved.start_day + timedelta(days=1)
                or not resolved.certain
            ):
                return NlReply(_t("agenda_day", language), "clarify_agenda_day")
            day = resolved.start_day
        report = self._status.report(ctx, SourceKind.CALENDAR)
        if not report.ready:
            # Not connected, paused or not synced yet: say so and how to fix it. "Nothing in your
            # calendar" would claim a look that never happened.
            text = notice(report, language) or ""
            return NlReply(text, "source_missing")
        if day is None:
            # No day named: now to the end of the seventh day after today, as `ask` reads it.
            start, end = default_agenda_window(sent_at)
        else:
            start, end = local_day_start(day), local_day_start(day + timedelta(days=1))
        events = [e for e in self._agenda.events(ctx, start, end).events if e.status != "cancelled"]
        if not events:
            if day is None:
                return NlReply(_t("agenda_empty_week", language), "agenda_empty")
            return NlReply(_t("agenda_empty", language, day=day.isoformat()), "agenda_empty")
        if day is None:
            head = _t("agenda_head_week", language)
        else:
            head = _t("agenda_head", language, day=day.isoformat())
        lines = [head]
        kept = [head]  # the conversation log keeps the same lines without the titles
        shown = events[:MAX_AGENDA_LINES]
        for event in shown:
            when = (
                _t("all_day", language)
                if event.all_day
                else f"{_hhmm(event.start)}-{_hhmm(event.end)}"
            )
            if day is None:  # a week spans days, so each line says which
                when = f"{event.start.astimezone(_BRUSSELS).date().isoformat()} {when}"
            title = "" if self._nl.minimal else f" {clean_line(event.title, 60)}"
            lines.append(f"{when}{title}")
            kept.append(when)
        if len(events) > MAX_AGENDA_LINES:
            more = _t("agenda_more", language, n=str(len(events) - MAX_AGENDA_LINES))
            lines.append(more)
            kept.append(more)
        # The titles are third-party text. The reply cites each event it shows, so erasing or
        # retracting one scrubs the stored reply, and the stored text holds no title at all.
        return NlReply(
            "\n".join(lines),
            "agenda",
            tuple(f"event:{event.event_id}" for event in shown),
            "\n".join(kept),
        )

    # flights ---------------------------------------------------------------------------------

    def _flight_search(
        self, ctx: TrustedContext, turn: Turn, slots: FlightSlots, language: str
    ) -> NlReply:
        """Record the request as an owner-authored task. John AI does not search or book from chat
        yet, and the reply says so: the preparation step reads a task only when it came from a
        source window, so this task is not prepared by itself."""
        destination = checked_phrase(slots.destination_text, turn.text, 60)
        if destination is None:
            return NlReply(_t("flight_where", language), "clarify_flight_where")
        when = checked_phrase(slots.when_text, turn.text, 80)
        if when is None:
            return NlReply(_t("flight_when", language), "clarify_flight_when")
        sent_at = ensure_utc(turn.created_at)
        resolved = resolve_time(when, _anchor(sent_at))
        if not _usable_reminder_time(resolved):
            return NlReply(_t("flight_when", language), "clarify_flight_when")
        if _is_past(resolved, sent_at):
            return NlReply(_t("event_past", language), "clarify_flight_past")
        title = clean_text(f"Find flights to {destination}", 120)
        created = self._nl.obligations.create_owner_authored(
            ctx,
            connection_id=self._nl.control_connection,
            chat_id=self._nl.control_chat,
            message_id=turn.provider_message_id or f"turn_{turn.seq}",
            title=title,
            due=due_window(resolved, when, deadline=False),
            at=turn.created_at,
            now=self._clock.now(),
        )
        oid = created.obligation.obligation_id
        if not created.created:
            return NlReply(
                _t("flight_duplicate", language, oid=oid), "duplicate", (f"obligation:{oid}",)
            )
        shown = "" if self._nl.minimal else title
        return NlReply(
            _t(
                "flight_noted",
                language,
                title=shown or "flights",
                when=due_text(created.obligation.due),
                oid=oid,
            ),
            "flight_noted",
            (f"obligation:{oid}",),
        )


def _time_problem(resolved: ResolvedTime, sent_at: datetime) -> str | None:
    """The key of the question to ask when a resolved time is not a usable event start, or None."""
    if Reason.REPEATED_HOUR in resolved.reasons:
        return "event_repeated_hour"
    if Reason.SKIPPED_HOUR in resolved.reasons:
        return "event_skipped_hour"
    if not resolved.resolved:
        return "event_when"
    if resolved.precision is not ResolvedPrecision.INSTANT or resolved.start is None:
        return "event_when"  # a day with no time is not an event start
    if not _usable_reminder_time(resolved):
        return "event_time_unclear"
    if resolved.start <= sent_at:
        return "event_past"
    return None


def _hhmm(value: datetime) -> str:
    return ensure_utc(value).astimezone(_BRUSSELS).strftime("%H:%M")


__all__ = [
    "DEFAULT_DURATION_MINUTES",
    "PRIMARY_CALENDAR",
    "ChatOffer",
    "ChatTools",
    "parse_duration",
]
