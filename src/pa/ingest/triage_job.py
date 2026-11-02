"""Serial, lease-scoped triage with explicit repairs and cumulative persisted budgets."""

from __future__ import annotations

import logging
import math
from collections.abc import Collection
from datetime import timedelta

from anyio import fail_after
from pydantic_ai import Agent, NativeOutput
from pydantic_ai.exceptions import (
    ModelAPIError,
    ModelConnectionError,
    ModelHTTPError,
    ModelTimeoutError,
    UnexpectedModelBehavior,
)
from pydantic_ai.models import Model
from pydantic_ai.usage import RunUsage

from pa.agents.llm import is_guarded_model
from pa.agents.roles import TRIAGE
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

_LOG = logging.getLogger(__name__)

# A job whose model could not be reached waits this long, doubling with each attempt up to the
# cap. `attempt` counts leases, so the first deferral waits the base.
UNAVAILABLE_BACKOFF_BASE = timedelta(minutes=1)
UNAVAILABLE_BACKOFF_CAP = timedelta(minutes=16)

# Class names in the cause chain of a connection error. Matching names (not classes) keeps this
# independent of which httpx build the model client vendors. A connect failure means the request
# was never written; a read, write or protocol failure means the server had the prompt.
_NOT_SENT = frozenset({"ConnectError", "ConnectTimeout"})
_SENT = frozenset({"ReadError", "ReadTimeout", "WriteError", "WriteTimeout", "RemoteProtocolError"})


def never_reached_model(exc: BaseException) -> bool:
    """True when `exc` proves the prompt never left this machine: the local model refused or did
    not answer the connection (not running yet, wrong port, DNS), so nothing was read and the
    call is not a re-prompt. An HTTP status, a timeout waiting for the answer and a connection
    that dropped mid-answer all reached the model and stay failures."""
    if isinstance(exc, ModelHTTPError) or not isinstance(exc, ModelAPIError):
        return False
    names: set[str] = set()
    cause: BaseException | None = exc
    while cause is not None:
        names.update(klass.__name__ for klass in type(cause).__mro__)
        cause = cause.__cause__
    if names & _SENT:
        return False
    if names & _NOT_SENT:
        return True
    # No transport detail in the chain: a plain connection error is a failure to connect, but a
    # timeout may equally be a slow answer, so it is not assumed unsent.
    return isinstance(exc, ModelConnectionError) and not isinstance(exc, ModelTimeoutError)


def _unavailable_wait(attempt: int) -> timedelta:
    return min(UNAVAILABLE_BACKOFF_BASE * 2 ** max(0, attempt - 1), UNAVAILABLE_BACKOFF_CAP)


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
    window = (
        None
        if job.source_event_id is None
        else windows.closed_window_ending_with(ctx, job.source_event_id)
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
    lease_held = True
    unreachable = False
    try:
        if window is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "triage job has no owned closed window")
        context = build_triage_context(ctx, store, window, owner_handles)
        cached = runs.completed(ctx, window.window_id, PROMPT_VERSION, model.model_name)
        if cached is not None and cached.output is not None:
            # A completed output is reusable only while its source revisions remain retained.
            previous = windows.previous_closed_window(ctx, window)
            dependencies = (*window.event_ids, *(previous.event_ids if previous else ()))
            if any(store.events.get_body(ctx, event_id) is None for event_id in dependencies):
                raise PaError(ErrorCategory.STALE_REVISION, "cached triage evidence was erased")
            context, _, _ = fit_context(context, repair=budget.repairs_used > 0)
            with store.writer.transaction() as conn:
                runs.validate_in(conn, ctx, job.job_id, worker_id, clock.now(), _sources(context))
            command, _ = derive_command(context, cached.output, cached.outcome.started_at)
            # The answer is already stored: a failure from here on is the linker's or the store's
            # and is retried with the lease, not turned into a failed window.
            stage = "reuse"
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
                before_call = budget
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
                            model_settings=TRIAGE.settings(timeout_s=timeout),
                            usage_limits=TRIAGE.usage_limits(),
                            usage=call_usage,
                        )
                    output = result.output
                except UnexpectedModelBehavior:
                    if attempt == 2:
                        raise PaError(
                            ErrorCategory.VERIFIER_FAILED, "triage output failed schema validation"
                        ) from None
                except ModelAPIError as exc:
                    # Only the very first call can be given back: after an earlier call reached
                    # the model, recovery refuses a second prompt for the same input, so a
                    # deferral would only end in a failure later.
                    if before_call.calls_used > 0 or not never_reached_model(exc):
                        raise
                    unreachable = True
                finally:
                    usage.incr(call_usage)
                    if not unreachable:
                        active_ms = max(0, math.ceil((clock.monotonic() - started) * 1000))
                        budget = budget.model_copy(
                            update={"active_ms_used": budget.active_ms_used + active_ms}
                        )
                        episodes.save(ctx, budget, clock.now())
                if unreachable:
                    now = clock.now()
                    with store.writer.transaction() as conn:
                        episodes.release_call_in(
                            conn, ctx, budget.episode_id, now, repair=attempt > 0
                        )
                        return store.jobs.defer_in(
                            conn,
                            ctx,
                            job.job_id,
                            worker_id,
                            now + _unavailable_wait(job.attempt),
                            now,
                        )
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
        # A model that outlives the lease still has its validated answer stored: recovery will
        # not re-prompt for unchanged input, so a dropped answer would lose the window. The
        # lapsed worker links nothing; the next one reuses the stored answer.
        lease_held = runs.record(
            ctx,
            outcome,
            budget,
            window.window_id,
            output,
            worker_id=worker_id,
            sources=_sources(context),
            keep_if_lease_lapsed=True,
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
    except Exception as exc:
        if stage == "reuse":
            raise
        # A bug or a store fault before the model call: without this the job stays leased and
        # comes back every lease period with `attempt` growing for ever. The class name is
        # logged, never the message: it may quote the window.
        _LOG.warning("triage job ended on an unexpected error (%s)", type(exc).__name__)
        failure = Failure(
            category=ErrorCategory.INVALID_INPUT, message="triage could not process this window"
        )
        status = RunStatus.FAILED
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
    elif command is not None and lease_held:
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
    *,
    limit: int | None = None,
) -> tuple[Job, ...]:
    """Drain only this owner's due triage-window jobs, serially; no tool/provider dispatch.

    `limit` caps how many jobs one call takes, so a caller that holds the model lock can give it
    back between jobs. A job whose model was never reached comes back as PENDING (deferred) and
    ends the drain: the rest of the backlog would meet the same dead server.

    Only the guarded local model (request admission, no retries, no streaming) or an offline
    test model may run triage; a hand-built OllamaModel would skip the wire guard."""
    if not is_guarded_model(model):
        raise PaError(ErrorCategory.PERMISSION_DENIED, "triage requires the guarded local model")
    completed: list[Job] = []
    while limit is None or len(completed) < limit:
        job = store.jobs.lease_next(
            ctx, worker_id, clock.now(), lease_for, kinds=(JobKind.TRIAGE_WINDOW,)
        )
        if job is None:
            break
        done = await _process(ctx, store, model, linker, owner_handles, clock, worker_id, job)
        completed.append(done)
        if done.state is JobState.PENDING:
            break
    return tuple(completed)
