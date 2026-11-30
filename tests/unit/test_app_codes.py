"""H1b-C: the app confirmation code store (`pa.appserver.codes`; AD-38 R5.1, S2, S4, S11).

The code is six characters, lives two minutes, is used once, is bound to a session, a subject and
a digest, and is budgeted and audited. Every test injects the clock and the code source; none
reads the system clock. Synthetic data only.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest

from pa.actions.approvals import InterfaceCodeProof, ProofVia
from pa.appserver.codes import (
    CODE_ALPHABET,
    CODE_LENGTH,
    AnsweredRecords,
    AppCodes,
    CodeReason,
    CodeRefused,
    new_code,
    session_key,
)
from pa.core.clock import VirtualClock
from pa.core.models import OwnerInterface
from pa.ops.logging import ACTIVITY_LOGGER

APP = OwnerInterface.APP
TERMINAL = OwnerInterface.TERMINAL
START = datetime(2026, 11, 24, 9, 0, tzinfo=UTC)
A = session_key("token_a")
B = session_key("token_b")
DIGEST = "sha256:" + "ab" * 32
OTHER_DIGEST = "sha256:" + "cd" * 32
TEN_MINUTES = timedelta(minutes=10)


def source(*codes: str) -> object:
    """A code source that answers the given codes in order, then repeats the last."""
    queue = list(codes)

    def draw() -> str:
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return draw


@pytest.fixture
def clock() -> VirtualClock:
    return VirtualClock(START)


def store(clock: VirtualClock, *codes: str) -> AppCodes:
    return AppCodes(clock, code_source=source(*codes) if codes else new_code)  # type: ignore[arg-type]  # a test double


def mint(
    codes: AppCodes,
    clock: VirtualClock,
    session: str = A,
    subject: str = "cnf_x",
    digest: str = DIGEST,
    *,
    interface: OwnerInterface = APP,
    window: timedelta = TEN_MINUTES,
) -> str:
    return codes.mint(
        session, subject, digest, interface=interface, subject_expires_at=clock.now() + window
    ).code


@pytest.fixture
def activity(caplog: pytest.LogCaptureFixture) -> Iterator[list[str]]:
    caplog.set_level(logging.DEBUG)
    lines: list[str] = []

    def collected() -> list[str]:
        lines[:] = [r.getMessage() for r in caplog.records if r.name == ACTIVITY_LOGGER]
        return lines

    yield collected  # type: ignore[misc]  # a callable standing in for the list


def refused(codes: AppCodes, **spend: object) -> CodeReason:
    with pytest.raises(CodeRefused) as caught:
        codes.spend(**spend)  # type: ignore[arg-type]
    return caught.value.reason


def spend(
    session: str = A,
    subject: str = "cnf_x",
    digest: str = DIGEST,
    typed: str = "ABCDEF",
    interface: OwnerInterface = APP,
) -> dict[str, object]:
    return {
        "session": session,
        "subject": subject,
        "digest": digest,
        "typed": typed,
        "interface": interface,
    }


# --- the code itself ---------------------------------------------------------------------------


def test_a_code_is_six_characters_of_the_alphabet_shown_in_two_halves(clock: VirtualClock) -> None:
    codes = store(clock, "K7Q4MZ")

    shown = mint(codes, clock)

    assert shown == "K7Q-4MZ"
    assert CODE_LENGTH == 6 and set("K7Q4MZ") <= set(CODE_ALPHABET)
    assert not set("0O1IL") & set(CODE_ALPHABET)


def test_the_default_source_draws_only_from_the_alphabet() -> None:
    for _ in range(400):
        drawn = new_code()
        assert len(drawn) == CODE_LENGTH and set(drawn) <= set(CODE_ALPHABET)


def test_case_spaces_and_hyphens_do_not_matter_when_typing_it_back(clock: VirtualClock) -> None:
    codes = store(clock, "K7Q4MZ")
    mint(codes, clock)

    done = codes.spend(**spend(typed=" k7q - 4mZ "))  # type: ignore[arg-type]

    assert isinstance(done.proof, InterfaceCodeProof)
    assert (done.proof.subject, done.proof.digest, done.proof.interface) == ("cnf_x", DIGEST, APP)


def test_the_code_is_used_once(clock: VirtualClock) -> None:
    codes = store(clock, "K7Q4MZ")
    mint(codes, clock)
    done = codes.spend(**spend(typed="K7Q4MZ"))  # type: ignore[arg-type]
    codes.finalise(done)

    assert refused(codes, **spend(typed="K7Q4MZ")) is CodeReason.NONE


# --- life: two minutes, or the subject's own window --------------------------------------------


def test_at_exactly_two_minutes_the_code_is_expired_and_purged_and_a_new_one_works(
    clock: VirtualClock, activity: object
) -> None:
    codes = store(clock, "K7Q4MZ", "ZZZ222")
    shown = codes.mint(
        A, "cnf_x", DIGEST, interface=APP, subject_expires_at=clock.now() + TEN_MINUTES
    )
    assert shown.expires_at == clock.now() + timedelta(minutes=2)
    clock.advance(timedelta(minutes=2) - timedelta(seconds=1))
    live = codes.spend(**spend(typed="K7Q4MZ"))  # type: ignore[arg-type]
    codes.release(live)  # put it back: it is still live a second before the end

    clock.advance(timedelta(seconds=1))
    assert refused(codes, **spend(typed="K7Q4MZ")) is CodeReason.EXPIRED
    assert refused(codes, **spend(typed="K7Q4MZ")) is CodeReason.NONE  # purged, not reusable

    mint(codes, clock)
    assert codes.spend(**spend(typed="ZZZ222")).proof.subject == "cnf_x"  # type: ignore[arg-type]


def test_a_code_asked_a_minute_before_its_subject_ends_lives_one_minute(
    clock: VirtualClock,
) -> None:
    codes = store(clock, "K7Q4MZ")

    shown = codes.mint(
        A, "cnf_x", DIGEST, interface=APP, subject_expires_at=clock.now() + timedelta(minutes=1)
    )

    assert shown.expires_at == clock.now() + timedelta(minutes=1)


def test_a_subject_that_has_already_ended_gets_no_code(clock: VirtualClock) -> None:
    codes = store(clock, "K7Q4MZ")

    with pytest.raises(CodeRefused) as caught:
        codes.mint(A, "cnf_x", DIGEST, interface=APP, subject_expires_at=clock.now())

    assert caught.value.reason is CodeReason.EXPIRED


# --- binding: session, subject, digest, interface ----------------------------------------------


def test_a_code_typed_in_another_session_is_wrong_and_the_owners_code_still_works(
    clock: VirtualClock,
) -> None:
    codes = store(clock, "K7Q4MZ")
    mint(codes, clock, A)

    assert refused(codes, **spend(session=B, typed="K7Q4MZ")) is CodeReason.NONE

    assert codes.spend(**spend(session=A, typed="K7Q4MZ")).proof.interface is APP  # type: ignore[arg-type]


def test_a_code_for_another_subject_is_wrong_and_its_own_subject_still_works(
    clock: VirtualClock,
) -> None:
    codes = store(clock, "K7Q4MZ")
    mint(codes, clock, subject="cnf_x")

    assert refused(codes, **spend(subject="cnf_y", typed="K7Q4MZ")) is CodeReason.NONE

    assert codes.spend(**spend(subject="cnf_x", typed="K7Q4MZ")).proof.subject == "cnf_x"  # type: ignore[arg-type]


def test_a_code_for_a_digest_that_changed_is_a_hash_mismatch_and_is_purged(
    clock: VirtualClock,
) -> None:
    codes = store(clock, "K7Q4MZ")
    mint(codes, clock)

    assert refused(codes, **spend(digest=OTHER_DIGEST, typed="K7Q4MZ")) is CodeReason.HASH_MISMATCH
    assert refused(codes, **spend(typed="K7Q4MZ")) is CodeReason.NONE


def test_a_code_of_one_interface_never_works_for_the_other(clock: VirtualClock) -> None:
    codes = store(clock, "K7Q4MZ")
    mint(codes, clock, interface=APP)

    assert refused(codes, **spend(typed="K7Q4MZ", interface=TERMINAL)) is CodeReason.NONE

    assert codes.spend(**spend(typed="K7Q4MZ", interface=APP)).proof.interface is APP  # type: ignore[arg-type]


def test_a_tap_proof_names_the_subject_digest_and_interface_and_holds_no_code() -> None:
    proof = AppCodes.tap_proof("act_1", DIGEST, TERMINAL)

    assert proof == InterfaceCodeProof("act_1", DIGEST, TERMINAL, via=ProofVia.TAP)


def test_a_spent_codes_proof_is_via_code_and_a_taps_is_via_tap(clock: VirtualClock) -> None:
    codes = store(clock, "K7Q4MZ")
    mint(codes, clock)

    spent = codes.spend(**spend(typed="K7Q4MZ"))  # type: ignore[arg-type]

    assert spent.proof.via is ProofVia.CODE
    assert AppCodes.tap_proof("cnf_x", DIGEST, APP).via is ProofVia.TAP


def test_a_mint_while_the_code_is_reserved_is_refused_and_replaces_nothing(
    clock: VirtualClock,
) -> None:
    codes = store(clock, "K7Q4MZ", "ZZZ222")
    mint(codes, clock)
    first = codes.spend(**spend(typed="K7Q4MZ"))  # type: ignore[arg-type]

    with pytest.raises(CodeRefused) as caught:
        mint(codes, clock)
    assert caught.value.reason is CodeReason.RESERVED

    codes.release(first)  # the original is still the live code, untouched
    assert codes.spend(**spend(typed="K7Q4MZ")).proof.subject == "cnf_x"  # type: ignore[arg-type]


def test_a_late_finalise_or_release_never_touches_a_code_minted_again(
    clock: VirtualClock,
) -> None:
    codes = store(clock, "K7Q4MZ", "ZZZ222")
    mint(codes, clock)
    old = codes.spend(**spend(typed="K7Q4MZ"))  # type: ignore[arg-type]
    clock.advance(timedelta(minutes=3))  # it expired while the decision ran
    mint(codes, clock)  # a new code for the same subject

    codes.finalise(old)  # the late caller: the new code is not burnt
    codes.release(old)

    assert codes.spend(**spend(typed="ZZZ222")).proof.subject == "cnf_x"  # type: ignore[arg-type]


# --- wrong tries, budget, audit ----------------------------------------------------------------


def test_the_third_wrong_try_purges_the_code_and_another_session_does_not_count(
    clock: VirtualClock, activity: object
) -> None:
    codes = store(clock, "K7Q4MZ")
    mint(codes, clock, A)

    assert refused(codes, **spend(session=B, typed="WRONG2")) is CodeReason.NONE  # B's own try
    assert refused(codes, **spend(typed="AAAAAA")) is CodeReason.WRONG
    assert refused(codes, **spend(typed="BBBBBB")) is CodeReason.WRONG
    # B's tries and A's first two: A's code is still there, the third wrong one purges it.
    assert refused(codes, **spend(typed="CCCCCC")) is CodeReason.WRONG
    assert refused(codes, **spend(typed="K7Q4MZ")) is CodeReason.NONE


def test_a_wrong_try_in_another_session_does_not_count_against_the_owners_code(
    clock: VirtualClock,
) -> None:
    codes = store(clock, "K7Q4MZ")
    mint(codes, clock, A)
    for _ in range(3):
        assert refused(codes, **spend(session=B, typed="K7Q4MZ")) is CodeReason.NONE

    assert codes.spend(**spend(session=A, typed="K7Q4MZ")).proof.subject == "cnf_x"  # type: ignore[arg-type]


def test_every_refusal_writes_one_content_free_line(clock: VirtualClock, activity: object) -> None:
    codes = store(clock, "K7Q4MZ")
    mint(codes, clock)
    refused(codes, **spend(typed="AAAAAA"))
    refused(codes, **spend(digest=OTHER_DIGEST, typed="K7Q4MZ"))
    refused(codes, **spend(typed="K7Q4MZ"))

    lines = activity()  # type: ignore[operator]
    assert [line.split("code=")[1] for line in lines if "area=app_code" in line] == [
        "wrong",
        "hash_mismatch",
        "none",
    ]
    text = "\n".join(lines)
    for secret in ("K7Q4MZ", "AAAAAA", DIGEST, OTHER_DIGEST, A, "cnf_x"):
        assert secret not in text


def test_nine_failures_in_ten_minutes_across_codes_give_code_rate_until_the_window_passes(
    clock: VirtualClock,
) -> None:
    codes = store(clock, "K7Q4MZ")
    for subject in ("cnf_1", "cnf_2", "cnf_3"):
        mint(codes, clock, subject=subject)
        for _ in range(3):
            assert refused(codes, **spend(subject=subject, typed="AAAAAA")) is CodeReason.WRONG
    mint(codes, clock, subject="cnf_4")

    # Even the right code is refused now: the session is out of tries.
    assert refused(codes, **spend(subject="cnf_4", typed="K7Q4MZ")) is CodeReason.RATE
    clock.advance(TEN_MINUTES)  # the window passes (the code expired too, so ask again)
    mint(codes, clock, subject="cnf_4")
    assert codes.spend(**spend(subject="cnf_4", typed="K7Q4MZ")).proof.subject == "cnf_4"  # type: ignore[arg-type]


def test_a_session_that_never_got_a_code_is_budgeted_too(clock: VirtualClock) -> None:
    codes = store(clock, "K7Q4MZ")
    for _ in range(9):
        assert refused(codes, **spend(subject="cnf_none", typed="AAAAAA")) is CodeReason.NONE

    assert refused(codes, **spend(subject="cnf_none", typed="AAAAAA")) is CodeReason.RATE


def test_another_session_is_not_locked_by_a_guessing_session(clock: VirtualClock) -> None:
    codes = store(clock, "K7Q4MZ")
    for _ in range(9):
        refused(codes, **spend(session=B, subject="cnf_none", typed="AAAAAA"))
    mint(codes, clock, A)

    assert codes.spend(**spend(session=A, typed="K7Q4MZ")).proof.subject == "cnf_x"  # type: ignore[arg-type]


# --- limits on minting -------------------------------------------------------------------------


def test_a_sixth_live_code_is_refused_and_a_replaced_one_does_not_count(
    clock: VirtualClock,
) -> None:
    codes = store(clock, "K7Q4MZ", "ZZZ222", "MMM333", "PPP444", "RRR555", "SSS666", "TTT777")
    for n in range(5):
        mint(codes, clock, subject=f"cnf_{n}")

    with pytest.raises(CodeRefused) as caught:
        mint(codes, clock, subject="cnf_5")
    assert caught.value.reason is CodeReason.TOO_MANY
    mint(codes, clock, subject="cnf_0")  # a new code for a subject that has one: replaced


def test_an_eleventh_code_in_ten_minutes_is_code_rate(clock: VirtualClock) -> None:
    codes = store(clock, "K7Q4MZ")
    for _ in range(10):
        mint(codes, clock)

    with pytest.raises(CodeRefused) as caught:
        mint(codes, clock)
    assert caught.value.reason is CodeReason.RATE
    clock.advance(TEN_MINUTES)
    mint(codes, clock)  # the window passed


def test_a_second_code_for_the_same_subject_replaces_the_first(clock: VirtualClock) -> None:
    codes = store(clock, "K7Q4MZ", "ZZZ222")
    mint(codes, clock)
    mint(codes, clock)

    assert refused(codes, **spend(typed="K7Q4MZ")) is CodeReason.WRONG
    assert codes.spend(**spend(typed="ZZZ222")).proof.subject == "cnf_x"  # type: ignore[arg-type]


def test_expired_entries_are_swept_on_mint_and_do_not_count_as_live(clock: VirtualClock) -> None:
    codes = store(clock, "K7Q4MZ")
    for n in range(5):
        mint(codes, clock, subject=f"cnf_{n}")
    clock.advance(timedelta(minutes=3))

    mint(codes, clock, subject="cnf_new")

    assert codes.live(A) == 1


# --- reservation -------------------------------------------------------------------------------


def test_a_spent_code_is_reserved_finalised_on_a_decision_and_released_on_a_busy_store(
    clock: VirtualClock,
) -> None:
    codes = store(clock, "K7Q4MZ")
    mint(codes, clock)
    first = codes.spend(**spend(typed="K7Q4MZ"))  # type: ignore[arg-type]

    assert refused(codes, **spend(typed="K7Q4MZ")) is CodeReason.RESERVED
    codes.release(first)  # an infrastructure failure: the code is usable again
    second = codes.spend(**spend(typed="K7Q4MZ"))  # type: ignore[arg-type]
    codes.finalise(second)  # a definitive outcome: gone
    assert refused(codes, **spend(typed="K7Q4MZ")) is CodeReason.NONE


# --- purges ------------------------------------------------------------------------------------


def test_a_subject_purge_drops_every_sessions_code_for_it_and_no_other(
    clock: VirtualClock,
) -> None:
    codes = store(clock, "K7Q4MZ")
    mint(codes, clock, A, "cnf_x")
    mint(codes, clock, B, "cnf_x")
    mint(codes, clock, A, "cnf_y")

    codes.purge_subjects(["cnf_x"])

    assert refused(codes, **spend(session=A, subject="cnf_x", typed="K7Q4MZ")) is CodeReason.NONE
    assert refused(codes, **spend(session=B, subject="cnf_x", typed="K7Q4MZ")) is CodeReason.NONE
    assert codes.spend(**spend(session=A, subject="cnf_y", typed="K7Q4MZ")).proof.subject == "cnf_y"  # type: ignore[arg-type]


def test_sign_out_forgets_the_sessions_codes(clock: VirtualClock) -> None:
    codes = store(clock, "K7Q4MZ")
    mint(codes, clock, A)
    mint(codes, clock, B)

    codes.forget_session(A)

    assert codes.live(A) == 0 and codes.live(B) == 1


def test_no_repr_shows_a_code_a_hash_or_a_session(clock: VirtualClock) -> None:
    import hashlib

    codes = store(clock, "K7Q4MZ")
    mint(codes, clock)
    done = codes.spend(**spend(typed="K7Q4MZ"))  # type: ignore[arg-type]
    text = "\n".join([repr(codes), repr(done), *[repr(e) for e in codes.entries()]])
    code_hash = hashlib.sha256(b"K7Q4MZ").hexdigest()

    for secret in ("K7Q4MZ", "K7Q-4MZ", A, DIGEST, code_hash):
        assert secret not in text
    assert str(hashlib.sha256(b"K7Q4MZ").digest()) not in text


# --- the answered records ----------------------------------------------------------------------


def test_answered_records_keep_the_outcome_only_and_answer_the_same_answer(
    clock: VirtualClock,
) -> None:
    records = AnsweredRecords(clock)
    records.put(A, "cnf_x", "yes", "done")

    assert records.get(A, "cnf_x", "yes") == "done"
    assert records.get(A, "cnf_x", "no") is None
    assert records.other_answer(A, "cnf_x", "no") is True
    assert records.other_answer(A, "cnf_x", "yes") is False
    assert records.get(B, "cnf_x", "yes") is None


def test_answered_records_cap_per_session_and_in_total_and_expire_after_a_day(
    clock: VirtualClock,
) -> None:
    records = AnsweredRecords(clock, per_session=5, total=8)
    for n in range(7):
        records.put(A, f"cnf_{n}", "yes", "done")
    assert len(records) == 5 and records.get(A, "cnf_0", "yes") is None
    assert records.get(A, "cnf_6", "yes") == "done"
    for n in range(4):
        records.put(B, f"cnf_b{n}", "yes", "done")
    assert len(records) == 8  # 5 of A, then B's four pushed the oldest of all out
    assert records.get(A, "cnf_2", "yes") is None

    clock.advance(timedelta(hours=24))
    assert records.get(B, "cnf_b3", "yes") is None


def test_answered_records_forget_a_session(clock: VirtualClock) -> None:
    records = AnsweredRecords(clock)
    records.put(A, "cnf_x", "yes", "done")
    records.put(B, "cnf_x", "yes", "done")

    records.forget_session(A)

    assert records.get(A, "cnf_x", "yes") is None and records.get(B, "cnf_x", "yes") == "done"
