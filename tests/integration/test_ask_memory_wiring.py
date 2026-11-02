"""The supervisor keeps the memory index in step (D4.14c, kept by D4.17c).

The old tests of this file drove `AskService` through `AskRetrieval`; that service is gone and the
chat agent reaches the same retrieval through its pack and its `search` tool (see
`test_chat_context.py` and `test_chat_agent.py`). What stays is what never depended on the ask
role: the index pass syncs the memory corpus, a failing sync never starves the message embedding,
and the specialist is built with the owner entity. Synthetic data only.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.core.models import TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.memory.memory_index import MemoryIndex
from tests.integration.ask_support import Script
from tests.integration.memory_support import MemWorld, build_mem_world

pytestmark = pytest.mark.anyio


@pytest.fixture
def w(tmp_path: Path) -> Iterator[MemWorld]:
    world = build_mem_world(tmp_path)
    world.chat.clock.advance(timedelta(days=3))
    yield world
    world.store.close()


async def test_the_index_pass_syncs_the_memory_corpus_and_skips_it_while_nothing_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.core.models import EntityKind, RuntimeMode, TrustedChannel, issue_trusted_context
    from pa.db.store import open_store
    from pa.memory.dense import FakeEmbedder
    from pa.memory.identity import IdentityService
    from pa.ops.onboarding import OWNER_ENTITY_NAME
    from tests.integration.d6_support import OWNER, count
    from tests.integration.test_hybrid_runtime import fixture_rig, hybrid
    from tests.integration.test_run_supervisor import running

    rig = fixture_rig(tmp_path, hybrid(FakeEmbedder()))
    ctx = issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)
    with open_store(rig.db) as store:
        owner_entity = (
            IdentityService(store, rig.vt.clock)
            .create_entity(ctx, OWNER_ENTITY_NAME, kind=EntityKind.PERSON)
            .entity_id
        )
    syncs: list[object] = []
    real_init, real_sync = MemoryIndex.__init__, MemoryIndex.sync

    def spy_init(self: MemoryIndex, *args: object, **kwargs: object) -> None:
        syncs.append(kwargs.get("owner_entity"))
        real_init(self, *args, **kwargs)  # type: ignore[arg-type]  # forwards what it was given

    monkeypatch.setattr(MemoryIndex, "__init__", spy_init)
    monkeypatch.setattr(MemoryIndex, "sync", lambda self, c: real_sync(self, c))

    async with running(rig.supervisor(OWNER)):
        await rig.vt.run_for(timedelta(minutes=5))

    with open_store(rig.db) as store:
        assert count(store, "retrieval_chunks", "corpus = 'memory'") >= 1  # the D6 obligation
    # Built with the owner's own entity (so the profile subject check holds in production), and
    # not rebuilt on every idle pass: the context epoch did not move after the first sync.
    assert syncs and set(syncs) == {owner_entity}
    assert len(syncs) <= 3


@pytest.mark.parametrize(
    ("error", "shown"),
    [
        (PaError(ErrorCategory.SOURCE_UNAVAILABLE, "text of a fact"), "source_unavailable"),
        (sqlite3.OperationalError("database is locked: text of a fact"), "OperationalError"),
        (ValueError("text of a fact"), "ValueError"),
        (OverflowError("text of a fact"), "OverflowError"),
        (RuntimeError("text of a fact"), "RuntimeError"),
    ],
)
async def test_a_failing_memory_sync_is_logged_and_never_starves_the_embedding_of_messages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    shown: str,
) -> None:
    from pa.db.store import open_store
    from pa.memory.dense import FakeEmbedder
    from tests.integration.d6_support import OWNER, count
    from tests.integration.test_hybrid_runtime import fixture_rig, hybrid
    from tests.integration.test_run_supervisor import running

    def broken(self: MemoryIndex, ctx: TrustedContext) -> None:
        raise error

    monkeypatch.setattr(MemoryIndex, "sync", broken)
    rig = fixture_rig(tmp_path, hybrid(FakeEmbedder()))

    with caplog.at_level("WARNING"):
        async with running(rig.supervisor(OWNER)) as sup:
            await rig.vt.run_for(timedelta(minutes=2))
            lines = sup.health.status_lines()

    assert not any("failing" in line for line in lines), lines
    assert f"memory index not synced ({shown})" in caplog.text
    assert "text of a fact" not in caplog.text  # the type or category only, never the message
    with open_store(rig.db) as store:
        chunks, vectors = count(store, "retrieval_chunks"), count(store, "chunk_vectors")
    assert chunks >= 3 and vectors == chunks  # the messages were still chunked and embedded


def test_the_specialist_is_built_with_the_owner_entity_for_the_profile_check(w: MemWorld) -> None:
    from pa.agents.runtime import NextStepService
    from pa.ops.config import RetrievalProfile

    script = Script([lambda prompt: "ok"])
    service_ = NextStepService(
        w.store,
        w.chat.clock,
        script.model,
        retrieval_profile=RetrievalProfile.HYBRID,
        chunks=w.chunks,
        owner_entity=w.chat.owner_entity,
    )

    memory = service_._builder._memory  # pyright: ignore[reportPrivateUsage]
    assert memory is not None
    assert memory._owner_entity == w.chat.owner_entity  # pyright: ignore[reportPrivateUsage]
