"""A bridge failure while connecting WhatsApp is a typed `source_unavailable`, never a crash."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from pa.connectors.whatsapp import BridgeHistoryGone
from pa.core.results import ErrorCategory, PaError
from pa.ops.onboarding import _scan_own_sender  # pyright: ignore[reportPrivateUsage]


class _GoneLog:
    def read(self, after_seq: int | None, limit: int) -> Any:
        raise BridgeHistoryGone("history before the floor is gone")


def test_a_pruned_bridge_log_is_source_unavailable() -> None:
    with pytest.raises(PaError) as caught:
        _scan_own_sender(_GoneLog())  # pyright: ignore[reportArgumentType]
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE


# --- D3.x: the owner's own identity comes from the linked device, not from the log alone --------


class _Log:
    """A log whose own (`from_me`) rows carry the given sender references."""

    def __init__(self, senders: list[str]) -> None:
        self._events = [
            SimpleNamespace(seq=index + 1, from_me=True, sender_handle=sender)
            for index, sender in enumerate(senders)
        ]

    def read(self, after_seq: int | None, limit: int) -> Any:
        rest = [e for e in self._events if e.seq > (after_seq or 0)][:limit]
        return SimpleNamespace(events=tuple(rest))


PHONE_FORM, LID_FORM, STRAY = "snd_phone", "snd_lid", "snd_stray"


def test_one_extra_own_form_that_belongs_to_the_device_is_the_same_account() -> None:
    # Two forms in the log ([many, 1] on the real laptop); the device says the phone form is it.
    log = _Log([PHONE_FORM] * 5 + [STRAY])
    assert _scan_own_sender(log, (PHONE_FORM, LID_FORM)) == PHONE_FORM  # pyright: ignore[reportArgumentType]


def test_the_phone_form_wins_when_both_device_forms_are_in_the_log() -> None:
    log = _Log([LID_FORM, PHONE_FORM])
    assert _scan_own_sender(log, (PHONE_FORM, LID_FORM)) == PHONE_FORM  # pyright: ignore[reportArgumentType]


def test_the_lid_form_is_chosen_when_it_is_the_only_one_the_device_owns() -> None:
    log = _Log([LID_FORM, STRAY])
    assert _scan_own_sender(log, (PHONE_FORM, LID_FORM)) == LID_FORM  # pyright: ignore[reportArgumentType]


def test_a_log_with_only_foreign_own_forms_is_refused_without_saying_pair_again() -> None:
    log = _Log([STRAY, "snd_other"])
    with pytest.raises(PaError) as caught:
        _scan_own_sender(log, (PHONE_FORM, LID_FORM))  # pyright: ignore[reportArgumentType]
    assert caught.value.category is ErrorCategory.AMBIGUOUS
    message = caught.value.failure.message
    assert "more than one own account" in message
    assert "pair again" not in message
    assert "john whatsapp" in message  # a next step that can work


def test_without_a_recorded_identity_several_forms_still_refuse_and_name_a_next_step() -> None:
    log = _Log([PHONE_FORM, STRAY])
    with pytest.raises(PaError) as caught:
        _scan_own_sender(log)  # pyright: ignore[reportArgumentType]
    assert caught.value.category is ErrorCategory.AMBIGUOUS
    assert "pair again" not in caught.value.failure.message


def test_without_a_recorded_identity_a_single_form_is_accepted() -> None:
    assert _scan_own_sender(_Log([PHONE_FORM, PHONE_FORM])) == PHONE_FORM  # pyright: ignore[reportArgumentType]
