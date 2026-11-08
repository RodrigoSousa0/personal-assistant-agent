# ruff: noqa: F811  (a pytest fixture is imported and named again as a test parameter)
"""D4.17i: a chat skill is stored only after the owner taps Yes (AD-30, 8 November amendment).

The chat agent may propose a text-only skill; `skill write` validates it and holds it under a
one-use code, and the skill is stored when that code comes back from the same owner and chat. This
is the `ConfirmationBook` of `/sources disconnect`, not the actions table. The chat half runs the
scripted `FunctionModel` over the chat rig; the Telegram half runs the tap handler (and, once,
the whole supervisor); the terminal half runs `CliAsk` with the y/N prompt. Synthetic data only.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import anyio
import pytest

from pa.actions.notice_buttons import ButtonKind
from pa.actions.proposals import SOURCE_REQUEST_TTL, ActionService
from pa.agents.chat_tools import ChatEnv
from pa.channel.confirmations import ConfirmationStatus
from pa.channel.skill_confirm import (
    MAX_PREVIEW_CHARS,
    SKILL_YES_PREFIX,
    SkillConfirmations,
    SkillWrite,
    skill_preview,
)
from pa.channel.skill_notices import CliSkillRequests, TelegramSkillRequests
from pa.channel.telegram import BUTTON_LABELS
from pa.channel.tools_commands import TELEGRAM_CHANNEL
from pa.cli.ask import CLI_CHANNEL, CliAsk
from pa.core.ids import EntityId
from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context
from pa.db.store import open_store
from pa.ops.onboarding import find_owner_entity
from pa.ops.runtime import database_path
from pa.skills.registry import SkillRegistry
from pa.web.confirm import Binding, ConfirmationBook
from tests.integration.chat_support import Call, ChatRig, Script, make_rig, owner_ctx
from tests.integration.d6_support import CONTROL_CHAT, OWNER
from tests.integration.tap_support import (
    FIRST_MESSAGE_ID,
    USER_ID,
    TapRig,
    build_tap_rig,
)
from tests.integration.test_ask_john import (
    OWNER as ASK_OWNER,
)
from tests.integration.test_ask_john import (  # noqa: F401  (`prepared` is a fixture)
    Prepared,
    prepared,
    running,
    say_and_wait,
    settle,
)
from tests.integration.test_chat_confirmations import (
    CONTROL,
    confirm_world,
    data_of,
    keyboard,
    tap,
)

pytestmark = pytest.mark.anyio

ABOUT = "Seat preference for travel bookings."
BODY = "I prefer aisle seats."
WRITE = Call("skill", {"action": "write", "name": "seat-pref", "body": BODY, "about": ABOUT})
UPDATED = "✅ Skill updated: seat-pref"
WAITING = "Needs confirmation: seat-pref"


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[ChatRig]:
    made = make_rig(tmp_path)
    yield made
    made.world.store.close()


def stored(rig: ChatRig) -> list[str]:
    return [skill.name for skill in rig.skills.chat_skills(owner_ctx())]


async def propose(rig: ChatRig, call: Call = WRITE, *, mid: str = "m1") -> Any:
    source = rig.message(f"owner_{mid}", "remember I prefer aisle seats")
    return await rig.turn(Script([call, "ok"]), "remember", message_id=mid, message_event=source)


# --- 1. the tool stores nothing and offers the tap ----------------------------------------------


async def test_skill_write_stores_nothing_and_offers_the_button(rig: ChatRig) -> None:
    script = Script([WRITE, "I asked you to confirm."])
    source = rig.message("owner_m1", "remember I prefer aisle seats")
    result = await rig.turn(script, "remember", message_id="m1", message_event=source)

    assert stored(rig) == []
    assert rig.rows("SELECT 1 FROM chat_skill_history") == []
    assert result.text.endswith(WAITING)
    assert [(r.name, r.about, r.body) for r in result.skill_requests] == [
        ("seat-pref", ABOUT, BODY)
    ]
    assert "tap Yes" in script.shown[1]  # what the model is told
    code = result.skill_requests[0].code
    assert code.replace("-", "") not in "".join(script.shown).replace("-", "")  # never the code
    assert code not in result.text


async def test_yes_stores_exactly_the_held_text_with_history(rig: ChatRig) -> None:
    result = await propose(rig)
    answers = rig.tap_skills(result)

    assert [(a.line, a.stored) for a in answers] == [(UPDATED, True)]
    held = rig.skills.get_chat_skill(owner_ctx(), "seat-pref")
    assert held is not None and held.body == BODY and held.description == ABOUT
    assert held.written_in_tainted_turn is False and held.version == 1
    history = rig.rows("SELECT op, version, turn_id, after_body FROM chat_skill_history")
    assert [(r["op"], r["version"], r["turn_id"], r["after_body"]) for r in history] == [
        ("create", 1, "turn_m1", BODY)
    ]
    derived = rig.rows("SELECT source_ref FROM chat_skill_derivations")
    assert len(derived) == 1 and derived[0]["source_ref"].startswith("event:")


async def test_no_stores_nothing_and_kills_the_yes(rig: ChatRig) -> None:
    result = await propose(rig)
    confirm = rig.env.skill_confirm
    assert confirm is not None
    code = result.skill_requests[0].code

    declined = confirm.decline(rig.binding(), code)
    assert (declined.line, declined.stored) == ("❌ Not done: declined", False)
    assert stored(rig) == []
    assert [a.stored for a in rig.tap_skills(result)] == [False]  # the Yes of the same proposal
    assert stored(rig) == []


async def test_updating_an_existing_skill_asks_again_and_keeps_history(rig: ChatRig) -> None:
    rig.tap_skills(await propose(rig, mid="m1"))
    again = Call("skill", {"action": "write", "name": "seat-pref", "body": "Window seats."})
    second = await propose(rig, again, mid="m2")

    kept = rig.skills.get_chat_skill(owner_ctx(), "seat-pref")
    assert kept is not None and kept.body == BODY and kept.version == 1  # nothing until the tap
    assert second.text.endswith(WAITING)

    assert [a.line for a in rig.tap_skills(second)] == [UPDATED]
    changed = rig.skills.get_chat_skill(owner_ctx(), "seat-pref")
    assert changed is not None and changed.body == "Window seats." and changed.version == 2
    assert changed.description == ABOUT  # kept when left empty, as before
    ops = [r["op"] for r in rig.rows("SELECT op FROM chat_skill_history ORDER BY version")]
    assert ops == ["create", "update"]


# --- 2. the refusals: nothing is written --------------------------------------------------------


async def test_a_second_tap_replays_nothing(rig: ChatRig) -> None:
    result = await propose(rig)
    assert [a.stored for a in rig.tap_skills(result)] == [True]
    replay = rig.tap_skills(result)
    assert [a.stored for a in replay] == [False]
    assert replay[0].line == "❌ Not done: I am not allowed to do that"
    held = rig.skills.get_chat_skill(owner_ctx(), "seat-pref")
    assert held is not None and held.version == 1


@pytest.mark.parametrize(
    "binding",
    [
        Binding("owner_someone_else", "telegram", CONTROL_CHAT),  # another owner
        Binding(str(OWNER), "telegram", "another_chat"),  # another chat
        Binding(str(OWNER), "cli", CONTROL_CHAT),  # another channel
    ],
    ids=["wrong-owner", "wrong-chat", "wrong-channel"],
)
async def test_a_code_from_another_owner_chat_or_channel_writes_nothing(
    rig: ChatRig, binding: Binding
) -> None:
    result = await propose(rig)
    refused = rig.tap_skills(result, binding=binding)
    assert [a.stored for a in refused] == [False] and stored(rig) == []
    # A refused foreign tap does not spend the code: the right chat can still say yes.
    assert [a.stored for a in rig.tap_skills(result)] == [True]


async def test_an_expired_code_writes_nothing(rig: ChatRig) -> None:
    result = await propose(rig)
    rig.clock.advance(timedelta(minutes=11))
    answers = rig.tap_skills(result)
    assert [(a.line, a.stored) for a in answers] == [
        ("❌ Not done: the approval ran out of time", False)
    ]
    assert stored(rig) == []


async def test_a_held_text_whose_digest_changed_writes_nothing(rig: ChatRig) -> None:
    """The book holds the text and the digest taken when it was proposed; a held text that no
    longer matches its digest is refused, so what is stored is what the owner agreed to."""
    book: ConfirmationBook[SkillWrite] = ConfirmationBook(rig.clock)
    skills = SkillConfirmations(rig.clock, book=book)
    asked = SkillWrite("seat-pref", ABOUT, BODY, "turn_1")
    bound = rig.binding()
    issued = book.issue(bound, asked, digest="not-the-digest-of-this-text", subject="skill:x")
    answer = skills.confirm(rig.ctx, rig.skills, bound, issued.code, tapped=True)
    assert (answer.stored, stored(rig)) == (False, [])


async def test_a_tainted_turn_still_refuses_and_offers_nothing(rig: ChatRig) -> None:
    rig.message("lunch", "Shall we have lunch next Friday at 13:00?")
    script = Script([Call("search", {"q": "lunch Friday"}), WRITE, "ok"])
    result = await rig.turn(script, "remember what Ana said")
    assert result.state is not None and result.state.tainted
    assert result.skill_requests == () and stored(rig) == []
    assert "cannot write a skill" in script.shown[2]


async def test_an_invalid_skill_is_refused_before_any_request(rig: ChatRig) -> None:
    sneaky = Call(
        "skill",
        {"action": "write", "name": "booking", "body": "x", "about": "a\ncapabilities: notify"},
    )
    result = await propose(rig, sneaky)
    assert result.skill_requests == () and stored(rig) == []
    assert result.text.endswith("❌ Not done: I am not allowed to do that")


async def test_a_process_that_cannot_ask_stores_nothing(rig: ChatRig) -> None:
    rig.env.skill_confirm = None
    result = await propose(rig)
    assert result.skill_requests == () and stored(rig) == []
    assert "Needs confirmation" not in result.text


# --- 3. Telegram: Yes and No buttons -------------------------------------------------------------


@pytest.fixture
def taps(tmp_path: Path) -> Iterator[TapRig]:
    built = build_tap_rig(tmp_path, skills=True)
    yield built
    assert built.fake.violations == []
    built.close()


def present(taps: TapRig, name: str = "seat-pref") -> tuple[str, str]:
    assert taps.skills is not None
    write = SkillWrite(name, ABOUT, BODY, "turn_1")
    request = taps.skills.request(Binding(str(OWNER), "telegram", str(USER_ID)), write)
    shown = TelegramSkillRequests(taps.ctx, taps.w.store, taps.adapter, taps.w.clock).present(
        request
    )
    assert shown.status is ConfirmationStatus.ASKED
    index = len(taps.fake.sent) - 1
    buttons = {b.kind: b.token_id for b in taps.ordered_buttons(FIRST_MESSAGE_ID + index)}
    return buttons[ButtonKind.SKILL_YES], buttons[ButtonKind.SKILL_NO]


def telegram_stored(taps: TapRig) -> list[str]:
    registry = SkillRegistry(taps.w.store, taps.w.clock)
    return [s.name for s in registry.chat_skills(taps.ctx)]


def test_the_notice_shows_the_text_with_a_yes_and_a_no_button(taps: TapRig) -> None:
    yes, no = present(taps)
    body = str(taps.fake.sent[0]["text"])
    assert "seat-pref" in body and BODY in body and ABOUT in body
    assert yes.startswith(SKILL_YES_PREFIX) and no != yes
    keys = taps.fake.sent[0]["reply_markup"]["inline_keyboard"][0]
    labels = [BUTTON_LABELS[ButtonKind.SKILL_YES], BUTTON_LABELS[ButtonKind.SKILL_NO]]
    assert [k["text"] for k in keys] == labels
    assert telegram_stored(taps) == []  # asking stores nothing


def test_yes_tap_stores_the_skill_once_and_a_second_tap_does_nothing(taps: TapRig) -> None:
    yes, _ = present(taps)
    taps.tap(yes)
    taps.poll()
    assert telegram_stored(taps) == ["seat-pref"]
    assert any(str(m["text"]) == UPDATED for m in taps.fake.sent)

    before = len(taps.fake.sent)
    taps.tap(yes)
    taps.poll()
    assert telegram_stored(taps) == ["seat-pref"] and len(taps.fake.sent) == before
    versions = taps.w.store.db
    with versions.reader() as conn:
        assert conn.execute("SELECT version FROM chat_skills").fetchall()[0]["version"] == 1


def test_no_tap_stores_nothing_and_the_yes_is_dead(taps: TapRig) -> None:
    yes, no = present(taps)
    taps.tap(no)
    taps.poll()
    taps.tap(yes)
    taps.poll()
    assert telegram_stored(taps) == []


def test_the_notice_holds_no_code_once_the_request_ends(taps: TapRig) -> None:
    yes, _ = present(taps)
    code = yes[len(SKILL_YES_PREFIX) :]
    with taps.w.store.db.reader() as conn:
        held = conn.execute(
            "SELECT 1 FROM actions WHERE payload_json LIKE ?", (f"%{code}%",)
        ).fetchall()
    assert len(held) == 1
    taps.tap(yes)
    taps.poll()
    with taps.w.store.db.reader() as conn:
        left = conn.execute(
            "SELECT 1 FROM actions WHERE payload_json LIKE ? OR preview LIKE ?",
            (f"%{code}%", f"%{code}%"),
        ).fetchall()
    assert left == []


def test_an_unanswered_skill_notice_is_redacted_when_the_request_expires(taps: TapRig) -> None:
    yes, _ = present(taps)
    code = yes[len(SKILL_YES_PREFIX) :]
    taps.w.clock.advance(SOURCE_REQUEST_TTL + timedelta(minutes=1))
    ActionService(taps.w.store).redact_ended_confirmation_notices(taps.ctx, taps.w.clock.now())
    with taps.w.store.db.reader() as conn:
        left = conn.execute(
            "SELECT 1 FROM actions WHERE payload_json LIKE ?", (f"%{code}%",)
        ).fetchall()
    assert left == []


# --- 4. Telegram, whole supervisor: the agent's proposal reaches the owner as buttons ----------


async def test_the_supervisor_shows_buttons_and_the_tap_stores_the_skill(
    prepared: Prepared,
) -> None:
    world = confirm_world(prepared, Script([WRITE, "I asked you to confirm."]))
    async with running(world.supervisor):
        reply, _notice = await say_and_wait(world, "remember I prefer aisle seats", replies=2)
        assert reply.endswith(WAITING)
        assert world.query("SELECT COUNT(*) FROM chat_skills") == [(0,)]
        assert [b["text"] for b in keyboard(world, 1)] == [
            BUTTON_LABELS[ButtonKind.SKILL_YES],
            BUTTON_LABELS[ButtonKind.SKILL_NO],
        ]
        tap(world, data_of(world, 1, BUTTON_LABELS[ButtonKind.SKILL_YES]), 9002)
        await settle(world, lambda: len(world.replies()) >= 3)
    assert world.replies()[2] == UPDATED
    assert world.query("SELECT name, version FROM chat_skills") == [("seat-pref", 1)]
    await world.close()


# --- 5. the terminal: the same proposal is a y/N prompt ------------------------------------------


def port_binding() -> Binding:
    return Binding(str(OWNER), CLI_CHANNEL, CONTROL_CHAT)


def terminal(
    rig: ChatRig, answer: str, *, interactive: bool = True
) -> tuple[CliSkillRequests, list[str]]:
    rig.env.confirm_channel = CLI_CHANNEL
    assert rig.env.skill_confirm is not None
    prompts: list[str] = []

    def prompt(text: str) -> str:
        prompts.append(text)
        return answer

    cli = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    port = CliSkillRequests(
        cli,
        rig.world.store,
        rig.clock,
        rig.env.skill_confirm,
        Binding(str(OWNER), CLI_CHANNEL, CONTROL_CHAT),
        prompt=prompt,
        interactive=interactive,
    )
    return port, prompts


async def test_in_the_terminal_y_stores_the_skill(rig: ChatRig) -> None:
    port, prompts = terminal(rig, "y")
    result = await propose(rig)
    assert stored(rig) == []
    done = port.present(result.skill_requests[0])
    assert (done.status, done.line) == (ConfirmationStatus.CONFIRMED, UPDATED)
    assert stored(rig) == ["seat-pref"]
    assert len(prompts) == 1 and BODY in prompts[0] and "[y/N]" in prompts[0]


@pytest.mark.parametrize("answer", ["n", "", "maybe", "yy"])
async def test_in_the_terminal_anything_but_yes_declines(rig: ChatRig, answer: str) -> None:
    port, _ = terminal(rig, answer)
    result = await propose(rig)
    done = port.present(result.skill_requests[0])
    assert done.status is ConfirmationStatus.DECLINED and stored(rig) == []


async def test_in_the_terminal_without_a_tty_nothing_is_asked_or_stored(rig: ChatRig) -> None:
    port, prompts = terminal(rig, "y", interactive=False)
    result = await propose(rig)
    done = port.present(result.skill_requests[0])
    assert done.status is ConfirmationStatus.NOT_DONE
    assert done.line.startswith("❌ Not done: needs your confirmation")
    # A proposal lives in this process only, so the hint is to ask again, never "to confirm".
    assert "ask again in `john` or in Telegram" in done.line and "to confirm" not in done.line
    assert prompts == [] and stored(rig) == []
    # The code was spent: it cannot be redeemed afterwards from anywhere.
    assert [a.stored for a in rig.tap_skills(result, binding=port_binding())] == [False]


async def test_a_telegram_code_does_not_work_in_the_terminal(rig: ChatRig) -> None:
    """Parity: the code is bound to the channel it was issued on."""
    result = await propose(rig)  # issued for Telegram
    port, _ = terminal(rig, "y")
    rig.env.confirm_channel = "telegram"
    done = port.present(result.skill_requests[0])
    assert done.status is ConfirmationStatus.NOT_DONE and stored(rig) == []


async def test_cliask_puts_the_proposal_to_the_owner_after_the_reply(
    prepared: Prepared,
) -> None:
    world = confirm_world(prepared, Script([WRITE, "I asked you to confirm."]))
    store = open_store(database_path(world.settings))
    ask = world.parts.ask
    assert ask is not None
    deps = ask(store)
    assert deps is not None and deps.chat_agent is not None
    assert deps.chat_agent.skill_confirm is not None
    cli_ctx = issue_trusted_context(ASK_OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    prompts: list[str] = []

    def prompt(text: str) -> str:
        prompts.append(text)
        return "y"

    from pa.memory.conversation import CLI_CHAT_ID

    session = CliAsk(
        deps,
        cli_ctx,
        world.vt.clock,
        CONTROL,
        db_path=database_path(world.settings),
        per_hour=world.settings.ask_rate_per_hour,
        store=store,
        owner_entity=find_owner_entity(store, cli_ctx) or EntityId("no_owner_entity_yet"),
        language="en",
        skill_requests=CliSkillRequests(
            cli_ctx,
            store,
            world.vt.clock,
            deps.chat_agent.skill_confirm,
            Binding(str(ASK_OWNER), CLI_CHANNEL, CLI_CHAT_ID),
            prompt=prompt,
            interactive=True,
        ),
    )
    try:
        reply = await anyio.to_thread.run_sync(session.answer, "remember I prefer aisle seats")
        assert reply.endswith(WAITING)
        with store.db.reader() as conn:
            assert conn.execute("SELECT COUNT(*) FROM chat_skills").fetchone()[0] == 0
        lines = await anyio.to_thread.run_sync(session.confirm_pending)
        assert lines == [UPDATED]
        with store.db.reader() as conn:
            assert [r[0] for r in conn.execute("SELECT name FROM chat_skills")] == ["seat-pref"]
        assert len(prompts) == 1
    finally:
        await anyio.to_thread.run_sync(session.close)
        store.close()
    await world.close()


# --- 6. the owner reads the whole text before Yes ------------------------------------------------


def text_at(limit: int, name: str = "seat-pref") -> str:
    """A plain body that makes the owner's preview exactly `limit` characters."""
    length = limit - len(name) - 1 - len(ABOUT) - 1
    body = ("word " * (length // 5 + 1))[:length]
    return body[:-1] + "x" if body.endswith(" ") else body


def long_write(body: str) -> Call:
    return Call("skill", {"action": "write", "name": "seat-pref", "body": body, "about": ABOUT})


def test_the_cap_leaves_room_in_one_telegram_message() -> None:
    assert MAX_PREVIEW_CHARS + 100 <= 2000 < 4096  # the owner notice text holds 2,000


async def test_a_body_over_the_cap_is_refused_and_holds_nothing(rig: ChatRig) -> None:
    book: ConfirmationBook[SkillWrite] = ConfirmationBook(rig.clock)
    rig.env.skill_confirm = SkillConfirmations(rig.clock, book=book)
    script = Script([long_write(text_at(MAX_PREVIEW_CHARS + 1)), "ok"])
    result = await rig.turn(script, "remember", message_event=rig.message("o1", "remember"))

    assert result.skill_requests == () and stored(rig) == []
    assert book.pending(rig.binding()) == 0
    assert "too long to show the owner in full; shorten it" in script.shown[1]
    assert "Needs confirmation" not in result.text


async def test_a_body_exactly_at_the_cap_is_shown_whole_and_yes_stores_exactly_it(
    rig: ChatRig,
) -> None:
    body = text_at(MAX_PREVIEW_CHARS)
    result = await propose(rig, long_write(body))
    (request,) = result.skill_requests
    shown = skill_preview(request.name, request.about, request.body)
    assert len(shown) == MAX_PREVIEW_CHARS and "\u2026" not in shown and body in shown

    assert [a.stored for a in rig.tap_skills(result)] == [True]
    held = rig.skills.get_chat_skill(owner_ctx(), "seat-pref")
    assert held is not None and held.body == body


def test_the_telegram_notice_at_the_cap_shows_every_character_in_one_message(
    taps: TapRig,
) -> None:
    assert taps.skills is not None
    body = text_at(MAX_PREVIEW_CHARS)
    request = taps.skills.request(
        Binding(str(OWNER), "telegram", str(USER_ID)), SkillWrite("seat-pref", ABOUT, body, "t1")
    )
    TelegramSkillRequests(taps.ctx, taps.w.store, taps.adapter, taps.w.clock).present(request)
    sent = str(taps.fake.sent[0]["text"])
    assert body in sent and "\u2026" not in sent and len(sent) < 4096


def test_the_chat_env_binds_codes_to_the_shared_telegram_channel_name() -> None:
    assert ChatEnv.__dataclass_fields__["confirm_channel"].default == TELEGRAM_CHANNEL
