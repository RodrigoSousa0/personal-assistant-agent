"""Serial, lease-scoped triage with explicit repairs and cumulative persisted budgets."""

from __future__ import annotations

import math
from collections.abc import Collection
from datetime import timedelta

from anyio import fail_after
from pydantic_ai import Agent, NativeOutput
from pydantic_ai.exceptions import ModelAPIError, UnexpectedModelBehavior
from pydantic_ai.models import Model
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RunUsage, UsageLimits

from pa.agents.context_budget import TRIAGE_BUDGET
from pa.agents.llm import _AdmittedOllamaModel, role_settings
from pa.core.clock import Clock
from pa.core.ids import RunId, new_id
from pa.core.models import (
    Job,
    JobKind,
    JobState,
    RunOutcome,
    RunStatus,
    SourceEvent,
    TriageExtraction,
    TrustedContext,
    WindowState,
)
from pa.core.ports import ObligationLinker
from pa.core.results import ErrorCategory, Failure, PaError
from pa.db.runs import EpisodeRepository, RunRepository
from pa.db.store import Store
from pa.db.windows import WindowRepository
from pa.ingest.triage import (
    TriageContext,
    build_triage_context,
    derive_command,
    fit_context,
    render_and_estimate,
)
from pa.ingest.triage_prompt import PROMPT_VERSION, SYSTEM_PROMPT


def _sources(context: TriageContext) -> tuple[SourceEvent, ...]:
    return tuple(m.event for m in (*context.new, *context.earlier))


async def _process(
    ctx: TrustedContext,
    store: Store,
    model: Model,
    linker: ObligationLinker,
    owner_handles: Collection[str],
    clock: Clock,
    worker_id: str,
    job: Job,
) -> Job:
    episodes = EpisodeRepository(store.db)
    runs = RunRepository(store.db)
    started_at = clock.now()
    budget = episodes.get_or_create(ctx, job.job_id, started_at)
    initial_calls = budget.calls_used
    windows = WindowRepository(store.db)
    window = next(
        (
            w
            for w in windows.list_windows(ctx, WindowState.CLOSED)
            if w.event_ids[-1] == job.source_event_id
        ),
        None,
    )
    context: TriageContext | None = None
    output: TriageExtraction | None = None
    estimate: int | None = None
    usage = RunUsage()
    stage = "context"
    status = RunStatus.COMPLETED
    failure: Failure | None = None
    notes: tuple[str, ...] = ()
    command = None
    try:
        if window is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "triage job has no owned closed window")
        context = build_triage_context(ctx, store, window, owner_handles)
        cached = runs.completed(ctx, window.window_id, PROMPT_VERSION, model.model_name)
        if cached is not None and cached.output is not None:
            # A completed output is reusable only while its source revisions remain retained.
            previous = [
                w
                for w in windows.list_windows(ctx, WindowState.CLOSED)
                if w.connection_id == window.connection_id
                and w.resource_id == window.resource_id
                and w.opened_at < window.opened_at
            ]
            dependencies = (*window.event_ids, *(previous[-1].event_ids if previous else ()))
            if any(store.events.get_body(ctx, event_id) is None for event_id in dependencies):
                raise PaError(ErrorCategory.STALE_REVISION, "cached triage evidence was erased")
            context, _, _ = fit_context(context, repair=budget.repairs_used > 0)
            with store.writer.transaction() as conn:
                runs.validate_in(conn, ctx, job.job_id, worker_id, clock.now(), _sources(context))
            command, _ = derive_command(context, cached.output, cached.outcome.started_at)
            if command is not None:
                linker.create_or_link(ctx, command)
            return store.jobs.complete(ctx, job.job_id, worker_id, JobState.SUCCEEDED, clock.now())
        stage = "recovery"
        if budget.calls_used > 0:
            # Missing terminal output leaves elapsed time and repair phase unrecoverable.
            raise PaError(
                ErrorCategory.BUDGET_EXHAUSTED,
                "prior triage attempt has no reusable completed result; recovery stopped",
            )
        if context.new:
            agent = Agent(
                model,
                output_type=NativeOutput(TriageExtraction),
                instructions=SYSTEM_PROMPT,
                retries=0,
            )
            for attempt in range(3):
                stage = "context"
                _, estimate = render_and_estimate(context, repair=attempt > 0)
                context, prompt, estimate = fit_context(context, repair=attempt > 0)
                stage = "budget"
                budget.check_call(repair=attempt > 0)
                timeout = min(60.0, budget.remaining_ms / 1000)
                stage = "publish"
                reserved = budget.charged(active_ms=0, repair=attempt > 0)
                # Reserve before dispatch: a dead process must not erase an attempted call.
                with store.writer.transaction() as conn:
                    runs.validate_in(
                        conn, ctx, job.job_id, worker_id, clock.now(), _sources(context)
                    )
                    episodes.save_in(conn, ctx, reserved, clock.now())
                budget = reserved
                stage = "model"
                call_usage = RunUsage()
                started = clock.monotonic()
                try:
                    with fail_after(timeout):
                        result = await agent.run(
                            prompt,
                            model_settings=role_settings(
                                thinking=False,
                                max_tokens=TRIAGE_BUDGET.output_tokens,
                                timeout_s=timeout,
                            ),
                            usage_limits=UsageLimits(request_limit=1),
                            usage=call_usage,
                        )
                    output = result.output
                except UnexpectedModelBehavior:
                    if attempt == 2:
                        raise PaError(
                            ErrorCategory.VERIFIER_FAILED, "triage output failed schema validation"
                        ) from None
                finally:
                    usage.incr(call_usage)
                    active_ms = max(0, math.ceil((clock.monotonic() - started) * 1000))
                    budget = budget.model_copy(
                        update={"active_ms_used": budget.active_ms_used + active_ms}
                    )
                    episodes.save(ctx, budget, clock.now())
                if budget.remaining_ms == 0:
                    stage = "budget"
                    raise PaError(
                        ErrorCategory.BUDGET_EXHAUSTED, "active time used up before publication"
                    )
                if output is not None:
                    break
            if output is not None:
                command, notes = derive_command(context, output, started_at)
        stage = "publish"
        outcome = RunOutcome(
            run_id=RunId(new_id("run")),
            episode_id=budget.episode_id,
            owner_id=ctx.owner_id,
            job_id=job.job_id,
            status=RunStatus.COMPLETED,
            model_id=model.model_name,
            prompt_version=PROMPT_VERSION,
            model_calls=budget.calls_used - initial_calls,
            started_at=started_at,
            ended_at=clock.now(),
            estimated_input_tokens=estimate,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            failure_stage="quotes_dropped:" + ",".join(notes) if notes else None,
        )
        runs.record(
            ctx,
            outcome,
            budget,
            window.window_id,
            output,
            worker_id=worker_id,
            sources=_sources(context),
        )
    except (ModelAPIError, TimeoutError):
        failure = Failure(
            category=ErrorCategory.SOURCE_UNAVAILABLE, message="triage model is unavailable"
        )
        status = RunStatus.FAILED
    except PaError as exc:
        failure = exc.failure
        status = (
            RunStatus.BUDGET_EXHAUSTED
            if exc.category is ErrorCategory.BUDGET_EXHAUSTED
            else RunStatus.FAILED
        )
    if failure is not None:
        outcome = RunOutcome(
            run_id=RunId(new_id("run")),
            episode_id=budget.episode_id,
            owner_id=ctx.owner_id,
            job_id=job.job_id,
            status=status,
            model_id=model.model_name,
            prompt_version=PROMPT_VERSION,
            model_calls=budget.calls_used - initial_calls,
            started_at=started_at,
            ended_at=clock.now(),
            estimated_input_tokens=estimate,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            failure=failure,
            failure_stage=stage,
        )
        runs.record(
            ctx,
            outcome,
            budget,
            None if window is None else window.window_id,
            None,
            worker_id=worker_id,
        )
    elif command is not None:
        # The validated run is durable before the idempotent linker sees the command.
        linker.create_or_link(ctx, command)
    return store.jobs.complete(
        ctx,
        job.job_id,
        worker_id,
        JobState.SUCCEEDED if failure is None else JobState.FAILED,
        clock.now(),
    )


async def process_triage_jobs(
    ctx: TrustedContext,
    store: Store,
    model: Model,
    linker: ObligationLinker,
    owner_handles: Collection[str],
    clock: Clock,
    worker_id: str,
    lease_for: timedelta,
) -> tuple[Job, ...]:
    """Drain only this owner's due triage-window jobs, serially; no tool/provider dispatch.

    Only the guarded local model (request admission, no retries, no streaming) or an offline
    test model may run triage; a hand-built OllamaModel would skip the wire guard."""
    if not isinstance(model, (_AdmittedOllamaModel, FunctionModel, TestModel)):
        raise PaError(ErrorCategory.PERMISSION_DENIED, "triage requires the guarded local model")
    completed: list[Job] = []
    while True:
        job = store.jobs.lease_next(
            ctx, worker_id, clock.now(), lease_for, kinds=(JobKind.TRIAGE_WINDOW,)
        )
        if job is None:
            return tuple(completed)
        completed.append(
            await _process(ctx, store, model, linker, owner_handles, clock, worker_id, job)
        )
