"""Role cards: one declarative record per model role (plan review 26 October, sections 5-6).

A plan change to a role's prompt version, thinking setting, output size or call limits edits one
card here, and `tests/unit/test_role_cards.py` checks every card against the shared budget rules.
Cards hold tunables only. Identity, permissions, validation and receipts stay in code, and a
card grants no capability: the tools a role may call are still wired where the agent is built.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from pydantic_ai import ModelSettings
from pydantic_ai.usage import UsageLimits

from pa.agents.context_budget import TRIAGE_BUDGET
from pa.agents.llm import role_settings


class RoleName(StrEnum):
    TRIAGE = "triage"
    ORCHESTRATOR = "orchestrator"
    SPECIALIST = "specialist"
    SKILL_AUTHOR = "skill_author"
    LABELLER = "labeller"
    ASK = "ask"
    ASK_PROFILE = "ask_profile"
    INTENT = "intent"
    TOOL_SLOTS = "tool_slots"
    CHAT = "chat"
    DIGEST = "digest"


@dataclass(frozen=True, slots=True)
class RoleCard:
    role: RoleName
    purpose: str
    # The version of the role's prompt text. Modules that own the text keep their own constant
    # next to it; the test fails when the two drift apart.
    prompt_version: str
    thinking: bool
    max_output_tokens: int
    request_limit: int
    tool_calls_limit: int  # 0: the role is tool-free

    def settings(self, *, timeout_s: float) -> ModelSettings:
        return role_settings(
            thinking=self.thinking, max_tokens=self.max_output_tokens, timeout_s=timeout_s
        )

    def usage_limits(self) -> UsageLimits:
        if self.tool_calls_limit == 0:
            return UsageLimits(request_limit=self.request_limit)
        return UsageLimits(request_limit=self.request_limit, tool_calls_limit=self.tool_calls_limit)


TRIAGE = RoleCard(
    role=RoleName.TRIAGE,
    purpose="Tool-free extraction of obligation candidates from one source window.",
    prompt_version="triage-v1.3",
    thinking=False,  # thinking on spent the output budget before any JSON (docs/probes)
    max_output_tokens=TRIAGE_BUDGET.output_tokens,
    request_limit=1,  # one call per attempt; repairs are separate attempts under the budget
    tool_calls_limit=0,
)
ORCHESTRATOR = RoleCard(
    role=RoleName.ORCHESTRATOR,
    purpose="Delegates one pinned preparation to the specialist; holds no read tools itself.",
    prompt_version="orchestrator-v1",
    thinking=False,
    max_output_tokens=256,
    request_limit=2,
    tool_calls_limit=1,
)
SPECIALIST = RoleCard(
    role=RoleName.SPECIALIST,
    purpose="Prepares the next step with narrow read-only tools over a pinned snapshot.",
    prompt_version="specialist-v1",
    thinking=False,
    max_output_tokens=768,
    request_limit=6,
    tool_calls_limit=4,
)
SKILL_AUTHOR = RoleCard(
    role=RoleName.SKILL_AUTHOR,
    purpose="Tool-free proposal of a personal procedure body from verified lessons.",
    prompt_version="skill-learning-v1",
    thinking=False,
    max_output_tokens=512,
    request_limit=1,
    tool_calls_limit=0,
)
LABELLER = RoleCard(
    role=RoleName.LABELLER,
    purpose="Tool-free matching of offered page elements to record or form slots (D5.6b).",
    prompt_version="workflow-labeller-v1",
    thinking=False,
    max_output_tokens=384,
    request_limit=1,
    tool_calls_limit=0,
)
ASK = RoleCard(
    role=RoleName.ASK,
    purpose="Tool-free grounded answer to one owner question over a code-built evidence context.",
    prompt_version="ask-v2",
    thinking=False,
    max_output_tokens=384,  # a 600-character answer plus its citations and the JSON framing
    request_limit=1,  # one call per attempt; the one structured repair is a separate attempt
    tool_calls_limit=0,
)
ASK_PROFILE = RoleCard(
    role=RoleName.ASK_PROFILE,
    purpose="Tool-free extraction of facts the owner states about themselves in one message.",
    prompt_version="ask-profile-v1",
    thinking=False,
    max_output_tokens=384,
    request_limit=1,
    tool_calls_limit=0,
)
INTENT = RoleCard(
    role=RoleName.INTENT,
    purpose="Tool-free classification of what the owner's own message asks John to do (D4.12).",
    prompt_version="intent-v3",
    thinking=False,
    max_output_tokens=256,  # a flat record of nine short fields
    request_limit=1,  # one call; a bad answer is never repaired, the message goes on to `ask`
    tool_calls_limit=0,
)
TOOL_SLOTS = RoleCard(
    role=RoleName.TOOL_SLOTS,
    purpose="Tool-free filling of the text slots of one chat tool from the owner's message, "
    "following one pinned built-in procedure (D4.15).",
    prompt_version="tool-slots-v1",
    thinking=False,
    max_output_tokens=256,  # a flat record of at most five short fields
    request_limit=1,  # one call; a bad answer is never repaired, the owner is asked instead
    tool_calls_limit=0,
)

CHAT = RoleCard(
    role=RoleName.CHAT,
    purpose="The owner's chat agent: free text out, native tool calls, thinking off (AD-30). Its "
    "guidance is the shipped template `john.agent.md`.",
    # The template's content hash is its version; tests/unit/test_chat_template.py pins this
    # string against the file, so editing the template forces an edit here.
    prompt_version="john-agent-ad690c14c78b",
    thinking=False,  # thinking on spent the output budget before any answer (docs/probes)
    max_output_tokens=512,  # a reply plus one tool call; the budget keeps 1,024 in reserve
    request_limit=8,  # the episode's eight calls: tool rounds, re-asks and the final text
    tool_calls_limit=6,
)

DIGEST = RoleCard(
    role=RoleName.DIGEST,
    purpose="Tool-free extraction of the lasting information in one processed chat window "
    "(people, preferences, plans, facts about the owner), so the raw text can be dropped (D3.21). "
    "Its guidance is the shipped template `digest.agent.md`.",
    # The template's content hash is its version; tests/unit/test_digest.py pins this string.
    prompt_version="digest-agent-8720b150582e",
    thinking=False,  # thinking on spent the output budget before any JSON (docs/probes)
    max_output_tokens=768,  # up to eight short items plus the JSON framing
    request_limit=1,  # one call per window; a bad answer is recorded, never repaired
    tool_calls_limit=0,
)

ROLE_CARDS: dict[RoleName, RoleCard] = {
    card.role: card
    for card in (
        TRIAGE,
        ORCHESTRATOR,
        SPECIALIST,
        SKILL_AUTHOR,
        LABELLER,
        ASK,
        ASK_PROFILE,
        INTENT,
        TOOL_SLOTS,
        CHAT,
        DIGEST,
    )
}
