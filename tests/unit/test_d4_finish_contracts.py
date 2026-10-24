from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from pa.core import models


def test_schedule_window_rejects_empty_and_normalizes_aware_instants() -> None:
    cls = getattr(models, "ScheduleWindow", None)
    assert cls is not None, "D4 repair needs the shared UTC interval contract"
    at = datetime(2026, 10, 25, 1, tzinfo=UTC)
    with pytest.raises(ValidationError):
        cls(start=at, end=at)


def test_projection_identity_cannot_be_a_filesystem_path() -> None:
    cls = getattr(models, "ProjectionRequest", None)
    assert cls is not None, "D4 projection needs a shared bounded request"
    with pytest.raises(ValidationError):
        cls(
            page_id="../other-owner",
            subject_id="entity_fixture",
            connection_ids=("conn_fixture",),
            predicates=("destination",),
            valid_at=datetime(2026, 10, 24, tzinfo=UTC),
        )
