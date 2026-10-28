"""The one-use confirmation code (D5.7 acceptance 8): propose, code, confirm.

Pure service, a virtual clock, no database. The owner and chat come from the caller (the
transport), as in production."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from pa.core.clock import VirtualClock
from pa.core.results import ErrorCategory, PaError
from pa.web.confirm import (
    CODE_ALPHABET,
    CODE_LENGTH,
    MAX_PENDING_PER_CHAT,
    MAX_WRONG_ATTEMPTS,
    Binding,
    ConfirmationBook,
    new_code,
    normalise_code,
)

T0 = datetime(2026, 10, 28, 9, 0, tzinfo=UTC)
OWNER = Binding("synthetic_owner", "owner_chat", "chat_1")
OTHER_CHAT = Binding("synthetic_owner", "owner_chat", "chat_2")
OTHER_CHANNEL = Binding("synthetic_owner", "cli", "chat_1")
OTHER_OWNER = Binding("synthetic_other", "owner_chat", "chat_1")


def book(codes: list[str] | None = None) -> tuple[ConfirmationBook[str], VirtualClock]:
    clock = VirtualClock(T0)
    source = iter(codes) if codes else None
    return ConfirmationBook(
        clock, code_source=(lambda: next(source)) if source else new_code
    ), clock


def category(binding: Binding, code: str, subject: ConfirmationBook[str]) -> ErrorCategory:
    with pytest.raises(PaError) as caught:
        subject.redeem(binding, code)
    return caught.value.category


def test_a_code_confirms_exactly_the_proposal_it_was_issued_for_once() -> None:
    subject, _ = book()
    issued = subject.issue(OWNER, "add:one", digest="sha256:aaa", subject="add:one.example.org")

    redeemed = subject.redeem(OWNER, issued.code)

    assert (redeemed.payload, redeemed.digest, redeemed.subject) == (
        "add:one",
        "sha256:aaa",
        "add:one.example.org",
    )
    # Reused: the same code now confirms nothing.
    assert category(OWNER, issued.code, subject) is ErrorCategory.PERMISSION_DENIED


def test_codes_are_readable_and_typed_forgivingly() -> None:
    code = new_code()
    assert len(code) == CODE_LENGTH and set(code) <= set(CODE_ALPHABET)
    assert not set(code) & set("01OIL")
    subject, _ = book(["ABCDEFGH"])
    issued = subject.issue(OWNER, "p", digest="d", subject="s")
    assert issued.code == "ABCD-EFGH"

    assert normalise_code("abcd-efgh") == "ABCDEFGH"
    assert normalise_code(" ab cd - ef gh ") == "ABCDEFGH"
    assert normalise_code("ABCD-EFG") is None  # too short
    assert normalise_code("ABCD-EFG0") is None  # '0' is not in the alphabet
    assert subject.redeem(OWNER, "abcd efgh").payload == "p"


def test_a_code_expires_after_ten_minutes() -> None:
    subject, clock = book()
    issued = subject.issue(OWNER, "p", digest="d", subject="s")
    assert issued.expires_at == T0 + timedelta(minutes=10)

    clock.advance(timedelta(minutes=9, seconds=59))
    assert subject.pending(OWNER) == 1
    clock.advance(timedelta(seconds=2))

    assert category(OWNER, issued.code, subject) is ErrorCategory.APPROVAL_EXPIRED
    # An expired code is gone, not just refused: it cannot come back to life.
    assert category(OWNER, issued.code, subject) is ErrorCategory.PERMISSION_DENIED


def test_the_last_valid_second_still_confirms() -> None:
    subject, clock = book()
    issued = subject.issue(OWNER, "p", digest="d", subject="s")
    clock.advance(timedelta(minutes=9, seconds=59))

    assert subject.redeem(OWNER, issued.code).payload == "p"


@pytest.mark.parametrize("elsewhere", [OTHER_CHAT, OTHER_CHANNEL, OTHER_OWNER])
def test_a_code_works_only_from_the_chat_it_was_issued_to(elsewhere: Binding) -> None:
    subject, _ = book()
    issued = subject.issue(OWNER, "p", digest="d", subject="s")

    assert category(elsewhere, issued.code, subject) is ErrorCategory.PERMISSION_DENIED
    # The refusal did not burn the real owner's code.
    assert subject.redeem(OWNER, issued.code).payload == "p"


def test_wrong_and_unknown_codes_say_the_same_thing() -> None:
    subject, _ = book()
    subject.issue(OWNER, "p", digest="d", subject="s")
    messages = set()
    for typed in ("ZZZZ-ZZZZ", "not a code", "", "ABCD-EFG"):
        with pytest.raises(PaError) as caught:
            subject.redeem(OWNER, typed)
        messages.add(str(caught.value))

    assert len(messages) == 1


def test_five_wrong_attempts_void_every_pending_code_and_lock_the_owner() -> None:
    subject, clock = book()
    first = subject.issue(OWNER, "p1", digest="d", subject="s1")
    second = subject.issue(OTHER_CHAT, "p2", digest="d", subject="s2")
    for _ in range(MAX_WRONG_ATTEMPTS):
        assert category(OWNER, "ZZZZ-ZZZZ", subject) in {
            ErrorCategory.PERMISSION_DENIED,
            ErrorCategory.RATE_LIMITED,
        }

    # Locked: even the right code no longer confirms, in either chat.
    assert category(OWNER, first.code, subject) is ErrorCategory.RATE_LIMITED
    assert category(OTHER_CHAT, second.code, subject) is ErrorCategory.RATE_LIMITED
    assert subject.pending(OWNER) == 0

    clock.advance(timedelta(minutes=10, seconds=1))
    fresh = subject.issue(OWNER, "p3", digest="d", subject="s3")
    assert subject.redeem(OWNER, fresh.code).payload == "p3"


def test_a_stranger_guessing_cannot_lock_another_owner_out() -> None:
    subject, _ = book()
    mine = subject.issue(OWNER, "p", digest="d", subject="s")
    for _ in range(MAX_WRONG_ATTEMPTS + 3):
        category(OTHER_OWNER, "ZZZZ-ZZZZ", subject)

    assert subject.redeem(OWNER, mine.code).payload == "p"


def test_a_newer_proposal_for_the_same_subject_replaces_the_older_code() -> None:
    subject, _ = book()
    old = subject.issue(OWNER, "old", digest="d1", subject="add:site.example.org")
    new = subject.issue(OWNER, "new", digest="d2", subject="add:site.example.org")

    assert old.code != new.code
    assert category(OWNER, old.code, subject) is ErrorCategory.PERMISSION_DENIED
    assert subject.redeem(OWNER, new.code).payload == "new"


def test_a_chat_holds_a_bounded_number_of_pending_proposals_oldest_dropped_first() -> None:
    subject, _ = book()
    issued = [
        subject.issue(OWNER, f"p{n}", digest="d", subject=f"s{n}")
        for n in range(MAX_PENDING_PER_CHAT + 2)
    ]

    assert subject.pending(OWNER) == MAX_PENDING_PER_CHAT
    assert category(OWNER, issued[0].code, subject) is ErrorCategory.PERMISSION_DENIED
    assert subject.redeem(OWNER, issued[-1].code).payload == f"p{MAX_PENDING_PER_CHAT + 1}"


def test_two_chats_do_not_collide_and_a_duplicate_code_is_never_issued() -> None:
    subject, _ = book(["AAAAAAAA", "AAAAAAAA", "BBBBBBBB"])
    first = subject.issue(OWNER, "p1", digest="d", subject="s1")
    second = subject.issue(OTHER_CHAT, "p2", digest="d", subject="s2")

    assert (first.code, second.code) == ("AAAA-AAAA", "BBBB-BBBB")


def test_an_exhausted_code_source_fails_closed() -> None:
    subject, _ = book(["AAAAAAAA"] * 30)
    subject.issue(OWNER, "p1", digest="d", subject="s1")

    with pytest.raises(PaError) as caught:
        subject.issue(OTHER_CHAT, "p2", digest="d", subject="s2")
    assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED


def test_a_malformed_code_source_cannot_inject_a_weak_code() -> None:
    subject, _ = book(["abc", "ABCDEFGH"])  # the first is refused: wrong shape

    assert subject.issue(OWNER, "p", digest="d", subject="s").code == "ABCD-EFGH"
