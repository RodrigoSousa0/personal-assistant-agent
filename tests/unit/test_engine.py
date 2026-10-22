from __future__ import annotations

import pytest

from pa.ops.engine import (
    has_wal_reset_fix,
    owner_timezone_profile,
    sqlite_profile,
    version_tuple,
)


@pytest.mark.parametrize(
    ("version", "fixed"),
    [
        ("3.51.3", True),
        ("3.53.1", True),
        ("3.51.2", False),
        ("3.50.7", True),
        ("3.50.6", False),
        ("3.44.6", True),
        ("3.44.5", False),
        ("3.45.1", False),
        ("4.0", True),
    ],
)
def test_wal_reset_fix_versions(version: str, fixed: bool) -> None:
    assert has_wal_reset_fix(version_tuple(version)) is fixed


def test_sqlite_profile_reads_the_loaded_engine() -> None:
    profile = sqlite_profile()
    assert profile.version
    assert profile.source_id
    assert profile.wal
    assert profile.foreign_keys


def test_owner_time_zone_has_the_2026_dst_change() -> None:
    profile = owner_timezone_profile()
    assert profile.available, profile.source
    assert profile.dst_transition_ok
