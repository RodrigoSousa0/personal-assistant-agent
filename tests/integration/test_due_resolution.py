"""D4.10: a due quote becomes a typed due value on the obligation, from the message's own anchor.

The path under test is the real one: a stored source event, a closed window, a (scripted) triage
answer, `derive_command`, the obligation service and the reminder job. Synthetic data only.
"""

from __future__ import annotations

import json
import zoneinfo
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage

from pa.core.canonical import content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    JobKind,
    JobState,
    Obligation,
    ObligationKind,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.db.store import Store, open_store
from pa.db.windows import WindowRepository
from pa.evaluation.gold import GoldStore
from pa.evaluation.verifiers import match_obligations
from pa.ingest.triage_job import process_triage_jobs
from pa.memory.temporal_resolve import is_date_only_deadline
from pa.obligations.reminders import next_digest_time, reminder_time
from pa.obligations.service import ObligationService

OWNER = OwnerId("owner_a")
BRUSSELS = zoneinfo.ZoneInfo("Europe/Brussels")
ROOT = Path(__file__).resolve().parents[2]
SAT_EVENING = datetime(2026, 10, 24, 17, 2, tzinfo=UTC)  # Saturday 19:02 Brussels (CEST)


def ctx() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with open_store(tmp_path / "due.db") as opened:
        opened.connections.register_connection(
            ctx(),
            Connection(
                owner_id=OWNER,
                connection_id=ConnectionId("conn_a"),
                provider="fixture",
                provider_principal="synthetic",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            SAT_EVENING,
        )
        yield opened


def add_message(
    store: Store,
    text: str,
    *,
    sent_at: datetime = SAT_EVENING,
    observed_at: datetime | None = None,
    zone: str | None = "Europe/Brussels",
    handle: str = "owner_handle",
    number: int = 0,
) -> SourceEvent:
    event = SourceEvent(
        event_id=EventId(f"event_due_{number}"),
        owner_id=OWNER,
        connection_id=ConnectionId("conn_a"),
        connection_generation=1,
        provider_id=f"message_due_{number}",
        revision="1",
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.MESSAGE,
        provider_principal="synthetic",
        resource_id="chat_a",
        author_handle=handle,
        observed_at=observed_at or sent_at,
        content_hash=content_hash(text),
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
            at=sent_at,
            zone=zone,
        ),
    )
    store.events.record_source_event(ctx(), event, text)
    windows = WindowRepository(store.db)
    windows.admit_event(ctx(), event.event_id)
    windows.close_due_windows(ctx(), (observed_at or sent_at) + timedelta(minutes=5))
    return event


def answer(*, kind: str = "deadline", when: str | None, commitment: str = "confirmed") -> str:
    return json.dumps(
        {
            "kind": kind,
            "commitment": commitment,
            "owner_must_act": True,
            "when_quote": when,
            "destination_quote": None,
            "origin_airport_quote": None,
            "title": "Hand in the report",
        }
    )


async def triage(store: Store, reply: str, *, processed_at: datetime) -> ObligationService:
    service = ObligationService(store)

    async def respond(messages: Any, info: Any) -> ModelResponse:
        return ModelResponse(
            parts=[TextPart(reply)], usage=RequestUsage(input_tokens=300, output_tokens=60)
        )

    await process_triage_jobs(
        ctx(),
        store,
        FunctionModel(
            respond,
            model_name="synthetic-triage",
            profile={"supports_thinking": True, "supports_json_schema_output": True},
        ),
        service,
        frozenset({"owner_handle"}),
        VirtualClock(processed_at),
        "triage_worker",
        timedelta(minutes=5),
    )
    return service


def only_obligation(service: ObligationService) -> Obligation:
    (found,) = service.list_obligations(ctx())
    return found


def reminder_times(store: Store) -> list[datetime]:
    return [j.run_at for j in store.jobs.list_jobs(ctx()) if j.kind is JobKind.OBLIGATION_REMINDER]


# --- acceptance 5: from an extraction to an obligation and a reminder ---------------------------


@pytest.mark.anyio
async def test_until_friday_becomes_a_date_only_due_at_the_end_of_that_friday_in_brussels(
    store: Store,
) -> None:
    add_message(store, "Tenho de entregar o relatório até sexta, sem falta.")
    service = await triage(
        store, answer(when="até sexta"), processed_at=SAT_EVENING + timedelta(hours=1)
    )
    due = only_obligation(service).due
    # Sent on Saturday 24 Oct (clocks go back that night): Friday is 30 Oct, in winter time.
    assert due.end == datetime(2026, 10, 30, 22, 59, 59, tzinfo=UTC)
    assert due.start is None and due.start_day is None and due.end_day is None
    assert (due.zone, due.label, due.uncertain) == ("Europe/Brussels", "até sexta", False)
    assert is_date_only_deadline(due)
    assert due.end is not None
    local = due.end.astimezone(BRUSSELS)
    assert (local.date(), local.hour, local.minute, local.second) == (
        date(2026, 10, 30),
        23,
        59,
        59,
    )


@pytest.mark.anyio
async def test_the_reminder_is_scheduled_from_the_due_day_not_the_next_digest(
    store: Store,
) -> None:
    add_message(store, "Tenho de entregar o relatório até sexta, sem falta.")
    await triage(store, answer(when="até sexta"), processed_at=SAT_EVENING + timedelta(hours=1))
    # The first digest after the message would be 25 Oct 08:00; the due day is 30 Oct 08:00 CET.
    assert reminder_times(store) == [datetime(2026, 10, 30, 7, 0, tzinfo=UTC)]


@pytest.mark.anyio
async def test_an_unresolved_quote_keeps_the_label_only_due_and_the_next_digest_reminder(
    store: Store,
) -> None:
    add_message(store, "Vamos no Natal, sim.")
    service = await triage(
        store, answer(kind="travel", when="Natal"), processed_at=SAT_EVENING + timedelta(hours=1)
    )
    obligation = only_obligation(service)
    assert obligation.due == TimeWindow(label="Natal", uncertain=True)
    assert reminder_times(store) == [datetime(2026, 10, 25, 7, 0, tzinfo=UTC)]


@pytest.mark.anyio
async def test_a_non_deadline_kind_keeps_a_plain_date_as_a_day_window_not_an_end_of_day_instant(
    store: Store,
) -> None:
    add_message(store, "Reunião na sexta, combinado.")
    service = await triage(
        store, answer(kind="meeting", when="sexta"), processed_at=SAT_EVENING + timedelta(hours=1)
    )
    due = only_obligation(service).due
    assert (due.start_day, due.end_day, due.zone) == (
        date(2026, 10, 30),
        date(2026, 10, 31),
        "Europe/Brussels",
    )
    assert due.start is None and due.end is None and not due.uncertain


@pytest.mark.anyio
async def test_the_dev_c02_deadline_case_now_matches_its_due_day(store: Store) -> None:
    source = json.loads(
        (ROOT / "sim" / "development" / "sources" / "dev-c02.json").read_text(encoding="utf-8")
    )
    message = source["chats"][0]["messages"][0]
    sent_at = datetime.fromisoformat(message["sent_at"]).astimezone(UTC)
    event = add_message(
        store, message["text"], sent_at=sent_at, zone=message["sender_zone"], handle="contact"
    )
    service = await triage(
        store,
        answer(when="Friday 20 November", commitment="invited"),
        processed_at=sent_at + timedelta(minutes=10),
    )
    obligation = only_obligation(service)
    assert obligation.kind is ObligationKind.DEADLINE
    # 20 Nov 2026 is a Friday and the message said so: the day is the gold's, in Brussels.
    assert obligation.due.end == datetime(2026, 11, 20, 22, 59, 59, tzinfo=UTC)
    gold = GoldStore.development(ROOT / "sim" / "development").get("dev-c02")
    assert gold.primary is not None and gold.primary.due_day == date(2026, 11, 20)
    result = match_obligations(gold, (obligation,), {"ev-0001": str(event.event_id)})
    assert result.primary_obligation_id == obligation.obligation_id
    assert gold.deadline is not None and gold.deadline.met_by(
        datetime(2026, 11, 20, 22, 59, tzinfo=UTC)
    )
    assert not gold.deadline.met_by(datetime(2026, 11, 20, 23, 0, tzinfo=UTC))


# --- acceptance 4: the anchor is the message, never the processing time --------------------------


@pytest.mark.anyio
async def test_a_message_processed_three_days_late_resolves_to_the_same_due(
    tmp_path: Path,
) -> None:
    dues: list[TimeWindow] = []
    for number, delay in enumerate((timedelta(minutes=30), timedelta(days=3, hours=7))):
        with open_store(tmp_path / f"late_{number}.db") as late:
            late.connections.register_connection(
                ctx(),
                Connection(
                    owner_id=OWNER,
                    connection_id=ConnectionId("conn_a"),
                    provider="fixture",
                    provider_principal="synthetic",
                    state=ConnectionState.ACTIVE,
                    generation=1,
                ),
                SAT_EVENING,
            )
            add_message(late, "Entrego o relatório até sexta, sem falta.")
            service = await triage(late, answer(when="até sexta"), processed_at=SAT_EVENING + delay)
            dues.append(only_obligation(service).due)
    assert dues[0] == dues[1]
    # Friday after Saturday 24 Oct is 30 Oct, still ahead three days later (27 Oct 00:02Z).
    assert dues[0].end == datetime(2026, 10, 30, 22, 59, 59, tzinfo=UTC)
    assert not dues[0].uncertain


@pytest.mark.anyio
async def test_a_message_whose_due_is_over_by_processing_is_skipped_after_one_model_call(
    store: Store,
) -> None:
    """9 Nov: "amanhã às 9h" from Saturday is Sunday 25 Oct 09:00, over three days later. The
    window is skipped with its reason, completes, and the model is asked exactly once."""
    from pa.db.runs import RunRepository

    calls = 0

    async def respond(messages: Any, info: Any) -> ModelResponse:
        nonlocal calls
        calls += 1
        return ModelResponse(
            parts=[TextPart(answer(kind="meeting", when="amanhã às 9h"))],
            usage=RequestUsage(input_tokens=300, output_tokens=60),
        )

    add_message(store, "Entrego o relatório amanhã às 9h.")
    service = ObligationService(store)
    jobs = await process_triage_jobs(
        ctx(),
        store,
        FunctionModel(
            respond,
            model_name="synthetic-triage",
            profile={"supports_thinking": True, "supports_json_schema_output": True},
        ),
        service,
        frozenset({"owner_handle"}),
        VirtualClock(SAT_EVENING + timedelta(days=3, hours=7)),
        "triage_worker",
        timedelta(minutes=5),
    )
    assert calls == 1 and service.list_obligations(ctx()) == ()
    assert jobs[0].state is JobState.SUCCEEDED
    (record,) = RunRepository(store.db).list_runs(ctx())
    assert record.outcome.status == "completed"
    assert record.outcome.failure_stage == "skipped:stale_past_due"


@pytest.mark.anyio
async def test_a_second_friday_a_week_later_is_a_new_obligation_not_a_link_to_a_stale_due(
    store: Store,
) -> None:
    add_message(store, "Entrego até sexta.", number=0)
    await triage(store, answer(when="até sexta"), processed_at=SAT_EVENING + timedelta(hours=1))
    next_saturday = SAT_EVENING + timedelta(days=7)
    add_message(store, "Entrego até sexta.", sent_at=next_saturday, number=1)
    service = await triage(
        store, answer(when="até sexta"), processed_at=next_saturday + timedelta(hours=1)
    )
    ends = sorted(o.due.end for o in service.list_obligations(ctx()) if o.due.end is not None)
    assert ends == [
        datetime(2026, 10, 30, 22, 59, 59, tzinfo=UTC),
        datetime(2026, 11, 6, 22, 59, 59, tzinfo=UTC),
    ]


# --- the reminder policy as a pure function ---------------------------------------------


def window(**fields: Any) -> TimeWindow:
    return TimeWindow(uncertain=fields.pop("uncertain", False), **fields)


NOW = datetime(2026, 10, 24, 17, 5, tzinfo=UTC)


def test_a_certain_due_day_schedules_08_00_of_that_day_in_brussels() -> None:
    due = window(end=datetime(2026, 10, 30, 22, 59, 59, tzinfo=UTC), zone="Europe/Brussels")
    assert reminder_time(NOW, due, BRUSSELS) == datetime(2026, 10, 30, 7, 0, tzinfo=UTC)


def test_a_due_day_window_uses_its_first_day_and_the_dst_day_stays_08_00_local() -> None:
    due = window(start_day=date(2026, 10, 25), end_day=date(2026, 10, 26), zone="Europe/Brussels")
    assert reminder_time(NOW, due, BRUSSELS) == datetime(2026, 10, 25, 7, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "due",
    [
        TimeWindow(label="Natal", uncertain=True),
        TimeWindow(end=datetime(2026, 10, 30, 22, 59, 59, tzinfo=UTC), zone="Europe/Brussels",
                   uncertain=True),
    ],
)  # fmt: skip
def test_an_uncertain_or_dateless_due_keeps_the_next_digest(due: TimeWindow) -> None:
    assert reminder_time(NOW, due, BRUSSELS) == next_digest_time(NOW, BRUSSELS)


def test_a_due_later_today_is_reminded_before_it_not_at_the_next_digest() -> None:
    end = datetime(2026, 10, 24, 21, 59, 59, tzinfo=UTC)
    when = reminder_time(NOW, window(end=end, zone="Europe/Brussels"), BRUSSELS)
    assert NOW < when < end
    assert when == datetime(2026, 10, 24, 20, 59, 59, tzinfo=UTC)  # an hour before


def test_a_due_within_the_hour_is_reminded_between_now_and_the_due() -> None:
    at = NOW + timedelta(minutes=3)
    when = reminder_time(NOW, window(start=at, end=at, zone="Europe/Brussels"), BRUSSELS)
    assert NOW < when < at


def test_a_due_one_microsecond_away_is_still_reminded_strictly_after_now() -> None:
    at = NOW + timedelta(microseconds=1)
    when = reminder_time(NOW, window(start=at, end=at, zone="Europe/Brussels"), BRUSSELS)
    assert when > NOW


def test_a_due_that_is_already_past_falls_back_to_the_next_digest() -> None:
    due = window(end=datetime(2026, 10, 24, 15, 0, tzinfo=UTC), zone="Europe/Brussels")
    assert reminder_time(NOW, due, BRUSSELS) == next_digest_time(NOW, BRUSSELS)


def test_an_early_instant_is_reminded_an_hour_before_it_not_after() -> None:
    at = datetime(2026, 10, 30, 6, 30, tzinfo=UTC)  # 07:30 CET: before the 08:00 digest hour
    due = window(start=at, end=at, zone="Europe/Brussels")
    assert reminder_time(NOW, due, BRUSSELS) == at - timedelta(hours=1)


# --- review: a duplicate delivery, and an extreme sent_at that must not wedge the queue ------


@pytest.mark.anyio
async def test_the_same_message_delivered_twice_is_one_obligation(store: Store) -> None:
    add_message(store, "Entrego até sexta.", number=0)
    add_message(store, "Entrego até sexta.", number=1)
    service = await triage(
        store, answer(when="até sexta"), processed_at=SAT_EVENING + timedelta(hours=1)
    )
    assert len(service.list_obligations(ctx())) == 1


@pytest.mark.anyio
async def test_an_extreme_sent_at_keeps_the_label_only_due_and_does_not_wedge_the_job(
    store: Store,
) -> None:
    far = datetime(9999, 12, 31, 22, 0, tzinfo=UTC)
    # The claimed send time is hostile; the bridge's own receive time (observed_at) is sane.
    add_message(store, "Entrego até sexta.", sent_at=far, observed_at=SAT_EVENING)
    service = await triage(
        store, answer(when="até sexta"), processed_at=SAT_EVENING + timedelta(hours=1)
    )
    jobs = [j for j in store.jobs.list_jobs(ctx()) if j.kind is JobKind.TRIAGE_WINDOW]
    assert jobs and all(j.state is JobState.SUCCEEDED for j in jobs)
    assert only_obligation(service).due == TimeWindow(label="até sexta", uncertain=True)
