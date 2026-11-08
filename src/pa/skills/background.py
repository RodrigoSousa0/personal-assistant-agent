"""John drafts and tests a workflow in idle time, never activates it (AD-33 part 2, D7.3).

One pass, called from the supervisor's idle loop, does at most two things:

1. **Review.** Record the owner's authenticated corrections that have no lesson yet
   (`LearningService.reconcile_feedback`, the only lesson source wired live), then let
   `LearningService.process_next_review` turn the oldest due review into one inactive candidate.
   At most one review per pass, none within 30 minutes of the last one, at most
   `REVIEWS_PER_DAY` a day. The review holds the model lock for its own call and runs inside its
   persisted two-call episode budget (`learning.EPISODE_MAX_CALLS`), so a restart or a crash
   cannot earn more calls. The spacing and the day count are read from `skill_reviews`, so a
   restart does not reset them.
2. **Validate.** One stored learned candidate, at most one every 5 minutes, goes through the
   development validator (`pa.skills.validation`): no model, no provider, no effect. A passed
   report makes it VALIDATED, which is what the Switch-on notice looks for; a failed report
   rejects it. A candidate is attempted once: a failure is recorded and never retried.

Nothing here activates a version. The owner's Switch-on tap is the only way a learned workflow
becomes active, and this module has no route to it. Only the development learning mode runs;
a frozen or paused policy cancels the queued review without a model call (`LearningService`) and
the registry refuses the report.
"""

from __future__ import annotations

import uuid
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from pydantic_ai.models import Model

from pa.agents.chat_tools import Blocking
from pa.core.clock import Clock, ensure_utc
from pa.core.models import SkillOrigin, SkillVersionState, TrustedContext, ValidationReport
from pa.core.results import PaError
from pa.db.codec import from_text, to_text
from pa.db.store import Store
from pa.skills.learning import LearningService, ReviewOutcome, ReviewStatus
from pa.skills.registry import LearningMode, SkillRegistry
from pa.skills.validation import DevelopmentValidator, development_cases

REVIEW_SPACING = timedelta(minutes=30)
VALIDATION_SPACING = timedelta(minutes=5)
REVIEWS_PER_DAY = 8  # two model calls each at most; spacing alone would allow 48
DAY = timedelta(days=1)


@dataclass(slots=True)
class BackgroundState:
    """What the long-lived caller keeps between passes. A candidate is attempted once per
    process even when its failure could not be stored; a stored failure (REJECTED) is permanent."""

    last_validation: datetime | None = None
    attempted: set[tuple[str, str, str]] = field(default_factory=set)
    worker_id: str = field(default_factory=lambda: "background_" + uuid.uuid4().hex[:12])


@dataclass(frozen=True, slots=True)
class BackgroundPass:
    review: ReviewOutcome | None = None
    report: ValidationReport | None = None
    model_calls: int = 0
    reason: str = ""

    @property
    def worked(self) -> bool:
        return self.review is not None or self.report is not None


def _review_times(store: Store, ctx: TrustedContext, since: datetime) -> list[datetime]:
    """When this owner's reviews last started or ended, newest first. A review counts once it has
    been leased (`attempts > 0`), whatever it ended as."""
    with store.db.reader() as conn:
        rows = conn.execute(
            "SELECT updated_at FROM skill_reviews WHERE owner_id = ? AND attempts > 0"
            " AND updated_at >= ? ORDER BY updated_at DESC",
            (ctx.owner_id, to_text(since)),
        ).fetchall()
    return [from_text(row[0]) for row in rows]


def review_allowed(store: Store, ctx: TrustedContext, now: datetime) -> str | None:
    """None when a review may start now, else a fixed word naming the limit."""
    times = _review_times(store, ctx, now - DAY)
    if times and now - times[0] < REVIEW_SPACING:
        return "spacing"
    if len(times) >= REVIEWS_PER_DAY:
        return "capped"
    return None


def next_candidate(
    registry: SkillRegistry, ctx: TrustedContext, state: BackgroundState
) -> tuple[str, str] | None:
    """The oldest learned candidate not attempted yet: (name, version)."""
    for version in registry.list_versions(ctx):
        key = (version.manifest.name, version.manifest.version, version.content_hash)
        if (
            version.state is SkillVersionState.CANDIDATE
            and version.body is not None
            and version.manifest.provenance.origin is SkillOrigin.LEARNED
            and key not in state.attempted
        ):
            return key[0], key[1]
    return None


def ensure_learning_policy(registry: SkillRegistry, owner_ctx: TrustedContext) -> bool:
    """AD-33 says John drafts and tests alone: with no policy row yet (nothing set it, nobody
    turned it off) the first idle step sets development learning, through the registry's own
    owner-channel API, with no auto-activation. An owner's `/skills learning off` is a row and
    stays. True when it was set now. The caller passes the owner-chat context and only in
    personal mode."""
    if registry.learning_policy(owner_ctx) is not None:
        return False
    registry.set_learning_policy(
        owner_ctx, LearningMode.DEVELOPMENT, auto_activate_non_effect=False
    )
    return True


def foreign_owner_ids(registry: SkillRegistry, ctx: TrustedContext) -> tuple[str, ...]:
    """The IDs (only the IDs) of the other owners this database holds, as a deny list for the
    isolation check: a draft that names one of them leaked from somewhere it should not have. No
    row of theirs is read. A single-owner install has none, and then the structural isolation
    (every query here is keyed by this owner) is all there is."""
    with registry.store.db.reader() as conn:
        rows = conn.execute(
            "SELECT owner_id FROM owners WHERE owner_id <> ? ORDER BY owner_id LIMIT 64",
            (ctx.owner_id,),
        ).fetchall()
    return tuple(row[0] for row in rows)


def validate_next(
    registry: SkillRegistry, ctx: TrustedContext, clock: Clock, state: BackgroundState
) -> ValidationReport | None:
    """Validate one learned candidate if the spacing allows. Synchronous and model-free."""
    now = ensure_utc(clock.now())
    if state.last_validation is not None and now - state.last_validation < VALIDATION_SPACING:
        return None
    found = next_candidate(registry, ctx, state)
    if found is None:
        return None
    name, version = found
    stored = registry.get_version(ctx, name, version)
    if stored is None:
        return None
    state.attempted.add((name, version, stored.content_hash))
    state.last_validation = now
    validator = DevelopmentValidator(registry)
    try:
        return validator.validate_development(
            ctx,
            name,
            version,
            development_cases(ctx.owner_id),
            foreign_identifiers=foreign_owner_ids(registry, ctx),
        )
    except PaError as exc:
        return validator.record_failure(ctx, name, version, f"not validated: {exc.category.value}")


async def run_background_pass(
    ctx: TrustedContext,
    *,
    model: Model,
    store: Store,
    clock: Clock,
    blocking: Blocking,
    state: BackgroundState,
    lock: AbstractAsyncContextManager[object],
) -> BackgroundPass:
    """One idle step: at most one review and at most one validation (see the module docstring)."""
    registry = SkillRegistry(store, clock)
    policy = await blocking(lambda: registry.learning_policy(ctx))
    if policy is None or policy.mode is not LearningMode.DEVELOPMENT:
        return BackgroundPass(reason="learning_off")
    learning = LearningService(store, clock)
    review: ReviewOutcome | None = None
    reason = ""
    limit = await blocking(lambda: review_allowed(store, ctx, ensure_utc(clock.now())))
    if limit is None:
        await blocking(lambda: learning.reconcile_feedback(ctx))
        async with lock:
            review = await learning.process_next_review(ctx, model, state.worker_id)
        if review.status is ReviewStatus.IDLE:
            review = None
    else:
        reason = limit
    report = await blocking(lambda: validate_next(registry, ctx, clock, state))
    return BackgroundPass(
        review=review,
        report=report,
        model_calls=0 if review is None else review.model_calls,
        reason=reason,
    )
