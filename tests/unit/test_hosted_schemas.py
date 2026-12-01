"""D1.7d item 3: the output schema each role sends to the hosted provider stays inside the
provider's limits for structured output, and what the dropped keywords carried is still enforced
by our own validation.

The schema is read off the wire: a role's `NativeOutput` type goes through the real hosted model
and wire guard on a scripted transport, and the test reads `output_config.format.schema` of the
request that reached the transport. Nothing reaches a network.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError
from pydantic_ai import Agent, NativeOutput, models
from pydantic_ai.exceptions import UnexpectedModelBehavior
from tests.integration.hosted_support import Wire, hosted, reply_text

from pa.agents.owner_facts import OwnerFactsOutput
from pa.agents.runtime import specialist_draft_model
from pa.agents.skill_learner import SkillLearnerOutput
from pa.core.models import SkillCandidateDraft, SpecialistDraft, TaskPlan, TriageExtraction
from pa.ingest.digest import DigestExtraction
from pa.workflows.distill import LabelAnswer

pytestmark = pytest.mark.anyio

# Every type a production role hands to `NativeOutput` (`grep -rn NativeOutput src/pa`).
ROLE_TYPES: dict[str, type[BaseModel]] = {
    "triage": TriageExtraction,
    "digest": DigestExtraction,
    "specialist": SpecialistDraft,
    "owner_facts": OwnerFactsOutput,
    "skill_learner": SkillLearnerOutput,
    "skill_candidate": SkillCandidateDraft,
    "labeller": LabelAnswer,
    "planner": TaskPlan,
}
# What the provider does not accept in a structured-output schema. The values these carried are
# validated by the model classes here, after the reply.
UNSUPPORTED = frozenset(
    {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "minLength",
     "maxLength"}
)  # fmt: skip


@pytest.fixture(autouse=True)
def _allow_model_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)


async def sent_schema(tmp_path: Path, output: type[BaseModel], reply: str = "{}") -> Any:
    """The schema of the one request an agent with this output type puts on the wire."""
    wire = Wire(reply_text(reply))
    agent: Agent[None, Any] = Agent(
        hosted(tmp_path, wire),
        output_type=NativeOutput(output),
        instructions="x",
        retries=0,
    )
    with contextlib.suppress(UnexpectedModelBehavior):  # only the request is under test
        await agent.run("hello")
    assert len(wire.requests) == 1
    fmt = wire.bodies()[0]["output_config"]["format"]
    assert fmt["type"] == "json_schema"
    return fmt["schema"]


def walk(node: Any, path: str = "$") -> list[tuple[str, str, Any]]:
    """Every (path, key, value) of every mapping in the schema."""
    found: list[tuple[str, str, Any]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            found.append((path, key, value))
            found.extend(walk(value, f"{path}.{key}"))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            found.extend(walk(value, f"{path}[{index}]"))
    return found


def objects(schema: Any) -> list[tuple[str, dict[str, Any]]]:
    out: list[tuple[str, dict[str, Any]]] = []

    def visit(node: Any, path: str) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object" or "properties" in node:
                out.append((path, node))
            for key, value in node.items():
                visit(value, f"{path}.{key}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                visit(value, f"{path}[{index}]")

    visit(schema, "$")
    return out


def references(node: Any) -> list[str]:
    return [v.rsplit("/", 1)[-1] for _, k, v in walk(node) if k == "$ref" and isinstance(v, str)]


def has_cycle(schema: dict[str, Any]) -> bool:
    """True when a `$ref` leads, through other references and definitions, back to itself."""
    defs: dict[str, Any] = {**schema.get("$defs", {}), **schema.get("definitions", {})}
    body = {k: v for k, v in schema.items() if k not in {"$defs", "definitions"}}

    def reaches(name: str, path: frozenset[str]) -> bool:
        if name in path:
            return True
        return any(reaches(n, path | {name}) for n in references(defs.get(name, {})) if n in defs)

    return any(reaches(name, frozenset()) for name in references(body) if name in defs)


@pytest.mark.parametrize("role", sorted(ROLE_TYPES))
async def test_the_schema_a_role_sends_is_inside_the_providers_structured_output_limits(
    tmp_path: Path, role: str
) -> None:
    schema = await sent_schema(tmp_path, ROLE_TYPES[role])

    assert not has_cycle(schema), role
    unsupported = [(p, k) for p, k, _ in walk(schema) if k in UNSUPPORTED]
    assert unsupported == [], (role, unsupported)
    open_objects = [
        p for p, node in objects(schema) if node.get("additionalProperties") is not False
    ]
    assert open_objects == [], (role, open_objects)
    assert objects(schema)  # the check looked at something: every role's answer is an object


class Node(BaseModel):
    children: list[Node]


def test_the_cycle_check_sees_a_recursive_reference() -> None:
    """The checks above are not vacuous: a schema that refers to itself is found."""
    assert has_cycle(Node.model_json_schema())
    assert not has_cycle(TriageExtraction.model_json_schema())


# The roles' own caps, one reply per keyword that the wire schema no longer states. Each reply
# breaks a bound and is refused by validation; none reaches the role as an answer.
BREAKS: dict[str, tuple[type[BaseModel], dict[str, Any]]] = {
    # maxLength: a name over 64 characters
    "maxLength": (
        SkillLearnerOutput,
        {"skills": [{"name": "n" * 65, "about": "a", "body": "b", "turns": ["t1"]}]},
    ),
    # maxItems: two skills where at most one is allowed
    "maxItems": (
        SkillLearnerOutput,
        {
            "skills": [
                {"name": "a", "about": "a", "body": "b", "turns": []},
                {"name": "b", "about": "a", "body": "b", "turns": []},
            ]
        },
    ),
    # maximum: a step due a day after the due date (the planner's offsets are -60..0)
    "maximum": (TaskPlan, {"steps": [{"kind": "research", "due_offset_days": 1}]}),
    # minLength: an empty name
    "minLength": (
        SkillLearnerOutput,
        {"skills": [{"name": "", "about": "a", "body": "b", "turns": []}]},
    ),
}


@pytest.mark.parametrize("keyword", sorted(BREAKS))
async def test_a_bound_the_wire_schema_dropped_is_still_enforced_on_our_side(
    tmp_path: Path, keyword: str
) -> None:
    output, reply = BREAKS[keyword]
    schema = await sent_schema(tmp_path, output)
    assert keyword not in {k for _, k, _ in walk(schema)}  # the provider was not told the bound

    wire = Wire(reply_text(json.dumps(reply)))
    agent: Agent[None, Any] = Agent(
        hosted(tmp_path, wire), output_type=NativeOutput(output), instructions="x", retries=0
    )
    with pytest.raises(UnexpectedModelBehavior):
        await agent.run("hello")
    assert len(wire.requests) == 1  # refused after the one call, not repaired by asking again


async def test_b1_the_per_call_specialist_schema_reaches_the_hosted_provider_with_its_enum(
    tmp_path: Path,
) -> None:
    """H6-b (AD-34): the draft model built per call lists the shown IDs on the hosted path too, in
    the same provider limits as every other role, and the core model's own bounds still apply."""
    ids = tuple(f"evt_{n:032x}" for n in range(20))
    schema = await sent_schema(tmp_path, specialist_draft_model(ids))

    cited = schema["properties"]["source_event_ids"]
    assert cited["items"]["enum"] == list(ids)
    assert not has_cycle(schema)
    assert [(p, k) for p, k, _ in walk(schema) if k in UNSUPPORTED] == []
    assert [p for p, node in objects(schema) if node.get("additionalProperties") is not False] == []
    # the bound the provider is not told is enforced by the model class
    with pytest.raises(ValidationError):
        specialist_draft_model(ids).model_validate(
            {"next_step": "x", "source_event_ids": list(ids[:17])}
        )
