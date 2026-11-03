"""Review B, M4: excluding a WhatsApp chat stops its already stored text being searchable.

The digest never runs for an excluded chat, so retention used to wait for it for ever and the
bodies and chunks stayed. Retention now drops the text of an excluded chat at its next pass
(bodies, chunks, full-text rows, vectors), keeps the derived items (that is "forget this chat",
a separate act), and leaves every other chat to the normal rule. Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.core.models import RetentionState
from pa.db.retention import drop_processed_bodies
from tests.integration.memory_support import T0, MemWorld, build_mem_world
from tests.integration.test_body_retention import (
    CHAT,
    chat_rule,
    chunk,
    has_body,
    scenario,
    search,
    triage,
)


@pytest.fixture
def w(tmp_path: Path) -> Iterator[MemWorld]:
    world = build_mem_world(tmp_path, dense=False)
    yield world
    world.store.close()


def test_without_the_exclusion_an_undigested_chat_keeps_its_text(w: MemWorld) -> None:
    first, _, _ = scenario(w)
    triage(w, T0 + timedelta(hours=1))
    chunk(w)  # triaged and indexed, but the digest has not run
    report = drop_processed_bodies(w.store, w.ctx, T0 + timedelta(days=30), chat_rule())
    assert report.bodies == 0 and has_body(w, first) and search(w, "Lisboa")


def test_an_excluded_chats_text_is_dropped_though_its_digest_is_skipped(w: MemWorld) -> None:
    first, second, obligation = scenario(w)
    triage(w, T0 + timedelta(hours=1))
    chunk(w)
    assert search(w, "Lisboa")

    # Within the grace period, with no digest: the exclusion alone makes the text due.
    report = drop_processed_bodies(
        w.store,
        w.ctx,
        T0 + timedelta(hours=2),
        chat_rule(),
        excluded={"chat_fixture": frozenset({CHAT})},
    )

    assert report.bodies == 2
    assert not has_body(w, first) and not has_body(w, second)
    assert search(w, "Lisboa") == [] and search(w, "reservar") == []
    kept = w.store.events.get_event(w.ctx, first)
    assert kept is not None and kept.retention is RetentionState.RETAINED  # identity stays
    with w.store.db.reader() as conn:
        assert conn.execute("SELECT COUNT(*) FROM obligations").fetchone()[0] >= 1
    assert obligation


def test_another_chat_is_not_affected_by_the_exclusion(w: MemWorld) -> None:
    first, _, _ = scenario(w)
    triage(w, T0 + timedelta(hours=1))
    chunk(w)
    report = drop_processed_bodies(
        w.store,
        w.ctx,
        T0 + timedelta(hours=2),
        chat_rule(),
        excluded={"chat_fixture": frozenset({"some_other_chat"})},
    )
    assert report.bodies == 0 and has_body(w, first) and search(w, "Lisboa")
