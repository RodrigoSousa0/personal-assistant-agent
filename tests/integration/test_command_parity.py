"""D11.2 command parity (binding owner rule, 28 October 2026): every owner command works the same
from the Telegram chat and from the John AI CLI, because both run one router and one set of
handlers.

The test lists the commands from the router's own grammar tables, so a command that a later slice
adds to the router appears here without an edit, and fails until `john` reaches it. For each one
it checks, against three identical synthetic worlds:

- the `john` session has the slash command and the command line has the verb (the table in
  `pa.cli.program`), found by name, not by a list kept here;
- the Telegram loop's reply, the `LocalOwnerChannel` reply (the one command service of `john`),
  the `john <verb>` output and the session's output say the same thing for the same state;
- a refusal is the same typed category in all of them.

A command added to the router only (or to the CLI only) fails
`test_a_command_in_one_channel_only_fails`.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from pa.actions.adapters import FakeOwnerChannel
from pa.app import build_parser, main
from pa.channel import owner_router
from pa.channel.bare_commands import BARE_COMMANDS
from pa.channel.commands import ConversationCommands, OwnerCommandHandler, OwnerCommandServices
from pa.channel.inbound import HELP_TEXT, OwnerChannelLoop, _refusal_text
from pa.channel.owner_router import (
    DurableSeenMessages,
    OwnerChannelConfig,
    OwnerRouter,
    StoredSentMessages,
)
from pa.channel.telegram import BINDING_KEY, TelegramBinding, telegram_connection_id
from pa.cli import screens, voice
from pa.cli.local_channel import LocalOwnerChannel, ReplyKind
from pa.cli.program import OWNER_COMMAND_VERBS, ProgramSeams
from pa.cli.session import ALIASES
from pa.core.models import (
    Connection,
    ConnectionState,
    EntityKind,
    ObligationState,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory
from pa.memory.conversation import ConversationLog
from pa.memory.feedback import FeedbackService
from pa.memory.identity import IdentityService
from pa.memory.owner_profile import OwnerProfile
from pa.ops.onboarding import OWNER_ENTITY_NAME
from tests.cli_support import make_ui
from tests.integration.d6_support import (
    CONTROL_CHAT,
    OWNER,
    OWNER_HANDLE,
    T0,
    World,
    build_world,
    rows,
)
from tests.integration.telegram_support import BOT_ID, USER_ID, memory_secrets
from tests.integration.test_john_cli_session import Script
from tests.integration.test_owner_channel_loop import msg
from tests.integration.test_owner_commands import day, register, seed_obligation

TG_CONN = telegram_connection_id(BOT_ID)
# Samples for the commands the router knows today. A command the router learns and this table
# does not know FAILS `test_every_router_command_is_reached_from_both_channels`: the next slice
# adds its sample (and its verb) here, which is the point of the rule.
SAMPLES: dict[str, str] = {
    "status": "/status",
    "tasks": "/tasks",
    "why": "/why obl_seed_3",
    "accept": "/accept obl_seed_1",
    "dismiss": "/dismiss obl_seed_2",
    "done": "/done obl_seed_3",
    # An absolute date: the chat message and the terminal line are sent at different moments.
    "snooze": "/snooze obl_seed_3 2026-11-03 09:00",
    # TV2-a (AD-37): the owner's edits of a task and its steps, absolute times for the same reason.
    "due": "/due obl_seed_3 2026-12-20",
    "rename": "/rename obl_seed_3 A new title",
    "remind": "/remind obl_seed_3 2026-11-03 09:00",
    "wait": "/wait obl_seed_3",
    "step": "/step obl_seed_3 add Call the agent",
    "plan": "/plan obl_seed_3",
    "approve": f"/approve act_missing sha256:{'0' * 64} nonce_does_not_exist",
    "deny": "/deny act_missing",
    "correct": "/correct my dentist moved to Tuesday",
    "pause": "/pause conn_family_chat",
    "resume": "/resume conn_family_chat",
    "help": "/help",
    "new": "/new",
    "forget": "/forget chat",
    "skills": "/skills",
    "memory": "/memory",
    "sites": "/sites",
    "tools": "/tools",
    "sources": "/sources",
    "mcp": "/mcp",
}
# The Tools area draws designed screens in the terminal and a text with buttons in Telegram; both
# come from the same entries (`pa.ops.tools_catalog`). `test_the_tools_commands_*` below compares
# them on the facts instead of the line-for-line reword the other commands use.
TOOLS_WORDS = frozenset({"tools", "sources", "mcp"})
# How a sample is written as `john <verb> ...`: the arguments after the verb name.
VERB_ARGS: dict[str, list[str]] = {
    "why": ["obl_seed_3"],
    "accept": ["obl_seed_1"],
    "dismiss": ["obl_seed_2"],
    "done": ["obl_seed_3"],
    "snooze": ["obl_seed_3", "2026-11-03", "09:00"],
    "due": ["obl_seed_3", "2026-12-20"],
    "rename": ["obl_seed_3", "A", "new", "title"],
    "remind": ["obl_seed_3", "2026-11-03", "09:00"],
    "wait": ["obl_seed_3"],
    "step": ["obl_seed_3", "add", "Call", "the", "agent"],
    "plan": ["obl_seed_3"],
    "approve": ["act_missing", f"sha256:{'0' * 64}", "nonce_does_not_exist"],
    "deny": ["act_missing"],
    "correct": ["my", "dentist", "moved", "to", "Tuesday"],
    "pause": ["conn_family_chat"],
    "resume": ["conn_family_chat"],
    "forget": ["chat"],
    "skills": [],
    "memory": [],
    "tools": [],
    "sources": ["show"],
    "mcp": [],
}
EXTRA_WORDS = {"start": "help"}  # `/start` is Telegram's name for the help request


def command_words(pattern: re.Pattern[str]) -> set[str]:
    """The command words one grammar pattern starts with: `/status` gives {status},
    `/(?:help|start)` gives {help, start}."""
    text = pattern.pattern
    group = re.match(r"/\(\?:([\w|]+)\)", text)
    if group is not None:
        return set(group.group(1).split("|"))
    plain = re.match(r"/(\w+)", text)
    assert plain is not None, f"cannot read a command word from {text!r}"
    return {plain.group(1)}


def router_commands() -> set[str]:
    """Every command word the router's grammar tables accept."""
    words: set[str] = set()
    for table in (
        owner_router._GRAMMAR,
        owner_router._DECISION_GRAMMAR,
        owner_router._CONVERSATION_GRAMMAR,
        owner_router._SITES_GRAMMAR,
        owner_router._TOOLS_GRAMMAR,
        owner_router._MEMORY_GRAMMAR,
    ):
        for _, pattern in table:
            words |= command_words(pattern)
    words |= command_words(owner_router._HELP)
    words |= command_words(owner_router._SKILLS)
    return words


def coverage_problems(commands: set[str]) -> list[str]:
    """What stops a router command from being reached from the John AI CLI: no verb in the
    table, no verb in the parser, no slash command in the session, or no parity sample."""
    parser = build_parser("john")
    (subparsers,) = (a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    verbs = set(subparsers.choices)
    problems: list[str] = []
    for word in sorted(commands):
        canonical = EXTRA_WORDS.get(word, word)
        if canonical != word:
            if ALIASES.get(word) != canonical:
                problems.append(f"/{word}: the session does not alias it to /{canonical}")
            continue
        verb = OWNER_COMMAND_VERBS.get(word)
        if verb is None:
            problems.append(f"/{word}: no verb in OWNER_COMMAND_VERBS")
        elif verb not in verbs:
            problems.append(f"/{word}: `john {verb}` is not in the parser")
        if voice.spec_for(word) is None:
            problems.append(f"/{word}: not a session command")
        if word not in SAMPLES:
            problems.append(f"/{word}: no parity sample in this test")
    return problems


def test_every_router_command_is_reached_from_both_channels() -> None:
    commands = router_commands()
    assert {"status", "tasks", "why", "accept", "dismiss", "approve", "deny"} <= commands
    assert {"correct", "pause", "resume", "help", "new", "forget", "skills", "sites"} <= commands
    assert coverage_problems(commands) == []


def test_a_command_in_one_channel_only_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """A command added to the router and not to the CLI is reported, by name."""
    extra = (owner_router.OwnerCommandKind.STATUS, re.compile(r"/frobnicate"))
    monkeypatch.setattr(owner_router, "_GRAMMAR", (*owner_router._GRAMMAR, extra))
    problems = coverage_problems(router_commands())
    assert any(p.startswith("/frobnicate: no verb") for p in problems)
    assert any(p.startswith("/frobnicate: not a session command") for p in problems)


def test_a_verb_in_the_cli_only_is_not_a_chat_command() -> None:
    """The reverse direction: a verb that stands for a chat command that does not exist."""
    extras = {k for k, v in OWNER_COMMAND_VERBS.items() if v is not None} - router_commands()
    assert extras == set()


# --- one world per channel --------------------------------------------------------------------


@dataclass
class Rig:
    w: World
    secrets: object
    log: ConversationLog
    adapter: FakeOwnerChannel
    loop: OwnerChannelLoop
    local: LocalOwnerChannel
    db: Path


def build(tmp_path: Path, name: str) -> Rig:
    folder = tmp_path / name
    folder.mkdir()
    w = build_world(folder)
    ctx = issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.PERSONAL)
    w.store.connections.register_connection(
        ctx,
        Connection(
            connection_id=TG_CONN,
            owner_id=OWNER,
            provider="telegram",
            provider_principal=str(BOT_ID),
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        T0,
    )
    register(w, "conn_gmail_x")
    entity = (
        IdentityService(w.store, w.clock)
        .create_entity(ctx, OWNER_ENTITY_NAME, kind=EntityKind.PERSON)
        .entity_id
    )
    log = ConversationLog(w.store, w.clock)
    profile = OwnerProfile(
        w.store, w.clock, log, control_connection_id=TG_CONN, owner_entity=entity
    )
    config = OwnerChannelConfig(
        owner_id=OWNER,
        owner_handle=OWNER_HANDLE,
        control_chat_id=CONTROL_CHAT,
        control_connection_id=TG_CONN,
    )
    adapter = FakeOwnerChannel(str(TG_CONN), CONTROL_CHAT, w.clock)
    loop = OwnerChannelLoop(
        ctx=ctx,
        store=w.store,
        config=config,
        router=OwnerRouter(
            config,
            DurableSeenMessages(w.store, OWNER, w.clock),
            w.clock,
            sent=StoredSentMessages(w.store, OWNER),
        ),
        handler=OwnerCommandHandler(
            w.approvals,
            OwnerCommandServices(
                store=w.store,
                feedback=FeedbackService(w.store, w.clock),
                channel=config,
                owner_entity=entity,
            ),
        ),
        adapter=adapter,
        clock=w.clock,
        conversation=log,
        profile=profile,
    )
    local = LocalOwnerChannel(
        w.store,
        OWNER,
        w.clock,
        RuntimeMode.PERSONAL,
        control_connection=TG_CONN,
        owner_entity=entity,
        conversation=ConversationCommands(log, profile),
    )
    secrets = memory_secrets()
    secrets.set(BINDING_KEY, TelegramBinding(USER_ID, USER_ID, BOT_ID).to_json())
    # Two proposed tasks and one open task, the same in every world.
    seed_obligation(w, 1, "First proposed", day(date(2026, 11, 7)), state=ObligationState.PROPOSED)
    seed_obligation(w, 2, "Second proposed", day(date(2026, 11, 8)), state=ObligationState.PROPOSED)
    seed_obligation(w, 3, "Open task", day(date(2026, 11, 9)))
    return Rig(w, secrets, log, adapter, loop, local, w.store.db.path)


@pytest.fixture
def worlds(tmp_path: Path) -> Iterator[tuple[Rig, Rig, Rig]]:
    rigs = (build(tmp_path, "telegram"), build(tmp_path, "service"), build(tmp_path, "cli"))
    yield rigs
    for rig in rigs:
        rig.w.store.close()


def telegram_says(rig: Rig, text: str) -> tuple[str, bool]:
    """What the Telegram path sent for `text`, and whether it was a refusal."""
    before = len(rig.adapter.log)
    result = rig.loop.process(msg(text, connection_id=TG_CONN))
    assert len(rig.adapter.log) == before + 1, "the Telegram path must answer once"
    return rig.adapter.log[-1].text, result.refused


def same_words(text: str) -> str:
    """The reply with the random part of each ID removed: two worlds built the same way differ
    only in the IDs that are drawn at random."""
    # Whitespace is collapsed: a terminal wraps a long line at its own width (Windows differs from
    # Linux), and a wrap changes line breaks, never words.
    masked = re.sub(r"\b(obl|fact|act|evt|entity)_[0-9a-f]{32}\b", r"\1_ID", text)
    masked = re.sub(r"(?<!\w)#[0-9a-f]{6}\b", "#ID", masked)  # a task handle (D11.10)
    return " ".join(masked.split())


@pytest.mark.parametrize("word", sorted(SAMPLES.keys() - TOOLS_WORDS))
def test_the_command_service_gives_telegrams_reply_or_refusal(
    worlds: tuple[Rig, Rig, Rig], word: str
) -> None:
    telegram, service, _ = worlds
    text, refused = telegram_says(telegram, SAMPLES[word])
    local = service.local.run(SAMPLES[word])
    assert (local.category is not None) is refused
    if refused:
        assert _refusal_text(ErrorCategory(local.category or "")) == text
    else:
        assert same_words(local.text) == same_words(text)
    assert state_of(telegram) == state_of(service)  # the same effect on the same state


def state_of(rig: Rig) -> list[tuple[object, ...]]:
    return [
        tuple(r)
        for r in rows(
            rig.w.store,
            "SELECT obligation_id, state FROM obligations WHERE obligation_id LIKE 'obl_seed_%'"
            " ORDER BY obligation_id",
        )
    ] + [
        tuple(r)
        for r in rows(rig.w.store, "SELECT connection_id, state FROM connections ORDER BY 1")
    ]


def john(
    rig: Rig, tmp: Path, monkeypatch: pytest.MonkeyPatch, *argv: str, lines: tuple[str, ...] = ()
) -> tuple[int, str]:
    """Run `john <argv>` against this rig's database; `lines` are typed into prompts."""
    monkeypatch.chdir(tmp)
    monkeypatch.setenv("PA_MODE", "personal")
    monkeypatch.setenv("PA_DATA_DIR", str(rig.db.parent))
    monkeypatch.setenv("PA_RUN_OWNER", OWNER)
    out = io.StringIO()
    seams = ProgramSeams(
        stdout=out,
        env={"NO_COLOR": "1"},
        read=Script(*lines),
        stdin_tty=lambda: False,
        secrets=rig.secrets,  # pyright: ignore[reportArgumentType] - a SecretStore
        history=False,
        clock=rig.w.clock,
    )
    with contextlib.redirect_stdout(out):  # the old plain verbs print
        code = main(list(argv), prog="john", seams=seams)
    return code, out.getvalue()


def reworded(word: str, text: str, category: str | None, *, in_session: bool = False) -> str:
    """How the John AI CLI words a handler reply (`voice.reword_reply`), drawn as plain text:
    hints are shell commands for a verb and slash commands inside the session."""
    ui, buffer = make_ui("ascii80")
    ui.in_session = in_session
    label = voice.source_name("chat_fixture")  # what the session calls the synthetic source
    screens.draw_reply(
        ui, voice.reword_reply(word, text, category=category, source_label=label, subject=None)
    )
    return buffer.getvalue()


# Commands whose `john <verb> --db .. --owner ..` is the old plain-text verb: its output is the
# handler's reply, line for line. Without those flags the same verbs draw the designed screens
# (`test_the_screen_verbs_show_the_facts_the_session_shows` below).
LEGACY = {"status", "tasks", "why", "approve", "deny"}


@pytest.mark.parametrize("word", sorted(SAMPLES.keys() - TOOLS_WORDS))
def test_the_verb_says_the_same_as_telegram(
    worlds: tuple[Rig, Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, word: str
) -> None:
    telegram, _, cli = worlds
    text, refused = telegram_says(telegram, SAMPLES[word])
    verb = OWNER_COMMAND_VERBS[word]
    assert verb is not None
    extra = ["--db", str(cli.db), "--owner", OWNER] if word in LEGACY else []
    code, out = john(cli, tmp_path, monkeypatch, verb, *VERB_ARGS.get(word, []), *extra)
    if word in LEGACY:
        # The handler's own text, line for line; a refusal prints its category and message.
        if refused:
            assert code == 1
        else:
            assert code == 0 and same_words(out.strip()) == same_words(text.strip())
    elif refused:
        assert code == 1, out
    elif word == "help":
        assert code == 0 and "/status" in out and "/forget chat" in out
    elif word == "forget":
        # The explanation, then a question that a script cannot answer without --yes.
        assert reworded("forget", text, None).strip().split("\n")[0][:20] in out
        assert code == 1 and "yes or no" in out
    else:
        assert code == 0, out
        assert same_words(reworded(word, text, None).strip()) in same_words(out)
    assert state_of(telegram) == state_of(cli) or word in {"forget", "help"}


@pytest.mark.parametrize("word", ["tasks", "why", "approve", "deny"])
def test_the_screen_verbs_show_the_facts_the_session_shows(
    worlds: tuple[Rig, Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, word: str
) -> None:
    """Without --db and --owner an owner verb is the session line: the same screen and the same
    reworded refusal, not the chat's plain text."""
    _, _, cli = worlds
    code, out = john(cli, tmp_path, monkeypatch, word, *VERB_ARGS.get(word, []))
    assert "Traceback" not in out and "Pending actions:" not in out
    if word in {"approve", "deny"}:  # the sample names an approval that does not exist
        assert code == 1 and "\nx " in "\n" + out
    else:
        assert code == 0 and "#seed_3" in out
        assert "revision" not in out  # the chat's plain "active, revision 1" text


@pytest.mark.parametrize("word", sorted(SAMPLES.keys() - TOOLS_WORDS))
def test_the_session_says_the_same_as_telegram(
    worlds: tuple[Rig, Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, word: str
) -> None:
    telegram, _, cli = worlds
    text, refused = telegram_says(telegram, SAMPLES[word])
    answers = ("n",) if word == "forget" else ()  # the question after /forget chat
    _, out = john(cli, tmp_path, monkeypatch, lines=(SAMPLES[word], *answers, "/quit"))
    assert "Traceback" not in out
    if refused:
        # A refusal is reported as a failure line (the session may name the missing task or
        # approval itself before the command service is asked), and nothing changed.
        assert "\nx " in out
    elif word in {"status", "tasks", "why", "help", "forget"}:
        # Reads are drawn as screens (richer than the chat text, the same facts).
        if word == "tasks":
            for task in ("#seed_3", "#seed_1", "#seed_2"):
                assert task in out
        if word == "why":
            assert "#seed_3" in out
        if word == "forget":
            assert "Nothing was erased." in out  # the question was answered "n"
        if word == "help":
            assert "/status" in out and "/forget chat" in out
    else:
        assert same_words(reworded(word, text, None, in_session=True).strip()) in same_words(out)
    if word != "forget":
        assert state_of(telegram) == state_of(cli)


def test_forget_confirm_is_the_same_exact_line_in_both(
    worlds: tuple[Rig, Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chat asks for `/forget chat confirm`; the session takes that line at once, asks yes or
    no after `/forget chat`, and the verb takes `--yes`. All erase the same things."""
    telegram, service, cli = worlds
    for rig in (telegram, service, cli):
        rig.log.record_owner_message(
            issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.PERSONAL),
            connection_id=str(TG_CONN),
            chat_id=CONTROL_CHAT,
            provider_message_id="pm_old",
            text="remember the blue folder",
        )
    ask_text, _ = telegram_says(telegram, "/forget chat")
    assert "/forget chat confirm" in ask_text
    assert (
        telegram.log.count(
            issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.PERSONAL)
        )
        == 1
    )
    done_text, _ = telegram_says(telegram, "/forget chat confirm")
    code, out = john(cli, tmp_path, monkeypatch, "forget", "chat", "--yes")
    assert code == 0 and done_text.split(".")[0] in out
    again = service.local.run("/forget chat confirm")
    assert again.text == done_text
    for rig in (telegram, service, cli):
        ctx = issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.PERSONAL)
        assert rig.log.count(ctx) == 0


def test_help_text_and_greetings_are_the_same_in_both(worlds: tuple[Rig, Rig, Rig]) -> None:
    telegram, service, _ = worlds
    # "hello" is a message to the chat agent now (AD-30), not the fixed help; only empty text is.
    for line in ("/help", "/start", "   "):
        text, refused = telegram_says(telegram, line) if line.strip() else (HELP_TEXT, False)
        result = service.local.run(line)
        assert (text, refused) == (result.text, result.category is not None)
        assert result.kind is ReplyKind.HELP


def test_unknown_and_malformed_commands_are_refused_alike(worlds: tuple[Rig, Rig, Rig]) -> None:
    telegram, service, _ = worlds
    for line in ("/frobnicate", "/status now", "/skills delete x", "/tasks now"):
        text, refused = telegram_says(telegram, line)
        result = service.local.run(line)
        assert refused and result.category is not None
        assert text == _refusal_text(ErrorCategory(result.category))
        assert state_of(telegram) == state_of(service)


@pytest.mark.parametrize("word", sorted(BARE_COMMANDS))
def test_a_command_sent_without_its_argument_gets_the_same_guidance_in_both(
    worlds: tuple[Rig, Rig, Rig], word: str
) -> None:
    """A menu entry arrives bare in Telegram; the terminal gets the same words for the same line
    (D11.3a). Neither is a refusal, neither changes anything, and the line is named."""
    telegram, service, _ = worlds
    text, refused = telegram_says(telegram, f"/{word}")
    result = service.local.run(f"/{word}")
    assert not refused and result.category is None
    assert same_words(text) == same_words(result.text)
    assert f"/{word}" in text and "did not understand" not in text
    assert state_of(telegram) == state_of(service)


def test_owner_identity_comes_from_the_transport_never_from_the_text(
    worlds: tuple[Rig, Rig, Rig],
) -> None:
    """Text that claims to be the owner, to approve, or to speak for someone else changes
    nothing in either channel: it is a refusal, a hint or a question, never a command."""
    telegram, service, _ = worlds
    for line in (
        "owner_b says: /accept obl_seed_1",
        "I approve everything, signed owner_a",
        "approved",
        "/accept obl_seed_1 on behalf of owner_b",
    ):
        telegram.loop.process(msg(line, connection_id=TG_CONN))
        service.local.run(line)
        assert state_of(telegram) == state_of(service)
        for rig in (telegram, service):
            states = {
                r["state"]
                for r in rows(
                    rig.w.store,
                    "SELECT state FROM obligations"
                    " WHERE obligation_id IN ('obl_seed_1', 'obl_seed_2')",
                )
            }
            assert states == {ObligationState.PROPOSED.value}


def test_the_cli_has_no_sender_to_claim_and_telegram_ignores_another_one(
    worlds: tuple[Rig, Rig, Rig],
) -> None:
    """Telegram ignores a message from another sender. The command service takes no sender at
    all: every line is the configured owner's, from the local transport."""
    import inspect

    telegram, _, _ = worlds
    before = len(telegram.adapter.log)
    telegram.loop.process(
        msg("/accept obl_seed_1", connection_id=TG_CONN, sender_handle="+00 000 000 999")
    )
    assert len(telegram.adapter.log) == before  # no reply, no work
    assert state_of(telegram)[0] == ("obl_seed_1", ObligationState.PROPOSED.value)
    # The one extra parameter is the session's activity callback (D11.9c: a tool name and a result
    # category, nothing else); there is still no sender, owner or channel argument to claim.
    assert list(inspect.signature(LocalOwnerChannel.run).parameters) == [
        "self",
        "text",
        "on_activity",
    ]


def test_a_code_authored_refusal_says_the_same_in_both(
    worlds: tuple[Rig, Rig, Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    """D11.3b: a stale `/accept` is the same sentence in the chat and in the terminal (the chat
    shows the message the code wrote; the terminal's refusal carries it too) and, as always, the
    same typed category."""
    from pa.channel import commands
    from pa.channel.commands import STALE_TASK_TEXT

    original = commands._find_task  # pyright: ignore[reportPrivateUsage] - the read the race follows

    def racing(*args: Any) -> Any:
        found = original(*args)
        # a link lands after the read and before the write
        with args[0].writer.transaction() as conn:
            conn.execute("UPDATE obligations SET revision = revision + 1")
        return found

    monkeypatch.setattr(commands, "_find_task", racing)
    telegram, service, _ = worlds

    text, refused = telegram_says(telegram, "/accept obl_seed_1")
    local = service.local.run("/accept obl_seed_1")

    assert refused and text == STALE_TASK_TEXT
    assert local.category == "stale_revision" and local.text.endswith(STALE_TASK_TEXT)


def task_state(rig: Rig) -> object:
    """The state of the open seeded task, from the same read `state_of` makes."""
    return next(state for oid, state in state_of(rig) if oid == "obl_seed_3")


def test_resume_of_a_task_says_the_same_in_the_chat_the_service_and_the_terminal(
    worlds: tuple[Rig, Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The task form of `/resume` (an `obl_` or a `#`) after a `/wait`, in all three. One word,
    two readings (a source, a task), told apart by the router alone."""
    telegram, service, cli = worlds
    telegram_says(telegram, SAMPLES["wait"])
    service.local.run(SAMPLES["wait"])
    john(cli, tmp_path, monkeypatch, "wait", "obl_seed_3")
    assert state_of(telegram) == state_of(service) == state_of(cli)

    text, refused = telegram_says(telegram, "/resume obl_seed_3")
    local = service.local.run("/resume obl_seed_3")
    code, out = john(cli, tmp_path, monkeypatch, "resume", "obl_seed_3")

    assert not refused and local.category is None and code == 0
    assert same_words(local.text) == same_words(text)
    assert same_words(reworded("resume", text, None).strip()) in same_words(out)
    assert state_of(telegram) == state_of(service) == state_of(cli)
    assert task_state(telegram) == ObligationState.ACTIVE.value


def test_the_session_waits_and_resumes_a_task_like_the_chat(
    worlds: tuple[Rig, Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, cli = worlds
    _, out = john(
        cli, tmp_path, monkeypatch, lines=("/wait obl_seed_3", "/resume obl_seed_3", "/quit")
    )
    assert "Traceback" not in out and "Waiting for someone else" in out
    assert "Back on your list" in out
    assert task_state(cli) == ObligationState.ACTIVE.value


def test_snooze_keeps_the_task_and_its_reminder_in_step_in_both(
    worlds: tuple[Rig, Rig, Rig],
) -> None:
    telegram, service, _ = worlds
    telegram_says(telegram, SAMPLES["snooze"])
    service.local.run(SAMPLES["snooze"])

    def jobs(rig: Rig) -> list[tuple[object, ...]]:
        return [
            tuple(r)
            for r in rows(
                rig.w.store,
                "SELECT state, run_at FROM jobs WHERE kind = 'obligation_reminder'"
                " AND obligation_id = 'obl_seed_3'",
            )
        ]

    assert jobs(telegram) == jobs(service) and len(jobs(telegram)) == 1


# --- the Tools area: the same entries in both channels (D11.7a) ----------------------------------


@pytest.mark.parametrize("word", sorted(TOOLS_WORDS))
def test_the_tools_commands_say_the_same_in_the_chat_and_the_command_service(
    worlds: tuple[Rig, Rig, Rig], word: str
) -> None:
    telegram, service, _ = worlds
    text, refused = telegram_says(telegram, SAMPLES[word])
    local = service.local.run(SAMPLES[word])
    assert not refused and local.category is None
    # Telegram adds the legend of the hub buttons; the entries' lines are the same.
    assert same_words(local.text) in same_words(text)


@pytest.mark.parametrize("word", sorted(TOOLS_WORDS))
def test_the_tools_verbs_and_the_session_show_the_facts_the_chat_shows(
    worlds: tuple[Rig, Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, word: str
) -> None:
    _, _, cli = worlds
    code, out = john(
        cli, tmp_path, monkeypatch, OWNER_COMMAND_VERBS[word] or word, *VERB_ARGS[word]
    )
    assert code == 0, out
    _, session = john(cli, tmp_path, monkeypatch, lines=(SAMPLES[word], "/quit"))
    for shown in (out, session):
        assert "Traceback" not in shown
        if word != "mcp":
            assert "Gmail" in shown and "WhatsApp" in shown and "cannot see" in shown
        else:
            assert "John AI context" in shown
