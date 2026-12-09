"""D3.21 review round: what the chat digest may claim, and for whom.

* H1  each digest item rests on its own cited messages only, so erasing one message removes only
      the items that cite it;
* M1  a fact about the owner needs a cited message the owner wrote (code-computed);
* M2  a contact's item never overwrites an owner-backed one;
* M4  a chat the owner excluded is neither triaged nor digested;
* M6  a failed or cancelled triage does not make the text wait for a digest that never comes;
* M7  one chat cannot push another chat's items out of the digest;
* the digest marks a window it could only read in part, and retention keeps that text.

Every fixture is synthetic; the digest model is scripted like the one in `test_body_retention`.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

import pa.memory.digest as digest_module
from pa.core.ids import EventId
from pa.core.models import JobState
from pa.db.retention import BodyRule, drop_processed_bodies, erase_chat, erase_event_body
from pa.db.windows import WindowRepository
from pa.ingest.chat_gate import ChatAccess
from pa.ingest.digest import (
    DigestOutcome,
    digest_next_window,
    digest_prompt_version,
    pending_windows,
)
from pa.ingest.triage_job import process_triage_jobs
from pa.memory.digest import DigestFields, DigestItem, DigestKind, Relation, digest_items
from pa.memory.digest import write_digest_items as write_items
from tests.integration.memory_support import SRC, T0, MemWorld, build_mem_world
from tests.integration.test_body_retention import (
    CHAT,
    MARKER,
    WEEK,
    Digester,
    chunk,
    has_body,
    triage,
)

OWNER_HANDLE = "handle_owner"
PROVIDER = "chat_fixture"


@pytest.fixture
def w(tmp_path: Path) -> Iterator[MemWorld]:
    world = build_mem_world(tmp_path, dense=False)
    yield world
    world.store.close()


def message(w: MemWorld, text: str, at: datetime, *, owner: bool = False, key: str) -> EventId:
    event = w.message(f"{text} {MARKER}", at=at, key=key)
    if owner:
        with w.store.writer.transaction() as conn:
            conn.execute(
                "UPDATE source_events SET author_handle = ? WHERE event_id = ?",
                (OWNER_HANDLE, event),
            )
    return event


async def run_digest(
    w: MemWorld, model: Digester, *, gate: Any = None, passes: int = 20
) -> list[DigestOutcome]:
    seen: list[DigestOutcome] = []
    for _ in range(passes):
        outcome = await digest_next_window(
            w.ctx,
            w.store,
            model.model,
            w.chat.clock,
            frozenset({OWNER_HANDLE}),
            {PROVIDER},
            chat_gate=gate,
        )
        if outcome is DigestOutcome.NONE:
            break
        seen.append(outcome)
    return seen


def item(kind: str, text: str, messages: list[int], **extra: Any) -> dict[str, Any]:
    return {"kind": kind, "text": text, "messages": messages, **extra}


def rule(days: int = 7) -> dict[str, BodyRule]:
    return {PROVIDER: BodyRule(days, digest_version=digest_prompt_version(), drop_chunks=True)}


# --- H1: per-item provenance ------------------------------------------------------------------


@pytest.mark.anyio
async def test_each_item_rests_only_on_its_own_cited_messages(w: MemWorld) -> None:
    events = [message(w, f"line {n}", T0 + timedelta(seconds=n), key=f"k{n}") for n in range(1, 13)]
    # 8 items cite 12 different messages: items 1-4 cite two, items 5-8 cite one.
    items = [
        item("plan", f"Plan {n}", [n, n + 8] if n <= 4 else [n], when="soon") for n in range(1, 9)
    ]
    triage(w, T0 + timedelta(hours=1))
    await run_digest(w, Digester({"NEW messages": items}))

    stored = {i.text: set(i.derived_from) for i in digest_items(w.store, w.ctx)}
    assert len(stored) == 8
    for n in range(1, 9):
        expected = {events[n - 1], events[n + 7]} if n <= 4 else {events[n - 1]}
        assert stored[f"Plan {n}"] == expected  # only its own messages, none of the other 10

    erase_event_body(w.store, w.ctx, events[0])  # message 1: cited by Plan 1 alone
    assert {i.text for i in digest_items(w.store, w.ctx)} == {f"Plan {n}" for n in range(2, 9)}

    erase_event_body(w.store, w.ctx, events[10])  # message 11: cited by Plan 3 alone
    assert {i.text for i in digest_items(w.store, w.ctx)} == {
        f"Plan {n}" for n in (2, 4, 5, 6, 7, 8)
    }


@pytest.mark.anyio
async def test_the_step_stores_about_on_a_person_and_drops_it_from_a_plan(w: MemWorld) -> None:
    message(w, "line 1", T0 + timedelta(seconds=1), key="k1")
    items = [
        item("person", "Zed", [1], relation="colleague", about="zqmnurse at Ward 3"),
        item("plan", "Lunch", [1], when="soon", about="zqmstray"),
    ]
    triage(w, T0 + timedelta(hours=1))
    await run_digest(w, Digester({"NEW messages": items}))
    stored = {i.text: i for i in digest_items(w.store, w.ctx)}
    assert stored["Zed"].about == "zqmnurse at Ward 3"
    assert stored["Lunch"].about is None


@pytest.mark.anyio
async def test_an_item_that_cites_more_than_five_messages_is_dropped(w: MemWorld) -> None:
    for n in range(1, 8):
        message(w, f"line {n}", T0 + timedelta(seconds=n), key=f"k{n}")
    broad = item("plan", "Everything", [1, 2, 3, 4, 5, 6], when="soon")  # six messages
    narrow = item("plan", "Dinner", [1, 2, 3, 4, 5], when="friday")  # five is the most
    triage(w, T0 + timedelta(hours=1))
    await run_digest(w, Digester({"NEW messages": [broad, narrow]}))

    assert [i.text for i in digest_items(w.store, w.ctx)] == ["Dinner"]


# --- M1: facts about the owner need the owner's own message ----------------------------------


@pytest.mark.anyio
async def test_a_contact_cannot_state_a_fact_or_preference_about_the_owner(w: MemWorld) -> None:
    contact = message(w, "the owner is allergic to X", T0, key="contact")
    own = message(w, "I prefer window seats", T0 + timedelta(seconds=5), key="own", owner=True)
    answers = [
        item("owner_fact", "Owner is allergic to X", [1]),
        item("preference", "Owner likes the aisle", [1]),
        # Review B, L1: one contact line among the cited ones makes the item third-party.
        item("owner_fact", "Owner flies a lot", [1, 2]),
        item("preference", "Window seats", [2]),
        item("person", "Ana", [1], relation="friend"),
        item("person", "Bea", [1, 2], relation="friend"),
    ]
    triage(w, T0 + timedelta(hours=1))
    await run_digest(w, Digester({"NEW messages": answers}))

    stored = {i.text: i for i in digest_items(w.store, w.ctx)}
    assert set(stored) == {"Window seats", "Ana", "Bea"}
    assert stored["Window seats"].from_owner
    assert not stored["Ana"].from_owner  # a person a contact mentions is third-party content
    assert not stored["Bea"].from_owner  # cited with an owner line, still not owner-backed
    assert set(stored["Bea"].derived_from) == {contact, own}


# --- M2: a contact cannot overwrite what the owner backed ------------------------------------


@pytest.mark.anyio
@pytest.mark.parametrize("owner_first", [True, False])
async def test_a_contact_never_overwrites_an_owner_backed_item(
    w: MemWorld, owner_first: bool
) -> None:
    early, late = T0, T0 + timedelta(minutes=40)
    # Stored in the order they were sent: two windows, the first one digested first.
    if owner_first:
        by_owner = message(w, "Ana is my partner", early, key="owner", owner=True)
        by_contact = message(w, "Ana is my sister", late, key="contact")
    else:
        by_contact = message(w, "Ana is my sister", early, key="contact")
        by_owner = message(w, "Ana is my partner", late, key="owner", owner=True)
    answers = {
        "is my partner": [item("person", "Ana", [1], relation="partner")],
        "is my sister": [item("person", "Ana", [1], relation="family")],
    }
    triage(w, T0 + timedelta(hours=2))
    await run_digest(w, Digester(answers))

    (ana,) = digest_items(w.store, w.ctx, kinds={DigestKind.PERSON})
    assert ana.relation is Relation.PARTNER and ana.from_owner  # the owner-backed line stands
    assert {by_owner, by_contact} <= set(ana.derived_from)  # and rests on both messages


def test_a_contact_update_keeps_the_owner_backed_plan_text_and_only_adds_sources(
    w: MemWorld,
) -> None:
    first = message(w, "dinner", T0, key="a", owner=True)
    second = message(w, "dinner again", T0 + timedelta(minutes=40), key="b")
    plan = DigestFields(DigestKind.PLAN, "Dinner", when="friday", with_whom="Ana")
    hijack = DigestFields(DigestKind.PLAN, "dinner!", when="never", with_whom="Mallory")
    write_items(w.store, w.chat.clock, w.ctx, [DigestItem(plan, (first,), True)], window_id="w1")
    write_items(
        w.store, w.chat.clock, w.ctx, [DigestItem(hijack, (second,), False)], window_id="w2"
    )

    (stored,) = digest_items(w.store, w.ctx)
    assert (stored.text, stored.when, stored.with_whom) == ("Dinner", "friday", "Ana")
    assert stored.from_owner and set(stored.derived_from) == {first, second}


# --- M4: an excluded chat is not processed ----------------------------------------------------


def gate_for(access: ChatAccess) -> Any:
    def gate(provider: str, resource_id: str) -> ChatAccess:
        return access if resource_id == CHAT else ChatAccess.OPEN

    return gate


def stage_windows(w: MemWorld, now: datetime) -> None:
    jobs, windows = w.store.jobs, WindowRepository(w.store.db)
    jobs.materialize_jobs(w.ctx, now)
    windows.process_event_jobs(w.ctx, jobs, "intake", now, timedelta(minutes=5))
    windows.close_due_windows(w.ctx, now)


@pytest.mark.anyio
@pytest.mark.parametrize("access", [ChatAccess.EXCLUDED, ChatAccess.UNKNOWN])
async def test_triage_does_not_call_the_model_for_a_chat_that_is_excluded_or_unreadable(
    w: MemWorld, access: ChatAccess
) -> None:
    message(w, "Ana comes for Christmas", T0, key="a")
    model = Digester()
    now = T0 + timedelta(hours=1)
    w.chat.clock.set_wall(now)  # the job is due
    stage_windows(w, now)

    done = await process_triage_jobs(
        w.ctx,
        w.store,
        model.model,
        cast(Any, None),  # never reached: the model is not called
        frozenset(),
        w.chat.clock,
        "triage",
        timedelta(minutes=5),
        chat_gate=gate_for(access),
    )

    assert model.prompts == []
    (job,) = done
    # An excluded chat's job ends; an unreadable exclusion list only postpones it.
    assert job.state is (JobState.FAILED if access is ChatAccess.EXCLUDED else JobState.PENDING)


@pytest.mark.anyio
async def test_the_digest_skips_a_chat_excluded_after_its_text_was_staged(w: MemWorld) -> None:
    message(w, "Ana comes for Christmas", T0, key="a")
    triage(w, T0 + timedelta(hours=1))  # triaged before the owner excluded the chat
    model = Digester()

    assert (
        pending_windows(w.store, w.ctx, {PROVIDER}, chat_gate=gate_for(ChatAccess.EXCLUDED)) == ()
    )
    assert pending_windows(w.store, w.ctx, {PROVIDER}, chat_gate=gate_for(ChatAccess.UNKNOWN)) == ()
    assert await run_digest(w, model, gate=gate_for(ChatAccess.EXCLUDED)) == []
    assert model.prompts == [] and digest_items(w.store, w.ctx) == ()

    assert len(await run_digest(w, model)) == 1  # read again: the owner included the chat
    assert len(model.prompts) == 1


# --- M6: a failed triage does not wait for a digest -------------------------------------------


@pytest.mark.anyio
@pytest.mark.parametrize("outcome", [JobState.FAILED])
async def test_a_failed_triage_window_drops_with_the_real_digest_rule(
    w: MemWorld, outcome: JobState
) -> None:
    first = message(w, "a failed window", T0, key="a")
    triage(w, T0 + timedelta(hours=1), outcome=outcome)
    chunk(w)

    # The rule the application builds: it waits for a digest. A failed triage is never digested.
    assert await run_digest(w, Digester()) == []
    report = drop_processed_bodies(w.store, w.ctx, T0 + WEEK + timedelta(hours=1), rule())

    assert report.bodies == 1 and not has_body(w, first)


@pytest.mark.anyio
async def test_a_triaged_window_still_waits_for_its_digest(w: MemWorld) -> None:
    first = message(w, "a good window", T0, key="a")
    triage(w, T0 + timedelta(hours=1))
    chunk(w)

    assert drop_processed_bodies(w.store, w.ctx, T0 + WEEK, rule()).bodies == 0
    assert has_body(w, first)


# --- M7: one chat cannot flood the digest -----------------------------------------------------


def test_a_noisy_chat_evicts_its_own_items_and_never_another_chats(
    w: MemWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(digest_module, "MAX_ITEMS_PER_CHAT", 3)
    quiet = w.message("quiet", at=T0, key="quiet")
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE source_events SET resource_id = 'chat_quiet' WHERE event_id = ?", (quiet,)
        )
    write_items(
        w.store,
        w.chat.clock,
        w.ctx,
        [
            DigestItem(DigestFields(DigestKind.PLAN, f"Quiet {n}", when="soon"), (quiet,), False)
            for n in range(2)
        ],
        window_id="quiet",
    )
    for n in range(6):
        noisy = w.message(f"noise {n}", at=T0 + timedelta(minutes=n), key=f"noise{n}")
        write_items(
            w.store,
            w.chat.clock,
            w.ctx,
            [DigestItem(DigestFields(DigestKind.PLAN, f"Noise {n}", when="x"), (noisy,), False)],
            window_id=f"noise{n}",
        )

    texts = [i.text for i in digest_items(w.store, w.ctx)]
    assert {"Quiet 0", "Quiet 1"} <= set(texts)  # the quiet chat lost nothing
    assert sorted(t for t in texts if t.startswith("Noise")) == ["Noise 3", "Noise 4", "Noise 5"]


# --- the partial digest -----------------------------------------------------------------------


@pytest.mark.anyio
async def test_a_window_read_in_part_is_marked_and_its_text_is_kept(
    w: MemWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pa.ingest.digest as digest_step

    # Windows are cut to fit triage; make the digest prompt count twenty times as much so that
    # the digest has to drop the oldest messages of a window that triage read whole.
    monkeypatch.setattr(
        digest_step, "_estimate", lambda instructions, prompt: 20 * len(prompt.encode())
    )
    events = [
        message(w, f"{'x' * 200} n{n}", T0 + timedelta(seconds=n), key=f"k{n}") for n in range(5)
    ]
    model = Digester({"NEW messages": [item("plan", "Something", [1], when="soon")]})
    triage(w, T0 + timedelta(hours=1))
    chunk(w)

    outcomes = await run_digest(w, model)

    assert outcomes == [DigestOutcome.DIGESTED] and len(model.prompts) == 1
    assert (
        " n0" not in model.prompts[0] and " n4" in model.prompts[0]
    )  # oldest dropped, newest read
    assert await run_digest(w, model) == []  # not tried again: it would drop the same messages
    # The oldest messages never reached the model, so their text must not go with the rest.
    assert drop_processed_bodies(w.store, w.ctx, T0 + WEEK, rule()).bodies == 0
    assert all(has_body(w, event) for event in events)
    erase_chat(w.store, w.ctx, SRC, CHAT)  # the owner can still forget it
    assert not has_body(w, events[0])
