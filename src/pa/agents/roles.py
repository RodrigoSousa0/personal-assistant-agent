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

from pa.agents.context_budget import (
    ACTION_CHOOSER_BUDGET,
    ACTION_LABELLER_BUDGET,
    ACTION_NAMER_BUDGET,
    TRIAGE_BUDGET,
)
from pa.agents.llm import role_settings


class RoleName(StrEnum):
    TRIAGE = "triage"
    SPECIALIST = "specialist"
    PLANNER = "planner"
    SKILL_AUTHOR = "skill_author"
    LABELLER = "labeller"
    CHAT = "chat"
    OWNER_FACTS = "owner_facts"
    SKILL_LEARNER = "skill_learner"
    DIGEST = "digest"
    BRIEFER = "briefer"
    VOICE = "voice"
    ACTION_CHOOSER = "action_chooser"
    ACTION_NAMER = "action_namer"
    ACTION_LABELLER = "action_labeller"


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
SPECIALIST = RoleCard(
    role=RoleName.SPECIALIST,
    purpose="Prepares the next step with narrow read-only tools over a pinned snapshot.",
    prompt_version="specialist-v2",
    thinking=False,
    max_output_tokens=768,
    request_limit=6,
    tool_calls_limit=4,
)
PLANNER = RoleCard(
    role=RoleName.PLANNER,
    purpose="Tool-free choice of the typed steps one obligation still needs, once per obligation "
    "revision after its preparation (AD-37). Its guidance is `planner.agent.md`.",
    # Pinned against the template's content hash by tests/unit/test_planner.py.
    prompt_version="planner-agent-2f3800d10e25",
    thinking=False,  # a typed list of at most six kinds; thinking only spends the budget
    max_output_tokens=384,
    request_limit=1,  # one call per revision; an invalid answer is a typed failure, never repaired
    tool_calls_limit=0,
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
CHAT = RoleCard(
    role=RoleName.CHAT,
    purpose="The owner's chat agent: free text out, native tool calls, thinking off (AD-30). Its "
    "guidance is the shipped template `john.agent.md`.",
    # The template's content hash is its version; tests/unit/test_chat_template.py pins this
    # string against the file, so editing the template forces an edit here.
    prompt_version="john-agent-dfc0e690dec8",
    thinking=False,  # thinking on spent the output budget before any answer (docs/probes)
    max_output_tokens=512,  # a reply plus one tool call; the budget keeps 1,024 in reserve
    request_limit=8,  # the episode's eight calls: tool rounds, re-asks and the final text
    tool_calls_limit=6,
)
OWNER_FACTS = RoleCard(
    role=RoleName.OWNER_FACTS,
    purpose="Tool-free, typed reading of one owner chat message for durable facts, run in the "
    "background after the reply (D4.17f). Its guidance is `owner-facts.agent.md`.",
    # Pinned against the template's content hash by tests/unit/test_owner_facts_template.py.
    prompt_version="owner-facts-agent-0f2c0eec92cd",
    thinking=False,  # a typed list of at most six short items; thinking only spends the budget
    max_output_tokens=384,
    request_limit=1,  # one call; a bad answer is never repaired or asked again
    tool_calls_limit=0,
)
SKILL_LEARNER = RoleCard(
    role=RoleName.SKILL_LEARNER,
    purpose="Tool-free, typed reading of the owner's own recent chat messages for something asked "
    "for repeatedly, drafting one text-only chat skill in the background (D4.17j, AD-33). Its "
    "guidance is `skill-learner.agent.md`.",
    # Pinned against the template's content hash by tests/unit/test_skill_learner_template.py.
    prompt_version="skill-learner-agent-a0fd06115ac6",
    thinking=False,  # a typed draft of one short skill; thinking only spends the budget
    # Name, one line, a body of up to 1,200 characters and the turn references: 586 estimated
    # tokens for prose at the cap (tests/integration/test_skill_learner.py).
    max_output_tokens=768,
    request_limit=1,  # one call per look; a bad answer is dropped, never repaired
    tool_calls_limit=0,
)

DIGEST = RoleCard(
    role=RoleName.DIGEST,
    purpose="Tool-free extraction of the lasting information in one processed chat or mail window "
    "(people, preferences, plans, facts about the owner), so the raw text can be dropped (D3.21). "
    "Its guidance is the shipped template `digest.agent.md`.",
    # The template's content hash is its version; tests/unit/test_digest.py pins this string.
    prompt_version="digest-agent-7741157564a7",
    thinking=False,  # thinking on spent the output budget before any JSON (docs/probes)
    max_output_tokens=768,  # up to eight short items plus the JSON framing
    request_limit=1,  # one call per window; a bad answer is recorded, never repaired
    tool_calls_limit=0,
)

BRIEFER = RoleCard(
    role=RoleName.BRIEFER,
    purpose="Tool-free, one-call rewrite of a typed morning or weekly digest into a short message "
    "in the owner's language (D6.9). Its guidance is `briefer.agent.md`.",
    # Pinned against the template's content hash by tests/unit/test_briefer.py.
    prompt_version="briefer-agent-de22d503c470",
    thinking=False,  # thinking on spent the output budget before any answer (docs/probes)
    max_output_tokens=384,  # at most 900 characters of text
    request_limit=1,  # one call; on any failure code renders the list instead
    tool_calls_limit=0,
)

VOICE = RoleCard(
    role=RoleName.VOICE,
    purpose="Tool-free rewrite of a notice code wrote into John AI's own words, checked by "
    "structure before it is sent (D4.18). Its guidance is `voice.agent.md`.",
    # Pinned against the template's content hash by tests/unit/test_voice.py.
    prompt_version="voice-agent-c7e252764f11",
    thinking=False,  # thinking on spent the output budget before any answer (docs/probes)
    max_output_tokens=1024,  # a long list (tasks, status) said again in full
    request_limit=1,  # one call per draft; the writer counts its own drafts
    tool_calls_limit=0,
)

ACTION_CHOOSER = RoleCard(
    role=RoleName.ACTION_CHOOSER,
    purpose="Tool-free choice of one offered ID, none or ambiguous for a pick step of a learned "
    "action workflow (AD-35). Its guidance is `action-chooser.agent.md`.",
    # Pinned against the template's content hash by tests/unit/test_action_templates.py.
    prompt_version="action-chooser-agent-530a68986d15",
    thinking=False,
    max_output_tokens=ACTION_CHOOSER_BUDGET.output_tokens,
    request_limit=2,  # one call and one repair
    tool_calls_limit=0,
)
ACTION_NAMER = RoleCard(
    role=RoleName.ACTION_NAMER,
    purpose="Tool-free name and use-when line for a drafted action workflow (AD-35). Its "
    "guidance is `action-namer.agent.md`.",
    prompt_version="action-namer-agent-2bdc9281c855",
    thinking=False,
    max_output_tokens=ACTION_NAMER_BUDGET.output_tokens,
    request_limit=1,  # no repair: code makes a name when this fails
    tool_calls_limit=0,
)
ACTION_LABELLER = RoleCard(
    role=RoleName.ACTION_LABELLER,
    purpose="Tool-free input-or-const label for each argument code could not classify (AD-35). "
    "Its guidance is `action-labeller.agent.md`.",
    prompt_version="action-labeller-agent-7bda9c96b84b",
    thinking=False,
    max_output_tokens=ACTION_LABELLER_BUDGET.output_tokens,
    request_limit=1,
    tool_calls_limit=0,
)

ROLE_CARDS: dict[RoleName, RoleCard] = {
    card.role: card
    for card in (
        TRIAGE,
        SPECIALIST,
        PLANNER,
        SKILL_AUTHOR,
        LABELLER,
        CHAT,
        OWNER_FACTS,
        SKILL_LEARNER,
        DIGEST,
        BRIEFER,
        VOICE,
        ACTION_CHOOSER,
        ACTION_NAMER,
        ACTION_LABELLER,
    )
}
