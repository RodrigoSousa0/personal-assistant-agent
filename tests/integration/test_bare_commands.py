"""D11.3a review fix S2: a menu entry is sent bare, so a bare command must say what to send next.

Telegram's command menu sends `/done` with no argument when the owner taps it, and the router's
grammar needs the argument for nine commands. Each of those, sent bare by the paired owner in the
control chat, gets one code-authored reply that names the exact next command and lists the
candidate IDs, instead of the generic "I did not understand". The reply carries IDs, states and
due dates only (never a title or any source text), so minimal-reply mode loses nothing. Only a
fresh, unforwarded, unedited message from the owner gets it: a repeat, a forward or a stranger
gets what it always got.

Offline: the fake Bot API, the real router, loop, store and outbox.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from pa.channel.bare_commands import BARE_COMMANDS
from pa.channel.inbound import REFUSAL_TEXT, LoopOutcome
from pa.channel.owner_text import task_handle
from pa.core.results import ErrorCategory
from tests.integration.d6_support import cancel_obligation, propose_move
from tests.integration.telegram_support import OTHER_USER_ID, user
from tests.integration.test_new_task_notice import invite
from tests.integration.test_telegram_loop import Rig, build_rig

GENERIC = REFUSAL_TEXT[ErrorCategory.INVALID_INPUT]
TITLE = "Travel home for Christmas"  # the world's task; its title must never be in a reply


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    built = build_rig(tmp_path)
    yield built
    built.client.close()
    built.w.store.close()


def ask(rig: Rig, text: str, number: int = 1, **extra: object) -> str:
    rig.say(number, text, **extra)
    rig.poller.poll_once(0)
    return rig.fake.sent[-1]["text"]


def test_the_ten_commands_that_need_an_argument_are_exactly_the_bare_ones() -> None:
    assert {
        "accept", "dismiss", "done", "snooze", "why", "approve", "deny", "correct", "pause",
        "resume",
    } == BARE_COMMANDS  # fmt: skip


def test_bare_done_lists_the_open_tasks_and_names_the_next_command(rig: Rig) -> None:
    reply = ask(rig, "/done")

    assert "/done <id>" in reply and task_handle(rig.w.obligation_id) in reply
    assert f"/done {task_handle(rig.w.obligation_id)} \u00b7 " in reply and TITLE not in reply
    assert reply != GENERIC and rig.poller.results[0].outcome is LoopOutcome.REPLIED
    assert not reply.startswith("/")  # not something a tap could send back as a command


def test_bare_done_with_nothing_to_finish_says_so_and_points_at_tasks(rig: Rig) -> None:
    invite(rig.w)  # only proposed: nothing is a task of the owner's yet
    cancel_obligation(rig.w)  # the world's one task is over

    reply = ask(rig, "/done")

    assert (
        "/tasks" in reply
        and "/done <id>" in reply
        and task_handle(rig.w.obligation_id) not in reply
    )


def test_bare_accept_and_dismiss_list_the_proposed_tasks_only(rig: Rig) -> None:
    proposed = invite(rig.w)

    accept = ask(rig, "/accept", 1)
    dismiss = ask(rig, "/dismiss", 2)

    for reply, command in ((accept, "/accept <id>"), (dismiss, "/dismiss <id>")):
        assert command in reply and f"{command[:-5]} {task_handle(proposed)} \u00b7 " in reply
        assert task_handle(rig.w.obligation_id) not in reply  # an active task cannot be accepted
        assert "Dana" not in reply  # the invitation's title is source text


def test_bare_accept_with_nothing_proposed_says_so(rig: Rig) -> None:
    reply = ask(rig, "/accept")
    assert (
        "/accept <id>" in reply
        and "/tasks" in reply
        and task_handle(rig.w.obligation_id) not in reply
    )


def test_bare_why_lists_open_and_proposed_tasks(rig: Rig) -> None:
    proposed = invite(rig.w)
    reply = ask(rig, "/why")
    assert (
        "/why <id>" in reply
        and task_handle(rig.w.obligation_id) in reply
        and task_handle(proposed) in reply
    )
    assert TITLE not in reply


def test_bare_approve_points_at_the_request_and_lists_what_waits(rig: Rig) -> None:
    waiting = propose_move(rig.w)
    reply = ask(rig, "/approve")

    assert waiting.proposal.action_id in reply
    assert "Approve" in reply and "/approve <action id> <hash> <nonce>" in reply
    assert waiting.nonce is not None
    assert waiting.nonce not in reply and waiting.proposal.payload_hash not in reply


def test_bare_approve_with_nothing_waiting_says_so(rig: Rig) -> None:
    reply = ask(rig, "/approve")
    assert "Nothing" in reply and "/approve" in reply


def test_bare_deny_lists_what_waits_and_names_the_next_command(rig: Rig) -> None:
    waiting = propose_move(rig.w)
    reply = ask(rig, "/deny")
    assert "/deny <action id>" in reply and waiting.proposal.action_id in reply
    assert waiting.nonce is not None and waiting.nonce not in reply


def test_bare_correct_gives_its_usage(rig: Rig) -> None:
    reply = ask(rig, "/correct")
    assert "/correct " in reply and "one line" in reply and reply != GENERIC


def test_bare_pause_and_resume_give_usage_and_the_right_connections(rig: Rig) -> None:
    pause = ask(rig, "/pause", 1)
    assert "/pause <connection id>" in pause and "conn_family_chat" in pause
    nothing = ask(rig, "/resume", 2)
    assert "/resume <connection id>" in nothing and "paused" in nothing
    assert "conn_family_chat" not in nothing  # nothing is paused yet

    ask(rig, "/pause conn_family_chat", 3)  # the real command still works
    again = ask(rig, "/resume", 4)
    assert "conn_family_chat" in again


@pytest.mark.parametrize("word", sorted(BARE_COMMANDS))
def test_every_bare_command_gets_a_specific_reply_naming_what_to_send(rig: Rig, word: str) -> None:
    reply = ask(rig, f"/{word}")
    assert reply != GENERIC and "did not understand" not in reply
    assert f"/{word}" in reply  # it names the command to send next
    assert rig.poller.results[-1].outcome is LoopOutcome.REPLIED


def test_the_command_with_its_argument_is_unchanged(rig: Rig) -> None:
    reply = ask(rig, f"/why {rig.w.obligation_id}")
    assert reply.startswith("\u2139\ufe0f Why this task") and "Seen in" in reply


def test_a_bare_word_with_trailing_text_or_space_keeps_the_generic_refusal(rig: Rig) -> None:
    assert ask(rig, "/done ", 1) == GENERIC
    assert ask(rig, "/done!", 2) == GENERIC
    assert ask(rig, "/DONE", 3) == GENERIC
    assert ask(rig, "/frobnicate", 4) == GENERIC


def test_a_forwarded_quoted_edited_or_repeated_bare_command_gets_no_list(rig: Rig) -> None:
    forwarded = ask(
        rig, "/done", 1, forward_origin={"type": "user", "sender_user": user(OTHER_USER_ID)}
    )
    quoted = ask(rig, "/done", 2, reply_to_message={"message_id": 1})
    assert forwarded == quoted == REFUSAL_TEXT[ErrorCategory.PERMISSION_DENIED]

    first = ask(rig, "/done", 3)
    assert task_handle(rig.w.obligation_id) in first
    (rig.files._dir / "offset").unlink()  # pyright: ignore[reportPrivateUsage] - lose the offset
    sent_before = len(rig.fake.sent)
    rig.poller.poll_once(0)  # Telegram hands the same message over again
    assert len(rig.fake.sent) == sent_before  # a repeat is answered by nothing at all
    assert rig.poller.results[-1].outcome is LoopOutcome.DUPLICATE


def test_nothing_else_is_sent_for_a_bare_command_and_the_reply_has_no_secret_or_title(
    rig: Rig,
) -> None:
    propose_move(rig.w)
    invite(rig.w)
    for number, word in enumerate(sorted(BARE_COMMANDS), start=1):
        ask(rig, f"/{word}", number)
    everything = "\n".join(body["text"] for body in rig.fake.sent)
    assert TITLE not in everything and "Dana" not in everything
    assert "sha256:" not in everything  # no payload hash, and so no approval line
    assert len(rig.fake.sent) == len(BARE_COMMANDS)


def test_bare_snooze_says_how_to_snooze_and_lists_the_tasks_with_a_reminder(rig: Rig) -> None:
    reply = ask(rig, "/snooze")

    assert "/snooze <id> <when>" in reply and task_handle(rig.w.obligation_id) in reply
    assert "tomorrow 9am" in reply and "/snooze " + task_handle(rig.w.obligation_id) in reply
    assert TITLE not in reply
    assert reply != GENERIC and not reply.startswith("/")


def test_snooze_with_an_id_and_no_time_asks_for_the_time_without_echoing_the_id(rig: Rig) -> None:
    reply = ask(rig, f"/snooze {rig.w.obligation_id}")

    assert "/snooze <id> <when>" in reply and reply != GENERIC
    assert (
        reply.count(task_handle(rig.w.obligation_id)) == 1
    )  # once, in the list of tasks, not as an echo
    assert rig.poller.results[-1].outcome is LoopOutcome.REPLIED


def test_snooze_with_nothing_to_move_points_at_tasks(rig: Rig) -> None:
    cancel_obligation(rig.w)

    reply = ask(rig, "/snooze")

    assert "/tasks" in reply and task_handle(rig.w.obligation_id) not in reply
