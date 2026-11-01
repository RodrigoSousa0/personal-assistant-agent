"""D5.7 part 2, acceptance 4 (intent) and 9: "add example.org as a trusted site" in plain words.

The D4.12 intent role labels the owner's message; `NlActions` proposes the site through the same
shared `SitesService` the `/sites` command uses, for the address that code found in the owner's own
words. The sentence never confirms: only `/sites confirm <code>` does. Synthetic data only; the
model is a scripted function.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pa.agents.intent import Clarify, IntentLabel, ValidIntent
from pa.channel.nl_actions import NlActions
from pa.channel.plain_action import plain_action
from pa.core.ids import EpisodeId
from pa.core.models import EpisodeBudget
from pa.memory.conversation import Turn
from tests.integration.d6_support import CONTROL_CHAT, CONTROL_CONN, OWNER, T0
from tests.integration.sites_support import (
    BASE,
    CODES,
    HOST,
    SitesRig,
    build_rig,
    owner_ctx,
)

pytestmark = pytest.mark.anyio

CODE = f"{CODES[0][:4]}-{CODES[0][4:]}"
ADD = ValidIntent(IntentLabel.ADD_SITE)


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[SitesRig]:
    built = build_rig(tmp_path)
    yield built
    built.store.close()


def actions(rig: SitesRig, *, sites: bool = True) -> NlActions:
    return NlActions(
        rig.w.store,
        rig.w.clock,
        owner_id=OWNER,
        control_connection_id=CONTROL_CONN,
        control_chat_id=CONTROL_CHAT,
        owner_entity=rig.entity,
        sites=rig.sites if sites else None,
    )


def turn(text: str, seq: int = 1) -> Turn:
    return Turn(
        seq=seq,
        session_id="session_1",
        role="owner",
        text=text,
        created_at=T0,
        provider_message_id=f"tg_{seq}",
    )


def registered(rig: SitesRig) -> list[str]:
    return [s.site.host for s in rig.registry.stats(owner_ctx())]


def test_a_plain_request_proposes_the_site_and_registers_nothing(rig: SitesRig) -> None:
    reply = actions(rig).execute(owner_ctx(), turn(f"add {HOST}/docs as a trusted site"), ADD)

    assert reply.outcome == "site_proposed"
    assert "Nothing is added yet" in reply.text and f"Site: {HOST}" in reply.text
    assert f"/sites confirm {CODE}" in reply.text
    assert registered(rig) == []


def test_the_conversation_keeps_the_proposal_without_its_code(rig: SitesRig) -> None:
    reply = actions(rig).execute(owner_ctx(), turn(f"add {HOST} as a trusted site"), ADD)

    assert reply.log_text is not None and CODE not in reply.log_text
    assert "/sites confirm" not in reply.log_text and f"Site: {HOST}" in reply.log_text
    assert CODE in reply.text  # the owner is sent the code that the log does not keep


def test_only_the_owners_confirm_line_registers_it_and_the_service_is_the_loops_own(
    rig: SitesRig,
) -> None:
    actions(rig).execute(owner_ctx(), turn(f"add {HOST}/docs as a trusted site"), ADD)

    # Plain words never confirm, whatever they say.
    for words in ("yes", "yes confirm it", f"confirm {CODE}", f"approved {CODE}"):
        rig.say(words)
    assert registered(rig) == []

    done = rig.say(f"/sites confirm {CODE}")  # through the Telegram loop: the same service

    assert done.startswith(f"Registered {HOST}") and registered(rig) == [HOST]


def test_the_address_is_the_owners_not_the_models(rig: SitesRig) -> None:
    # A model that was steered names another host as its target; nothing of that is used.
    intent = ValidIntent(IntentLabel.ADD_SITE, target_text="evil.example")
    reply = actions(rig).execute(owner_ctx(), turn(f"add {HOST} as a trusted site"), intent)

    assert f"Site: {HOST}" in reply.text and "evil.example" not in reply.text


@pytest.mark.parametrize(
    "text",
    [
        "add a trusted site please",
        "add a.example.org and b.example.org as trusted sites",
        "add owner@example.org as a source",
    ],
)
def test_no_address_or_two_addresses_ask_which(rig: SitesRig, text: str) -> None:
    reply = actions(rig).execute(owner_ctx(), turn(text), ADD)

    assert reply.outcome == f"clarify_{Clarify.NEED_SITE.value}" and "/sites add" in reply.text
    assert registered(rig) == [] and "/sites confirm" not in reply.text


@pytest.mark.parametrize(
    "address",
    ["http://docs.example.org", "https://127.0.0.1/", "https://10.0.0.5/", "https://x.local/"],
)
def test_a_refused_address_gets_a_fixed_sentence_and_no_code(rig: SitesRig, address: str) -> None:
    reply = actions(rig).execute(owner_ctx(), turn(f"add {address} as a trusted site"), ADD)

    assert reply.outcome.startswith("refused_") and "/sites confirm" not in reply.text
    assert "127.0.0.1" not in reply.text and "10.0.0.5" not in reply.text
    assert registered(rig) == []


@pytest.mark.parametrize(
    "address", ["https://u:p@docs.example.org/", "localhost"]
)  # pragma: allowlist secret
def test_what_is_not_an_address_at_all_is_asked_about_and_never_echoed(
    rig: SitesRig, address: str
) -> None:
    reply = actions(rig).execute(owner_ctx(), turn(f"add {address} as a trusted site"), ADD)

    assert reply.outcome == f"clarify_{Clarify.NEED_SITE.value}"
    assert ":p@" not in reply.text and "/sites confirm" not in reply.text


def test_without_a_sites_service_the_action_says_it_is_not_available(rig: SitesRig) -> None:
    reply = actions(rig, sites=False).execute(
        owner_ctx(), turn(f"add {HOST} as a trusted site"), ADD
    )

    assert reply.outcome == "unsupported" and "not available" in reply.text


def test_an_expired_proposal_cannot_be_confirmed(rig: SitesRig) -> None:
    actions(rig).execute(owner_ctx(), turn(f"add {HOST} as a trusted site"), ADD)
    rig.w.clock.advance(timedelta(minutes=11))

    assert rig.say(f"/sites confirm {CODE}") == "That code has expired. Ask for a new one."
    assert registered(rig) == []


async def inline(fn):  # type: ignore[no-untyped-def]  # a BlockingRunner that runs in place
    return fn()


def scripted(label: str, calls: list[str]) -> FunctionModel:
    record = dict(
        intent=label,
        decision=None,
        title=None,
        when_text=None,
        old_when_text=None,
        day_text=None,
        target_text="evil.example",
        ordinal=None,
        ambiguous=False,
        skill=None,
    )

    async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        calls.append("intent")
        return ModelResponse(parts=[TextPart(json.dumps(record))])

    return FunctionModel(
        respond,
        model_name="synthetic-intent",
        profile={"supports_thinking": True, "supports_json_schema_output": True},
    )


async def test_the_whole_path_from_words_to_a_proposal_uses_one_model_call(
    rig: SitesRig,
) -> None:
    calls: list[str] = []
    outcome, episode = await plain_action(
        scripted("add_site", calls),
        rig.w.clock,
        actions(rig),
        owner_ctx(),
        turn(f"add {HOST}/docs as a trusted site"),
        EpisodeBudget(episode_id=EpisodeId("episode_sites")),
        blocking=inline,
        recent=lambda: (),
    )

    assert outcome is not None and calls == ["intent"] and episode.calls_used == 1
    assert f"/sites confirm {CODE}" in outcome.send_text and CODE not in outcome.log_text
    assert outcome.plan["outcome"] == "site_proposed" and "evil.example" not in outcome.send_text
    assert registered(rig) == []


async def test_a_model_that_says_add_site_for_other_words_makes_no_proposal(
    rig: SitesRig,
) -> None:
    # "remove" is a cue word of the gate, the model labels it add_site, and the message has no add
    # word and no site word: validation turns the label into a question, not a proposal.
    calls: list[str] = []
    outcome, _ = await plain_action(
        scripted("add_site", calls),
        rig.w.clock,
        actions(rig),
        owner_ctx(),
        turn(f"remove {BASE}/old page"),
        EpisodeBudget(episode_id=EpisodeId("episode_sites")),
        blocking=inline,
        recent=lambda: (),
    )

    assert outcome is not None and "/sites confirm" not in outcome.send_text
    assert registered(rig) == [] and rig.sites.listing(rig.caller()).startswith("No trusted sites")
