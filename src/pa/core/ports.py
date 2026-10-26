"""Interfaces between packages. Contract v1.4, pending Andrei's review.

A port lets one slice call another's service without importing its implementation, so the two
can be built in parallel against the same frozen signature.
"""

from __future__ import annotations

from typing import Protocol

from pa.core.models import (
    CursorExpired,
    LinkResult,
    ObligationLinkCommand,
    ProviderPage,
    SyncBatch,
    TrustedContext,
)


class ObligationLinker(Protocol):
    def create_or_link(self, ctx: TrustedContext, command: ObligationLinkCommand) -> LinkResult:
        """The only path that allocates obligation IDs (plan section 7). Idempotent per window:
        applying the same window's command twice returns UNCHANGED the second time."""
        ...


class SourceAdapter(Protocol):
    """A read-only provider adapter (D3.1-D3.4). Trusted code builds it for one owner and one
    connection; it reports provider-normalized events and never decides obligations, never
    writes to the provider and never touches the database.

    `fetch_page` stamps every event with the batch's owner, connection and generation. `token`
    is the published cursor token for an incremental batch and None for a rebuild; `page` is the
    provider's page token inside this batch. Network I/O happens here, outside any transaction.
    """

    provider: str

    def query_fingerprint(self) -> str:
        """`payload_hash` of the canonical query parameters (calendar ID, label filter, chat
        selection), so cursors are query-scoped and a changed query starts its own cursor."""
        ...

    async def fetch_page(
        self, batch: SyncBatch, token: str | None, page: str | None
    ) -> ProviderPage | CursorExpired: ...
