"""A task's evidence list shows each cited span once: a span inside a wider citation of the same
message revision added nothing, and showed the owner the same words twice ("Natal" above the
message that contains it)."""

from __future__ import annotations

from datetime import UTC, datetime

from pa.appserver.views import distinct_spans
from pa.core.ids import EventId
from pa.core.models import EvidenceRef

AT = datetime(2026, 10, 6, 18, 30, tzinfo=UTC)


def ref(event: str, start: int, end: int, revision: str = "r1") -> EvidenceRef:
    return EvidenceRef(
        source_event_id=EventId(event),
        revision=revision,
        provider_id="p",
        span_start=start,
        span_end=end,
        observed_at=AT,
    )


def test_a_span_inside_a_wider_span_of_the_same_message_is_shown_once() -> None:
    wide, inner = ref("e2", 0, 60), ref("e2", 20, 25)
    assert distinct_spans([inner, wide]) == [wide]


def test_the_same_span_twice_is_shown_once() -> None:
    first = ref("e1", 3, 8)
    assert distinct_spans([first, ref("e1", 3, 8)]) == [first]


def test_other_messages_revisions_and_overlaps_stay() -> None:
    refs = [ref("e1", 0, 5), ref("e2", 0, 60), ref("e2", 2, 4, revision="r2"), ref("e2", 50, 70)]
    assert distinct_spans(refs) == refs
