"""The notice of a learned action workflow, and the Undo that removes one (AD-35 3.3, 11.1).

The text is written by code from stored fields; the model's name and use-when line are shown as
code spans. A `reads` workflow is already on, so the notice carries an Undo button (a `skill_undo`
tap). A `changes` workflow is not on and a button never switches it on: the notice says it needs
the owner's confirmation in the app, where the typed code is spent.
"""

from __future__ import annotations

import hashlib

from pa.action_workflows.held import ActionWorkflowUndo
from pa.action_workflows.lifecycle import StoreLifecycle
from pa.action_workflows.memory import AwfIndex
from pa.action_workflows.store import SqliteActionWorkflowStore, WorkflowSignal
from pa.actions.adapters import OwnerChannelAdapter, send_hold
from pa.actions.notice_buttons import (
    CONFIRMATION_TEMPLATE,
    ButtonKind,
    NoticeButton,
    with_buttons,
)
from pa.actions.outbox import Outbox
from pa.actions.proposals import ActionService
from pa.channel.confirmations import clean_preview
from pa.channel.notifications import notify_owner_payload
from pa.channel.owner_text import Mark, Styled, StyledBuilder, label
from pa.channel.result_lines import object_line
from pa.channel.skill_confirm import SKILL_UNDO_PREFIX
from pa.core.action_workflows import (
    ActionWorkflowState,
    EffectClass,
    HistoryActor,
    SignalKind,
    StoredActionWorkflow,
)
from pa.core.clock import Clock
from pa.core.ids import ConnectionId
from pa.core.models import ActionState, DispatchOutcome, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store

GEAR_GLYPH = "⚙️"
MAX_STEP_LINES = 8


def compose_learned(
    stored: StoredActionWorkflow, language: str | None = None, *, terminal: bool = False
) -> Styled:
    """`⚙️ I learned a workflow: <name> v<N> (reads|changes) — <use when>`, its steps, and what
    the owner can do now. `terminal` names the command, because no Undo can be held there."""
    wf = stored.workflow
    builder = StyledBuilder()
    builder.add(f"{GEAR_GLYPH} ")
    builder.add(label("awf_learned", language), Mark.STRONG)
    # The name and the use-when line are the model's words: code spans, so Telegram links no URL,
    # mention or command in them.
    builder.add(": ")
    builder.add(clean_preview(wf.name), Mark.CODE)
    builder.add(f" v{wf.version} ({wf.effect_class.value}) — ")
    builder.add(clean_preview(wf.use_when), Mark.CODE)
    for step in wf.steps[:MAX_STEP_LINES]:
        what = step.tool.value if step.tool else step.use.value if step.use else step.kind.value
        builder.add(f"\n{step.index} {step.kind.value} {what}")
    if wf.effect_class is EffectClass.CHANGES:
        builder.add(f"\n{label('awf_needs_code', language)}")
    elif terminal:
        builder.add(f"\n/workflows off {clean_preview(wf.name)}")
    return builder.build()


class TelegramAwfNotices:
    """Shows the learned notice through the effects path, as `TelegramSkillNotices` does."""

    def __init__(
        self, ctx: TrustedContext, store: Store, adapter: OwnerChannelAdapter, clock: Clock
    ) -> None:
        self._ctx = ctx
        self._store = store
        self._adapter = adapter
        self._clock = clock
        self._actions = ActionService(store)

    @property
    def chat_id(self) -> str:
        return self._adapter.chat_id

    def present(
        self, code: str | None, stored: StoredActionWorkflow, language: str | None = None
    ) -> ErrorCategory | None:
        """None when it was sent (or was already shown); else the category that stopped it. The
        workflow is stored either way. `code` is the Undo's, or None when no button is shown."""
        if send_hold(self._adapter) is not None:
            return ErrorCategory.KNOWN_NOT_SENT
        notice = compose_learned(stored, language)
        intent = f"awf_learned:{stored.workflow_id}:{stored.version}:{stored.payload_hash}"
        payload = notify_owner_payload(
            self._ctx.owner_id,
            target=self._adapter.chat_id,
            text=notice.text,
            template=CONFIRMATION_TEMPLATE,
            format=notice.format(),
        )
        if code is not None:
            payload = with_buttons(
                payload, (NoticeButton(ButtonKind.SKILL_UNDO, SKILL_UNDO_PREFIX + code),)
            )
        now = self._clock.now()
        try:
            proposed = self._actions.propose(
                self._ctx,
                payload,
                intent_key="awf_learned:" + hashlib.sha256(intent.encode()).hexdigest()[:24],
                now=now,
                target_connection_id=ConnectionId(self._adapter.connection_id),
            )
            if proposed.state is not ActionState.READY:
                return None
            sent = Outbox(self._store).dispatch(
                self._ctx, proposed.proposal.action_id, self._adapter, now
            )
        except PaError as exc:
            return exc.category
        if sent.outcome is DispatchOutcome.KNOWN_NOT_SENT:
            return ErrorCategory.KNOWN_NOT_SENT
        return None


def undo_action_workflow(
    ctx: TrustedContext,
    store: Store,
    clock: Clock,
    undo: ActionWorkflowUndo,
    language: str | None = None,
) -> str:
    """Remove the workflow an Undo was offered for, only while it is still exactly that version
    and text (a newer version or an altered one is `stale_revision`), keep its history and note
    that the owner undid it. A removed or erased workflow is refused the same way."""
    workflows = SqliteActionWorkflowStore(store, clock)
    current = workflows.get(ctx, undo.workflow_id)
    if current is None:
        raise PaError(ErrorCategory.INVALID_INPUT, "no workflow has that ID")
    if current.version != undo.version or current.payload_hash != undo.content_hash:
        raise PaError(ErrorCategory.STALE_REVISION, "the workflow changed since it was learned")
    if current.state is not ActionWorkflowState.ACTIVE:
        raise PaError(ErrorCategory.STALE_REVISION, "the workflow is no longer on")
    StoreLifecycle(workflows, AwfIndex(store, workflows, clock)).remove(
        ctx, undo.workflow_id, undo.version, HistoryActor.OWNER
    )
    workflows.record_signal(
        ctx,
        WorkflowSignal(
            workflow_id=undo.workflow_id,
            version=undo.version,
            kind=SignalKind.OWNER_UNDID,
            at=clock.now(),
        ),
    )
    return str(object_line("awf_removed", f"{current.workflow.name} v{current.version}", language))
