"""Parse the named synthetic course list; there is no Leho HTTP/API adapter."""

from __future__ import annotations

from datetime import datetime

from playwright.async_api import Page

from pa.core.models import LehoItem, TimeWindow


async def read_items(page: Page) -> tuple[LehoItem, ...]:
    rows = page.get_by_test_id("leho-item")
    if await rows.count() > 16:
        raise ValueError("course item cap exceeded")
    result: list[LehoItem] = []
    for row in await rows.all():
        key = await row.get_attribute("data-item-id")
        title = await row.get_by_test_id("title").inner_text(timeout=1000)
        raw_due = await row.get_by_test_id("due").get_attribute("datetime", timeout=1000)
        if key is None or raw_due is None:
            raise ValueError("course item is missing a stable ID or deadline")
        due = datetime.fromisoformat(raw_due)
        result.append(
            LehoItem(
                item_id=key,
                title=title,
                due=TimeWindow(start=due, end=due, zone="Europe/Brussels", uncertain=False),
            )
        )
    if len({item.item_id for item in result}) != len(result):
        raise ValueError("duplicate course item identity")
    return tuple(result)
