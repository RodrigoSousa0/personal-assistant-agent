"""D5.7 part 2: the `PA_WEB_*` settings and how they reach the web code, offline."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from pa.core.models import RuntimeMode
from pa.ops.config import Settings
from pa.web.reference import ReferenceLimits
from pa.web.wiring import reference_limits


def settings(**values: object) -> Settings:
    return Settings(_env_file=None, mode=RuntimeMode.FIXTURE, **values)  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument


def test_the_defaults_are_the_documented_limits() -> None:
    assert reference_limits(settings()) == ReferenceLimits(
        max_sites=20,
        default_refresh_hours=24,
        ttl_hours=168,
        site_chunk_cap=1500,
        total_chunk_cap=4000,
    )
    assert settings().web_refresh_tick_s == 300


def test_the_environment_sets_every_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "PA_WEB_MAX_SITES": "5",
        "PA_WEB_REFRESH_HOURS": "6",
        "PA_WEB_TTL_HOURS": "48",
        "PA_WEB_SITE_CHUNK_CAP": "100",
        "PA_WEB_TOTAL_CHUNK_CAP": "300",
        "PA_WEB_REFRESH_TICK_S": "60",
    }.items():
        monkeypatch.setenv(name, value)

    loaded = settings()

    assert reference_limits(loaded) == ReferenceLimits(5, 6, 48, 100, 300)
    assert loaded.web_refresh_tick_s == 60


def test_a_site_cap_above_the_total_cap_is_lowered_to_it() -> None:
    limits = reference_limits(settings(web_site_chunk_cap=900, web_total_chunk_cap=300))
    assert (limits.site_chunk_cap, limits.total_chunk_cap) == (300, 300)


@pytest.mark.parametrize(
    "bad",
    [
        {"web_max_sites": 0},
        {"web_max_sites": 101},
        {"web_refresh_hours": 0},
        {"web_refresh_hours": 721},
        {"web_ttl_hours": 0},
        {"web_ttl_hours": 2161},
        {"web_site_chunk_cap": 1},
        {"web_total_chunk_cap": 50_001},
        {"web_refresh_tick_s": 0},
    ],
)
def test_a_limit_outside_its_range_is_refused(bad: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        settings(**bad)
