"""Asking the owner to save a chat skill, on whichever surface they are using (AD-30, 8 Nov).

The chat agent's `skill write` holds the proposed text in `SkillConfirmations` and hands the
transport a `SkillRequest`. This module shows it:

- **Telegram** (`TelegramSkillRequests`): one notice with the skill's name, description and text
  and a Yes and a No button. The button tokens are the book's one-use code, so a tap is redeemed by
  `pa.channel.tap_handler`, and the notice is redacted when the request ends (its tokens hold the
  code).
- **Terminal** (`CliSkillRequests`): the same y/N prompt the calendar confirmation uses. Without a
  terminal nothing is asked and nothing is stored; the proposal expires.

The text shown is the held text, never anything the caller passes next to it. The line a request
ends with is written by code (`pa.channel.result_lines`), so the owner reads the result whatever
the model says.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable

from pa.actions.adapters import OwnerChannelAdapter, send_hold
from pa.actions.notice_buttons import (
    CONFIRMATION_TEMPLATE,
    ButtonKind,
    NoticeButton,
    with_buttons,
)
from pa.actions.outbox import Outbox
from pa.actions.proposals import ActionService
from pa.channel.confirmations import (
    ConfirmationResult,
    ConfirmationStatus,
    clean_preview,
    stdin_is_interactive,
    yes_answers,
)
from pa.channel.notifications import notify_owner_payload
from pa.channel.owner_text import GLYPHS, Mark, Marker, StyledBuilder, label
from pa.channel.result_lines import (
    DECLINED_REASON,
    NEEDS_CONFIRMATION_REASON,
    needs_confirmation_line,
    not_done,
    refusal_line,
)
from pa.channel.skill_confirm import (
    SKILL_NO_PREFIX,
    SKILL_YES_PREFIX,
    SkillConfirmations,
    SkillRequest,
)
from pa.channel.transport_language import DEFAULT_LANGUAGE
from pa.core.clock import Clock
from pa.core.ids import ConnectionId
from pa.core.models import ActionState, DispatchOutcome, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.ops.install import owner_command
from pa.skills.registry import SkillRegistry
from pa.web.confirm import Binding

__all__ = ["CliSkillRequests", "TelegramSkillRequests", "skill_preview"]

MAX_PREVIEW_CHARS = 1200


def skill_preview(request: SkillRequest) -> str:
    """The held text as lines the owner can read: control and bidi characters become spaces, the
    line breaks stay."""
    lines = [request.name, request.about, *request.body.splitlines()]
    text = "\n".join(clean_preview(line) for line in lines if line.strip())
    return text if len(text) <= MAX_PREVIEW_CHARS else text[: MAX_PREVIEW_CHARS - 1] + "…"


class TelegramSkillRequests:
    """Shows a request as one notice with Yes and No buttons, through the ordinary effects path."""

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

    def present(self, request: SkillRequest, language: str | None = None) -> ConfirmationResult:
        asked = ConfirmationResult(
            ConfirmationStatus.ASKED, needs_confirmation_line(request.name, language)
        )
        if send_hold(self._adapter) is not None:
            return self._not_done(ErrorCategory.KNOWN_NOT_SENT, language)
        # The intent names a digest of the code, so asking twice shows one notice and the stored
        # intent never holds the code itself.
        intent_key = "skill_request:" + hashlib.sha256(request.code.encode()).hexdigest()[:24]
        builder = StyledBuilder()
        builder.add(f"{GLYPHS[Marker.WAITING][0]} ")
        builder.add(label("needs_your_ok", language), Mark.STRONG)
        builder.add(f"\n{skill_preview(request)}")
        notice = builder.build()
        payload = with_buttons(
            notify_owner_payload(
                self._ctx.owner_id,
                target=self._adapter.chat_id,
                text=notice.text,
                template=CONFIRMATION_TEMPLATE,
                format=notice.format(),
            ),
            (
                NoticeButton(ButtonKind.SKILL_YES, SKILL_YES_PREFIX + request.code),
                NoticeButton(ButtonKind.SKILL_NO, SKILL_NO_PREFIX + request.code),
            ),
        )
        now = self._clock.now()
        try:
            proposed = self._actions.propose(
                self._ctx,
                payload,
                intent_key=intent_key,
                now=now,
                target_connection_id=ConnectionId(self._adapter.connection_id),
            )
            if proposed.state is not ActionState.READY:
                return asked  # the same request was shown before
            sent = Outbox(self._store).dispatch(
                self._ctx, proposed.proposal.action_id, self._adapter, now
            )
        except PaError as exc:
            return self._not_done(exc.category, language)
        if sent.outcome is DispatchOutcome.KNOWN_NOT_SENT:
            return self._not_done(ErrorCategory.KNOWN_NOT_SENT, language)
        return asked

    @staticmethod
    def _not_done(category: ErrorCategory, language: str | None) -> ConfirmationResult:
        return ConfirmationResult(ConfirmationStatus.NOT_DONE, refusal_line(category, language))


class CliSkillRequests:
    """A y/N prompt in the terminal, with the code never shown: the prompt redeems the held
    proposal itself, as the typed fallback of the Yes button. Only the language's yes answers
    store the skill; every other answer, an empty line and an interrupted prompt decline."""

    def __init__(
        self,
        ctx: TrustedContext,
        store: Store,
        clock: Clock,
        skills: SkillConfirmations,
        binding: Binding,
        *,
        prompt: Callable[[str], str],
        interactive: bool | None = None,
        language: str = DEFAULT_LANGUAGE,
    ) -> None:
        self._ctx = ctx
        self._registry = SkillRegistry(store, clock)
        self._skills = skills
        self._binding = binding
        self._prompt = prompt
        self._interactive = stdin_is_interactive() if interactive is None else interactive
        self._yes = yes_answers(language)

    def present(self, request: SkillRequest) -> ConfirmationResult:
        if not self._interactive:
            return ConfirmationResult(
                ConfirmationStatus.NOT_DONE,
                f"{not_done(NEEDS_CONFIRMATION_REASON)} (run `{owner_command()}` to confirm)",
            )
        try:
            answer = self._prompt(f"{skill_preview(request)}\nSave this skill? [{self._yes[0]}/N] ")
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer.strip().casefold() not in self._yes:
            self._skills.decline(self._binding, request.code)
            return ConfirmationResult(ConfirmationStatus.DECLINED, not_done(DECLINED_REASON))
        done = self._skills.confirm(
            self._ctx, self._registry, self._binding, request.code, tapped=True
        )
        status = ConfirmationStatus.CONFIRMED if done.stored else ConfirmationStatus.NOT_DONE
        return ConfirmationResult(status, done.line)
