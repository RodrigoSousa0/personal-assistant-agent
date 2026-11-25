"""D1.7d: every production role reaches, on the hosted model class, the typed outcome its existing
`FunctionModel` test asserts.

Each role runs its real entry point over the rig the local tests use. The model is the real
`HostedAnthropicModel` (wire guard, usage file, settings mapping) on a scripted transport
(`hosted_support.Wire`); only the provider's replies are scripted. Nothing reaches a network. A
request the wire guard refuses would surface here as a typed failure instead of the role's result.

`pytest -s` prints one `WIRE` line per role: wire requests and the output mode seen on the wire.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx2
import pytest
from pydantic_ai import models
from pydantic_ai.exceptions import UnexpectedModelBehavior

from pa.agents.chat import ChatOutcome
from pa.agents.hosted_wait import FALLBACK_KEY, WaitReason
from pa.agents.roles import (
    BRIEFER,
    CHAT,
    DIGEST,
    LABELLER,
    OWNER_FACTS,
    SKILL_AUTHOR,
    SKILL_LEARNER,
    SPECIALIST,
    TRIAGE,
)
from pa.channel.briefing import BriefingOutcome
from pa.channel.fallback_text import FALLBACK
from pa.core.clock import VirtualClock
from pa.core.models import (
    JobState,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.db.store import open_store
from pa.memory.digest import DigestKind, Relation, digest_items
from pa.memory.notes import NoteKind
from pa.skills.learning import ReviewStatus
from tests.integration import skill_support as skills
from tests.integration.chat_support import ChatRig, make_rig
from tests.integration.d6_support import World, build_world
from tests.integration.hosted_support import (
    HOST,
    Wire,
    err,
    hosted,
    ok,
    reply_json,
    reply_text,
    reply_tool,
    request_text,
    user_text,
)
from tests.integration.memory_support import MemWorld, build_mem_world
from tests.integration.test_body_retention import (
    ANA,
    NATAL,
    chunk,
    digest,
    scenario,
    triage,
)
from tests.integration.test_body_retention import (
    T0 as MEM_T0,
)
from tests.integration.test_briefing import MORNING, NIGHT, WORKER, due_today, notices
from tests.integration.test_hosted_waits import (
    CASES,
    api_for,
    hosted_rig,
    put_in_force,
)
from tests.integration.test_owner_facts import INTRO, lines, owner_turn, run_pass
from tests.integration.test_run_supervisor import running
from tests.integration.test_runtime_robustness import job_states
from tests.integration.test_skill_learner import (
    GOOD,
    NAME,
    look,
    names,
    one,
    say_all,
)
from tests.integration.test_triage_job import T0 as TRIAGE_T0
from tests.integration.test_triage_job import (
    Linker,
    add,
    answer,
    ctx,
    records,
)
from tests.integration.test_workflow_discovery import SLOTS, good_assignments, offers_of_site_a

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def _allow_model_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)


class OnWire:
    """The `.model` protocol the local rigs' helpers expect, over a hosted model."""

    def __init__(self, model: Any) -> None:
        self.model = model


def wired(model: Any) -> Any:
    """`OnWire` typed as what the local rigs' helpers ask for (they annotate their own doubles)."""
    return OnWire(model)


def seen(role: str, wire: Wire) -> None:
    """The evidence table: role, wire requests, output mode on the wire (`pytest -s`)."""
    print(f"WIRE {role}: requests={len(wire.requests)} modes={wire.modes()}")  # noqa: T201


def assert_wire(wire: Wire, caps: int | list[int], *, requests: int | None = None) -> None:
    """Item 2: host and path, thinking disabled, no temperature, the role card's `max_tokens`,
    and one wire request per model call (`requests`, the calls the role made)."""
    if requests is not None:
        assert len(wire.requests) == requests, wire.modes()
    expected = caps if isinstance(caps, list) else [caps] * len(wire.requests)
    assert len(expected) == len(wire.requests)
    for request, body, cap in zip(wire.requests, wire.bodies(), expected, strict=True):
        assert request.method == "POST" and request.url.scheme == "https"
        assert request.url.host == HOST and request.url.path == "/v1/messages"
        assert body["thinking"] == {"type": "disabled"}
        assert "temperature" not in body and body.get("stream", False) is False
        assert body["max_tokens"] == cap
        assert body["model"] == "claude-haiku-5-5"


# --- fixtures -------------------------------------------------------------------------------


@pytest.fixture
def chat_rig(tmp_path: Path) -> Iterator[ChatRig]:
    made = make_rig(tmp_path)
    yield made
    made.world.store.close()


@pytest.fixture
def mem(tmp_path: Path) -> Iterator[MemWorld]:
    world = build_mem_world(tmp_path, dense=False)
    yield world
    world.store.close()


@pytest.fixture
def brief(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    world.clock.set_wall(MORNING)
    yield world
    world.store.close()


@pytest.fixture
def triage_store(tmp_path: Path) -> Iterator[Any]:
    """The two-owner store of `test_triage_job`, built the same way."""
    from pa.core.ids import ConnectionId
    from pa.core.models import Connection, ConnectionState
    from tests.integration.test_triage_job import OTHER, OWNER

    with open_store(tmp_path / "triage.db") as opened:
        for owner in (OWNER, OTHER):
            opened.connections.register_connection(
                ctx(owner),
                Connection(
                    owner_id=owner,
                    connection_id=ConnectionId(f"conn_{owner}"),
                    provider="fixture",
                    provider_principal="synthetic",
                    state=ConnectionState.ACTIVE,
                    generation=1,
                ),
                TRIAGE_T0,
            )
        yield opened


@pytest.fixture
def skill_world(tmp_path: Path) -> Iterator[skills.World]:
    with open_store(tmp_path / "skills.db") as store:
        built = skills.World(store, VirtualClock(skills.NOW))
        built.add_owner(skills.OWNER_A)
        built.add_owner(skills.OWNER_B)
        yield built


# --- triage ---------------------------------------------------------------------------------


async def run_triage(store: Any, model: Any, clock: VirtualClock, linker: Linker) -> Any:
    from pa.ingest.triage_job import process_triage_jobs

    return await process_triage_jobs(
        ctx(),
        store,
        model,
        linker,
        frozenset({"owner_handle"}),
        clock,
        "triage_worker",
        timedelta(minutes=5),
    )


async def test_triage_on_the_hosted_model_links_the_christmas_reply(
    tmp_path: Path, triage_store: Any
) -> None:
    """Same outcome as `test_christmas_reply_receives_exact_prompt_and_bounded_settings`: one
    call, the tentative `natal` link, and the reported tokens on the run record."""
    clock = VirtualClock(TRIAGE_T0 + timedelta(hours=1))
    add(triage_store, "Vens cá a casa no Natal?")
    wire = Wire(reply_text(answer("none"), input_tokens=400, output_tokens=70))
    await run_triage(triage_store, hosted(tmp_path, wire, clock=clock), clock, Linker())
    add(triage_store, "Sim, depois dos exames. Vejo voos amanhã.", 3, handle="owner_handle")
    wire = Wire(reply_text(answer(), input_tokens=400, output_tokens=70))
    linker = Linker()
    jobs = await run_triage(triage_store, hosted(tmp_path, wire, clock=clock), clock, linker)

    assert jobs[0].state is JobState.SUCCEEDED
    (command,) = linker.commands
    assert (command.state, command.tentative, command.when_key) == ("active", True, "natal")
    assert records(triage_store)[-1].outcome.input_tokens == 400
    assert records(triage_store)[-1].outcome.output_tokens == 70
    # The prompt the model got is the one the local model gets: the quoted messages are in it.
    assert "Sim, depois dos exames" in user_text(wire.requests[0])
    assert_wire(wire, TRIAGE.max_output_tokens, requests=1)
    assert wire.modes() == ["schema+auto"]
    seen("triage", wire)


# --- digest ---------------------------------------------------------------------------------


def digest_reply(request: httpx2.Request) -> httpx2.Response:
    return reply_json({"items": [ANA, NATAL] if "Ana" in user_text(request) else []})


async def test_digest_on_the_hosted_model_keeps_only_the_information(
    tmp_path: Path, mem: MemWorld
) -> None:
    """Same outcome as the body-retention acceptance path: the person and the plan are kept,
    each with the message it came from, one wire request per window."""
    first, _, _ = scenario(mem)
    wire = Wire(digest_reply)
    model = hosted(tmp_path, wire, clock=mem.chat.clock)
    triage(mem, MEM_T0 + timedelta(hours=1))
    await digest(mem, wired(model))
    chunk(mem)

    people = digest_items(mem.store, mem.ctx, kinds={DigestKind.PERSON})
    assert [(p.text, p.relation) for p in people] == [("Ana", Relation.FAMILY)]
    assert people[0].derived_from == (first,)
    (plan,) = digest_items(mem.store, mem.ctx, kinds={DigestKind.PLAN})
    assert (plan.text, plan.when, plan.with_whom) == ("Natal em Lisboa", "no Natal", "Ana")
    assert_wire(wire, DIGEST.max_output_tokens)
    assert len(wire.requests) == 2 and set(wire.modes()) == {"schema+auto"}  # two windows
    seen("digest", wire)


# --- owner facts ----------------------------------------------------------------------------


async def test_owner_facts_on_the_hosted_model_save_the_introduction(
    tmp_path: Path, chat_rig: ChatRig
) -> None:
    """Same outcome as `test_an_introduction_with_zero_chat_tool_calls_still_yields_profile_...`."""
    await owner_turn(chat_rig, "Hi, I am Sam, 31, and I study design.", "Hello Sam.")
    wire = Wire(reply_json(INTRO))
    done = await run_pass(chat_rig, wired(hosted(tmp_path, wire, clock=chat_rig.clock)))

    assert done.worked and done.saved == 3
    assert lines(chat_rig, NoteKind.PROFILE) == [
        "The owner's name is Sam Example",
        "The owner is 31 years old",
        "The owner studies design",
    ]
    assert "I study design" in user_text(wire.requests[0])
    assert_wire(wire, OWNER_FACTS.max_output_tokens, requests=1)
    assert wire.modes() == ["schema+auto"]
    seen("owner_facts", wire)


# --- skill learner --------------------------------------------------------------------------


async def test_skill_learner_on_the_hosted_model_stores_one_skill(
    tmp_path: Path, chat_rig: ChatRig
) -> None:
    """Same outcome as `test_three_similar_turns_store_one_skill_with_history_and_derived_from`."""
    say_all(chat_rig)
    wire = Wire(reply_json(one(GOOD)))
    done = await look(chat_rig, wired(hosted(tmp_path, wire, clock=chat_rig.clock)))

    assert done.reason == "stored" and done.learned is not None
    assert names(chat_rig) == [NAME]
    assert_wire(wire, SKILL_LEARNER.max_output_tokens, requests=1)
    assert wire.modes() == ["schema+auto"]
    seen("skill_learner", wire)


# --- skill candidate ------------------------------------------------------------------------


async def test_skill_candidate_on_the_hosted_model_is_an_inactive_candidate_built_by_code(
    tmp_path: Path, skill_world: skills.World
) -> None:
    """Same outcome as `test_the_generator_stores_an_inactive_candidate_built_by_code`."""
    from tests.integration.test_skill_learning import prepare

    parent, timing, _ = prepare(skill_world, skills.OWNER_A)
    fact_id = timing.receipt.fact.fact_id
    wire = Wire(reply_text(skills.draft_json(cited=[fact_id, "fact_not_in_input"])))
    model = hosted(tmp_path, wire, clock=skill_world.clock)
    outcome = await skill_world.learning.process_next_review(
        skills.worker_ctx(skills.OWNER_A), model, "worker_one"
    )

    assert outcome.status is ReviewStatus.CANDIDATE and outcome.model_calls == 1
    assert outcome.name == skills.SKILL and outcome.version is not None
    stored = skill_world.registry.get_version(
        skills.fixture_ctx(skills.OWNER_A), skills.SKILL, outcome.version
    )
    assert stored is not None and stored.state.value == "candidate"
    assert stored.manifest.required_capabilities == ()
    (parameter,) = stored.manifest.parameters
    assert parameter.source_fact_id == fact_id  # the invented citation was dropped by code
    assert parent.manifest.family == stored.manifest.family
    assert_wire(wire, SKILL_AUTHOR.max_output_tokens, requests=1)
    assert wire.modes() == ["schema+auto"]
    seen("skill_candidate", wire)


# --- workflow labeller ----------------------------------------------------------------------


def label_reply(request: httpx2.Request) -> httpx2.Response:
    return reply_json({"assignments": good_assignments(user_text(request))})


async def test_the_labeller_on_the_hosted_model_chooses_one_offered_id_per_slot(
    tmp_path: Path,
) -> None:
    """Same outcome as `test_a_good_labeller_chooses_one_offered_id_per_slot`."""
    from pa.workflows.distill import LabelSession
    from pa.workflows.model import FLIGHT_FIELDS
    from pa.workflows.trace import LabelKind

    clock = VirtualClock(MEM_T0)
    wire = Wire(label_reply)
    session = LabelSession(hosted(tmp_path, wire, clock=clock), clock)
    chosen = await session.label(LabelKind.RECORDS, SLOTS, offers_of_site_a())

    offered = {o.element_id for o in offers_of_site_a()}
    assert set(chosen) == FLIGHT_FIELDS and set(chosen.values()) <= offered
    assert len(set(chosen.values())) == len(chosen)
    assert session.usage.calls == 1
    assert_wire(wire, LABELLER.max_output_tokens, requests=1)
    assert wire.modes() == ["schema+auto"]
    seen("labeller", wire)


# --- briefing -------------------------------------------------------------------------------


async def test_the_briefing_on_the_hosted_model_goes_out_in_the_models_words(
    tmp_path: Path, brief: World
) -> None:
    """Same outcome as `test_the_briefing_is_one_message_in_the_models_words_and_goes_out_once`."""
    from pa.channel.briefing import deliver_briefing

    due_today(brief)
    text: list[str] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        # A faithful model repeats the handles and times of the digest it was given (a task is
        # named by its short handle since the merge with main, as in `test_briefing.Scripted`).
        facts = re.findall(r"#[0-9a-f]{6,8}\b|act_\w+|\b\d\d:\d\d\b", user_text(request))
        text.append(" ".join(["Good morning. One bill is due today.", *dict.fromkeys(facts)]))
        return reply_text(text[0])

    wire = Wire(reply)
    model = hosted(tmp_path, wire, clock=brief.clock)
    report = await deliver_briefing(
        WORKER, brief.store, brief.channel, brief.clock, quiet=NIGHT, model=model
    )

    assert (report.outcome, report.used_model) == (BriefingOutcome.SENT, True)
    assert notices(brief) == [text[0]]
    assert "Due today:" in user_text(wire.requests[0])
    assert_wire(wire, BRIEFER.max_output_tokens, requests=1)
    assert wire.modes() == ["text+auto"]  # plain text out: no schema on the wire
    seen("briefing", wire)


# --- chat -----------------------------------------------------------------------------------


async def test_chat_on_the_hosted_model_calls_a_tool_and_answers_from_its_result(
    tmp_path: Path, chat_rig: ChatRig
) -> None:
    """Same outcome as `test_calendar_read_lists_events_with_aliases_and_never_more_than_a_month`:
    one tool round, then the final text, which is the model's own."""
    chat_rig.event(
        "evt_a", "Planning sync", "2026-10-27T09:30:00+01:00", "2026-10-27T10:00:00+01:00"
    )
    wire = Wire(
        reply_tool("calendar_read", {"day": "2026-10-26", "days": 3}),
        reply_text("You have Planning sync on Tuesday."),
    )
    result = await chat_rig.turn(wired(hosted(tmp_path, wire, clock=chat_rig.clock)), "agenda")

    assert result.outcome is ChatOutcome.ANSWERED
    assert result.text == "You have Planning sync on Tuesday."
    assert result.state is not None and result.state.tool_calls == 1
    assert 'E1 2026-10-27 09:30-10:00 "Planning sync"' in request_text(wire.requests[1]).replace(
        '\\"', '"'
    )
    bodies = wire.bodies()
    assert [t["name"] for t in bodies[0]["tools"]]  # the chat tools went over the wire
    assert_wire(wire, CHAT.max_output_tokens, requests=2)
    assert wire.modes() == ["text+auto", "text+auto"]
    seen("chat", wire)


# --- specialist (run directly by code, AD-37) --------------------------------------------------


def specialist_draft(request: httpx2.Request) -> httpx2.Response:
    """The final draft cites the sources the forced `current_context` read returned."""
    body = json.loads(request.content)
    returned: Any = None
    for message in body["messages"]:
        if isinstance(message["content"], list):
            for block in message["content"]:
                if block.get("type") == "tool_result":
                    returned = block["content"]
    data = returned
    if isinstance(data, list):
        data = "".join(part["text"] for part in data)
    data = json.loads(data) if isinstance(data, str) else data
    if isinstance(data, dict) and "result" in data:
        data = data["result"]
    if isinstance(data, str):
        data = json.loads(data)
    return reply_json(
        {
            "next_step": "Prepare from the observed source.",
            "source_event_ids": [item["id"] for item in data["sources"]],
        }
    )


async def test_the_specialist_on_the_hosted_model_reads_first_and_then_drafts(
    tmp_path: Path,
) -> None:
    """Same outcome as `test_native_output_cannot_skip_the_code_required_context_read`: the read
    is forced, only the final draft carries the schema, and the called tools are `current_context`
    alone. No request offers `ask_specialist`: code routes straight to the specialist."""
    from pa.agents.runtime import NextStepService
    from pa.ops.d5_fixture import FIXTURE_NOW, seed_d5_workflow

    path = tmp_path / "required.db"
    handoff = await seed_d5_workflow(path)
    ctx_ = issue_trusted_context(handoff.owner_id, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    wire = Wire(reply_tool("current_context", call_id="toolu_b"), specialist_draft)
    clock = VirtualClock(FIXTURE_NOW)
    with open_store(path) as store:
        output = await NextStepService(store, clock, hosted(tmp_path, wire, clock=clock)).prepare(
            ctx_, handoff
        )

    assert output.trace.called_tools == ("current_context",)
    # "any" with exactly one tool on offer is a forced call of that tool: the read first, then the
    # draft under the schema with tool use closed.
    offered = [[t["name"] for t in b.get("tools", [])] for b in wire.bodies()]
    assert offered == [["current_context"], ["current_context"]]
    assert wire.modes() == ["text+forced:any", "schema+none"]
    assert_wire(wire, [SPECIALIST.max_output_tokens] * 2, requests=2)
    assert output.trace.orchestrator_calls == 0 and output.trace.specialist_calls == 2
    seen("specialist", wire)


# --- planner (AD-37 section 3) -------------------------------------------------------------------


async def test_the_planner_on_the_hosted_model_reaches_the_same_typed_outcome(
    tmp_path: Path,
) -> None:
    """Same outcome as `test_planner_role.py`: one call under the `TaskPlan` schema, tool use
    closed, the planner steps written, one `plan-v1` run, and the request counted and recorded.
    An invalid answer is the same typed failure after the one request, with no repair."""
    from pa.agents.handoff import request_key
    from pa.agents.planner import PLAN_PROMPT_VERSION, run_planner
    from pa.agents.request_guard import INPUT_LIMIT
    from pa.agents.roles import PLANNER
    from pa.core.models import RunStatus, StepKind, StepOrigin
    from pa.db.runs import RunRepository
    from tests.integration.test_planner_role import (
        INJECTED_TITLE,
        VALID,
        make_task,
        open_rig_store,
        publication_for,
        steps_of,
    )
    from tests.integration.test_planner_role import (
        ctx as owner_ctx,
    )

    with closing_store(open_rig_store(tmp_path / "plan.db")) as store:
        task = make_task(store, title=INJECTED_TITLE)
        clock = VirtualClock(MEM_T0)
        wire = Wire(reply_text(VALID))
        run = await run_planner(
            store,
            clock,
            hosted(tmp_path, wire, clock=clock),
            owner_ctx(),
            task,
            publication_for(task),
            request_key(task, 1),
        )

        assert run is not None and run.status is RunStatus.COMPLETED and run.steps_added == 3
        assert_wire(wire, PLANNER.max_output_tokens, requests=1)
        assert wire.modes() == ["schema+auto"]  # a tool-free role: no tool_choice on the wire
        assert all("tool_choice" not in body and "tools" not in body for body in wire.bodies())
        assert [s.kind for s in steps_of(store, task)] == [
            StepKind.RESEARCH,
            StepKind.BOOK,
            StepKind.CONFIRM,
        ]
        assert all(
            s.origin is StepOrigin.PLANNER and s.label is None for s in steps_of(store, task)
        )
        # the episode's request accounting gains exactly one entry, and it is inside the cap
        assert len(run.accounting) == 1
        assert 0 < run.accounting[0].estimated_input_tokens <= INPUT_LIMIT
        assert "pay step" not in request_text(wire.requests[0])
        (outcome,) = [
            r.outcome
            for r in RunRepository(store.db).list_runs(owner_ctx())
            if r.outcome.prompt_version == PLAN_PROMPT_VERSION
        ]
        assert outcome.status is RunStatus.COMPLETED and outcome.model_calls == 1
        seen("planner", wire)

        # an invalid answer: the same typed failure, one request, no second try
        second = make_task(store, message="m2", title="Another task")
        bad = Wire(reply_text("not json"))
        failed = await run_planner(
            store,
            clock,
            hosted(tmp_path, bad, clock=clock),
            owner_ctx(),
            second,
            publication_for(second),
            request_key(second, 1),
        )
        assert failed is not None and failed.status is RunStatus.FAILED
        assert failed.failure is not None
        assert failed.failure.category.value == "verifier_failed"
        assert len(bad.requests) == 1 and steps_of(store, second) == ()


def closing_store(store: Any) -> Any:
    from contextlib import closing

    return closing(store)


# --- item 4: failure parity ------------------------------------------------------------------


@pytest.fixture
def no_local_model(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A failed hosted call never becomes a local one (AD-34 section 2): the local model class
    and its builder are trapped, and the test reads the trap after the run."""
    from pa.agents import llm

    trapped: list[str] = []

    async def request(*args: Any, **kwargs: Any) -> Any:
        trapped.append("request")
        raise AssertionError("the local model was called")

    def build(*args: Any, **kwargs: Any) -> Any:
        trapped.append("build")
        raise AssertionError("the local model was built")

    monkeypatch.setattr(llm._AdmittedOllamaModel, "request", request)  # pyright: ignore[reportPrivateUsage] - the trap
    monkeypatch.setattr(llm, "build_local_model", build)
    return trapped


def local_failing(error: Exception) -> Any:
    """A local-style model whose every call fails the way a failing local model does."""
    from pydantic_ai.messages import ModelMessage, ModelResponse
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise error

    return FunctionModel(
        respond,
        model_name="synthetic-local",
        profile={"supports_thinking": True, "supports_json_schema_output": True},
    )


def refusal() -> httpx2.Response:
    return ok(content=[{"type": "text", "text": "I cannot help with that."}], stop="refusal")


def failing_wire(kind: str) -> Wire:
    return Wire(err(500, "api_error") if kind == "http_500" else refusal())


@pytest.mark.parametrize("failure", ["http_500", "refusal"])
@pytest.mark.parametrize("provider", ["local", "hosted"])
async def test_a_failing_hosted_model_ends_a_triage_job_as_a_failing_local_one_does(
    tmp_path: Path, triage_store: Any, no_local_model: list[str], failure: str, provider: str
) -> None:
    """Item 4, triage: the same job state and failure category from a failing local model and
    from the hosted one, one call charged, and the hosted model asked once. A 500 is a model
    that raises an HTTP error; a refusal has no local twin, so its reference is an answer the
    schema rejects (the local model is then asked for repairs, the hosted one is not: a refusal
    is not content, and re-asking a model that said no spends money for nothing)."""
    from pydantic_ai.exceptions import ModelHTTPError

    from pa.db.runs import EpisodeRepository

    clock = VirtualClock(TRIAGE_T0 + timedelta(hours=1))
    add(triage_store, "Sim Natal", handle="owner_handle")
    wire = failing_wire(failure)
    if provider == "hosted":
        model: Any = hosted(tmp_path, wire, clock=clock)
    elif failure == "http_500":
        model = local_failing(ModelHTTPError(500, "synthetic-local", body=None))
    else:
        model = local_failing(UnexpectedModelBehavior("not the schema"))
    jobs = await run_triage(triage_store, model, clock, Linker())
    record = records(triage_store)[0]
    budget = EpisodeRepository(triage_store.db).get(ctx(), record.outcome.episode_id)

    category = "source_unavailable" if failure == "http_500" else "verifier_failed"
    assert jobs[0].state is JobState.FAILED
    assert record.outcome.failure is not None and record.outcome.failure.category == category
    assert budget is not None and budget.calls_used >= 1
    if provider == "hosted":
        assert budget.calls_used == 1 and len(wire.requests) == 1
        seen(f"triage {failure}", wire)
    assert no_local_model == []


@pytest.mark.parametrize("failure", ["http_500", "refusal"])
async def test_a_failing_hosted_model_ends_a_chat_turn_as_a_failing_local_one_does(
    tmp_path: Path, chat_rig: ChatRig, no_local_model: list[str], failure: str
) -> None:
    """Item 4, chat: the owner sees the same outcome and the same words from a failing local
    model and from the hosted one, after one wire request. A 500 is an HTTP error; the refusal's
    local twin is an answer the framework cannot use."""
    from pydantic_ai.exceptions import ModelHTTPError

    twin: Any = (
        local_failing(ModelHTTPError(500, "synthetic-local", body=None))
        if failure == "http_500"
        else local_failing(UnexpectedModelBehavior("unusable"))
    )
    reference = await chat_rig.turn(wired(twin), "hello")
    wire = failing_wire(failure)
    result = await chat_rig.turn(wired(hosted(tmp_path, wire, clock=chat_rig.clock)), "hello again")

    assert result.outcome is reference.outcome
    assert result.text == reference.text
    assert result.outcome in {ChatOutcome.MODEL_UNAVAILABLE, ChatOutcome.UNRELIABLE}
    assert len(wire.requests) == 1 and no_local_model == []
    seen(f"chat {failure}", wire)


# --- item 5: wait parity through the supervisor -----------------------------------------------

WAITS = [
    WaitReason.RATE_PAUSE,
    WaitReason.MONTHLY_BUDGET,
    WaitReason.DAILY_CAP,
    WaitReason.NO_KEY,
]


@pytest.mark.parametrize("reason", WAITS)
async def test_a_hosted_wait_leaves_every_triage_window_pending_and_they_run_when_it_ends(
    tmp_path: Path, reason: WaitReason
) -> None:
    """Item 5, triage, end to end through the supervisor: no window leased, no attempt spent, no
    request after the reason is in force (a 429 itself is the one request), the status names the
    reason; when it ends, the same windows are read."""
    case = CASES[reason]
    api = api_for(reason)
    keys: list[str | None] = [None]
    rig, vt, model = hosted_rig(tmp_path, lambda vt: case.build(tmp_path, api, vt, keys))
    await put_in_force(case, model)
    learned = len(api.requests)
    async with running(rig.supervisor()) as sup:
        await vt.run_for(timedelta(minutes=5))
        jobs = [j for j in sup.store.jobs.list_jobs(sup.ctx) if j.kind.value == "triage_window"]
        line = next(x for x in sup.health.status_lines() if x.startswith("triage:"))
        assert job_states(sup) == ["pending"] * 4
        assert all(j.attempt == 0 and j.lease_owner is None for j in jobs)
        assert len(api.requests) == learned  # the drain asked the provider nothing
        assert learned <= (6 if reason is WaitReason.DAILY_CAP else 1)  # the cap's own six calls
        assert line == f"triage: waiting for the Claude API: {reason.value}"
        await case.end(tmp_path, vt, keys)
        if reason is WaitReason.DAILY_CAP:
            await vt.fast_forward(timedelta(hours=23))
        await vt.run_for(timedelta(hours=1, minutes=30))
        assert job_states(sup) == ["succeeded"] * 4
    assert len(api.requests) == learned + 4  # each window read once


class ClockProxy:
    """The supervisor's clock, known only after the rig is built; the model needs it earlier."""

    def __init__(self) -> None:
        self.target: Any = None

    def __getattr__(self, name: str) -> Any:
        return getattr(self.target, name)


class Built:
    """The `.build()` protocol of `test_ask_john.queue_rig`, around a model built beforehand."""

    def __init__(self, model: Any) -> None:
        self._model = model

    def build(self) -> Any:
        return self._model


@pytest.mark.parametrize("reason", WAITS)
async def test_a_hosted_wait_gives_the_owner_the_sentence_for_its_reason_in_chat(
    tmp_path: Path, reason: WaitReason
) -> None:
    """Item 5, chat, end to end through the supervisor: the owner's question gets the one
    sentence for the reason (not "that took too long"), the model asked the provider nothing more
    once the reason held, the triage windows of the same model stay pending with no attempt spent,
    and when the reason ends they are read."""
    from tests.integration.test_ask_john import QUESTION, queue_rig, submit

    case = CASES[reason]
    api = api_for(reason)
    keys: list[str | None] = [None]
    proxy = ClockProxy()
    model = case.build(tmp_path, api, cast(Any, SimpleNamespace(clock=proxy)), keys)
    q = queue_rig(tmp_path, cast(Any, Built(model)))
    proxy.target = q.rig.vt.clock
    await put_in_force(case, model)
    learned = len(api.requests)
    async with running(q.rig.supervisor()) as sup:
        submit(sup, QUESTION, "q1")
        await q.rig.vt.run_for(timedelta(minutes=5))
        sent = [r.text for r in q.channel.adapter.log]
        jobs = [j for j in sup.store.jobs.list_jobs(sup.ctx) if j.kind.value == "triage_window"]
        assert [j.state.value for j in jobs] == ["pending"] * len(jobs) and jobs
        assert all(j.attempt == 0 and j.lease_owner is None for j in jobs)
        assert len(api.requests) == learned
        sentence = FALLBACK["en"][FALLBACK_KEY[reason]].replace("`", "")
        assert [t.replace("`", "") for t in sent] == [sentence], sent
        assert FALLBACK["en"]["budget"] not in sent[0]  # never "that took too long"
        await case.end(tmp_path, q.rig.vt, keys)
        if reason is WaitReason.DAILY_CAP:
            await q.rig.vt.fast_forward(timedelta(hours=23))
        await q.rig.vt.run_for(timedelta(hours=1, minutes=30))
        states = [
            j.state.value
            for j in sup.store.jobs.list_jobs(sup.ctx)
            if j.kind.value == "triage_window"
        ]
        assert states == ["succeeded"] * len(states)


# --- background passes: an outage gives the work back, as a failing local model does ----------


@pytest.mark.parametrize("provider", ["local", "hosted"])
async def test_a_hosted_outage_gives_the_owner_facts_message_back(
    tmp_path: Path, chat_rig: ChatRig, provider: str
) -> None:
    """Found by this slice: the pass catches the model library's error class (what a failing
    local model raises), and the hosted model raised a `PaError` that went past it, ending the
    pass with an exception and leaving the message marked as attempted for ever. The same 500
    must leave the message pending and report the model as unavailable, on both providers."""
    from pydantic_ai.exceptions import ModelHTTPError

    await owner_turn(chat_rig, "Hi, I am Sam, 31, and I study design.", "Hello Sam.")
    wire = Wire(err(500, "api_error"))
    model: Any = (
        hosted(tmp_path, wire, clock=chat_rig.clock)
        if provider == "hosted"
        else local_failing(ModelHTTPError(500, "synthetic-local", body=None))
    )
    done = await run_pass(chat_rig, wired(model))

    assert (done.worked, done.unavailable) == (False, True)
    pending = chat_rig.log.facts_pending(
        chat_rig.ctx, since=chat_rig.clock.now() - timedelta(days=1)
    )
    assert len(pending) == 1  # asked again on the next pass, not lost
    assert chat_rig.notes.list(chat_rig.ctx) == ()
    if provider == "hosted":
        assert len(wire.requests) == 1


@pytest.mark.parametrize("provider", ["local", "hosted"])
async def test_a_hosted_outage_gives_the_skill_learner_look_back(
    tmp_path: Path, chat_rig: ChatRig, provider: str
) -> None:
    """The same defect in the learner: an outage is `unavailable` and the look is not spent."""
    from pydantic_ai.exceptions import ModelHTTPError

    say_all(chat_rig)
    wire = Wire(err(500, "api_error"))
    model: Any = (
        hosted(tmp_path, wire, clock=chat_rig.clock)
        if provider == "hosted"
        else local_failing(ModelHTTPError(500, "synthetic-local", body=None))
    )
    done = await look(chat_rig, wired(model))

    assert done.reason == "unavailable" and done.unavailable
    assert names(chat_rig) == []
    if provider == "hosted":
        assert len(wire.requests) == 1
