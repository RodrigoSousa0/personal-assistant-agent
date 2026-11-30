"""H6-b: the specialist cites what it was shown.

The draft call's output schema lists the shown event IDs as an `enum` on the items of
`source_event_ids` (b1), the request budget counts that schema (b2), and a refused citation says
how in three counts and nothing else (b4). b3 (Ollama honours `items.enum`) is the orchestrator's
local-model check and is not run here. Every test names its item. Synthetic data only.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pa.agents import runtime
from pa.agents.request_guard import INPUT_LIMIT
from pa.agents.roles import SPECIALIST
from pa.agents.runtime import NextStepService, specialist_draft_model
from pa.core.clock import VirtualClock
from pa.core.models import RuntimeMode, SpecialistDraft, TrustedChannel, issue_trusted_context
from pa.core.results import ErrorCategory, PaError
from pa.db.store import open_store
from pa.ops.d5_fixture import FIXTURE_NOW, seed_d5_workflow
from tests.integration.test_procedure_injection import Recorder, rig, wire_estimates

pytestmark = pytest.mark.anyio

SENTINEL_ID = "evt_SENTINEL_ID_never_in_a_message"
SENTINEL_TEXT = "SENTINEL-TEXT-never-in-a-message"
COUNTS = re.compile(r"\(cited (\d+), shown (\d+), both (\d+)\)$")
# The core model's schema, pinned byte for byte: the per-call model must not change it.
SPECIALIST_DRAFT_SCHEMA = {
    "additionalProperties": False,
    "description": (
        "Untrusted explanation only; code supplies slots, observed offers and authority."
    ),
    "properties": {
        "next_step": {"maxLength": 800, "minLength": 1, "title": "Next Step", "type": "string"},
        "source_event_ids": {
            "items": {"type": "string"},
            "maxItems": 16,
            "title": "Source Event Ids",
            "type": "array",
        },
        "unknown": {
            "default": [],
            "items": {"maxLength": 100, "type": "string"},
            "maxItems": 8,
            "title": "Unknown",
            "type": "array",
        },
    },
    "required": ["next_step", "source_event_ids"],
    "title": "SpecialistDraft",
    "type": "object",
}

Cite = Callable[[list[str]], list[str]]


class Scripted:
    """A specialist that reads once, then answers with `cite(enum)` and keeps what it saw."""

    def __init__(self, cite: Cite, next_step: str = "Prepare from the observed source.") -> None:
        self.cite = cite
        self.next_step = next_step
        self.schemas: list[dict[str, Any]] = []
        self.calls = 0

    def answer(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        self.calls += 1
        settings = dict(info.model_settings or {})
        returns = [p for m in messages for p in m.parts if isinstance(p, ToolReturnPart)]
        if not returns and settings.get("tool_choice") == ["current_context"]:
            return ModelResponse(parts=[ToolCallPart("current_context", {}, "context")])
        output = info.model_request_parameters.output_object
        assert output is not None
        self.schemas.append(output.json_schema)
        enum = output.json_schema["properties"]["source_event_ids"]["items"]["enum"]
        body = {"next_step": self.next_step, "source_event_ids": self.cite(list(enum))}
        return ModelResponse(parts=[TextPart(json.dumps(body))])

    def model(self) -> FunctionModel:
        return FunctionModel(
            self.answer, profile={"supports_json_schema_output": True, "supports_thinking": True}
        )


async def prepare(tmp_path: Path, scripted: Scripted, *, name: str = "cite") -> Any:
    h = await seed_d5_workflow(tmp_path / f"{name}.db")
    ctx = issue_trusted_context(h.owner_id, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    with open_store(tmp_path / f"{name}.db") as store:
        service = NextStepService(store, VirtualClock(FIXTURE_NOW), scripted.model())
        return await service.prepare(ctx, h)


def spy_shown(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    """What `_shown_source_ids` returned for each preparation."""
    seen: list[tuple[str, ...]] = []
    real = runtime._shown_source_ids

    def spy(*args: Any, **kwargs: Any) -> tuple[str, ...]:
        shown = real(*args, **kwargs)
        seen.append(shown)
        return shown

    monkeypatch.setattr(runtime, "_shown_source_ids", spy)
    return seen


def fixed_shown(monkeypatch: pytest.MonkeyPatch, count: int) -> tuple[str, ...]:
    """`count` shown IDs: the real ones first, synthetic ones after (to reach the worst case)."""
    real = runtime._shown_source_ids
    extra = tuple(f"evt_{n:032x}" for n in range(count))

    def pad(*args: Any, **kwargs: Any) -> tuple[str, ...]:
        shown = real(*args, **kwargs)
        return (*shown, *(e for e in extra if e not in shown))[:count]

    monkeypatch.setattr(runtime, "_shown_source_ids", pad)
    return extra


# --- b1: the schema lists the shown IDs ------------------------------------------------------


def test_b1_the_core_draft_schema_is_unchanged_and_the_per_call_one_differs_only_by_the_enum() -> (
    None
):
    assert SpecialistDraft.model_json_schema() == SPECIALIST_DRAFT_SCHEMA
    ids = ("evt_a", "evt_b")
    per_call = specialist_draft_model(ids).model_json_schema()
    assert per_call["properties"]["source_event_ids"]["items"] == {
        "type": "string",
        "enum": ["evt_a", "evt_b"],
    }
    per_call["properties"]["source_event_ids"]["items"] = {"type": "string"}
    assert per_call == SPECIALIST_DRAFT_SCHEMA
    assert specialist_draft_model.__module__ == "pa.agents.runtime"
    assert SpecialistDraft.model_json_schema() == SPECIALIST_DRAFT_SCHEMA  # no leak into core


def test_b1_the_enum_is_deduplicated_in_order_and_does_not_leak_between_calls() -> None:
    first = specialist_draft_model(("evt_c", "evt_a", "evt_c", "evt_b"))
    second = specialist_draft_model(("evt_z",))

    def enum(model: Any) -> list[str]:
        return model.model_json_schema()["properties"]["source_event_ids"]["items"]["enum"]

    assert enum(first) == ["evt_c", "evt_a", "evt_b"]
    assert enum(second) == ["evt_z"]
    assert enum(first) == ["evt_c", "evt_a", "evt_b"]  # building the second changed nothing


def test_b1_with_20_shown_ids_the_cap_stays_16_and_python_stays_lenient() -> None:
    ids = tuple(f"evt_{n:032x}" for n in range(20))
    model = specialist_draft_model(ids)
    schema = model.model_json_schema()["properties"]["source_event_ids"]
    assert (
        schema["maxItems"]
        == 16
        == SpecialistDraft.model_json_schema()["properties"]["source_event_ids"]["maxItems"]
    )
    assert len(schema["items"]["enum"]) == 20
    model.model_validate({"next_step": "x", "source_event_ids": list(ids[:16])})
    with pytest.raises(ValidationError):
        model.model_validate({"next_step": "x", "source_event_ids": list(ids[:17])})
    # plain str items: an ID outside the enum is the gate's to refuse, not the model class's
    model.model_validate({"next_step": "x", "source_event_ids": ["evt_not_listed"]})


def test_b1_an_empty_shown_set_has_no_schema() -> None:
    with pytest.raises(PaError) as caught:
        specialist_draft_model(())
    assert caught.value.category is ErrorCategory.INVALID_INPUT


async def test_b1_the_final_call_sees_exactly_the_shown_ids_and_citing_them_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown_log = spy_shown(monkeypatch)
    scripted = Scripted(lambda enum: enum)
    await prepare(tmp_path, scripted)
    assert len(scripted.schemas) == 1  # only the native, final call carries the enum
    enum = scripted.schemas[0]["properties"]["source_event_ids"]["items"]["enum"]
    assert enum == list(shown_log[0])  # exactly the shown set, in the code's stable order
    assert len(enum) == len(set(enum)) >= 1
    # every value is a real stored event ID (the `evt_` form code allocates)
    assert all(re.fullmatch(r"evt_[0-9a-f]{32}", value) for value in enum)
    SpecialistDraft.model_validate({"next_step": "x", "source_event_ids": enum[:16]})


async def test_b1_the_enum_does_not_leak_from_one_preparation_to_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = Scripted(lambda enum: enum[:1]), Scripted(lambda enum: enum)
    with monkeypatch.context() as scope:
        padded = fixed_shown(scope, 3)
        await prepare(tmp_path, first, name="one")
    await prepare(tmp_path, second, name="two")
    one = first.schemas[0]["properties"]["source_event_ids"]["items"]["enum"]
    two = second.schemas[0]["properties"]["source_event_ids"]["items"]["enum"]
    assert len(one) == 3 and set(padded) & set(one)
    assert len(two) == 1 and not set(two) & set(padded)


@pytest.mark.parametrize(
    "cite",
    [
        pytest.param(lambda enum: [SENTINEL_ID], id="unshown"),
        pytest.param(lambda enum: [], id="empty"),
        pytest.param(lambda enum: [*enum, SENTINEL_ID], id="mixed"),
    ],
)
async def test_b1_a_model_that_ignores_the_schema_still_meets_the_gate(
    tmp_path: Path, cite: Cite
) -> None:
    scripted = Scripted(cite)
    with pytest.raises(PaError) as caught:
        await prepare(tmp_path, scripted)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert scripted.schemas  # the enum was offered; the model disregarded it
    assert "specialist cited unavailable evidence" in str(caught.value)


async def test_b1_an_empty_shown_set_is_refused_before_any_model_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime, "_shown_source_ids", lambda *a, **k: ())
    scripted = Scripted(lambda enum: enum)
    with pytest.raises(PaError) as caught:
        await prepare(tmp_path, scripted)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert scripted.calls == 0


async def test_b1_with_20_shown_ids_a_17_id_citation_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixed_shown(monkeypatch, 20)
    scripted = Scripted(lambda enum: enum[:17])
    with pytest.raises(PaError) as caught:
        await prepare(tmp_path, scripted)
    # the wire model's own cap rejects it, as SpecialistDraft's did: the draft never exists
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    schema = scripted.schemas[0]["properties"]["source_event_ids"]
    assert schema["maxItems"] == 16 and len(schema["items"]["enum"]) == 20


async def test_b1_with_20_shown_ids_a_16_id_citation_is_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixed_shown(monkeypatch, 20)
    await prepare(tmp_path, Scripted(lambda enum: enum[:16]))


# --- b2: the budget counts the schema --------------------------------------------------------


def test_b2_the_prompt_version_changed_with_the_request() -> None:
    assert SPECIALIST.prompt_version == "specialist-v2"


def test_b2_the_enum_bytes_grow_with_the_shown_ids() -> None:
    small = runtime._schema_bytes(specialist_draft_model(("evt_a",)))
    big = runtime._schema_bytes(specialist_draft_model(tuple(f"evt_{n:032x}" for n in range(20))))
    assert big - small >= 19 * 36  # 19 more 36-character IDs, each at least once
    assert small >= runtime._schema_bytes(SpecialistDraft)


async def test_b2_the_worst_case_request_fits_the_wire_guard_and_leaves_the_reserve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """20 shown IDs, the heaviest enum: every call of the run, replayed through the production
    request hook, is within the cap, and the pre-check's reserve is still spare."""
    fixed_shown(monkeypatch, 20)
    async with rig(tmp_path) as r:
        recorder = Recorder()
        await r.service(recorder).prepare(r.ctx, r.handoff)
        estimates = await wire_estimates(recorder)  # raises if any call is over the cap
    final = recorder.calls[-1][1].model_request_parameters.output_object
    assert final is not None
    enum = final.json_schema["properties"]["source_event_ids"]["items"]["enum"]
    assert len(enum) == 20
    assert max(estimates) <= INPUT_LIMIT
    assert INPUT_LIMIT - max(estimates) >= runtime._REQUEST_RESERVE


async def test_b2_the_pre_check_admits_nothing_the_wire_guard_would_refuse_with_20_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The edge of the pre-check with the worst-case enum: grow the procedure until the pre-check
    refuses, and replay the largest admitted run through the guard."""
    monkeypatch.setattr(runtime, "MAX_PROCEDURE_BLOCK_BYTES", 100_000)
    fixed_shown(monkeypatch, 20)
    line = "- read the deadline and the calendar before choosing\n"
    runs = 0

    async def attempt(lines: int) -> list[int] | None:
        nonlocal runs
        runs += 1
        async with rig(tmp_path, name=f"edge{runs}") as r:
            r.install(body="# Prepare\n\nSteps:\n" + line * lines)
            recorder = Recorder()
            try:
                await r.service(recorder, procedures=r.pinned()).prepare(r.ctx, r.handoff)
            except PaError as refused:
                assert refused.category is ErrorCategory.BUDGET_EXHAUSTED
                assert recorder.calls == []
                return None
            return await wire_estimates(recorder)

    low, high = 1, 200
    assert await attempt(low) is not None and await attempt(high) is None
    while high - low > 1:
        mid = (low + high) // 2
        if await attempt(mid) is None:
            high = mid
        else:
            low = mid
    estimates = await attempt(low)
    assert estimates is not None and max(estimates) <= INPUT_LIMIT


async def test_b2_the_pre_check_counts_the_enum_bytes_in_its_fixed_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The schema is counted, not ignored: the `fixed` bytes the prompt is fitted against grow by
    at least the extra IDs when 20 are listed instead of the one the fixture shows."""
    fixed_seen: list[int] = []
    real = NextStepService._prompt

    def spy(self: NextStepService, ctx: Any, episode_id: Any, procedure: Any, fixed: int) -> Any:
        fixed_seen.append(fixed)
        return real(self, ctx, episode_id, procedure, fixed)

    monkeypatch.setattr(NextStepService, "_prompt", spy)
    shown_log = spy_shown(monkeypatch)
    await prepare(tmp_path, Scripted(lambda enum: enum), name="small")
    small = len(shown_log[0])
    fixed_shown(monkeypatch, 20)
    await prepare(tmp_path, Scripted(lambda enum: enum[:16]), name="big")
    assert len(fixed_seen) == 2
    assert fixed_seen[1] - fixed_seen[0] >= (20 - small) * 36


# --- b4: a refused citation says how -----------------------------------------------------------


def counts_of(error: PaError) -> tuple[int, int, int]:
    found = COUNTS.search(str(error))
    assert found, str(error)
    cited, shown, both = (int(x) for x in found.groups())
    return cited, shown, both


@pytest.mark.parametrize(
    ("label", "cite", "want"),
    [
        ("unshown", lambda enum: [SENTINEL_ID], lambda shown: (1, shown, 0)),
        ("empty", lambda enum: [], lambda shown: (0, shown, 0)),
        ("mixed", lambda enum: [enum[0], SENTINEL_ID], lambda shown: (2, shown, 1)),
    ],
)
async def test_b4_the_refusal_carries_the_three_counts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    label: str,
    cite: Cite,
    want: Callable[[int], tuple[int, int, int]],
) -> None:
    shown_log = spy_shown(monkeypatch)
    with pytest.raises(PaError) as caught:
        await prepare(tmp_path, Scripted(cite), name=label)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert counts_of(caught.value) == want(len(shown_log[0]))


async def test_b4_no_id_or_text_ever_appears_in_the_message(tmp_path: Path) -> None:
    scripted = Scripted(lambda enum: [enum[0], SENTINEL_ID], next_step=SENTINEL_TEXT)
    with pytest.raises(PaError) as caught:
        await prepare(tmp_path, scripted)
    message = caught.value.failure.message
    assert SENTINEL_ID not in str(caught.value) and SENTINEL_TEXT not in str(caught.value)
    assert "evt_" not in message  # no real ID either
    assert not caught.value.owner_visible
    assert re.fullmatch(
        r"specialist cited unavailable evidence \(cited \d+, shown \d+, both \d+\)", message
    )


def test_b4_the_empty_shown_refusal_carries_counts_only() -> None:
    with pytest.raises(PaError) as caught:
        specialist_draft_model(())
    assert counts_of(caught.value) == (0, 0, 0)
