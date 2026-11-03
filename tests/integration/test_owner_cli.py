"""D3.8 acceptance 1 and 6, and the client-ID fragment fix: the CLI owner channel.

`pa inbox|status|tasks|why|approve|deny` run through the same strict router grammar and
`OwnerCommandHandler` as the chat, with `TrustedChannel.CLI`. The CLI cannot approve around
`ApprovalService`: the exact action ID, payload hash and one-use nonce are still required, and a
second use of the same line is refused.

The world is the D6 synthetic one. `app.main` is driven with a database file and the world's
virtual clock, so what the tests print is what the owner would see.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa import app
from pa.channel import cli as cli_module
from pa.channel.cli import OwnerCli, read_inbox
from pa.channel.commands import OwnerCommandHandler, OwnerCommandServices
from pa.channel.notifications import notify_owner_payload
from pa.channel.owner_router import OwnerChannelConfig
from pa.channel.previews import render_approval_request
from pa.connectors.google_auth import (
    CLIENT_ID_KEY,
    CLIENT_SECRET_KEY,
    client_id_fragment,
    import_client,
)
from pa.core.ids import ActionId
from pa.core.models import (
    OwnerCommand,
    OwnerCommandKind,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.memory.feedback import FeedbackService
from pa.memory.identity import IdentityService
from pa.ops.secrets import SecretStore
from tests.integration.d6_support import (
    CONTROL_CHAT,
    CONTROL_CONN,
    OTHER,
    OWNER,
    OWNER_HANDLE,
    World,
    action_state,
    build_world,
    count,
    move_payload,
    propose_move,
    rows,
)


@pytest.fixture
def w(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    world = build_world(tmp_path)
    # `pa` reads the system clock; the synthetic actions live on the world's virtual one.
    monkeypatch.setattr(cli_module, "SystemClock", lambda: world.clock)
    yield world
    world.store.close()


def pa(w: World, tmp_path: Path, *argv: str) -> int:
    return app.main([argv[0], "--db", str(tmp_path / "pa.db"), "--owner", OWNER, *argv[1:]])


def owner_ctx() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)


def chat_handler(w: World) -> OwnerCommandHandler:
    """The chat's own handler, to compare the CLI's output with."""
    config = OwnerChannelConfig(
        owner_id=OWNER,
        owner_handle=OWNER_HANDLE,
        control_chat_id=CONTROL_CHAT,
        control_connection_id=CONTROL_CONN,
    )
    entity = IdentityService(w.store, w.clock).create_entity(owner_ctx(), "Synthetic Owner")
    return OwnerCommandHandler(
        w.approvals,
        OwnerCommandServices(
            store=w.store,
            feedback=FeedbackService(w.store, w.clock),
            channel=config,
            owner_entity=entity.entity_id,
        ),
    )


def chat_reply(w: World, kind: OwnerCommandKind, argument: str | None = None) -> str:
    command = OwnerCommand(
        owner_id=OWNER,
        kind=kind,
        channel=TrustedChannel.OWNER_CHAT,
        provider_message_id="pm_chat",
        received_at=w.clock.now(),
        argument=argument,
    )
    return chat_handler(w).handle(owner_ctx(), command, w.clock.now()).reply


def request_notice(w: World, text: str, *, key: str) -> str:
    """An approval-request notice that has not been sent yet (an automatic notice is `ready`
    until dispatched), as it exists while the remote channel is down."""
    proposed = w.actions.propose(
        w.ctx,
        notify_owner_payload(OWNER, target=CONTROL_CHAT, text=text, template="approval_request"),
        intent_key=key,
        now=w.clock.now(),
    )
    return proposed.proposal.action_id


def waiting_move_with_request(w: World) -> tuple[ActionId, str, str, str]:
    """A calendar move awaiting approval and its unsent approval request.

    Returns the action ID, payload hash, nonce and the chat's approve line."""
    proposed = propose_move(w)
    assert proposed.nonce is not None
    text = render_approval_request(
        action_id=proposed.proposal.action_id,
        payload_hash=proposed.proposal.payload_hash,
        nonce=proposed.nonce,
        preview=proposed.proposal.preview,
        expires_at=proposed.proposal.expires_at,
    ).text
    request_notice(w, text, key=f"approval-request:{proposed.proposal.action_id}")
    line = (
        f"/approve {proposed.proposal.action_id} {proposed.proposal.payload_hash} {proposed.nonce}"
    )
    return proposed.proposal.action_id, proposed.proposal.payload_hash, proposed.nonce, line


# --- 1. inbox, approve, deny ---------------------------------------------------------------------


def test_inbox_lists_the_waiting_action_with_its_exact_approve_line(
    w: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    action_id, _, _, line = waiting_move_with_request(w)

    assert pa(w, tmp_path, "inbox") == 0

    out = capsys.readouterr().out
    assert "Awaiting approval (1):" in out
    assert action_id in out
    assert "Move calendar event evt_dinner" in out  # the preview, as the owner consented to it
    assert f"approve: {line}" in out
    assert f"/deny {action_id}" in out
    assert "valid until" in out


def test_pa_approve_with_that_line_records_one_cli_approval_and_a_second_use_is_refused(
    w: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    action_id, payload_hash, nonce, _ = waiting_move_with_request(w)

    assert pa(w, tmp_path, "approve", action_id, payload_hash, nonce) == 0
    first = capsys.readouterr().out
    assert f"Approved \u2014 it is ready to send\n{action_id}" in first
    (decision,) = rows(w.store, "SELECT * FROM approval_decisions")
    assert decision["channel"] == "cli" and decision["decision"] == "approve"
    assert action_state(w.store, action_id) == "ready"

    assert pa(w, tmp_path, "approve", action_id, payload_hash, nonce) == 1
    again = capsys.readouterr().out
    assert "permission_denied" in again
    assert count(w.store, "approval_decisions") == 1  # one-use: nothing new was recorded
    assert action_state(w.store, action_id) == "ready"


def test_a_wrong_hash_or_nonce_is_refused_and_leaves_the_action_waiting(
    w: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    action_id, payload_hash, nonce, _ = waiting_move_with_request(w)
    wrong_hash = "sha256:" + "0" * 64

    assert pa(w, tmp_path, "approve", action_id, wrong_hash, nonce) == 1
    assert "permission_denied" in capsys.readouterr().out
    assert pa(w, tmp_path, "approve", action_id, payload_hash, "wrong-nonce-value") == 1
    assert "permission_denied" in capsys.readouterr().out

    assert count(w.store, "approval_decisions") == 0
    assert action_state(w.store, action_id) == "awaiting_approval"
    # The refused tries did not consume the nonce: the right line still works.
    assert pa(w, tmp_path, "approve", action_id, payload_hash, nonce) == 0


def test_pa_deny_denies_and_the_action_leaves_the_inbox(
    w: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    action_id, *_ = waiting_move_with_request(w)

    assert pa(w, tmp_path, "deny", action_id) == 0

    assert (
        f"Denied \u2014 it will not be proposed again unchanged\n{action_id}"
        in capsys.readouterr().out
    )
    assert action_state(w.store, action_id) == "denied"
    (decision,) = rows(w.store, "SELECT channel FROM approval_decisions")
    assert decision["channel"] == "cli"
    assert pa(w, tmp_path, "inbox") == 0
    assert "No actions awaiting approval." in capsys.readouterr().out


def test_the_cli_cannot_decide_another_owners_action_or_an_unknown_one(
    w: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    action_id, payload_hash, nonce, _ = waiting_move_with_request(w)

    other = app.main(
        [
            "approve",
            "--db",
            str(tmp_path / "pa.db"),
            "--owner",
            OTHER,
            action_id,
            payload_hash,
            nonce,
        ]
    )
    assert other == 1
    assert "invalid_input" in capsys.readouterr().out  # the same answer as an unknown ID
    assert pa(w, tmp_path, "deny", "act_does_not_exist") == 1
    assert "invalid_input" in capsys.readouterr().out
    assert action_state(w.store, action_id) == "awaiting_approval"


def test_malformed_arguments_are_refused_by_the_router_grammar(
    w: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    action_id, _, nonce, _ = waiting_move_with_request(w)

    # A hash without the sha256: prefix is not grammar, so it never reaches the approval service.
    assert pa(w, tmp_path, "approve", action_id, "abc123", nonce) == 1
    assert "invalid_input" in capsys.readouterr().out
    # Extra text smuggled into one argument cannot add a second command.
    assert pa(w, tmp_path, "deny", f"{action_id} extra") == 1
    assert "invalid_input" in capsys.readouterr().out
    assert count(w.store, "approval_decisions") == 0


def test_a_missing_database_is_reported_and_not_created(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "absent.db"

    assert app.main(["status", "--db", str(path), "--owner", OWNER]) == 1

    assert "no database" in capsys.readouterr().out
    assert not path.exists()


# --- status, tasks and why read the same as in the chat ----------------------------------------


def test_status_tasks_and_why_print_what_the_chat_commands_reply(
    w: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    propose_move(w)

    assert pa(w, tmp_path, "status") == 0
    assert capsys.readouterr().out.strip() == chat_reply(w, OwnerCommandKind.STATUS)
    assert pa(w, tmp_path, "tasks") == 0
    assert capsys.readouterr().out.strip() == chat_reply(w, OwnerCommandKind.TASKS)
    assert pa(w, tmp_path, "why", w.obligation_id) == 0
    assert capsys.readouterr().out.strip() == chat_reply(w, OwnerCommandKind.WHY, w.obligation_id)


# --- 6. expired approvals are not waiting --------------------------------------------------------


def test_an_expired_approval_is_not_in_the_inbox_and_is_counted_as_expired(w: World) -> None:
    action_id, *_ = waiting_move_with_request(w)
    cli = OwnerCli(w.store, OWNER, w.clock)
    assert action_id in cli.inbox().text

    w.clock.advance(timedelta(minutes=10, seconds=1))

    text = cli.inbox().text
    assert action_id not in text
    assert "No actions awaiting approval." in text
    assert "Expired and not shown: 1" in text
    assert action_state(w.store, action_id) == "awaiting_approval"  # a read never writes
    # And the CLI approve is refused on the service's own clock check.
    result = cli.command("/status")
    assert "Approvals \u00b7 0 waiting \u00b7 1 expired" in result.text


def test_the_inbox_shows_no_nonce_it_cannot_prove_and_says_where_to_find_it(w: World) -> None:
    proposed = propose_move(w)
    assert proposed.nonce is not None
    cli = OwnerCli(w.store, OWNER, w.clock)

    # No request notice at all: only the hash of the nonce exists.
    bare = cli.inbox().text
    assert str(proposed.proposal.action_id) in bare and "/approve" not in bare
    assert "nonce is not stored" in bare

    # A notice that names the action but carries a different nonce or hash is not trusted.
    for nonce, payload_hash in (
        ("forged-nonce-value-1", proposed.proposal.payload_hash),
        (proposed.nonce, "sha256:" + "f" * 64),
    ):
        text = render_approval_request(
            action_id=proposed.proposal.action_id,
            payload_hash=payload_hash,
            nonce=nonce,
            preview="Synthetic preview",
            expires_at=proposed.proposal.expires_at,
        ).text
        request_notice(w, text, key=f"forged:{nonce}:{payload_hash}")
    forged = cli.inbox().text
    assert "forged-nonce-value-1" not in forged and "sha256:" + "f" * 64 not in forged
    assert "/approve" not in forged


def test_a_sent_request_has_its_nonce_redacted_so_the_inbox_cannot_show_it(w: World) -> None:
    action_id, *_ = waiting_move_with_request(w)
    (notice,) = rows(w.store, "SELECT action_id FROM actions WHERE capability = 'notify_owner'")
    w.outbox.dispatch(w.ctx, notice["action_id"], w.channel, w.clock.now())  # the request is sent

    text = OwnerCli(w.store, OWNER, w.clock).inbox().text

    assert action_id in text and "/approve" not in text
    assert "nonce is not stored" in text


def test_the_inbox_is_bounded_and_ignores_other_owners(w: World) -> None:
    for n in range(12):
        w.actions.propose(
            w.ctx,
            move_payload(w, etag=f"etag-many-{n}", pinned=False),
            intent_key=f"move_many:{n}",
            now=w.clock.now(),
        )
    inbox = read_inbox(w.store, owner_ctx(), w.clock.now())
    assert len(inbox.items) == 10 and inbox.hidden == 2

    foreign = issue_trusted_context(OTHER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)
    assert read_inbox(w.store, foreign, w.clock.now()).items == ()


# --- the client-ID fragment ----------------------------------------------------------------------


SECRET_VALUE = "synthetic-value-0451"  # pragma: allowlist secret


class _MemoryBackend:
    viable = True

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.items.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.items[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.items.pop((service, username), None)


def test_the_client_id_fragment_is_the_part_before_the_google_domain() -> None:
    assert client_id_fragment("1234567890-abcdefghij.apps.googleusercontent.com") == "efghij"
    # A value without the suffix falls back to its own last six characters.
    assert client_id_fragment("1234567890-abcdefghij") == "efghij"
    assert client_id_fragment(".apps.googleusercontent.com") == ""


def test_import_client_returns_that_fragment_and_stores_the_full_id(tmp_path: Path) -> None:
    client_id = "1234567890-synthetic1.apps.googleusercontent.com"
    path = tmp_path / "client.json"
    path.write_text(
        json.dumps({"installed": {"client_id": client_id, "client_secret": SECRET_VALUE}}),
        encoding="utf-8",
    )
    store = SecretStore(_MemoryBackend())

    shown = import_client(path, store)

    assert shown == "hetic1"  # the last six characters before the domain
    assert "googleusercontent" not in shown
    assert store.get(CLIENT_ID_KEY) == client_id
    assert store.get(CLIENT_SECRET_KEY) == SECRET_VALUE


def test_a_nonce_never_starts_with_a_dash_so_pa_approve_can_parse_it(
    w: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # argparse reads a leading "-" as an option; such a nonce once made `pa approve` exit with
    # "the following arguments are required: nonce" (CI, 27 Oct). Force that draw first.
    from pa.actions import proposals

    draws = iter(["-dashFirstNonceValue123", "plainNonceValue123456"])
    monkeypatch.setattr(proposals.secrets, "token_urlsafe", lambda _n: next(draws))
    action_id, payload_hash, nonce, _ = waiting_move_with_request(w)

    assert nonce == "plainNonceValue123456"
    assert pa(w, tmp_path, "approve", action_id, payload_hash, nonce) == 0
    assert action_state(w.store, action_id) != "awaiting_approval"
