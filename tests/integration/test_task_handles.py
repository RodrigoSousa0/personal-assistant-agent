"""D11.10: Telegram texts that read cleanly on a phone.

Every owner-facing text shows the short handle (`#859af5`) instead of the 36-character task ID,
and `/accept`, `/dismiss`, `/done`, `/snooze` and `/why` take the full ID, the handle, the
digits without `#`, or a longer start of it, among the current owner's tasks only. Synthetic
data only; the world is the D6 one and the task IDs below are synthetic.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest

from pa.channel import commands
from pa.channel.briefing import BriefingDigest, BriefingKind, TaskLine, render_digest
from pa.channel.commands import NOT_FOUND_TEXT
from pa.channel.owner_text import (
    Styled,
    label,
    task_handle,
    utf16_units,
    validate_entities,
)
from pa.channel.previews import (
    DigestItem,
    render_new_task_notice,
    render_reminder_digest,
)
from pa.channel.telegram import minimal_reply
from pa.core.ids import EventId, ObligationId, OwnerId
from pa.core.models import (
    EvidenceRef,
    Obligation,
    ObligationState,
    TimeWindow,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.obligations import find_ids_by_prefix
from pa.obligations.service import ObligationService
from tests.integration.d6_support import OTHER, OTHER_CONN, OWNER, T0, World, build_world, rows
from tests.integration.test_obligation_decisions import DecisionSession
from tests.integration.test_owner_commands import SOURCE_CONN, day

TITLE = "Synthetic dinner with a contact"
LONG_A = "obl_859af54122b84437ae1ba0872ae7dbbd"
LONG_B = "obl_859af99999999999999999999999999f"
SHARES_SIX_WITH_A = "obl_859af5ffffffffffffffffffffffffff"
EARLY = day(date(2020, 1, 1))  # sorts before the world's own task, so it heads `/tasks`


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


@pytest.fixture
def s(w: World) -> DecisionSession:
    return DecisionSession(w)


def seed(
    w: World,
    obligation_id: str,
    *,
    state: ObligationState = ObligationState.PROPOSED,
    owner: OwnerId = OWNER,
    due: TimeWindow | None = None,
    title: str = TITLE,
) -> str:
    """A row with a chosen, realistic ID (the shared seed helper only makes `obl_seed_N`)."""
    ref = EvidenceRef(
        source_event_id=EventId("evt_1"),
        revision="1",
        provider_id="msg_1",
        span_start=0,
        span_end=5,
        observed_at=T0,
    )
    window = due or day(date(2026, 10, 30))
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO obligations (obligation_id, owner_id, creation_key, connection_id,"
            " resource_id, kind, title, state, tentative, due_json, evidence_json, revision,"
            " next_action, closure, receipt_id, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, 'other', ?, ?, 0, ?, ?, 1, NULL, 'owner_verified', NULL,"
            " ?, ?)",
            (
                obligation_id,
                owner,
                f"sha256:{obligation_id}",
                OTHER_CONN if owner == OTHER else SOURCE_CONN,
                f"chat_{obligation_id}",
                title,
                state.value,
                window.model_dump_json(),
                json.dumps([json.loads(ref.model_dump_json())]),
                to_text(T0),
                to_text(T0),
            ),
        )
    return obligation_id


def state_of(w: World, obligation_id: str) -> tuple[str, int]:
    row = rows(
        w.store, "SELECT state, revision FROM obligations WHERE obligation_id = ?", obligation_id
    )[0]
    return row["state"], row["revision"]


def as_obligation(w: World, obligation_id: str) -> Obligation:
    found = ObligationService(w.store).get_obligation(w.ctx, obligation_id)
    assert found is not None
    return found


def assert_entities_valid(styled: Styled) -> None:
    entities = styled.telegram_entities()
    if entities:
        validate_entities(entities, utf16_units(styled.text))


# --- no Telegram text shows the full ID ------------------------------------------------------


def test_no_renderer_shows_the_full_id(w: World, s: DecisionSession) -> None:
    proposed = seed(w, LONG_A)
    open_one = seed(w, LONG_B, state=ObligationState.ACTIVE)
    texts: dict[str, Styled | str] = {}
    texts["tasks"] = s.run("/tasks").reply
    texts["why"] = s.run(f"/why {open_one}").reply
    texts["notice"] = render_new_task_notice(as_obligation(w, proposed))
    texts["notice_active"] = render_new_task_notice(as_obligation(w, open_one))
    texts["reminder_digest"] = render_reminder_digest(
        [DigestItem(open_one, "other", "2026-10-30", "2026-10-30 08:00")]
    )
    texts["briefing"] = render_digest(
        BriefingDigest(
            kind=BriefingKind.DAILY,
            day=date(2026, 10, 30),
            due=(TaskLine(open_one, "other", "A task", "2026-10-30"),),
            pending=(),
        )
    )
    texts["snooze"] = s.run(f"/snooze {open_one} tomorrow 9am").reply
    texts["done"] = s.run(f"/done {open_one}").reply
    texts["accept"] = s.run(f"/accept {proposed}").reply
    seed(w, "obl_cafe00112233445566778899aabbccdd")
    texts["dismiss"] = s.run("/dismiss obl_cafe00112233445566778899aabbccdd").reply
    texts["not_proposed"] = s.run(f"/accept {open_one}").reply
    texts["only_proposed"] = s.run(f"/done {LONG_A}").reply

    for name, text in texts.items():
        plain = text if isinstance(text, str) else text.text
        for full in (LONG_A, LONG_B, "obl_cafe00112233445566778899aabbccdd"):
            assert full not in plain, name
        assert "obl_" not in plain, name
        if not isinstance(text, str):
            assert_entities_valid(text)


def test_the_tasks_reply_shows_handles_and_a_footer_with_a_real_one(
    w: World, s: DecisionSession
) -> None:
    seed(w, LONG_A)  # the invited one
    open_one = seed(w, LONG_B, state=ObligationState.ACTIVE, due=EARLY)

    result = s.run("/tasks")

    lines = result.reply.splitlines()
    assert f"   2020-01-01 · {task_handle(open_one)}" in lines  # a whole day: no 00:00
    assert "   2026-10-30 · #859af5" in lines
    # The first listed open task is the earliest; the footer shows `/done` with its handle and
    # `/accept` and `/dismiss` with the first invited one.
    first_open = next(
        line for line in lines if line.startswith("   ") and "#" in line and "2020-01-01" in line
    )
    assert first_open.endswith("#859af9")
    assert lines[-1] == "/done #859af9  /accept #859af5  /dismiss #859af5"
    assert result.styled is not None
    assert [
        result.styled.text[span.start : span.end]
        for span in result.styled.spans
        if span.mark.value == "code"
    ][-3:] == ["/done #859af9", "/accept #859af5", "/dismiss #859af5"]
    assert_entities_valid(result.styled)


def test_minimal_mode_drops_the_titles_and_keeps_the_handles(w: World, s: DecisionSession) -> None:
    seed(w, LONG_A)
    seed(w, LONG_B, state=ObligationState.ACTIVE, due=EARLY, title="A very private open task")

    reduced = minimal_reply(s.run("/tasks").reply)

    assert TITLE not in reduced and "private" not in reduced
    assert "· #859af5" in reduced and "· #859af9" in reduced
    assert reduced.splitlines()[-1] == "/done #859af9  /accept #859af5  /dismiss #859af5"


def test_the_new_task_notice_has_no_handle_and_no_full_id(w: World) -> None:
    """9 Nov: the owner asked for no handle line (the buttons carry accept, dismiss and why).
    Minimal mode sends the code-only second line (`test_telegram_buttons_fixes`)."""
    notice = render_new_task_notice(as_obligation(w, seed(w, LONG_A)))

    lines = notice.text.split("\n")
    assert lines == [f"\U0001f4cc {TITLE}", "Suggested task · due 2026-10-30"]
    assert "#859af5" not in notice.text and "obl_" not in notice.text


def test_the_notice_headline_and_the_ambiguity_line_are_catalogued_in_en_and_pt(
    w: World,
) -> None:
    proposed = as_obligation(w, seed(w, LONG_A))

    assert (
        render_new_task_notice(proposed, "pt")
        .text.splitlines()[1]
        .endswith("Tarefa sugerida · para 2026-10-30")
    )
    active = proposed.model_copy(update={"state": ObligationState.ACTIVE})
    assert "Nova tarefa" in render_new_task_notice(active, "pt").text
    assert "New task" in render_new_task_notice(active).text
    assert label("suggested_task") == "Suggested task"
    assert label("ambiguous_task", "pt") != label("ambiguous_task")


# --- typing a handle back ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "typed",
    [
        LONG_A,
        "#859af5",
        "859af5",
        "#859af54",
        "859af54122b8",  # pragma: allowlist secret
        "obl_859af5",
    ],
)
def test_accept_takes_the_full_id_the_handle_and_a_longer_start(
    w: World, s: DecisionSession, typed: str
) -> None:
    seed(w, LONG_A)
    seed(w, LONG_B)  # shares only five characters with the first

    result = s.run(f"/accept {typed}")

    assert result.executed is True
    assert result.reply == "\U0001f44d Accepted — it is now an open task\n#859af5"
    assert state_of(w, LONG_A) == (ObligationState.ACTIVE.value, 2)
    assert state_of(w, LONG_B) == (ObligationState.PROPOSED.value, 1)


def test_the_handle_goes_through_the_same_decide_path_as_the_full_id(
    w: World, s: DecisionSession
) -> None:
    seed(w, LONG_A)
    seed(w, LONG_B)

    by_handle = s.run("/dismiss #859af5")
    by_full = s.run(f"/dismiss {LONG_B}")

    assert by_handle.executed and by_full.executed
    assert by_handle.reply.splitlines()[0] == by_full.reply.splitlines()[0]
    assert state_of(w, LONG_A) == state_of(w, LONG_B) == (ObligationState.CANCELLED.value, 2)
    # A second decision on the same task is refused as before: the state rules did not move.
    again = s.run("/accept #859af5")
    assert again.executed is False and "Not waiting for a decision" in again.reply


def test_done_snooze_and_why_take_a_handle_too(w: World, s: DecisionSession) -> None:
    open_one = seed(w, LONG_B, state=ObligationState.ACTIVE, due=EARLY)

    why = s.run("/why #859af9")
    assert why.reply.splitlines()[-1] == "#859af9" and "State · open" in why.reply
    snoozed = s.run("/snooze #859af9 tomorrow 9am")
    assert snoozed.executed is True and snoozed.reply.splitlines()[-1] == "#859af9"
    done = s.run("/done 859af9")
    assert done.executed is True and done.reply == "✅ Done\n#859af9"
    assert state_of(w, open_one)[0] != ObligationState.ACTIVE.value


def test_five_characters_are_not_found_and_the_reply_does_not_echo_them(
    w: World, s: DecisionSession
) -> None:
    seed(w, LONG_A)

    for typed in ("#859af", "859af"):
        result = s.run(f"/accept {typed}")
        assert (result.executed, result.reply) == (False, NOT_FOUND_TEXT)
    assert state_of(w, LONG_A) == (ObligationState.PROPOSED.value, 1)


def test_two_matches_are_ambiguous_and_nothing_is_decided(w: World, s: DecisionSession) -> None:
    seed(w, LONG_A)
    seed(w, SHARES_SIX_WITH_A)

    result = s.run("/accept #859af5")

    # The reply says so and lists the longer handles to type; no title, nothing decided.
    assert result.executed is False
    assert result.reply == f"⚠️ {label('ambiguous_task')}\n#859af541  #859af5ff"
    assert result.styled is not None
    assert [result.styled.text[x.start : x.end] for x in result.styled.spans] == [
        "#859af541",
        "#859af5ff",
    ]
    assert TITLE not in result.reply
    assert label("ambiguous_task", "pt") != label("ambiguous_task")
    assert state_of(w, LONG_A) == (ObligationState.PROPOSED.value, 1)
    assert state_of(w, SHARES_SIX_WITH_A) == (ObligationState.PROPOSED.value, 1)
    # One of the listed handles works.
    assert s.run("/accept #859af541").executed is True
    assert state_of(w, LONG_A)[0] == ObligationState.ACTIVE.value


def test_an_open_task_wins_over_a_closed_one_that_shares_the_start(
    w: World, s: DecisionSession
) -> None:
    seed(w, SHARES_SIX_WITH_A, state=ObligationState.CANCELLED)
    seed(w, LONG_A, state=ObligationState.ACTIVE)

    result = s.run("/done #859af5")

    assert result.executed is True and result.reply.endswith("#859af5")
    assert state_of(w, LONG_A)[0] != ObligationState.ACTIVE.value
    assert state_of(w, SHARES_SIX_WITH_A)[0] == ObligationState.CANCELLED.value


def test_a_closed_task_matches_when_no_open_one_does(w: World, s: DecisionSession) -> None:
    seed(w, SHARES_SIX_WITH_A, state=ObligationState.CANCELLED)

    result = s.run("/done #859af5")

    assert (
        result.executed is False and "Nothing changed" in result.reply
    )  # found: state rules apply


def test_a_handle_with_like_wildcards_matches_nothing(w: World, s: DecisionSession) -> None:
    seed(w, LONG_A)
    for typed in ("#8_9af5", "______"):
        assert s.run(f"/accept {typed}").reply == NOT_FOUND_TEXT
    # The query escapes `%` and `_` itself, whatever the caller passes.
    with w.store.db.reader() as conn:
        for prefix in ("%", "_", "85%", "8_9", "\\"):
            assert find_ids_by_prefix(conn, OWNER, prefix) == []
        assert find_ids_by_prefix(conn, OWNER, "859af5") == [LONG_A]
        assert find_ids_by_prefix(conn, OTHER, "859af5") == []  # the owner is in the query


@pytest.mark.parametrize("command", ["/done", "/accept"])
def test_a_task_that_changes_between_the_read_and_the_write_is_stale_for_a_handle(
    w: World, s: DecisionSession, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    state = ObligationState.ACTIVE if command == "/done" else ObligationState.PROPOSED
    seed(w, LONG_A, state=state)
    original = commands._find_task  # pyright: ignore[reportPrivateUsage]

    def racing(*args: object) -> object:
        found = original(*args)  # type: ignore[arg-type]  # test double over the read
        with w.store.writer.transaction() as conn:  # a link lands after the read
            conn.execute("UPDATE obligations SET revision = revision + 1")
        return found

    monkeypatch.setattr(commands, "_find_task", racing)

    with pytest.raises(PaError) as caught:
        s.run(f"{command} #859af5")

    assert caught.value.category is ErrorCategory.STALE_REVISION
    assert state_of(w, LONG_A)[0] == state.value


def test_a_list_grows_the_handles_that_would_look_the_same(w: World, s: DecisionSession) -> None:
    seed(w, LONG_A, state=ObligationState.ACTIVE, due=EARLY)
    seed(w, SHARES_SIX_WITH_A, state=ObligationState.ACTIVE, due=EARLY)

    reply = s.run("/tasks").reply

    assert "#859af541" in reply and "#859af5ff" in reply
    assert "#859af5\n" not in reply and not reply.count("#859af5 ")
    assert s.run("/done #859af5ff").executed is True


def test_another_owners_task_with_the_same_start_is_never_matched(
    w: World, s: DecisionSession
) -> None:
    seed(w, LONG_A)
    # Another owner's task starts the same way: it must neither make this one ambiguous nor be
    # reachable on its own.
    seed(w, SHARES_SIX_WITH_A, owner=OTHER)
    seed(w, "obl_aaaaaa00000000000000000000000000", owner=OTHER)

    assert s.run("/accept #859af5").executed is True
    assert state_of(w, SHARES_SIX_WITH_A)[0] == ObligationState.PROPOSED.value
    result = s.run("/accept #aaaaaa")
    assert (result.executed, result.reply) == (False, NOT_FOUND_TEXT)
    assert state_of(w, "obl_aaaaaa00000000000000000000000000")[0] == "proposed"


def test_what_is_not_an_identifier_is_not_found(w: World, s: DecisionSession) -> None:
    seed(w, LONG_A)

    for typed in ("#zzzzzz", "#859af5zz", "obl_"):
        result = s.run(f"/accept {typed}")
        assert (result.executed, result.reply) == (False, NOT_FOUND_TEXT), typed
    assert ObligationId(LONG_A)
