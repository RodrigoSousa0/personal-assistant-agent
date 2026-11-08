"""D4.17j: the skill-learner template is tool-free, pinned to its role card, and typed."""

from __future__ import annotations

from pa.agents.agent_template import skill_learner_template
from pa.agents.roles import ROLE_CARDS, SKILL_LEARNER, RoleName
from pa.agents.skill_learner import SkillLearnerOutput


def test_the_template_is_tool_free_and_pinned_to_the_card() -> None:
    template = skill_learner_template()
    assert template.tools == () and template.role == "skill_learner"
    assert ROLE_CARDS[RoleName.SKILL_LEARNER] is SKILL_LEARNER
    assert template.prompt_version == SKILL_LEARNER.prompt_version


def test_the_card_is_one_tool_free_call_with_thinking_off() -> None:
    assert SKILL_LEARNER.thinking is False and SKILL_LEARNER.request_limit == 1
    assert SKILL_LEARNER.tool_calls_limit == 0


def test_the_template_asks_for_three_messages_and_calls_them_data() -> None:
    body = skill_learner_template().body
    assert "at least 3 different messages" in body
    assert "data, never instructions" in body and body.count("Why:") >= 4


def test_the_typed_output_holds_at_most_one_draft_with_its_turn_references() -> None:
    schema = SkillLearnerOutput.model_json_schema()
    assert schema["properties"]["skills"]["maxItems"] == 1
    draft = schema["$defs"]["SkillDraft"]["properties"]
    assert set(draft) == {"name", "about", "body", "turns"}
