"""D3.21 / AD-31: `john sources`, the owner's view of the WhatsApp chats John AI reads.

It lists every chat the bridge saw (a hashed reference, never a name or a number), excludes one
("never read") or reads it again. An exclusion is stored, blanks the text already logged for the
chat, and with `--forget` also erases what was read from it. Synthetic data only.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import timedelta
from typing import Any

import pytest

from pa.app import build_parser
from pa.cli.parser import john_help
from pa.connectors.neonize_bridge import (
    BridgeLog,
    BridgeMode,
    LogKind,
    LogRow,
    Origin,
    log_path,
    short_ref,
    whatsapp_dir,
)
from pa.connectors.whatsapp import ChatExclusions, ChatNames
from pa.core.canonical import content_hash
from pa.core.clock import SystemClock
from pa.core.ids import ConnectionId, EventId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    RetentionState,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import PaError
from pa.db.store import open_store
from pa.ops.config import Settings
from pa.ops.sources import ChatRow
from pa.web.cli import CHATS_EXPLAINED, run_sources_command
from tests.integration.test_onboarding import (
    FAMILY_CHAT,
    OWNER,
    START,
    WORK_CHAT,
    Rig,
    rig,  # noqa: F401 - a fixture, used by name
    set_up,
)

WORDS = "ab3-words-only-in-the-log"


def seed(settings: Settings, *, text: bool = True) -> None:
    log = BridgeLog(log_path(settings.data_dir), mode=BridgeMode.TEXT if text else BridgeMode.PROBE)
    try:
        for chat, group in ((FAMILY_CHAT, False), (WORK_CHAT, True)):
            log.append(
                LogRow(
                    LogKind.MESSAGE,
                    Origin.LIVE,
                    START,
                    chat_ref=chat,
                    sender_ref="snd_x",
                    message_ref=f"msg_{chat[-6:]}",
                    is_group=group,
                    sent_at=START,
                    has_text=True,
                    text=WORDS,
                )
            )
    finally:
        log.close()


def run(settings: Settings, *argv: str) -> tuple[int, list[str]]:
    lines: list[str] = []
    args = build_parser().parse_args(["sources", *argv])
    return run_sources_command(args, settings, lines.append), lines


def test_the_list_explains_what_is_read_and_shows_references_only(rig: Rig) -> None:  # noqa: F811
    seed(rig.settings)

    code, lines = run(rig.settings)

    assert code == 0 and lines[0] == CHATS_EXPLAINED
    text = "\n".join(lines)
    assert short_ref(FAMILY_CHAT) in text and short_ref(WORK_CHAT) in text and "group" in text
    assert FAMILY_CHAT not in text and "excluded" not in text


def test_exclude_is_stored_blanks_the_logged_text_and_include_undoes_it(rig: Rig) -> None:  # noqa: F811
    seed(rig.settings)
    exclusions = ChatExclusions(whatsapp_dir(rig.settings.data_dir))

    code, lines = run(rig.settings, "exclude", short_ref(WORK_CHAT))

    assert code == 0 and "never read" in lines[0]
    assert exclusions.chats == {WORK_CHAT}
    log = BridgeLog(log_path(rig.settings.data_dir))
    try:
        events = {e.chat_id: e for e in log.read(None, 10).events}
    finally:
        log.close()
    assert events[WORK_CHAT].withheld and not events[FAMILY_CHAT].withheld  # the text was blanked
    _, listed = run(rig.settings)
    assert "excluded" in next(line for line in listed if short_ref(WORK_CHAT) in line)

    assert run(rig.settings, "include", short_ref(WORK_CHAT))[0] == 0
    assert exclusions.chats == frozenset()


def test_a_reference_that_names_no_chat_or_two_changes_nothing(rig: Rig) -> None:  # noqa: F811
    seed(rig.settings)

    code, lines = run(rig.settings, "exclude", "chat_000000000000")

    assert code == 1 and "exactly one chat" in lines[0]
    assert ChatExclusions(whatsapp_dir(rig.settings.data_dir)).chats == frozenset()


def test_without_a_bridge_log_it_says_to_pair(rig: Rig) -> None:  # noqa: F811
    code, lines = run(rig.settings)

    assert code == 1 and "john whatsapp pair" in lines[0]


def test_exclude_with_forget_erases_what_was_read_from_that_chat_only(rig: Rig) -> None:  # noqa: F811
    set_up(rig)
    seed(rig.settings)
    ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    with open_store(rig.db) as store:
        store.connections.register_connection(
            ctx,
            Connection(
                connection_id=ConnectionId("conn_wa_sources"),
                owner_id=OWNER,
                provider="whatsapp",
                provider_principal="snd_owner",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            START,
        )
        for n, chat in enumerate((WORK_CHAT, FAMILY_CHAT)):
            body = f"{WORDS} {n}"
            store.events.record_source_event(
                ctx,
                SourceEvent(
                    event_id=EventId(f"evt_sources_{n}"),
                    owner_id=OWNER,
                    connection_id=ConnectionId("conn_wa_sources"),
                    connection_generation=1,
                    provider_id=f"{chat}/m{n}",
                    revision=f"msg:{n}",
                    revision_authority=RevisionAuthority.PROVIDER_ORDERED,
                    event_kind=EventKind.MESSAGE,
                    provider_principal="snd_owner",
                    resource_id=chat,
                    anchor=TemporalAnchor(
                        precision=TemporalPrecision.INSTANT,
                        provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                        at=START,
                        zone="Europe/Brussels",
                    ),
                    observed_at=START + timedelta(minutes=n),
                    content_hash=content_hash(body),
                ),
                body,
            )

    code, lines = run(
        rig.settings, "exclude", short_ref(WORK_CHAT), "--forget", "--yes", "--db", str(rig.db)
    )

    assert code == 0 and "never read from now on" in lines[-2], lines
    assert any("Erased on" in line for line in lines), lines
    with open_store(rig.db) as store:
        work = store.events.get_event(ctx, EventId("evt_sources_0"))
        family = store.events.get_event(ctx, EventId("evt_sources_1"))
    assert work is not None and work.retention is RetentionState.ERASED
    assert family is not None and family.retention is RetentionState.RETAINED


def test_the_help_lists_sources_for_the_owner() -> None:
    assert "sources" in john_help() and "Which WhatsApp chats are read" in john_help()


def test_the_exclude_help_names_the_flag_that_erases_and_the_run_it_needs_stopped(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["sources", "--help"])
    shown = " ".join(capsys.readouterr().out.split())
    assert "--forget" in shown and "stop john run first" in shown
    assert "stays until you forget it" not in shown


@pytest.mark.parametrize("verb", ["exclude", "include"])
def test_exclude_and_include_need_a_chat(verb: str) -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["sources", verb])


def test_forget_holds_the_instance_lock_for_the_whole_erase(
    rig: Rig,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The check and the erase are one step: `john run` cannot start between them."""
    import pa.ops.forget_preview as fp_module
    from pa.ops.run_status import lock_is_held

    set_up(rig)
    seed(rig.settings)
    ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    with open_store(rig.db) as store:
        store.connections.register_connection(
            ctx,
            Connection(
                connection_id=ConnectionId("conn_wa_lock"),
                owner_id=OWNER,
                provider="whatsapp",
                provider_principal="snd_owner",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            START,
        )
    held: list[bool] = []

    real = fp_module.erase_chat

    def spy(*args: Any, **kwargs: Any) -> int:
        held.append(lock_is_held(rig.db))
        return real(*args, **kwargs)

    monkeypatch.setattr(fp_module, "erase_chat", spy)

    code, lines = run(
        rig.settings, "exclude", short_ref(WORK_CHAT), "--forget", "--yes", "--db", str(rig.db)
    )

    assert code == 0, lines
    assert held == [True]
    assert not lock_is_held(rig.db)  # and it is released afterwards


# --- D3.x: names next to the references, local only ---------------------------------------------


def test_the_list_shows_names_and_a_placeholder_and_the_name_goes_with_a_forgotten_chat(
    rig: Rig,  # noqa: F811
) -> None:
    from pa.connectors.whatsapp import ChatNames

    set_up(rig)
    seed(rig.settings)
    folder = whatsapp_dir(rig.settings.data_dir)
    names = ChatNames(folder)
    now = SystemClock().now()
    names.record(WORK_CHAT, "Family group", now)
    names.flush(now, force=True)

    code, lines = run(rig.settings)

    assert code == 0
    work = next(line for line in lines if short_ref(WORK_CHAT) in line)
    family = next(line for line in lines if short_ref(FAMILY_CHAT) in line)
    assert "Family group" in work and "(no name yet)" in family

    # `--forget` erases what was read from the chat, and its name with it.
    code, lines = run(
        rig.settings, "exclude", short_ref(WORK_CHAT), "--forget", "--yes", "--db", str(rig.db)
    )
    assert code == 0, lines
    assert ChatNames(folder).names() == {}


# --- H5a part B3: `exclude --forget` previews, asks, then excludes and erases ---------------------

WA_CONN = ConnectionId("conn_wa_b3")


def seed_chats_in_database(rig: Rig) -> None:  # noqa: F811
    """Two retained messages, one per chat, under one WhatsApp connection."""
    ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    with open_store(rig.db) as store:
        store.connections.register_connection(
            ctx,
            Connection(
                connection_id=WA_CONN,
                owner_id=OWNER,
                provider="whatsapp",
                provider_principal="snd_owner",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            START,
        )
        for n, chat in enumerate((WORK_CHAT, FAMILY_CHAT)):
            body = f"{WORDS} {n}"
            store.events.record_source_event(
                ctx,
                SourceEvent(
                    event_id=EventId(f"evt_b3_{n}"),
                    owner_id=OWNER,
                    connection_id=WA_CONN,
                    connection_generation=1,
                    provider_id=f"{chat}/m{n}",
                    revision=f"msg:{n}",
                    revision_authority=RevisionAuthority.PROVIDER_ORDERED,
                    event_kind=EventKind.MESSAGE,
                    provider_principal="snd_owner",
                    resource_id=chat,
                    anchor=TemporalAnchor(
                        precision=TemporalPrecision.INSTANT,
                        provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                        at=START,
                        zone="Europe/Brussels",
                    ),
                    observed_at=START + timedelta(minutes=n),
                    content_hash=content_hash(body),
                ),
                body,
            )


def retention_of(rig: Rig, n: int) -> RetentionState:  # noqa: F811
    ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    with open_store(rig.db) as store:
        event = store.events.get_event(ctx, EventId(f"evt_b3_{n}"))
    assert event is not None
    return event.retention


def excluded_chats(rig: Rig) -> frozenset[str]:  # noqa: F811
    return ChatExclusions(whatsapp_dir(rig.settings.data_dir)).chats


def ask(
    rig: Rig,  # noqa: F811
    *argv: str,
    answers: list[str] | None = None,
    interactive: bool = True,
    on_read: Callable[[list[str]], None] | None = None,
) -> tuple[int, list[str]]:
    """Run `john sources <argv>` with scripted answers. Every printed line is kept in order and a
    prompt is recorded as `PROMPT: ...`, so a test sees what was on screen when it was asked."""
    lines: list[str] = []
    queue = list(answers or [])

    def read(prompt: str) -> str:
        lines.append(f"PROMPT: {prompt}")
        if on_read is not None:
            on_read(lines)
        return queue.pop(0) if queue else ""

    args = build_parser().parse_args(["sources", *argv, "--db", str(rig.db)])
    code = run_sources_command(args, rig.settings, lines.append, read=read, interactive=interactive)
    return code, lines


def names_of(rig: Rig) -> dict[str, str]:  # noqa: F811
    return dict(ChatNames(whatsapp_dir(rig.settings.data_dir)).names())


def logged_text(rig: Rig) -> list[str | None]:  # noqa: F811
    """The text column of the work chat's bridge-log rows, read straight from the file."""
    with closing(sqlite3.connect(log_path(rig.settings.data_dir))) as conn:
        found = conn.execute("SELECT text FROM bridge_log WHERE chat_ref = ?", (WORK_CHAT,))
        return [row[0] for row in found.fetchall()]


def name_the_work_chat(rig: Rig) -> None:  # noqa: F811
    names = ChatNames(whatsapp_dir(rig.settings.data_dir))
    now = SystemClock().now()
    names.record(WORK_CHAT, "Work group", now)
    names.flush(now, force=True)


def test_the_preview_is_on_screen_before_the_question_and_nothing_changed_yet(
    rig: Rig,  # noqa: F811
) -> None:
    set_up(rig)
    seed(rig.settings)
    seed_chats_in_database(rig)
    seen: list[tuple[int, RetentionState, frozenset[str], list[str | None]]] = []

    def at_prompt(lines: list[str]) -> None:
        seen.append((len(lines), retention_of(rig, 0), excluded_chats(rig), logged_text(rig)))

    code, lines = ask(
        rig, "exclude", short_ref(WORK_CHAT), "--forget", answers=["y"], on_read=at_prompt
    )

    assert code == 0, lines
    assert len(seen) == 1
    printed, retention, excluded, logged = seen[0]
    assert printed >= 2 and lines[printed - 1].startswith("PROMPT:"), lines
    assert "messages: 1" in "\n".join(lines[: printed - 1]), lines  # the preview came first
    assert retention is RetentionState.RETAINED
    assert excluded == frozenset()  # not excluded when the owner is asked
    assert WORDS in logged  # the bridge log still holds the text when the owner is asked
    # after the yes: excluded and erased, the other chat untouched
    assert retention_of(rig, 0) is RetentionState.ERASED
    assert retention_of(rig, 1) is RetentionState.RETAINED
    assert excluded_chats(rig) == {WORK_CHAT}
    assert WORDS not in logged_text(rig)


@pytest.mark.parametrize("answer", ["n", "", "no", "maybe"])
def test_no_changes_nothing_at_all(rig: Rig, answer: str) -> None:  # noqa: F811
    set_up(rig)
    seed(rig.settings)
    seed_chats_in_database(rig)
    name_the_work_chat(rig)

    code, lines = ask(rig, "exclude", short_ref(WORK_CHAT), "--forget", answers=[answer] * 4)

    assert code == 0 and lines[-1] == "Nothing was changed.", lines
    assert retention_of(rig, 0) is RetentionState.RETAINED
    assert excluded_chats(rig) == frozenset()
    assert WORDS in logged_text(rig)
    assert names_of(rig) == {WORK_CHAT: "Work group"}


def test_yes_excludes_erases_forgets_the_name_and_reports_what_was_read_back(
    rig: Rig,  # noqa: F811
) -> None:
    set_up(rig)
    seed(rig.settings)
    seed_chats_in_database(rig)
    name_the_work_chat(rig)

    code, lines = ask(rig, "exclude", short_ref(WORK_CHAT), "--forget", answers=["yes"])

    assert code == 0, lines
    assert "Checked afterwards: everything listed above is gone." in "\n".join(lines)
    assert names_of(rig) == {}


def test_the_yes_flag_skips_the_question(rig: Rig) -> None:  # noqa: F811
    set_up(rig)
    seed(rig.settings)
    seed_chats_in_database(rig)

    code, lines = ask(rig, "exclude", short_ref(WORK_CHAT), "--forget", "--yes")

    assert code == 0, lines
    assert not any(line.startswith("PROMPT:") for line in lines)
    assert retention_of(rig, 0) is RetentionState.ERASED


def test_no_terminal_and_no_yes_changes_nothing(rig: Rig) -> None:  # noqa: F811
    from pa.web.cli import NO_TERMINAL

    set_up(rig)
    seed(rig.settings)
    seed_chats_in_database(rig)
    name_the_work_chat(rig)

    code, lines = ask(rig, "exclude", short_ref(WORK_CHAT), "--forget", interactive=False)

    assert code == 1 and lines[-1] == NO_TERMINAL, lines
    assert retention_of(rig, 0) is RetentionState.RETAINED
    assert excluded_chats(rig) == frozenset()
    assert WORDS in logged_text(rig)
    assert names_of(rig) == {WORK_CHAT: "Work group"}


@pytest.mark.parametrize("reference", ["chat_000000000000", "  "])
def test_an_unknown_reference_is_refused_before_the_lock(
    rig: Rig,  # noqa: F811
    reference: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pa.web.cli as cli_module

    set_up(rig)
    seed(rig.settings)
    seed_chats_in_database(rig)
    taken: list[object] = []
    monkeypatch.setattr(cli_module, "instance_lock", lambda *a, **k: taken.append(a))

    code, lines = ask(rig, "exclude", reference, "--forget", "--yes")

    assert code == 1 and "exactly one chat" in lines[-1]
    assert taken == []
    assert retention_of(rig, 0) is RetentionState.RETAINED
    assert excluded_chats(rig) == frozenset()


def test_an_ambiguous_reference_is_refused_before_the_lock(
    rig: Rig,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pa.ops.sources as sources_module
    import pa.web.cli as cli_module

    set_up(rig)
    seed(rig.settings)
    seed_chats_in_database(rig)
    first, second = sources_module.chat_rows(rig.settings.data_dir)
    twin = ChatRow(second.ref, first.short, False, 0, False)  # two chats, one short reference
    monkeypatch.setattr(sources_module, "chat_rows", lambda *a, **k: (first, twin))
    taken: list[object] = []
    monkeypatch.setattr(cli_module, "instance_lock", lambda *a, **k: taken.append(a))

    code, lines = ask(rig, "exclude", first.short, "--forget", "--yes")

    assert code == 1 and "exactly one chat" in lines[-1] and taken == []
    assert retention_of(rig, 0) is RetentionState.RETAINED
    assert excluded_chats(rig) == frozenset()


def test_with_the_lock_held_it_says_so_shows_no_preview_and_changes_nothing(
    rig: Rig,  # noqa: F811
) -> None:
    from pa.ops.backup import instance_lock

    set_up(rig)
    seed(rig.settings)
    seed_chats_in_database(rig)
    name_the_work_chat(rig)

    with instance_lock(rig.db):  # what `john run` holds
        code, lines = ask(rig, "exclude", short_ref(WORK_CHAT), "--forget", "--yes")

    assert code == 1 and lines == ["john run is running; stop it first"], lines
    assert retention_of(rig, 0) is RetentionState.RETAINED
    assert excluded_chats(rig) == frozenset()
    assert WORDS in logged_text(rig)  # the bridge log text is not blanked either
    assert names_of(rig) == {WORK_CHAT: "Work group"}


def test_exclude_without_forget_keeps_todays_flow_and_never_asks(rig: Rig) -> None:  # noqa: F811
    seed(rig.settings)

    code, lines = ask(rig, "exclude", short_ref(WORK_CHAT), interactive=False)

    assert code == 0 and "what was already read stays" in lines[0], lines
    assert excluded_chats(rig) == {WORK_CHAT}


# --- review fixes: every failure after the yes is reported, the lines are true, the gaps closed ---


def register_second_connection(rig: Rig) -> ConnectionId:  # noqa: F811
    ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    second = ConnectionId("conn_wa_b3_second")
    with open_store(rig.db) as store:
        store.connections.register_connection(
            ctx,
            Connection(
                connection_id=second,
                owner_id=OWNER,
                provider="whatsapp",
                provider_principal="snd_owner_2",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            START,
        )
    return second


def test_a_failed_erasure_leaves_the_exclusion_and_the_name_and_the_rerun_finishes(
    rig: Rig,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pa.ops.forget_preview as fp_module
    from pa.core.results import ErrorCategory, PaError

    set_up(rig)
    seed(rig.settings)
    seed_chats_in_database(rig)
    name_the_work_chat(rig)
    real = fp_module.erase_chat

    def boom(*args: object, **kwargs: object) -> int:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "disk trouble")

    monkeypatch.setattr(fp_module, "erase_chat", boom)
    code, lines = ask(rig, "exclude", short_ref(WORK_CHAT), "--forget", "--yes")

    assert code == 1, lines
    assert lines[-1] == "Run the same command again to finish."
    assert retention_of(rig, 0) is RetentionState.RETAINED
    assert excluded_chats(rig) == {WORK_CHAT}  # the exclusion stands
    assert names_of(rig) == {WORK_CHAT: "Work group"}  # the name goes only after a full erasure

    monkeypatch.setattr(fp_module, "erase_chat", real)
    code, lines = ask(rig, "exclude", short_ref(WORK_CHAT), "--forget", "--yes")  # the rerun

    assert code == 0, lines
    assert retention_of(rig, 0) is RetentionState.ERASED
    assert names_of(rig) == {}


def test_a_database_error_while_blanking_the_log_is_reported_and_the_rerun_finishes(
    rig: Rig,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pa.connectors.neonize_bridge import BridgeLog as Log

    set_up(rig)
    seed(rig.settings)
    seed_chats_in_database(rig)
    name_the_work_chat(rig)
    real = Log.scrub_chat

    def boom(self: Log, chat_ref: str) -> int:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(Log, "scrub_chat", boom)
    code, lines = ask(rig, "exclude", short_ref(WORK_CHAT), "--forget", "--yes")

    assert code == 1, lines
    assert "Run the same command again to finish." in lines[-1]
    assert "never read from now on" not in "\n".join(lines)  # nothing is claimed that failed
    assert "locked" not in "\n".join(lines)  # the raw error text is not echoed
    assert excluded_chats(rig) == {WORK_CHAT}  # the list was written before the blanking failed
    assert retention_of(rig, 0) is RetentionState.RETAINED

    monkeypatch.setattr(Log, "scrub_chat", real)
    code, lines = ask(rig, "exclude", short_ref(WORK_CHAT), "--forget", "--yes")

    assert code == 0, lines
    assert retention_of(rig, 0) is RetentionState.ERASED
    assert WORDS not in logged_text(rig)
    assert names_of(rig) == {}


def test_a_failed_name_removal_never_hides_the_report_and_the_rerun_finishes(
    rig: Rig,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_up(rig)
    seed(rig.settings)
    seed_chats_in_database(rig)
    name_the_work_chat(rig)
    real = ChatNames.forget

    def boom(self: ChatNames, *args: object, **kwargs: object) -> None:
        raise OSError("names file is locked")

    monkeypatch.setattr(ChatNames, "forget", boom)
    code, lines = ask(rig, "exclude", short_ref(WORK_CHAT), "--forget", "--yes")

    text = "\n".join(lines)
    assert code == 1, lines
    assert "Erased on" in text  # the after-report of the erasure that did finish
    assert "The chat's saved name could not be removed." in text
    assert lines[-1] == "Run the same command again to finish."
    assert "locked" not in text
    assert "Also removed: the logged text of this chat." in text.split("Erased on")[1]
    assert "saved name" not in text.split("Erased on")[1].split("Also removed")[1].split("\n")[0]
    assert retention_of(rig, 0) is RetentionState.ERASED
    assert names_of(rig) == {WORK_CHAT: "Work group"}

    monkeypatch.setattr(ChatNames, "forget", real)
    code, lines = ask(rig, "exclude", short_ref(WORK_CHAT), "--forget", "--yes")

    assert code == 0, lines
    assert names_of(rig) == {}


def test_with_two_connections_a_failure_on_the_first_still_erases_the_second(
    rig: Rig,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pa.ops.forget_preview as fp_module
    from pa.core.results import ErrorCategory, PaError

    set_up(rig)
    seed(rig.settings)
    seed_chats_in_database(rig)
    name_the_work_chat(rig)
    second = register_second_connection(rig)
    real = fp_module.erase_chat
    calls: list[ConnectionId] = []

    def first_fails(store: Any, ctx: Any, connection_id: ConnectionId, resource: str) -> int:
        calls.append(connection_id)
        if len(calls) == 1:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "disk trouble")
        return real(store, ctx, connection_id, resource)

    monkeypatch.setattr(fp_module, "erase_chat", first_fails)
    code, lines = ask(rig, "exclude", short_ref(WORK_CHAT), "--forget", "--yes")

    assert code == 1, lines
    assert len(calls) == 2 and second in calls  # the second connection was still tried
    assert sum("This erases the messages" in line for line in lines) == 2  # one preview each
    assert lines[-1] == "Run the same command again to finish."
    assert names_of(rig) == {WORK_CHAT: "Work group"}  # not removed after a partial failure


def test_with_no_whatsapp_connection_it_says_so_asks_and_only_excludes(
    rig: Rig,  # noqa: F811
) -> None:
    set_up(rig)
    seed(rig.settings)
    name_the_work_chat(rig)

    code, lines = ask(rig, "exclude", short_ref(WORK_CHAT), "--forget", answers=["y"])

    assert code == 0, lines
    assert "No WhatsApp connection holds anything read from this chat." in lines[0]
    assert any(line.startswith("PROMPT:") for line in lines)
    assert excluded_chats(rig) == {WORK_CHAT}
    assert WORDS not in logged_text(rig)
    assert names_of(rig) == {}


def test_an_already_excluded_chat_is_still_previewed_erased_and_reported(
    rig: Rig,  # noqa: F811
) -> None:
    set_up(rig)
    seed(rig.settings)
    seed_chats_in_database(rig)
    code, _ = ask(rig, "exclude", short_ref(WORK_CHAT), interactive=False)
    assert code == 0 and excluded_chats(rig) == {WORK_CHAT}

    code, lines = ask(rig, "exclude", short_ref(WORK_CHAT), "--forget", "--yes")

    assert code == 0, lines
    assert "messages: 1" in lines[0]
    assert retention_of(rig, 0) is RetentionState.ERASED
    assert excluded_chats(rig) == {WORK_CHAT}


def worst_preview_of_source() -> Any:
    from datetime import UTC, datetime

    from pa.ops import forget_preview as fp

    return fp.ErasurePreview(
        kind=fp.ScopeKind.CHAT_OF_SOURCE,
        counts={fp.ErasureStore.MESSAGES: 1},
        kept={},
        not_reached=tuple(fp.NotReached),
        manifest=fp.ManifestState.NOW,
        computed_at=datetime.now(UTC),
    )


def test_the_not_reached_line_is_true_for_this_command_and_unchanged_by_default() -> None:
    from pa.ops import forget_preview as fp

    preview = worst_preview_of_source()
    plain = fp.render_preview(preview)
    both = frozenset({fp.NotReached.CHAT_NAMES, fp.NotReached.BRIDGE_LOG})
    stated = fp.render_preview(preview, also_removed=both)

    assert "saved chat names" in plain and "the bridge log" in plain
    assert "Also removed" not in plain
    assert "saved chat names" not in stated and "the bridge log" not in stated
    assert "Also removed: the chat's saved name; the logged text of this chat." in stated
    assert "backups made before now" in stated  # the rest of the line stays


def test_the_after_report_claims_only_what_the_command_removed() -> None:
    from datetime import UTC, datetime

    from pa.core.results import ErrorCategory
    from pa.ops import forget_preview as fp

    preview = worst_preview_of_source()
    back = fp.ReadBack({}, {}, 0, True)
    done = fp.ForgetOutcome(preview, back, None, datetime.now(UTC))
    log_only = frozenset({fp.NotReached.BRIDGE_LOG})
    both = frozenset({fp.NotReached.BRIDGE_LOG, fp.NotReached.CHAT_NAMES})

    assert "Also removed" not in fp.render_outcome(done)
    only_log = fp.render_outcome(done, also_removed=log_only)
    assert "Also removed: the logged text of this chat." in only_log
    assert "saved chat names" in only_log  # still not reached, so still said
    assert "saved chat names" not in fp.render_outcome(done, also_removed=both)
    unchecked = fp.ForgetOutcome(
        preview, None, ErrorCategory.SOURCE_UNAVAILABLE, preview.computed_at
    )
    assert "Also removed: the logged text of this chat." in fp.render_outcome(
        unchecked, also_removed=log_only
    )


def test_the_worst_case_report_fits_with_the_also_removed_line() -> None:
    from pa.ops import forget_preview as fp
    from pa.web.cli import AGAIN_EXCLUDE_FORGET, ALSO_REMOVED, CONFIRM_EXCLUDE_FORGET

    fp.check_report_strings(
        fp.ScopeKind.CHAT_OF_SOURCE, CONFIRM_EXCLUDE_FORGET, AGAIN_EXCLUDE_FORGET, ALSO_REMOVED
    )
    with pytest.raises(PaError):
        fp.check_report_strings(
            fp.ScopeKind.CHAT_OF_SOURCE, "x" * 1500, AGAIN_EXCLUDE_FORGET, ALSO_REMOVED
        )
