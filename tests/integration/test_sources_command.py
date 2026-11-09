"""D3.21 / AD-31: `john sources`, the owner's view of the WhatsApp chats John AI reads.

It lists every chat the bridge saw (a hashed reference, never a name or a number), excludes one
("never read") or reads it again. An exclusion is stored, blanks the text already logged for the
chat, and with `--forget` also erases what was read from it. Synthetic data only.
"""

from __future__ import annotations

from datetime import timedelta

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
from pa.connectors.whatsapp import ChatExclusions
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
from pa.db.store import open_store
from pa.ops.config import Settings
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
        rig.settings, "exclude", short_ref(WORK_CHAT), "--forget", "--db", str(rig.db)
    )

    assert code == 0 and "1 messages erased" in lines[0], lines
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
    import pa.web.cli as cli_module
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

    def spy(*args: object, **kwargs: object) -> int:
        held.append(lock_is_held(rig.db))
        return 0

    monkeypatch.setattr(cli_module, "erase_chat", spy)

    code, lines = run(
        rig.settings, "exclude", short_ref(WORK_CHAT), "--forget", "--db", str(rig.db)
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
        rig.settings, "exclude", short_ref(WORK_CHAT), "--forget", "--db", str(rig.db)
    )
    assert code == 0, lines
    assert ChatNames(folder).names() == {}
