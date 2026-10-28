"""D3.14b item 7 (PATCH-2, from the D3.15 review): projecting one event swallows only the failures a
hostile or damaged body can cause (`PaError`, `ValueError`, `OverflowError`).

Anything else is a defect in this code or its database, and a blanket `except Exception` used to
turn it into "unprojectable" and delete the object's row without a trace. Synthetic data only.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

import pa.memory.calendar_projection as projection_module
from pa.db.store import Store, open_store
from tests.integration.test_calendar_projection import (
    CAL,
    MINUTE,
    T0,
    body,
    ctx,
    event,
    put,
    register,
    routes,
    slot_rows,
)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with open_store(tmp_path / "calendar_projection_errors.db") as opened:
        register(opened, CAL)
        yield opened


@pytest.mark.parametrize("failure", [ValueError("bad"), OverflowError("year out of range")])
def test_a_body_that_cannot_be_read_is_still_unprojectable_and_intake_goes_on(
    store: Store, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    def broken(text: str) -> object:
        raise failure

    monkeypatch.setattr(projection_module, "parse_calendar_body", broken)
    hostile = event("hostile", "1", body())

    put(store, hostile)  # materialization must not raise

    assert routes(store)[hostile[0].event_id] == ("calendar", "unprojectable")
    assert slot_rows(store) == []
    assert store.jobs.watermark(ctx()) > 0


def test_an_unexpected_failure_is_not_swallowed_and_leaves_the_stored_row_alone(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(store, event("e1", "1", body()))
    assert len(slot_rows(store)) == 1

    def defect(text: str) -> object:
        raise RuntimeError("a bug in the parser, not a hostile invite")

    monkeypatch.setattr(projection_module, "parse_calendar_body", defect)
    newer = event("e1", "2", body(), updated_minute=1)
    store.events.record_source_event(ctx(), *newer)

    with pytest.raises(RuntimeError, match="a bug in the parser"):
        store.jobs.materialize_jobs(ctx(), T0 + 61 * MINUTE)

    # The transaction rolled back: the earlier projection is still there and the event is
    # not recorded as routed, so a fixed build projects it on the next pass.
    assert len(slot_rows(store)) == 1
    assert newer[0].event_id not in routes(store)
