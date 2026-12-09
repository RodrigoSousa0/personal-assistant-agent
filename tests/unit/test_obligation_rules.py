"""D4.3: the pure create-or-link decision rules, with no database (acceptance 4-6, 8, 10, 11)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from pa.core.clock import ensure_utc
from pa.core.ids import ConnectionId, EventId, ObligationId, OwnerId
from pa.core.models import (
    CLOSURE_FOR_KIND,
    EvidenceRef,
    LinkAuthor,
    LinkIntent,
    Obligation,
    ObligationKind,
    ObligationLinkCommand,
    ObligationState,
    TimeWindow,
    normalise_when,
)
from pa.obligations.service import Action, Decision, decide, is_open, merge_evidence, plan_link

OWNER = OwnerId("owner_a")
CONN = ConnectionId("conn_chat")
T0 = datetime(2026, 10, 24, 17, 5, tzinfo=UTC)


def evidence(n: int, start: int = 0, end: int = 5) -> EvidenceRef:
    return EvidenceRef(
        source_event_id=EventId(f"evt_{n}"),
        revision="1",
        provider_id=f"msg_{n}",
        span_start=start,
        span_end=end,
        observed_at=T0,
    )


def command(
    *,
    intent: LinkIntent = LinkIntent.UPSERT,
    when: str | None = "natal",
    state: ObligationState = ObligationState.ACTIVE,
    kind: ObligationKind = ObligationKind.TRAVEL,
    tentative: bool = True,
    title: str = "Travel home for Christmas",
    refs: tuple[EvidenceRef, ...] | None = None,
    at: datetime = T0,
    author: LinkAuthor = LinkAuthor.OTHERS,
    due: TimeWindow | None = None,
) -> ObligationLinkCommand:
    return ObligationLinkCommand(
        owner_id=OWNER,
        connection_id=CONN,
        resource_id="chat_family",
        window_id="win_1",
        intent=intent,
        kind=kind,
        state=state,
        tentative=tentative,
        title=title,
        due=due if due is not None else TimeWindow(label="Natal", uncertain=True),
        when_key=None if when is None else normalise_when(when),
        evidence=refs if refs is not None else (evidence(1),),
        requested_at=at,
        author=author,
    )


def obligation(
    cmd: ObligationLinkCommand,
    *,
    n: int = 1,
    state: ObligationState = ObligationState.ACTIVE,
    revision: int = 1,
    key: str | None = None,
) -> Obligation:
    return Obligation(
        obligation_id=ObligationId(f"obl_{n}"),
        owner_id=OWNER,
        creation_key=key or cmd.creation_key,
        kind=cmd.kind,
        title=cmd.title,
        state=state,
        due=cmd.due,
        tentative=cmd.tentative,
        evidence=cmd.evidence,
        revision=revision,
        closure=CLOSURE_FOR_KIND[cmd.kind],
        created_at=cmd.requested_at,
        updated_at=cmd.requested_at,
    )


def test_open_means_every_state_except_closed_and_cancelled() -> None:
    open_states = {s for s in ObligationState if is_open(s)}
    assert open_states == set(ObligationState) - {ObligationState.CLOSED, ObligationState.CANCELLED}


# --- UPSERT --------------------------------------------------------------------------------------


def test_an_upsert_with_nothing_similar_creates() -> None:
    assert decide(command(), None, ()) == Decision(Action.CREATE, None)


def test_the_same_key_while_open_links() -> None:
    existing = obligation(command())
    assert decide(command(), existing, (existing,)) == Decision(Action.LINK, existing)


@pytest.mark.parametrize("state", [ObligationState.CANCELLED, ObligationState.CLOSED])
def test_the_same_key_after_cancel_or_close_reopens(state: ObligationState) -> None:
    existing = obligation(command(), state=state)
    assert decide(command(), existing, ()) == Decision(Action.REOPEN, existing)


@pytest.mark.parametrize("state", [ObligationState.CANCELLED, ObligationState.CLOSED])
def test_a_proposed_only_command_does_not_reopen_a_terminal_key(state: ObligationState) -> None:
    proposed = command(state=ObligationState.PROPOSED)
    existing = obligation(proposed, state=state)
    decision = decide(proposed, existing, ())
    assert decision.action.value == "unchanged"
    assert decision.target == existing


def test_without_a_when_key_exactly_one_open_candidate_links() -> None:
    natal = obligation(command(when="natal"))
    assert decide(command(when=None), None, (natal,)) == Decision(Action.LINK, natal)


def test_without_a_when_key_two_open_candidates_are_ambiguous() -> None:
    natal, pascoa = obligation(command(when="natal")), obligation(command(when="páscoa"), n=2)
    assert decide(command(when=None), None, (natal, pascoa)) == Decision(Action.AMBIGUOUS, None)


def test_without_a_when_key_and_no_candidate_creates() -> None:
    assert decide(command(when=None), None, ()) == Decision(Action.CREATE, None)


def test_a_different_when_key_is_a_different_obligation_even_beside_one_open_candidate() -> None:
    natal = obligation(command(when="natal"))
    assert decide(command(when="páscoa"), None, (natal,)) == Decision(Action.CREATE, None)


def _day(day: int, label: str) -> TimeWindow:
    return TimeWindow(
        start_day=date(2027, 1, day),
        end_day=date(2027, 1, day),
        label=label,
        zone="Europe/Brussels",
        uncertain=False,
    )


def test_same_chat_same_resolved_day_different_quote_links() -> None:
    # One thread, two spellings of the same date: the keys differ, the due window does not.
    first = obligation(
        command(
            kind=ObligationKind.DEADLINE,
            when="15 january 2027|2027-01-15",
            due=_day(15, "15 January 2027"),
        )
    )
    again = command(
        kind=ObligationKind.DEADLINE,
        when="january 15, 2027|2027-01-15",
        due=_day(15, "January 15, 2027"),
    )
    assert decide(again, None, (first,)) == Decision(Action.LINK, first)


def test_same_chat_two_matching_days_is_not_linked_blindly() -> None:
    one = obligation(deadline(when="a|x", due=_day(15, "a")), n=1)
    two = obligation(deadline(when="b|x", due=_day(15, "b")), n=2)
    decision = decide(deadline(when="c|x", due=_day(15, "c")), None, (one, two))
    assert decision.action is not Action.LINK
    assert decision == Decision(Action.CREATE, None)


def test_different_day_same_chat_still_creates() -> None:
    first = obligation(
        command(
            kind=ObligationKind.DEADLINE, when="15 january 2027|x", due=_day(15, "15 January 2027")
        )
    )
    other = command(
        kind=ObligationKind.DEADLINE, when="16 january 2027|y", due=_day(16, "16 January 2027")
    )
    assert decide(other, None, (first,)) == Decision(Action.CREATE, None)


def test_undated_behaviour_unchanged() -> None:
    natal = obligation(command(when="natal"))
    # Label-only dues never match by window, even when identical.
    assert decide(command(when="natal 2"), None, (natal,)) == Decision(Action.CREATE, None)


def test_the_key_match_wins_over_the_candidate_rule() -> None:
    cancelled = obligation(command(when=None), state=ObligationState.CANCELLED)
    other = obligation(command(when="natal"), n=2)
    assert decide(command(when=None), cancelled, (other,)) == Decision(Action.REOPEN, cancelled)


# --- CANCEL --------------------------------------------------------------------------------------


def test_a_cancel_with_the_same_key_cancels_that_obligation() -> None:
    natal, pascoa = obligation(command(when="natal")), obligation(command(when="páscoa"), n=2)
    cancel = command(intent=LinkIntent.CANCEL, when="natal")
    assert decide(cancel, natal, (natal, pascoa)) == Decision(Action.CANCEL, natal)


def test_a_cancel_whose_quote_differs_cancels_the_only_open_candidate() -> None:
    natal = obligation(command(when="natal"))
    cancel = command(intent=LinkIntent.CANCEL, when="no natal", author=LinkAuthor.OWNER)
    assert decide(cancel, None, (natal,)) == Decision(Action.CANCEL, natal)


def test_a_contacts_cancel_with_no_key_match_never_reaches_the_only_open_candidate() -> None:
    """Deep review F5: anyone's "X is cancelled" cancelled the one open task."""
    natal = obligation(command(when="natal"))
    cancel = command(intent=LinkIntent.CANCEL, when="no natal")
    assert decide(cancel, None, (natal,)) == Decision(Action.NO_MATCH, None)


def test_a_cancel_with_nothing_open_is_no_match_for_the_owner_too() -> None:
    cancel = command(intent=LinkIntent.CANCEL, when="no natal", author=LinkAuthor.OWNER)
    assert decide(cancel, None, ()) == Decision(Action.NO_MATCH, None)


def test_a_cancel_with_nothing_open_is_no_match_and_never_creates() -> None:
    cancel = command(intent=LinkIntent.CANCEL, when="no natal")
    assert decide(cancel, None, ()) == Decision(Action.NO_MATCH, None)


# `mixed` is expected to behave as `others` (DR1a-2).
@pytest.mark.parametrize("author", [LinkAuthor.OTHERS, LinkAuthor.MIXED, LinkAuthor.OWNER])
@pytest.mark.parametrize("state", [ObligationState.CANCELLED, ObligationState.CLOSED])
def test_a_cancel_whose_key_matches_a_closed_obligation_is_unchanged_whoever_said_it(
    state: ObligationState, author: LinkAuthor
) -> None:
    gone = obligation(command(when="natal"), state=state)
    cancel = command(intent=LinkIntent.CANCEL, when="natal", author=author)
    assert decide(cancel, gone, ()) == Decision(Action.UNCHANGED, gone)


# `mixed` is expected to behave as `others` (DR1a-2).
@pytest.mark.parametrize("author", [LinkAuthor.OTHERS, LinkAuthor.MIXED, LinkAuthor.OWNER])
def test_christmas_cancelled_again_never_falls_through_to_the_open_easter_trip(
    author: LinkAuthor,
) -> None:
    """Deep review F5: the same-key obligation exists but is over, so the cancel names it and
    nothing else; the one open candidate is a different trip."""
    christmas = obligation(command(when="natal"), state=ObligationState.CANCELLED)
    easter = obligation(command(when="páscoa"), n=2)
    cancel = command(intent=LinkIntent.CANCEL, when="natal", author=author)
    assert decide(cancel, christmas, (easter,)) == Decision(Action.UNCHANGED, christmas)


def test_a_cancel_with_two_open_candidates_and_no_key_match_is_ambiguous() -> None:
    natal, pascoa = obligation(command(when="natal")), obligation(command(when="páscoa"), n=2)
    cancel = command(intent=LinkIntent.CANCEL, when="no natal")
    assert decide(cancel, None, (natal, pascoa)) == Decision(Action.AMBIGUOUS, None)


def test_two_open_candidates_stay_ambiguous_even_for_the_owners_own_cancel() -> None:
    natal, pascoa = obligation(command(when="natal")), obligation(command(when="páscoa"), n=2)
    cancel = command(intent=LinkIntent.CANCEL, when="no natal", author=LinkAuthor.OWNER)
    assert decide(cancel, None, (natal, pascoa)) == Decision(Action.AMBIGUOUS, None)


def test_a_same_key_open_obligation_is_cancelled_by_a_contacts_cancel() -> None:
    """An organiser calling off an event: the key names the obligation, whoever wrote it."""
    natal = obligation(command(when="natal"))
    cancel = command(intent=LinkIntent.CANCEL, when="natal", author=LinkAuthor.OTHERS)
    assert decide(cancel, natal, (natal,)) == Decision(Action.CANCEL, natal)


# --- Sticky closure (DR1a, deep review F6) -------------------------------------------------------


@pytest.mark.parametrize("state", [ObligationState.CANCELLED, ObligationState.CLOSED])
def test_an_owner_closed_obligation_is_never_reopened_by_the_same_key(
    state: ObligationState,
) -> None:
    existing = obligation(command(), state=state)
    assert decide(command(), existing, (), owner_closed=True) == Decision(
        Action.UNCHANGED, existing
    )


def test_a_system_closed_obligation_still_comes_back_with_a_live_message() -> None:
    existing = obligation(command(), state=ObligationState.CANCELLED)
    assert decide(command(), existing, (), system_closed=True) == Decision(Action.REOPEN, existing)


def test_an_obligation_a_contacts_cancel_closed_reopens_when_the_owner_commits_again() -> None:
    existing = obligation(command(), state=ObligationState.CANCELLED)
    assert decide(command(), existing, ()) == Decision(Action.REOPEN, existing)


def test_an_open_same_key_obligation_links_even_if_a_stale_owner_closed_flag_is_passed() -> None:
    existing = obligation(command())
    assert decide(command(), existing, (existing,), owner_closed=True) == Decision(
        Action.LINK, existing
    )


# --- Linking -------------------------------------------------------------------------------------


def test_merge_evidence_keeps_order_and_skips_what_is_already_there() -> None:
    first, second = evidence(1), evidence(2)
    same_span_again = evidence(1)
    other_span = evidence(1, start=10, end=20)
    merged = merge_evidence((first,), (same_span_again, second, other_span, second))
    assert merged == (first, second, other_span)


def test_a_link_with_new_evidence_bumps_the_revision_and_keeps_the_title() -> None:
    existing = obligation(command(title="Original title"))
    later = command(title="A later, different title", refs=(evidence(2),), at=T0 + timedelta(1))
    linked = plan_link(existing, later)
    assert linked is not None
    assert (linked.revision, linked.title) == (2, "Original title")
    assert linked.evidence == (evidence(1), evidence(2))
    assert linked.updated_at == ensure_utc(T0 + timedelta(1))
    assert linked.created_at == existing.created_at


def test_a_link_that_changes_nothing_is_none() -> None:
    existing = obligation(command())
    assert plan_link(existing, command()) is None


def test_a_link_moves_proposed_to_active_when_the_command_is_active() -> None:
    existing = obligation(command(state=ObligationState.PROPOSED), state=ObligationState.PROPOSED)
    linked = plan_link(existing, command(state=ObligationState.ACTIVE, refs=(evidence(2),)))
    assert linked is not None
    assert (linked.state, linked.revision) == (ObligationState.ACTIVE, 2)


def test_a_proposed_command_never_demotes_an_active_obligation() -> None:
    existing = obligation(command())
    linked = plan_link(existing, command(state=ObligationState.PROPOSED, refs=(evidence(2),)))
    assert linked is not None and linked.state is ObligationState.ACTIVE


def test_a_link_keeps_a_waiting_state() -> None:
    existing = obligation(command(), state=ObligationState.WAITING_USER)
    linked = plan_link(existing, command(refs=(evidence(2),)))
    assert linked is not None and linked.state is ObligationState.WAITING_USER


def test_a_link_takes_the_commands_tentative_flag() -> None:
    existing = obligation(command(tentative=True))
    linked = plan_link(existing, command(tentative=False))
    assert linked is not None and linked.tentative is False and linked.revision == 2


def test_a_link_from_an_earlier_window_never_moves_updated_at_backwards() -> None:
    existing = obligation(command(at=T0 + timedelta(hours=2)))
    linked = plan_link(existing, command(refs=(evidence(2),), at=T0))
    assert linked is not None and linked.updated_at == existing.updated_at


def test_two_meetings_on_one_day_in_one_chat_stay_apart() -> None:
    """AUDIT6: only deadlines and bills merge by their day; two plans on one Friday are two."""
    dinner = obligation(command(kind=ObligationKind.MEETING, when="a|x", due=_day(15, "a")))
    cinema = command(kind=ObligationKind.MEETING, when="b|x", due=_day(15, "b"))
    assert decide(cinema, None, (dinner,)) == Decision(Action.CREATE, None)


def deadline(**kwargs: object) -> ObligationLinkCommand:
    return command(kind=ObligationKind.DEADLINE, **kwargs)  # type: ignore[arg-type]  # test helper forwards typed keywords
