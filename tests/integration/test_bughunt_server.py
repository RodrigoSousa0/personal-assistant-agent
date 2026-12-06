"""BUGHUNT-SERVER: the app's chat thread after `/new`, over the real supervisor and routes."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.integration.test_chat_routes import asgi, cid, supervisor_app
from tests.integration.test_interface_routing import QUESTION, routing_rig
from tests.integration.test_run_supervisor import running


@pytest.mark.anyio
async def test_new_conversation_starts_an_empty_thread_and_the_next_answer_is_its_own(
    tmp_path: Path,
) -> None:
    q = routing_rig(tmp_path, telegram=False, local_row=False, open_channel=False)
    async with running(q.supervisor()) as sup:
        app, sessions = supervisor_app(sup, q.rig)
        async with asgi(app, sessions) as client:

            async def post(text: str) -> Any:
                return await client.post(
                    "/api/v1/chat/messages",
                    json={"client_id": cid(), "text": text, "language": "en"},
                )

            async def ask(text: str) -> dict[str, Any]:
                posted = await post(text)
                assert posted.status_code == 202, posted.text
                await q.rig.vt.run_for(timedelta(minutes=3))
                turn_id = posted.json()["turn_id"]
                return (await client.get(f"/api/v1/chat/turns/{turn_id}")).json()

            old = await ask(QUESTION)
            assert old["state"] == "answered"
            cdeps = sup.chat_deps()
            assert cdeps is not None
            cdeps.log.start_session(cdeps.ctx)  # what `/new` does (commands are off in this rig)
            listed = (await client.get("/api/v1/chat/turns")).json()
            assert listed["turns"] == [] and listed["more"] is False
            everything = (await client.get("/api/v1/chat/turns?scope=all")).json()
            assert [t["turn_id"] for t in everything["turns"]] == [old["turn_id"]]
            fresh = await ask("And what about tomorrow?")
            assert fresh["state"] == "answered"
            thread = (await client.get("/api/v1/chat/turns")).json()["turns"]
            assert [t["turn_id"] for t in thread] == [fresh["turn_id"]]
