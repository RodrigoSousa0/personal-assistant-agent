"""Bounded, tool-free triage context and code-owned extraction guards."""

from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import dataclass, replace
from datetime import datetime
from zoneinfo import ZoneInfo

from pa.agents.context_budget import TRIAGE_BUDGET
from pa.core.clock import OWNER_TIMEZONE
from pa.core.models import (
    Commitment,
    ConversationWindow,
    EvidenceRef,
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
from pa.ingest.triage_fit import REPAIR_INSTRUCTION, SCHEMA, estimate_tokens
from pa.ingest.triage_prompt import SYSTEM_PROMPT, message_line, render_user_prompt
from pa.memory.places import airport_for
from pa.memory.temporal_resolve import ResolvedPrecision, ResolvedTime, due_window, resolve_time
from pa.memory.travel_slots import (
    DESTINATION_PREDICATE,
    ORIGIN_PREDICATE,
    SlotFact,
    TravelCommand,
)

logger = logging.getLogger(__name__)
# A bill or a deadline falls due at the end of its day; a meeting or a trip on a date does not.
_DEADLINE_KINDS = frozenset({ObligationKind.DEADLINE, ObligationKind.BILL})


@dataclass(frozen=True, slots=True)
class TriageMessage:
    event: SourceEvent
    body: str
    is_owner: bool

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
        return message_line("owner" if self.is_owner else "contact", local, self.body, self.flags)


@dataclass(frozen=True, slots=True)
class TriageContext:
    window: ConversationWindow
    new: tuple[TriageMessage, ...]
    earlier: tuple[TriageMessage, ...] = ()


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
    prompt = render_user_prompt([m.line for m in context.earlier], [m.line for m in context.new])
    if repair:
        prompt += REPAIR_INSTRUCTION
    return prompt, estimate_tokens(SYSTEM_PROMPT + prompt + SCHEMA)


def fit_context(context: TriageContext, *, repair: bool = False) -> tuple[TriageContext, str, int]:
    if not context.new:
        raise PaError(ErrorCategory.INVALID_INPUT, "no retained new messages")
    while True:
        prompt, estimate = render_and_estimate(context, repair=repair)
        if estimate <= TRIAGE_BUDGET.input_limit:
            return context, prompt, estimate
        if not context.earlier:
            # One message too large to read alone: nothing left to drop, and splitting a
            # message would change what it says. A budget failure, not a malformed input.
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "triage context exceeds input budget")
        context = replace(context, earlier=context.earlier[1:])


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


def derive_command(
    context: TriageContext, answer: TriageExtraction, requested_at: datetime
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
            offset = message.body.find(quote)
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
            evidence.append(_evidence(message, 0, len(message.body)))
    # An invitation without a quote still needs code-built evidence for its proposal.
    if not evidence:
        evidence.extend(_evidence(m, 0, len(m.body)) for m in context.new)
    if not evidence:
        return None, tuple(notes)
    when = quotes["when_quote"]
    due = TimeWindow(label=when, uncertain=True)
    when_key = None if when is None else normalise_when(_escape_pipe(when))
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
