"""The owner's one content-minimal notice that a next step was prepared (D6.7).

Built from the typed publication only: the obligation's ID and kind, the specialist's code-set
status and counts. The model's `next_step` prose and the obligation's title come from source
text, so neither is ever in the notice; `/why <id>` shows the evidence on demand. The notice goes
through the ordinary effects path (`ActionService` proposes it, `Outbox` dispatches it), like the
new-task notice, and its intent key names the obligation revision, so a restart or a second tick
sends nothing new.
"""

from __future__ import annotations

from collections.abc import Sequence

from pa.channel.owner_text import (
    Mark,
    Styled,
    StyledBuilder,
    kind_glyph,
    label,
    task_handle,
)
from pa.core.models import Obligation, SpecialistPublication
from pa.memory.flags import FLAGGED_SOURCES_CONSTRAINT

PREPARED_TEMPLATE = "prepared"
APPROVAL_TEMPLATE = "approval_request"
FLAGGED_NOTICE = "The source looks like it contains instructions; check it before acting."

_STATUS_LABEL = {
    "proposed": "status_proposed",
    "needs_context": "status_needs_context",
    "blocked": "status_blocked",
}


# What a specialist may leave open, in words code wrote. The names are the ones code puts in a
# result (a fact predicate, or a fixed phrase of the specialist); nothing the model wrote is ever
# printed, so a label here is the whole vocabulary of "what is still open" in a notice.
UNKNOWN_LABELS = {
    "current calendar availability": "calendar availability",
    "obligation.travel.when": "travel date",
    "obligation.travel.destination": "destination",
    "obligation.travel.origin": "origin airport",
    "preference.travel.max_price": "price limit",
    "preference.travel.max_stops": "stops limit",
    "preference.travel.departure_airport": "departure airport",
    "route, dates and observed options": "route, date and options",
    "exact deadline and preparation constraints": "deadline and preparation details",
    "appointments, flexible block and working windows": "calendar blocks",
}


def render_unknown(
    unknown: Sequence[str], *, date_known: bool = False, language: str | None = None
) -> str:
    """The open questions as a list of code-set labels, or "" when there are none. An entry that
    is not a known label (the model may write its own) is counted, never shown.

    `date_known` says the obligation's own due is one certain date: the candidate fact that
    carries the owner's words for it is still a label and stays "uncertain" as a fact, but the
    date is no longer an open question."""
    if date_known:
        unknown = [u for u in unknown if not u.endswith(".when")]
    labels = list(dict.fromkeys(UNKNOWN_LABELS[u] for u in unknown if u in UNKNOWN_LABELS))
    other = sum(1 for u in unknown if u not in UNKNOWN_LABELS)
    if not labels and not other:
        return ""
    if not labels:
        noun = label("open_question" if other == 1 else "open_questions", language)
        return f"{other} {noun}"
    more = f" (+{other} {label('more', language)})" if other else ""
    return f"{label('still_open', language)}: " + ", ".join(labels) + more


def render_prepared_notice(
    obligation: Obligation,
    publication: SpecialistPublication,
    *,
    approvals_asked: int = 0,
    notes: Sequence[str] = (),
    date_known: bool = False,
    flights: Styled | None = None,
    language: str | None = None,
    phone_link: str | None = None,
) -> Styled:
    """The one notice that a next step was prepared (D6.7).

        ✈️ Task prepared · more context needed
        Still open: calendar availability

        3 flights · BRU → LIS · 2026-12-20 · one-way
        1. 07:00-10:00 · direct · 120.00 EUR · Synthetic Air

        Seen 2026-10-26 07:31 · availability not confirmed
        Book at flights-a.fixture.invalid (demo site). Nothing is booked.

        /why obl_f3fd54ae96c245eb955fd0cbf33c2c52

    `notes` are code-written sentences from the caller (why a flight search was or was not made,
    where the options were read); the model's text is never among them. `flights` is the typed
    option block of `pa.workflows.research.option_lines`. The first line is code only (kind and
    status) and the last is the `/why` command with the ID, once; the Telegram minimal mode sends
    those two."""
    result = publication.result
    status = label(_STATUS_LABEL.get(result.status, "status_finished"), language)
    builder = StyledBuilder().add(f"{kind_glyph(obligation.kind.value)} ")
    builder.add(f"{label('task_prepared', language)} \u00b7 {status}", Mark.STRONG)
    open_questions = render_unknown(result.unknown, date_known=date_known, language=language)
    if open_questions:
        builder.add(f"\n{open_questions}")
    block = flights is not None and bool(flights.text)
    if flights is not None and block:
        builder.add("\n\n").append(flights)
    elif result.offers:
        count = len(result.offers)
        noun = label("option" if count == 1 else "options", language)
        builder.add(f"\n\n{count} {noun}")
    tail = list(notes)
    if approvals_asked:
        noun = label("change_waits" if approvals_asked == 1 else "changes_wait", language)
        tail.append(f"{approvals_asked} {noun}.")
    if FLAGGED_SOURCES_CONSTRAINT in result.constraints:
        # Fixed text, no source content: the flags are advisory, the owner decides.
        tail.append(FLAGGED_NOTICE)
    if tail:
        builder.add("\n" if block else "\n\n")
        builder.add("\n".join(tail))
    if phone_link:  # above `/why`, which stays the last line
        builder.add(f"\n\n{label('on_your_phone', language)}: {phone_link}")
    builder.add("\n\n").add(f"/why {task_handle(obligation.obligation_id)}", Mark.CODE)
    return builder.build()
