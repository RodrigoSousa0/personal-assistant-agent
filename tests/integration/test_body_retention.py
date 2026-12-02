"""D3.21 / AD-31: chats are input, not memory. A message is processed (triage, digest, indexing),
then its raw text is dropped after a grace period, and what was extracted from it stays. That is
retention. Erasure ("forget this chat") removes the derived items too; both are tested here,
separately and in both orders.

Every fixture is synthetic. The world is the typed-memory world of D4.14b: messages from a chat,
facts and an obligation resting on them, the chunk index and the memory index over them. The
digest model is scripted: it answers from what its prompt shows, and counts its calls.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from pa.agents.hosted_wait import HostedWait, WaitReason
from pa.core.ids import EventId, ObligationId
from pa.core.models import ConnectionState, FactQueryStatus, JobKind, JobState, RetentionState
from pa.db.retention import (
    BodyDropReport,
    BodyRule,
    drop_processed_bodies,
    dropped_text_notes,
    erase_chat,
    erase_event_body,
)
from pa.db.store import open_store
from pa.db.windows import WindowRepository
from pa.ingest.digest import DigestOutcome, digest_next_window, digest_prompt_version
from pa.memory.chunk_index import ChunkQuery, Corpus
from pa.memory.digest import DigestKind, Relation, digest_items
from pa.memory.facts import FactService
from pa.memory.notes import NoteSource
from pa.obligations.service import ObligationService
from tests.integration.memory_support import SRC, T0, MemWorld, build_mem_world

WEEK = timedelta(days=7)
CHAT = "chat_third_party"
MARKER = "qwx7marker"
FIRST_TEXT = f"A Ana, a minha irma, vem a Lisboa no Natal, voo dia 23 {MARKER}"
SECOND_TEXT = f"Combinado, vou reservar o voo em breve {MARKER}"
ANA = {
    "kind": "person",
    "text": "Ana",
    "relation": "family",
    "messages": [1],
}
NATAL = {
    "kind": "plan",
    "text": "Natal em Lisboa",
    "when": "no Natal",
    "with_whom": "Ana",
    "messages": [1],
}


def chat_rule(days: int = 7) -> dict[str, BodyRule]:
    """What a chat provider gets in production: wait for the digest, drop the raw chunks."""
    return {
        "chat_fixture": BodyRule(days, digest_version=digest_prompt_version(), drop_chunks=True)
    }


class Digester:
    """A scripted digest model: it answers from the prompt it is shown and counts its calls."""

    def __init__(self, answers: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self.answers = {"Ana": [ANA, NATAL]} if answers is None else answers
        self.prompts: list[str] = []
        self.model = FunctionModel(self._respond, model_name="synthetic-digest")

    def _respond(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompt = repr(messages)
        self.prompts.append(prompt)
        items = next((v for k, v in self.answers.items() if k in prompt), [])
        return ModelResponse(
            parts=[TextPart(json.dumps({"items": items}))],
            usage=RequestUsage(input_tokens=200, output_tokens=60),
        )


@pytest.fixture
def w(tmp_path: Path) -> Iterator[MemWorld]:
    world = build_mem_world(tmp_path, dense=False)
    yield world
    world.store.close()


def triage(w: MemWorld, now: datetime, *, outcome: JobState = JobState.SUCCEEDED) -> None:
    """The real intake and window machinery up to the end of the triage jobs: events become
    jobs, jobs put events in windows, quiet windows close, and each window's job finishes."""
    jobs, windows = w.store.jobs, WindowRepository(w.store.db)
    jobs.materialize_jobs(w.ctx, now)
    windows.process_event_jobs(w.ctx, jobs, "intake", now, timedelta(minutes=5))
    windows.close_due_windows(w.ctx, now)
    while (
        job := jobs.lease_next(
            w.ctx, "triage", now, timedelta(minutes=5), kinds=(JobKind.TRIAGE_WINDOW,)
        )
    ) is not None:
        jobs.complete(w.ctx, job.job_id, "triage", outcome, now)


async def digest(w: MemWorld, model: Digester, *, passes: int = 20) -> list[DigestOutcome]:
    seen: list[DigestOutcome] = []
    for _ in range(passes):
        outcome = await digest_next_window(
            w.ctx, w.store, model.model, w.chat.clock, frozenset(), {"chat_fixture"}
        )
        if outcome is DigestOutcome.NONE:
            break
        seen.append(outcome)
    return seen


def chunk(w: MemWorld) -> None:
    w.chunks.index_missing_personal(w.ctx)


def has_body(w: MemWorld, event: EventId) -> bool:
    return w.store.events.get_body(w.ctx, event) is not None


def drop(w: MemWorld, now: datetime, days: int = 7) -> BodyDropReport:
    return drop_processed_bodies(w.store, w.ctx, now, chat_rule(days))


def search(w: MemWorld, words: str) -> list[str]:
    result = w.chunks.search(
        w.ctx,
        ChunkQuery(corpora=(Corpus.PERSONAL,), query=words, cutoff=T0 + timedelta(days=30), now=T0),
    )
    return [hit.text for hit in result.hits]


def scenario(w: MemWorld) -> tuple[EventId, EventId, ObligationId]:
    """Two messages from one chat, a fact and an obligation that rest on the first."""
    first = w.message(FIRST_TEXT, at=T0)
    second = w.message(SECOND_TEXT, at=T0 + timedelta(minutes=1))
    w.fact(w.entity("Garage"), "location", "Rua Synthetic 12", first, key="garage-1")
    obligation = w.obligation("Voo para Lisboa no Natal", first, key="natal")
    with w.store.writer.transaction() as conn:
        # The fixture's hand-made window has no members; keep it out of the chat's real windows.
        conn.execute(
            "UPDATE conversation_windows SET resource_id = 'chat_fixture_window'"
            " WHERE window_id = 'win_natal'"
        )
    return first, second, obligation


async def processed(w: MemWorld, model: Digester, now: datetime) -> None:
    triage(w, now)
    await digest(w, model)
    chunk(w)


def everything_stored(w: MemWorld) -> list[str]:
    """Every text and blob the database holds, table by table, the full-text shadow tables
    included, plus the bytes of the file itself after a full checkpoint."""
    w.store.writer.checkpoint()
    found: list[str] = []
    with sqlite3.connect(w.store.db.path) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        for table in tables:
            try:
                rows = conn.execute(f'SELECT * FROM "{table}"').fetchall()  # noqa: S608 - names from sqlite_master
            except sqlite3.Error:
                continue
            for row in rows:
                for value in row:
                    if isinstance(value, bytes) and MARKER.encode() in value:
                        found.append(f"{table}: blob")
                    elif isinstance(value, str) and MARKER in value:
                        found.append(f"{table}: text")
    if MARKER.encode() in Path(w.store.db.path).read_bytes():
        found.append("file: bytes")
    return found


# --- the acceptance path: processed, then dropped after the grace -------------------------------


@pytest.mark.anyio
async def test_a_processed_chat_is_dropped_after_the_grace_and_only_the_information_stays(
    w: MemWorld,
) -> None:
    first, second, obligation = scenario(w)
    model = Digester()
    await processed(w, model, T0 + timedelta(hours=1))
    assert search(w, "Lisboa")  # within the grace the raw text is searchable
    assert everything_stored(w)  # and stored

    early = drop(w, T0 + WEEK - timedelta(minutes=1))
    assert early.bodies == 0 and has_body(w, first) and search(w, "Lisboa")

    report = drop(w, T0 + WEEK + timedelta(hours=1))

    assert report.bodies == 2 and report.events == 2
    assert not has_body(w, first) and not has_body(w, second)
    kept = w.store.events.get_event(w.ctx, first)
    assert kept is not None and kept.retention is RetentionState.RETAINED  # identity stays
    # No raw chat text survives anywhere: bodies, chunks, full-text rows, vectors, staged copies.
    assert everything_stored(w) == []
    assert search(w, "Lisboa") == [] and search(w, "reservar") == []
    with w.store.db.reader() as conn:
        for table in ("source_bodies", "retrieval_documents", "sync_staged_events"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0  # noqa: S608
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM retrieval_chunks WHERE corpus = 'personal'"
            ).fetchone()[0]
            == 0
        )
    # What was extracted answers the questions the raw text no longer can.
    people = digest_items(w.store, w.ctx, kinds={DigestKind.PERSON})
    assert [(p.text, p.relation) for p in people] == [("Ana", Relation.FAMILY)]
    assert people[0].source is NoteSource.CHAT_DIGEST and people[0].derived_from == (first,)
    (plan,) = digest_items(w.store, w.ctx, kinds={DigestKind.PLAN})
    assert (plan.text, plan.when, plan.with_whom) == ("Natal em Lisboa", "no Natal", "Ana")
    # The obligation, the fact and the memory built from them stay.
    current = ObligationService(w.store).get_obligation(w.ctx, obligation)
    assert current is not None and current.title == "Voo para Lisboa no Natal"
    with w.store.db.reader() as conn:
        subject = conn.execute(
            "SELECT subject_id FROM fact_slots WHERE predicate = 'location'"
        ).fetchone()[0]
    for scope in (None, (SRC,)):
        answer = FactService(w.store, w.chat.clock).query(
            w.ctx,
            subject,
            "location",
            valid_at=T0 + WEEK,
            known_at=T0 + WEEK + timedelta(days=1),
            connection_ids=scope,
        )
        assert answer.status is FactQueryStatus.SUPPORTED, scope
        assert [a.value for a in answer.assertions] == ["Rua Synthetic 12"], scope
    w.memory.sync(w.ctx)
    assert any("Voo para Lisboa" in text for _, text in w.memory_rows())


@pytest.mark.anyio
async def test_the_dropped_text_is_reported_with_time_and_sender_never_as_an_error(
    w: MemWorld,
) -> None:
    first, second, _ = scenario(w)
    await processed(w, Digester(), T0 + timedelta(hours=1))
    assert dropped_text_notes(w.store, w.ctx, [first, second]) == {}  # still there

    drop(w, T0 + WEEK + timedelta(hours=1))

    notes = dropped_text_notes(w.store, w.ctx, [first, second, EventId("evt_unknown")])
    assert set(notes) == {first, second}
    assert notes[first].observed_at == T0 and notes[first].sender is None


@pytest.mark.anyio
async def test_a_provider_without_the_chat_rule_keeps_its_chunks(w: MemWorld) -> None:
    """Mail: the text goes after its grace, the searchable chunks stay (no digest for mail)."""
    first, _, _ = scenario(w)
    triage(w, T0 + timedelta(hours=1))
    chunk(w)

    report = drop_processed_bodies(w.store, w.ctx, T0 + 3 * WEEK, {"chat_fixture": BodyRule(7)})

    assert report.bodies == 2 and not has_body(w, first)
    assert search(w, "Lisboa")


# --- the digest ---------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_the_digest_makes_one_call_per_window_and_skips_windows_with_nothing_new(
    w: MemWorld,
) -> None:
    scenario(w)
    w.message("   ", at=T0 + timedelta(minutes=10), key="blank")
    model = Digester()
    triage(w, T0 + timedelta(hours=1))

    outcomes = await digest(w, model)

    assert sorted(o.value for o in outcomes) == ["digested", "digested", "skipped"]
    assert len(model.prompts) == 2  # the blank window never reached the model
    assert await digest(w, model) == []  # a digested window is not read again
    assert len(model.prompts) == 2


@pytest.mark.anyio
async def test_the_digest_keeps_only_items_that_cite_a_message_of_the_window(w: MemWorld) -> None:
    scenario(w)
    invented = dict(ANA, text="Bruno", messages=[9])
    model = Digester({"Ana": [invented, NATAL]})
    triage(w, T0 + timedelta(hours=1))

    await digest(w, model)

    assert [i.text for i in digest_items(w.store, w.ctx)] == ["Natal em Lisboa"]


@pytest.mark.anyio
async def test_a_window_the_model_cannot_read_ends_after_three_attempts_and_frees_its_text(
    w: MemWorld,
) -> None:
    first, _, _ = scenario(w)
    bad = Digester({"Ana": [{"kind": "person"}], "Combinado": [{"kind": "person"}]})
    triage(w, T0 + timedelta(hours=1))
    chunk(w)

    for _ in range(3):
        await digest(w, bad, passes=2)

    assert drop(w, T0 + WEEK + timedelta(hours=1)).bodies == 2  # failed three times: final
    assert not has_body(w, first) and digest_items(w.store, w.ctx) == ()


@pytest.mark.anyio
async def test_an_unreachable_model_records_nothing_and_gives_the_call_back(w: MemWorld) -> None:
    from pydantic_ai.exceptions import ModelConnectionError

    scenario(w)

    def refuse(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise ModelConnectionError("synthetic", "refused", phase="connect")

    triage(w, T0 + timedelta(hours=1))
    down = Digester()
    down.model = FunctionModel(refuse, model_name="synthetic-digest")

    first = await digest_next_window(
        w.ctx, w.store, down.model, w.chat.clock, frozenset(), {"chat_fixture"}
    )

    assert first is DigestOutcome.UNAVAILABLE
    with w.store.db.reader() as conn:
        assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
        assert conn.execute("SELECT MAX(calls_used) FROM episodes").fetchone()[0] == 0
    assert len(await digest(w, Digester())) == 2  # the same windows are still waiting


@pytest.mark.anyio
@pytest.mark.parametrize("reason", list(WaitReason))
async def test_a_hosted_wait_records_nothing_and_gives_the_digest_call_back(
    w: MemWorld, reason: WaitReason
) -> None:
    """D1.7e item 3: the hosted model refusing before any inference is handled as an unreachable
    local model is: the window is neither failed nor consumed."""
    scenario(w)

    def wait(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise HostedWait(reason)

    triage(w, T0 + timedelta(hours=1))
    down = Digester()
    down.model = FunctionModel(wait, model_name="synthetic-digest")

    first = await digest_next_window(
        w.ctx, w.store, down.model, w.chat.clock, frozenset(), {"chat_fixture"}
    )

    assert first is DigestOutcome.UNAVAILABLE
    with w.store.db.reader() as conn:
        assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
        assert conn.execute("SELECT MAX(calls_used) FROM episodes").fetchone()[0] == 0
    assert len(await digest(w, Digester())) == 2  # the same windows are still waiting


# --- grace 0 and the order of events ------------------------------------------------------------


@pytest.mark.anyio
async def test_with_a_grace_of_zero_a_body_goes_after_triage_digest_and_chunking_not_before(
    w: MemWorld,
) -> None:
    first, _, _ = scenario(w)
    now = T0 + timedelta(hours=1)
    model = Digester()

    assert drop(w, now, days=0).bodies == 0  # nothing routed or triaged yet
    w.store.jobs.materialize_jobs(w.ctx, now)
    assert drop(w, now, days=0).bodies == 0  # routed, but not in a window
    WindowRepository(w.store.db).process_event_jobs(
        w.ctx, w.store.jobs, "intake", now, timedelta(minutes=5)
    )
    assert drop(w, now, days=0).bodies == 0  # in a window that is still open
    WindowRepository(w.store.db).close_due_windows(w.ctx, now)
    assert drop(w, now, days=0).bodies == 0  # the windows closed, their triage jobs are pending
    leased = []
    while (
        job := w.store.jobs.lease_next(
            w.ctx, "triage", now, timedelta(minutes=5), kinds=(JobKind.TRIAGE_WINDOW,)
        )
    ) is not None:
        leased.append(job)
    assert len(leased) == 2  # the two messages are a minute apart: two windows
    assert drop(w, now, days=0).bodies == 0  # leased: the model is working on them
    for job in leased:
        w.store.jobs.complete(w.ctx, job.job_id, "triage", JobState.SUCCEEDED, now)
    chunk(w)
    assert drop(w, now, days=0).bodies == 0  # triaged and chunked, but not digested
    assert has_body(w, first) and search(w, "Lisboa")

    await digest(w, model)
    report = drop(w, now, days=0)

    assert report.bodies == 2 and not has_body(w, first)
    assert drop(w, now, days=0).bodies == 0  # repeating changes nothing


@pytest.mark.anyio
async def test_not_chunked_yet_holds_the_text_even_when_triaged_and_digested(
    w: MemWorld,
) -> None:
    first, _, _ = scenario(w)
    now = T0 + timedelta(hours=1)
    triage(w, now)
    await digest(w, Digester())

    assert drop(w, now, days=0).bodies == 0 and has_body(w, first)

    chunk(w)
    assert drop(w, now, days=0).bodies == 2


@pytest.mark.anyio
async def test_a_crash_between_processing_and_deletion_loses_nothing_and_drops_on_restart(
    tmp_path: Path,
) -> None:
    world = build_mem_world(tmp_path, dense=False)
    first, _, _ = scenario(world)
    now = T0 + timedelta(hours=1)
    await processed(world, Digester(), now)
    world.store.close()  # the process died after processing and before any deletion

    with open_store(tmp_path / "pa.db") as store:
        assert store.events.get_body(world.ctx, first) is not None  # nothing lost or dropped
        report = drop_processed_bodies(store, world.ctx, now, chat_rule(0))
        assert report.bodies == 2 and store.events.get_body(world.ctx, first) is None
        assert digest_items(store, world.ctx, kinds={DigestKind.PERSON})  # the information stays
        assert drop_processed_bodies(store, world.ctx, now, chat_rule(0)).bodies == 0


@pytest.mark.anyio
async def test_a_failed_triage_is_finished_and_does_not_hold_the_text_for_ever(
    w: MemWorld,
) -> None:
    first, _, _ = scenario(w)
    triage(w, T0 + timedelta(hours=1), outcome=JobState.FAILED)
    chunk(w)

    # A failed triage window is never digested (the digest follows a successful triage) and the
    # window is not in the digest's reach, so its text waits for the digest rule only if asked.
    rules = {"chat_fixture": BodyRule(7)}
    assert drop_processed_bodies(w.store, w.ctx, T0 + WEEK + timedelta(hours=1), rules).bodies == 2
    assert not has_body(w, first)


@pytest.mark.anyio
async def test_text_shared_by_an_unprocessed_message_stays_until_both_are_processed(
    w: MemWorld,
) -> None:
    done = w.message("ok", at=T0)
    model = Digester({})
    await processed(w, model, T0 + timedelta(hours=1))
    later = w.message("ok", at=T0 + WEEK, key="later")  # the same words, not processed yet

    drop(w, T0 + WEEK + timedelta(hours=2))

    assert has_body(w, done) and has_body(w, later)  # one body row serves both
    await processed(w, model, T0 + WEEK + timedelta(hours=3))
    drop(w, T0 + 2 * WEEK + timedelta(hours=3))
    assert not has_body(w, done) and not has_body(w, later)


@pytest.mark.anyio
async def test_only_the_configured_providers_lose_text(w: MemWorld) -> None:
    first, _, _ = scenario(w)
    triage(w, T0 + timedelta(hours=1))
    chunk(w)

    rules = {"whatsapp": BodyRule(7), "gmail": BodyRule(90)}
    report = drop_processed_bodies(w.store, w.ctx, T0 + 3 * WEEK, rules)

    assert report.bodies == 0 and has_body(w, first)  # chat_fixture has no entry: nothing goes


@pytest.mark.anyio
async def test_staged_research_is_never_touched(w: MemWorld) -> None:
    kept = w.message("observed page text", at=T0, key="research")
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE source_events SET provider_id = 'pa_research:read:abc' WHERE event_id = ?",
            (kept,),
        )
    triage(w, T0 + timedelta(hours=1))
    chunk(w)

    drop_processed_bodies(w.store, w.ctx, T0 + 3 * WEEK, {"chat_fixture": BodyRule(7)})

    assert has_body(w, kept)  # application-staged data has its own lifetime


@pytest.mark.anyio
async def test_a_paused_connection_does_not_stop_the_drop_of_what_was_processed(
    w: MemWorld,
) -> None:
    first, _, _ = scenario(w)
    await processed(w, Digester(), T0 + timedelta(hours=1))
    w.store.connections.set_connection_state(
        w.ctx, SRC, ConnectionState.PAUSED, T0 + timedelta(hours=2)
    )

    assert drop(w, T0 + WEEK + timedelta(hours=1)).bodies == 2
    assert not has_body(w, first)


# --- retention is not erasure -------------------------------------------------------------------


def derived(w: MemWorld) -> dict[str, int]:
    with w.store.db.reader() as conn:
        count = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731 - one-line probes
        return {
            "bodies": count("SELECT COUNT(*) FROM source_bodies"),
            "chunks": count("SELECT COUNT(*) FROM retrieval_chunks WHERE corpus = 'personal'"),
            "facts": count("SELECT COUNT(*) FROM fact_changes WHERE payload_json IS NOT NULL"),
            "digest": count("SELECT COUNT(*) FROM owner_notes WHERE kind = 'info'"),
            "redacted": count("SELECT COUNT(*) FROM obligations WHERE title = 'Source erased'"),
        }


@pytest.mark.anyio
@pytest.mark.parametrize("dropped_first", [False, True], ids=["erase_only", "retention_then_erase"])
async def test_erasing_a_chat_removes_bodies_chunks_facts_digest_and_obligation_text_either_way(
    w: MemWorld, dropped_first: bool
) -> None:
    first, second, obligation = scenario(w)
    await processed(w, Digester(), T0 + timedelta(hours=1))
    assert derived(w)["chunks"] > 0 and derived(w)["facts"] > 0 and derived(w)["digest"] == 2
    if dropped_first:
        drop(w, T0 + WEEK + timedelta(hours=1))
        assert derived(w)["bodies"] == 0 and derived(w)["digest"] == 2  # retention kept them

    erased = erase_chat(w.store, w.ctx, SRC, CHAT)

    assert erased == 2
    after = derived(w)
    assert after["bodies"] == 0 and after["chunks"] == 0 and after["facts"] == 0
    assert after["digest"] == 0 and digest_items(w.store, w.ctx) == ()
    current = ObligationService(w.store).get_obligation(w.ctx, obligation)
    assert current is not None and current.title == "Source erased"
    for event in (first, second):
        row = w.store.events.get_event(w.ctx, event)
        assert row is not None and row.retention is RetentionState.ERASED
    assert search(w, "Lisboa") == []
    assert erase_chat(w.store, w.ctx, SRC, CHAT) == 0  # repeating is harmless


def test_audit3_18_a_many_message_chat_is_one_transaction_one_checkpoint_one_append(
    w: MemWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Forgetting a long chat scrubs it in one transaction, checkpoints once, and appends its
    manifest lines in one locked write; the scrub is still repeatable."""
    from pa.ops.deletion_manifest import DeletionManifest

    manifest = DeletionManifest(tmp_path / "w.manifest", bytes.fromhex("33" * 32))
    w.store.deletion_manifest = manifest
    for i in range(25):
        w.message(f"message number {i} {MARKER}", at=T0 + timedelta(seconds=i))
    calls = {"transactions": 0, "checkpoints": 0, "appends": 0}
    for owner, name, key in (
        (w.store.writer, "transaction", "transactions"),
        (w.store.writer, "checkpoint", "checkpoints"),
        (manifest, "_append", "appends"),
    ):
        real = getattr(owner, name)

        def counted(*a: Any, _real: Any = real, _key: str = key, **k: Any) -> Any:
            calls[_key] += 1
            return _real(*a, **k)

        monkeypatch.setattr(owner, name, counted)

    assert erase_chat(w.store, w.ctx, SRC, CHAT) == 25

    assert calls == {"transactions": 1, "checkpoints": 1, "appends": 1}
    assert derived(w)["bodies"] == 0
    assert all(manifest.has_event(w.ctx.owner_id, SRC, f"msg_m{i}", "1") for i in range(1, 26))
    assert erase_chat(w.store, w.ctx, SRC, CHAT) == 0  # repeating: nothing left, nothing written
    assert calls == {"transactions": 1, "checkpoints": 1, "appends": 1}


@pytest.mark.anyio
@pytest.mark.parametrize("erased_chat", [CHAT, "chat_other"])
async def test_two_windows_with_the_same_plan_give_one_item_and_erasing_either_source_removes_it(
    w: MemWorld, erased_chat: str
) -> None:
    first, _, _ = scenario(w)
    other = w.message(f"Natal em Lisboa outra vez, com a Ana {MARKER}", at=T0, key="other")
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE source_events SET resource_id = 'chat_other' WHERE event_id = ?", (other,)
        )
    newer = dict(NATAL, text="NATAL em Lisboa!", when="dia 24", with_whom="Ana e Rui")
    model = Digester({"outra vez": [newer], "Ana, a minha": [ANA, NATAL]})
    await processed(w, model, T0 + timedelta(hours=1))

    (plan,) = digest_items(w.store, w.ctx, kinds={DigestKind.PLAN})  # one item, not two
    assert set(plan.derived_from) == {first, other}  # resting on both windows
    assert (plan.text, plan.when, plan.with_whom) in {
        ("Natal em Lisboa", "no Natal", "Ana"),
        ("NATAL em Lisboa!", "dia 24", "Ana e Rui"),
    }  # the later window's wording wins; which one ran last is the clock's business
    assert len(digest_items(w.store, w.ctx, kinds={DigestKind.PERSON})) == 1

    erase_chat(w.store, w.ctx, SRC, erased_chat)

    assert digest_items(w.store, w.ctx, kinds={DigestKind.PLAN}) == ()  # the item may carry words
    # from the erased source, and the text it came from is gone: it is removed, not kept


def test_the_canonical_key_ignores_case_accents_and_punctuation_and_separates_kinds() -> None:
    from pa.memory.digest import DigestFields, canonical_key

    ana = canonical_key(DigestFields(DigestKind.PERSON, "Ána"))
    assert ana == canonical_key(DigestFields(DigestKind.PERSON, " ana. "))
    assert ana != canonical_key(DigestFields(DigestKind.PERSON, "Ana Maria"))
    assert ana != canonical_key(DigestFields(DigestKind.PREFERENCE, "ana"))
    long_a = canonical_key(DigestFields(DigestKind.PLAN, "x" * 80 + "a"))
    assert long_a != canonical_key(DigestFields(DigestKind.PLAN, "x" * 80 + "b"))  # cut, not merged
    assert len(canonical_key(DigestFields(DigestKind.PLAN, "é" * 200))) <= 64
    assert canonical_key(DigestFields(DigestKind.PERSON, "Иван")).startswith("person.")


@pytest.mark.anyio
async def test_retention_does_not_touch_the_other_chat_when_one_is_erased(w: MemWorld) -> None:
    scenario(w)
    other = w.message("Jantar de grupo na sexta", at=T0, key="other")
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE source_events SET resource_id = 'chat_other' WHERE event_id = ?", (other,)
        )
    await processed(w, Digester(), T0 + timedelta(hours=1))
    drop(w, T0 + WEEK + timedelta(hours=1))

    erase_chat(w.store, w.ctx, SRC, CHAT)

    survivor = w.store.events.get_event(w.ctx, other)
    assert survivor is not None and survivor.retention is RetentionState.RETAINED


@pytest.mark.anyio
async def test_an_erased_event_that_retention_already_emptied_is_still_erased(
    w: MemWorld,
) -> None:
    first, _, _ = scenario(w)
    await processed(w, Digester(), T0 + timedelta(hours=1))
    drop(w, T0 + WEEK + timedelta(hours=1))

    assert erase_event_body(w.store, w.ctx, first) is False  # no body row left to remove

    row = w.store.events.get_event(w.ctx, first)
    assert row is not None and row.retention is RetentionState.ERASED
    assert derived(w)["facts"] == 0  # the fact rested on the erased message
    assert digest_items(w.store, w.ctx) == ()


def chunk_all(w: MemWorld) -> None:
    while w.chunks.index_missing_personal(w.ctx).indexed:  # one call indexes a bounded batch
        pass


def _bodies_left(w: MemWorld, events: list[EventId]) -> int:
    return sum(has_body(w, event) for event in events)


def test_a_text_it_cannot_drop_yet_does_not_stall_the_pass_for_later_messages(
    w: MemWorld,
) -> None:
    """510 old "ok" share a body with one recent "ok" (still in its grace): they stay at the
    head of the queue for ever, and must not fill the window and starve the unique texts."""
    oks = [w.message("ok", at=T0, key=f"old{i}") for i in range(510)]
    recent = w.message("ok", at=T0 + WEEK, key="recent")
    unique = [w.message(f"unique text {i}", at=T0, key=f"u{i}") for i in range(100)]
    now = T0 + WEEK + timedelta(hours=1)
    triage(w, now)
    chunk_all(w)
    rules = {"chat_fixture": BodyRule(7)}

    first = drop_processed_bodies(w.store, w.ctx, now, rules, limit=500)

    assert first.events == 100 and first.bodies == 100  # one pass reaches every unique text
    assert _bodies_left(w, unique) == 0
    assert _bodies_left(w, [*oks, recent]) == 511  # the shared body waits for the recent sharer
    assert drop_processed_bodies(w.store, w.ctx, now, rules, limit=500).bodies == 0
    later = now + WEEK  # the recent message's grace ends: now the shared body goes
    triage(w, later)
    chunk_all(w)
    assert drop_processed_bodies(w.store, w.ctx, later, rules, limit=500).events == 511
    assert _bodies_left(w, [*oks, recent]) == 0


def test_a_text_shared_by_more_messages_than_the_limit_is_still_dropped(w: MemWorld) -> None:
    oks = [w.message("ok", at=T0, key=f"old{i}") for i in range(600)]
    now = T0 + WEEK + timedelta(hours=1)
    triage(w, now)
    chunk_all(w)

    report = drop_processed_bodies(w.store, w.ctx, now, {"chat_fixture": BodyRule(7)}, limit=500)

    assert report.bodies == 1 and report.events == 600  # all sharers go together
    assert _bodies_left(w, oks) == 0


def _count(w: MemWorld, sql: str, *args: object) -> int:
    with w.store.db.reader() as conn:
        return conn.execute(sql, args).fetchone()[0]


def test_a_dropped_text_stays_gone_when_a_new_message_brings_the_same_words(w: MemWorld) -> None:
    """The body is stored once per text: a new message with the same words stores it again,
    and the old, dropped message must not read, search or re-chunk it (audit finding 5)."""
    old = w.message("Voo para Lisboa dia 23 qwx7marker", at=T0, key="old")
    now = T0 + WEEK + timedelta(hours=1)
    triage(w, now)
    chunk(w)
    rules = {"chat_fixture": BodyRule(7, drop_chunks=True)}
    assert drop_processed_bodies(w.store, w.ctx, now, rules).bodies == 1
    assert search(w, "qwx7marker") == []

    new = w.message("Voo para Lisboa dia 23 qwx7marker", at=now, key="new")
    chunk_all(w)

    assert has_body(w, new) and not has_body(w, old)  # the old message does not own the text
    assert dropped_text_notes(w.store, w.ctx, [old, new]).keys() == {old}
    assert _count(w, "SELECT COUNT(*) FROM retrieval_chunks WHERE event_id = ?", str(old)) == 0
    assert _count(w, "SELECT COUNT(*) FROM retrieval_chunks WHERE event_id = ?", str(new)) > 0
    assert _count(w, "SELECT COUNT(*) FROM retrieval_documents") == 1  # only the new message
    # Dropping the new one removes the shared body although the old one still "shares" the hash.
    triage(w, now + 2 * WEEK)
    chunk_all(w)
    assert drop_processed_bodies(w.store, w.ctx, now + 2 * WEEK, rules).bodies == 1
    assert _count(w, "SELECT COUNT(*) FROM source_bodies") == 0


def test_an_excluded_chats_chunks_are_not_rebuilt_on_the_next_pass(w: MemWorld) -> None:
    excluded_one = w.message("ok", at=T0, key="a")
    other = w.message("ok", at=T0, key="b")  # same words, another chat, not due yet
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE source_events SET resource_id = 'other_chat' WHERE event_id = ?", (str(other),)
        )
    now = T0 + timedelta(hours=2)
    triage(w, now)
    chunk_all(w)
    assert _count(w, "SELECT COUNT(*) FROM retrieval_chunks") == 2

    report = drop_processed_bodies(
        w.store, w.ctx, now, chat_rule(), excluded={"chat_fixture": frozenset({CHAT})}
    )
    chunk_all(w)  # the catch-up the supervisor runs

    assert report.bodies == 0 and has_body(w, other)  # the other chat's text is not due
    assert (
        _count(w, "SELECT COUNT(*) FROM retrieval_chunks WHERE event_id = ?", str(excluded_one))
        == 0
    )
    assert _count(w, "SELECT COUNT(*) FROM retrieval_chunks WHERE event_id = ?", str(other)) == 1


def test_an_excluded_chats_text_goes_even_when_the_pass_limit_is_reached_first(
    w: MemWorld,
) -> None:
    """Audit 2, finding 14: the pass marks the excluded chat's events dropped before the soft cap,
    so a body the cap left behind must still be found by the next pass."""
    others = [w.message(f"other text {i}", at=T0, key=f"o{i}") for i in range(3)]
    excluded = w.message("excluded words zq8", at=T0, key="ex")
    with w.store.writer.transaction() as conn:
        for event in others:
            conn.execute(
                "UPDATE source_events SET resource_id = 'other_chat' WHERE event_id = ?",
                (str(event),),
            )
    now = T0 + WEEK + timedelta(hours=1)
    triage(w, now)
    chunk_all(w)
    rules = {"chat_fixture": BodyRule(7)}  # no digest wait: the three other texts are all due
    epochs: list[int] = []
    for _ in range(4):  # a bounded number of passes, each capped at two texts
        drop_processed_bodies(
            w.store,
            w.ctx,
            now,
            rules,
            limit=2,
            excluded={"chat_fixture": frozenset({CHAT})},
        )
        epochs.append(_count(w, "SELECT epoch FROM context_versions"))
    stored = (  # the row itself: `has_body` hides a dropped event's text anyway
        "SELECT COUNT(*) FROM source_bodies WHERE content_hash ="
        " (SELECT content_hash FROM source_events WHERE event_id = ?)"
    )
    assert _count(w, stored, str(excluded)) == 0
    assert epochs[-1] == epochs[-2], "a repeat pass bumped the context epoch"
