"""MEM-1 item 37: built, then wired (deep review section 5.3).

The production wiring of `pa run` (`_runtime_parts`) with default settings, as `test_chat_compose`
builds it, gives chat parts whose context builds a pack with the `earlier` and `chats` sections and
whose tool environment serves `search (chats)`. Synthetic data only."""

from __future__ import annotations

import anyio
import pytest

from pa.memory.conversation import CLI_CHAT_ID, ConversationLog
from pa.memory.digest import DigestFields, DigestItem, DigestKind, write_digest_items
from tests.integration.chat_support import Call, Script
from tests.integration.test_ask_john import (  # noqa: F401  (`prepared` is a fixture)
    Prepared,
    prepared,
)
from tests.integration.test_chat_compose import CONTROL, Terminal, chat_world

pytestmark = pytest.mark.anyio


async def test_the_default_wiring_recalls_earlier_messages_and_serves_search_chats(
    prepared: Prepared,  # noqa: F811
) -> None:
    script = Script([Call("search", {"q": "dinner Friday", "scope": "chats"}), "ok"])
    world = chat_world(prepared, script)
    assert world.settings.retrieval_profile.value == "lexical"  # the default, with no hybrid index
    cli = Terminal(world)
    try:
        clock = world.vt.clock
        log = ConversationLog(cli.store, clock)
        earlier = log.record_owner_message(
            cli.ctx,
            connection_id=str(CONTROL),
            chat_id=CLI_CHAT_ID,
            provider_message_id="earlier_session",
            text="the dinner plan for topic3 is on Friday",
        )
        assert earlier.event_id is not None
        log.start_session(cli.ctx)
        write_digest_items(
            cli.store,
            clock,
            cli.ctx,
            [
                DigestItem(
                    DigestFields(
                        DigestKind.PLAN, "Dinner with Ana on Friday", None, "Friday", "Ana"
                    ),
                    (earlier.event_id,),
                )
            ],
            window_id="win_wiring",
        )
        await anyio.to_thread.run_sync(cli.say, "what is the dinner plan on Friday?")
    finally:
        await anyio.to_thread.run_sync(cli.close)
    pack = script.shown[0]
    assert "Earlier messages to John that match this one (oldest first):" in pack
    assert '"the dinner plan for topic3 is on Friday"' in pack
    assert "What John kept from chats: 1 may match (plan 1); read them with search (chats)." in pack
    assert 'chat note | plan | "Dinner with Ana on Friday"' in script.shown[1]
    await world.close()
