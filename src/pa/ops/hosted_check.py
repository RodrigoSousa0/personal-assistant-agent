"""`john probe claude`: one synthetic request per role against the real Claude API (AD-34 sec. 7).

The one code path that is meant to reach the hosted service on purpose. The owner runs it with the
key stored; it is never part of an automated suite. Each role gets one request that has the shape
its production call has (its instructions, its output type, its card's settings and tool use), with
synthetic text, through the real hosted model class, so the wire guard, the usage file and the
budget are in the path and the request counts against the month like any other.

What it proves: the provider accepts each role's request shape and returns an answer the role's
type validates. What it does not: that the answers are good (quality is a separate measurement).
The report holds no prompt and no answer text, only pass or fail, a failure category, token counts
and an estimated cost.

It refuses before anything is built unless the provider is `anthropic` and a key is stored, states
the most it can cost, and asks yes or no (default no) before the first request. It stops at the
first `permission_denied`: a refused key will be refused by every later role too.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from pydantic import BaseModel, ValidationError
from pydantic_ai import Agent, NativeOutput
from pydantic_ai.exceptions import ModelAPIError, UnexpectedModelBehavior, UsageLimitExceeded
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings

from pa.agents.agent_template import (
    load_template,
    owner_facts_template,
    skill_learner_template,
)
from pa.agents.hosted_usage import MonthSummary, month_summary, price_for
from pa.agents.owner_facts import OwnerFactsOutput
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
    RoleCard,
)
from pa.agents.skill_learner import SkillLearnerOutput
from pa.agents.tokens import estimate_chat_request
from pa.core.clock import SystemClock
from pa.core.models import SkillCandidateDraft, SpecialistDraft, TriageExtraction
from pa.core.results import ErrorCategory, PaError
from pa.ingest.digest import DIGEST_TEMPLATE_FILE, DigestExtraction
from pa.ingest.triage_prompt import SYSTEM_PROMPT, message_line, render_user_prompt
from pa.ops.config import HOSTED_MODEL_HOST, ModelProvider, Settings
from pa.ops.install import owner_command
from pa.workflows.distill import INSTRUCTIONS as LABELLER_INSTRUCTIONS
from pa.workflows.distill import LabelAnswer, render_prompt
from pa.workflows.trace import ElementOffer, LabelKind

CALL_TIMEOUT_S = 60.0
NANO_PER_DOLLAR = 1_000_000_000
PROBE_NAME = "claude"
SKILL_AUTHOR_INSTRUCTIONS = (
    "Adapt the procedure to the owner preferences. Answer with one JSON object for the schema. "
    "Cite only preference ids you were shown."
)
SPECIALIST_INSTRUCTIONS = (
    "Read the pinned context with the tool, then draft one next step that cites the ids of the "
    "sources you read. Answer with one JSON object for the schema."
)
CHAT_INSTRUCTIONS = "You are a short, helpful assistant. Use the tool when it helps."
BRIEFING_PROMPT = (
    "Due today:\n- Pay the synthetic invoice (obl_probe_1) at 10:00\n"
    "Write one short morning briefing from these lines. Repeat the id and the time."
)


@dataclass(frozen=True, slots=True)
class RoleCase:
    """One role's synthetic request. `output` is the NativeOutput type, or `None` for text."""

    role: str
    card: RoleCard
    instructions: str
    prompt: str
    output: type[BaseModel] | None = None
    tools: tuple[Callable[..., str], ...] = ()
    forced_read: str | None = (
        None  # the tool the code forces first (the specialist's mandatory read)
    )
    wire_requests: int = 1  # the requests the role makes when it works


def _synthetic_clock(text: str = "2026-11-16 09:00 Europe/Brussels") -> str:
    """The chat probe's one tool: a synthetic, read-only answer."""
    return json.dumps({"now": text})


def _synthetic_context() -> str:
    """The specialist probe's mandatory read: one synthetic source."""
    return json.dumps({"sources": [{"id": "evt_probe_1", "text": "Synthetic study deadline"}]})


def _offers() -> tuple[ElementOffer, ...]:
    def offer(element_id: str, sample: str, attribute: str | None = None) -> ElementOffer:
        return ElementOffer(
            element_id=element_id,
            tag="span",
            classes=("price",) if element_id == "o2" else ("carrier",),
            testid=None,
            parent="row",
            source="attribute" if attribute else "text",
            attribute=attribute,
            sample=sample,
            ladder=(),
        )

    return (offer("o1", "Synthetic Air"), offer("o2", "199.00 EUR"))


def role_cases() -> tuple[RoleCase, ...]:
    """The nine roles, in the order of the report."""
    triage_prompt = render_user_prompt(
        [], [message_line("contact", "19:02", "Vens cá a casa no Natal?")]
    )
    digest = load_template(DIGEST_TEMPLATE_FILE).body
    facts = owner_facts_template().body
    learner = skill_learner_template().body
    return (
        RoleCase("triage", TRIAGE, SYSTEM_PROMPT, triage_prompt, TriageExtraction),
        RoleCase(
            "digest",
            DIGEST,
            digest,
            "NEW messages:\n  [1] contact 19:02: A Ana, a minha irma, vem a Lisboa no Natal",
            DigestExtraction,
        ),
        RoleCase(
            "specialist",
            SPECIALIST,
            SPECIALIST_INSTRUCTIONS,
            "Prepare the pinned next step.",
            SpecialistDraft,
            tools=(_synthetic_context,),
            forced_read="_synthetic_context",
            wire_requests=2,
        ),
        RoleCase(
            "chat",
            CHAT,
            CHAT_INSTRUCTIONS,
            "What time is it now? Answer in one sentence.",
            tools=(_synthetic_clock,),
            wire_requests=2,
        ),
        RoleCase(
            "owner_facts",
            OWNER_FACTS,
            facts,
            json.dumps("Hi, I am Sam, 31, and I study design."),
            OwnerFactsOutput,
        ),
        RoleCase(
            "skill_learner",
            SKILL_LEARNER,
            learner,
            "Owner messages:\n"
            "t1: plan my trip to Porto next month\n"
            "t2: help me plan the weekend trip to Madrid\n"
            "t3: I need a plan for a trip to Rome in May",
            SkillLearnerOutput,
        ),
        RoleCase(
            "skill_candidate",
            SKILL_AUTHOR,
            SKILL_AUTHOR_INSTRUCTIONS,
            "Procedure to adapt: study-slots (version 1)\n"
            "Owner preferences (cite the fact id):\n- fact_probe_1 | timing | morning\n"
            "Adapt the procedure to these preferences.",
            SkillCandidateDraft,
        ),
        RoleCase(
            "labeller",
            LABELLER,
            LABELLER_INSTRUCTIONS,
            render_prompt(LabelKind.RECORDS, ("carrier", "price_minor"), _offers()),
            LabelAnswer,
        ),
        RoleCase("briefing", BRIEFER, load_template("briefer.agent.md").body, BRIEFING_PROMPT),
    )


class _ForcedRead(WrapperModel):
    """The specialist's phase rule, in the small: the first request forces the named tool with
    text output; later ones close tool use and may carry the output schema. The production
    version is `ChargedRoleModel`; this one has no episode or store, only the same wire shape."""

    def __init__(self, wrapped: Model, tool: str) -> None:
        super().__init__(wrapped)
        self._tool = tool
        self._read = False

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        pending = not self._read
        settings: ModelSettings = {
            **(model_settings or {}),
            "tool_choice": [self._tool] if pending else "none",
            "parallel_tool_calls": False,
        }
        parameters = model_request_parameters
        if pending and parameters.output_mode == "native":
            parameters = replace(
                parameters, output_mode="text", output_object=None, allow_text_output=False
            )
        response = await super().request(messages, settings, parameters)
        self._read = True
        return response


@dataclass(frozen=True, slots=True)
class RoleResult:
    role: str
    passed: bool
    category: ErrorCategory | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_nano: int = 0


def failure_category(exc: BaseException) -> ErrorCategory:
    """The typed category of a failed role, from the type of the failure (never its text)."""
    category = getattr(exc, "category", None)
    if isinstance(category, ErrorCategory):  # PaError, HostedWait, HostedUnavailable
        return category
    if isinstance(exc, UnexpectedModelBehavior | ValidationError):
        return ErrorCategory.VERIFIER_FAILED
    if isinstance(exc, UsageLimitExceeded):
        return ErrorCategory.BUDGET_EXHAUSTED
    if isinstance(exc, ModelAPIError | TimeoutError):
        return ErrorCategory.SOURCE_UNAVAILABLE
    return ErrorCategory.INVALID_INPUT


async def run_role(model: Model, case: RoleCase, model_name: str) -> RoleResult:
    """One role, once. A failure is a result, not an exception; nothing is retried."""
    inner: Model = model if case.forced_read is None else _ForcedRead(model, case.forced_read)
    agent: Agent[None, Any] = Agent(
        inner,
        output_type=str if case.output is None else NativeOutput(case.output),
        instructions=case.instructions,
        tools=list(case.tools),
        retries=0,
    )
    try:
        # The specialist's two phases are two requests under one card; the card's request limit
        # is the production one, so a model that loops is stopped as it would be there.
        limits = case.card.usage_limits()
        result = await asyncio.wait_for(
            agent.run(
                case.prompt,
                model_settings=case.card.settings(timeout_s=CALL_TIMEOUT_S),
                usage_limits=limits,
            ),
            CALL_TIMEOUT_S + 5,
        )
    except Exception as exc:  # a role's failure is its result; Ctrl-C and cancellation pass through
        return RoleResult(case.role, False, failure_category(exc))
    output = result.output
    if case.output is None and not str(output).strip():
        return RoleResult(case.role, False, ErrorCategory.VERIFIER_FAILED)
    if case.forced_read is not None and not getattr(output, "source_event_ids", ()):
        return RoleResult(case.role, False, ErrorCategory.VERIFIER_FAILED)
    usage = result.usage
    price = price_for(model_name)
    cost = usage.input_tokens * price.input_nano + usage.output_tokens * price.output_nano
    return RoleResult(case.role, True, None, usage.input_tokens, usage.output_tokens, cost)


def expected_nano(case: RoleCase, model_name: str) -> int:
    """What this role costs when it answers at once: the input as the request estimator counts
    it and the whole answer length, for each wire request the role then makes. An estimate that
    leans high (answers are shorter than the cap), not a limit: see `worst_case_nano`."""
    schema = None if case.output is None else case.output.model_json_schema()
    estimate = estimate_chat_request(
        case.instructions,
        case.prompt,
        schema=schema,
        name="Answer" if case.output is None else case.output.__name__,
    )
    price = price_for(model_name)
    per_request = estimate * price.input_nano + case.card.max_output_tokens * price.output_nano
    return per_request * case.wire_requests


def worst_case_nano(case: RoleCase, model_name: str) -> int:
    """The most this role can cost: every request its card allows (a model that keeps calling a
    tool is stopped there), each at the input cap and the whole answer length. That is also the
    most the usage file reserves for one call, so the month's figure cannot pass it either."""
    price = price_for(model_name)
    per_request = INPUT_LIMIT * price.input_nano + case.card.max_output_tokens * price.output_nano
    return per_request * case.card.request_limit


@dataclass(frozen=True, slots=True)
class Spent:
    """What the run added to the month in the usage file: the calls of a role that failed after
    the provider answered are in it, which the per-role lines cannot show."""

    input_tokens: int
    output_tokens: int
    cost_nano: int


def spent_between(before: MonthSummary, after: MonthSummary, results: list[RoleResult]) -> Spent:
    """The difference of two readings of the usage file. When the file cannot say (it is damaged,
    or the month turned during the run), the sum of the roles that passed."""
    if before.damaged or after.damaged or before.month != after.month:
        return Spent(
            sum(r.input_tokens for r in results),
            sum(r.output_tokens for r in results),
            sum(r.cost_nano for r in results),
        )
    return Spent(
        max(after.input_tokens - before.input_tokens, 0),
        max(after.output_tokens - before.output_tokens, 0),
        max(after.spend_nano - before.spend_nano, 0),
    )


def usd4(nano: int) -> str:
    """US dollars to four decimals, rounded up like every estimate here."""
    ten_thousandths = -(-max(nano, 0) // (NANO_PER_DOLLAR // 10_000))
    return f"${ten_thousandths // 10_000}.{ten_thousandths % 10_000:04d}"


def refuse_unless_ready(settings: Settings, key_source: Callable[[], str | None] | None) -> str:
    """The stored key, or a typed refusal. Nothing is built or sent before both checks pass."""
    if settings.model_provider is not ModelProvider.ANTHROPIC:
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            "`probe claude` checks the Claude API, and PA_MODEL_PROVIDER is "
            f"{settings.model_provider.value}. Set PA_MODEL_PROVIDER=anthropic to run it.",
        )
    if key_source is None:
        from pa.agents.hosted_llm import read_api_key

        key_source = read_api_key
    key = key_source()
    if key is None or not key.strip():
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            f"no Claude API key is stored. `{owner_command('onboard', 'claude')}` stores one.",
        )
    return key


async def run_claude_probe(
    settings: Settings,
    *,
    ask: Callable[[str], str],
    emit: Callable[[str], None],
    key_source: Callable[[], str | None] | None = None,
    transport: Any = None,
    clock: Any = None,
    calibration: Any = None,
) -> int:
    """Run the check. Returns 0 when every role passed, 1 otherwise (a declined run included, with
    nothing sent). A refusal before the model is built is a `PaError`."""
    refuse_unless_ready(settings, key_source)
    from pa.agents import hosted_llm

    cases = role_cases()
    name = settings.claude_model
    expected = sum(expected_nano(case, name) for case in cases)
    worst = sum(worst_case_nano(case, name) for case in cases)
    wire = sum(case.wire_requests for case in cases)
    most = sum(case.card.request_limit for case in cases)
    emit(
        f"This sends {len(cases)} synthetic requests to {HOSTED_MODEL_HOST}, model {name}: "
        f"{wire} calls when every role answers at once, never more than {most}. Nothing from "
        f"your accounts is sent. Expected cost: about {usd4(expected)}, at most {usd4(worst)} "
        "(estimates from the price table; the invoice is the truth)."
    )
    if ask("Send them? [y/N] ").strip().lower() not in {"y", "yes"}:
        emit("Cancelled. No request was sent.")
        return 1
    clock = clock or SystemClock()

    def month() -> MonthSummary:
        return month_summary(settings.data_dir, clock, settings.claude_monthly_budget_usd_cents)

    before = month()
    model = hosted_llm.build_hosted_model(
        settings, key_source=key_source, transport=transport, clock=clock, calibration=calibration
    )
    results: list[RoleResult] = []
    stopped = False
    try:
        for case in cases:
            result = await run_role(model, case, name)
            results.append(result)
            emit(_line(result))
            if result.category is ErrorCategory.PERMISSION_DENIED:
                stopped = True
                break
    finally:
        await model.aclose()
    for case in cases[len(results) :]:
        emit(f"{case.role:<16} not run")
    spent = spent_between(before, month(), results)
    passed = sum(r.passed for r in results)
    if passed < len(results):
        emit("The total is what the usage file counted, the calls of a failed role included.")
    emit(
        f"{'total':<16} {passed}/{len(cases)} passed  "
        f"in={spent.input_tokens} out={spent.output_tokens}  cost={usd4(spent.cost_nano)}"
    )
    if stopped:
        emit("Stopped at the first refused key; the later roles were not asked.")
    return 0 if passed == len(cases) else 1


def _line(result: RoleResult) -> str:
    if result.passed:
        return (
            f"{result.role:<16} PASS  in={result.input_tokens} out={result.output_tokens}  "
            f"cost={usd4(result.cost_nano)}"
        )
    category = result.category.value if result.category is not None else "unknown"
    return f"{result.role:<16} FAIL  category={category}  in=- out=-  cost=-"


def run_claude_probe_command(
    settings: Settings,
    ask: Callable[[str], str],
    emit: Callable[[str], None],
    **seams: Any,
) -> int:
    """The `john probe claude` entry: a typed refusal is printed, not raised. `seams` are the
    test seams of `run_claude_probe` (`key_source`, `transport`, `clock`, `calibration`)."""

    def answer(prompt: str) -> str:
        try:
            return ask(prompt)
        except EOFError:  # no terminal to ask on: the default is no
            return ""

    try:
        return asyncio.run(run_claude_probe(settings, ask=answer, emit=emit, **seams))
    except PaError as exc:
        emit(str(exc))  # already "<category>: <sentence>"
        return 1


__all__ = [
    "PROBE_NAME",
    "RoleCase",
    "RoleResult",
    "role_cases",
    "run_claude_probe",
    "run_claude_probe_command",
    "usd4",
]
