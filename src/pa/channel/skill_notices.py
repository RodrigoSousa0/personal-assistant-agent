"""Telling the owner that John AI learned a skill, with an Undo button (AD-33, 8 Nov).

One code-written notice, sent through the ordinary effects path after the background learner has
stored a skill: `📝 I learned a skill: <name> — <about>` and an Undo button whose token is the
one-use code held by `SkillUndos`. A tap is redeemed by `pa.channel.tap_handler`, and the notice is
redacted when the request ends (its token holds the code). The text is the skill's name and
description as stored, never anything the model says next to them. In the terminal there is no
notice: the skill shows in `john skills` and `/skills`.
"""

from __future__ import annotations

import hashlib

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
from pa.channel.owner_text import Mark, StyledBuilder, label
from pa.channel.skill_confirm import SKILL_UNDO_PREFIX
from pa.core.clock import Clock
from pa.core.ids import ConnectionId
from pa.core.models import ActionState, DispatchOutcome, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store

__all__ = ["TelegramSkillNotices"]

NOTE_GLYPH = "\U0001f4dd"  # memo


class TelegramSkillNotices:
    """Shows a learned skill as one notice with an Undo button, through the effects path."""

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

    def present(
        self, code: str, name: str, about: str, body: str, language: str | None = None
    ) -> ErrorCategory | None:
        """Send the notice. None when it was sent (or was already shown); otherwise the category
        that stopped it, so the learner can say so in its log. The skill is stored either way."""
        if send_hold(self._adapter) is not None:
            return ErrorCategory.KNOWN_NOT_SENT
        # The intent names a digest of the code, so asking twice shows one notice and the stored
        # intent never holds the code itself.
        intent_key = "skill_learned:" + hashlib.sha256(code.encode()).hexdigest()[:24]
        builder = StyledBuilder()
        builder.add(f"{NOTE_GLYPH} ")
        builder.add(label("skill_learned", language), Mark.STRONG)
        builder.add(f": {clean_preview(name)} — {clean_preview(about)}")
        # The owner reads the whole text before it is live, not only its name: the learner holds
        # the preview to 1,900 characters, so the notice fits `ActionPayload`'s 2,000.
        for line in body.strip().splitlines():
            if line.strip():
                builder.add(f"\n{clean_preview(line)}")
        notice = builder.build()
        payload = with_buttons(
            notify_owner_payload(
                self._ctx.owner_id,
                target=self._adapter.chat_id,
                text=notice.text,
                template=CONFIRMATION_TEMPLATE,
                format=notice.format(),
            ),
            (NoticeButton(ButtonKind.SKILL_UNDO, SKILL_UNDO_PREFIX + code),),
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
                return None
            sent = Outbox(self._store).dispatch(
                self._ctx, proposed.proposal.action_id, self._adapter, now
            )
        except PaError as exc:
            return exc.category
        if sent.outcome is DispatchOutcome.KNOWN_NOT_SENT:
            return ErrorCategory.KNOWN_NOT_SENT
        return None
