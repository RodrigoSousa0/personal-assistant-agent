"""Asking the owner to confirm one change, on whichever surface they are using (D4.17a, AD-30).

The chat agent (D4.17b) never confirms anything and never sees a token. When a calendar write
needs the owner (a turn that read third-party text, or a delete of an event with guests) the
gateway stores it `awaiting_approval` in the `confirm_token` mode. The chat path then hands this
module a `ConfirmationRequest`, and the transport shows it:

- **Telegram** (`TelegramConfirmations`): one notice with a confirm and a cancel button. The
  confirm button's `callback_data` is the issued one-use token; the cancel button's is an opaque
  per-notice token. The tap is handled by `pa.channel.tap_handler`, which consumes or declines the
  confirmation and, on confirm, dispatches and tells the owner the result.
- **CLI** (`CliConfirmations`): a `y/N` prompt in the terminal. Without a terminal (a script,
  a pipe) nothing is asked: the result is `Not done: needs confirmation` and the
  `john` command to run, and the change stays unconfirmed until it expires.

**Background proposals (AD-30 12.2).** The same notice serves a proposal John AI made itself
(the preparation's calendar move): an `exact` action is shown with the same Confirm and Cancel
buttons, and its token comes from `ApprovalService.issue_proposal_button`. A tap is then the exact
owner approval, recorded with a receipt that names the button; the typed `/approve` line keeps
working beside it, and whichever comes second changes nothing.

**The preview cannot be chosen by the caller.** `ConfirmationRequest` is the action ID and
nothing else. Each transport reads the stored action, refuses one that is not waiting for the
owner, and shows the preview that was stored with it (rendered by code from the payload the
gateway will send). A request therefore cannot show one change and confirm another.

A `ConfirmationResult` carries the line the reply ends with, written by code in the
language-neutral style of `pa.channel.result_lines`. The tokens are made here and in
`pa.actions.approvals`, shown to the owner and nowhere else: they are not in the request, the
result or any log line, so no model message can contain one.
"""

from __future__ import annotations

import contextlib
import sys
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from pa.actions.adapters import EffectAdapter, OwnerChannelAdapter, send_hold
from pa.actions.approvals import ApprovalService
from pa.actions.calendar_events import parse_create
from pa.actions.notice_buttons import (
    CONFIRMATION_TEMPLATE,
    ButtonKind,
    NoticeButton,
    new_button_token,
    with_buttons,
)
from pa.actions.outbox import Outbox
from pa.actions.proposals import ActionService, ProposedAction, StoredAction
from pa.channel.notifications import notify_owner_payload
from pa.channel.owner_text import GLYPHS, Mark, Marker, RecordLine, Styled, StyledBuilder, label
from pa.channel.previews import render_preview
from pa.channel.result_lines import (
    NEEDS_CONFIRMATION_REASON,
    effect_line,
    in_progress_line,
    needs_confirmation_line,
    not_done,
    one_line,
    refusal_line,
    unknown_line,
)
from pa.channel.transport_language import DEFAULT_LANGUAGE
from pa.core.clock import Clock
from pa.core.ids import ActionId, ConnectionId
from pa.core.models import (
    ActionState,
    ApprovalMode,
    CapabilityId,
    DispatchOutcome,
    TrustedContext,
    logical_effect_key,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.ops.install import owner_command
from pa.ops.logging import log_activity

if TYPE_CHECKING:
    from pa.channel.edit_confirm import HeldEdit

DECLINED_REASON = "declined"

__all__ = [
    "CONFIRMATION_TEMPLATE",
    "CliConfirmations",
    "ConfirmationPort",
    "ConfirmationRequest",
    "ConfirmationResult",
    "ConfirmationStatus",
    "ConfirmedDispatch",
    "TelegramConfirmations",
    "calendar_writers",
    "clean_preview",
    "confirmation_request",
    "dispatch_confirmed",
    "stdin_is_interactive",
    "yes_answers",
]


@dataclass(frozen=True, slots=True)
class ConfirmationRequest:
    """One change waiting for the owner's yes or no: the stored action, by ID.

    There is no preview field on purpose. The preview is read from the stored action when the
    request is shown, so nothing a caller (or a model) passes can be displayed in its place."""

    action_id: str


def confirmation_request(proposed: ProposedAction) -> ConfirmationRequest:
    """The request for an action the gateway stored as waiting for a confirmation."""
    if proposed.state is not ActionState.AWAITING_APPROVAL:
        raise PaError(ErrorCategory.INVALID_INPUT, "the action is not waiting for the owner")
    return ConfirmationRequest(str(proposed.proposal.action_id))


def _refused(category: ErrorCategory, language: str | None = None) -> RecordLine:
    """The owner-facing refusal phrase, with its typed category kept in the activity log: the
    phrase never shows the category, and nothing else records it on this path."""
    log_activity("refused", category.value)
    return refusal_line(category, language)


def clean_preview(text: str) -> str:
    """One printable line: control, format (bidi, zero-width) and line-separator characters can
    hide or rewrite what a terminal shows, so they become a space or vanish."""
    kept: list[str] = []
    for char in text:
        category = unicodedata.category(char)
        if category in {"Cc", "Zl", "Zp"}:
            kept.append(" ")
        elif category[0] != "C":
            kept.append(char)
    return " ".join("".join(kept).split())


def _waiting(
    ctx: TrustedContext, store: Store, request: ConfirmationRequest
) -> tuple[StoredAction, str]:
    """The action behind `request` and its stored preview, cleaned for display. Refuses (typed)
    an unknown or other owner's action and one that is no longer waiting for the owner."""
    action = ActionService(store).get(ctx, ActionId(request.action_id))
    if action is None or action.state is not ActionState.AWAITING_APPROVAL or action.redacted:
        raise PaError(ErrorCategory.INVALID_INPUT, "the action is not waiting for the owner")
    text = action.preview
    if text is None:
        payload = action.payload
        if payload is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "the action has nothing to show")
        text = render_preview(payload)
    shown = clean_preview(text)
    if not shown:
        raise PaError(ErrorCategory.INVALID_INPUT, "the action has nothing to show")
    return action, shown


def _waiting_preview(ctx: TrustedContext, store: Store, request: ConfirmationRequest) -> str:
    return _waiting(ctx, store, request)[1]


def confirmation_notice(action: StoredAction, preview: str, language: str | None = None) -> Styled:
    """The one notice that asks for a tap:

        \U0001f4c5 Add to your calendar?
        Lunch with Ana
        2026-10-30 13:00-14:00

    A calendar create is built from its typed payload (title in bold, the window with its date
    drawn as a date). Any other change shows the stored preview under a short heading, so a move
    or a delete reads the same as before. The buttons are the answer; there is no hint line."""
    event = None
    if (
        action.payload is not None
        and action.payload.capability is CapabilityId.CALENDAR_CREATE_EVENT
    ):
        with contextlib.suppress(PaError):
            event = parse_create(action.payload)
    builder = StyledBuilder()
    if event is None:
        builder.add(f"{GLYPHS[Marker.WAITING][0]} ")
        builder.add(label("needs_your_ok", language), Mark.STRONG).add(f"\n{preview}")
        return builder.build()
    builder.add("\U0001f4c5 ").add(label("add_to_calendar_q", language), Mark.STRONG)
    title = one_line(event.title)
    if title:
        builder.add("\n").add(title, Mark.STRONG)
    builder.add("\n").window(event.start, event.end)
    return builder.build()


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


@dataclass(frozen=True, slots=True)
class ConfirmedDispatch:
    """What became of a confirmed change: the outcome when one is known (None while it is still
    being sent or was refused), the line to tell the owner, and the stored state it was read
    from."""

    outcome: DispatchOutcome | None
    line: str
    state: ActionState | None = None


def _settled(
    stored: StoredAction | None,
    payload_line: Callable[[DispatchOutcome], str],
    fallback: ErrorCategory,
    language: str | None = None,
) -> ConfirmedDispatch:
    """The real state of an action another pass may have moved: what the owner is told is read
    from the store, not guessed from the refusal that the claim returned."""
    state = None if stored is None else stored.state
    if state is ActionState.CONFIRMED:
        return ConfirmedDispatch(
            DispatchOutcome.CONFIRMED, payload_line(DispatchOutcome.CONFIRMED), state
        )
    if state is ActionState.UNKNOWN:
        return ConfirmedDispatch(DispatchOutcome.UNKNOWN, unknown_line(language), state)
    if state is ActionState.DISPATCHING:
        return ConfirmedDispatch(None, in_progress_line(language), state)
    if state is ActionState.KNOWN_NOT_SENT:
        return ConfirmedDispatch(
            DispatchOutcome.KNOWN_NOT_SENT, payload_line(DispatchOutcome.KNOWN_NOT_SENT), state
        )
    return ConfirmedDispatch(None, _refused(fallback, language), state)


def dispatch_confirmed(
    ctx: TrustedContext,
    store: Store,
    action_id: ActionId,
    effects: Mapping[CapabilityId, EffectAdapter],
    now: datetime,
    language: str | None = None,
) -> ConfirmedDispatch:
    """Send a confirmed (`ready`) action once and say what really happened.

    Another pass may already have sent it: the supervisor's `dispatch_approved` claims every
    `ready` action, and a redelivered tap runs this twice. So the stored state decides what is
    told. `ready` is claimed and sent; `confirmed`, `unknown` and `dispatching` are reported as
    they are (never sent again, and `unknown` is never retried); and when the claim itself is
    refused, the action is read again and reported by its state, not as a failure. A state with
    no result (denied, expired, cancelled) is a `Not done` line with the refusal's category.
    The payload is read before the dispatch because a delete redacts it when it settles."""
    actions = ActionService(store)
    stored = actions.get(ctx, action_id)
    payload = None if stored is None else stored.payload
    adapter = None if payload is None else effects.get(payload.capability)
    if stored is None or payload is None or adapter is None:
        return ConfirmedDispatch(None, _refused(ErrorCategory.SOURCE_UNAVAILABLE, language))

    def line_for(outcome: DispatchOutcome) -> str:
        try:
            return effect_line(payload, outcome, language)
        except PaError:
            return not_done(ErrorCategory.VERIFIER_FAILED.value, language)

    if stored.state is not ActionState.READY:
        return _settled(stored, line_for, ErrorCategory.PERMISSION_DENIED, language)
    try:
        result = Outbox(store).dispatch(ctx, action_id, adapter, now)
    except PaError as exc:
        return _settled(actions.get(ctx, action_id), line_for, exc.category, language)
    return ConfirmedDispatch(result.outcome, line_for(result.outcome), ActionState(result.outcome))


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
        intent_key = f"confirmation:{request.action_id}"
        try:
            action, preview = _waiting(self._ctx, self._store, request)
            asked = ConfirmationResult(ConfirmationStatus.ASKED, needs_confirmation_line(preview))
            if send_hold(self._adapter) is not None:
                return self._not_done(ErrorCategory.KNOWN_NOT_SENT)
            existing = self._existing(intent_key)
            if existing is not None:
                return asked if existing else self._not_done(ErrorCategory.KNOWN_NOT_SENT)
            token = self._token_for(action, now)
            notice = confirmation_notice(action, preview)
            payload = with_buttons(
                notify_owner_payload(
                    self._ctx.owner_id,
                    target=self._adapter.chat_id,
                    text=notice.text,
                    template=CONFIRMATION_TEMPLATE,
                    format=notice.format(),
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

    def _token_for(self, action: StoredAction, now: datetime) -> str:
        """The one-use token for the Confirm button: the owner-chat write's confirmation, or the
        button of a background (`exact`) proposal. The action's stored mode picks the entry point,
        and each refuses the other mode."""
        if action.approval_mode is ApprovalMode.EXACT:
            return self._approvals.issue_proposal_button(self._ctx, action.action_id, now)
        return self._approvals.issue_confirmation(self._ctx, action.action_id, now)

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
        return ConfirmationResult(ConfirmationStatus.NOT_DONE, _refused(category))


# --- the terminal ------------------------------------------------------------------------------


def calendar_writers(calendar: EffectAdapter | None) -> dict[CapabilityId, EffectAdapter]:
    """The effect adapters a confirmed calendar change is sent through: one adapter for the three
    calendar capabilities, or none (fixture mode never writes a real calendar)."""
    if calendar is None:
        return {}
    return {
        CapabilityId.CALENDAR_MOVE_EVENT: calendar,
        CapabilityId.CALENDAR_CREATE_EVENT: calendar,
        CapabilityId.CALENDAR_DELETE_EVENT: calendar,
    }


def stdin_is_interactive() -> bool:
    """Can a person answer a prompt here: is there a terminal on both input and output?"""
    return sys.stdin.isatty() and sys.stdout.isatty()


# What counts as a yes at the terminal prompt, per transport language: the letter the prompt
# shows first, then the words. This is the answer to a closed y/N question, not a reading of what
# the owner wrote: anything else, an empty line and an interrupted prompt decline. Any language
# not listed here uses English.
_YES_ANSWERS: dict[str, tuple[str, ...]] = {
    "en": ("y", "yes"),
    "pt": ("s", "sim"),
    "fr": ("o", "oui"),
    "de": ("j", "ja"),
    "es": ("s", "si", "sí"),
    "nl": ("j", "ja"),
}


def yes_answers(language: str) -> tuple[str, ...]:
    """The accepted yes answers for a transport language (English for any other)."""
    return _YES_ANSWERS.get(language, _YES_ANSWERS[DEFAULT_LANGUAGE])


class CliConfirmations:
    """A `y/N` prompt in the terminal. `prompt` shows its argument and returns the typed line
    (`input` in the session); `interactive` says whether a person can answer at all; `language`
    is the transport language (`pa.channel.transport_language.cli_language`), which picks the
    letter and words that mean yes.

    Without a terminal nothing is asked and nothing is confirmed: the result is
    `Not done: needs confirmation` and the `john` command to run, so a script can never confirm a
    change by accident. Only the language's yes answers confirm; every other answer, an empty
    line and an interrupted prompt decline. The preview shown is the stored action's, cleaned."""

    def __init__(
        self,
        ctx: TrustedContext,
        store: Store,
        clock: Clock,
        effects: Mapping[CapabilityId, EffectAdapter] | None,
        *,
        prompt: Callable[[str], str],
        interactive: bool,
        language: str = DEFAULT_LANGUAGE,
    ) -> None:
        self._ctx = ctx
        self._store = store
        self._clock = clock
        self._effects = effects
        self._prompt = prompt
        self._interactive = interactive
        self._yes = yes_answers(language)
        self._language = language
        self._approvals = ApprovalService(store)

    def present_edit(self, edit: HeldEdit) -> ConfirmationResult:
        """The same y/N for a task or note change of a tainted turn (D4.20): the owner's answer
        at their own terminal confirms it, and the target is read again before it changes."""
        from pa.channel.edit_confirm import prompt_edit  # local: it builds on this module

        return prompt_edit(
            self._ctx,
            self._store,
            self._clock,
            edit,
            prompt=self._prompt,
            interactive=self._interactive,
            language=self._language,
        )

    def present(self, request: ConfirmationRequest) -> ConfirmationResult:
        if not self._interactive:
            return ConfirmationResult(
                ConfirmationStatus.NOT_DONE,
                f"{not_done(NEEDS_CONFIRMATION_REASON)} (run `{owner_command()}` to confirm)",
            )
        if not self._effects:
            return ConfirmationResult(
                ConfirmationStatus.NOT_DONE, _refused(ErrorCategory.SOURCE_UNAVAILABLE)
            )
        now = self._clock.now()
        try:
            preview = _waiting_preview(self._ctx, self._store, request)
            target = ActionService(self._store).get(self._ctx, ActionId(request.action_id))
            payload = None if target is None else target.payload
            if payload is None or self._effects.get(payload.capability) is None:
                # No writer for this kind of change: nothing is asked or issued.
                return ConfirmationResult(
                    ConfirmationStatus.NOT_DONE, _refused(ErrorCategory.SOURCE_UNAVAILABLE)
                )
            token = self._approvals.issue_confirmation(self._ctx, request.action_id, now)
            try:
                answer = self._prompt(f"{preview}\nConfirm? [{self._yes[0]}/N] ")
            except (EOFError, KeyboardInterrupt):
                answer = ""
            if answer.strip().casefold() not in self._yes:
                self._approvals.decline_confirmation(self._ctx, token, self._clock.now())
                return ConfirmationResult(ConfirmationStatus.DECLINED, not_done(DECLINED_REASON))
            receipt = self._approvals.consume_confirmation(self._ctx, token, self._clock.now())
        except PaError as exc:
            return ConfirmationResult(ConfirmationStatus.NOT_DONE, _refused(exc.category))
        done = dispatch_confirmed(
            self._ctx, self._store, receipt.action_id, self._effects, self._clock.now()
        )
        if done.outcome is DispatchOutcome.CONFIRMED:
            return ConfirmationResult(ConfirmationStatus.CONFIRMED, done.line)
        if done.outcome is DispatchOutcome.UNKNOWN:
            return ConfirmationResult(ConfirmationStatus.UNKNOWN, done.line)
        return ConfirmationResult(ConfirmationStatus.NOT_DONE, done.line)
