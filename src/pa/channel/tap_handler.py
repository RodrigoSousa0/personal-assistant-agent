"""What a tap on a notice's button does (D4.17a, AD-30).

The transport has already proved that the tap came from the paired owner, in the paired private
chat (`pa.channel.telegram.map_callback`, before `data` was read). This module decides what the
tap *means*, and it never reads that from the token's text: the token is looked up in the notices
the assistant itself delivered to this chat (`ActionService.find_by_button`), and the button kind
and the task come from the stored notice.

| button  | effect                                                                          |
|---------|---------------------------------------------------------------------------------|
| done    | completes the notice's task (`OwnerCommandHandler.decide`, the `/done` path)    |
| later   | moves the task's reminder to the next digest hour (`LATER_LEAD` ahead at least) |
| why     | sends the same evidence text `/why` shows                                       |
| accept  | keeps an invited task (`OwnerCommandHandler.decide`, the `/accept` path); on a  |
|         | workflow notice, approves the candidate's exact stored payload hash (D5.6c)     |
| dismiss | drops an invited task (the `/dismiss` path); on a workflow notice, retires the  |
|         | candidate                                                                       |
| confirm | `consume_confirmation`, then the outbox dispatch, then the code-written line    |
| cancel  | `decline_confirmation` of the confirmation the notice carries                   |
| page_*  | the `/tools` hub (D11.7a): shows that page, the keyboard stays                  |
| source_yes / source_no | a source disconnect (D11.7b): the token holds the one-use code |
| edit_yes / edit_no     | a task or note change from a tainted chat turn (D4.20): same  |

A tap whose token matches no delivered, live notice of this owner and chat, a notice that has
expired, a token already used, or a notice that is not the message that was tapped changes
nothing and is answered with the fixed `TapAnswer.NO`. So is a task that changed since the notice
was sent (`done` compares the notice's pinned revision), or is already finished.

**The keyboard.** It is removed once a token is spent or the notice is finished. It stays when
nothing was spent: a `why` tap (the other buttons remain), a confirm for which there is no
calendar writer, and a transient refusal such as a task that changed while the tap was being
handled.

**One answer, early for slow work.** A confirm answers the callback first (`TapAnswer.WORKING`,
through `early`) and then dispatches, so a slow calendar never makes the callback time out; the
result goes out afterwards as a message. A confirm tap that is delivered again (the poller re-read
a batch after a locked database) finds that its callback already consumed the token, skips the
consume, and reports the real state of the action: sent, unknown, in progress or refused.

**The confirmation notice is redacted** as soon as its confirmation ends (confirmed, declined,
expired or refused after the token was spent): its preview and its clear token are dropped and a
late tap finds nothing. `ActionService.redact_ended_confirmation_notices` does the same for
notices nobody tapped.

Nothing here talks to Telegram: the handler returns a `TapOutcome`. Replies the owner should read
(the evidence, the result line of a confirmed effect) go out through the ordinary notice path,
`deliver_owner_answer`: proposed, dispatched by the outbox, receipted.
"""

from __future__ import annotations

import contextlib
import hashlib
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from pa.actions.adapters import EffectAdapter, OwnerChannelAdapter
from pa.actions.approvals import ApprovalService
from pa.actions.notice_buttons import ButtonKind, NoticeButton, buttons_of
from pa.actions.proposals import ActionService, StoredAction
from pa.channel.action_workflow_notices import undo_action_workflow
from pa.channel.button_tap import ButtonTap, TapAnswer, TapOutcome
from pa.channel.commands import NOT_FOUND_TEXT, OwnerCommandHandler
from pa.channel.confirmations import ConfirmedDispatch, dispatch_confirmed
from pa.channel.edit_confirm import EDIT_NO_PREFIX, EDIT_YES_PREFIX
from pa.channel.inbound import ANSWER_TEMPLATE, REPLY_TEMPLATE, deliver_owner_answer
from pa.channel.owner_router import (
    ObligationDecision,
    ObligationDecisionKind,
    OwnerChannelConfig,
)
from pa.channel.owner_text import Styled, compose_blocks
from pa.channel.result_lines import task_changed_line
from pa.channel.skill_confirm import SKILL_TOKEN_LENGTH, SkillUndos
from pa.channel.tools_commands import (
    SOURCE_TOKEN_LENGTH,
    TELEGRAM_CHANNEL,
    ToolsService,
)
from pa.channel.workflow_notices import matches, parse_workflow_ref
from pa.channel.workflow_switch import WF_NO_PREFIX, WF_ON_PREFIX
from pa.core.clock import OWNER_TIMEZONE, Clock
from pa.core.models import (
    ActionState,
    CapabilityId,
    DispatchOutcome,
    ObligationState,
    OwnerCommand,
    OwnerCommandKind,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import Store
from pa.obligations.reminders import next_digest_time, snooze_reminder
from pa.obligations.service import ObligationService
from pa.skills.registry import SkillRegistry
from pa.web.confirm import Binding
from pa.workflows.approval import WorkflowApprovals
from pa.workflows.memory import WorkflowMemory
from pa.workflows.model import WorkflowState
from pa.workflows.store import WorkflowStore

# "Later" moves a reminder to the next morning digest hour (the time a due-day reminder already
# follows), but never sooner than this from now: a tap at 07:30 is not told again at 08:00.
LATER_LEAD = timedelta(hours=1)
_ZONE = ZoneInfo(OWNER_TIMEZONE)
# A refusal in one of these categories says "not now", not "never": with nothing spent, the
# buttons stay so the owner can press again.
_TRANSIENT = frozenset(
    {ErrorCategory.STALE_REVISION, ErrorCategory.SOURCE_UNAVAILABLE, ErrorCategory.RATE_LIMITED}
)
_CONSUMED_BY = "tap_consumed"  # receipt key tag: this callback spent its confirmation token
_SEP = "\x1f"
_DECISIONS = {
    ButtonKind.ACCEPT: ObligationDecisionKind.ACCEPT,
    ButtonKind.DISMISS: ObligationDecisionKind.DISMISS,
}


def later_time(now: datetime) -> datetime:
    """When a `later` tap asks to be reminded: the next digest hour at least `LATER_LEAD` ahead."""
    return next_digest_time(now + LATER_LEAD, _ZONE)


def _digest(token_id: str) -> str:
    return hashlib.sha256(token_id.encode("utf-8")).hexdigest()[:32]


def _answer_for(done: ConfirmedDispatch) -> TapAnswer:
    if done.outcome is DispatchOutcome.CONFIRMED:
        return TapAnswer.OK
    if done.outcome is DispatchOutcome.UNKNOWN:
        return TapAnswer.UNKNOWN
    if done.state is ActionState.DISPATCHING:
        return TapAnswer.WORKING
    return TapAnswer.NO


class ButtonTapHandler:
    """Resolves and runs one tap. Built once per channel; safe to call from the poller thread."""

    def __init__(
        self,
        *,
        ctx: TrustedContext,
        store: Store,
        config: OwnerChannelConfig,
        handler: OwnerCommandHandler,
        adapter: OwnerChannelAdapter,
        clock: Clock,
        effects: Mapping[CapabilityId, EffectAdapter] | None = None,
        tools: ToolsService | None = None,
        skills: SkillUndos | None = None,
    ) -> None:
        if ctx.owner_id != config.owner_id:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "the context is for another owner")
        self._ctx = ctx
        self._store = store
        self._config = config
        self._handler = handler
        self._adapter = adapter
        self._clock = clock
        self._effects = effects
        self._tools = tools
        self._skills = skills
        self._actions = ActionService(store)
        self._approvals = ApprovalService(store)

    # --- resolving ---------------------------------------------------------------------------

    def handle(
        self, tap: ButtonTap, early: Callable[[TapAnswer], None] | None = None
    ) -> TapOutcome:
        """Run the tap, or change nothing. Every refusal is the fixed `NO`; a `PaError` never
        escapes, so the owner's callback is always answered."""
        now = self._clock.now()
        config = self._config
        if (
            tap.connection_id != config.control_connection_id
            or tap.chat_id != config.control_chat_id
            or tap.sender_handle != config.owner_handle
        ):
            return TapOutcome(TapAnswer.NO)  # the transport checked; this is the second wall
        try:
            found = self._actions.find_by_button(
                self._ctx, tap.token_id, connection_id=str(tap.connection_id), now=now
            )
        except PaError:
            return TapOutcome(TapAnswer.NO)
        if found is None:
            return TapOutcome(TapAnswer.NO)
        notice, button = found
        payload = notice.payload
        try:
            if payload is None or not self._is_the_tapped_message(notice, tap):
                return TapOutcome(TapAnswer.NO)
            shown = buttons_of(payload)
        except PaError:
            return TapOutcome(TapAnswer.NO)
        try:
            outcome = self._run(tap, notice, button, shown, now, early)
        except PaError as exc:
            outcome = self._refused(exc, button, shown)
        if button.kind in {ButtonKind.CONFIRM, ButtonKind.CANCEL}:
            self._end_confirmation(notice)
        elif button.kind in {
            ButtonKind.SOURCE_YES,
            ButtonKind.SOURCE_NO,
            ButtonKind.SKILL_UNDO,
            ButtonKind.WF_ON,
            ButtonKind.WF_NO,
            ButtonKind.EDIT_YES,
            ButtonKind.EDIT_NO,
        }:
            self._end_source_request(notice)
        return outcome

    def _is_the_tapped_message(self, notice: StoredAction, tap: ButtonTap) -> bool:
        """The token must sit on the message that was tapped. A notice whose send outcome is
        unknown has no recorded message, so it is accepted on the token alone."""
        sent = self._actions.find_by_sent_message(
            self._ctx, str(tap.connection_id), tap.chat_id, tap.provider_message_id
        )
        if sent is None:
            return notice.state is ActionState.UNKNOWN
        return sent.action_id == notice.action_id

    def _refused(
        self, exc: PaError, button: NoticeButton, shown: tuple[NoticeButton, ...]
    ) -> TapOutcome:
        """The tap changed nothing. Keep the buttons only when it was a "not now" and no token
        was spent."""
        if exc.category not in _TRANSIENT:
            return TapOutcome(TapAnswer.NO)
        if button.kind in {ButtonKind.CONFIRM, ButtonKind.CANCEL}:
            confirm = next((b for b in shown if b.kind is ButtonKind.CONFIRM), None)
            known = (
                None
                if confirm is None
                else self._actions.confirmation_of(self._ctx, confirm.token_id)
            )
            if known is None or known[1]:
                return TapOutcome(TapAnswer.NO)
        return TapOutcome(TapAnswer.NO, None)

    def _end_confirmation(self, notice: StoredAction) -> None:
        """Drop the stored preview and token of a confirmation notice whose confirmation ended
        (a no-op while it is still waiting)."""
        try:
            self._actions.redact_confirmation_notice(self._ctx, notice.action_id, self._clock.now())
        except PaError:
            return  # the sweep tries again; the tap itself is already settled

    def _end_source_request(self, notice: StoredAction) -> None:
        """A Yes or No ends the request, so the notice's buttons (they hold its code) go."""
        try:
            self._actions.redact_source_notice(self._ctx, notice.action_id)
        except PaError:
            return  # the sweep tries again

    def _run(
        self,
        tap: ButtonTap,
        notice: StoredAction,
        button: NoticeButton,
        shown: tuple[NoticeButton, ...],
        now: datetime,
        early: Callable[[TapAnswer], None] | None,
    ) -> TapOutcome:
        match button.kind:
            case ButtonKind.DONE:
                return self._done(tap, notice, now)
            case ButtonKind.LATER:
                return self._later(tap, notice, now)
            case ButtonKind.WHY:
                return self._why(tap, notice, shown, now)
            case ButtonKind.ACCEPT | ButtonKind.DISMISS:
                return self._decide(tap, notice, button.kind, now)
            case ButtonKind.CONFIRM:
                return self._confirm(tap, shown, now, early)
            case ButtonKind.CANCEL:
                return self._cancel(shown, now)
            case (
                ButtonKind.PAGE_SOURCES
                | ButtonKind.PAGE_SKILLS
                | ButtonKind.PAGE_SITES
                | ButtonKind.PAGE_WEB
                | ButtonKind.PAGE_MCP
                | ButtonKind.PAGE_SETTINGS
            ):
                return self._page(tap, button)
            case ButtonKind.SOURCE_YES | ButtonKind.SOURCE_NO:
                return self._source_choice(tap, button)
            case ButtonKind.SKILL_UNDO:
                return self._skill_undo(tap, button)
            case ButtonKind.WF_ON | ButtonKind.WF_NO:
                return self._workflow_choice(tap, button)
            case ButtonKind.EDIT_YES | ButtonKind.EDIT_NO:
                return self._edit_choice(tap, button)

    # --- the buttons -------------------------------------------------------------------------

    def _done(self, tap: ButtonTap, notice: StoredAction, now: datetime) -> TapOutcome:
        task = notice.task_ref
        if task is None:
            return TapOutcome(TapAnswer.NO)
        obligation = ObligationService(self._store).get_obligation(self._ctx, task)
        if obligation is None:
            return TapOutcome(TapAnswer.NO)
        pinned = notice.obligation_revision
        if pinned is not None and obligation.revision != pinned:
            # The notice describes an older version of the task: finishing "it" would finish
            # something the owner has not seen. Say so, in code-written words.
            self._tell(tap, task_changed_line(tap.language), kind="stale")
            return TapOutcome(TapAnswer.NO)
        decision = ObligationDecision(
            owner_id=self._ctx.owner_id,
            kind=ObligationDecisionKind.COMPLETE,
            channel=self._ctx.channel,
            # The token names the notice, so a second tap makes the same receipt key.
            provider_message_id=f"button:{tap.token_id}",
            received_at=now,
            obligation_id=task,
        )
        done = self._handler.decide(self._ctx, decision, now)
        return TapOutcome(TapAnswer.OK if done.executed else TapAnswer.NO)

    def _decide(
        self, tap: ButtonTap, notice: StoredAction, kind: ButtonKind, now: datetime
    ) -> TapOutcome:
        """Accept or dismiss an invited task: the same service as `/accept` and `/dismiss`. A
        workflow notice (`task_ref` of the form `wf:...`) is decided by `_decide_workflow`."""
        workflow = parse_workflow_ref(notice.task_ref)
        if workflow is not None:
            return self._decide_workflow(kind, workflow)
        task = notice.task_ref
        if task is None:
            return TapOutcome(TapAnswer.NO)
        if kind is ButtonKind.DISMISS:
            # Dismissing a task that is no longer merely proposed takes back something the owner
            # may have seen change, so the tap carries the same revision pin `_done` checks. A
            # still-proposed task keeps the old behaviour (security M2).
            current = ObligationService(self._store).get_obligation(self._ctx, task)
            pinned = notice.obligation_revision
            if (
                current is not None
                and current.state is not ObligationState.PROPOSED
                and pinned is not None
                and current.revision != pinned
            ):
                self._tell(tap, task_changed_line(tap.language), kind="stale")
                return TapOutcome(TapAnswer.NO)
        decision = ObligationDecision(
            owner_id=self._ctx.owner_id,
            kind=_DECISIONS[kind],
            channel=self._ctx.channel,
            provider_message_id=f"button:{tap.token_id}",
            received_at=now,
            obligation_id=task,
        )
        decided = self._handler.decide(self._ctx, decision, now)
        return TapOutcome(TapAnswer.OK if decided.executed else TapAnswer.NO)

    def _decide_workflow(self, kind: ButtonKind, ref: tuple[str, int, str]) -> TapOutcome:
        """Accept approves exactly the stored payload hash of the candidate the notice named;
        dismiss retires it. Anything else (the candidate changed, was decided already, or does
        not exist) changes nothing. The owner is the tap's transport; no text is read."""
        workflows = WorkflowStore(self._store, self._clock)
        stored = workflows.get(self._ctx, ref[0], ref[1])
        if (
            stored is None
            or stored.state is not WorkflowState.CANDIDATE
            or not matches(stored, ref)
        ):
            return TapOutcome(TapAnswer.NO)
        approvals = WorkflowApprovals(
            workflows, WorkflowMemory(self._store, workflows, self._clock)
        )
        try:
            if kind is ButtonKind.ACCEPT:
                parent = stored.workflow.parent_version
                live = None if parent is None else workflows.get(self._ctx, ref[0], parent)
                if live is None or live.state is not WorkflowState.APPROVED:
                    return TapOutcome(TapAnswer.NO)  # honed from a version that is no longer live
                approvals.approve(self._ctx, ref[0], ref[1], stored.payload_hash)
            else:
                # Only a candidate: a version approved since the notice was read stays approved.
                approvals.retire(self._ctx, ref[0], ref[1], expected_state=WorkflowState.CANDIDATE)
        except PaError as exc:
            if exc.category is ErrorCategory.STALE_REVISION:
                return TapOutcome(TapAnswer.NO)
            raise
        return TapOutcome(TapAnswer.OK)

    def _later(self, tap: ButtonTap, notice: StoredAction, now: datetime) -> TapOutcome:
        task = notice.task_ref
        if task is None:
            return TapOutcome(TapAnswer.NO)
        obligation = ObligationService(self._store).get_obligation(self._ctx, task)
        if obligation is None or obligation.state is not ObligationState.ACTIVE:
            return TapOutcome(TapAnswer.NO)
        moved = snooze_reminder(
            self._store,
            self._ctx,
            task,
            expected_revision=obligation.revision,
            run_at=later_time(now),
            receipt_key=_digest(tap.token_id),
            now=now,
        )
        return TapOutcome(TapAnswer.OK if moved.applied else TapAnswer.NO)

    def _why(
        self, tap: ButtonTap, notice: StoredAction, shown: tuple[NoticeButton, ...], now: datetime
    ) -> TapOutcome:
        task = notice.task_ref
        if task is None:
            return TapOutcome(TapAnswer.NO)
        command = OwnerCommand(
            owner_id=self._ctx.owner_id,
            kind=OwnerCommandKind.WHY,
            channel=self._ctx.channel,
            provider_message_id=f"button:{tap.token_id}",
            received_at=now,
            argument=task,
        )
        result = self._handler.handle(self._ctx, command, now)
        text = result.reply
        keep = tuple(b for b in shown if b.kind is not ButtonKind.WHY)
        if text == NOT_FOUND_TEXT:
            return TapOutcome(TapAnswer.NO, keep)
        sent = deliver_owner_answer(
            self._ctx,
            self._store,
            self._adapter,
            self._clock,
            provider_message_id=f"why:{tap.token_id}",
            text=text,
            # The template `/why` replies use, so the minimal-reply mode applies to it as well.
            template=REPLY_TEMPLATE,
            format=None if result.styled is None else result.styled.format(),
        )
        # None: a second tap on the same notice, or nothing could be sent now. Nothing changed.
        return TapOutcome(self._sent_answer(sent), keep)

    def _confirm(
        self,
        tap: ButtonTap,
        shown: tuple[NoticeButton, ...],
        now: datetime,
        early: Callable[[TapAnswer], None] | None,
    ) -> TapOutcome:
        effects = self._effects
        if not effects:
            # No calendar writer here: nothing is consumed and the buttons stay.
            return TapOutcome(TapAnswer.NO, None)
        target = self._actions.confirmation_of(self._ctx, tap.token_id)
        if self._consumed_by(tap.callback_id):
            # This very callback spent the token before (the batch was read again): do not
            # consume again, report what became of the action.
            if target is None:
                return TapOutcome(TapAnswer.NO)
            action_id = target[0].action_id
        else:
            if target is not None and not target[1] and target[0].capability not in effects:
                # No writer for this kind of change: nothing is consumed and the buttons stay.
                return TapOutcome(TapAnswer.NO, None)
            receipt = self._approvals.consume_confirmation(self._ctx, tap.token_id, now)
            action_id = receipt.action_id
            self._remember_consumed(tap.callback_id)
        if early is not None:
            early(TapAnswer.WORKING)  # the work below may be slow; the result follows as a message
        done = dispatch_confirmed(
            self._ctx, self._store, action_id, effects, self._clock.now(), tap.language
        )
        if done.outcome is DispatchOutcome.CONFIRMED:
            # A background proposal belongs to a task that closes on the verified receipt, as it
            # does when the typed line approved it. A chat write has no task: nothing to close.
            from pa.ops.prepare import (
                close_obligation_on_tap,  # local: it pulls in the model libraries
            )

            # The change is already made and verified; a task that cannot close now stays open
            # for the owner to see, and the owner must still read what happened.
            with contextlib.suppress(PaError):
                close_obligation_on_tap(self._ctx, self._store, action_id, self._clock.now())
        self._tell(tap, done.line, kind="confirm")
        return TapOutcome(_answer_for(done))

    def _cancel(self, shown: tuple[NoticeButton, ...], now: datetime) -> TapOutcome:
        confirm = next((b for b in shown if b.kind is ButtonKind.CONFIRM), None)
        if confirm is None:
            return TapOutcome(TapAnswer.NO)
        self._approvals.decline_confirmation(self._ctx, confirm.token_id, now)
        return TapOutcome(TapAnswer.OK)

    # --- the Tools area (D11.7a/b) -------------------------------------------------------------

    def _page(self, tap: ButtonTap, button: NoticeButton) -> TapOutcome:
        """Show the page the button names. The keyboard stays, so the owner can open another."""
        tools = self._tools
        if tools is None:
            return TapOutcome(TapAnswer.NO)
        text = tools.page(self._ctx, button.kind.value.removeprefix("page_"), tap.language)
        if not text:
            return TapOutcome(TapAnswer.NO, None)
        sent = deliver_owner_answer(
            self._ctx,
            self._store,
            self._adapter,
            self._clock,
            # The callback names this tap, so a redelivered update never shows the page twice.
            provider_message_id=f"page:{tap.callback_id}",
            text=text,
            template=REPLY_TEMPLATE,
        )
        return TapOutcome(self._sent_answer(sent), None)

    def _source_choice(self, tap: ButtonTap, button: NoticeButton) -> TapOutcome:
        """Yes disconnects, No drops the request. The token is the code of a request held for
        this owner and this chat, so an old, used, foreign or replayed button does nothing; the
        keyboard goes whatever the answer, as the request is over."""
        tools = self._tools
        code = button.token_id[SOURCE_TOKEN_LENGTH:]
        if tools is None:
            return TapOutcome(TapAnswer.NO)
        binding = Binding(self._ctx.owner_id, TELEGRAM_CHANNEL, tap.chat_id)
        if button.kind is ButtonKind.SOURCE_YES:
            reply = tools.confirm(
                self._ctx,
                code,
                binding=binding,
                language=tap.language,
                stale="stale_request",
                tapped=True,
            )
        else:
            reply = tools.decline(binding, code, tap.language)
        self._tell(tap, reply.text, kind=f"source_{tap.callback_id}")
        return TapOutcome(TapAnswer.NO if reply.shape.value == "refused" else TapAnswer.OK)

    def _skill_undo(self, tap: ButtonTap, button: NoticeButton) -> TapOutcome:
        """Undo removes the skill John AI learned. Same rules as a source request: the token is
        the one-use code of an undo held for this owner and this chat, so an old, used, foreign or
        replayed button removes nothing; the keyboard goes either way."""
        skills = self._skills
        if skills is None:
            return TapOutcome(TapAnswer.NO)
        code = button.token_id[SKILL_TOKEN_LENGTH:]
        binding = Binding(self._ctx.owner_id, TELEGRAM_CHANNEL, tap.chat_id)
        answer = skills.undo(
            self._ctx,
            SkillRegistry(self._store, self._clock),
            binding,
            code,
            turn_id=f"undo_{tap.callback_id}"[:128],
            language=tap.language,
            remove_workflow=lambda undo: undo_action_workflow(
                self._ctx, self._store, self._clock, undo, tap.language
            ),
        )
        self._tell(tap, answer.line, kind=f"skill_{tap.callback_id}")
        return TapOutcome(TapAnswer.OK if answer.removed else TapAnswer.NO)

    def _workflow_choice(self, tap: ButtonTap, button: NoticeButton) -> TapOutcome:
        """Switch on or Not now for a tested workflow John AI drafted (AD-33 part 2). The token is
        the one-use code of an offer held for this owner and this chat; the owner's identity is
        the handler's own context, which the transport built, never the button. An old, used,
        foreign or replayed code changes nothing, and the keyboard goes either way."""
        skills = self._skills
        if skills is None:
            return TapOutcome(TapAnswer.NO)
        binding = Binding(self._ctx.owner_id, TELEGRAM_CHANNEL, tap.chat_id)
        if button.kind is ButtonKind.WF_ON:
            code = button.token_id[len(WF_ON_PREFIX) :]
            answer = skills.workflows.switch_on(
                self._ctx, self._store, binding, code, language=tap.language
            )
        else:
            code = button.token_id[len(WF_NO_PREFIX) :]
            answer = skills.workflows.not_now(binding, code, language=tap.language)
        self._tell(tap, answer.line, kind=f"workflow_{tap.callback_id}")
        return TapOutcome(TapAnswer.OK if answer.switched else TapAnswer.NO)

    def _edit_choice(self, tap: ButtonTap, button: NoticeButton) -> TapOutcome:
        """Yes makes the task or note change a tainted chat turn asked for (D4.20); No drops it.
        The token is the one-use code of an edit held for this owner and this chat, bound to the
        exact change, so an old, used, foreign or replayed button changes nothing, and a target
        that changed since the owner was asked is not touched. The keyboard goes either way."""
        skills = self._skills
        if skills is None:
            return TapOutcome(TapAnswer.NO)
        binding = Binding(self._ctx.owner_id, TELEGRAM_CHANNEL, tap.chat_id)
        if button.kind is ButtonKind.EDIT_YES:
            code = button.token_id[len(EDIT_YES_PREFIX) :]
            answer = skills.edits.confirm(
                self._ctx, self._store, self._clock, binding, code, language=tap.language
            )
        else:
            code = button.token_id[len(EDIT_NO_PREFIX) :]
            answer = skills.edits.decline(binding, code, language=tap.language)
        self._tell(tap, answer.line, kind=f"edit_{tap.callback_id}")
        return TapOutcome(TapAnswer.OK if answer.applied else TapAnswer.NO)

    # --- a confirm tap that is delivered twice ------------------------------------------------

    def _consumed_by(self, callback_id: str) -> bool:
        key = _SEP.join((_CONSUMED_BY, callback_id))
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT 1 FROM owner_command_receipts WHERE owner_id = ? AND message_key = ?",
                (self._ctx.owner_id, key),
            ).fetchone()
        return row is not None

    def _remember_consumed(self, callback_id: str) -> None:
        """Note, durably and without any text, that this callback spent its confirmation token,
        so a redelivery of the same callback resumes instead of reporting a reuse."""
        with self._store.writer.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO owner_command_receipts (owner_id, message_key, recorded_at)"
                " VALUES (?, ?, ?)",
                (
                    self._ctx.owner_id,
                    _SEP.join((_CONSUMED_BY, callback_id)),
                    to_text(self._clock.now()),
                ),
            )

    # --- telling the owner -------------------------------------------------------------------

    def _tell(self, tap: ButtonTap, line: str, *, kind: str) -> None:
        """A code-written line, as a notice of its own (redacted once settled: it can hold the
        owner's event title). Best effort: the effect is already recorded either way. The intent
        names the token, so a redelivered tap never sends it twice."""
        deliver_owner_answer(
            self._ctx,
            self._store,
            self._adapter,
            self._clock,
            provider_message_id=f"{kind}:{tap.token_id}",
            text=line,
            template=ANSWER_TEMPLATE,
            # The line sits in the record bar with its title and date drawn, as in a chat reply.
            format=compose_blocks(Styled(""), [line]).format(),
        )

    @staticmethod
    def _sent_answer(outcome: DispatchOutcome | None) -> TapAnswer:
        if outcome is DispatchOutcome.CONFIRMED:
            return TapAnswer.OK
        if outcome is DispatchOutcome.UNKNOWN:
            return TapAnswer.UNKNOWN
        return TapAnswer.NO
