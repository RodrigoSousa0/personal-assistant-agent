"""D4.3: the pure create-or-link decision rules, with no database (acceptance 4-6, 8, 10, 11)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from pa.core.clock import ensure_utc
from pa.core.ids import ConnectionId, EventId, ObligationId, OwnerId
from pa.core.models import (
    CLOSURE_FOR_KIND,
    EvidenceRef,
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
        due=TimeWindow(label="Natal", uncertain=True),
        when_key=None if when is None else normalise_when(when),
        evidence=refs if refs is not None else (evidence(1),),
        requested_at=at,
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
    cancel = command(intent=LinkIntent.CANCEL, when="no natal")
    assert decide(cancel, None, (natal,)) == Decision(Action.CANCEL, natal)


def test_a_cancel_with_nothing_open_is_no_match_and_never_creates() -> None:
    cancel = command(intent=LinkIntent.CANCEL, when="no natal")
    assert decide(cancel, None, ()) == Decision(Action.NO_MATCH, None)


def test_a_cancel_whose_key_matches_a_cancelled_obligation_is_no_match() -> None:
    gone = obligation(command(when="natal"), state=ObligationState.CANCELLED)
    cancel = command(intent=LinkIntent.CANCEL, when="natal")
    assert decide(cancel, gone, ()) == Decision(Action.NO_MATCH, None)


def test_a_cancel_with_two_open_candidates_and_no_key_match_is_ambiguous() -> None:
    natal, pascoa = obligation(command(when="natal")), obligation(command(when="páscoa"), n=2)
    cancel = command(intent=LinkIntent.CANCEL, when="no natal")
    assert decide(cancel, None, (natal, pascoa)) == Decision(Action.AMBIGUOUS, None)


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
