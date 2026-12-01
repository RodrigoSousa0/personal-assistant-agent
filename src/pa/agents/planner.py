"""The planner role: which typed steps an obligation still needs (AD-37 section 3).

After a preparation of an active obligation revision, code runs this tool-free role once, in the
same episode, over lines that code rendered from typed fields. It never sees the title, a quote, a
source body, the specialist's own words or an owner's label, because each of those can carry a
third party's text. It answers with kinds and day offsets (`TaskPlan`); code validates the answer,
re-reads the obligation in one short transaction and appends the kinds as `planner` steps.

One call per obligation revision, by record: every outcome (completed, failed, skipped for budget)
writes one `RunOutcome` labelled `plan-v1` whose stage is `plan:<obligation>:<revision>`, and a
revision with such a run is never planned again. The role makes no repair and no retry.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime

from anyio import fail_after
from pydantic import ValidationError
from pydantic_ai import Agent, NativeOutput
from pydantic_ai.exceptions import AgentRunError, ModelAPIError, UnexpectedModelBehavior
from pydantic_ai.models import Model
from pydantic_ai.profiles.openai import OpenAIJsonSchemaTransformer

from pa.agents.agent_template import AgentTemplate, load_template
from pa.agents.hosted_wait import HostedWait
from pa.agents.llm import is_guarded_model
from pa.agents.request_guard import INPUT_LIMIT
from pa.agents.role_tools import ActiveBudget, ChargedRoleModel
from pa.agents.roles import PLANNER
from pa.agents.tokens import estimate_chat_request
from pa.core.clock import Clock, to_owner_local
from pa.core.ids import RunId, new_id
from pa.core.models import (
    EpisodeBudget,
    Obligation,
    ObligationState,
    ObligationStep,
    RequestAccounting,
    RunOutcome,
    RunStatus,
    SpecialistPublication,
    StepOrigin,
    TaskPlan,
    TimeWindow,
    TrustedContext,
)
from pa.core.results import ErrorCategory, Failure, PaError
from pa.db.codec import to_text
from pa.db.obligation_steps import StepRepository
from pa.db.obligations import ObligationRepository
from pa.db.runs import EpisodeRepository, RunRepository
from pa.db.store import Store

__all__ = [
    "PLANNER_TEMPLATE_FILE",
    "PLAN_PROMPT_VERSION",
    "PlannerRun",
    "already_planned",
    "plan_key",
    "plan_stage",
    "planner_template",
    "render_planner_input",
    "run_planner",
]

# The run label of every planner outcome, as the preparation's is `prepare-v1`. The template's
# content hash stays on the role card, so editing the template never re-plans an old revision.
PLAN_PROMPT_VERSION = "plan-v1"
PLANNER_TEMPLATE_FILE = "planner.agent.md"
PLAN_WORKER = "pa_run_planner"
CALL_TIMEOUT_S = 60.0
# A predicate name is an identifier code built from a fact slot. Anything else in a `known` line is
# left out of the input rather than passed on.
_NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")
_SUPPORTED_SUFFIX = ": supported"
_MAX_NAME = 100


def planner_template() -> AgentTemplate:
    return load_template(PLANNER_TEMPLATE_FILE)


def plan_stage(obligation_id: str, revision: int) -> str:
    """The stage of the one run a revision gets: what the "already planned" lookup matches."""
    return f"plan:{obligation_id}:{revision}"


def plan_key(obligation_id: str, revision: int) -> str:
    """The planner's request key. It names its requests; no specialist run exists for it."""
    return f"plan-{obligation_id}-r{revision}"


def already_planned(store: Store, ctx: TrustedContext, obligation_id: str, revision: int) -> bool:
    """True when this revision has a planner run, whatever its outcome. Served by the 035 index
    `runs_owner_prompt_stage`."""
    with store.db.reader() as conn:
        row = conn.execute(
            "SELECT 1 FROM runs WHERE owner_id = ? AND prompt_version = ? AND failure_stage = ?"
            " LIMIT 1",
            (ctx.owner_id, PLAN_PROMPT_VERSION, plan_stage(obligation_id, revision)),
        ).fetchone()
    return row is not None


# --- the input -----------------------------------------------------------------------------------


def _due_lines(due: TimeWindow, now: datetime) -> list[str]:
    """The due's precision, and whole Brussels calendar days to it when it is certain and dated.

    Calendar days, not elapsed hours: across the 25-hour day of the autumn change a count of
    hours divided by 24 is off by one. The title's or the label's words are never shown."""
    point = due.start or due.end
    named: date | None = due.start_day or due.end_day
    if due.uncertain or (point is None and named is None):
        return [f"Due precision: {'uncertain' if (point or named) else 'none'}"]
    if point is not None:
        # `zone` is the source's zone; the count is the owner's calendar, in Brussels.
        day, precision = to_owner_local(point).date(), "exact_time"
    elif named is not None:
        day, precision = named, "date_only"
    else:
        return ["Due precision: none"]  # unreachable: the first branch returned
    days = (day - to_owner_local(now).date()).days
    return [f"Due precision: {precision}", f"Days to due: {days}"]


def _known_names(publication: SpecialistPublication) -> list[str]:
    """The predicate names of the result's `known` lines, which code builds as
    `<predicate>: supported`. Never `unknown`: it mixes in the specialist's own words."""
    names: list[str] = []
    for line in publication.result.known:
        name = line[: -len(_SUPPORTED_SUFFIX)] if line.endswith(_SUPPORTED_SUFFIX) else line
        if name and len(name) <= _MAX_NAME and set(name) <= _NAME_CHARS and name not in names:
            names.append(name)
    return names


def render_planner_input(
    obligation: Obligation,
    publication: SpecialistPublication,
    steps: Sequence[ObligationStep],
    now: datetime,
) -> str:
    """The planner's whole user message, from typed fields only (AD-37 section 3)."""
    lines = [
        f"Task kind: {obligation.kind.value}",
        f"Task state: {obligation.state.value}",
        *_due_lines(obligation.due, now),
        f"Tentative: {'yes' if obligation.tentative else 'no'}",
        f"Closure: {obligation.closure.value}",
        f"Preparation domain: {publication.result.domain.value}",
        f"Preparation status: {publication.result.status}",
        f"Known facts: {', '.join(_known_names(publication)) or 'none'}",
        f"Offers found: {len(publication.result.offers)}",
        "Existing steps:" + ("" if steps else " none"),
    ]
    lines.extend(
        f"{step.ordinal}. {step.kind.value} {step.state.value} {step.origin.value}"
        for step in steps
    )
    return "\n".join(lines)


# --- the run -------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PlannerRun:
    """What one planning pass did. Counts and typed values only, never text."""

    status: RunStatus
    model_calls: int
    steps_added: int = 0
    failure: Failure | None = None
    accounting: tuple[RequestAccounting, ...] = ()


def failure_of(exc: BaseException, noun: str, invalid: str) -> tuple[RunStatus, Failure]:
    """A typed failure without exception text: it can carry source, provider or model content.

    `noun` names the role in the timeout message; `invalid` is the message for any other error."""
    if isinstance(exc, PaError):
        status = (
            RunStatus.BUDGET_EXHAUSTED
            if exc.category is ErrorCategory.BUDGET_EXHAUSTED
            else RunStatus.FAILED
        )
        return status, exc.failure
    if isinstance(exc, TimeoutError):
        return RunStatus.BUDGET_EXHAUSTED, Failure(
            category=ErrorCategory.BUDGET_EXHAUSTED, message=f"{noun} ran out of time"
        )
    if isinstance(exc, ModelAPIError):
        reason = f": {exc.reason.value}" if isinstance(exc, HostedWait) else ""
        return RunStatus.UNAVAILABLE, Failure(
            category=ErrorCategory.SOURCE_UNAVAILABLE, message=f"the model is unavailable{reason}"
        )
    return RunStatus.FAILED, Failure(category=ErrorCategory.VERIFIER_FAILED, message=invalid)


def _fence_for(
    store: Store, ctx: TrustedContext, obligation_id: str, revision: int
) -> Callable[[], None]:
    """The planner's fence: the obligation itself. A call is refused unless the obligation is
    still `active` at the planned revision, so a task edited or linked meanwhile gets no call."""
    repository = ObligationRepository(store.db)

    def fence() -> None:
        current = repository.get_obligation(ctx, obligation_id)
        if (
            current is None
            or current.state is not ObligationState.ACTIVE
            or current.revision != revision
        ):
            raise PaError(ErrorCategory.STALE_REVISION, "the task changed before it was planned")

    return fence


def _record(
    store: Store,
    ctx: TrustedContext,
    model: Model,
    obligation: Obligation,
    budget: EpisodeBudget,
    started_at: datetime,
    ended_at: datetime,
    calls: int,
    failure: tuple[RunStatus, Failure] | None,
    estimate: int | None,
    plan: TaskPlan | None = None,
    started: RunId | None = None,
) -> tuple[int, RunStatus, Failure | None]:
    """Write the one run row and, for a completed answer, the steps, in one short transaction.
    With `started` (the row written before the model call) that row is updated in place.

    The obligation is read again inside it. If its revision or state moved, the plan is dropped and
    the run records the stale outcome. Returns the steps added and the outcome stored. No model
    call in here."""
    added = 0
    with store.db.writer.transaction() as conn:
        status, detail = (RunStatus.COMPLETED, None) if failure is None else failure
        if plan is not None and detail is None:
            current = ObligationRepository.get(conn, ctx.owner_id, obligation.obligation_id)
            if (
                current is None
                or current.state is not ObligationState.ACTIVE
                or current.revision != obligation.revision
            ):
                status = RunStatus.FAILED
                detail = Failure(
                    category=ErrorCategory.STALE_REVISION,
                    message="the task changed before the plan was written",
                )
            else:
                added = len(
                    StepRepository.append_typed(
                        conn,
                        ctx.owner_id,
                        obligation.obligation_id,
                        plan.steps,
                        origin=StepOrigin.PLANNER,
                        obligation_revision=obligation.revision,
                        now=ended_at,
                    )
                )
        if started is None:
            RunRepository(store.db).record_in(
                conn,
                ctx,
                _outcome(
                    RunId(new_id("run")), model, obligation, budget, status, detail,
                    started_at, ended_at, calls, estimate,
                ),
                budget,
                None,
                None,
                worker_id=PLAN_WORKER,
            )  # fmt: skip
        else:
            EpisodeRepository.save_in(conn, ctx, budget, ended_at)
            updated = conn.execute(
                "UPDATE runs SET status = ?, model_calls = ?, ended_at = ?, failure_category = ?,"
                " failure_message = ?, estimated_input_tokens = ?"
                " WHERE owner_id = ? AND run_id = ? AND prompt_version = ? AND status = ?",
                (
                    status.value,
                    calls,
                    to_text(ended_at),
                    None if detail is None else detail.category.value,
                    None if detail is None else detail.message,
                    estimate,
                    ctx.owner_id,
                    started,
                    PLAN_PROMPT_VERSION,
                    RunStatus.UNKNOWN.value,
                ),
            )
            if updated.rowcount != 1:
                raise PaError(ErrorCategory.STALE_REVISION, "the planner's started row is gone")
    return added, status, detail


def _outcome(
    run_id: RunId,
    model: Model,
    obligation: Obligation,
    budget: EpisodeBudget,
    status: RunStatus,
    detail: Failure | None,
    started_at: datetime,
    ended_at: datetime,
    calls: int,
    estimate: int | None,
) -> RunOutcome:
    return RunOutcome(
        run_id=run_id,
        episode_id=budget.episode_id,
        owner_id=obligation.owner_id,
        status=status,
        model_id=model.model_name,
        prompt_version=PLAN_PROMPT_VERSION,
        model_calls=calls,
        started_at=started_at,
        ended_at=ended_at,
        failure=detail,
        # Set for every outcome, a completed one too: it is the lookup key.
        failure_stage=plan_stage(obligation.obligation_id, obligation.revision),
        estimated_input_tokens=estimate,
    )


def _write_started(
    store: Store,
    ctx: TrustedContext,
    model: Model,
    obligation: Obligation,
    budget: EpisodeBudget,
    started_at: datetime,
    estimate: int,
) -> RunId:
    """The "started" row, written before the model call: a `plan-v1` run of status `unknown` with
    the revision's stage. A crash after the call is charged leaves it behind, `already_planned`
    counts it, and so the revision is never planned twice. The final write updates it in place."""
    run_id = RunId(new_id("run"))
    RunRepository(store.db).record(
        ctx,
        _outcome(
            run_id, model, obligation, budget, RunStatus.UNKNOWN, None,
            started_at, started_at, 0, estimate,
        ),
        budget,
        None,
        None,
        worker_id=PLAN_WORKER,
    )  # fmt: skip
    return run_id


async def run_planner(
    store: Store,
    clock: Clock,
    model: Model,
    ctx: TrustedContext,
    obligation: Obligation,
    publication: SpecialistPublication,
    episode_key: str,
) -> PlannerRun | None:
    """Plan one obligation revision once, inside the preparation's episode.

    Returns None without a record when the revision already has a planner run (a "started" row
    left by a crash counts: it is final, never retried). Otherwise a failure is returned, never
    raised, whatever raised it: the notice that follows must go out. A request that is not this
    owner's, or an unguarded model, is refused before any episode or row exists. Blocking store
    calls are short; the one model call is awaited outside any transaction. The caller holds the
    supervisor's model lock."""
    request = publication.preparation.request
    if (
        obligation.owner_id != ctx.owner_id
        or publication.preparation.owner_id != ctx.owner_id
        or request.obligation_id != obligation.obligation_id
        or request.expected_obligation_revision != obligation.revision
    ):
        return _refused(ErrorCategory.INVALID_INPUT, "the preparation is not this task's")
    if not is_guarded_model(model):
        return _refused(ErrorCategory.PERMISSION_DENIED, "planning requires the guarded model")
    try:
        if already_planned(store, ctx, obligation.obligation_id, obligation.revision):
            return None
        return await _plan(store, clock, model, ctx, obligation, publication, episode_key)
    except Exception as exc:  # nothing a planner does may stop the notice (BaseException passes)
        status, failure = failure_of(exc, "the planner", "the planner answer was invalid")
        return PlannerRun(status=status, model_calls=0, failure=failure)


def _refused(category: ErrorCategory, message: str) -> PlannerRun:
    return PlannerRun(
        status=RunStatus.FAILED, model_calls=0, failure=Failure(category=category, message=message)
    )


async def _plan(
    store: Store,
    clock: Clock,
    model: Model,
    ctx: TrustedContext,
    obligation: Obligation,
    publication: SpecialistPublication,
    episode_key: str,
) -> PlannerRun:
    started_at = clock.now()
    episodes = EpisodeRepository(store.db)
    episode = episodes.get_or_create_keyed(ctx, episode_key, started_at)
    calls_before = episode.calls_used
    fence = _fence_for(store, ctx, obligation.obligation_id, obligation.revision)
    estimate: int | None = None
    wrapper: ChargedRoleModel | None = None
    plan: TaskPlan | None = None
    started: RunId | None = None
    failure: tuple[RunStatus, Failure] | None = None
    try:
        # Skipped, never retried: no call, no time or a cancelled episode leaves nothing to spend.
        episode.check_call()
        fence()
        template = planner_template()
        steps = StepRepository(store.db).list_steps(ctx, obligation.obligation_id)
        prompt = render_planner_input(obligation, publication, steps, started_at)
        schema = OpenAIJsonSchemaTransformer(TaskPlan.model_json_schema()).walk()
        estimate = estimate_chat_request(
            template.body, prompt, schema=schema, name=TaskPlan.__name__
        )
        if estimate > INPUT_LIMIT:
            raise PaError(
                ErrorCategory.BUDGET_EXHAUSTED,
                f"the planner request is about {estimate} tokens, above {INPUT_LIMIT}",
            )
        active = ActiveBudget(store, clock, ctx, episode)
        wrapper = ChargedRoleModel(
            model,
            store,
            clock,
            ctx,
            episode,
            plan_key(obligation.obligation_id, obligation.revision),
            0,  # the epoch belongs to the specialist-run fence, which the planner does not use
            active,
            fence=fence,
        )
        agent: Agent[None, TaskPlan] = Agent(
            wrapper,
            output_type=NativeOutput(TaskPlan),
            instructions=template.body,
            retries=0,
            model_settings=PLANNER.settings(timeout_s=CALL_TIMEOUT_S),
        )
        # Before the charge: a crash from here on leaves this row, and the revision stays planned.
        started = _write_started(store, ctx, model, obligation, episode, started_at, estimate)
        try:
            with fail_after(min(CALL_TIMEOUT_S, max(1.0, episode.remaining_ms / 1000))):
                result = await agent.run(prompt, usage_limits=PLANNER.usage_limits())
        finally:
            active.checkpoint()
        plan = result.output
    except (
        PaError,
        ValidationError,
        UnexpectedModelBehavior,
        AgentRunError,
        ModelAPIError,
        TimeoutError,
    ) as exc:
        failure = failure_of(exc, "the planner", "the planner answer was invalid")
    except Exception:  # a planner bug is a typed failure of this run
        failure = (
            RunStatus.FAILED,
            Failure(category=ErrorCategory.VERIFIER_FAILED, message="the planner run failed"),
        )
    ended_at = max(started_at, clock.now())
    latest = episodes.get(ctx, episode.episode_id) or episode
    calls = max(0, latest.calls_used - calls_before)
    try:
        added, status, detail = _record(
            store, ctx, model, obligation, latest, started_at, ended_at, calls, failure,
            estimate, plan, started,
        )  # fmt: skip
    except Exception:  # the row stays "started": final for this revision, never retried
        return PlannerRun(
            status=RunStatus.FAILED,
            model_calls=calls,
            failure=Failure(
                category=ErrorCategory.VERIFIER_FAILED,
                message="the planner run could not be recorded",
            ),
            accounting=() if wrapper is None else tuple(wrapper.accounting),
        )
    return PlannerRun(
        status=status,
        model_calls=calls,
        steps_added=added,
        failure=detail,
        accounting=() if wrapper is None else tuple(wrapper.accounting),
    )
