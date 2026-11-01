"""D4.17a: the same `ConfirmationRequest` on the terminal. A `y/N` prompt when a person can
answer, and `Not done: needs confirmation` plus the `john` command when nobody can. Synthetic
data only.
"""

from __future__ import annotations

import dataclasses
import sys
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.actions.adapters import FakeCalendar
from pa.actions.proposals import ProposedAction
from pa.channel.confirmations import (
    CliConfirmations,
    ConfirmationRequest,
    ConfirmationResult,
    ConfirmationStatus,
    confirmation_request,
    stdin_is_interactive,
)
from pa.channel.result_lines import EN_DASH
from pa.core.models import (
    ActionState,
    CapabilityId,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from tests.integration.d6_support import OWNER, action_state, count, rows
from tests.integration.tap_support import TapRig, build_tap_rig

CLI = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
ADDED = f"Added: Dentist \u00b7 2026-10-30 15:00{EN_DASH}16:00 (Europe/Brussels)"


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[TapRig]:
    built = build_tap_rig(tmp_path)
    yield built
    built.close()


def cli(
    rig: TapRig,
    answer: str | Callable[[str], str],
    *,
    interactive: bool = True,
    effects: bool = True,
    ctx: TrustedContext = CLI,
) -> tuple[CliConfirmations, list[str]]:
    prompts: list[str] = []

    def prompt(text: str) -> str:
        prompts.append(text)
        return answer(text) if callable(answer) else answer

    calendar: FakeCalendar = rig.w.calendar
    adapters = {
        CapabilityId.CALENDAR_CREATE_EVENT: calendar,
        CapabilityId.CALENDAR_MOVE_EVENT: calendar,
        CapabilityId.CALENDAR_DELETE_EVENT: calendar,
    }
    port = CliConfirmations(
        ctx,
        rig.w.store,
        rig.w.clock,
        adapters if effects else None,
        prompt=prompt,
        interactive=interactive,
    )
    return port, prompts


def waiting(rig: TapRig) -> ProposedAction:
    proposed = rig.tainted_create(ctx=CLI)
    assert proposed.state is ActionState.AWAITING_APPROVAL
    return proposed


def test_y_confirms_dispatches_once_and_returns_the_code_line(rig: TapRig) -> None:
    proposed = waiting(rig)
    port, prompts = cli(rig, "y")

    result = port.present(confirmation_request(proposed))

    assert result == ConfirmationResult(ConfirmationStatus.CONFIRMED, ADDED)
    assert rig.w.calendar.creates == 1
    assert action_state(rig.w.store, proposed.proposal.action_id) == "confirmed"
    assert len(prompts) == 1 and proposed.proposal.preview in prompts[0] and "[y/N]" in prompts[0]


@pytest.mark.parametrize("answer", ["n", "N", "", "  ", "no", "maybe", "yy", "y es"])
def test_anything_but_y_or_yes_declines_and_sends_nothing(rig: TapRig, answer: str) -> None:
    proposed = waiting(rig)
    port, _ = cli(rig, answer)

    result = port.present(confirmation_request(proposed))

    assert result.status is ConfirmationStatus.DECLINED and result.line == "Not done: declined"
    assert rig.w.calendar.creates == 0
    assert action_state(rig.w.store, proposed.proposal.action_id) == "denied"


@pytest.mark.parametrize("failure", [EOFError, KeyboardInterrupt])
def test_a_closed_or_interrupted_prompt_declines(rig: TapRig, failure: type[BaseException]) -> None:
    proposed = waiting(rig)

    def give_up(_text: str) -> str:
        raise failure

    port, _ = cli(rig, give_up)
    result = port.present(confirmation_request(proposed))

    assert result.status is ConfirmationStatus.DECLINED and rig.w.calendar.creates == 0


def test_yes_in_any_case_confirms(rig: TapRig) -> None:
    proposed = waiting(rig)
    port, _ = cli(rig, " YES ")
    assert port.present(confirmation_request(proposed)).status is ConfirmationStatus.CONFIRMED


def test_without_a_terminal_nothing_is_asked_issued_or_changed(rig: TapRig) -> None:
    proposed = waiting(rig)
    port, prompts = cli(rig, "y", interactive=False)

    result = port.present(confirmation_request(proposed))

    assert result.status is ConfirmationStatus.NOT_DONE
    assert result.line.startswith("Not done: needs confirmation")
    assert "`john`" in result.line  # the command to run, from the one place that names the program
    assert prompts == [] and rig.w.calendar.creates == 0
    assert count(rig.w.store, "confirmation_tokens") == 0
    assert action_state(rig.w.store, proposed.proposal.action_id) == "awaiting_approval"


def test_without_a_calendar_writer_nothing_is_asked_or_issued(rig: TapRig) -> None:
    proposed = waiting(rig)
    port, prompts = cli(rig, "y", effects=False)

    result = port.present(confirmation_request(proposed))

    assert result.status is ConfirmationStatus.NOT_DONE
    assert result.line == f"Not done: {ErrorCategory.SOURCE_UNAVAILABLE.value}"
    assert prompts == [] and count(rig.w.store, "confirmation_tokens") == 0


def test_a_late_yes_is_refused_with_its_typed_reason(rig: TapRig) -> None:
    proposed = waiting(rig)
    port, _ = cli(rig, lambda _text: (rig.w.clock.advance(timedelta(minutes=11)), "y")[1])

    result = port.present(confirmation_request(proposed))

    assert result.status is ConfirmationStatus.NOT_DONE
    assert result.line == f"Not done: {ErrorCategory.APPROVAL_EXPIRED.value}"
    assert rig.w.calendar.creates == 0


def test_a_confirmation_issued_for_the_terminal_cannot_be_used_from_the_chat(rig: TapRig) -> None:
    proposed = waiting(rig)
    token = rig.w.approvals.issue_confirmation(CLI, proposed.proposal.action_id, rig.w.clock.now())

    with pytest.raises(PaError) as caught:
        rig.w.approvals.consume_confirmation(rig.ctx, token, rig.w.clock.now())
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert rig.w.calendar.creates == 0


def test_the_request_holds_the_action_and_the_preview_and_no_token(rig: TapRig) -> None:
    proposed = waiting(rig)
    request = confirmation_request(proposed)

    assert [f.name for f in dataclasses.fields(ConfirmationRequest)] == ["action_id", "preview"]
    assert request == ConfirmationRequest(
        str(proposed.proposal.action_id), proposed.proposal.preview
    )
    port, _ = cli(rig, "n")
    result = port.present(request)
    tokens = rows(rig.w.store, "SELECT token_hash FROM confirmation_tokens")
    assert tokens and all(t["token_hash"] not in repr(result) + repr(request) for t in tokens)


def test_only_a_request_for_an_action_awaiting_the_owner_can_be_made(rig: TapRig) -> None:
    proposed = waiting(rig)
    port, _ = cli(rig, "y")
    port.present(confirmation_request(proposed))
    done = dataclasses.replace(proposed, state=ActionState.CONFIRMED)

    with pytest.raises(PaError) as caught:
        confirmation_request(done)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_the_terminal_check_needs_a_terminal_on_input_and_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Stream:
        def __init__(self, tty: bool) -> None:
            self._tty = tty

        def isatty(self) -> bool:
            return self._tty

    for stdin, stdout, expected in ((True, True, True), (True, False, False), (False, True, False)):
        monkeypatch.setattr(sys, "stdin", Stream(stdin))
        monkeypatch.setattr(sys, "stdout", Stream(stdout))
        assert stdin_is_interactive() is expected


def test_an_empty_set_of_writers_is_no_writer(rig: TapRig) -> None:
    """Fixture mode builds an empty adapter map: nothing may be asked or consumed with it."""
    proposed = waiting(rig)
    prompts: list[str] = []
    port = CliConfirmations(
        CLI,
        rig.w.store,
        rig.w.clock,
        {},
        prompt=lambda text: prompts.append(text) or "y",
        interactive=True,
    )

    result = port.present(confirmation_request(proposed))

    assert result.status is ConfirmationStatus.NOT_DONE and prompts == []
    assert count(rig.w.store, "confirmation_tokens") == 0
