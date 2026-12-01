"""The Undo of a skill John AI learned by itself (AD-33, 8 November 2026).

John AI writes a text-only chat skill in the background when the owner has asked for the same
thing several times (`pa.agents.skill_learner`), and tells the owner with one notice that has an
Undo button. The button token is a one-use code held here, bound to (owner, channel, chat): this is
the `ConfirmationBook` that `/sources disconnect` uses, with the same properties (`pa.web.confirm`):
one use, ten minutes, no other chat, no other owner. A replayed, expired or foreign tap changes
nothing. D4.17i used the same book to ask before writing; AD-33 supersedes that, so the book now
holds an undo, not a question.

An Undo removes the skill only while it still has the text John AI wrote. If the owner or a later
learning pass changed it, the tap does nothing, so an Undo can never delete words it was not
offered for. The removal keeps the history row (`SkillRegistry.remove_chat_skill`). A restart
forgets pending codes: the skill is still in `/skills`, where it can be turned off or deleted.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from pa.action_workflows.held import ActionWorkflowUndo
from pa.channel.confirmations import clean_preview
from pa.channel.edit_confirm import ChatEdits
from pa.channel.result_lines import not_done, object_line
from pa.channel.workflow_switch import WorkflowSwitchOns
from pa.core.canonical import payload_hash
from pa.core.clock import Clock
from pa.core.models import OwnerInterface, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.skills.registry import SkillRegistry
from pa.web.confirm import Binding, ConfirmationBook, Decided, HeldItem, Issued, Redeemed

# What an Undo holds: a chat skill John AI learned, or an action workflow that switched itself
# on (AD-35). The desk branches on the type.


SKILL_UNDO_PREFIX = "ku"  # button token = prefix + code, as the source buttons do
SKILL_TOKEN_LENGTH = 2

__all__ = [
    "MAX_PREVIEW_CHARS",
    "SKILL_TOKEN_LENGTH",
    "SKILL_UNDO_PREFIX",
    "LearnedSkill",
    "SkillAnswer",
    "SkillUndos",
    "skill_markdown",
    "skill_preview",
]


# The whole text must fit the owner notice (`ActionPayload` holds 2,000 characters, well under a
# Telegram message's 4,096). The learned-skill notice shows only a name and a description, but the
# learner holds every draft to this cap so a skill the owner may open in `/skills` stays readable
# in one message.
MAX_PREVIEW_CHARS = 1900


def skill_preview(name: str, about: str, body: str) -> str:
    """The text of a skill as the owner reads it: name, description and the whole body, one
    printable line per line (control and bidi characters become spaces). Never cut."""
    lines = [name, about, *body.strip().splitlines()]
    return "\n".join(clean_preview(line) for line in lines if line.strip())


def skill_markdown(name: str, description: str, body: str) -> str:
    return f"---\nname: {name}\ndescription: {description}\n---\n{body.strip()}\n"


@dataclass(frozen=True, slots=True)
class LearnedSkill:
    """What an Undo is for: the skill's name and the hash of the text John AI wrote."""

    name: str
    content_hash: str

    def digest(self) -> str:
        return payload_hash({"name": self.name, "content_hash": self.content_hash})


@dataclass(frozen=True, slots=True)
class SkillAnswer:
    """The code-written line an Undo ends with, and whether the skill was removed."""

    line: str
    removed: bool


UndoPayload = LearnedSkill | ActionWorkflowUndo


class SkillUndos:
    def __init__(self, clock: Clock, *, book: ConfirmationBook[UndoPayload] | None = None) -> None:
        self._book: ConfirmationBook[UndoPayload] = (
            book if book is not None else ConfirmationBook(clock)
        )
        # The offers to switch on a tested workflow (AD-33 part 2) wait in a book of their own, so
        # the one tap handler and the one supervisor step that hold this object share them.
        self.workflows = WorkflowSwitchOns(clock)
        # Task and note changes a tainted chat turn asked for (D4.20) wait in a third book, shared
        # the same way: the supervisor shows the notice and the tap handler redeems the code.
        self.edits = ChatEdits(clock)

    def offer(self, binding: Binding, learned: LearnedSkill) -> str:
        """Hold an undo for `learned` under a fresh code for this chat and return the code, for
        the button token. A newer offer for the same name replaces the older one."""
        return self._book.issue(
            binding, learned, digest=learned.digest(), subject=f"skill:{learned.name}"
        ).code

    def offer_item(
        self,
        principal: str,
        channel: str,
        chat_ref: str,
        payload: ActionWorkflowUndo,
        *,
        asked_in: OwnerInterface,
    ) -> Issued:
        """Hold an undo for the interface that asked, keeping the item's ID (an app or a
        Telegram item; the desk lists both)."""
        return self._book.issue(
            Binding(principal, channel, chat_ref),
            payload,
            digest=payload.digest(),
            subject=payload.subject,
            asked_in=asked_in,
        )

    # --- the item layer: an undo decided from any interface (H1b) ---

    def held(self, owner_id: str, now: datetime | None = None) -> tuple[HeldItem[UndoPayload], ...]:
        return self._book.held(owner_id, now)

    def take(
        self, owner_id: str, item_id: str, digest: str, *, decider: str, answer: str = "yes"
    ) -> Redeemed[UndoPayload]:
        """Decide one offered undo by its item ID; it is removed from the book first. The caller
        then removes the skill through `SkillRegistry.remove_chat_skill`, after the same checks
        `undo` makes (the skill still has the text John AI wrote)."""
        return self._book.take(owner_id, item_id, digest, decider=decider, answer=answer)

    def decided(self, owner_id: str, item_id: str) -> Decided | None:
        return self._book.decided(owner_id, item_id)

    def discard(self, owner_id: str, item_id: str, digest: str) -> bool:
        return self._book.discard(owner_id, item_id, digest)

    def purge(self, owner_id: str, drop: Callable[[HeldItem[UndoPayload]], bool]) -> int:
        return self._book.purge(owner_id, drop)

    def undo(
        self,
        ctx: TrustedContext,
        registry: SkillRegistry,
        binding: Binding,
        code: str,
        *,
        turn_id: str,
        language: str | None = None,
        remove_workflow: Callable[[ActionWorkflowUndo], str] | None = None,
    ) -> SkillAnswer:
        """Redeem a code from this chat and remove the skill it was offered for. A wrong, expired,
        other-chat, replayed or altered code removes nothing and says why in fixed words."""
        try:
            held = self._book.redeem(binding, code, count_wrong=False)
            learned = held.payload
            if held.digest != learned.digest():
                raise PaError(ErrorCategory.PERMISSION_DENIED, "the held undo changed")
            if isinstance(learned, ActionWorkflowUndo):
                if remove_workflow is None:
                    raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "no workflow store")
                return SkillAnswer(remove_workflow(learned), True)
            current = registry.get_chat_skill(ctx, learned.name)
            if current is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "no chat skill has that name")
            if current.content_hash != learned.content_hash:
                raise PaError(
                    ErrorCategory.STALE_REVISION, "the skill changed since it was learned"
                )
            registry.remove_chat_skill(ctx, learned.name, turn_id=turn_id)
        except PaError as exc:
            return SkillAnswer(not_done(exc.category.value, language), False)
        return SkillAnswer(object_line("skill_removed", learned.name, language), True)
