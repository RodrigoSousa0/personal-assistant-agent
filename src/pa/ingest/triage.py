"""Bounded, tool-free triage context and code-owned extraction guards."""

from __future__ import annotations

import logging
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from pa.agents.context_budget import TRIAGE_BUDGET
from pa.core.clock import OWNER_TIMEZONE
from pa.core.models import (
    Commitment,
    ConversationWindow,
    EventKind,
    EvidenceRef,
    LinkAuthor,
    LinkIntent,
    ObligationKind,
    ObligationLinkCommand,
    ObligationState,
    SourceEvent,
    TimeWindow,
    TriageExtraction,
    TrustedContext,
    WindowState,
    normalise_when,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.db.windows import WindowRepository
from pa.ingest.triage_fit import (
    EXCERPT_CAPS,
    FIT_FAILURE_MESSAGE,
    LAST_RESORT_CAPS,
    REPAIR_INSTRUCTION,
    SCHEMA,
    cut_point,
    estimate_tokens,
)
from pa.ingest.triage_prompt import SYSTEM_PROMPT, message_line, render_user_prompt
from pa.memory.places import airport_for
from pa.memory.temporal_resolve import ResolvedPrecision, ResolvedTime, due_window, resolve_time
from pa.memory.travel_slots import (
    DESTINATION_PREDICATE,
    ORIGIN_PREDICATE,
    SlotFact,
    TravelCommand,
)
from pa.obligations.staleness import gate_reason, newest_source_age

logger = logging.getLogger(__name__)
# A bill or a deadline falls due at the end of its day; a meeting or a trip on a date does not.
_DEADLINE_KINDS = frozenset({ObligationKind.DEADLINE, ObligationKind.BILL})


@dataclass(frozen=True, slots=True)
class TriageMessage:
    event: SourceEvent
    body: str
    is_owner: bool
    # How many characters of `body` the model is shown (None: all). Set only by `fit_context`.
    shown: int | None = None

    @property
    def visible(self) -> str:
        """The text the model sees: the whole body, or a prefix of it cut on a character
        boundary. Evidence is only ever taken from this text, so a span can never point at words
        the model did not read."""
        if self.shown is None or self.shown >= len(self.body):
            return self.body
        return self.body[: cut_point(self.body, self.shown)]

    @property
    def omitted(self) -> int:
        return len(self.body) - len(self.visible)

    @property
    def flags(self) -> tuple[str, ...]:
        """The system flags shown to the model, read from the event columns and never from the
        body. `from_me` is omitted on an owner line, where it adds nothing."""
        event = self.event
        found = []
        if event.from_me and not self.is_owner:
            found.append("from_me")
        if event.forwarded:
            found.append("forwarded")
        if event.quoted_message_id is not None:
            found.append("quoted")
        return tuple(found)

    @property
    def line(self) -> str:
        anchor = self.event.anchor
        at = anchor.at or self.event.observed_at
        local = at.astimezone(ZoneInfo(anchor.zone or OWNER_TIMEZONE)).strftime("%H:%M")
        return message_line(
            "owner" if self.is_owner else "contact",
            local,
            self.visible,
            self.flags,
            self.omitted,
        )


@dataclass(frozen=True, slots=True)
class TriageContext:
    window: ConversationWindow
    new: tuple[TriageMessage, ...]
    earlier: tuple[TriageMessage, ...] = ()
    # Older NEW messages that did not fit and were not shown (the window is read in part).
    left_out: int = 0

    @property
    def cut(self) -> int:
        """How many shown NEW messages were shortened."""
        return sum(1 for m in self.new if m.omitted)


def build_triage_context(
    ctx: TrustedContext, store: Store, window: ConversationWindow, owner_handles: Collection[str]
) -> TriageContext:
    if window.owner_id != ctx.owner_id or window.state is not WindowState.CLOSED:
        raise PaError(ErrorCategory.INVALID_INPUT, "triage requires an owned closed window")

    def messages(source: ConversationWindow) -> tuple[TriageMessage, ...]:
        found: list[TriageMessage] = []
        # A revision of a deleted object may already sit in a closed window; the model never
        # sees it (retraction keeps the text, it does not reuse it).
        retracted = store.events.retracted_ids(ctx, source.event_ids)
        for event_id in source.event_ids:
            if event_id in retracted:
                continue
            event = store.events.get_event(ctx, event_id)
            body = store.events.get_body(ctx, event_id)
            if event is not None and body:
                found.append(TriageMessage(event, body, event.author_handle in owner_handles))
        return tuple(found)

    previous = WindowRepository(store.db).previous_closed_window(ctx, window)
    earlier = messages(previous)[-10:] if previous is not None else ()
    while sum(len(m.body.encode("utf-8")) for m in earlier) > 4096:
        earlier = earlier[1:]
    return TriageContext(window, messages(window), earlier)


def render_and_estimate(context: TriageContext, *, repair: bool = False) -> tuple[str, int]:
    """Keep rejected-attempt telemetry on the same full rendering as admission."""
    prompt = render_user_prompt(
        [m.line for m in context.earlier], [m.line for m in context.new], left_out=context.left_out
    )
    if repair:
        prompt += REPAIR_INSTRUCTION
    return prompt, estimate_tokens(SYSTEM_PROMPT + prompt + SCHEMA)


def _capped(messages: tuple[TriageMessage, ...], cap: int) -> tuple[TriageMessage, ...]:
    """Each message longer than `cap` characters shown as its first `cap` characters."""
    return tuple(replace(m, shown=cap) if len(m.body) > cap else m for m in messages)


def fit_context(context: TriageContext, *, repair: bool = False) -> tuple[TriageContext, str, int]:
    """Rebuild the context until the whole request fits, or refuse. Never returns one over the
    limit, because Ollama would truncate the start of it silently.

    Order, each step only if the one before did not fit: drop the lead-in (oldest first); shorten
    every long new message to a head excerpt, stepping the cap down; keep only the newest
    messages that fit at the smallest cap (the rest are counted in `left_out`); as a last
    resort shorten the one newest message further. A budget failure is left for a request that
    nothing can make fit.
    """
    if not context.new:
        raise PaError(ErrorCategory.INVALID_INPUT, "no retained new messages")

    def fits(trial: TriageContext) -> tuple[str, int] | None:
        prompt, estimate = render_and_estimate(trial, repair=repair)
        return (prompt, estimate) if estimate <= TRIAGE_BUDGET.input_limit else None

    current = context
    while True:
        found = fits(current)
        if found is not None:
            return current, *found
        if not current.earlier:
            break
        current = replace(current, earlier=current.earlier[1:])
    for cap in EXCERPT_CAPS:
        trial = replace(current, new=_capped(current.new, cap))
        found = fits(trial)
        if found is not None:
            return trial, *found
    smallest = _capped(current.new, EXCERPT_CAPS[-1])
    for dropped in range(1, len(smallest)):
        trial = replace(current, new=smallest[dropped:], left_out=current.left_out + dropped)
        found = fits(trial)
        if found is not None:
            return trial, *found
    newest = replace(
        current,
        new=smallest[-1:],
        left_out=current.left_out + len(smallest) - 1,
    )
    for cap in LAST_RESORT_CAPS:
        trial = replace(newest, new=_capped(newest.new, cap))
        found = fits(trial)
        if found is not None:
            return trial, *found
    # Nothing is left to cut without changing what the owner's mail says: a budget failure, not
    # a malformed input.
    raise PaError(ErrorCategory.BUDGET_EXHAUSTED, FIT_FAILURE_MESSAGE)


def _evidence(message: TriageMessage, start: int, end: int) -> EvidenceRef:
    event = message.event
    return EvidenceRef(
        source_event_id=event.event_id,
        revision=event.revision,
        provider_id=event.provider_id,
        span_start=start,
        span_end=end,
        observed_at=event.observed_at,
    )


def _escape_pipe(quote: str) -> str:
    """Make a pipe and a backslash literal in a key part, so a quote cannot forge the separator."""
    return quote.replace("\\", "\\\\").replace("|", "\\|")


def _resolved_key(resolved: ResolvedTime) -> str:
    if resolved.precision is ResolvedPrecision.INSTANT and resolved.start is not None:
        return resolved.start.isoformat()
    return f"{resolved.start_day}..{resolved.end_day}"


def _anchors_disagree(context: TriageContext, quote: str) -> bool:
    """True when the quoted time words occur in more than one shown message and mean different
    times there. A window is cut by arrival time, so one backlog read holds messages of several
    days: "amanhã" in Monday's message and in Friday's are different days, and the first match is
    not known to be the one the model read. Words that give the same time from every message
    that holds them (a written date) are not in doubt, and a new message still wins over the
    lead-in: only messages of the tier the quote was found in are compared."""
    holders = [m for m in context.new if quote in m.visible] or [
        m for m in context.earlier if quote in m.visible
    ]
    meanings: set[str | None] = set()
    for message in holders:
        try:
            resolved = resolve_time(quote, message.event.anchor)
        except Exception:  # a resolver fault is an unknown meaning, as in `derive_command`
            meanings.add(None)
            continue
        meanings.add(_resolved_key(resolved) if resolved.resolved else None)
    return len(meanings) > 1


def _owner_committed(
    context: TriageContext, kind: ObligationKind, quoted: list[TriageMessage]
) -> bool:
    """Whether the owner's own words commit to the plan the quotes name.

    Any owner message in the window is enough for every kind but travel. A trip starts research,
    so for travel the owner's message must be the one that carries a verified quote or the one
    that answers it: the message right after a quote-carrying one, or a reply that names it
    (`quoted_message_id`). An unrelated owner message in the same window (a contact's travel line,
    then "ok, dinner at eight") commits nothing. When no quote was verified there is nothing to
    attribute, and any owner message counts, as before."""
    owners = [m for m in context.new if m.is_owner]
    if kind is not ObligationKind.TRAVEL or not quoted:
        return bool(owners)
    carriers = {m.event.event_id for m in quoted}
    provider_ids = {m.event.provider_id for m in quoted}
    sequence = (*context.earlier, *context.new)
    for index, message in enumerate(sequence):
        if not message.is_owner or message not in context.new:
            continue
        if message.event.event_id in carriers:
            return True
        if index > 0 and sequence[index - 1].event.event_id in carriers:
            return True
        if message.event.quoted_message_id in provider_ids:
            return True
    return False


def _owner_wrote(message: TriageMessage) -> bool:
    """Whether the words of this message are the owner's own wording. The transport flag says who
    sent it, not who wrote it: a forwarded message carries a stranger's words, and an email body
    cannot be split into the owner's lines and the text quoted below them (a sent reply holds the
    contact's earlier mail), so neither counts (DR1a, security M1). The kinds are an allowlist of
    chat lines the owner typed, so a kind added later starts as not the owner's wording."""
    return (
        message.is_owner
        and not message.event.forwarded
        and message.event.event_kind in _OWNER_TYPED_KINDS
    )


_OWNER_TYPED_KINDS = frozenset({EventKind.MESSAGE, EventKind.EDIT})


def _link_author(quoted: Sequence[TriageMessage], new: Sequence[TriageMessage]) -> LinkAuthor:
    """Whose wording a command rests on, over the quoted messages and every new message of the
    window (DR1a-2). Authorship is the transport's flags (`_owner_wrote`), never the text or the
    model. The model picks the quote, so a quote of the owner's words in a window where a contact
    wrote the cancel is not the owner's alone: every new message counts too (DR1a, F5). No quote
    is `others`; a split between the owner's typed lines and anything else is `mixed`."""
    if not quoted:
        return LinkAuthor.OTHERS
    wrote = [_owner_wrote(m) for m in (*quoted, *new)]
    if all(wrote):
        return LinkAuthor.OWNER
    return LinkAuthor.MIXED if any(wrote) else LinkAuthor.OTHERS


DEFAULT_UNDATED_MAX_AGE = timedelta(days=14)
SKIPPED_PREFIX = "skipped:"


def derive_command(
    context: TriageContext,
    answer: TriageExtraction,
    requested_at: datetime,
    undated_max_age: timedelta = DEFAULT_UNDATED_MAX_AGE,
) -> tuple[ObligationLinkCommand | None, tuple[str, ...]]:
    evidence: list[EvidenceRef] = []
    notes: list[str] = []
    quotes: dict[str, str | None] = {}
    quoted_at: dict[str, EvidenceRef] = {}
    quote_messages: list[TriageMessage] = []
    when_message: TriageMessage | None = None
    for field in ("when_quote", "destination_quote", "origin_airport_quote"):
        quote: str | None = getattr(answer, field)
        quotes[field] = None
        if quote is None:
            continue
        for message in (*context.new, *context.earlier):
            # Only the text the model was shown: a quote found in a part it never saw is not
            # something it read.
            offset = message.visible.find(quote)
            if offset >= 0:
                quotes[field] = quote
                if field == "when_quote":
                    when_message = message
                quote_messages.append(message)
                quoted_at[field] = _evidence(message, offset, offset + len(quote))
                evidence.append(quoted_at[field])
                break
        else:
            notes.append(field)
    commitment = answer.commitment
    if commitment in {Commitment.TENTATIVE, Commitment.CONFIRMED} and not _owner_committed(
        context, answer.kind, quote_messages
    ):
        commitment = Commitment.INVITED
    intent = LinkIntent.UPSERT
    state = ObligationState.ACTIVE
    tentative = commitment is not Commitment.CONFIRMED
    if commitment is Commitment.CANCELLED:
        intent = LinkIntent.CANCEL
    elif commitment is Commitment.INVITED and answer.owner_must_act:
        state = ObligationState.PROPOSED
    elif commitment not in {Commitment.TENTATIVE, Commitment.CONFIRMED}:
        return None, tuple(notes)
    for message in context.new:
        if message.is_owner or intent is LinkIntent.CANCEL:
            evidence.append(_evidence(message, 0, len(message.visible)))
    # An invitation without a quote still needs code-built evidence for its proposal.
    if not evidence:
        evidence.extend(_evidence(m, 0, len(m.visible)) for m in context.new)
    if not evidence:
        return None, tuple(notes)
    when = quotes["when_quote"]
    due = TimeWindow(label=when, uncertain=True)
    when_key = None if when is None else normalise_when(_escape_pipe(when))
    if when is not None and when_message is not None and _anchors_disagree(context, when):
        logger.info("due quote left unresolved: the same words occur with different dates")
        when_message = None
    if when is not None and when_message is not None:
        try:
            resolved = resolve_time(when, when_message.event.anchor)
        except Exception:  # a resolver fault must degrade to the label-only due, not wedge triage
            logger.warning("due quote resolver failed; keeping the label-only due")
        else:
            due = due_window(
                resolved, when, deadline=resolved.deadline or answer.kind in _DEADLINE_KINDS
            )
            if resolved.resolved:
                # The same words a week apart are different dues, so the key carries the day.
                # A pipe in the quote is escaped so it cannot forge the separator.
                escaped = _escape_pipe(when)
                when_key = normalise_when(f"{escaped}|{_resolved_key(resolved)}")
            else:
                logger.info("due quote left unresolved: %s", resolved.reasons[0].value)
    if intent is LinkIntent.UPSERT:
        # Old mail about a date that has passed, or about nothing dated at all, is history and
        # not a task. Dates and types only; a cancellation is never judged (an old "cancelled"
        # still closes things), and a future date from old mail still counts.
        command_evidence = tuple(dict.fromkeys(evidence))
        # The newest of the events the obligation will cite, the same set the one-time tidy reads
        # back, judged by how old it was when first seen and not by when this run happens.
        seen = {m.event.event_id: m.event for m in (*context.new, *context.earlier)}
        cited = [seen[i] for i in dict.fromkeys(e.source_event_id for e in command_evidence)]
        stale = gate_reason(due, newest_source_age(cited), requested_at, undated_max_age)
        if stale is not None:
            return None, (*notes, SKIPPED_PREFIX + stale.replace(":", "_"))
    window = context.window
    command = ObligationLinkCommand(
        owner_id=window.owner_id,
        connection_id=window.connection_id,
        resource_id=window.resource_id,
        window_id=window.window_id,
        intent=intent,
        kind=answer.kind,
        state=state,
        tentative=tentative,
        title=answer.title,
        due=due,
        when_key=when_key,
        evidence=tuple(dict.fromkeys(evidence)),
        requested_at=requested_at,
        author=_link_author(quote_messages, context.new),
    )
    slots = _travel_slots(answer.kind, intent, quotes, quoted_at)
    if slots:
        return TravelCommand(**command.model_dump(), slots=slots), tuple(notes)
    return command, tuple(notes)


def _travel_slots(
    kind: ObligationKind,
    intent: LinkIntent,
    quotes: dict[str, str | None],
    quoted_at: dict[str, EvidenceRef],
) -> tuple[SlotFact, ...]:
    """The destination and origin of a trip, as airport codes, from quotes that were found word
    for word in the window. The lookup is the closed place table's, in code; a place it does not
    know gives no slot (and so no search), and only a travel obligation that is not being
    cancelled has any."""
    if kind is not ObligationKind.TRAVEL or intent is not LinkIntent.UPSERT:
        return ()
    found: list[SlotFact] = []
    for field, predicate in (
        ("destination_quote", DESTINATION_PREDICATE),
        ("origin_airport_quote", ORIGIN_PREDICATE),
    ):
        quote = quotes[field]
        code = None if quote is None else airport_for(quote)
        if code is not None:
            found.append(SlotFact(predicate=predicate, code=code, evidence=quoted_at[field]))
    return tuple(found)
