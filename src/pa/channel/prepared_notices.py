"""The owner's one content-minimal notice that a next step was prepared (D6.7).

Built from the typed publication only: the obligation's ID and kind, the specialist's code-set
status and counts. The model's `next_step` prose and the obligation's title come from source
text, so neither is ever in the notice; `/why <id>` shows the evidence on demand. The notice goes
through the ordinary effects path (`ActionService` proposes it, `Outbox` dispatches it), like the
new-task notice, and its intent key names the obligation revision, so a restart or a second tick
sends nothing new.
"""

from __future__ import annotations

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


def render_prepared_notice(
    obligation: Obligation, publication: SpecialistPublication, *, approvals_asked: int = 0
) -> str:
    result = publication.result
    oid = obligation.obligation_id
    parts = [
        f"Prepared {obligation.kind.value} task {oid}: "
        f"{_STATUS_TEXT.get(result.status, 'preparation finished')}."
    ]
    if result.unknown:
        parts.append(f"{len(result.unknown)} open question(s).")
    if result.offers:
        parts.append(f"{len(result.offers)} option(s) found; nothing is booked.")
    if approvals_asked:
        parts.append(f"{approvals_asked} change(s) wait for your approval.")
    if FLAGGED_SOURCES_CONSTRAINT in result.constraints:
        # Fixed text, no source content: the flags are advisory, the owner decides.
        parts.append(FLAGGED_NOTICE)
    parts.append(f"/why {oid} shows the evidence.")
    return " ".join(parts)
