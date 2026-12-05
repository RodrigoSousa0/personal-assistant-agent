"""The stored time text is the same on every platform: the database checks its shape."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from pa.db.codec import from_text, to_text


@pytest.mark.parametrize(
    ("moment", "text"),
    [
        (datetime(1, 1, 1, tzinfo=UTC), "0001-01-01T00:00:00.000000Z"),
        (datetime(999, 3, 4, 5, 6, 7, 8, tzinfo=UTC), "0999-03-04T05:06:07.000008Z"),
        (datetime(9999, 12, 31, 23, 59, 59, 999999, tzinfo=UTC), "9999-12-31T23:59:59.999999Z"),
    ],
)
def test_the_year_is_four_digits_and_the_text_reads_back(moment: datetime, text: str) -> None:
    # glibc's %Y writes year 1 as "1"; the CHECK constraint wants ????-??-??T...
    assert to_text(moment) == text
    assert from_text(text) == moment
