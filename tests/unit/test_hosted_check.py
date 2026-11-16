"""D1.7d items 6 and 7: `john probe claude` on a scripted transport.

The real command code, the real hosted model class and wire guard, and a `MockTransport` for the
provider: no test here reaches the network, and the real API is never called. The prompts, the
role order and the cost statement are the command's own.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import models
from tests.integration.hosted_support import (
    Wire,
    err,
    ok,
    reply_json,
    reply_text,
    reply_tool,
)
from tests.unit.test_hosted_llm import KEY, T0, settings_for

from pa.agents import hosted_llm
from pa.agents.hosted_usage import price_for
from pa.agents.request_guard import INPUT_LIMIT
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
from pa.agents.tokens import Calibration
from pa.app import CLAUDE_PROBE, build_parser
from pa.core.clock import VirtualClock
from pa.core.results import ErrorCategory, PaError
from pa.ops import hosted_check
from pa.ops.config import Settings
from pa.ops.hosted_check import (
    role_cases,
    run_claude_probe,
    run_claude_probe_command,
    usd4,
    worst_case_nano,
)

pytestmark = pytest.mark.anyio

ROLES = [
    "triage",
    "digest",
    "specialist",
    "chat",
    "owner_facts",
    "skill_learner",
    "skill_candidate",
    "labeller",
    "briefing",
]
TRIAGE_ANSWER = {
    "kind": "travel",
    "commitment": "tentative",
    "owner_must_act": True,
    "when_quote": "Natal",
    "destination_quote": None,
    "origin_airport_quote": None,
    "title": "Christmas travel",
}
CANDIDATE = {
    "goal": "Prepare study slots in the morning",
    "steps": ["Read the deadline", "Propose the earliest morning slot"],
    "stop_conditions": ["No legal slot exists"],
    "rationale": "The owner prefers mornings",
    "cited_preference_ids": ["fact_probe_1"],
}
LABELS = {
    "assignments": [
        {"slot": "carrier", "element": "o1"},
        {"slot": "price_minor", "element": "o2"},
    ]
}


def good_replies() -> list[Any]:
    """The provider's replies for the nine roles, in the order of the report (eleven requests)."""
    return [
        reply_json(TRIAGE_ANSWER),
        reply_json({"items": []}),
        reply_tool("_synthetic_context", call_id="toolu_a"),
        reply_json({"next_step": "Prepare the step.", "source_event_ids": ["evt_probe_1"]}),
        reply_tool("_synthetic_clock", call_id="toolu_b"),
        reply_text("It is 09:00 in Brussels."),
        reply_json({"items": []}),
        reply_json({"skills": []}),
        reply_json(CANDIDATE),
        reply_json(LABELS),
        reply_text("Good morning. Pay the invoice obl_probe_1 at 10:00."),
    ]


class Run:
    """One run of the command, with everything it printed and asked recorded in order."""

    def __init__(self, tmp_path: Path, wire: Wire, answer: str = "y", **changes: Any) -> None:
        self.wire = wire
        self.settings = settings_for(tmp_path, **changes)
        self.log: list[str] = []
        self.asked: list[str] = []
        self.answer = answer

    def ask(self, prompt: str) -> str:
        self.log.append(f"ASK {prompt}")
        self.asked.append(prompt)
        return self.answer

    async def go(self, key: str | None = KEY) -> int:
        return await run_claude_probe(
            self.settings,
            ask=self.ask,
            emit=self.log.append,
            key_source=lambda: key,
            transport=self.wire.transport,
            clock=VirtualClock(T0),
            calibration=Calibration(),
        )

    @property
    def text(self) -> str:
        return "\n".join(self.log)


@pytest.fixture(autouse=True)
def _allow_model_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)


@pytest.fixture
def never_built(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    built: list[str] = []

    def build(*args: Any, **kwargs: Any) -> Any:
        built.append("built")
        raise AssertionError("a model was built")

    monkeypatch.setattr(hosted_llm, "build_hosted_model", build)
    return built


# --- item 7: the refusals ---------------------------------------------------------------------


async def test_with_the_default_provider_the_probe_refuses_and_names_the_setting(
    tmp_path: Path, never_built: list[str]
) -> None:
    run = Run(tmp_path, Wire(*good_replies()))
    run.settings = Settings(_env_file=None, data_dir=tmp_path)  # pyright: ignore[reportCallIssue]
    with pytest.raises(PaError) as refused:
        await run.go()
    assert refused.value.category is ErrorCategory.INVALID_INPUT
    assert "PA_MODEL_PROVIDER" in str(refused.value) and "anthropic" in str(refused.value)
    assert never_built == [] and run.asked == [] and run.wire.requests == []


async def test_without_a_stored_key_the_probe_refuses_before_asking_or_building(
    tmp_path: Path, never_built: list[str]
) -> None:
    run = Run(tmp_path, Wire(*good_replies()))
    for key in (None, "", "   "):
        with pytest.raises(PaError) as refused:
            await run.go(key)
        assert refused.value.category is ErrorCategory.PERMISSION_DENIED
    assert never_built == [] and run.asked == [] and run.wire.requests == []


def test_the_command_prints_a_refusal_and_exits_one_without_asking(tmp_path: Path) -> None:
    printed: list[str] = []
    asked: list[str] = []
    settings = Settings(_env_file=None, data_dir=tmp_path)  # pyright: ignore[reportCallIssue]
    code = run_claude_probe_command(settings, lambda p: asked.append(p) or "y", printed.append)
    assert code == 1 and asked == []
    assert "PA_MODEL_PROVIDER" in printed[0]


# --- item 6: the question and the cost statement ------------------------------------------------


@pytest.mark.parametrize("answer", ["", "n", "N", "no", "maybe", "yes please", " "])
async def test_anything_but_yes_sends_nothing(tmp_path: Path, answer: str) -> None:
    run = Run(tmp_path, Wire(*good_replies()), answer=answer)
    assert await run.go() == 1
    assert run.wire.requests == [] and "Cancelled" in run.text


def test_the_command_treats_a_missing_terminal_as_no(tmp_path: Path) -> None:
    printed: list[str] = []

    def no_terminal(prompt: str) -> str:
        raise EOFError

    wire = Wire(*good_replies())
    code = run_claude_probe_command(
        settings_for(tmp_path),
        no_terminal,
        printed.append,
        key_source=lambda: KEY,
        transport=wire.transport,
        clock=VirtualClock(T0),
        calibration=Calibration(),
    )
    assert code == 1 and wire.requests == [] and any("Cancelled" in line for line in printed)


async def test_the_cost_is_stated_before_the_question_and_the_actual_stays_under_it(
    tmp_path: Path,
) -> None:
    run = Run(tmp_path, Wire(*good_replies()))
    assert await run.go() == 0
    order = [i for i, line in enumerate(run.log) if line.startswith(("This sends", "ASK"))]
    assert run.log[order[0]].startswith("This sends") and run.log[order[1]].startswith("ASK")
    statement = run.log[order[0]]
    assert "api.anthropic.com" in statement and "claude-haiku-5-5" in statement
    assert "9 synthetic requests" in statement and "11 calls when every role" in statement
    assert run.log[order[1]].endswith("[y/N] ")  # the default is written as the capital N
    about, stated = stated_costs(statement)
    total = float(run.log[-1].split("cost=$")[1])
    assert 0 < total <= about <= stated


def stated_costs(statement: str) -> tuple[float, float]:
    """The two figures of the cost statement: the expected cost and the most it can be."""
    about = float(statement.split("about $")[1].split(",")[0])
    most = float(statement.split("at most $")[1].split(" ")[0])
    return about, most


def looping_chat_wire() -> Wire:
    """As `good_replies`, but the chat model calls its tool on every request, each one as long as
    the limits allow, until the role card stops it. The chat is told apart by its instructions,
    so however many calls it makes, the other roles still get their own replies."""
    good = good_replies()
    others = [*good[:4], *good[6:]]
    dear = {"input_tokens": INPUT_LIMIT, "output_tokens": CHAT.max_output_tokens}
    call = {"type": "tool_use", "id": "toolu_loop", "name": "_synthetic_clock", "input": {}}

    def answer(request: Any) -> Any:
        if hosted_check.CHAT_INSTRUCTIONS in request.content.decode("utf-8"):
            return ok(content=[call], stop="tool_use", usage=dear)
        return others.pop(0)

    return Wire(answer)


async def test_a_chat_that_keeps_calling_its_tool_stays_inside_the_stated_calls_and_cost(
    tmp_path: Path,
) -> None:
    """Review: "at most" counted two chat calls, and the role card allows eight. The statement
    now names the most calls the cards allow and prices each at the caps; the total is what the
    usage file counted, so the calls of the role that failed are in it."""
    run = Run(tmp_path, looping_chat_wire())
    assert await run.go() == 1
    statement = next(line for line in run.log if line.startswith("This sends"))
    most_calls = int(statement.split("never more than ")[1].split(".")[0])
    assert 11 < len(run.wire.requests) <= most_calls
    chat = next(line for line in run.log if line.startswith("chat"))
    assert "FAIL  category=budget_exhausted" in chat
    assert "8/9 passed" in run.log[-1] and "failed role included" in run.log[-2]
    price = price_for("claude-haiku-5-5")
    one_chat_call = INPUT_LIMIT * price.input_nano + CHAT.max_output_tokens * price.output_nano
    chat_calls = len(run.wire.requests) - 9  # every other role made its usual calls
    total = float(run.log[-1].split("cost=$")[1])
    assert total >= chat_calls * one_chat_call / 1e9  # the failed role's calls are counted
    assert total <= stated_costs(statement)[1]


async def test_one_synthetic_request_per_role_with_pass_tokens_and_cost(tmp_path: Path) -> None:
    run = Run(tmp_path, Wire(*good_replies()))
    assert await run.go() == 0
    results = [line for line in run.log if line.split(" ")[0] in ROLES]
    assert [line.split(" ")[0] for line in results] == ROLES
    for line in results:
        assert " PASS " in line and "cost=$0." in line
    assert len(run.wire.requests) == 11  # the specialist and chat make two each
    assert run.log[-1].startswith("total") and "9/9 passed" in run.log[-1]
    # Four decimals everywhere a cost is printed.
    for line in run.log:
        if "cost=$" in line:
            assert len(line.split("cost=$")[1].split(".")[1]) == 4, line


async def test_the_requests_have_the_shape_of_the_production_calls(tmp_path: Path) -> None:
    """Native schema for the typed roles, a forced read then a closed tool phase for the
    specialist, plain text for chat and the briefing; thinking off, the host and path fixed."""
    run = Run(tmp_path, Wire(*good_replies()))
    await run.go()
    wire = run.wire
    assert wire.modes() == [
        "schema+auto",  # triage
        "schema+auto",  # digest
        "text+forced:any",  # specialist: the mandatory read, forced
        "schema+none",  # specialist: the draft, tool use closed
        "text+auto",  # chat: the tool call
        "text+auto",  # chat: the final text
        "schema+auto",  # owner facts
        "schema+auto",  # skill learner
        "schema+auto",  # skill candidate
        "schema+auto",  # labeller
        "text+auto",  # briefing
    ]
    for request, body in zip(wire.requests, wire.bodies(), strict=True):
        assert request.url.host == "api.anthropic.com" and request.url.path == "/v1/messages"
        assert body["thinking"] == {"type": "disabled"} and "temperature" not in body
    cards = [TRIAGE, DIGEST, SPECIALIST, SPECIALIST, CHAT, CHAT, OWNER_FACTS]
    cards += [SKILL_LEARNER, SKILL_AUTHOR, LABELLER, BRIEFER]
    assert [body["max_tokens"] for body in wire.bodies()] == [c.max_output_tokens for c in cards]


async def test_no_prompt_or_answer_text_is_in_the_report(tmp_path: Path) -> None:
    run = Run(tmp_path, Wire(*good_replies()))
    await run.go()
    for case in role_cases():
        assert case.prompt not in run.text
    assert "Pay the invoice" not in run.text and "Christmas" not in run.text
    assert KEY not in run.text


# --- failures ---------------------------------------------------------------------------------


async def test_a_refused_key_stops_the_run_at_the_first_role(tmp_path: Path) -> None:
    run = Run(tmp_path, Wire(err(401, "authentication_error")))
    assert await run.go() == 1
    assert len(run.wire.requests) == 1  # nothing more is asked once the key is refused
    assert "triage" in run.text and "FAIL  category=permission_denied" in run.text
    assert [line for line in run.log if line.endswith("not run")] == [
        f"{role:<16} not run" for role in ROLES[1:]
    ]
    assert "Stopped at the first refused key" in run.text


async def test_a_role_that_fails_does_not_stop_the_others(tmp_path: Path) -> None:
    replies = good_replies()
    replies[1] = reply_text("this is not json")  # the digest
    run = Run(tmp_path, Wire(*replies))
    assert await run.go() == 1
    digest = next(line for line in run.log if line.startswith("digest"))
    assert "FAIL  category=verifier_failed" in digest and "in=-" in digest
    assert "8/9 passed" in run.log[-1]


async def test_a_provider_outage_is_a_failed_role_with_its_category(tmp_path: Path) -> None:
    run = Run(tmp_path, Wire(err(500, "api_error")))
    assert await run.go() == 1
    assert "FAIL  category=source_unavailable" in run.text
    assert "0/9 passed" in run.log[-1]


# --- the pieces -----------------------------------------------------------------------------


def test_usd4_rounds_up_to_four_decimals() -> None:
    assert usd4(0) == "$0.0000"
    assert usd4(1) == "$0.0001"  # a nano-dollar is not free
    assert usd4(100_000) == "$0.0001"
    assert usd4(100_001) == "$0.0002"
    assert usd4(1_234_500_000) == "$1.2345"


def test_the_most_a_role_can_cost_covers_every_call_its_card_allows() -> None:
    cases = {case.role: case for case in role_cases()}
    haiku = "claude-haiku-5-5"
    for case in cases.values():
        assert 0 < hosted_check.expected_nano(case, haiku) <= worst_case_nano(case, haiku)
    assert cases["specialist"].wire_requests == 2 and cases["chat"].wire_requests == 2
    # A model that keeps calling a tool is stopped by the card, so the card sets the ceiling.
    chat, triage = cases["chat"], cases["triage"]
    assert worst_case_nano(chat, haiku) * triage.card.request_limit > (
        worst_case_nano(triage, haiku) * 2
    )
    assert chat.card.request_limit > chat.wire_requests
    # A dearer model is stated dearer: the estimate follows the model that will be called.
    assert worst_case_nano(triage, "claude-opus-5") > worst_case_nano(triage, haiku)


def test_the_parser_knows_the_claude_probe_and_the_help_names_stay_the_followup() -> None:
    args = build_parser("john").parse_args(["probe", CLAUDE_PROBE])
    assert (args.command, args.name) == ("probe", "claude")


def test_the_probe_module_loads_no_hosted_sdk_when_imported() -> None:
    """The default provider never imports the SDK: `hosted_check` defers it until after the
    provider check, so importing it for the parser's sake costs nothing."""
    import subprocess
    import sys

    code = (
        "import sys\n"
        "import pa.ops.hosted_check\n"
        "assert 'anthropic' not in sys.modules, 'the SDK was loaded'\n"
        "assert 'pa.agents.hosted_llm' not in sys.modules\n"
    )
    done = subprocess.run(  # noqa: S603  # fixed interpreter and a fixed script
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
