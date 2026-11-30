"""The one-use confirmation code (D5.7 acceptance 8): propose, code, confirm.

Pure service, a virtual clock, no database. The owner and chat come from the caller (the
transport), as in production."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

import pytest

from pa.core.clock import VirtualClock
from pa.core.models import OwnerInterface
from pa.core.results import ErrorCategory, PaError
from pa.web.confirm import (
    CODE_ALPHABET,
    CODE_LENGTH,
    MAX_PENDING_PER_CHAT,
    MAX_PENDING_PER_INTERFACE,
    MAX_WRONG_ATTEMPTS,
    Binding,
    ConfirmationBook,
    HeldItem,
    new_code,
    normalise_code,
)

T0 = datetime(2026, 10, 28, 9, 0, tzinfo=UTC)
APP = Binding("synthetic_owner", "app", "john-app")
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


# --- H1b-A: the item layer (AD-38 R5.3) ---------------------------------------------------------


def test_an_item_has_an_opaque_id_and_the_listing_never_shows_a_code_or_its_hash() -> None:
    subject, _ = book(["ABCDEFGH"])
    issued = subject.issue(OWNER, "p", digest="sha256:aaa", subject="s")

    assert issued.item_id.startswith("cnf_") and len(issued.item_id) > 20
    assert "ABCDEFGH" not in issued.item_id
    (item,) = subject.held("synthetic_owner")
    assert isinstance(item, HeldItem)
    assert (item.item_id, item.digest, item.subject, item.asked_in) == (
        issued.item_id,
        "sha256:aaa",
        "s",
        OwnerInterface.TELEGRAM,
    )
    shown = repr(subject._entries) + repr(item) + repr(issued)
    assert "ABCDEFGH" not in shown and "ABCD-EFGH" not in shown and "code_hash" not in shown


def test_no_repr_shows_a_code_or_the_held_payload() -> None:
    subject, _ = book(["ABCDEFGH"])
    issued = subject.issue(OWNER, "owner private text", digest="d", subject="s")
    (item,) = subject.held("synthetic_owner")
    redeemed = subject.take("synthetic_owner", issued.item_id, "d", decider="app")

    shown = repr(issued) + repr(item) + repr(redeemed) + repr(subject._entries)
    assert "owner private text" not in shown and "ABCD" not in shown


def test_a_discard_removes_only_the_proposal_with_that_digest() -> None:
    subject, _ = book()
    first = subject.issue(OWNER, "e1", digest="d1", subject="s")
    subject.issue(OWNER, "e2", digest="d2", subject="s")  # replaces e1 under the same ID

    assert subject.discard("synthetic_owner", first.item_id, "d1") is False
    assert [i.payload for i in subject.held("synthetic_owner")] == ["e2"]
    assert subject.discard("synthetic_owner", first.item_id, "d2") is True


def test_an_unshown_item_is_neither_listed_nor_taken_until_it_is_marked_shown() -> None:
    subject, _ = book()
    issued = subject.issue(OWNER, "p", digest="d", subject="s", shown=False)

    assert subject.held("synthetic_owner") == ()
    with pytest.raises(PaError) as caught:
        subject.take("synthetic_owner", issued.item_id, "d", decider="app")
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert subject.mark_shown("synthetic_owner", issued.item_id, "other") is False
    assert subject.held("synthetic_owner") == ()
    assert subject.mark_shown("synthetic_owner", issued.item_id, "d") is True
    assert [i.item_id for i in subject.held("synthetic_owner")] == [issued.item_id]
    # The channel's own code worked all along: the notice carries it.
    assert subject.redeem(OWNER, issued.code).payload == "p"


def test_take_decides_by_owner_and_digest_from_another_channel_and_the_code_then_fails() -> None:
    subject, _ = book()
    issued = subject.issue(OWNER, "p", digest="sha256:aaa", subject="s")

    taken = subject.take("synthetic_owner", issued.item_id, "sha256:aaa", decider="app")

    assert (taken.payload, taken.digest) == ("p", "sha256:aaa")
    assert category(OWNER, issued.code, subject) is ErrorCategory.PERMISSION_DENIED
    assert subject.held("synthetic_owner") == ()


def test_take_refuses_another_owner_an_unknown_id_and_a_stale_digest_and_leaves_the_item() -> None:
    subject, _ = book()
    issued = subject.issue(OWNER, "p", digest="sha256:aaa", subject="s")
    for owner, item_id, digest, wanted in (
        ("synthetic_other", issued.item_id, "sha256:aaa", ErrorCategory.PERMISSION_DENIED),
        ("synthetic_owner", "cnf_nope", "sha256:aaa", ErrorCategory.PERMISSION_DENIED),
        ("synthetic_owner", issued.item_id, "sha256:bbb", ErrorCategory.STALE_REVISION),
    ):
        with pytest.raises(PaError) as caught:
            subject.take(owner, item_id, digest, decider="app")
        assert caught.value.category is wanted

    assert [i.item_id for i in subject.held("synthetic_owner")] == [issued.item_id]
    assert subject.redeem(OWNER, issued.code).payload == "p"


def test_a_newer_proposal_of_the_same_subject_keeps_the_id_from_any_interface() -> None:
    subject, _ = book()
    old = subject.issue(OWNER, "old", digest="d1", subject="edit:x")
    new = subject.issue(APP, "new", digest="d2", subject="edit:x", asked_in=OwnerInterface.APP)

    assert new.item_id == old.item_id and new.code != old.code
    assert category(OWNER, old.code, subject) is ErrorCategory.PERMISSION_DENIED
    with pytest.raises(PaError) as caught:
        subject.take("synthetic_owner", old.item_id, "d1", decider="app")
    assert caught.value.category is ErrorCategory.STALE_REVISION
    assert subject.take("synthetic_owner", old.item_id, "d2", decider="app").payload == "new"


def test_the_cap_is_per_interface_so_the_app_cannot_evict_a_telegram_item() -> None:
    subject, _ = book()
    telegram = [subject.issue(OWNER, f"t{n}", digest="d", subject=f"t{n}") for n in range(5)]
    for n in range(MAX_PENDING_PER_INTERFACE + 1):
        subject.issue(APP, f"a{n}", digest="d", subject=f"a{n}", asked_in=OwnerInterface.APP)

    live = {i.item_id: i for i in subject.held("synthetic_owner")}
    assert all(t.item_id in live for t in telegram)
    assert sorted(i.payload for i in live.values() if i.asked_in is OwnerInterface.APP) == [
        f"a{n}" for n in range(1, 6)
    ]
    # And the reverse: a sixth Telegram hold evicts the oldest Telegram item only.
    subject.issue(OWNER, "t5", digest="d", subject="t5")
    now = {i.payload for i in subject.held("synthetic_owner")}
    assert "t0" not in now and {f"a{n}" for n in range(1, 6)} <= now


def test_tombstones_name_the_decider_and_answer_then_expire_with_the_item_plus_one_ttl() -> None:
    subject, clock = book()
    taken = subject.issue(OWNER, "p", digest="d", subject="s1")
    tapped = subject.issue(OWNER, "q", digest="d", subject="s2")
    declined = subject.issue(OWNER, "r", digest="d", subject="s3")
    subject.take("synthetic_owner", taken.item_id, "d", decider="app")
    subject.redeem(OWNER, tapped.code)
    subject.redeem(OWNER, declined.code, answer="no")

    first = subject.decided("synthetic_owner", taken.item_id)
    assert first is not None and (first.decider, first.answer) == ("app", "yes")
    second = subject.decided("synthetic_owner", tapped.item_id)
    assert second is not None and (second.decider, second.answer) == ("telegram", "yes")
    third = subject.decided("synthetic_owner", declined.item_id)
    assert third is not None and third.answer == "no"
    assert subject.decided("synthetic_other", taken.item_id) is None

    clock.advance(timedelta(minutes=19, seconds=59))  # the item's life (10) plus one TTL (10)
    assert subject.decided("synthetic_owner", taken.item_id) is not None
    clock.advance(timedelta(seconds=2))
    assert subject.decided("synthetic_owner", taken.item_id) is None
    # A new book (a restart) knows nothing.
    fresh, _ = book()
    assert fresh.decided("synthetic_owner", taken.item_id) is None


def test_tombstones_are_capped_at_a_thousand_oldest_dropped_first() -> None:
    subject, _ = book()
    ids = []
    for n in range(1_002):
        issued = subject.issue(OWNER, "p", digest="d", subject=f"s{n}")
        subject.take("synthetic_owner", issued.item_id, "d", decider="app")
        ids.append(issued.item_id)

    assert subject.decided("synthetic_owner", ids[0]) is None
    assert subject.decided("synthetic_owner", ids[1]) is None
    assert subject.decided("synthetic_owner", ids[2]) is not None


def test_discard_drops_an_item_without_a_tombstone_and_purge_follows_its_verdict() -> None:
    subject, _ = book()
    a = subject.issue(OWNER, "a", digest="d", subject="sa")
    b = subject.issue(OWNER, "b", digest="d", subject="sb")
    c = subject.issue(OWNER, "c", digest="d", subject="sc")

    assert subject.discard("synthetic_owner", a.item_id, "d") is True
    assert subject.discard("synthetic_owner", a.item_id, "d") is False
    assert subject.discard("synthetic_other", b.item_id, "d") is False
    assert subject.decided("synthetic_owner", a.item_id) is None

    assert subject.purge("synthetic_owner", lambda item: item.payload == "b") == 1
    assert [i.payload for i in subject.held("synthetic_owner")] == ["c"]
    assert category(OWNER, b.code, subject) is ErrorCategory.PERMISSION_DENIED
    assert subject.redeem(OWNER, c.code).payload == "c"


def test_purge_leaves_an_item_that_was_replaced_while_the_verdict_ran() -> None:
    subject, _ = book()
    subject.issue(OWNER, "old", digest="d1", subject="s")

    def verdict(item: HeldItem[str]) -> bool:
        subject.issue(OWNER, "new", digest="d2", subject="s")  # the same change, proposed again
        return True

    assert subject.purge("synthetic_owner", verdict) == 0
    assert [i.payload for i in subject.held("synthetic_owner")] == ["new"]


def test_an_expired_item_is_not_listed_and_take_says_expired() -> None:
    subject, clock = book()
    issued = subject.issue(OWNER, "p", digest="d", subject="s")
    clock.advance(timedelta(minutes=10))

    assert subject.held("synthetic_owner") == ()
    with pytest.raises(PaError) as caught:
        subject.take("synthetic_owner", issued.item_id, "d", decider="app")
    assert caught.value.category is ErrorCategory.APPROVAL_EXPIRED


def test_five_wrong_typed_codes_void_app_held_items_too() -> None:
    subject, _ = book()
    app = subject.issue(APP, "p", digest="d", subject="s", asked_in=OwnerInterface.APP)
    for _ in range(MAX_WRONG_ATTEMPTS):
        category(OWNER, "ZZZZ-ZZZZ", subject)

    assert subject.held("synthetic_owner") == ()
    with pytest.raises(PaError):
        subject.take("synthetic_owner", app.item_id, "d", decider="app")


def race(first: object, second: object) -> None:
    """Run two callables together behind a barrier and wait for both."""
    barrier = threading.Barrier(2)

    def gated(fn: object) -> None:
        barrier.wait()
        assert callable(fn)
        fn()

    threads = [threading.Thread(target=gated, args=(fn,)) for fn in (first, second)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


def test_a_redeem_and_a_take_race_has_one_winner_every_round() -> None:
    for _ in range(50):
        subject, _ = book()
        issued = subject.issue(OWNER, "p", digest="d", subject="s")
        wins: list[str] = []

        def tap(
            subject: ConfirmationBook[str] = subject,
            code: str = issued.code,
            wins: list[str] = wins,
        ) -> None:
            try:
                subject.redeem(OWNER, code, count_wrong=False)
                wins.append("redeem")
            except PaError:
                pass

        def app(
            subject: ConfirmationBook[str] = subject,
            item_id: str = issued.item_id,
            wins: list[str] = wins,
        ) -> None:
            try:
                subject.take("synthetic_owner", item_id, "d", decider="app")
                wins.append("take")
            except PaError:
                pass

        race(tap, app)
        assert len(wins) == 1


def test_two_takes_race_has_one_winner_every_round() -> None:
    for _ in range(50):
        subject, _ = book()
        issued = subject.issue(OWNER, "p", digest="d", subject="s")
        wins: list[int] = []

        def take(
            n: int,
            subject: ConfirmationBook[str] = subject,
            item_id: str = issued.item_id,
            wins: list[int] = wins,
        ) -> None:
            try:
                subject.take("synthetic_owner", item_id, "d", decider="app")
                wins.append(n)
            except PaError:
                pass

        race(lambda: take(1), lambda: take(2))
        assert len(wins) == 1
