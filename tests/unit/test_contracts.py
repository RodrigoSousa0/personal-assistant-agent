"""Core contract v1: the failure cases D2.2 names (backlog "checks that expose errors")."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

import pytest
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from pa.core.canonical import canonical_json, content_hash, payload_hash, stable_key
from pa.core.clock import VirtualClock, to_owner_local
from pa.core.ids import (
    ConnectionId,
    EpisodeId,
    EventId,
    JobId,
    ObligationId,
    OwnerId,
    RunId,
    new_id,
)
from pa.core.models import (
    CLOSURE_FOR_KIND,
    AnchorProvenance,
    ClosurePredicate,
    Commitment,
    ConversationWindow,
    EpisodeBudget,
    EventKind,
    EvidenceRef,
    Job,
    JobKind,
    JobState,
    LinkAuthor,
    LinkIntent,
    LinkOutcome,
    LinkResult,
    ModelOutput,
    Money,
    Obligation,
    ObligationKind,
    ObligationLinkCommand,
    ObligationState,
    OwnerCommand,
    OwnerCommandKind,
    RevisionAuthority,
    RunOutcome,
    RunStatus,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    TransitionCommand,
    TriageExtraction,
    TrustedChannel,
    TrustedContext,
    WindowCloseReason,
    WindowLimits,
    WindowState,
    issue_trusted_context,
    normalise_when,
)
from pa.core.results import ErrorCategory, Failure, PaError

T0 = datetime(2026, 10, 24, 21, 58, tzinfo=UTC)  # 23:58 in Brussels (CEST)
HASH = content_hash("Vens cá a casa no Natal?")


def anchor(at: datetime = T0, zone: str | None = "Europe/Brussels") -> TemporalAnchor:
    return TemporalAnchor(
        precision=TemporalPrecision.INSTANT,
        provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
        at=at,
        zone=zone,
    )


def source_event(**changes: Any) -> SourceEvent:
    fields: dict[str, Any] = {
        "event_id": EventId("evt_1"),
        "owner_id": OwnerId("owner_fixture"),
        "connection_id": ConnectionId("conn_chat"),
        "connection_generation": 1,
        "provider_id": "msg-001",
        "revision": "1",
        "revision_authority": RevisionAuthority.PROVIDER_ORDERED,
        "event_kind": EventKind.MESSAGE,
        "provider_principal": "fixture-account",
        "resource_id": "chat-family",
        "anchor": anchor(),
        "observed_at": T0 + timedelta(minutes=5),
        "content_hash": HASH,
    }
    return SourceEvent(**(fields | changes))


def evidence() -> EvidenceRef:
    return EvidenceRef(
        source_event_id=EventId("evt_1"),
        revision="1",
        provider_id="msg-001",
        span_start=18,
        span_end=23,
        observed_at=T0,
    )


def obligation(state: ObligationState = ObligationState.ACTIVE) -> Obligation:
    return Obligation(
        obligation_id=ObligationId("obl_1"),
        owner_id=OwnerId("owner_fixture"),
        creation_key=stable_key("travel", "owner_fixture", "chat-family", "Natal"),
        kind=ObligationKind.TRAVEL,
        title="Travel home for Christmas",
        state=state,
        due=TimeWindow(label="Natal", uncertain=True),
        tentative=True,
        evidence=(evidence(),),
        revision=1,
        closure=ClosurePredicate.BOOKING_CONFIRMATION,
        created_at=T0,
        updated_at=T0,
    )


# --- time ------------------------------------------------------------------------------------


def test_naive_datetime_is_rejected() -> None:
    with pytest.raises(ValidationError, match="naive datetime"):
        source_event(observed_at=datetime(2026, 10, 24, 22, 0))  # noqa: DTZ001 - the case under test


def test_naive_timestamp_text_is_rejected() -> None:
    with pytest.raises(ValidationError, match="naive datetime"):
        SourceEvent.model_validate(
            source_event().model_dump(mode="json") | {"observed_at": "2026-10-24T22:00:00"}
        )


def test_aware_time_in_another_zone_is_stored_as_utc() -> None:
    lisbon_summer = timezone(timedelta(hours=1))
    event = source_event(observed_at=datetime(2026, 10, 24, 23, 0, tzinfo=lisbon_summer))
    assert event.observed_at == datetime(2026, 10, 24, 22, 0, tzinfo=UTC)
    assert event.observed_at.tzinfo is UTC


def test_relative_date_uses_the_source_anchor_not_processing_time() -> None:
    # Sent 23:58 in Brussels on 24 Oct, processed after midnight: "amanhã" means 25 Oct.
    clock = VirtualClock(T0 + timedelta(hours=3))
    message = anchor()
    assert message.local_date() == date(2026, 10, 24)
    assert to_owner_local(clock.now()).date() == date(2026, 10, 25)


def test_unknown_source_zone_leaves_the_date_uncertain() -> None:
    assert anchor(zone=None).local_date() is None


def test_unknown_zone_key_is_rejected() -> None:
    with pytest.raises(ValidationError, match="unknown IANA time zone"):
        anchor(zone="Europe/Atlantis")


@pytest.mark.parametrize(
    "key",
    ["Europe", "America", "Etc", "x" * 5000, "../../x", "Europe/\x00"],
    ids=["europe_dir", "america_dir", "etc_dir", "overlong", "traversal", "nul"],
)
def test_a_hostile_zone_key_is_a_validation_error_not_an_os_error(key: str) -> None:
    # A directory name raises PermissionError on Windows and IsADirectoryError on Linux, and an
    # overlong key raises OSError; a source batch only catches validation errors.
    with pytest.raises(ValidationError, match="unknown IANA time zone"):
        anchor(zone=key)


def test_dst_end_2026_maps_the_repeated_hour_to_two_utc_instants() -> None:
    # 25 Oct 2026: 03:00 CEST becomes 02:00 CET, so 02:30 local happens twice.
    first = to_owner_local(datetime(2026, 10, 25, 0, 30, tzinfo=UTC))
    second = to_owner_local(datetime(2026, 10, 25, 1, 30, tzinfo=UTC))
    assert (first.hour, first.minute) == (second.hour, second.minute) == (2, 30)
    assert first.utcoffset() == timedelta(hours=2)
    assert second.utcoffset() == timedelta(hours=1)
    assert anchor(at=datetime(2026, 10, 25, 1, 30, tzinfo=UTC)).local_date() == date(2026, 10, 25)


@pytest.mark.parametrize(
    ("precision", "fields"),
    [
        (TemporalPrecision.INSTANT, {}),
        (TemporalPrecision.DATE, {"at": T0}),
        (TemporalPrecision.UNKNOWN, {"day": date(2026, 10, 24)}),
    ],
)
def test_anchor_fields_must_match_precision(
    precision: TemporalPrecision, fields: dict[str, Any]
) -> None:
    with pytest.raises(ValidationError):
        TemporalAnchor(precision=precision, provenance=AnchorProvenance.UNKNOWN, **fields)


def test_christmas_window_stays_uncertain_without_invented_dates() -> None:
    window = TimeWindow(label="Natal", uncertain=True)
    assert (window.start, window.end, window.start_day, window.end_day) == (None,) * 4
    with pytest.raises(ValidationError, match="marked uncertain"):
        TimeWindow(label="Natal", uncertain=False)


def test_window_cannot_end_before_it_starts() -> None:
    with pytest.raises(ValidationError, match="after its end"):
        TimeWindow(start=T0, end=T0 - timedelta(minutes=1), uncertain=False)


def test_virtual_clock_wall_jump_does_not_move_monotonic_time() -> None:
    clock = VirtualClock(T0)
    clock.advance(timedelta(seconds=30))
    assert clock.monotonic() == 30.0
    clock.set_wall(T0 - timedelta(hours=1))
    assert clock.now() == T0 - timedelta(hours=1)
    assert clock.monotonic() == 30.0
    with pytest.raises(ValueError, match="backwards"):
        clock.advance(timedelta(seconds=-1))
    with pytest.raises(ValueError, match="naive"):
        VirtualClock(datetime(2026, 10, 24))  # noqa: DTZ001 - the case under test


# --- money -----------------------------------------------------------------------------------


@pytest.mark.parametrize("amount", [149.9, 149.0, True])
def test_float_or_bool_money_is_rejected(amount: object) -> None:
    with pytest.raises(ValidationError):
        Money(amount_minor=amount, currency="EUR")  # pyright: ignore[reportArgumentType] - wrong type on purpose


def test_money_from_decimal_text() -> None:
    assert Money.from_decimal_text("149.90", "EUR").amount_minor == 14990
    assert Money.from_decimal_text("1500", "JPY").amount_minor == 1500


@pytest.mark.parametrize(
    ("text", "currency"),
    [("149.905", "EUR"), ("12.5", "JPY"), ("abc", "EUR"), ("NaN", "EUR"), ("1", "XYZ")],
)
def test_money_rejects_excess_precision_bad_text_and_unknown_currency(
    text: str, currency: str
) -> None:
    with pytest.raises(ValueError):
        Money.from_decimal_text(text, currency)


def test_negative_money_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Money(amount_minor=-1, currency="EUR")


# --- owner identity --------------------------------------------------------------------------


def test_trusted_context_cannot_be_constructed_directly() -> None:
    with pytest.raises(PaError) as caught:
        TrustedContext(OwnerId("owner_fixture"), TrustedChannel.CLI, RuntimeMode.FIXTURE)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


def test_trusted_context_cannot_be_validated_from_model_json() -> None:
    payload = {"owner_id": "someone_else", "channel": "owner_chat", "mode": "personal"}
    for forged in (payload, payload | {"_seal": object()}):
        with pytest.raises(PaError) as caught:
            TypeAdapter(TrustedContext).validate_python(forged)
        assert caught.value.category is ErrorCategory.PERMISSION_DENIED


def test_trusted_context_from_the_issuer() -> None:
    ctx = issue_trusted_context(OwnerId("owner_fixture"), TrustedChannel.CLI, RuntimeMode.FIXTURE)
    assert ctx.owner_id == "owner_fixture"
    with pytest.raises(PaError):
        issue_trusted_context(OwnerId(""), TrustedChannel.CLI, RuntimeMode.FIXTURE)


def test_model_output_with_an_owner_field_is_rejected() -> None:
    class Extraction(ModelOutput):
        kind: str

    with pytest.raises(ValidationError, match="owner_id"):
        Extraction.model_validate({"kind": "travel", "owner_id": "someone_else"})


def test_model_output_schema_cannot_declare_an_owner_or_consent_field() -> None:
    with pytest.raises(TypeError, match="owner_id"):

        class Direct(ModelOutput):
            owner_id: str

    with pytest.raises(TypeError, match="approved"):

        class Aliased(ModelOutput):
            ok: bool = Field(alias="approved")

    # Ordinary records may carry owner_id; only model-facing schemas may not.
    class Internal(BaseModel):
        owner_id: str

    assert Internal(owner_id="owner_fixture").owner_id == "owner_fixture"


# --- canonical hashing -----------------------------------------------------------------------


def test_hash_is_stable_across_key_order() -> None:
    a = {"b": 1, "a": {"y": None, "x": [1, 2]}}
    b = {"a": {"x": [1, 2], "y": None}, "b": 1}
    assert canonical_json(a) == canonical_json(b)
    assert payload_hash(a) == payload_hash(b)


def test_hash_keeps_explicit_nulls_and_list_order() -> None:
    assert payload_hash({"a": None}) != payload_hash({})
    assert payload_hash([1, 2]) != payload_hash([2, 1])


def test_hash_is_the_same_for_one_instant_in_any_zone() -> None:
    brussels = datetime(2026, 10, 24, 23, 58, tzinfo=timezone(timedelta(hours=2)))
    assert payload_hash({"t": brussels}) == payload_hash({"t": T0})
    assert canonical_json({"t": T0}) == b'{"t":"2026-10-24T21:58:00.000000Z"}'


def test_hash_of_a_record_matches_its_dict() -> None:
    money = Money(amount_minor=14990, currency="EUR")
    as_dict = {"amount_minor": 14990, "currency": "EUR", "direction": None}
    assert payload_hash(money) == payload_hash(as_dict)


def test_canonical_json_is_utf8_not_ascii_escaped() -> None:
    assert canonical_json({"msg": "amanhã"}) == '{"msg":"amanhã"}'.encode()


@pytest.mark.parametrize(
    "value",
    [
        {"amount": 1.5},
        {"t": datetime(2026, 10, 24, 22, 0)},  # noqa: DTZ001 - the case under test
        {"tags": {"a", "b"}},
        {1: "non-string key"},
    ],
)
def test_ambiguous_values_have_no_canonical_form(value: object) -> None:
    with pytest.raises(TypeError):
        canonical_json(value)


def test_stable_key_depends_on_part_order() -> None:
    assert stable_key("a", "b") == stable_key("a", "b")
    assert stable_key("a", "b") != stable_key("b", "a")


# --- source events, evidence and jobs --------------------------------------------------------


def test_new_revision_is_a_different_event_identity() -> None:
    first = source_event()
    again = source_event(event_id=EventId("evt_other"), observed_at=T0 + timedelta(hours=1))
    edited = source_event(revision="2", event_kind=EventKind.EDIT)
    assert first.dedupe_key == again.dedupe_key
    assert first.dedupe_key != edited.dedupe_key


def test_content_hash_must_be_well_formed() -> None:
    with pytest.raises(ValidationError):
        source_event(content_hash="sha256:XYZ")
    with pytest.raises(ValidationError):
        source_event(content_hash="md5:" + "0" * 64)


def test_unknown_field_is_rejected() -> None:
    with pytest.raises(ValidationError, match="extra"):
        SourceEvent.model_validate(source_event().model_dump() | {"approved": True})


def test_records_are_immutable() -> None:
    event = source_event()
    with pytest.raises(ValidationError):
        event.owner_id = OwnerId("someone_else")  # pyright: ignore[reportAttributeAccessIssue] - frozen on purpose


def test_evidence_quote_checks_the_span_against_the_text() -> None:
    body = "Vens cá a casa no Natal?"
    assert evidence().quote(body) == "Natal"
    with pytest.raises(PaError) as caught:
        evidence().quote("short")
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    with pytest.raises(ValidationError, match="non-empty"):
        EvidenceRef(
            source_event_id=EventId("evt_1"),
            revision="1",
            provider_id="msg-001",
            span_start=3,
            span_end=3,
            observed_at=T0,
        )


def test_leased_job_needs_a_lease_and_others_must_not_have_one() -> None:
    base: dict[str, Any] = {
        "job_id": new_id("job"),
        "owner_id": "owner_fixture",
        "kind": JobKind.TRIAGE_SOURCE_EVENT,
        "dedupe_key": stable_key("triage", "evt_1"),
        "run_at": T0,
        "created_at": T0,
    }
    Job(**base, state=JobState.PENDING)
    Job(**base, state=JobState.LEASED, lease_owner="worker-1", lease_until=T0)
    with pytest.raises(ValidationError):
        Job(**base, state=JobState.LEASED)
    with pytest.raises(ValidationError):
        Job(**base, state=JobState.PENDING, lease_owner="worker-1", lease_until=T0)
    # Half a lease is never valid, in any state.
    with pytest.raises(ValidationError):
        Job(**base, state=JobState.PENDING, lease_owner="worker-1")
    with pytest.raises(ValidationError):
        Job(**base, state=JobState.LEASED, lease_until=T0)


def test_new_id_rejects_odd_prefixes() -> None:
    assert new_id("evt").startswith("evt_")
    with pytest.raises(ValueError):
        new_id("Evt-1")


# --- obligations -----------------------------------------------------------------------------


def command(to: ObligationState, **changes: Any) -> TransitionCommand:
    fields: dict[str, Any] = {
        "obligation_id": ObligationId("obl_1"),
        "expected_revision": 1,
        "to_state": to,
        "reason": "test",
        "requested_at": T0 + timedelta(hours=1),
    }
    return TransitionCommand(**(fields | changes))


def test_transition_bumps_the_revision() -> None:
    moved = obligation().transitioned(command(ObligationState.WAITING_EXTERNAL))
    assert (moved.state, moved.revision) == (ObligationState.WAITING_EXTERNAL, 2)
    assert moved.updated_at == T0 + timedelta(hours=1)


def test_closing_without_a_receipt_is_rejected() -> None:
    with pytest.raises(ValidationError, match="receipt"):
        command(ObligationState.CLOSED)
    closed = obligation().transitioned(command(ObligationState.CLOSED, receipt_id="rcpt_1"))
    assert closed.receipt_id == "rcpt_1"


def test_stale_revision_is_rejected() -> None:
    with pytest.raises(PaError) as caught:
        obligation().transitioned(command(ObligationState.CANCELLED, expected_revision=2))
    assert caught.value.category is ErrorCategory.STALE_REVISION


def test_illegal_transition_is_rejected() -> None:
    with pytest.raises(PaError) as caught:
        obligation(ObligationState.PROPOSED).transitioned(
            command(ObligationState.CLOSED, receipt_id="rcpt_1")
        )
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_cancelled_obligation_can_reopen() -> None:
    reopened = obligation(ObligationState.CANCELLED).transitioned(command(ObligationState.ACTIVE))
    assert reopened.state is ObligationState.ACTIVE


def test_obligation_needs_evidence() -> None:
    with pytest.raises(ValidationError):
        Obligation.model_validate(obligation().model_dump() | {"evidence": ()})


# --- budget and outcomes ---------------------------------------------------------------------


def test_episode_budget_stops_the_ninth_call() -> None:
    budget = EpisodeBudget(episode_id=EpisodeId("ep_1"))
    for _ in range(8):
        budget.check_call()
        budget = budget.charged(active_ms=1_000)
    with pytest.raises(PaError) as caught:
        budget.check_call()
    assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED
    assert budget.calls_used == 8


def test_episode_budget_stops_on_active_time_and_bounds_the_timeout() -> None:
    budget = EpisodeBudget(episode_id=EpisodeId("ep_1")).charged(active_ms=100_000)
    assert budget.remaining_ms == 20_000
    budget = budget.charged(active_ms=25_000)  # an overrunning call is still recorded
    assert budget.active_ms_used == 125_000
    assert budget.remaining_ms == 0
    with pytest.raises(PaError):
        budget.check_call()


def test_episode_budget_allows_two_repairs() -> None:
    budget = EpisodeBudget(episode_id=EpisodeId("ep_1"))
    budget = budget.charged(active_ms=1, repair=True).charged(active_ms=1, repair=True)
    budget.check_call()
    with pytest.raises(PaError):
        budget.check_call(repair=True)


def test_cancelled_episode_allows_no_calls() -> None:
    with pytest.raises(PaError):
        EpisodeBudget(episode_id=EpisodeId("ep_1"), cancelled=True).check_call()


def run(status: RunStatus, failure: Failure | None) -> RunOutcome:
    return RunOutcome(
        run_id=RunId("run_1"),
        episode_id=EpisodeId("ep_1"),
        owner_id=OwnerId("owner_fixture"),
        status=status,
        model_id="pa-qwen3.5-4b:8k",
        prompt_version="triage-v1",
        model_calls=1,
        started_at=T0,
        ended_at=T0 + timedelta(seconds=2),
        failure=failure,
    )


def test_failed_run_must_carry_a_typed_failure() -> None:
    with pytest.raises(ValidationError, match="must say why"):
        run(RunStatus.FAILED, None)
    failure = Failure(category=ErrorCategory.SOURCE_UNAVAILABLE, message="fixture offline")
    assert run(RunStatus.FAILED, failure).failure == failure
    with pytest.raises(ValidationError, match="no failure"):
        run(RunStatus.COMPLETED, failure)


def test_only_reads_are_retryable_and_unknown_never_is() -> None:
    def retryable(category: ErrorCategory) -> bool:
        return Failure(category=category, message="x").read_retryable

    assert retryable(ErrorCategory.RATE_LIMITED)
    assert not retryable(ErrorCategory.UNKNOWN_AFTER_DISPATCH)
    assert not retryable(ErrorCategory.KNOWN_NOT_SENT)


# --- owner commands and windows --------------------------------------------------------------


def owner_command(kind: OwnerCommandKind, **changes: Any) -> OwnerCommand:
    fields: dict[str, Any] = {
        "owner_id": "owner_fixture",
        "kind": kind,
        "channel": TrustedChannel.OWNER_CHAT,
        "provider_message_id": "msg-cmd-1",
        "received_at": T0,
    }
    return OwnerCommand(**(fields | changes))


def test_approve_needs_action_hash_and_nonce() -> None:
    with pytest.raises(ValidationError, match="exact action ID"):
        owner_command(OwnerCommandKind.APPROVE)
    with pytest.raises(ValidationError, match="payload hash and nonce"):
        owner_command(OwnerCommandKind.APPROVE, action_id="act_1")
    approved = owner_command(
        OwnerCommandKind.APPROVE, action_id="act_1", payload_hash=HASH, nonce="n-1"
    )
    assert approved.action_id == "act_1"
    with pytest.raises(ValidationError, match="exact action ID"):
        owner_command(OwnerCommandKind.DENY)
    assert owner_command(OwnerCommandKind.STATUS).action_id is None


def window(**changes: Any) -> ConversationWindow:
    fields: dict[str, Any] = {
        "window_id": "win_1",
        "owner_id": "owner_fixture",
        "connection_id": "conn_chat",
        "resource_id": "chat-family",
        "state": WindowState.OPEN,
        "opened_at": T0,
        "last_event_at": T0 + timedelta(seconds=20),
        "event_ids": ("evt_1", "evt_2"),
        "total_bytes": 60,
    }
    return ConversationWindow(**(fields | changes))


def test_window_closed_fields_and_unique_members() -> None:
    assert window().state is WindowState.OPEN
    with pytest.raises(ValidationError, match="close time and reason"):
        window(state=WindowState.CLOSED)
    with pytest.raises(ValidationError, match="close time and reason"):
        window(closed_at=T0, close_reason=WindowCloseReason.QUIET)
    closed = window(
        state=WindowState.CLOSED,
        closed_at=T0 + timedelta(seconds=80),
        close_reason=WindowCloseReason.QUIET,
    )
    assert closed.close_reason is WindowCloseReason.QUIET
    # Half-filled close fields are invalid on an open window too.
    with pytest.raises(ValidationError, match="close time and reason"):
        window(closed_at=T0 + timedelta(seconds=80))
    with pytest.raises(ValidationError, match="close time and reason"):
        window(close_reason=WindowCloseReason.QUIET)
    with pytest.raises(ValidationError, match="before its last event"):
        window(state=WindowState.CLOSED, closed_at=T0, close_reason=WindowCloseReason.QUIET)
    with pytest.raises(ValidationError, match="each event once"):
        window(event_ids=("evt_1", "evt_1"))
    with pytest.raises(ValidationError):
        window(event_ids=())


def test_window_limit_defaults_follow_the_plan() -> None:
    limits = WindowLimits()
    assert (limits.quiet_ms, limits.max_age_ms, limits.max_messages, limits.max_bytes) == (
        60_000,
        300_000,
        20,
        16_384,
    )


# --- triage and obligation linking (v1.4) ------------------------------------------------------


def extraction(**changes: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "kind": "travel",
        "commitment": "tentative",
        "owner_must_act": True,
        "when_quote": "Natal",
        "destination_quote": None,
        "origin_airport_quote": None,
        "title": "Travel home for Christmas",
    }
    return fields | changes


def test_triage_extraction_is_untrusted_model_output() -> None:
    parsed = TriageExtraction.model_validate(extraction())
    assert parsed.commitment is Commitment.TENTATIVE
    for extra in ({"owner_id": "someone_else"}, {"approved": True}, {"due_date": "2026-12-20"}):
        with pytest.raises(ValidationError):
            TriageExtraction.model_validate(extraction() | extra)
    with pytest.raises(ValidationError):  # every field must be present, quotes may be null
        TriageExtraction.model_validate(
            {k: v for k, v in extraction().items() if k != "when_quote"}
        )
    with pytest.raises(ValidationError):
        TriageExtraction.model_validate(extraction(when_quote=""))


def link_command(**changes: Any) -> ObligationLinkCommand:
    fields: dict[str, Any] = {
        "owner_id": "owner_fixture",
        "connection_id": "conn_chat",
        "resource_id": "chat-family",
        "window_id": "win_2",
        "intent": LinkIntent.UPSERT,
        "kind": ObligationKind.TRAVEL,
        "state": ObligationState.ACTIVE,
        "tentative": True,
        "title": "Travel home for Christmas",
        "due": TimeWindow(label="Natal", uncertain=True),
        "when_key": "natal",
        "evidence": (evidence(),),
        "requested_at": T0,
    }
    return ObligationLinkCommand(**(fields | changes))


def test_creation_key_comes_from_trusted_fields_only() -> None:
    base = link_command()
    assert base.creation_key == link_command(title="Something else", window_id="win_9").creation_key
    assert base.creation_key != link_command(resource_id="chat-other").creation_key
    assert base.creation_key != link_command(kind=ObligationKind.MEETING).creation_key
    assert base.creation_key != link_command(when_key=None).creation_key
    assert base.creation_key != link_command(owner_id="owner_other").creation_key


def test_when_key_must_be_normalised() -> None:
    assert normalise_when("  NATAL ") == "natal"
    assert normalise_when("no  Natal") == "no natal"
    with pytest.raises(ValidationError, match="normalised"):
        link_command(when_key="Natal")


def test_upsert_targets_only_proposed_or_active() -> None:
    with pytest.raises(ValidationError):
        link_command(state=ObligationState.CLOSED)
    link_command(intent=LinkIntent.CANCEL, state=ObligationState.CANCELLED)


def test_link_command_author_defaults_to_others_and_survives_the_travel_command() -> None:
    """DR1a, DR1a-2: only triage sets `author`, from the transport's flags, so every other builder
    gets the cautious default. The travel command, built from `model_dump()` the way triage builds
    it, still validates and keeps each of the three values, and so does the publisher's way back
    to the core record. Who wrote it never changes which obligation a command names."""
    # The subclass lives in `pa.memory`; this file otherwise checks `pa.core` alone.
    from pa.memory.travel_slots import DESTINATION_PREDICATE, SlotFact, TravelCommand

    assert link_command().author is LinkAuthor.OTHERS
    assert [a.value for a in LinkAuthor] == ["owner", "mixed", "others"]
    slot = SlotFact(predicate=DESTINATION_PREDICATE, code="LIS", evidence=evidence())
    for author in LinkAuthor:
        command = link_command(author=author)
        assert command.creation_key == link_command().creation_key
        travel = TravelCommand(**command.model_dump(), slots=(slot,))
        assert travel.author is author and travel.slots == (slot,)
        assert ObligationLinkCommand.model_validate(travel.model_dump(exclude={"slots"})) == command
    # The bool it replaced is gone: `Record` forbids unknown fields, so a leftover raises.
    with pytest.raises(ValidationError):
        link_command(owner_authored=True)


def test_link_result_names_its_obligation_unless_nothing_matched() -> None:
    LinkResult(outcome=LinkOutcome.CREATED, obligation_id=ObligationId("obl_1"), revision=1)
    LinkResult(outcome=LinkOutcome.NO_MATCH)
    with pytest.raises(ValidationError):
        LinkResult(outcome=LinkOutcome.CREATED)
    with pytest.raises(ValidationError):
        LinkResult(outcome=LinkOutcome.AMBIGUOUS, obligation_id=ObligationId("obl_1"), revision=1)
    with pytest.raises(ValidationError):
        LinkResult(outcome=LinkOutcome.LINKED, obligation_id=ObligationId("obl_1"))


def test_every_obligation_kind_has_a_closure_receipt() -> None:
    assert set(CLOSURE_FOR_KIND) == set(ObligationKind)


def test_only_reminders_name_an_obligation_revision() -> None:
    reminder = Job(
        job_id=JobId(new_id("job")),
        owner_id=OwnerId("owner_fixture"),
        kind=JobKind.OBLIGATION_REMINDER,
        dedupe_key="k",
        run_at=T0,
        state=JobState.PENDING,
        obligation_id=ObligationId("obl_1"),
        obligation_revision=1,
        created_at=T0,
    )
    assert reminder.obligation_revision == 1


@pytest.mark.parametrize(
    ("minor", "currency", "text"),
    [(12345, "EUR", "123.45 EUR"), (5, "EUR", "0.05 EUR"), (12000, "JPY", "12000 JPY")],
)
def test_money_display_follows_the_currency_scale(minor: int, currency: str, text: str) -> None:
    assert Money(amount_minor=minor, currency=currency).display() == text
