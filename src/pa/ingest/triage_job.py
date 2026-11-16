"""Serial, lease-scoped triage with explicit repairs and cumulative persisted budgets."""

from __future__ import annotations

import logging
import math
import sqlite3
from collections.abc import Collection
from datetime import datetime, timedelta

from anyio import fail_after
from pydantic_ai import Agent, NativeOutput
from pydantic_ai.exceptions import (
    ModelAPIError,
    ModelConnectionError,
    ModelHTTPError,
    UnexpectedModelBehavior,
)
from pydantic_ai.models import Model
from pydantic_ai.usage import RunUsage

from pa.agents.hosted_wait import HostedWait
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
from pa.ingest.chat_gate import ChatAccess, ChatGate
from pa.ingest.triage import (
    DEFAULT_UNDATED_MAX_AGE,
    SKIPPED_PREFIX,
    TriageContext,
    build_triage_context,
    derive_command,
    fit_context,
    render_and_estimate,
)
from pa.ingest.triage_fit import (
    FIT_FAILURE_MESSAGE,
    FIT_FAILURE_STAGE,
    OLD_FIT_FAILURE_STAGE,
    fit_stage,
)
from pa.ingest.triage_prompt import PROMPT_VERSION, SYSTEM_PROMPT

_LOG = logging.getLogger(__name__)

# A job whose model could not be reached waits this long, doubling with each attempt up to the
# cap. `attempt` counts leases, so the first deferral waits the base.
UNAVAILABLE_BACKOFF_BASE = timedelta(minutes=1)
UNAVAILABLE_BACKOFF_CAP = timedelta(minutes=16)

# Attempts (leases) a job may spend meeting a model that is not running: after this many it ends
# as a failed window instead of waiting for ever. With the backoff capped at 16 minutes this is a
# little over two hours of outage.
UNAVAILABLE_MAX_ATTEMPTS = 12
# Attempts after which a transient store fault (sqlite3.Error, OSError) stops being retried with
# the lease and ends the job.
TRANSIENT_MAX_ATTEMPTS = 3
# The `failure_stage` of a run that ended inside the model call. The supervisor reads it to tell
# a model that is failing (stop feeding it windows) from a window that is itself the problem.
MODEL_STAGE = "model"
# Attempts after which any job is ended without more work: a process that dies in the same place
# each time would otherwise lease it for ever.
MAX_JOB_ATTEMPTS = 20

# The most one triage call may run: the timeout given to the model, and so what a call whose
# outcome is unknown is conservatively assumed to have used.
CALL_TIMEOUT_S = 60.0
LOST_CALL_CHARGE_MS = int(CALL_TIMEOUT_S * 1000)
# Stage marker on a completed run that was prompted again after its first call was lost to a
# kill. Content-free; it sits beside the fit and quote notes in `failure_stage`.
RECOVERED_AFTER_LOST_CALL = "recovered_after_lost_call"
# What recovery used to say for every window whose earlier call reached the model. Runs written
# before the retry carry exactly this pair (stage `recovery`), which `requeue_lost_call_windows`
# selects once; the current refusal says something else, so it is never selected again.
OLD_RECOVERY_MESSAGE = "prior triage attempt has no reusable completed result; recovery stopped"
OLD_RECOVERY_STAGE = "recovery"
LOST_CALL_NO_ROOM_MESSAGE = (
    "an earlier triage call was lost and the episode has no calls or time left to ask again"
)


def never_reached_model(exc: BaseException) -> bool:
    """True when `exc` proves the prompt never left this machine, so the call is not a re-prompt.

    A `HostedWait` counts: the hosted model refused before any inference (budget, cap, pause, key,
    credit, usage file), so nothing was generated and asking again later is not a re-prompt.
    Otherwise only a `ModelConnectionError` that the model library itself places in the `pool`
    (waiting for a free local connection) or `connect` (opening the connection: refused, DNS)
    phase counts. Every other stage (`write`, `read`), a transport error that names no stage, an
    HTTP status and a timeout of the whole call may have reached the model, and stay failures."""
    if isinstance(exc, HostedWait):
        return True
    if isinstance(exc, ModelHTTPError) or not isinstance(exc, ModelConnectionError):
        return False
    return exc.phase in ("pool", "connect")


def _retry_later(exc: Exception, job: Job) -> bool:
    """A store or file-system fault that may pass: the job is left to its lease and tried again,
    until it has used `TRANSIENT_MAX_ATTEMPTS`."""
    return isinstance(exc, sqlite3.Error | OSError) and job.attempt < TRANSIENT_MAX_ATTEMPTS


def _unexpected(exc: Exception, stage: str) -> tuple[Failure, RunStatus]:
    """The content-free failure for an exception that is not a typed one. Only the class name is
    logged: the message may quote the window."""
    _LOG.warning("triage job ended on an unexpected error (%s) at %s", type(exc).__name__, stage)
    failure = Failure(
        category=ErrorCategory.INVALID_INPUT, message="triage could not process this window"
    )
    return failure, RunStatus.FAILED


class _Reused(Exception):
    """The window's answer is already stored: skip the model and go on to link and finish."""


def _unavailable_wait(attempt: int) -> timedelta:
    return min(UNAVAILABLE_BACKOFF_BASE * 2 ** max(0, attempt - 1), UNAVAILABLE_BACKOFF_CAP)


def requeue_unfitted_windows(ctx: TrustedContext, store: Store, now: datetime) -> int:
    """Give each window that failed only because the old fit refused it one more try.

    Before `fit-v2` a window too large for one prompt ended as a budget failure with no model
    call, and the job was never retried. The jobs are selected by that exact failure (see
    `JobRepository.requeue_failed_by_last_run`), so a job that failed for any other reason, or
    that already failed under `fit-v2`, is left alone. Returns how many went back to pending.
    """
    return store.jobs.requeue_failed_by_last_run(
        ctx,
        now,
        JobKind.TRIAGE_WINDOW,
        stage=OLD_FIT_FAILURE_STAGE,
        message=FIT_FAILURE_MESSAGE,
    )


def requeue_lost_call_windows(ctx: TrustedContext, store: Store, now: datetime) -> int:
    """Give each window that the old recovery rule failed for good one more try.

    Before the retry, a window whose first call reached the model and was lost to a kill ended as
    a budget failure at stage `recovery` with this exact message and no recorded call, so that
    mail was never triaged. Triage is a read-only call with atomic publication, so asking again
    has no external effect; the selection is the same as for the fit requeue and cannot loop: the
    retry records a newer run, and a refusal by the current rule carries a different message.
    """
    return store.jobs.requeue_failed_by_last_run(
        ctx,
        now,
        JobKind.TRIAGE_WINDOW,
        stage=OLD_RECOVERY_STAGE,
        message=OLD_RECOVERY_MESSAGE,
    )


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
    undated_max_age: timedelta,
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
    recovered = False
    lease_held = True
    unreachable = False
    waited = False
    try:
        if job.attempt > MAX_JOB_ATTEMPTS:
            raise PaError(
                ErrorCategory.BUDGET_EXHAUSTED, "triage job gave up after repeated attempts"
            )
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
            stage = FIT_FAILURE_STAGE
            context, _, _ = fit_context(context, repair=budget.repairs_used > 0)
            with store.writer.transaction() as conn:
                runs.validate_in(conn, ctx, job.job_id, worker_id, clock.now(), _sources(context))
            command, _ = derive_command(
                context, cached.output, cached.outcome.started_at, undated_max_age
            )
            raise _Reused
        stage = "recovery"
        if budget.calls_used > 0 and context.new:
            # A call was reserved and no answer was stored: the process died while it ran. Its
            # elapsed time is unknown, so charge the full per-call timeout and prompt once more
            # if the episode still has room. A process life leaves at most one such call (earlier
            # ones finished and were charged), so one charge per recovery covers it, and it is
            # saved together with the next reservation: a crash in between repeats the same
            # arithmetic. A second lost call meets the same rule and the budget stops it. Once
            # the repairs are used the lost call may have been the last repair: no new prompt.
            charged = budget.model_copy(
                update={"active_ms_used": budget.active_ms_used + LOST_CALL_CHARGE_MS}
            )
            try:
                charged.check_call()
            except PaError:
                raise PaError(ErrorCategory.BUDGET_EXHAUSTED, LOST_CALL_NO_ROOM_MESSAGE) from None
            if budget.repairs_used >= budget.max_repairs:
                raise PaError(ErrorCategory.BUDGET_EXHAUSTED, LOST_CALL_NO_ROOM_MESSAGE)
            budget = charged
            recovered = True
        if context.new:
            agent = Agent(
                model,
                output_type=NativeOutput(TriageExtraction),
                instructions=SYSTEM_PROMPT,
                retries=0,
            )
            for attempt in range(3):
                stage = FIT_FAILURE_STAGE
                _, estimate = render_and_estimate(context, repair=attempt > 0)
                context, prompt, estimate = fit_context(context, repair=attempt > 0)
                stage = "budget"
                budget.check_call(repair=attempt > 0)
                timeout = min(CALL_TIMEOUT_S, budget.remaining_ms / 1000)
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
                stage = MODEL_STAGE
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
                    # Only the very first call can be given back: a deferral after an earlier
                    # call would be recovered as a lost call and charged a full timeout for a
                    # prompt that never left, so it is a failure now. A job that has waited out
                    # `UNAVAILABLE_MAX_ATTEMPTS` leases fails instead of waiting for ever.
                    # A hosted wait is not such a lease: the provider's door was closed (no
                    # connection, a budget, a pause), which is no fault of this window, and
                    # the supervisor holds the work until it opens. An outage of a night
                    # used to fail a window for every twelve knocks.
                    waited = isinstance(exc, HostedWait)
                    if (
                        before_call.calls_used > 0
                        or (job.attempt > UNAVAILABLE_MAX_ATTEMPTS and not waited)
                        or not never_reached_model(exc)
                    ):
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
                    # One transaction: the call given back, a content-free trace that the model
                    # was not reachable (so a repeat is visible) and the job back to pending.
                    trace = RunOutcome(
                        run_id=RunId(new_id("run")),
                        episode_id=budget.episode_id,
                        owner_id=ctx.owner_id,
                        job_id=job.job_id,
                        status=RunStatus.UNAVAILABLE,
                        model_id=model.model_name,
                        prompt_version=PROMPT_VERSION,
                        model_calls=0,
                        started_at=started_at,
                        ended_at=now,
                        estimated_input_tokens=estimate,
                        input_tokens=0,
                        output_tokens=0,
                        failure=Failure(
                            category=ErrorCategory.SOURCE_UNAVAILABLE,
                            message="triage model was not reachable",
                        ),
                        failure_stage="model_unreachable",
                    )
                    with store.writer.transaction() as conn:
                        episodes.release_call_in(
                            conn, ctx, budget.episode_id, reserved.calls_used, now
                        )
                        runs.record_in(
                            conn,
                            ctx,
                            trace,
                            before_call,
                            window.window_id,
                            None,
                            worker_id=worker_id,
                        )
                        return store.jobs.defer_in(
                            conn,
                            ctx,
                            job.job_id,
                            worker_id,
                            # After a wait the supervisor's hold decides when to look again.
                            now if waited else now + _unavailable_wait(job.attempt),
                            now,
                            uncounted=waited,
                        )
                if budget.remaining_ms == 0:
                    stage = "budget"
                    raise PaError(
                        ErrorCategory.BUDGET_EXHAUSTED, "active time used up before publication"
                    )
                if output is not None:
                    break
            if output is not None:
                command, notes = derive_command(context, output, started_at, undated_max_age)
        stage = "publish"
        dropped = [n for n in notes if not n.startswith(SKIPPED_PREFIX)]
        skipped = [n for n in notes if n.startswith(SKIPPED_PREFIX)]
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
            failure_stage=";".join(
                part
                for part in (
                    None if context is None else fit_stage(context.cut, context.left_out),
                    RECOVERED_AFTER_LOST_CALL if recovered else None,
                    "quotes_dropped:" + ",".join(dropped) if dropped else None,
                    *skipped,
                )
                if part
            )
            or None,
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
    except _Reused:
        pass  # the stored answer stands; `command` is its link command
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
        # A bug, bad input or a store fault: without this the job stays leased and comes back
        # every lease period with `attempt` growing for ever. A fault that may pass is left to
        # the lease for a few attempts first.
        if _retry_later(exc, job):
            raise
        failure, status = _unexpected(exc, stage)
    if failure is None and command is not None and lease_held:
        # The run (or the stored answer) is durable before the idempotent linker sees the
        # command. A linker that raises must not wedge the queue: the job ends as a failed,
        # content-free run, except for a fault that may pass, which the lease retries.
        stage = "link"
        try:
            linker.create_or_link(ctx, command)
        except PaError as exc:
            failure = exc.failure
            status = (
                RunStatus.BUDGET_EXHAUSTED
                if exc.category is ErrorCategory.BUDGET_EXHAUSTED
                else RunStatus.FAILED
            )
        except Exception as exc:
            if _retry_later(exc, job):
                raise
            failure, status = _unexpected(exc, stage)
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
    return store.jobs.complete(
        ctx,
        job.job_id,
        worker_id,
        JobState.SUCCEEDED if failure is None else JobState.FAILED,
        clock.now(),
    )


def _gated(
    ctx: TrustedContext,
    store: Store,
    job: Job,
    gate: ChatGate | None,
    worker_id: str,
    clock: Clock,
) -> Job | None:
    """The job as finished or postponed when its chat is not open to processing, else None. A
    chat the owner excluded after its text was staged is not read from storage either: its job
    ends without a model call. An exclusion list that cannot be read only postpones the job."""
    if gate is None or job.source_event_id is None:
        return None
    window = WindowRepository(store.db).closed_window_ending_with(ctx, job.source_event_id)
    if window is None:
        return None
    with store.db.reader() as conn:
        row = conn.execute(
            "SELECT provider FROM connections WHERE owner_id = ? AND connection_id = ?",
            (ctx.owner_id, window.connection_id),
        ).fetchone()
    access = gate("" if row is None else row["provider"], window.resource_id)
    now = clock.now()
    if access is ChatAccess.EXCLUDED:
        return store.jobs.complete(ctx, job.job_id, worker_id, JobState.FAILED, now)
    if access is ChatAccess.UNKNOWN:
        with store.writer.transaction() as conn:
            return store.jobs.defer_in(
                conn, ctx, job.job_id, worker_id, now + _unavailable_wait(job.attempt), now
            )
    return None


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
    chat_gate: ChatGate | None = None,
    undated_max_age: timedelta = DEFAULT_UNDATED_MAX_AGE,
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
        held = _gated(ctx, store, job, chat_gate, worker_id, clock)
        if held is not None:
            completed.append(held)
            if held.state is JobState.PENDING:
                break  # the exclusions cannot be read: the rest would wait for the same file
            continue
        done = await _process(
            ctx, store, model, linker, owner_handles, clock, worker_id, job, undated_max_age
        )
        completed.append(done)
        if done.state is JobState.PENDING:
            break
    return tuple(completed)
