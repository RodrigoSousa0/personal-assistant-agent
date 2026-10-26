"""A scripted in-memory `SourceAdapter` for tests (synthetic data only, no network).

A script maps a provider page token (None for the first page) to a `FakePage` or to
`CursorExpired`. Like a real adapter, `fetch_page` stamps every event with the batch's owner,
connection and generation. A rebuild (token None) may use its own script, and `expired_tokens`
makes the provider reject those incremental tokens. `on_fetch` runs before each page so a test
can pause the connection mid-sync or assert something about the call.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from pa.core.canonical import content_hash, payload_hash
from pa.core.ids import EventId, new_id
from pa.core.models import (
    AnchorProvenance,
    CursorExpired,
    EventKind,
    ProviderPage,
    RevisionAuthority,
    SourceEvent,
    StagedEvent,
    SyncBatch,
    TemporalAnchor,
    TemporalPrecision,
)

FAKE_OBSERVED_AT = datetime(2026, 10, 26, 8, tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class FakeItem:
    provider_id: str
    text: str
    revision: str = "1"
    kind: EventKind = EventKind.EMAIL


@dataclass(frozen=True, slots=True)
class FakePage:
    items: tuple[FakeItem, ...] = ()
    next_page: str | None = None
    final_token: str | None = None


FetchHook = Callable[[SyncBatch, str | None, str | None], None]


class FakeProvider:
    """Satisfies `SourceAdapter`. `calls` records (token, page) for every fetch."""

    def __init__(
        self,
        pages: Mapping[str | None, FakePage | CursorExpired],
        *,
        provider: str = "fake_mail",
        query: str = "inbox",
        rebuild_pages: Mapping[str | None, FakePage | CursorExpired] | None = None,
        expired_tokens: Collection[str] = (),
        fail_with: Exception | None = None,
        on_fetch: FetchHook | None = None,
    ) -> None:
        self.provider = provider
        self.pages = dict(pages)
        self.rebuild_pages = None if rebuild_pages is None else dict(rebuild_pages)
        self.expired_tokens = set(expired_tokens)
        self.fail_with = fail_with
        self.on_fetch = on_fetch
        self.calls: list[tuple[str | None, str | None]] = []
        self._query = query

    def query_fingerprint(self) -> str:
        return payload_hash({"provider": self.provider, "query": self._query})

    async def fetch_page(
        self, batch: SyncBatch, token: str | None, page: str | None
    ) -> ProviderPage | CursorExpired:
        self.calls.append((token, page))
        if self.on_fetch is not None:
            self.on_fetch(batch, token, page)
        if self.fail_with is not None:
            raise self.fail_with
        if token is not None and token in self.expired_tokens:
            return CursorExpired(provider_status=410)
        script = self.rebuild_pages if token is None and self.rebuild_pages else self.pages
        scripted = script[page]
        if isinstance(scripted, CursorExpired):
            return scripted
        return ProviderPage(
            items=tuple(self.stage_item(batch, item) for item in scripted.items),
            next_page=scripted.next_page,
            final_token=scripted.final_token,
        )

    @staticmethod
    def stage_item(batch: SyncBatch, item: FakeItem) -> StagedEvent:
        event = SourceEvent(
            event_id=EventId(new_id("evt")),
            owner_id=batch.owner_id,
            connection_id=batch.connection_id,
            connection_generation=batch.connection_generation,
            provider_id=item.provider_id,
            revision=item.revision,
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=item.kind,
            provider_principal="principal_fake",
            resource_id=f"thread_{item.provider_id}",
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.CONVENTION,
                at=FAKE_OBSERVED_AT,
                zone="Europe/Brussels",
            ),
            observed_at=FAKE_OBSERVED_AT,
            content_hash=content_hash(item.text),
        )
        return StagedEvent(event=event, body=item.text)
