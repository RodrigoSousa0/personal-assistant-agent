from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from pa.core import clock as clock_module
from pa.core.clock import ModelReplayClock
from pa.core.ids import EpisodeId
from pa.core.models import EpisodeBudget


def test_model_replay_charges_real_elapsed_time_while_source_wall_time_is_fixed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    elapsed = [10.0]
    monkeypatch.setattr(clock_module.time, "monotonic", lambda: elapsed[0])
    source_time = datetime(2026, 10, 24, 17, 7, tzinfo=UTC)
    clock = ModelReplayClock(source_time)
    before = clock.monotonic()
    elapsed[0] = 11.25
    budget = EpisodeBudget(episode_id=EpisodeId("ep_replay")).charged(
        active_ms=round((clock.monotonic() - before) * 1_000)
    )
    assert budget.active_ms_used == 1_250
    assert budget.remaining_ms == 118_750
    assert clock.now() == source_time


def test_replaying_a_wall_clock_jump_does_not_spend_or_extend_the_active_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    elapsed = [10.0]
    monkeypatch.setattr(clock_module.time, "monotonic", lambda: elapsed[0])
    clock = ModelReplayClock(datetime(2026, 10, 25, 0, 55, tzinfo=UTC))
    before = clock.monotonic()
    clock.advance(timedelta(hours=1))
    clock.set_wall(datetime(2026, 10, 24, 0, 0, tzinfo=UTC))
    elapsed[0] = 12.0
    assert clock.monotonic() - before == 2.0
    assert clock.now() == datetime(2026, 10, 24, 0, 0, tzinfo=UTC)
