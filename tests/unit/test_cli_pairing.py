"""Pairing approval at the keyboard (acceptance 4, part 1): the rules of the pending list and the
screens of design spec 4g.

A third party never becomes the owner without the local approval: asking only creates a pending
row, and `approve` binds only after an explicit yes on this computer.
"""

# ruff: noqa: RUF001 - the en dash is the design spec's "skipped" marker, asserted as drawn
from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from tests.cli_support import NOW, assert_snapshot, make_ui

from pa.cli.pairing import (
    GROUP_REPLY,
    MAX_PENDING,
    PENDING_TTL,
    PendingPairings,
    PendingRequest,
    RegisterOutcome,
    pairing_approve,
    pairing_list,
    request_reply,
)
from pa.core.results import ErrorCategory, PaError


def ask(book: PendingPairings, user: int, now: datetime = NOW, **kw: object):  # type: ignore[no-untyped-def]
    fields: dict[str, object] = {"chat_type": "private", "is_bot": False}
    fields.update(kw)
    return book.register(user_id=user, now=now, **fields)  # type: ignore[arg-type]


def codes() -> object:
    it = iter(["K7Q2M9", "Ab3dE9".upper(), "ZZ2222", "YY3333", "XX4444", "WW5555"])
    return lambda: next(it)


def test_a_private_request_is_recorded_with_a_code_and_listed_newest_first() -> None:
    book = PendingPairings(make_code=codes())  # type: ignore[arg-type]
    outcome, first = ask(book, 1234564821, NOW - timedelta(minutes=12))
    assert outcome is RegisterOutcome.RECORDED and first is not None
    _, second = ask(book, 5551231157, NOW - timedelta(minutes=4))
    assert [r.code for r in book.pending(NOW)] == [second.code, first.code]  # type: ignore[union-attr]
    assert first.expires_at == first.asked_at + PENDING_TTL


def test_a_group_a_bot_or_a_bad_id_is_not_recorded() -> None:
    book = PendingPairings(make_code=codes())  # type: ignore[arg-type]
    assert ask(book, 99999, chat_type="group")[0] is RegisterOutcome.NOT_PRIVATE
    assert ask(book, 99999, chat_type="supergroup")[0] is RegisterOutcome.NOT_PRIVATE
    assert ask(book, 99999, is_bot=True)[0] is RegisterOutcome.FROM_BOT
    for bad in (0, -5, "1234", None, True):
        assert ask(book, bad)[0] is RegisterOutcome.INVALID  # type: ignore[arg-type]
    assert book.pending(NOW) == []
    assert "private chat" in GROUP_REPLY


def test_asking_twice_returns_the_same_code_and_does_not_fill_the_list() -> None:
    book = PendingPairings(make_code=codes())  # type: ignore[arg-type]
    _, first = ask(book, 1234564821)
    outcome, again = ask(book, 1234564821, NOW + timedelta(minutes=1))
    assert outcome is RegisterOutcome.ALREADY_PENDING and again == first
    assert len(book.pending(NOW)) == 1


def test_a_request_expires_after_one_hour() -> None:
    book = PendingPairings(make_code=codes())  # type: ignore[arg-type]
    ask(book, 1234564821)
    assert len(book.pending(NOW + PENDING_TTL - timedelta(seconds=1))) == 1
    assert book.pending(NOW + PENDING_TTL) == []


def test_a_fourth_request_drops_the_oldest() -> None:
    book = PendingPairings(make_code=codes())  # type: ignore[arg-type]
    first = ask(book, 1000000001, NOW - timedelta(minutes=30))[1]
    for offset, user in enumerate((1000000002, 1000000003, 1000000004), start=1):
        ask(book, user, NOW - timedelta(minutes=30 - offset))
    pending = book.pending(NOW)
    assert len(pending) == MAX_PENDING and first not in pending
    assert {r.user_id for r in pending} == {1000000002, 1000000003, 1000000004}


def test_codes_are_unique_and_from_the_unambiguous_alphabet() -> None:
    book = PendingPairings()
    seen = set()
    for user in range(1, 200):
        book = PendingPairings()
        code = ask(book, 1000000000 + user)[1].code  # type: ignore[union-attr]
        seen.add(code)
        assert len(code) == 6 and not set(code) & set("01OI")
    assert len(seen) > 150


def test_storage_round_trip_and_damage_tolerance() -> None:
    book = PendingPairings(make_code=codes())  # type: ignore[arg-type]
    ask(book, 1234564821)
    again = PendingPairings.from_json(book.to_json())
    assert again.pending(NOW) == book.pending(NOW)
    for damaged in (
        None,
        "",
        "not json",
        "{}",
        '[{"code": 1}]',
        '[{"code":"A","user_id":"x","asked_at":"y"}]',
    ):
        assert PendingPairings.from_json(damaged).pending(NOW) == []
    naive = '[{"code":"K7Q2M9","user_id":5,"asked_at":"2026-10-28T13:00:00"}]'
    assert PendingPairings.from_json(naive).pending(NOW) == []  # an unaware time is not trusted


def test_the_request_reply_and_repr_do_not_leak_the_account() -> None:
    assert "K7Q2M9" in request_reply("K7Q2M9") and "1 hour" in request_reply("K7Q2M9")
    assert "1234564821" not in repr(PendingRequest("K7Q2M9", 1234564821, NOW))


# --- the screens --------------------------------------------------------------------------


class FakeBackend:
    def __init__(self, book: PendingPairings, bound: int | None = None, fail: bool = False) -> None:
        self.book = book
        self.bound = bound
        self.fail = fail
        self.approved: list[tuple[int, bool]] = []
        self.bot_username: str | None = "john_example_bot"

    def pending(self, now: datetime) -> list[PendingRequest]:
        return self.book.pending(now)

    def bound_user(self) -> int | None:
        return self.bound

    def approve(self, request: PendingRequest, *, replace: bool, now: datetime) -> None:
        if self.fail:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "no secret store")
        self.approved.append((request.user_id, replace))
        self.bound = request.user_id
        self.book.remove(request)


def two_requests() -> PendingPairings:
    book = PendingPairings(make_code=codes())  # type: ignore[arg-type]
    ask(book, 1234564821, NOW - timedelta(minutes=4))
    ask(book, 5551231157, NOW - timedelta(minutes=12))
    return book


LIST_80 = """\
Pairing requests · private chats with @john_example_bot

  Telegram   Asked       Expires
  •••••4821  4 min ago   in 56 min
  •••••1157  12 min ago  in 48 min

Approve only your own request: the one you sent a moment ago (see Asked).
Type the code the bot sent to your own Telegram.
To approve it: john pairing approve and then the code
Requests you do not recognise expire on their own after 1 hour.
"""


def test_list_is_the_spec_mockup_and_masks_the_account() -> None:
    ui, buffer = make_ui()
    code, rows = pairing_list(ui, FakeBackend(two_requests()), NOW)
    out = buffer.getvalue()
    assert code == 0 and out == LIST_80
    assert "1234564821" not in out and "5551231157" not in out
    assert rows[0]["telegram"] == "•••••4821"
    for profile in ("plain80", "ascii80", "plain60"):
        ui, buffer = make_ui(profile)
        pairing_list(ui, FakeBackend(two_requests()), NOW)
        assert_snapshot("pairing_list", buffer.getvalue(), profile)


def test_list_empty_says_how_to_ask() -> None:
    ui, buffer = make_ui()
    pairing_list(ui, FakeBackend(PendingPairings()), NOW)
    assert buffer.getvalue().splitlines()[2:] == [
        "– No pairing requests.",
        "  → In a private chat with @john_example_bot, send /start from your own account,",
        "    then run this again.",
    ]


def test_list_json_has_the_masked_account_and_times() -> None:
    ui, _ = make_ui()
    _, rows = pairing_list(ui, FakeBackend(two_requests()), NOW, as_json=True)
    assert set(rows[0]) == {"telegram", "asked_at", "expires_at"}  # never a code


def approve(
    backend: FakeBackend,
    code: str,
    *,
    answers: list[str] | None = None,
    yes: bool = False,
    replace: bool = False,
    tty: bool = True,
) -> tuple[int, str, list[str]]:
    ui, buffer = make_ui()
    prompts: list[str] = []
    queue = list(answers or [])

    def read(prompt: str) -> str:
        prompts.append(prompt)
        return queue.pop(0)

    return (
        pairing_approve(ui, backend, code, NOW, replace=replace, yes=yes, read=read, tty=tty),
        buffer.getvalue(),
        prompts,
    )


def test_approve_asks_with_no_as_default_names_the_account_and_binds_on_yes() -> None:
    backend = FakeBackend(two_requests())
    code, out, prompts = approve(backend, "k7q2m9", answers=["y"])
    assert code == 0 and backend.approved == [(1234564821, False)]
    assert out == (
        "Bind •••••4821 as the owner of @john_example_bot?\n"
        "Only say yes if you sent this request yourself, 4 min ago.\n"
        "✓ Paired. •••••4821 can now control John AI from Telegram.\n"
        "  → Send /status to @john_example_bot to try it.\n"
    )
    assert prompts == ["Approve it? [y/N]: "]


@pytest.mark.parametrize("answer", ["", "n", "no", "maybe", " "])
def test_anything_but_yes_pairs_nothing(answer: str) -> None:
    backend = FakeBackend(two_requests())
    code, out, _ = approve(backend, "K7Q2M9", answers=[answer])
    assert code == 1 and backend.approved == [] and "Nothing was paired." in out


def test_without_a_terminal_and_without_yes_the_question_is_not_guessed() -> None:
    backend = FakeBackend(two_requests())
    code, out, _ = approve(backend, "K7Q2M9", tty=False)
    assert code == 1 and backend.approved == []
    assert out == "✗ This needs a yes or no from you.\n  → Run it in a terminal, or add --yes.\n"


def test_yes_skips_only_the_question() -> None:
    backend = FakeBackend(two_requests())
    code, out, _ = approve(backend, "K7Q2M9", yes=True, tty=False)
    assert code == 0 and backend.approved == [(1234564821, False)] and "Paired." in out
    unknown = FakeBackend(two_requests())
    assert approve(unknown, "NOPE00", yes=True, tty=False)[0] == 1 and unknown.approved == []


def test_an_unknown_or_expired_code_gives_the_same_answer() -> None:
    backend = FakeBackend(two_requests())
    _, unknown, _ = approve(backend, "ZZ9999")
    assert unknown == (
        "✗ No pairing request with code ZZ9999. It may have expired (they last 1 hour).\n"
        "  → john pairing list shows the open requests.\n"
    )
    old = PendingPairings([PendingRequest("OLD111", 1234564821, NOW - timedelta(hours=2))])
    _, expired, _ = approve(FakeBackend(old), "OLD111")
    assert expired == unknown.replace("ZZ9999", "OLD111")


def test_a_paired_owner_blocks_another_account_without_replace() -> None:
    backend = FakeBackend(two_requests(), bound=7770009034)
    code, out, _ = approve(backend, "K7Q2M9")
    assert code == 1 and backend.approved == []
    assert out == (
        "✗ John AI is already paired with •••••9034.\n"
        "  Approving another account would change who controls John AI.\n"
        "  → To replace it: john pairing approve K7Q2M9 --replace\n"
    )
    code, out, _ = approve(backend, "K7Q2M9", replace=True, answers=["n"])
    assert code == 1 and backend.approved == []  # --replace still asks
    code, _, _ = approve(backend, "K7Q2M9", replace=True, answers=["y"])
    assert code == 0 and backend.approved == [(1234564821, True)]


def test_approving_the_account_that_is_already_paired_changes_nothing() -> None:
    backend = FakeBackend(two_requests(), bound=1234564821)
    code, out, _ = approve(backend, "K7Q2M9")
    assert code == 0 and backend.approved == [] and "Already paired" in out


def test_a_storage_failure_is_a_clean_error() -> None:
    backend = FakeBackend(two_requests(), fail=True)
    code, out, _ = approve(backend, "K7Q2M9", yes=True)
    assert (
        code == 1 and "The pairing was not saved. John AI could not reach the secret store." in out
    )
    assert "→ john doctor checks it." in out and "no secret store" not in out


def test_a_third_party_cannot_approve_by_knowing_the_code_from_text() -> None:
    """Only the local command binds: registering and listing never do."""
    book = two_requests()
    backend = FakeBackend(book)
    ask(book, 9990001111)  # a stranger asks: one more pending row, nothing more
    pairing_list(make_ui()[0], backend, NOW)
    assert backend.bound is None and backend.approved == []
