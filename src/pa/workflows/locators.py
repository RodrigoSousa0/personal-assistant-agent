"""Resolve a locator ladder on a page, and fingerprint the region a step acts on.

Rungs are tried in the order the workflow lists them; the first that satisfies the step's
expectation wins and its index is reported, so the caller can see a fallback being used.
Matching is exact and never takes a pattern from the workflow: a locator is a value to find, not
a program. A rung that raises (a malformed CSS selector, say) is a miss, not a crash.

A fingerprint is a hash of the accessibility subtree of the target region. Action targets keep
their accessible names (a renamed button is drift); regions that hold data (a result list) keep
only their structure, so changing prices and row counts do not count as drift.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, cast

import anyio
from playwright.async_api import Error, Locator, Page

from pa.core.canonical import content_hash
from pa.workflows.model import Locator as LocatorSpec
from pa.workflows.model import LocatorKind

_POLL_SECONDS = 0.05
_LINE = re.compile(r"^(\s*)- ([A-Za-z]+)")


@dataclass(frozen=True, slots=True)
class Resolution:
    locator: Locator | None
    rung: int | None
    tried: int
    ambiguous: bool = False


def build(scope: Page | Locator, spec: LocatorSpec) -> Locator:
    match spec.kind:
        case LocatorKind.ROLE:
            return scope.get_by_role(cast(Any, spec.value), name=spec.name, exact=True)
        case LocatorKind.LABEL:
            return scope.get_by_label(spec.value, exact=True)
        case LocatorKind.TEST_ID:
            return scope.get_by_test_id(spec.value)
        case LocatorKind.TEXT:
            return scope.get_by_text(spec.value, exact=True)
        case LocatorKind.CSS:
            return scope.locator("css=" + spec.value)


async def _try(
    scope: Page | Locator,
    ladder: tuple[LocatorSpec, ...],
    *,
    exactly_one: bool,
    visible: bool,
) -> Resolution:
    ambiguous = False
    for rung, spec in enumerate(ladder):
        try:
            found = build(scope, spec)
            count = await found.count()
            if count == 0:
                continue
            if exactly_one and count != 1:
                ambiguous = True
                continue
            if visible and not await found.first.is_visible():
                continue
        except Error:
            continue
        return Resolution(found, rung, rung + 1)
    return Resolution(None, None, len(ladder), ambiguous)


async def resolve(
    scope: Page | Locator,
    ladder: tuple[LocatorSpec, ...],
    *,
    exactly_one: bool,
    visible: bool,
    timeout_ms: int,
) -> Resolution:
    """Try every rung in order, repeatedly, until one matches or the time budget is spent."""
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        result = await _try(scope, ladder, exactly_one=exactly_one, visible=visible)
        if result.locator is not None or time.monotonic() >= deadline:
            return result
        await anyio.sleep(_POLL_SECONDS)


def structural_digest(snapshot: str) -> str:
    """Hash of the role paths in an accessibility snapshot, ignoring names, text and counts."""
    stack: list[str] = []
    paths: set[str] = set()
    for line in snapshot.splitlines():
        match = _LINE.match(line)
        if match is None:
            continue
        depth = len(match.group(1)) // 2
        del stack[depth:]
        stack.append(match.group(2))
        paths.add("/".join(stack))
    return content_hash("\n".join(sorted(paths)))


def named_digest(snapshot: str) -> str:
    """Hash of a snapshot with whitespace collapsed; accessible names are part of it."""
    return content_hash(" ".join(snapshot.split()))


async def observe(target: Locator, *, structural: bool, timeout_ms: int) -> tuple[str, str] | None:
    """`(fingerprint, snapshot text)` of the target region, or None when the snapshot cannot be
    taken. The text is what honing reads later (D5.6c); the caller decides whether to keep it."""
    try:
        snapshot = await target.first.aria_snapshot(timeout=timeout_ms)
    except Error:
        return None
    return (structural_digest(snapshot) if structural else named_digest(snapshot)), snapshot


async def fingerprint(target: Locator, *, structural: bool, timeout_ms: int) -> str | None:
    """Fingerprint of the target region, or None when the snapshot cannot be taken."""
    seen = await observe(target, structural=structural, timeout_ms=timeout_ms)
    return None if seen is None else seen[0]
