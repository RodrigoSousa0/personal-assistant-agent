"""F1: a hard-killed specialist leaves a `pending` claim; trusted recovery retires it explicitly.

The plan forbids silently attempting an interrupted request again, so recovery never resumes it:
the claim becomes `invalidated`, which keeps the request key and its episode closed. Each test
names the consequence it proves.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pa import app
from pa.agents.runtime import NextStepService, recover_interrupted_specialist_claims
from pa.core.clock import VirtualClock
from pa.core.ids import EpisodeId, OwnerId
from pa.core.models import (
    EpisodeBudget,
    RuntimeMode,
    SpecialistHandoff,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.runs import EpisodeRepository, episode_id_for_job
from pa.db.store import Store, open_store
from tests.integration.test_assistant_workflows import NOW, handoff, scripted_model, seed

pytestmark = pytest.mark.anyio

OTHER = OwnerId("owner_other")


def owner_ctx() -> TrustedContext:
    return issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)


def other_ctx() -> TrustedContext:
    return issue_trusted_context(OTHER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)


def claim_rows(
    store: Store, owner: OwnerId = app.FIXTURE_OWNER
) -> list[tuple[str, str, str | None]]:
    """(request_key, state, output_json) of the owner's specialist claims."""
    with store.db.reader() as conn:
        rows = conn.execute(
            "SELECT request_key, state, output_json FROM specialist_runs WHERE owner_id = ?"
            " ORDER BY request_key",
            (owner,),
        ).fetchall()
    return [(r["request_key"], r["state"], r["output_json"]) for r in rows]


def strand(
    service: NextStepService, store: Store, ctx: TrustedContext, request: SpecialistHandoff
) -> EpisodeBudget:
    """Leave a `pending` claim through the real `_claim` path, as a killed process would."""
    episode = EpisodeRepository(store.db).get_or_create(ctx, request.job_id, NOW)
    assert service._claim(ctx, request, episode) is None
    return episode


def insert_foreign_pending_claim(store: Store) -> None:
    stamp = to_text(NOW)
    with store.writer.transaction() as conn:
        conn.execute("INSERT INTO owners (owner_id, created_at) VALUES (?, ?)", (OTHER, stamp))
        conn.execute(
            "INSERT INTO episodes (episode_id, owner_id, max_calls, max_active_ms, max_repairs,"
            " calls_used, active_ms_used, repairs_used, cancelled, created_at, updated_at)"
            " VALUES ('episode_other', ?, 8, 120000, 2, 0, 0, 0, 0, ?, ?)",
            (OTHER, stamp, stamp),
        )
        conn.execute(
            "INSERT INTO specialist_runs (owner_id, request_key, request_hash, episode_id,"
            " owner_epoch, state) VALUES (?, 'foreign', 'sha256:x', 'episode_other', 0, 'pending')",
            (OTHER,),
        )


async def test_recovery_retires_pending_claims_and_their_buffers_and_repeats_as_zero(
    tmp_path: Path,
) -> None:
    path = tmp_path / "recover.db"
    await seed(path)
    ctx = owner_ctx()
    with open_store(path) as store:
        service = NextStepService(store, VirtualClock(NOW), scripted_model([]))
        request = handoff(store)
        strand(service, store, ctx, request)
        with store.writer.transaction() as conn:
            for key in ("specialist:deadline", "manual:unrelated"):
                conn.execute(
                    "INSERT INTO preparations (proposal_id, owner_id, request_key, obligation_id,"
                    " obligation_revision, owner_epoch, payload_hash, payload_json, state,"
                    " created_at) VALUES (?, ?, ?, ?, ?, ?, 'sha256:x', '{}', 'ready', ?)",
                    (
                        "prop_" + key,
                        ctx.owner_id,
                        key,
                        request.obligation_id,
                        request.obligation_revision,
                        request.owner_epoch,
                        to_text(NOW),
                    ),
                )
        assert claim_rows(store) == [("deadline", "pending", None)]

        assert recover_interrupted_specialist_claims(store, ctx) == 1

        assert claim_rows(store) == [("deadline", "invalidated", None)]
        with store.db.reader() as conn:
            buffers = conn.execute(
                "SELECT request_key, state, payload_json FROM preparations ORDER BY request_key"
            ).fetchall()
        # Only the interrupted specialist's own unreleased buffer is retired.
        assert [tuple(b) for b in buffers] == [
            ("manual:unrelated", "ready", "{}"),
            ("specialist:deadline", "invalidated", None),
        ]
        assert recover_interrupted_specialist_claims(store, ctx) == 0
        assert claim_rows(store) == [("deadline", "invalidated", None)]


async def test_after_recovery_the_same_request_key_is_budget_exhausted_without_a_model_call(
    tmp_path: Path,
) -> None:
    path = tmp_path / "same-key.db"
    await seed(path)
    ctx = owner_ctx()
    calls: list[str] = []
    with open_store(path) as store:
        service = NextStepService(store, VirtualClock(NOW), scripted_model(calls))
        request = handoff(store)
        strand(service, store, ctx, request)
        recover_interrupted_specialist_claims(store, ctx)

        with pytest.raises(PaError) as same:
            await service.prepare(ctx, request)

        # Pre-recovery the claim was pending; now it is invalidated with no reusable output.
        assert same.value.category is ErrorCategory.BUDGET_EXHAUSTED
        assert "no reusable completed output" in str(same.value)
        assert calls == []
        assert claim_rows(store) == [("deadline", "invalidated", None)]


async def test_after_recovery_a_new_request_key_for_the_same_episode_cannot_resume(
    tmp_path: Path,
) -> None:
    path = tmp_path / "new-key.db"
    await seed(path)
    ctx = owner_ctx()
    calls: list[str] = []
    with open_store(path) as store:
        service = NextStepService(store, VirtualClock(NOW), scripted_model(calls))
        request = handoff(store)
        strand(service, store, ctx, request)
        fresh = request.model_copy(update={"request_key": "fresh"})

        with pytest.raises(PaError) as blocked:
            await service.prepare(ctx, fresh)
        # Without recovery the unique index is what blocks the episode, for ever.
        assert blocked.value.category is ErrorCategory.BUDGET_EXHAUSTED
        assert "another specialist owns this episode" in str(blocked.value)

        recover_interrupted_specialist_claims(store, ctx)
        with pytest.raises(PaError) as poisoned:
            await service.prepare(ctx, fresh)

        assert poisoned.value.category is ErrorCategory.BUDGET_EXHAUSTED
        assert "invalidated episode cannot resume" in str(poisoned.value)
        assert calls == []
        assert claim_rows(store) == [("deadline", "invalidated", None)]  # no claim for "fresh"


async def test_after_recovery_a_different_episode_for_the_same_obligation_claims_normally(
    tmp_path: Path,
) -> None:
    path = tmp_path / "other-episode.db"
    await seed(path)
    ctx = owner_ctx()
    with open_store(path) as store:
        service = NextStepService(store, VirtualClock(NOW), scripted_model([]))
        request = handoff(store)
        strand(service, store, ctx, request)
        recover_interrupted_specialist_claims(store, ctx)
        stamp = to_text(NOW)
        with store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO episodes (episode_id, owner_id, max_calls, max_active_ms,"
                " max_repairs, calls_used, active_ms_used, repairs_used, cancelled, created_at,"
                " updated_at) VALUES ('episode_second', ?, 8, 120000, 2, 0, 0, 0, 0, ?, ?)",
                (ctx.owner_id, stamp, stamp),
            )
        second = EpisodeRepository(store.db).get(ctx, EpisodeId("episode_second"))
        assert second is not None
        again = request.model_copy(update={"request_key": "second"})

        assert service._claim(ctx, again, second) is None

        assert claim_rows(store) == [
            ("deadline", "invalidated", None),
            ("second", "pending", None),
        ]


async def test_recovery_is_owner_scoped(tmp_path: Path) -> None:
    path = tmp_path / "owners.db"
    await seed(path)
    ctx = owner_ctx()
    with open_store(path) as store:
        service = NextStepService(store, VirtualClock(NOW), scripted_model([]))
        strand(service, store, ctx, handoff(store))
        insert_foreign_pending_claim(store)

        assert recover_interrupted_specialist_claims(store, ctx) == 1
        assert claim_rows(store, OTHER) == [("foreign", "pending", None)]
        assert claim_rows(store) == [("deadline", "invalidated", None)]

        # The other owner's own recovery retires only its own claim.
        assert recover_interrupted_specialist_claims(store, other_ctx()) == 1
        assert claim_rows(store, OTHER) == [("foreign", "invalidated", None)]


async def test_recovery_never_resets_the_episode_budget(tmp_path: Path) -> None:
    path = tmp_path / "budget.db"
    await seed(path)
    ctx = owner_ctx()
    with open_store(path) as store:
        service = NextStepService(store, VirtualClock(NOW), scripted_model([]))
        request = handoff(store)
        episode = strand(service, store, ctx, request)
        episodes = EpisodeRepository(store.db)
        spent = episode.model_copy(update={"calls_used": 3, "active_ms_used": 4_000})
        episodes.save(ctx, spent, NOW)
        before = episodes.get(ctx, episode_id_for_job(request.job_id))
        assert before is not None and (before.calls_used, before.active_ms_used) == (3, 4_000)

        recover_interrupted_specialist_claims(store, ctx)

        assert episodes.get(ctx, episode_id_for_job(request.job_id)) == before


async def test_a_pending_claim_survives_a_restart_and_recovery_still_applies(
    tmp_path: Path,
) -> None:
    path = tmp_path / "restart.db"
    await seed(path)
    ctx = owner_ctx()
    calls: list[str] = []
    with open_store(path) as first:
        request = handoff(first)
        strand(
            NextStepService(first, VirtualClock(NOW), scripted_model(calls)), first, ctx, request
        )

    # A new Store on the same file, as after a crash and restart.
    with open_store(path) as second:
        assert claim_rows(second) == [("deadline", "pending", None)]
        service = NextStepService(second, VirtualClock(NOW), scripted_model(calls))
        with pytest.raises(PaError) as stranded:
            await service.prepare(ctx, request)
        assert stranded.value.category is ErrorCategory.BUDGET_EXHAUSTED

        assert recover_interrupted_specialist_claims(second, ctx) == 1

        assert claim_rows(second) == [("deadline", "invalidated", None)]
        with pytest.raises(PaError) as retired:
            await service.prepare(ctx, request)
        assert retired.value.category is ErrorCategory.BUDGET_EXHAUSTED
        assert calls == []
