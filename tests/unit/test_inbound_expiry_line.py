"""`clip_approval_request` finds the expiry line by structure (an ISO date, a clock, a zone
abbreviation), not by a pattern over wording (AD-30, D4.17c). Synthetic text only."""

from __future__ import annotations

import pytest

from pa.channel.inbound import REQUEST_TOO_LONG, clip_approval_request

TAIL = (
    "Valid until 2026-10-28 14:00 CET (Europe/Brussels).\n"
    "Approve: /approve act_1 h n\nDeny: /deny act_1"
)
LIMIT = 200


def long_request(expiry: str = TAIL) -> str:
    return "Move the meeting\n" + "detail line\n" * 60 + expiry


def test_a_request_that_fits_is_sent_whole() -> None:
    text = "Move the meeting\n" + TAIL
    assert clip_approval_request(text, LIMIT) == text


def test_a_long_request_loses_its_three_last_lines_and_says_when_it_expires() -> None:
    clipped = clip_approval_request(long_request(), LIMIT)
    assert len(clipped) <= LIMIT
    assert "Approve:" not in clipped and "Deny:" not in clipped
    assert clipped.endswith(f"{REQUEST_TOO_LONG} It expires at 14:00 CET; ask again after that.")


def test_a_zone_is_optional() -> None:
    expiry = "Valid until 2026-10-28 14:00 (Europe/Brussels).\nApprove: /approve a\nDeny: /deny a"
    assert "It expires at 14:00;" in clip_approval_request(long_request(expiry), LIMIT)


@pytest.mark.parametrize(
    "line",
    [
        "Valid until 2026-13-45 14:00 CET (Europe/Brussels).",  # not a date
        "Valid until 2026-10-28 1400 CET (Europe/Brussels).",  # not a clock
        "Valid until 2026-10-28 14:00 cet (Europe/Brussels).",  # not capitals
        "Valid until 2026-10-28 14:00 CET (Europe/Lisbon).",  # not the display zone
        "Valid until 2026-10-28 14:00 CET EXTRA (Europe/Brussels).",  # one field too many
        "Valid until tomorrow (Europe/Brussels).",
    ],
)
def test_a_line_that_is_not_the_expiry_line_is_not_taken_for_one(line: str) -> None:
    clipped = clip_approval_request(
        long_request(f"{line}\nApprove: /approve a\nDeny: /deny a"), LIMIT
    )
    assert "It expires soon;" in clipped


def test_the_last_expiry_line_wins_when_the_preview_quotes_one() -> None:
    quoted = "Valid until 2026-01-01 09:00 CET (Europe/Brussels).\n"
    text = "Move the meeting\n" + quoted + "detail line\n" * 60 + TAIL
    assert "It expires at 14:00 CET;" in clip_approval_request(text, LIMIT)
