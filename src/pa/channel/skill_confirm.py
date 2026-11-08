"""A chat skill is stored only after the owner says yes (AD-30, 8 November amendment).

The chat agent may propose a text-only skill, but `skill write` never stores one. It validates
the text, holds it here under a one-use code bound to (owner, channel, chat) and tells the owner
to tap Yes. The skill exists only when that code comes back from the same chat: a Yes button
whose token is the code (Telegram), or the typed y/N prompt of the terminal. A skill write is not
an external effect, so it stays out of the actions table and the capability registry; this is the
`ConfirmationBook` the Tools area uses for `/sources disconnect`, with the same properties
(`pa.web.confirm`): one use, ten minutes, no other chat, five wrong typed codes lock redemption.

What is written is exactly what was held. The held text is frozen, and the digest taken when it
was proposed is checked again on redemption, so nothing between the proposal and the tap can
change the words the owner agreed to. A restart forgets pending codes: the owner asks again.
"""

from __future__ import annotations

from dataclasses import dataclass

from pa.channel.confirmations import clean_preview
from pa.channel.result_lines import DECLINED_REASON, not_done, object_line
from pa.core.canonical import payload_hash
from pa.core.clock import Clock
from pa.core.models import TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.skills.registry import SkillRegistry, parse_chat_skill_md
from pa.web.confirm import Binding, ConfirmationBook

SKILL_YES_PREFIX = "ky"  # button token = prefix + code, as the source buttons do
SKILL_NO_PREFIX = "kn"
SKILL_TOKEN_LENGTH = 2

__all__ = [
    "SKILL_NO_PREFIX",
    "SKILL_TOKEN_LENGTH",
    "SKILL_YES_PREFIX",
    "SkillAnswer",
    "SkillConfirmations",
    "SkillRequest",
    "SkillWrite",
    "skill_markdown",
]


# The whole text is shown to the owner before Yes, never shortened. The binding limit is the owner
# notice's own: its text holds 2,000 characters (`ActionPayload`), well under a Telegram message's
# 4,096. The notice adds a heading line (about 30), so 1,900 leaves room for every transport
# language's label.
MAX_PREVIEW_CHARS = 1900
TOO_LONG = "the skill is too long to show the owner in full; shorten it"


def skill_preview(name: str, about: str, body: str) -> str:
    """The text the owner reads before they tap: name, description and the whole body, one printable
    line per line (control and bidi characters become spaces). Never cut: `request` refuses a
    skill whose preview would not fit."""
    lines = [name, about, *body.strip().splitlines()]
    return "\n".join(clean_preview(line) for line in lines if line.strip())


def skill_markdown(name: str, description: str, body: str) -> str:
    return f"---\nname: {name}\ndescription: {description}\n---\n{body.strip()}\n"


@dataclass(frozen=True, slots=True)
class SkillWrite:
    """The proposal that waits for the owner: the exact words, and where they came from."""

    name: str
    about: str
    body: str
    turn_id: str
    derived_from: tuple[str, ...] = ()

    def digest(self) -> str:
        return payload_hash({"name": self.name, "about": self.about, "body": self.body})


@dataclass(frozen=True, slots=True)
class SkillRequest:
    """What a transport shows: the one-use code (never given to the model) and the skill's name."""

    code: str
    name: str
    about: str
    body: str


@dataclass(frozen=True, slots=True)
class SkillAnswer:
    """The code-written line an answer ends with, and whether the skill was stored."""

    line: str
    stored: bool


class SkillConfirmations:
    def __init__(self, clock: Clock, *, book: ConfirmationBook[SkillWrite] | None = None) -> None:
        self._book: ConfirmationBook[SkillWrite] = (
            book if book is not None else ConfirmationBook(clock)
        )

    def request(self, binding: Binding, write: SkillWrite) -> SkillRequest:
        """Hold `write` under a code for this chat. The text is validated as the registry will
        validate it, so a skill that could never be stored is never offered. A newer proposal
        for the same name replaces the older one, whose button then stops working."""
        parse_chat_skill_md(skill_markdown(write.name, write.about, write.body))
        if len(skill_preview(write.name, write.about, write.body)) > MAX_PREVIEW_CHARS:
            raise PaError(ErrorCategory.INVALID_INPUT, TOO_LONG)
        issued = self._book.issue(
            binding, write, digest=write.digest(), subject=f"skill:{write.name}"
        )
        return SkillRequest(issued.code, write.name, write.about, write.body)

    def confirm(
        self,
        ctx: TrustedContext,
        registry: SkillRegistry,
        binding: Binding,
        code: str,
        *,
        tapped: bool,
        language: str | None = None,
    ) -> SkillAnswer:
        """Redeem a code from this chat and store the held skill. A wrong, expired, other-chat,
        replayed or altered code stores nothing and says why in fixed words."""
        try:
            held = self._book.redeem(binding, code, count_wrong=not tapped)
            write = held.payload
            if held.digest != write.digest():
                raise PaError(ErrorCategory.PERMISSION_DENIED, "the held skill changed")
            written = registry.write_chat_skill(
                ctx,
                skill_markdown(write.name, write.about, write.body),
                turn_id=write.turn_id,
                tainted=False,  # a tainted turn never reaches `request`
                derived_from=write.derived_from,
            )
        except PaError as exc:
            return SkillAnswer(not_done(exc.category.value, language), False)
        return SkillAnswer(object_line("skill_updated", written.skill.name, language), True)

    def decline(self, binding: Binding, code: str, language: str | None = None) -> SkillAnswer:
        """The No button: spend the code so the Yes button of the same proposal is dead too."""
        try:
            self._book.redeem(binding, code, count_wrong=False)
        except PaError as exc:
            return SkillAnswer(not_done(exc.category.value, language), False)
        return SkillAnswer(not_done(DECLINED_REASON, language), False)
