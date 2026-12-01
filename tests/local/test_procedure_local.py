"""D7b on the real local model: two owners' learned procedures, two different repaired slots.

The integration owner runs this (single GPU queue); it is not part of the offline suite.
Synthetic data only. The windows are the D7 scenario's two personas moved inside the fixture's
working time (09:00-17:00 UTC on 25 Oct 2026, 10:00-18:00 Brussels after the clocks go back): one
prefers the late morning, the other the late afternoon. Whatever the model writes, the slot is
computed by code from the pinned procedure, so the two slots must differ and must equal the
code-computed ones.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic_ai import models
from tests.integration.skill_support import SKILL
from tests.integration.test_procedure_injection import rig

from pa.agents.llm import build_local_model
from pa.agents.runtime import NextStepService
from pa.core.clock import ModelReplayClock
from pa.core.models import SpecialistDomain
from pa.ops.config import Settings
from pa.ops.d5_fixture import FIXTURE_NOW
from pa.skills.selection import repair_with_procedure

pytestmark = [pytest.mark.local_model, pytest.mark.anyio]

PERSONA_WINDOWS = {"persona_a": "11:00-13:00", "persona_b": "16:00-18:00"}


async def test_two_owners_procedures_give_different_slots_on_the_real_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    # BaseSettings supports _env_file; its synthesized signature omits that private option.
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - runtime-only argument
    model = build_local_model(settings)
    slots = {}
    try:
        for label, window in PERSONA_WINDOWS.items():
            async with rig(tmp_path, SpecialistDomain.SCHEDULE, label) as r:
                learned = r.install(window=window)
                service = NextStepService(
                    r.store, ModelReplayClock(FIXTURE_NOW), model, procedures=r.pinned()
                )
                publication = await service.prepare(r.ctx, r.handoff)
                result = publication.result
                assert result.repair is not None and result.repair.slot is not None
                assert f"procedure {SKILL}@{learned.manifest.version}" in result.constraints
                assert f"procedure_hash {learned.content_hash}" in result.constraints
                assert not any("not met" in c for c in result.constraints)
                schedule = r.handoff.schedule
                assert schedule is not None
                expected = repair_with_procedure(r.ctx, learned, schedule)
                assert result.repair == expected.result  # code decided the slot, not the model
                trace = publication.trace
                assert trace.budget.calls_used <= 8 and trace.budget.active_ms_used <= 120_000
                assert all(a.estimated_input_tokens <= 6144 for a in trace.request_accounting)
                slots[label] = result.repair.slot
    finally:
        await model.client.close()
    assert slots["persona_a"] != slots["persona_b"]
