from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Commitment,
    ConversationWindow,
    EventKind,
    ObligationKind,
    RevisionAuthority,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TriageExtraction,
    WindowCloseReason,
    WindowState,
)
from pa.ingest.triage import (
    REPAIR_INSTRUCTION,
    TriageContext,
    TriageMessage,
    estimate_tokens,
    fit_context,
)
from pa.ingest.triage_prompt import SYSTEM_PROMPT

NOW = datetime(2026, 10, 24, 17, 5, tzinfo=UTC)


def message(body: str, *, owner: bool = False, n: int = 1) -> TriageMessage:
    event = SourceEvent(
        event_id=EventId(f"event_{n}"),
        owner_id=OwnerId("owner_a"),
        connection_id=ConnectionId("conn_a"),
        connection_generation=1,
        provider_id=f"message_{n}",
        revision="1",
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.MESSAGE,
        provider_principal="synthetic",
        resource_id="chat_a",
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
            at=NOW,
            zone="Europe/Brussels",
        ),
        observed_at=NOW,
        content_hash=content_hash(body),
    )
    return TriageMessage(event=event, body=body, is_owner=owner)


def context(
    new: tuple[TriageMessage, ...], earlier: tuple[TriageMessage, ...] = ()
) -> TriageContext:
    window = ConversationWindow(
        window_id="window_a",
        owner_id=OwnerId("owner_a"),
        connection_id=ConnectionId("conn_a"),
        resource_id="chat_a",
        state=WindowState.CLOSED,
        opened_at=NOW,
        last_event_at=NOW,
        event_ids=tuple(m.event.event_id for m in new),
        total_bytes=1,
        closed_at=NOW,
        close_reason=WindowCloseReason.QUIET,
    )
    return TriageContext(window=window, new=new, earlier=earlier)


def extraction(
    commitment: Commitment = Commitment.TENTATIVE, **overrides: object
) -> TriageExtraction:
    return TriageExtraction.model_validate(
        dict(
            kind=ObligationKind.TRAVEL,
            commitment=commitment,
            owner_must_act=True,
            when_quote="Natal",
            destination_quote=None,
            origin_airport_quote=None,
            title="Christmas travel",
            **overrides,
        )
    )


def test_multibyte_estimate_counts_full_instructions_schema_and_exact_repair() -> None:
    ctx = context((message("明天去旅行", owner=True),))
    fitted, prompt, estimate = fit_context(ctx, repair=True)
    schema = json.dumps(TriageExtraction.model_json_schema(), ensure_ascii=False, sort_keys=True)
    assert prompt.endswith(REPAIR_INSTRUCTION)
    assert estimate == len((SYSTEM_PROMPT + prompt + schema).encode("utf-8")) + 256
    assert estimate_tokens("明天") == 262
    assert fitted == ctx


def test_leadin_is_trimmed_oldest_first_before_admission() -> None:
    ctx = context(
        (message("Sim", owner=True),), tuple(message(str(n) * 300, n=n + 2) for n in range(10))
    )
    fitted, prompt, estimate = fit_context(ctx)
    assert len(fitted.earlier) < 10
    assert fitted.earlier == ctx.earlier[-len(fitted.earlier) :]
    assert "999999" in prompt
    assert estimate <= 6144


def test_new_multibyte_window_over_budget_is_rejected_without_trial_generation() -> None:
    from pa.core.results import PaError

    with pytest.raises(PaError, match="input budget"):
        fit_context(context((message("明" * 1600, owner=True),)))


# --- D4.14a: the rule window admission uses must agree with the gate triage applies -------------


@pytest.mark.parametrize(
    "body", ["a" * 140, "明" * 40, "linha um\nlinha dois\r\nlinha três", "\x07" * 60]
)
def test_a_window_the_admission_rule_accepts_always_passes_fit_context(body: str) -> None:
    from pa.ingest.triage_fit import window_fits_triage

    fitted_counts = []
    for count in range(1, 60):
        bodies = [body] * count
        if not window_fits_triage(bodies):
            break
        new = tuple(message(body, n=n) for n in range(count))
        # The strictest case triage can meet: a repair attempt, no lead-in to drop.
        fit_context(context(new), repair=True)
        fitted_counts.append(count)
    else:
        pytest.fail("a window of any size was accepted")
    assert fitted_counts, "not even one message fits"
    assert not window_fits_triage([body] * (len(fitted_counts) + 1))  # and it is a real limit


def test_the_admission_rule_ignores_empty_bodies_as_triage_does() -> None:
    from pa.ingest.triage_fit import window_fits_triage

    assert window_fits_triage([])
    assert window_fits_triage(["", ""])
    assert not window_fits_triage(["明" * 1600])


def test_a_message_too_large_alone_is_a_budget_failure_not_invalid_input() -> None:
    from pa.core.results import ErrorCategory, PaError

    with pytest.raises(PaError) as caught:
        fit_context(context((message("明" * 1600, owner=True),)))
    assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED
