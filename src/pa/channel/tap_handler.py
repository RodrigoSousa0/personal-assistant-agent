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
| confirm | `consume_confirmation`, then the outbox dispatch, then the code-written line    |
| cancel  | `decline_confirmation` of the confirmation the notice carries                   |

A tap whose token matches no delivered, live notice of this owner and chat, a notice that has
expired, a token already used, or a notice that is not the message that was tapped changes
nothing and is answered with the fixed `TapAnswer.NO`. An unexpected state of the task (already
done, changed meanwhile) is the same. The transport answers the callback once and removes the
keyboard from the tapped message (a `why` tap keeps the other buttons).

Nothing here talks to Telegram: the handler returns a `TapOutcome`. Replies the owner should read
(the evidence, the result line of a confirmed effect) go out through the ordinary notice path,
`deliver_owner_answer`: proposed, dispatched by the outbox, receipted.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from pa.actions.adapters import EffectAdapter, OwnerChannelAdapter
from pa.actions.approvals import ApprovalService
from pa.actions.notice_buttons import ButtonKind, NoticeButton, buttons_of
from pa.actions.proposals import ActionService, StoredAction
from pa.channel.button_tap import ButtonTap, TapAnswer, TapOutcome
from pa.channel.commands import NOT_FOUND_TEXT, OwnerCommandHandler
from pa.channel.confirmations import dispatch_confirmed
from pa.channel.inbound import ANSWER_TEMPLATE, REPLY_TEMPLATE, deliver_owner_answer
from pa.channel.owner_router import (
    ObligationDecision,
    ObligationDecisionKind,
    OwnerChannelConfig,
)
from pa.core.clock import OWNER_TIMEZONE, Clock
from pa.core.models import (
    CapabilityId,
    DispatchOutcome,
    ObligationState,
    OwnerCommand,
    OwnerCommandKind,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.obligations.reminders import next_digest_time, snooze_reminder
from pa.obligations.service import ObligationService

# "Later" moves a reminder to the next morning digest hour (the time a due-day reminder already
# follows), but never sooner than this from now: a tap at 07:30 is not told again at 08:00.
LATER_LEAD = timedelta(hours=1)
_ZONE = ZoneInfo(OWNER_TIMEZONE)


def later_time(now: datetime) -> datetime:
    """When a `later` tap asks to be reminded: the next digest hour at least `LATER_LEAD` ahead."""
    return next_digest_time(now + LATER_LEAD, _ZONE)


def _digest(token_id: str) -> str:
    return hashlib.sha256(token_id.encode("utf-8")).hexdigest()[:32]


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
        self._actions = ActionService(store)
        self._approvals = ApprovalService(store)

    # --- resolving ---------------------------------------------------------------------------

    def handle(self, tap: ButtonTap) -> TapOutcome:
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
            if found is None:
                return TapOutcome(TapAnswer.NO)
            notice, button = found
            payload = notice.payload
            if payload is None or not self._is_the_tapped_message(notice, tap):
                return TapOutcome(TapAnswer.NO)
            return self._run(tap, notice, button, buttons_of(payload), now)
        except PaError:
            return TapOutcome(TapAnswer.NO)

    def _is_the_tapped_message(self, notice: StoredAction, tap: ButtonTap) -> bool:
        """The token must sit on the message that was tapped. A notice whose send outcome is
        unknown has no recorded message, so it is accepted on the token alone."""
        sent = self._actions.find_by_sent_message(
            self._ctx, str(tap.connection_id), tap.chat_id, tap.provider_message_id
        )
        if sent is None:
            return notice.state.value == "unknown"
        return sent.action_id == notice.action_id

    def _run(
        self,
        tap: ButtonTap,
        notice: StoredAction,
        button: NoticeButton,
        shown: tuple[NoticeButton, ...],
        now: datetime,
    ) -> TapOutcome:
        match button.kind:
            case ButtonKind.DONE:
                return self._done(tap, notice, now)
            case ButtonKind.LATER:
                return self._later(tap, notice, now)
            case ButtonKind.WHY:
                return self._why(tap, notice, shown, now)
            case ButtonKind.CONFIRM:
                return self._confirm(tap, now)
            case ButtonKind.CANCEL:
                return self._cancel(shown, now)

    # --- the five buttons --------------------------------------------------------------------

    def _done(self, tap: ButtonTap, notice: StoredAction, now: datetime) -> TapOutcome:
        task = notice.task_ref
        if task is None:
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
        text = self._handler.handle(self._ctx, command, now).reply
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
        )
        # None: a second tap on the same notice, or nothing could be sent now. Nothing changed.
        return TapOutcome(self._sent_answer(sent), keep)

    def _confirm(self, tap: ButtonTap, now: datetime) -> TapOutcome:
        effects = self._effects
        if effects is None:
            return TapOutcome(TapAnswer.NO)  # no calendar writer here: nothing is consumed
        receipt = self._approvals.consume_confirmation(self._ctx, tap.token_id, now)
        outcome, line = dispatch_confirmed(
            self._ctx, self._store, receipt.action_id, effects, self._clock.now()
        )
        self._tell(tap, line)
        return TapOutcome(self._sent_answer(outcome))

    def _cancel(self, shown: tuple[NoticeButton, ...], now: datetime) -> TapOutcome:
        confirm = next((b for b in shown if b.kind is ButtonKind.CONFIRM), None)
        if confirm is None:
            return TapOutcome(TapAnswer.NO)
        self._approvals.decline_confirmation(self._ctx, confirm.token_id, now)
        return TapOutcome(TapAnswer.OK)

    # --- telling the owner -------------------------------------------------------------------

    def _tell(self, tap: ButtonTap, line: str) -> None:
        """The code-written result line, as a notice of its own (redacted once settled: it holds
        the owner's event title). Best effort: the effect is already recorded either way."""
        deliver_owner_answer(
            self._ctx,
            self._store,
            self._adapter,
            self._clock,
            provider_message_id=f"confirm:{tap.token_id}",
            text=line,
            template=ANSWER_TEMPLATE,
        )

    @staticmethod
    def _sent_answer(outcome: DispatchOutcome | None) -> TapAnswer:
        if outcome is DispatchOutcome.CONFIRMED:
            return TapAnswer.OK
        if outcome is DispatchOutcome.UNKNOWN:
            return TapAnswer.UNKNOWN
        return TapAnswer.NO
