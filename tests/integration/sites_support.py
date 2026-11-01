"""A synthetic world for the trusted-sites wiring tests (D5.7 part 2): the D6 world (owner, control
chat, fake Telegram adapter) plus one `SitesService`, a `ReferenceIndex` over a `FakeWeb` and an
`OwnerChannelLoop` that shares the service. No socket is opened; every page is synthetic."""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pa.channel.commands import OwnerCommandHandler, OwnerCommandServices
from pa.channel.inbound import OwnerChannelLoop
from pa.channel.owner_router import (
    DurableSeenMessages,
    OwnerChannelConfig,
    OwnerRouter,
    StoredSentMessages,
)
from pa.connectors.base import InboundMessage
from pa.core.ids import EntityId
from pa.core.models import RuntimeMode, TrustedChannel, TrustedContext, issue_trusted_context
from pa.db.store import Store
from pa.memory.chunk_index import ChunkIndex
from pa.memory.feedback import FeedbackService
from pa.memory.identity import IdentityService
from pa.web.commands import SitesCaller, SitesService
from pa.web.crawl import SiteCrawler
from pa.web.reference import ReferenceIndex, ReferenceLimits
from pa.web.registry import SiteRegistry
from tests.integration.d6_support import (
    CONTROL_CHAT,
    CONTROL_CONN,
    OWNER,
    OWNER_HANDLE,
    T0,
    World,
    build_world,
)
from tests.web_support import FakeWeb, page

HOST = "docs.example.org"
BASE = f"https://{HOST}"
CODES = ("ABCDEFGH", "JKMNPQRS", "TUVWXYZ2", "34567892", "ABCD2345", "EFGH6789", "JKMN3456")
_ids = itertools.count(1)


def owner_ctx() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)


def config() -> OwnerChannelConfig:
    return OwnerChannelConfig(
        owner_id=OWNER,
        owner_handle=OWNER_HANDLE,
        control_chat_id=CONTROL_CHAT,
        control_connection_id=CONTROL_CONN,
    )


def msg(text: str, **overrides: Any) -> InboundMessage:
    fields: dict[str, Any] = {
        "connection_id": CONTROL_CONN,
        "provider_message_id": f"pm_{next(_ids)}",
        "chat_id": CONTROL_CHAT,
        "sender_handle": OWNER_HANDLE,
        "sent_at": T0,
        "sender_zone": "Europe/Brussels",
        "text": text,
    }
    fields.update(overrides)
    return InboundMessage(**fields)


@dataclass
class SitesRig:
    w: World
    web: FakeWeb
    registry: SiteRegistry
    chunks: ChunkIndex
    reference: ReferenceIndex
    sites: SitesService
    loop: OwnerChannelLoop
    entity: EntityId

    @property
    def store(self) -> Store:
        return self.w.store

    def caller(self) -> SitesCaller:
        """The same binding the loop uses: the owner, the owner chat, the control chat."""
        return SitesCaller(owner_ctx(), CONTROL_CHAT)

    def say(self, text: str, **overrides: Any) -> str:
        """Send one line as the owner in the control chat; the reply text, or '' when none."""
        before = len(self.w.channel.log)
        self.loop.process(msg(text, **overrides))
        return self.w.channel.log[-1].text if len(self.w.channel.log) > before else ""

    def replies(self) -> int:
        return len(self.w.channel.log)

    def count(self, sql: str, *params: object) -> int:
        with self.store.db.reader() as conn:
            return int(conn.execute(sql, params).fetchone()[0])

    def register(self, url: str = f"{BASE}/docs") -> None:
        """Add and confirm as the owner does in the chat."""
        reply = self.say(f"/sites add {url}")
        assert "/sites confirm" in reply, reply
        code = reply.rsplit("/sites confirm ", 1)[1].split()[0]
        assert "Registered" in self.say(f"/sites confirm {code}")


def serve_docs(web: FakeWeb) -> None:
    web.pages[f"{BASE}/docs"] = page(
        "Guide", "Tea brewing guide start page.", "/docs/tea", "/docs/coffee"
    )
    web.pages[f"{BASE}/docs/tea"] = page(
        "Tea", "Green tea steeps at eighty degrees for two minutes."
    )
    web.pages[f"{BASE}/docs/coffee"] = page("Coffee", "Espresso needs nine bars of pressure.")


def build_rig(tmp_path: Path, *, limits: ReferenceLimits | None = None) -> SitesRig:
    w = build_world(tmp_path)
    web = FakeWeb(clock=w.clock)
    registry = SiteRegistry(w.store)
    chunks = ChunkIndex(w.store)
    chosen = limits or ReferenceLimits()
    crawler = SiteCrawler(web, clock=w.clock, sleep=web.sleep)
    reference = ReferenceIndex(registry, chunks, crawler, clock=w.clock, limits=chosen)
    codes = iter(CODES)
    sites = SitesService(registry, w.clock, limits=chosen, code_source=lambda: next(codes))
    entity = IdentityService(w.store, w.clock).create_entity(owner_ctx(), "Synthetic Owner")
    router = OwnerRouter(
        config(),
        DurableSeenMessages(w.store, OWNER, w.clock),
        w.clock,
        sent=StoredSentMessages(w.store, OWNER),
    )
    handler = OwnerCommandHandler(
        w.approvals,
        OwnerCommandServices(
            store=w.store,
            feedback=FeedbackService(w.store, w.clock),
            channel=config(),
            owner_entity=entity.entity_id,
        ),
    )
    loop = OwnerChannelLoop(
        ctx=owner_ctx(),
        store=w.store,
        config=config(),
        router=router,
        handler=handler,
        adapter=w.channel,
        clock=w.clock,
        sites=sites,
    )
    return SitesRig(w, web, registry, chunks, reference, sites, loop, entity.entity_id)


def store_reply(rig: SitesRig, n: int, cited: tuple[str, ...]) -> None:
    """The owner's question number `n` and John's stored reply to it, citing `cited`."""
    from pa.memory.conversation import ConversationLog

    log = ConversationLog(rig.store, rig.w.clock)
    turn = log.record_owner_message(
        owner_ctx(),
        connection_id=str(CONTROL_CONN),
        chat_id=CONTROL_CHAT,
        provider_message_id=f"q_{n}",
        text=f"question {n}",
    )
    stored = log.record_reply(
        owner_ctx(), turn, f"answer {n} quoting a page", cited=cited, plan={"outcome": "answered"}
    )
    assert stored is not None


def reply_rows(rig: SitesRig) -> list[tuple[str, str, str]]:
    """(text, cited, plan) of every stored assistant turn, oldest first."""
    with rig.store.db.reader() as conn:
        return [
            (r["text"], r["cited_json"], r["plan_json"])
            for r in conn.execute(
                "SELECT text, cited_json, plan_json FROM conversation_turns "
                "WHERE role='assistant' ORDER BY seq"
            )
        ]


def unsent_answer(rig: SitesRig) -> str:
    """An `owner_answer` notice that is proposed and not sent; returns its action ID."""
    from pa.channel.notifications import notify_owner_payload

    payload = notify_owner_payload(
        OWNER, target=CONTROL_CHAT, text="a quote of a page", template="owner_answer"
    )
    proposed = rig.w.actions.propose(
        owner_ctx(),
        payload,
        intent_key="unsent_answer_1",
        now=rig.w.clock.now(),
        target_connection_id=CONTROL_CONN,
    )
    return str(proposed.proposal.action_id)
