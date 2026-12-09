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
import uuid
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
from pa.cli.theme import ascii_safe
from pa.core.models import (
    Connection,
    ConnectionState,
    EntityKind,
    ObligationState,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.memory.conversation import ConversationLog
from pa.memory.feedback import FeedbackService
from pa.memory.identity import IdentityService
from pa.memory.owner_profile import OwnerProfile
from pa.ops.deletion_manifest import open_deletion_manifest
from pa.ops.onboarding import OWNER_ENTITY_NAME
from pa.web.search import WebSearchState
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
    "workflows": "/workflows",
    "memory": "/memory",
    "sites": "/sites",
    "tools": "/tools",
    "sources": "/sources",
    "mcp": "/mcp",
    "stop": "/stop",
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
    "workflows": [],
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
    words |= command_words(owner_router._WORKFLOWS)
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
    # One stored chat message, so `/forget chat` has something to preview and a question to ask.
    log.record_owner_message(
        ctx,
        connection_id=str(TG_CONN),
        chat_id=CONTROL_CHAT,
        provider_message_id="pm_old",
        text="remember the blue folder",
    )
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


def same_web_search(monkeypatch: pytest.MonkeyPatch) -> None:
    """The terminal reads the web search state from settings and the secret store; the Telegram
    rig is built without one. Both are told it is on, so `/skills` compares like with like."""
    monkeypatch.setattr("pa.cli.program.web_search_state", lambda *_: WebSearchState.ON)


def same_words(text: str) -> str:
    """The reply with the random part of each ID removed: two worlds built the same way differ
    only in the IDs that are drawn at random."""
    # Whitespace is collapsed: a terminal wraps a long line at its own width (Windows differs from
    # Linux), and a wrap changes line breaks, never words.
    # An ASCII terminal draws the chat's separators and checks in their ASCII forms
    # (`theme.ascii_safe`): the same words, other symbols.
    masked = re.sub(r"\b(obl|fact|act|evt|entity)_[0-9a-f]{32}\b", r"\1_ID", ascii_safe(text))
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
        for r in rows(
            rig.w.store,
            "SELECT connection_id, state FROM connections"
            " WHERE provider <> 'local_owner' ORDER BY 1",
        )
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
    same_web_search(monkeypatch)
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
    same_web_search(monkeypatch)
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
    ask_text, _ = telegram_says(telegram, "/forget chat")
    assert ask_text.endswith("/forget chat confirm to do it.")
    assert (
        telegram.log.count(
            issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.PERSONAL)
        )
        == 1
    )
    done_text, refused = telegram_says(telegram, "/forget chat confirm")
    assert not refused and done_text.startswith("Erased on")
    code, out = john(cli, tmp_path, monkeypatch, "forget", "chat", "--yes")
    assert code == 0
    for line in done_text.splitlines():  # the terminal shows every line of the after-report
        assert same_words(line) in same_words(out), line
    again = service.local.run("/forget chat confirm")
    assert again.text == done_text  # the same words as Telegram's, from the same state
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
        "message_id",  # H1c: the API's transport ID, for the replay store and the audit prefix
        "gate",
        "language",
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


# --- H5a part C: forget in three interfaces (AD-38 R4) --------------------------------------------


def owner_ctx() -> Any:
    return issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.PERSONAL)


def more_messages(rig: Rig, count: int) -> None:
    """Chat messages beyond the one `build` stores, so a half-way failure has something left."""
    for index in range(count):
        rig.log.record_owner_message(
            owner_ctx(),
            connection_id=str(TG_CONN),
            chat_id=CONTROL_CHAT,
            provider_message_id=f"pm_more_{index}",
            text=f"another synthetic note {index}",
        )


def fail_on_second_erasure(monkeypatch: pytest.MonkeyPatch) -> None:
    """The erasure of the second chat message raises: the batch is one transaction, so it rolls
    back and every message stays."""
    from pa.core.results import PaError
    from pa.memory import conversation

    original = conversation._erase_one  # pyright: ignore[reportPrivateUsage]
    seen: dict[int, int] = {}  # per database: each world fails on its own second erasure

    def flaky(conn: Any, ctx: Any, event_id: Any) -> Any:
        seen[id(conn)] = seen.get(id(conn), 0) + 1
        if seen[id(conn)] == 2:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "injected")
        return original(conn, ctx, event_id)

    monkeypatch.setattr(conversation, "_erase_one", flaky)


def test_forget_chat_preview_and_report_are_the_same_in_telegram_and_the_terminal(
    worlds: tuple[Rig, Rig, Rig],
) -> None:
    """Item 31: one product. The preview and the after-report are the same text from `InboundLoop`
    and from `LocalOwnerChannel`, they carry counts, and the ask changes nothing."""
    telegram, service, _ = worlds
    more_messages(telegram, 2)
    more_messages(service, 2)
    asked, refused = telegram_says(telegram, "/forget chat")
    local = service.local.run("/forget chat")
    assert not refused and local.category is None and not local.nothing_to_do
    assert local.text == asked
    assert asked.startswith("This erases everything I stored from our chat. It reaches:")
    assert "messages: 3" in asked and "Not reached:" in asked
    assert asked.endswith("Send /forget chat confirm to do it.")
    assert telegram.log.count(owner_ctx()) == service.log.count(owner_ctx()) == 3  # nothing erased
    done, refused = telegram_says(telegram, "/forget chat confirm")
    local_done = service.local.run("/forget chat confirm")
    assert not refused and local_done.category is None
    assert local_done.text == done and done.startswith("Erased on")
    assert "Checked afterwards: everything listed above is gone." in done
    assert telegram.log.count(owner_ctx()) == service.log.count(owner_ctx()) == 0


def test_an_empty_forget_says_there_is_nothing_to_erase_and_asks_nothing(
    worlds: tuple[Rig, Rig, Rig],
) -> None:
    from pa.channel.conversation_text import NO_CHAT_FORGET_TEXT

    telegram, service, _ = worlds
    for rig in (telegram, service):
        rig.local.run("/forget chat confirm")  # the message the world stored is erased
    asked, refused = telegram_says(telegram, "/forget chat")
    local = service.local.run("/forget chat")
    assert asked == local.text == NO_CHAT_FORGET_TEXT and not refused
    assert local.nothing_to_do  # the terminal asks no question
    again, _ = telegram_says(telegram, "/forget chat confirm")
    assert again.startswith("Nothing was stored that this reaches, so nothing changed.")
    assert service.local.run("/forget chat confirm").text == again


def test_a_forget_that_fails_half_way_reaches_the_owner_with_its_counts(
    worlds: tuple[Rig, Rig, Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 32 (F3): Telegram sends the after-report with its counts as a refusal, never the
    category's fixed sentence; the terminal's result carries that text and the category."""
    telegram, service, _ = worlds
    more_messages(telegram, 2)
    more_messages(service, 2)
    fail_on_second_erasure(monkeypatch)
    text, refused = telegram_says(telegram, "/forget chat confirm")
    local = service.local.run("/forget chat confirm")
    fixed = _refusal_text(ErrorCategory.SOURCE_UNAVAILABLE)
    assert refused and text != fixed
    assert text.startswith("Not finished (source_unavailable): 0 of 3 messages erased; 3 still")
    assert "Send /forget chat confirm again to finish." in text
    assert local.refused and local.category == ErrorCategory.SOURCE_UNAVAILABLE.value
    assert local.text == text and local.kind is ReplyKind.CONVERSATION
    assert telegram.log.count(owner_ctx()) == 3  # the batch rolled back: all three stay


def test_the_terminal_flow_shows_the_preview_asks_and_reports(
    worlds: tuple[Rig, Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 33: `/forget chat` in the session shows the preview lines, asks y/N, and on yes shows
    the after-report; only the confirm line is dropped from the preview."""
    telegram, _, cli = worlds
    asked, _ = telegram_says(telegram, "/forget chat")
    *counts, confirm = asked.splitlines()
    _, out = john(cli, tmp_path, monkeypatch, lines=("/forget chat", "y", "/quit"))
    assert "Traceback" not in out
    for line in counts:
        assert same_words(line) in same_words(out), line
    assert "Send /forget chat confirm" not in out and confirm not in out
    assert "Erase it?" in out
    assert out.index("Erase it?") < out.index("Erased on")
    assert "Checked afterwards: everything listed above is gone." in same_words(out).replace(
        "\n", " "
    )
    assert cli.log.count(owner_ctx()) == 0


def test_the_terminal_shows_a_half_way_failure_with_its_counts(
    worlds: tuple[Rig, Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, cli = worlds
    more_messages(cli, 2)
    fail_on_second_erasure(monkeypatch)
    _, out = john(cli, tmp_path, monkeypatch, lines=("/forget chat", "y", "/quit"))
    flat = same_words(out)
    assert "Not finished (source_unavailable): 0 of 3 messages erased; 3 still stored" in flat
    assert voice.error_copy("source_unavailable")[0] not in out  # not the fixed sentence
    assert "\nx " in out


def test_a_forwarded_or_quoted_forget_confirm_is_refused_and_erases_nothing(
    worlds: tuple[Rig, Rig, Rig],
) -> None:
    """Item 34 for the chat: the confirm is a command like every other."""
    telegram, _, _ = worlds
    refused_text = _refusal_text(ErrorCategory.PERMISSION_DENIED)
    for flags in ({"forwarded": True}, {"quoted_message_id": "pm_q"}, {"edited": True}):
        before = len(telegram.adapter.log)
        telegram.loop.process(msg("/forget chat confirm", connection_id=TG_CONN, **flags))
        assert len(telegram.adapter.log) == before + 1
        assert telegram.adapter.log[-1].text == refused_text
    assert telegram.log.count(owner_ctx()) == 1


def save_note(rig: Rig, text: str) -> Any:
    from pa.memory.notes import NoteKind, NoteSource, OwnerNotes

    return (
        OwnerNotes(rig.w.store, rig.w.clock)
        .save(
            owner_ctx(), kind=NoteKind.NOTE, text=text, source=NoteSource.OWNER_STATED, turn_id="t"
        )
        .note
    )


def note_texts(rig: Rig) -> list[str]:
    from pa.memory.notes import OwnerNotes

    return [n.text for n in OwnerNotes(rig.w.store, rig.w.clock).list(owner_ctx())]


def test_note_forget_is_the_same_two_steps_in_the_chat_and_the_terminal(
    worlds: tuple[Rig, Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 34: `/memory forget <id>` previews and changes nothing; the confirm forgets and
    reports; the terminal asks y/N between them and shows the same lines but the confirm line."""
    from pa.memory.note_refs import short_id

    telegram, service, cli = worlds
    for rig in (telegram, service):  # a personal-mode forget is recorded: the record is attached
        rig.w.store.deletion_manifest = open_deletion_manifest(
            rig.db.parent / "m.jsonl",
            rig.secrets,  # pyright: ignore[reportArgumentType]
        )
    notes = {id(rig): save_note(rig, "Likes synthetic tea") for rig in (telegram, service, cli)}
    ref = short_id(notes[id(telegram)].note_id)

    # The two worlds draw their own random IDs: compare the text with the ID masked.
    def masked(text: str, rig: Rig) -> str:
        return text.replace(short_id(notes[id(rig)].note_id), "ID")

    asked, refused = telegram_says(telegram, f"/memory forget {ref}")
    local = service.local.run(f"/memory forget {short_id(notes[id(service)].note_id)}")
    assert not refused and local.category is None and local.kind is ReplyKind.MEMORY
    assert masked(local.text, service) == masked(asked, telegram)
    assert asked.startswith("This forgets this note. It reaches:")
    assert "Likes synthetic tea" not in asked
    assert note_texts(telegram) == note_texts(service) == ["Likes synthetic tea"]  # nothing yet
    *lines, _confirm = asked.splitlines()
    cli_ref = short_id(notes[id(cli)].note_id)
    _, out = john(cli, tmp_path, monkeypatch, lines=(f"/memory forget {cli_ref}", "n", "/quit"))
    assert "Forget it?" in out and "Nothing was forgotten." in out
    assert note_texts(cli) == ["Likes synthetic tea"]
    for line in lines:
        if "deletion record" in line:
            continue  # the chat has the record attached, the terminal opens it at the confirm
        assert same_words(masked(line, telegram)) in same_words(masked(out, cli)), line
    assert "confirm to do it" not in out
    done, refused = telegram_says(telegram, f"/memory forget {ref} confirm")
    local_done = service.local.run(f"/memory forget {short_id(notes[id(service)].note_id)} confirm")
    assert not refused and done.startswith("Forgot 1 note on ")
    assert masked(local_done.text, service) == masked(done, telegram)
    assert note_texts(telegram) == note_texts(service) == []
    _, out = john(cli, tmp_path, monkeypatch, lines=(f"/memory forget {cli_ref}", "y", "/quit"))
    assert "Forgot 1 note on " in out and note_texts(cli) == []
    assert "Traceback" not in out


def test_the_memory_verb_previews_without_a_terminal_and_forgets_with_confirm_or_yes(
    worlds: tuple[Rig, Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`john memory forget <id>` shows the preview and a script that cannot answer changes nothing;
    `... confirm` and `--yes` are the explicit yes (the exact chat line and the flag)."""
    from pa.memory.note_refs import short_id

    _, _, cli = worlds
    first, second, third = (save_note(cli, f"Synthetic fact {n}") for n in ("one", "two", "three"))
    code, out = john(cli, tmp_path, monkeypatch, "memory", "forget", short_id(first.note_id))
    assert code == 1 and "This forgets this note" in out and "yes or no" in out
    assert len(note_texts(cli)) == 3
    code, out = john(cli, tmp_path, monkeypatch, "memory", "forget", "deadbeef")
    assert code == 1 and "no memory has that ID" in out and "Forget it?" not in out
    code, out = john(
        cli, tmp_path, monkeypatch, "memory", "forget", short_id(second.note_id), "confirm"
    )
    assert code == 0 and "Forgot 1 note" in out
    code, out = john(
        cli, tmp_path, monkeypatch, "memory", "forget", short_id(third.note_id), "--yes"
    )
    assert code == 0 and "Forgot 1 note" in out
    assert note_texts(cli) == ["Synthetic fact one"]


def test_confirm_and_yes_are_refused_for_every_memory_action_but_forget(
    worlds: tuple[Rig, Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review patch 1: they answer a forget's question; elsewhere they would be ignored."""
    from pa.memory.note_refs import short_id

    _, _, cli = worlds
    note = save_note(cli, "Synthetic fact")
    ref = short_id(note.note_id)
    for argv in (
        ("memory", "pin", ref, "confirm"),
        ("memory", "unpin", ref, "--yes"),
        ("memory", "show", ref, "confirm"),
        ("memory", "--yes"),
    ):
        code, out = john(cli, tmp_path, monkeypatch, *argv)
        assert code == 2 and "only go with" in out, (argv, out)
    assert note_texts(cli) == ["Synthetic fact"]


# --- H5b: the note and the owner's own messages it came from, in three interfaces (AD-38 R4) -----


def save_sourced(rig: Rig, text: str, message_id: str) -> tuple[Any, str]:
    """A note resting on a stored owner chat message of the paired chat, and its event ID."""
    from pa.memory.notes import NoteKind, NoteSource, OwnerNotes

    turn = rig.log.record_owner_message(
        owner_ctx(),
        connection_id=str(TG_CONN),
        chat_id=CONTROL_CHAT,
        provider_message_id=message_id,
        text="I take my tea without sugar",
    )
    note = (
        OwnerNotes(rig.w.store, rig.w.clock)
        .save(
            owner_ctx(),
            kind=NoteKind.NOTE,
            text=text,
            source=NoteSource.MODEL_FROM_MESSAGE,
            turn_id="t",
            derived_from=(f"event:{turn.event_id}",),
        )
        .note
    )
    return note, str(turn.event_id)


def retained(rig: Rig, event_id: str) -> bool:
    with rig.w.store.db.reader() as conn:
        found = conn.execute(
            "SELECT retention FROM source_events WHERE event_id = ?", (event_id,)
        ).fetchone()
    return bool(found[0] == "retained")


def test_the_messages_forget_is_the_same_in_the_chat_and_the_terminal(
    worlds: tuple[Rig, Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 27: both new commands give the same preview and report from `InboundLoop` and from
    `LocalOwnerChannel`; the terminal asks y/N between them and shows the offer line of the note
    preview; `n` changes nothing."""
    from pa.memory.note_refs import short_id

    telegram, service, cli = worlds
    for rig in (telegram, service):  # a personal-mode forget is recorded: the record is attached
        rig.w.store.deletion_manifest = open_deletion_manifest(
            rig.db.parent / "m.jsonl",
            rig.secrets,  # pyright: ignore[reportArgumentType]
        )
    made = {
        id(rig): save_sourced(rig, "Takes tea without sugar", "pm_tea")
        for rig in (telegram, service, cli)
    }

    def masked(text: str, rig: Rig) -> str:
        return text.replace(short_id(made[id(rig)][0].note_id), "ID")

    refs = {id(rig): short_id(made[id(rig)][0].note_id) for rig in (telegram, service, cli)}
    note_only, _ = telegram_says(telegram, f"/memory forget {refs[id(telegram)]}")
    assert "It came from 1 of your messages, which stay stored." in note_only
    assert note_only.splitlines()[-2].endswith(
        f"send /memory forget #{refs[id(telegram)]} messages."
    )
    asked, refused = telegram_says(telegram, f"/memory forget #{refs[id(telegram)]} messages")
    local = service.local.run(f"/memory forget #{refs[id(service)]} messages")
    assert not refused and local.category is None and local.kind is ReplyKind.MEMORY
    assert masked(local.text, service) == masked(asked, telegram)
    assert asked.startswith(
        "This forgets this note and erases the 1 message of yours it came from. It reaches:"
    )
    assert "tea" not in asked and "sugar" not in asked
    assert note_texts(telegram) == note_texts(service) == ["Takes tea without sugar"]
    *lines, _confirm = asked.splitlines()
    _, out = john(
        cli, tmp_path, monkeypatch, lines=(f"/memory forget {refs[id(cli)]}", "n", "/quit")
    )
    assert "It came from 1 of your messages, which stay stored." in out  # the offer is not dropped
    _, out = john(
        cli,
        tmp_path,
        monkeypatch,
        lines=(f"/memory forget #{refs[id(cli)]} messages", "n", "/quit"),
    )
    assert "Forget it and erase the messages?" in out and "Nothing was erased." in out
    assert note_texts(cli) == ["Takes tea without sugar"] and retained(cli, made[id(cli)][1])
    for line in lines:
        if "deletion record" in line:
            continue  # the chat has the record attached, the terminal opens it at the confirm
        assert same_words(masked(line, telegram)) in same_words(masked(out, cli)), line
    assert "confirm to do it" not in out
    done, refused = telegram_says(
        telegram, f"/memory forget #{refs[id(telegram)]} messages confirm"
    )
    local_done = service.local.run(f"/memory forget #{refs[id(service)]} messages confirm")
    assert not refused and done.startswith("Forgot 1 note and erased 1 message on ")
    assert masked(local_done.text, service) == masked(done, telegram)
    assert note_texts(telegram) == note_texts(service) == []
    assert not retained(telegram, made[id(telegram)][1])
    _, out = john(
        cli,
        tmp_path,
        monkeypatch,
        lines=(f"/memory forget #{refs[id(cli)]} messages", "y", "/quit"),
    )
    assert "Forgot 1 note and erased 1 message on " in out and note_texts(cli) == []
    assert not retained(cli, made[id(cli)][1]) and "Traceback" not in out


def test_the_messages_verb_previews_asks_and_takes_confirm_or_yes(
    worlds: tuple[Rig, Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`john memory forget <id> messages` shows the preview without its confirm line and, with no
    terminal and no `--yes`, changes nothing; `confirm` (after `messages`) and `--yes` are the
    yes."""
    from pa.memory.note_refs import short_id

    _, _, cli = worlds
    first, e1 = save_sourced(cli, "Synthetic fact one", "pm_one")
    second, e2 = save_sourced(cli, "Synthetic fact two", "pm_two")
    third, e3 = save_sourced(cli, "Synthetic fact three", "pm_three")
    ref = short_id(first.note_id)
    code, out = john(cli, tmp_path, monkeypatch, "memory", "forget", ref, "messages")
    assert code == 1 and "This forgets this note and erases" in out and "yes or no" in out
    assert "messages confirm to do it" not in out
    assert len(note_texts(cli)) == 3 and retained(cli, e1)
    code, out = john(
        cli,
        tmp_path,
        monkeypatch,
        "memory",
        "forget",
        short_id(second.note_id),
        "messages",
        "confirm",
    )
    assert code == 0 and "Forgot 1 note and erased 1 message" in out and not retained(cli, e2)
    code, out = john(
        cli, tmp_path, monkeypatch, "memory", "forget", short_id(third.note_id), "messages", "--yes"
    )
    assert code == 0 and "Forgot 1 note and erased 1 message" in out and not retained(cli, e3)
    assert note_texts(cli) == ["Synthetic fact one"] and retained(cli, e1)
    # `messages` alone is the scope, never the answer
    code, out = john(cli, tmp_path, monkeypatch, "memory", "forget", ref, "messages")
    assert code == 1 and retained(cli, e1)


def test_messages_and_misplaced_words_are_refused_for_every_other_action(
    worlds: tuple[Rig, Rig, Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`messages` belongs to `forget` only, and only before `confirm`: exit 2, nothing changes."""
    from pa.memory.note_refs import short_id

    _, _, cli = worlds
    note, event_id = save_sourced(cli, "Synthetic fact", "pm_one")
    ref = short_id(note.note_id)
    for argv in (
        ("memory", "pin", ref, "messages"),
        ("memory", "unpin", ref, "messages", "confirm"),
        ("memory", "show", ref, "messages"),
        ("memory", "forget", ref, "confirm", "confirm"),
    ):
        code, out = john(cli, tmp_path, monkeypatch, *argv)
        assert code == 2 and "only go with" in out, (argv, out)
    with pytest.raises(SystemExit) as usage:  # `confirm messages`: the parser does not take it
        john(cli, tmp_path, monkeypatch, "memory", "forget", ref, "confirm", "messages")
    assert usage.value.code == 2
    assert note_texts(cli) == ["Synthetic fact"] and retained(cli, event_id)


def test_a_messages_forget_that_fails_reaches_the_terminal_as_text_and_category(
    worlds: tuple[Rig, Rig, Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 9: the failure is the refusal's own text (the counts), with its typed category, in the
    terminal as in Telegram; not the category's fixed sentence."""
    from pa.memory.note_refs import short_id
    from pa.memory.notes import OwnerNotes

    telegram, service, _ = worlds
    for rig in (telegram, service):
        rig.w.store.deletion_manifest = open_deletion_manifest(
            rig.db.parent / "m.jsonl",
            rig.secrets,  # pyright: ignore[reportArgumentType]
        )
    notes = {id(rig): save_sourced(rig, "Takes tea", "pm_tea")[0] for rig in (telegram, service)}

    def broken(*_args: object, **_kwargs: object) -> None:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the record could not be written")

    monkeypatch.setattr(OwnerNotes, "forget", broken)
    ref = short_id(notes[id(telegram)].note_id)
    text, refused = telegram_says(telegram, f"/memory forget #{ref} messages confirm")
    local = service.local.run(
        f"/memory forget #{short_id(notes[id(service)].note_id)} messages confirm"
    )
    expected = "Not finished (source_unavailable): 1 note still stored; nothing else changed."
    assert refused and text.startswith(expected)
    assert local.category == "source_unavailable" and local.text.startswith(expected)
    assert same_words(local.text.replace(short_id(notes[id(service)].note_id), "ID")) == same_words(
        text.replace(ref, "ID")
    )


# --- H1c: the app is the third interface (AD-38 R4, N3) --------------------------------------

SAME, HELD, PROPOSE, APP_REFUSED = "same", "held", "propose", "app_refused"
SECRET = "secret"  # pragma: allowlist secret  # a class name, not a credential
# One entry per member of every action enum of the router's grammar, with the line that makes it
# and what an API session does with it. A new grammar entry fails
# `test_c1_every_grammar_entry_is_classified` until it is added here.
CLASSIFIED: dict[str, tuple[str, str]] = {
    "command:status": ("/status", SAME),
    "command:tasks": ("/tasks", SAME),
    "command:why": ("/why obl_seed_3", SAME),
    "command:correct": ("/correct my dentist moved", SAME),
    "command:pause": ("/pause conn_family_chat", SAME),
    "command:resume": ("/resume conn_family_chat", SAME),
    "command:deny": ("/deny act_missing", SAME),
    "command:approve": (f"/approve act_x sha256:{'0' * 64} nonce_does_not_exist", APP_REFUSED),
    "decision:accept": ("/accept obl_seed_1", SAME),
    "decision:dismiss": ("/dismiss obl_seed_2", SAME),
    "decision:done": ("/done obl_seed_3", SAME),
    "decision:snooze": ("/snooze obl_seed_3 2026-11-03 09:00", SAME),
    "decision:due": ("/due obl_seed_3 2026-12-20", SAME),
    "decision:rename": ("/rename obl_seed_3 A new title", SAME),
    "decision:remind": ("/remind obl_seed_3 2026-11-03 09:00", SAME),
    "decision:wait": ("/wait obl_seed_3", SAME),
    "decision:resume": ("/resume #abcdef", SAME),
    "decision:step": ("/step obl_seed_3 add Call the agent", SAME),
    "decision:plan": ("/plan obl_seed_3", SAME),
    "help:help": ("/help", SAME),
    "conversation:new": ("/new", SAME),
    "conversation:forget_ask": ("/forget chat", SAME),
    "conversation:forget_confirm": ("/forget chat confirm", HELD),
    "conversation:stop": ("/stop", SAME),
    "skills:list": ("/skills", SAME),
    "skills:detail": ("/skills tea-notes", SAME),
    "skills:disable": ("/skills disable tea-notes", SAME),
    "skills:enable": ("/skills enable tea-notes", HELD),
    "skills:learning": ("/skills learning on", HELD),
    "memory:show": ("/memory", SAME),
    "memory:forget": ("/memory forget abcdef", SAME),
    "memory:forget_confirm": ("/memory forget abcdef confirm", HELD),
    "memory:forget_sources": ("/memory forget abcdef messages", SAME),
    "memory:forget_sources_confirm": ("/memory forget abcdef messages confirm", HELD),
    "memory:pin": ("/memory pin abcdef", SAME),
    "memory:unpin": ("/memory unpin abcdef", SAME),
    "tools:hub": ("/tools", SAME),
    "tools:sources": ("/sources", SAME),
    "tools:source": ("/sources gmail", SAME),
    "tools:test": ("/sources test gmail", SAME),
    "tools:disconnect": ("/sources disconnect gmail", PROPOSE),
    "tools:connect": ("/sources connect gmail", SAME),
    "tools:confirm": ("/sources confirm ABCD-EFGH", SECRET),
    "tools:senders": ("/sources senders", SAME),
    "tools:exclude_sender": ("/sources exclude-sender a@b.example", SAME),
    "tools:include_sender": ("/sources include-sender a@b.example", HELD),
    "tools:mcp": ("/mcp", SAME),
    "tools:mcp_server": ("/mcp server", SAME),
    "tools:mcp_disable": ("/mcp disable server tool", SAME),
    "tools:mcp_off": ("/mcp off server", SAME),
    "tools:mcp_local": ("/mcp add", SAME),
    "sites:list": ("/sites", SAME),
    "sites:add": ("/sites add https://docs.example.org/docs", PROPOSE),
    "sites:remove": ("/sites remove docs.example.org", PROPOSE),
    "sites:confirm": ("/sites confirm ABCD-EFGH", SECRET),
    "sites:refresh": ("/sites refresh", HELD),
    # AD-35: every verb runs in the app; a name that is not the owner's refuses alike everywhere.
    "workflows:list": ("/workflows", SAME),
    "workflows:all": ("/workflows all", SAME),
    "workflows:detail": ("/workflows no-such-flow", SAME),
    "workflows:off": ("/workflows off no-such-flow", SAME),
    "workflows:on": ("/workflows on no-such-flow", SAME),
    "workflows:delete": ("/workflows delete no-such-flow", SAME),
    "workflows:pin": ("/workflows pin no-such-flow", SAME),
    "workflows:unpin": ("/workflows unpin no-such-flow", SAME),
}
# Entries whose reply is a designed screen, a connection fact or a stored-state echo that the
# earlier tests above already compare on facts; the word-for-word check below skips them.
FACT_COMPARED = frozenset(
    {
        "command:correct",
        "command:pause",
        "command:resume",
        "decision:resume",
        *(k for k in CLASSIFIED if k.startswith("tools:")),
    }
)


def grammar_entries() -> set[str]:
    from pa.core.models import OwnerCommandKind

    found = {f"command:{k.value}" for k in OwnerCommandKind}
    found |= {f"decision:{k.value}" for k in owner_router.ObligationDecisionKind}
    found |= {"help:help"}
    for prefix, enum in (
        ("conversation", owner_router.ConversationAction),
        ("skills", owner_router.SkillsAction),
        ("memory", owner_router.MemoryAction),
        ("tools", owner_router.ToolsAction),
        ("sites", owner_router.SitesAction),
        ("workflows", owner_router.WorkflowsAction),
    ):
        found |= {f"{prefix}:{member.value}" for member in enum}
    return found


def parse_line(rig: Rig, text: str) -> Any:
    config = OwnerChannelConfig(
        owner_id=OWNER,
        owner_handle=OWNER_HANDLE,
        control_chat_id=CONTROL_CHAT,
        control_connection_id=TG_CONN,
    )
    message = msg(text, connection_id=TG_CONN)
    return OwnerRouter(config, owner_router.InMemorySeenMessages(), rig.w.clock).route(message)


def test_c1_every_grammar_entry_is_classified(worlds: tuple[Rig, Rig, Rig]) -> None:
    from pa.channel.held_commands import Behaviour, behaviour

    assert set(CLASSIFIED) == grammar_entries()  # a new command fails until it is classified
    expected = {
        SAME: Behaviour.RUN,
        HELD: Behaviour.HOLD,
        PROPOSE: Behaviour.PROPOSE,
        APP_REFUSED: Behaviour.RUN,  # the route refuses an app `/approve`; a terminal runs it
        SECRET: Behaviour.REFUSE,
    }
    for entry, (line, kind) in CLASSIFIED.items():
        decision = behaviour(parse_line(worlds[0], line))
        assert decision.behaviour is expected[kind], (entry, line)


def runner_over(rig: Rig) -> Any:
    from pa.channel.api_commands import CommandRunner
    from pa.channel.held_changes import ConfirmationDesk
    from pa.channel.skill_confirm import SkillUndos

    desk = ConfirmationDesk(
        rig.w.store,
        rig.w.clock,
        OWNER,
        skill_undos=SkillUndos(rig.w.clock),
        sites=rig.local.sites,
        tools=rig.local.tools,
    )
    return CommandRunner(
        rig.w.store,
        OWNER,
        rig.w.clock,
        RuntimeMode.PERSONAL,
        desk=desk,
        conversation=rig.local._conversation,  # pyright: ignore[reportPrivateUsage]
        connection=lambda: None,
        owner_entity=lambda: None,
    )


@pytest.mark.parametrize(
    "entry",
    sorted(k for k, (_, kind) in CLASSIFIED.items() if kind == SAME and k not in FACT_COMPARED),
)
def test_c1_a_same_entry_says_the_same_words_and_category_in_telegram_and_the_runner(
    worlds: tuple[Rig, Rig, Rig], entry: str
) -> None:
    from pa.core.models import OwnerInterface

    telegram, service, _ = worlds
    line = CLASSIFIED[entry][0]
    text, refused = telegram_says(telegram, line)
    outcome = runner_over(service).run(
        line,
        interface=OwnerInterface.APP,
        origin="loopback",
        message_id="app:parity",
        language=None,
        minimal=False,
    )
    assert (outcome.category is not None) is refused
    assert same_words(outcome.reply or "") == same_words(text)
    assert state_of(telegram) == state_of(service)


def test_c2_every_line_that_issues_a_book_code_in_telegram_is_proposed_or_held_in_the_api(
    worlds: tuple[Rig, Rig, Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.channel.held_commands import Behaviour, behaviour
    from pa.web.confirm import ConfirmationBook

    telegram = worlds[0]
    issued: list[int] = []
    original = ConfirmationBook.issue

    def spy(self: Any, *args: Any, **kwargs: Any) -> Any:
        issued.append(1)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(ConfirmationBook, "issue", spy)
    found: list[str] = []
    for entry, (line, _) in CLASSIFIED.items():
        before = len(issued)
        telegram.loop.process(msg(line, connection_id=TG_CONN))
        if len(issued) > before:
            found.append(entry)
            assert behaviour(parse_line(telegram, line)).behaviour in (
                Behaviour.PROPOSE,
                Behaviour.HOLD,
            ), entry
    assert "sites:add" in found  # the disconnect needs a connected account: C5 covers it


def test_c8_telegram_forwarded_and_quoted_lines_stay_permission_denied(
    worlds: tuple[Rig, Rig, Rig],
) -> None:
    telegram = worlds[0]
    for flags in ({"forwarded": True}, {"quoted_message_id": "pm_q"}):
        telegram.loop.process(msg("/done obl_seed_3", connection_id=TG_CONN, **flags))
        assert telegram.adapter.log[-1].text == _refusal_text(ErrorCategory.PERMISSION_DENIED)


def test_h3_stop_says_the_same_words_in_telegram_the_runner_and_the_terminal(
    worlds: tuple[Rig, Rig, Rig],
) -> None:
    """Acceptance 5: with a turn running (the supervisor's callback says so) Telegram's loop and the
    runner both answer the stopping line; with none, all three say nothing is running."""
    from pa.channel.conversation_text import NOTHING_RUNNING_TEXT, STOPPING_TEXT
    from pa.core.models import OwnerInterface

    telegram, service, cli = worlds
    runner = runner_over(service)

    def run_stop() -> str:
        return runner.run(
            "/stop",
            interface=OwnerInterface.APP,
            origin="loopback",
            message_id=f"app:{uuid.uuid4()}",
            language=None,
            minimal=False,
        ).reply

    assert telegram_says(telegram, "/stop")[0] == NOTHING_RUNNING_TEXT
    assert run_stop() == NOTHING_RUNNING_TEXT
    assert cli.local.run("/stop").text == NOTHING_RUNNING_TEXT  # no supervisor: Ctrl+C is the stop

    asked: list[str] = []

    def running_turn() -> bool:
        asked.append("stop")
        return True

    telegram.loop.set_stop(running_turn)
    runner._conversation.stop = running_turn  # the supervisor binds the same callable to both
    assert telegram_says(telegram, "/stop")[0] == STOPPING_TEXT
    assert run_stop() == STOPPING_TEXT
    assert asked == ["stop", "stop"]


def test_the_two_tables_of_scripted_owner_verbs_name_the_same_verbs() -> None:
    # `pa.app` routes these seven verbs to the plain-text `OwnerCli` when `--db` or `--owner` is
    # given and to the screens otherwise; the two literal tables must not drift apart.
    from pa.channel.cli import CLI_VERBS
    from pa.cli.program import SCREEN_OWNER_VERBS

    assert set(CLI_VERBS) == SCREEN_OWNER_VERBS and len(CLI_VERBS) == len(SCREEN_OWNER_VERBS)
