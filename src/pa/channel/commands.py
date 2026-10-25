"""Owner commands that decide actions: `/approve` and `/deny` (plan sections 6 and 9).

The router has already established that the text is a strict command from the configured owner
on the control chat. This module maps an approve or deny command to an `ApprovalDecision` and
the approval service, nothing more. Other command kinds stay "recognised, not executed" here;
`/status`, `/tasks`, `/why`, `/correct`, `/pause` and `/resume` execution is a later slice.
Replies never repeat the nonce or any message text.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from pa.actions.approvals import ApprovalService
from pa.core.models import (
    ApprovalDecision,
    ApprovalDecisionKind,
    ApprovalReceipt,
    OwnerCommand,
    OwnerCommandKind,
    TrustedContext,
)

_DECIDING = frozenset({OwnerCommandKind.APPROVE, OwnerCommandKind.DENY})


@dataclass(frozen=True, slots=True)
class CommandResult:
    executed: bool
    reply: str
    receipt: ApprovalReceipt | None = None


class OwnerCommandHandler:
    def __init__(self, approvals: ApprovalService) -> None:
        self._approvals = approvals

    def handle(self, ctx: TrustedContext, command: OwnerCommand, now: datetime) -> CommandResult:
        """Run an approve or deny command; a refusal raises the approval service's `PaError`."""
        if command.kind not in _DECIDING:
            return CommandResult(executed=False, reply="Command recognised; not available yet.")
        receipt = self._approvals.record(ctx, ApprovalDecision.from_command(command), now)
        if receipt.decision is ApprovalDecisionKind.APPROVE:
            reply = f"Approved {receipt.action_id}; it is ready to send."
        else:
            reply = f"Denied {receipt.action_id}; it will not be proposed again unchanged."
        return CommandResult(executed=True, reply=reply, receipt=receipt)
