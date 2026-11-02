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

from pa.core.models import Obligation, SpecialistPublication
from pa.memory.flags import FLAGGED_SOURCES_CONSTRAINT

PREPARED_TEMPLATE = "prepared"
APPROVAL_TEMPLATE = "approval_request"
FLAGGED_NOTICE = "The source looks like it contains instructions; check it before acting."

_STATUS_TEXT = {
    "proposed": "a next step is ready to review",
    "needs_context": "a first outline is ready, more context is needed",
    "blocked": "preparation is blocked and needs your input",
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


def render_unknown(unknown: Sequence[str], *, date_known: bool = False) -> str:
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
        return f"{other} open question(s)."
    more = f" (+{other} more)" if other else ""
    return "Still open: " + ", ".join(labels) + more + "."


def render_prepared_notice(
    obligation: Obligation,
    publication: SpecialistPublication,
    *,
    approvals_asked: int = 0,
    notes: Sequence[str] = (),
    date_known: bool = False,
) -> str:
    """`notes` are code-written sentences from the caller (why a flight search was or was not
    made, where the options were read); the model's text is never among them."""
    result = publication.result
    oid = obligation.obligation_id
    # The first line is the code-only sentence (kind, ID, status); the minimal-reply mode of the
    # Telegram channel sends it alone. Everything after it (what is open, the options, where to
    # book) follows on the next lines.
    head = (
        f"Prepared {obligation.kind.value} task {oid}: "
        f"{_STATUS_TEXT.get(result.status, 'preparation finished')}."
    )
    parts: list[str] = []
    open_questions = render_unknown(result.unknown, date_known=date_known)
    if open_questions:
        parts.append(open_questions)
    if result.offers:
        parts.append(f"{len(result.offers)} option(s) found; nothing is booked.")
    parts.extend(notes)
    if approvals_asked:
        parts.append(f"{approvals_asked} change(s) wait for your approval.")
    if FLAGGED_SOURCES_CONSTRAINT in result.constraints:
        # Fixed text, no source content: the flags are advisory, the owner decides.
        parts.append(FLAGGED_NOTICE)
    parts.append(f"/why {oid} shows the evidence.")
    return head + "\n" + " ".join(parts)
