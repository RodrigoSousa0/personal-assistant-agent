"""The structural bulk gate, the sender list and the counters (D3.x). Synthetic data only.

Nothing here reads wording: every signal is a header's presence or a value from a closed set.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pa.connectors.gmail_filter import (
    BulkHeaders,
    BulkReason,
    FilterCounters,
    SenderExclusions,
    classify_bulk,
    excluded_by,
    normalise_sender,
    sender_key,
    summary,
)
from pa.core.clock import VirtualClock
from pa.core.results import ErrorCategory, PaError

NOON = datetime(2026, 11, 8, 12, tzinfo=UTC)


# --- the signals --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("headers", "reason"),
    [
        (BulkHeaders(list_unsubscribe="<mailto:u@example.test>"), BulkReason.LIST_UNSUBSCRIBE),
        (BulkHeaders(list_unsubscribe=""), BulkReason.LIST_UNSUBSCRIBE),  # presence, not content
        (BulkHeaders(list_id="<news.example.test>"), BulkReason.LIST_ID),
        (BulkHeaders(precedence="bulk"), BulkReason.PRECEDENCE),
        (BulkHeaders(precedence=" List "), BulkReason.PRECEDENCE),
        (BulkHeaders(precedence="JUNK"), BulkReason.PRECEDENCE),
        (BulkHeaders(auto_submitted="auto-generated"), BulkReason.AUTO_SUBMITTED),
        (BulkHeaders(auto_submitted="auto-replied; owner=x"), BulkReason.AUTO_SUBMITTED),
        (BulkHeaders(auto_response_suppress="All"), BulkReason.AUTO_RESPONSE_SUPPRESS),
        (BulkHeaders(auto_response_suppress="DR, OOF"), BulkReason.AUTO_RESPONSE_SUPPRESS),
        (BulkHeaders(auto_response_suppress="AutoReply"), BulkReason.AUTO_RESPONSE_SUPPRESS),
    ],
)
def test_each_header_signal_marks_a_message_bulk(headers: BulkHeaders, reason: BulkReason) -> None:
    assert classify_bulk(headers) is reason


@pytest.mark.parametrize(
    "headers",
    [
        BulkHeaders(),
        BulkHeaders(precedence="first-class"),  # a value outside the closed set
        BulkHeaders(precedence=""),
        BulkHeaders(auto_submitted="no"),
        BulkHeaders(auto_submitted=" No ; x=y"),
        BulkHeaders(auto_response_suppress="DR, RN"),  # delivery-report flags are not bulk
    ],
)
def test_a_normal_message_or_a_non_bulk_value_passes(headers: BulkHeaders) -> None:
    assert classify_bulk(headers) is None


def test_one_reason_per_message_in_a_fixed_order() -> None:
    both = BulkHeaders(list_id="<l>", precedence="bulk", auto_submitted="auto-generated")
    assert classify_bulk(both) is BulkReason.LIST_ID


# --- addresses ----------------------------------------------------------------------------------


def test_normalisation_lowercases_and_converts_the_domain_to_punycode() -> None:
    assert normalise_sender("  News@Shop.Example.TEST ") == "news@shop.example.test"
    assert normalise_sender("@Shop.Example.TEST") == "@shop.example.test"
    assert normalise_sender("Info@Bücher.example") == "info@xn--bcher-kva.example"
    assert normalise_sender("@Bücher.example") == "@xn--bcher-kva.example"
    # The punycode spelling and the Unicode spelling are the same entry.
    assert normalise_sender("@xn--bcher-kva.example") == normalise_sender("@BÜcher.example")


@pytest.mark.parametrize(
    "text",
    [
        *("", "no-at-sign", "a@b@c.example", "@", "x@", "x@nodot", "@a..b.example"),
        *("x y@a.example", "x@a.example‮", "x​@a.example", "x@.example", "x@example."),
    ],
)
def test_a_malformed_sender_is_invalid_input(text: str) -> None:
    with pytest.raises(PaError) as caught:
        normalise_sender(text)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_a_domain_entry_covers_the_domain_and_not_its_subdomains() -> None:
    listed = {"@shop.example.test", "friend@mail.example.test"}
    assert excluded_by("anyone@shop.example.test", listed)
    assert excluded_by("ANYONE@SHOP.EXAMPLE.TEST", listed)
    assert not excluded_by("anyone@news.shop.example.test", listed)
    assert excluded_by("friend@mail.example.test", listed)
    assert not excluded_by("other@mail.example.test", listed)
    assert not excluded_by(None, listed)
    assert sender_key("not an address") is None


def test_the_header_form_and_the_typed_form_of_an_idn_sender_match() -> None:
    assert excluded_by("Info@Bücher.example", {"@xn--bcher-kva.example"})
    assert excluded_by("info@xn--bcher-kva.example", {normalise_sender("@bücher.example")})


# --- the owner's list ---------------------------------------------------------------------------


def test_add_list_and_remove_round_trip_and_survive_a_new_reader(tmp_path: Path) -> None:
    store = SenderExclusions(tmp_path / "gmail")
    assert store.senders() == ()
    assert store.add("Promo@Shop.Example.test") == ("promo@shop.example.test", True)
    assert store.add("promo@shop.example.test") == ("promo@shop.example.test", False)
    assert store.add("@news.example.test") == ("@news.example.test", True)
    assert SenderExclusions(tmp_path / "gmail").senders() == (
        "@news.example.test",
        "promo@shop.example.test",
    )
    assert store.remove("@NEWS.example.test") == ("@news.example.test", True)
    assert store.remove("@news.example.test") == ("@news.example.test", False)
    assert store.senders() == ("promo@shop.example.test",)


def test_a_running_reader_sees_a_change_made_by_another_writer(tmp_path: Path) -> None:
    reader = SenderExclusions(tmp_path)
    assert reader.read() == frozenset()
    SenderExclusions(tmp_path).add("@shop.example.test")
    assert reader.read() == frozenset({"@shop.example.test"})


@pytest.mark.parametrize("content", [b"not json", b"[]", b'{"senders": "x"}', b'{"senders": [1]}'])
def test_an_unreadable_list_fails_closed(tmp_path: Path, content: bytes) -> None:
    (tmp_path / "excluded-senders.json").write_bytes(content)
    with pytest.raises(PaError) as caught:
        SenderExclusions(tmp_path).read()
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    with pytest.raises(PaError):
        SenderExclusions(tmp_path).add("@shop.example.test")  # never overwrites what it cannot read


def test_an_oversized_list_file_fails_closed(tmp_path: Path) -> None:
    (tmp_path / "excluded-senders.json").write_bytes(b" " * (256 * 1024 + 1))
    with pytest.raises(PaError):
        SenderExclusions(tmp_path).read()


# --- counters -----------------------------------------------------------------------------------


def test_counters_add_per_reason_and_day_and_keep_no_content(tmp_path: Path) -> None:
    clock = VirtualClock(NOON)
    counters = FilterCounters(tmp_path, clock)
    counters.record({BulkReason.LIST_UNSUBSCRIBE: 2, BulkReason.PRECEDENCE: 1})
    counters.record({BulkReason.LIST_UNSUBSCRIBE: 35})
    counters.record({})
    assert counters.today() == {"list_unsubscribe": 37, "precedence": 1}
    assert counters.total_today() == 38
    stored = json.loads((tmp_path / "filtered-mail.json").read_text(encoding="utf-8"))
    assert stored == {"days": {"2026-11-08": {"list_unsubscribe": 37, "precedence": 1}}}


def test_counters_roll_over_at_the_owners_local_midnight(tmp_path: Path) -> None:
    clock = VirtualClock(datetime(2026, 11, 8, 22, 30, tzinfo=UTC))  # 23:30 in Brussels
    counters = FilterCounters(tmp_path, clock)
    counters.record({BulkReason.LIST_ID: 1})
    clock.advance(timedelta(hours=1))  # 00:30 on the 9th in Brussels
    assert counters.today() == {}
    counters.record({BulkReason.LIST_ID: 4})
    assert counters.today() == {"list_id": 4}


def test_a_damaged_counter_file_reads_as_empty_and_does_not_stop_a_write(tmp_path: Path) -> None:
    (tmp_path / "filtered-mail.json").write_bytes(b"\x00garbage")
    counters = FilterCounters(tmp_path, VirtualClock(NOON))
    assert counters.today() == {}
    counters.record({BulkReason.AUTO_SUBMITTED: 3})
    assert counters.today() == {"auto_submitted": 3}


def test_summary_reports_counts_and_the_number_of_excluded_senders(tmp_path: Path) -> None:
    clock = VirtualClock(NOON)
    FilterCounters(tmp_path, clock).record({BulkReason.EXCLUDED_SENDER: 2})
    SenderExclusions(tmp_path).add("@shop.example.test")
    assert summary(tmp_path, clock) == ({"excluded_sender": 2}, 1)
