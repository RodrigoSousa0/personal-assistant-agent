"""Asking the owner to confirm one change, on whichever surface they are using (D4.17a, AD-30).

The chat agent (D4.17b) never confirms anything and never sees a token. When a calendar write
needs the owner (a turn that read third-party text, or a delete of an event with guests) the
gateway stores it `awaiting_approval` in the `confirm_token` mode. The chat path then hands this
module a `ConfirmationRequest`, and the transport shows it:

- **Telegram** (`TelegramConfirmations`): one notice with a confirm and a cancel button. The
  confirm button's `callback_data` is the issued one-use token; the cancel button's is an opaque
  per-notice token. The tap is handled by `pa.channel.tap_handler`, which consumes or declines the
  confirmation and, on confirm, dispatches and tells the owner the result.
- **CLI** (`CliConfirmations`): a `y/N` prompt in the terminal. Without a terminal (`john ask`
  from a script, a pipe) nothing is asked: the result is `Not done: needs confirmation` and the
  `john` command to run, and the change stays unconfirmed until it expires.

`ConfirmationRequest` carries the action ID and the code-rendered preview only, so the same turn
gives an equal request on every transport and only the rendering differs. A `ConfirmationResult`
carries the line the reply ends with, written by code in the language-neutral style of
`pa.channel.result_lines`.

The tokens are made here and in `pa.actions.approvals`, shown to the owner and nowhere else: they
are not in the request, the result or any log line, so no model message can contain one.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from pa.actions.adapters import EffectAdapter, OwnerChannelAdapter, send_hold
from pa.actions.approvals import ApprovalService
from pa.actions.notice_buttons import ButtonKind, NoticeButton, new_button_token, with_buttons
from pa.actions.outbox import Outbox
from pa.actions.proposals import ActionService, ProposedAction
from pa.channel.notifications import notify_owner_payload
from pa.channel.result_lines import (
    NEEDS_CONFIRMATION_REASON,
    effect_line,
    not_done,
    refusal_line,
)
from pa.core.clock import Clock
from pa.core.ids import ActionId, ConnectionId
from pa.core.models import (
    ActionPayload,
    ActionState,
    CapabilityId,
    DispatchOutcome,
    TrustedContext,
    logical_effect_key,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.ops.install import owner_command

CONFIRMATION_TEMPLATE = "confirmation_request"
DECLINED_REASON = "declined"


@dataclass(frozen=True, slots=True)
class ConfirmationRequest:
    """One change waiting for the owner's yes or no: the stored action and the preview that code
    rendered from its payload (for example `Delete: Dentist · 2026-11-07 15:00 (Europe/Brussels)`).
    Nothing the model wrote is in it."""

    action_id: str
    preview: str


def confirmation_request(proposed: ProposedAction) -> ConfirmationRequest:
    """The request for an action the gateway stored as waiting for a confirmation."""
    if proposed.state is not ActionState.AWAITING_APPROVAL:
        raise PaError(ErrorCategory.INVALID_INPUT, "the action is not waiting for the owner")
    return ConfirmationRequest(str(proposed.proposal.action_id), proposed.proposal.preview)


class ConfirmationStatus(StrEnum):
    ASKED = "asked"  # shown; the answer comes later (a tap)
    CONFIRMED = "confirmed"  # the owner said yes and the change is verified
    UNKNOWN = "unknown"  # the owner said yes; the provider's answer is not known, not retried
    DECLINED = "declined"
    NOT_DONE = "not_done"  # nothing was asked or applied (no terminal, a refusal, a failed send)


@dataclass(frozen=True, slots=True)
class ConfirmationResult:
    status: ConfirmationStatus
    line: str  # what the reply ends with, written by code


class ConfirmationPort(Protocol):
    """What the chat path calls to put a `ConfirmationRequest` to the owner (blocking)."""

    def present(self, request: ConfirmationRequest) -> ConfirmationResult: ...


def dispatch_confirmed(
    ctx: TrustedContext,
    store: Store,
    action_id: ActionId,
    effects: Mapping[CapabilityId, EffectAdapter],
    now: datetime,
) -> tuple[DispatchOutcome | None, str]:
    """Send a confirmed (`ready`) action once and say what happened.

    Returns the outcome (None when the gateway refused to send) and the result line. The payload
    is read before the dispatch because a delete redacts it when it settles. An `unknown` outcome
    is never retried; a typed refusal is a `Not done` line with its category."""
    action = ActionService(store).get(ctx, action_id)
    payload: ActionPayload | None = None if action is None else action.payload
    adapter = None if payload is None else effects.get(payload.capability)
    if payload is None or adapter is None:
        return None, refusal_line(ErrorCategory.SOURCE_UNAVAILABLE)
    try:
        result = Outbox(store).dispatch(ctx, action_id, adapter, now)
    except PaError as exc:
        return None, refusal_line(exc.category)
    try:
        return result.outcome, effect_line(payload, result.outcome)
    except PaError:
        return result.outcome, not_done(ErrorCategory.VERIFIER_FAILED.value)


# --- Telegram ----------------------------------------------------------------------------------


class TelegramConfirmations:
    """Shows a request as one notice with confirm and cancel buttons, through the ordinary effects
    path. Asking twice for the same action shows one notice and issues one token: the second call
    finds the stored notice and says it is already asked."""

    def __init__(
        self,
        ctx: TrustedContext,
        store: Store,
        adapter: OwnerChannelAdapter,
        clock: Clock,
    ) -> None:
        self._ctx = ctx
        self._store = store
        self._adapter = adapter
        self._clock = clock
        self._actions = ActionService(store)
        self._approvals = ApprovalService(store)

    def present(self, request: ConfirmationRequest) -> ConfirmationResult:
        now = self._clock.now()
        asked = ConfirmationResult(
            ConfirmationStatus.ASKED, f"Needs confirmation: {request.preview}"
        )
        intent_key = f"confirmation:{request.action_id}"
        try:
            if send_hold(self._adapter) is not None:
                return ConfirmationResult(
                    ConfirmationStatus.NOT_DONE, not_done(ErrorCategory.KNOWN_NOT_SENT.value)
                )
            existing = self._existing(intent_key)
            if existing is not None:
                return asked if existing else self._not_done(ErrorCategory.KNOWN_NOT_SENT)
            token = self._approvals.issue_confirmation(self._ctx, request.action_id, now)
            payload = with_buttons(
                notify_owner_payload(
                    self._ctx.owner_id,
                    target=self._adapter.chat_id,
                    text=request.preview,
                    template=CONFIRMATION_TEMPLATE,
                ),
                (
                    NoticeButton(ButtonKind.CONFIRM, token),
                    NoticeButton(
                        ButtonKind.CANCEL,
                        new_button_token(self._ctx.owner_id, intent_key, ButtonKind.CANCEL),
                    ),
                ),
            )
            proposed = self._actions.propose(
                self._ctx,
                payload,
                intent_key=intent_key,
                now=now,
                target_connection_id=ConnectionId(self._adapter.connection_id),
            )
            if proposed.state is not ActionState.READY:
                return self._not_done(ErrorCategory.AMBIGUOUS)
            sent = Outbox(self._store).dispatch(
                self._ctx, proposed.proposal.action_id, self._adapter, now
            )
        except PaError as exc:
            return self._not_done(exc.category)
        if sent.outcome is DispatchOutcome.KNOWN_NOT_SENT:
            return self._not_done(ErrorCategory.KNOWN_NOT_SENT)
        # `unknown` may have reached the owner: the token stays valid and nothing is sent again.
        return asked

    def _existing(self, intent_key: str) -> bool | None:
        """None if no notice exists for the intent; True if one went out or may have; False if one
        exists that did not (the owner is not asked and nothing new is issued)."""
        probe = notify_owner_payload(
            self._ctx.owner_id,
            target=self._adapter.chat_id,
            text="-",
            template=CONFIRMATION_TEMPLATE,
        )
        key = logical_effect_key(probe, intent_key)
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT state FROM actions WHERE owner_id = ? AND logical_effect_key = ?"
                " AND effect_occurrence = 1",
                (self._ctx.owner_id, key),
            ).fetchall()
        if not rows:
            return None
        sent = {
            ActionState.CONFIRMED.value,
            ActionState.UNKNOWN.value,
            ActionState.DISPATCHING.value,
        }
        return any(row["state"] in sent for row in rows)

    @staticmethod
    def _not_done(category: ErrorCategory) -> ConfirmationResult:
        return ConfirmationResult(ConfirmationStatus.NOT_DONE, refusal_line(category))


# --- the terminal ------------------------------------------------------------------------------


def stdin_is_interactive() -> bool:
    """Can a person answer a prompt here: is there a terminal on both input and output?"""
    return sys.stdin.isatty() and sys.stdout.isatty()


class CliConfirmations:
    """A `y/N` prompt in the terminal. `prompt` shows its argument and returns the typed line
    (`input` in the session); `interactive` says whether a person can answer at all.

    Without a terminal nothing is asked and nothing is confirmed: the result is
    `Not done: needs confirmation` and the `john` command to run, so a script can never confirm a
    change by accident. Only `y` or `yes` confirms; every other answer, an empty line and an
    interrupted prompt decline."""

    def __init__(
        self,
        ctx: TrustedContext,
        store: Store,
        clock: Clock,
        effects: Mapping[CapabilityId, EffectAdapter] | None,
        *,
        prompt: Callable[[str], str],
        interactive: bool,
    ) -> None:
        self._ctx = ctx
        self._store = store
        self._clock = clock
        self._effects = effects
        self._prompt = prompt
        self._interactive = interactive
        self._approvals = ApprovalService(store)

    def present(self, request: ConfirmationRequest) -> ConfirmationResult:
        if not self._interactive:
            return ConfirmationResult(
                ConfirmationStatus.NOT_DONE,
                f"{not_done(NEEDS_CONFIRMATION_REASON)} (run `{owner_command()}` to confirm)",
            )
        if self._effects is None:
            return ConfirmationResult(
                ConfirmationStatus.NOT_DONE, refusal_line(ErrorCategory.SOURCE_UNAVAILABLE)
            )
        now = self._clock.now()
        try:
            token = self._approvals.issue_confirmation(self._ctx, request.action_id, now)
            try:
                answer = self._prompt(f"{request.preview}\nConfirm? [y/N] ")
            except (EOFError, KeyboardInterrupt):
                answer = ""
            if answer.strip().lower() not in {"y", "yes"}:
                self._approvals.decline_confirmation(self._ctx, token, self._clock.now())
                return ConfirmationResult(ConfirmationStatus.DECLINED, not_done(DECLINED_REASON))
            receipt = self._approvals.consume_confirmation(self._ctx, token, self._clock.now())
        except PaError as exc:
            return ConfirmationResult(ConfirmationStatus.NOT_DONE, refusal_line(exc.category))
        outcome, line = dispatch_confirmed(
            self._ctx, self._store, receipt.action_id, self._effects, self._clock.now()
        )
        if outcome is DispatchOutcome.CONFIRMED:
            return ConfirmationResult(ConfirmationStatus.CONFIRMED, line)
        if outcome is DispatchOutcome.UNKNOWN:
            return ConfirmationResult(ConfirmationStatus.UNKNOWN, line)
        return ConfirmationResult(ConfirmationStatus.NOT_DONE, line)
