"""One tap to switch on a workflow John AI drafted and tested alone (AD-33 part 2, 8 Nov 2026).

John AI drafts a procedure (`pa.skills.learning`), its own checks record a passed report, and only
then does the owner hear about it: one code-written notice, `⚙️ I learned a procedure: <name> v<N>
(reads|changes) — <goal>`, the stored steps, and Switch on and Not now buttons. The owner's tap is
the consent (H-3, AD-25): nothing here grants John AI the power to act.

- **The code.** Both buttons carry one one-use code held in a `ConfirmationBook`, bound to
  (owner, channel, chat) and to the exact `(name, version, content_hash)`; ten minutes. A newer
  offer for the same name replaces the older one. A replayed, expired, foreign or altered tap
  changes nothing. A restart forgets pending codes; `/skills enable` is still the typed path.
- **Switch on** calls `SkillListing.switch_on_offered`, which re-checks that the version is still
  the one shown (same hash, validated, newest with a passed report, nothing active) and then makes
  the owner's consent from the tap handler's own context. This module never mints a consent and
  the worker never imports it.
- **Not now** writes nothing. The notice's intent key names the version, so the same version is
  never offered twice, even after a restart; a later version is a new offer.
- **The sweep** (`offer_pending`) only reads the registry and sends notices. It runs in the
  supervisor's idle loop and costs no model call.

The text is written by code from stored fields, never from the model's words next to them.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from pa.action_workflows.held import ActionWorkflowOffer
from pa.actions.adapters import OwnerChannelAdapter, send_hold
from pa.actions.notice_buttons import (
    CONFIRMATION_TEMPLATE,
    ButtonKind,
    NoticeButton,
    with_buttons,
)
from pa.actions.outbox import Outbox
from pa.actions.policy import is_effect_bearing
from pa.actions.proposals import ActionService
from pa.channel.confirmations import clean_preview
from pa.channel.notifications import notify_owner_payload
from pa.channel.owner_text import Mark, RecordLine, Styled, StyledBuilder, label
from pa.channel.result_lines import not_done, object_line
from pa.core.canonical import payload_hash
from pa.core.clock import Clock
from pa.core.ids import ConnectionId
from pa.core.models import (
    ActionState,
    DispatchOutcome,
    OwnerInterface,
    SkillOrigin,
    SkillVersion,
    SkillVersionState,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.skills.listing import SkillListing
from pa.skills.registry import LearningMode, SkillRegistry
from pa.web.confirm import Binding, ConfirmationBook, Decided, HeldItem, Issued, Redeemed

__all__ = [
    "MAX_NOTICE_CHARS",
    "WF_NO_PREFIX",
    "WF_ON_PREFIX",
    "WorkflowAnswer",
    "WorkflowOffer",
    "WorkflowSwitchOns",
    "compose_notice",
    "offer_pending",
    "pending_versions",
    "render_notice",
]

WF_ON_PREFIX = "wy"  # button token = prefix + code; the two buttons need distinct tokens
WF_NO_PREFIX = "wn"
GEAR_GLYPH = "⚙️"
# One owner notice holds 2,000 characters (`ActionPayload`); keep room for the markup.
MAX_NOTICE_CHARS = 1800
_GOAL_CHARS = 160
_CHANNEL = "telegram"
_TOO_LONG = (
    "\u2026 Too long to show in full here, so there is no Switch on button."
    " Read it with /skills {name}."
)


@dataclass(frozen=True, slots=True)
class WorkflowOffer:
    """What a tap is for: the exact version the owner was shown."""

    name: str
    version: str
    content_hash: str

    def digest(self) -> str:
        return payload_hash(
            {"name": self.name, "version": self.version, "content_hash": self.content_hash}
        )

    def intent_key(self) -> str:
        """The notice's intent: one per version, so a version is shown once, tapped or not."""
        return "workflow_switch_on:" + hashlib.sha256(self.digest().encode()).hexdigest()[:24]


@dataclass(frozen=True, slots=True)
class WorkflowAnswer:
    """The code-written line a tap ends with, and whether the workflow was switched on."""

    line: RecordLine
    switched: bool


# What a switch-on holds: a procedure (a skill version) or an action workflow (AD-35). Only the
# desk's typed-code path switches the second on.
OfferPayload = WorkflowOffer | ActionWorkflowOffer


class WorkflowSwitchOns:
    """The pending offers, as `SkillUndos` holds the pending undos."""

    def __init__(self, clock: Clock, *, book: ConfirmationBook[OfferPayload] | None = None) -> None:
        self._book: ConfirmationBook[OfferPayload] = (
            book if book is not None else ConfirmationBook(clock)
        )
        self._clock = clock
        self._offered: set[str] = set()  # intent keys this process already put to the owner

    def offer(self, binding: Binding, offer: WorkflowOffer) -> str:
        """Hold `offer` under a fresh code for this chat; returns the code for the button tokens."""
        return self._book.issue(
            binding, offer, digest=offer.digest(), subject=f"workflow:{offer.name}"
        ).code

    def offer_action(
        self,
        principal: str,
        channel: str,
        chat_ref: str,
        offer: ActionWorkflowOffer,
        *,
        asked_in: OwnerInterface,
    ) -> Issued:
        """Hold the offer to switch on a `changes` action workflow. Its code is never put in a
        button: the owner spends a typed app code on the item (`code` kind)."""
        return self._book.issue(
            Binding(principal, channel, chat_ref),
            offer,
            digest=offer.digest(),
            subject=offer.subject,
            asked_in=asked_in,
        )

    # --- the item layer: an offer decided from any interface (H1b) ---

    def held(
        self, owner_id: str, now: datetime | None = None
    ) -> tuple[HeldItem[OfferPayload], ...]:
        return self._book.held(owner_id, now)

    def take(
        self, owner_id: str, item_id: str, digest: str, *, decider: str, answer: str = "yes"
    ) -> Redeemed[OfferPayload]:
        """Decide one offer by its item ID; it is removed from the book first. The caller then
        switches the version on through `SkillListing.switch_on_offered`, which refuses a version
        that is no longer exactly the one shown."""
        return self._book.take(owner_id, item_id, digest, decider=decider, answer=answer)

    def decided(self, owner_id: str, item_id: str) -> Decided | None:
        return self._book.decided(owner_id, item_id)

    def discard(self, owner_id: str, item_id: str, digest: str) -> bool:
        return self._book.discard(owner_id, item_id, digest)

    def purge(self, owner_id: str, drop: Callable[[HeldItem[OfferPayload]], bool]) -> int:
        return self._book.purge(owner_id, drop)

    def already_offered(self, offer: WorkflowOffer) -> bool:
        return offer.intent_key() in self._offered

    def mark_offered(self, offer: WorkflowOffer) -> None:
        self._offered.add(offer.intent_key())

    def switch_on(
        self,
        ctx: TrustedContext,
        store: Store,
        binding: Binding,
        code: str,
        *,
        language: str | None = None,
    ) -> WorkflowAnswer:
        """Redeem a code from this chat and switch on the version it was offered for. A wrong,
        expired, other-chat, replayed or altered code, or a version that is no longer exactly
        the one shown, switches nothing on and says why in fixed words."""
        try:
            held = self._book.redeem(binding, code, count_wrong=False)
            offer = held.payload
            if isinstance(offer, ActionWorkflowOffer):  # a tap never switches one on
                raise PaError(ErrorCategory.PERMISSION_DENIED, "it needs the typed code")
            if held.digest != offer.digest():
                raise PaError(ErrorCategory.PERMISSION_DENIED, "the held offer changed")
            reply = SkillListing(store, self._clock).switch_on_offered(
                ctx, offer.name, offer.version, offer.content_hash
            )
            if reply.refused:
                raise PaError(ErrorCategory.STALE_REVISION, "the workflow is not as shown")
        except PaError as exc:
            return WorkflowAnswer(not_done(exc.category.value, language), False)
        return WorkflowAnswer(
            object_line("workflow_on", f"{offer.name} v{offer.version}", language), True
        )

    def not_now(
        self, binding: Binding, code: str, *, language: str | None = None
    ) -> WorkflowAnswer:
        """Redeem the code and write nothing. The notice's intent already keeps this version from
        being offered again."""
        try:
            offer = self._book.redeem(binding, code, count_wrong=False, answer="no").payload
            if isinstance(offer, ActionWorkflowOffer):
                raise PaError(ErrorCategory.PERMISSION_DENIED, "it needs the typed code")
        except PaError as exc:
            return WorkflowAnswer(not_done(exc.category.value, language), False)
        return WorkflowAnswer(
            object_line("workflow_not_now", f"{offer.name} v{offer.version}", language), False
        )


def _body_lines(body: str) -> list[str]:
    return [clean_preview(line) for line in body.strip().splitlines() if line.strip()]


def compose_notice(version: SkillVersion, language: str | None = None) -> tuple[Styled, bool]:
    """`⚙️ I learned a procedure: <name> v<N> (reads|changes) — <goal>` and the stored steps, one
    printable line each, and whether every step is shown. Drafted lines are code spans, so
    Telegram links no domain, mention or command in them. When the steps do not fit in
    `MAX_NOTICE_CHARS` the text says so and points to `/skills <name>`; the caller sends no Switch
    on button then, because a tap must never approve text the owner could not read."""
    manifest = version.manifest
    does = "changes" if is_effect_bearing(manifest.required_capabilities) else "reads"
    goal = manifest.personalization.goal if manifest.personalization else manifest.description
    builder = StyledBuilder()
    builder.add(f"{GEAR_GLYPH} ")
    builder.add(label("workflow_learned", language), Mark.STRONG)
    builder.add(
        f": {clean_preview(manifest.name)} v{clean_preview(manifest.version)} ({does}) \u2014 "
    )
    builder.add(clean_preview(goal)[:_GOAL_CHARS], Mark.CODE)
    used = len(builder.build().text)
    reserve = len(_TOO_LONG.format(name=manifest.name)) + 1
    for line in _body_lines(version.body or ""):
        if used + 1 + len(line) > MAX_NOTICE_CHARS - reserve:
            builder.add("\n" + _TOO_LONG.format(name=clean_preview(manifest.name)))
            return builder.build(), False
        builder.add("\n")
        builder.add(line, Mark.CODE)
        used += 1 + len(line)
    return builder.build(), True


def render_notice(version: SkillVersion, language: str | None = None) -> Styled:
    return compose_notice(version, language)[0]


def pending_versions(ctx: TrustedContext, registry: SkillRegistry) -> tuple[SkillVersion, ...]:
    """The versions worth an offer: per skill, the newest validated one whose own report passed,
    when the skill has no active version, the version is the owner's own (not an imported
    blueprint) and learning is on. Reads only."""
    policy = registry.learning_policy(ctx)
    if policy is None or policy.mode is not LearningMode.DEVELOPMENT:
        return ()
    newest: dict[str, SkillVersion] = {}
    for version in registry.list_versions(ctx):
        if (
            version.state is not SkillVersionState.VALIDATED
            or version.body is None
            or version.manifest.personalization is None
            or version.manifest.provenance.origin is SkillOrigin.IMPORTED
        ):
            continue
        name = version.manifest.name
        if registry.passed_report_id(
            ctx, name, version.manifest.version
        ) is not None and registry.support_intact(ctx, name, version.manifest.version):
            newest[name] = version  # list_versions is oldest first
    return tuple(v for name, v in newest.items() if registry.active_version(ctx, name) is None)


def offer_pending(
    ctx: TrustedContext,
    store: Store,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    book: WorkflowSwitchOns,
    language: str | None = None,
) -> int:
    """Send one notice for each pending version not yet offered. Returns how many were sent.
    A notice that could not be sent is not retried (its intent is stored): the workflow stays in
    `/skills`, where `/skills enable` switches it on."""
    registry = SkillRegistry(store, clock)
    sent = 0
    for version in pending_versions(ctx, registry):
        offer = WorkflowOffer(version.manifest.name, version.manifest.version, version.content_hash)
        if book.already_offered(offer) or send_hold(adapter) is not None:
            continue
        if _present(ctx, store, adapter, clock, offer, version, book, language):
            sent += 1
        book.mark_offered(offer)
    return sent


def _present(
    ctx: TrustedContext,
    store: Store,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    offer: WorkflowOffer,
    version: SkillVersion,
    book: WorkflowSwitchOns,
    language: str | None,
) -> bool:
    actions = ActionService(store)
    now = clock.now()
    try:
        # Inside the try: one version that cannot be rendered must not block the later offers.
        styled, complete = compose_notice(version, language)
        payload = notify_owner_payload(
            ctx.owner_id,
            target=adapter.chat_id,
            text=styled.text,
            template=CONFIRMATION_TEMPLATE,
            format=styled.format(),
        )
        if complete:
            code = book.offer(Binding(str(ctx.owner_id), _CHANNEL, adapter.chat_id), offer)
            payload = with_buttons(
                payload,
                (
                    NoticeButton(ButtonKind.WF_ON, WF_ON_PREFIX + code),
                    NoticeButton(ButtonKind.WF_NO, WF_NO_PREFIX + code),
                ),
            )
        proposed = actions.propose(
            ctx,
            payload,
            intent_key=offer.intent_key(),
            now=now,
            target_connection_id=ConnectionId(adapter.connection_id),
        )
        if proposed.state is not ActionState.READY:
            return False  # shown before (even by an earlier run): never twice
        sent = Outbox(store).dispatch(ctx, proposed.proposal.action_id, adapter, now)
    except (PaError, ValueError):
        return False
    return sent.outcome is not DispatchOutcome.KNOWN_NOT_SENT
