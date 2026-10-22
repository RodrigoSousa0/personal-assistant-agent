"""Interfaces between packages. Contract v1.4, pending Andrei's review.

A port lets one slice call another's service without importing its implementation, so the two
can be built in parallel against the same frozen signature.
"""

from __future__ import annotations

from typing import Protocol

from pa.core.models import LinkResult, ObligationLinkCommand, TrustedContext


class ObligationLinker(Protocol):
    def create_or_link(self, ctx: TrustedContext, command: ObligationLinkCommand) -> LinkResult:
        """The only path that allocates obligation IDs (plan section 7). Idempotent per window:
        applying the same window's command twice returns UNCHANGED the second time."""
        ...
