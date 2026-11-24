"""DR1d: the owner's candidate date slot does not grow with every repeated mention.

The real path from a closed window to the linker: stored messages, windows, an obligation
command, `FactPublishingLinker` and the obligation service. Synthetic data only.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pa.core.canonical import content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    EvidenceRef,
    LinkIntent,
    LinkOutcome,
    LinkResult,
    ObligationKind,
    ObligationLinkCommand,
    ObligationState,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
    normalise_when,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store
from pa.db.windows import WindowRepository
from pa.ingest.publication import FactPublishingLinker, seed_fixture_owner
from pa.memory.facts import MAX_CONTEXT_FACT_BYTES

OWNER = OwnerId("owner_growth")
CONN = ConnectionId("conn_growth")
HANDLE = "owner_handle"
T0 = datetime(2026, 10, 1, 9, 0, tzinfo=UTC)
BILL = "obligation.bill.when"


def ctx() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)


class Growth:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.clock = VirtualClock(T0 + timedelta(days=400))
        self.linker = FactPublishingLinker(store, self.clock, HANDLE)
        self.number = 0
        self.windows = WindowRepository(store.db)

    def message(self, chat: str, text: str, at: datetime, *, handle: str) -> SourceEvent:
        self.number += 1
        event = SourceEvent(
            event_id=EventId(f"event_growth_{self.number}"),
            owner_id=OWNER,
            connection_id=CONN,
            connection_generation=1,
            provider_id=f"message_growth_{self.number}",
            revision="1",
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=EventKind.MESSAGE,
            provider_principal="synthetic",
            resource_id=chat,
            author_handle=handle,
            observed_at=at,
            content_hash=content_hash(text),
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                at=at,
                zone="Europe/Brussels",
            ),
        )
        self.store.events.record_source_event(ctx(), event, text)
        return event

    def command(
        self,
        chat: str,
        label: str,
        day: int,
        *,
        keyed: bool = True,
        intent: LinkIntent = LinkIntent.UPSERT,
        at: datetime | None = None,
    ) -> tuple[ObligationLinkCommand, SourceEvent]:
        """A window of one contact message containing `label`, and the command triage would
        build from it. `keyed` derives the creation key from the label; without it the command
        links to the one open bill of the chat."""
        at = at or T0 + timedelta(days=day)
        body = f"A conta vence em {label}, obrigado"
        event = self.message(chat, body, at, handle="contact_handle")
        window = self.windows.admit_event(ctx(), event.event_id).window
        start = body.index(label)
        command = ObligationLinkCommand(
            owner_id=OWNER,
            connection_id=CONN,
            resource_id=chat,
            window_id=window.window_id,
            intent=intent,
            kind=ObligationKind.BILL,
            state=ObligationState.PROPOSED,
            tentative=True,
            title="Pay the bill",
            due=TimeWindow(label=label, uncertain=True),
            when_key=normalise_when(label) if keyed else None,
            evidence=(
                EvidenceRef(
                    source_event_id=event.event_id,
                    revision="1",
                    provider_id=event.provider_id,
                    span_start=start,
                    span_end=start + len(label),
                    observed_at=at,
                ),
            ),
            requested_at=at,
        )
        return command, event

    def mention(
        self,
        chat: str,
        label: str,
        day: int,
        *,
        keyed: bool = True,
        intent: LinkIntent = LinkIntent.UPSERT,
        at: datetime | None = None,
    ) -> LinkResult:
        command, _ = self.command(chat, label, day, keyed=keyed, intent=intent, at=at)
        return self.linker.create_or_link(ctx(), command)

    def rows(self, *, live: bool = True) -> list[str | None]:
        sql = (
            "SELECT json_extract(payload_json,'$.value.label') FROM fact_changes"
            " WHERE owner_id=? AND predicate=?"
        )
        if live:
            sql += " AND erased=0"
        with self.store.db.reader() as conn:
            return [r[0] for r in conn.execute(sql + " ORDER BY rowid", (OWNER, BILL))]


@pytest.fixture
def g(tmp_path: Path) -> Iterator[Growth]:
    with open_store(tmp_path / "growth.db") as store:
        store.connections.register_connection(
            ctx(),
            Connection(
                owner_id=OWNER,
                connection_id=CONN,
                provider="fixture",
                provider_principal="synthetic",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
        world = Growth(store)
        owner_message = world.message("chat_owner", "Eu pago tudo", T0, handle=HANDLE)
        WindowRepository(store.db).admit_event(ctx(), owner_message.event_id)
        seed_fixture_owner(store, world.clock, ctx(), CONN, HANDLE)
        yield world


def test_the_same_obligation_and_label_in_50_later_windows_adds_one_row(g: Growth) -> None:
    first = g.mention("chat_a", "dia 5", 1)
    assert first.outcome is LinkOutcome.CREATED
    for day in range(2, 52):
        g.mention("chat_a", "dia 5", day)
    assert g.rows() == ["dia 5"]


def test_a_window_that_moves_the_label_writes_exactly_one_new_row(g: Growth) -> None:
    created = g.mention("chat_a", "dia 5", 1)
    g.mention("chat_a", "dia 5", 2)
    moved = g.mention("chat_a", "dia 9", 3, keyed=False)
    assert moved.obligation_id == created.obligation_id
    assert g.rows() == ["dia 5", "dia 9"]
    again = g.mention("chat_a", "dia 9", 4, keyed=False)
    assert again.obligation_id == created.obligation_id
    assert g.rows() == ["dia 5", "dia 9"]


def test_two_obligations_with_the_same_label_keep_their_own_candidate(g: Growth) -> None:
    one = g.mention("chat_a", "dia 5", 1)
    two = g.mention("chat_b", "dia 5", 2)
    assert one.obligation_id != two.obligation_id
    assert g.rows() == ["dia 5", "dia 5"]
    g.mention("chat_a", "dia 5", 3)
    g.mention("chat_b", "dia 5", 4)
    assert g.rows() == ["dia 5", "dia 5"]


def test_an_erased_row_never_counts_as_live(g: Growth) -> None:
    """Erasing the first window's source erases its candidate; the duplicate check then no
    longer finds a live row for that label, so the next window writes a fresh one."""
    command, event = g.command("chat_a", "dia 5", 1)
    created = g.linker.create_or_link(ctx(), command)
    assert created.obligation_id is not None
    assert g.rows() == ["dia 5"]
    erase_event_body(g.store, ctx(), event.event_id)
    assert g.rows() == []
    with g.store.db.reader() as conn:
        subject = g.linker._subject(conn, ctx(), CONN)
        assert subject is not None
        assert not g.linker._label_already_live(
            conn, ctx(), "window_that_has_no_row", created.obligation_id, subject, BILL, "dia 5"
        )


def test_a_later_mention_of_an_obligation_whose_support_was_erased_still_fails_closed(
    g: Growth,
) -> None:
    """Linking to an obligation whose own evidence was erased is refused by the obligation
    service (unchanged by DR1d), before any candidate is considered."""
    command, event = g.command("chat_a", "dia 5", 1)
    g.linker.create_or_link(ctx(), command)
    erase_event_body(g.store, ctx(), event.event_id)
    with pytest.raises(PaError) as caught:
        g.mention("chat_a", "dia 5", 2)
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert g.rows() == []


def test_replaying_a_written_window_unchanged_writes_nothing_and_changed_is_refused(
    g: Growth,
) -> None:
    command, _ = g.command("chat_a", "dia 5", 1)
    g.linker.create_or_link(ctx(), command)
    again = g.linker.create_or_link(ctx(), command)
    assert again.outcome is LinkOutcome.UNCHANGED
    assert g.rows() == ["dia 5"]
    # The same window, now citing a second message that moves the label.
    second = g.message(
        "chat_a", "Afinal vence em dia 6", command.requested_at + timedelta(minutes=1),
        handle="contact_handle",
    )  # fmt: skip
    g.windows.admit_event(ctx(), second.event_id)
    changed = command.model_copy(
        update={
            "due": TimeWindow(label="dia 6", uncertain=True),
            "evidence": (
                EvidenceRef(
                    source_event_id=second.event_id,
                    revision="1",
                    provider_id=second.provider_id,
                    span_start=15,
                    span_end=20,
                    observed_at=second.observed_at,
                ),
            ),
        }
    )
    with pytest.raises(PaError) as caught:
        g.linker.create_or_link(ctx(), changed)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert g.rows() == ["dia 5"]


def test_a_cancel_with_nothing_to_cancel_writes_no_candidate(g: Growth) -> None:
    result = g.mention("chat_a", "dia 5", 1, intent=LinkIntent.CANCEL)
    assert result.outcome is LinkOutcome.NO_MATCH
    assert g.rows() == []


def test_an_ambiguous_result_has_no_obligation_and_still_writes_its_candidate(g: Growth) -> None:
    g.mention("chat_a", "dia 5", 1)
    g.mention("chat_a", "dia 6", 2)  # a second open bill in the chat
    ambiguous = g.mention("chat_a", "dia 7", 3, keyed=False)
    assert ambiguous.outcome is LinkOutcome.AMBIGUOUS
    assert g.rows() == ["dia 5", "dia 6", "dia 7"]


def test_a_flagged_label_is_skipped_and_never_suppresses_a_clean_later_mention(
    g: Growth, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.ingest import publication

    monkeypatch.setattr(publication, "label_overlaps_strong", lambda text, start, end: True)
    g.mention("chat_a", "dia 5", 1)
    assert g.rows() == []
    assert g.linker.skipped_flagged == 1
    monkeypatch.undo()
    g.mention("chat_a", "dia 5", 2)
    assert g.rows() == ["dia 5"]


def test_a_prior_row_over_the_byte_limit_does_not_crash_the_duplicate_check(g: Growth) -> None:
    g.mention("chat_a", "dia 5", 1)
    with g.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE fact_changes SET payload_json=json_set(payload_json, '$.pad', ?)"
            " WHERE predicate=?",
            ("x" * (MAX_CONTEXT_FACT_BYTES + 10), BILL),
        )
    g.mention("chat_a", "dia 5", 2)  # the unreadable row is not a match, and nothing crashes
    assert len(g.rows()) == 2


def test_the_check_compares_label_text_on_the_night_the_clocks_go_back(g: Growth) -> None:
    first = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)  # 02:30 Brussels, the first time
    second = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)  # 02:30 Brussels, the second time
    g.mention("chat_a", "hoje 02:30", 0, at=first)
    g.mention("chat_a", "hoje 02:30", 0, at=second)
    g.mention("chat_a", "hoje 2h30", 0, at=second + timedelta(days=1), keyed=False)
    assert g.rows() == ["hoje 02:30", "hoje 2h30"]
