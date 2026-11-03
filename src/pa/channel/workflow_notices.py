"""The one notice that tells the owner a saved routine has an updated candidate (D5.6c).

Honing and drift healing only ever store a *candidate* version. This module sends the owner one
`notify_owner` message with Accept and Dismiss buttons, through the ordinary effects path
(`ActionService` proposes, `Outbox` dispatches, the receipt verifier checks) and the same button
mechanics as an invited task. What a tap means is looked up from the stored notice, never read
from the token: the notice's `task_ref` names the workflow, the version and the first 128 bits of
the payload hash it was sent for. `ButtonTapHandler` approves exactly that stored payload (the
same `WorkflowApprovals.approve` the CLI uses, with the stored hash) or retires the candidate, and
refuses if the candidate changed, was already decided, or is not the version the notice named.

The text is written by code from IDs and counts: no page text, no model text.
"""

from __future__ import annotations

from datetime import datetime

from pa.actions.adapters import OwnerChannelAdapter, send_hold
from pa.actions.notice_buttons import ButtonKind, with_buttons
from pa.actions.outbox import Outbox
from pa.actions.proposals import ActionService
from pa.channel.notifications import notice_buttons, notify_owner_payload
from pa.channel.owner_text import Mark, Marker, Styled, label
from pa.channel.result_lines import one_line, start_line
from pa.core.clock import Clock
from pa.core.ids import ConnectionId
from pa.core.models import ActionState, DispatchOutcome, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.workflows.model import (
    ClickStep,
    ExtractListStep,
    FillStep,
    Locator,
    LocatorKind,
    SelectStep,
    WaitForStep,
)
from pa.workflows.store import StoredWorkflow

WORKFLOW_TEMPLATE = "workflow_candidate"
_NAME_CHARS = 40
_PREFIX = "wf"
_HASH_CHARS = 32  # 128 bits of the payload hash: enough to bind the tap to this exact payload
_SEP = ":"


def workflow_ref(stored: StoredWorkflow) -> str:
    """`wf:<workflow id>:<version>:<hash prefix>`, at most 105 characters (a notice's task_ref
    holds 128). The workflow ID is a lowercase identifier without a colon."""
    digest = stored.payload_hash.removeprefix("sha256:")[:_HASH_CHARS]
    return _SEP.join((_PREFIX, stored.workflow.workflow_id, str(stored.workflow.version), digest))


def parse_workflow_ref(ref: str | None) -> tuple[str, int, str] | None:
    """The `(workflow id, version, hash prefix)` of a workflow notice's ref, or None for any
    other task ref. Structure only: no text of the owner or of a page is read."""
    if ref is None:
        return None
    parts = ref.split(_SEP)
    if len(parts) != 4 or parts[0] != _PREFIX or not parts[2].isdigit():
        return None
    return parts[1], int(parts[2]), parts[3]


def matches(stored: StoredWorkflow, ref: tuple[str, int, str]) -> bool:
    return (
        stored.workflow.workflow_id == ref[0]
        and stored.workflow.version == ref[1]
        and stored.payload_hash.removeprefix("sha256:").startswith(ref[2])
    )


def _shown_name(name: str) -> str:
    """The control's name as the owner reads it: the one title sanitiser of the result lines
    (control, format and separator characters become spaces), then capped. It is page text, so
    nothing but this cleaned, short form is shown."""
    return one_line(name)[:_NAME_CHARS]


def _ladder(step: object) -> tuple[Locator, ...]:
    """The step's locator ladder, empty for a step without one. Kept here, not imported from the
    honing module, so the CLI start does not load the model libraries."""
    if isinstance(step, ExtractListStep):
        return step.container_locators
    if isinstance(step, WaitForStep):
        return step.postcondition.locators
    if isinstance(step, FillStep | SelectStep | ClickStep):
        return step.locators
    return ()


def _role_text(step: object) -> str | None:
    role = next((x for x in _ladder(step) if x.kind is LocatorKind.ROLE), None)
    if role is None or role.name is None:
        return None
    return f'{role.value} "{_shown_name(role.name)}"'


def _old_control_text(step: object) -> str | None:
    """The control a step used before it was healed: its role and name when it had them, else its
    first locator (a label or a test id), so the owner sees what is being replaced."""
    shown = _role_text(step)
    if shown is not None:
        return shown
    first = next(iter(_ladder(step)), None)
    if first is None:
        return None
    return f'{first.kind.value} "{_shown_name(first.name or first.value)}"'


def healed_lines(
    stored: StoredWorkflow,
    healed_steps: tuple[int, ...],
    parent: StoredWorkflow | None = None,
) -> list[str]:
    """One line per healed step: its number, the role and the name from the new ladder and, when
    the version it was honed from is known, the control it replaces (review B, L4: the owner
    accepts a change, so the notice shows both sides). Built by code from the stored workflows; a
    step without a role locator is named by its number only."""
    lines: list[str] = []
    for index in healed_steps:
        steps = stored.workflow.steps
        if not 0 <= index < len(steps):
            continue
        new = _role_text(steps[index])
        if new is None:
            lines.append(f"Step {index + 1}")
            continue
        line = f"Step {index + 1}: {new}"
        old_steps = () if parent is None else parent.workflow.steps
        old = _old_control_text(old_steps[index]) if index < len(old_steps) else None
        if old is not None and old != new:
            line += f" ({label('was', None)} {old})"
        lines.append(line)
    return lines


def render_workflow_notice(
    stored: StoredWorkflow,
    origin: str | None,
    healed_steps: tuple[int, ...] = (),
    language: str | None = None,
    parent: StoredWorkflow | None = None,
) -> Styled:
    """The candidate notice in the owner-text design: a waiting marker, the site in bold, then the
    healed steps, then the payload hash in code style. Every word is a code-set label; the page's
    control names pass `one_line` and a cap.

        \U0001f449 Routine update ready: flights-a.fixture.invalid
        Version 2 · healed
        Step 2: textbox "Email"

        Accept to use it or Dismiss to drop it.
        sha256:0123456789abcdef
    """
    w = stored.workflow
    builder = start_line(Marker.WAITING, f"{label('routine_update', language)}:")
    builder.add(" ").add(w.site_key, Mark.STRONG)
    builder.add(f"\n{label('version', language)} {w.version} \u00b7 {origin or 'updated'}")
    for line in healed_lines(stored, healed_steps, parent):
        builder.add(f"\n{line}")
    builder.add(f"\n\n{label('accept_or_dismiss', language)}\n")
    builder.add(stored.payload_hash[:19], Mark.CODE)
    return builder.build()


def deliver_workflow_notice(
    ctx: TrustedContext,
    store: Store,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    stored: StoredWorkflow,
    origin: str | None,
    healed_steps: tuple[int, ...] = (),
    parent: StoredWorkflow | None = None,
) -> DispatchOutcome | None:
    """Send the notice for one candidate, once. The intent key names the workflow, the version
    and the hash prefix, so a repeat call finds the stored notice and sends nothing again; None
    means nothing was sent from here (already delivered, held, or the channel is unavailable).
    Blocking: call it from a worker thread."""
    if store.recovery.is_recovering() or send_hold(adapter) is not None:
        return None
    ref = workflow_ref(stored)
    now: datetime = clock.now()
    intent_key = f"workflow_candidate:{ref}"
    notice = render_workflow_notice(stored, origin, healed_steps, parent=parent)
    payload = with_buttons(
        notify_owner_payload(
            ctx.owner_id,
            target=adapter.chat_id,
            text=notice.text,
            format=notice.format(),
            template=WORKFLOW_TEMPLATE,
        ),
        notice_buttons(ctx.owner_id, intent_key, (ButtonKind.ACCEPT, ButtonKind.DISMISS)),
    )
    actions = ActionService(store)
    try:
        proposed = actions.propose(
            ctx,
            payload,
            intent_key=intent_key,
            now=now,
            target_connection_id=ConnectionId(adapter.connection_id),
            task_ref=ref,
        )
        action_id = proposed.proposal.action_id
        if proposed.state is ActionState.READY:
            return Outbox(store).dispatch(ctx, action_id, adapter, now).outcome
        if proposed.state is ActionState.KNOWN_NOT_SENT:
            return Outbox(store).retry_known_not_sent(ctx, action_id, adapter, now).outcome
    except PaError as exc:
        if exc.category in {
            ErrorCategory.SOURCE_UNAVAILABLE,  # the control connection is not active
            ErrorCategory.KNOWN_NOT_SENT,  # held by recovery: nothing was written
        }:
            return None
        raise
    return None  # confirmed, in flight or unresolved: nothing to send from here
