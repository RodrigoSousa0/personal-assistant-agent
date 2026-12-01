"""D4.17k: John says plainly when he cannot do something.

The pack names, in one code-written line, what is not available and its fix; a local `search`
says it is local; an exact repeat of the previous reply gets one re-ask; and an unreliable turn
records which code path ended it, content-free. Synthetic data only."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from pa.agents.chat import REPEAT_NOTE, ChatOutcome
from pa.agents.chat_context import ChatContextReader
from pa.agents.chat_state import TurnState
from pa.agents.chat_tools import LOCAL_SCOPE_LINE, SITES_SCOPE_LINE
from pa.agents.chat_web import capability_gaps, skills_view
from pa.agents.hosted_wait import FALLBACK_KEY, HostedWait, WaitReason
from pa.agents.shipped_skills import shipped_skills
from pa.channel.fallback_text import FALLBACK
from pa.core.ids import EpisodeId, new_id
from pa.core.models import EpisodeBudget
from pa.memory.conversation import CLI_CHAT_ID, Turn
from pa.ops.logging import ACTIVITY_LOGGER
from pa.ops.secrets import SecretStore
from pa.web.search import KEY_NAME, WebSearch, build_web_search
from tests.integration.chat_support import Call, ChatRig, Script, make_rig
from tests.integration.d6_support import CONTROL_CHAT, CONTROL_CONN
from tests.integration.test_chat_quality import stored_message, telegram_connection
from tests.integration.test_web_search import Backend

pytestmark = pytest.mark.anyio


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[ChatRig]:
    made = make_rig(tmp_path)
    yield made
    made.world.store.close()


def web_service(rig: ChatRig, *, key: bool, enabled: bool = True) -> WebSearch:
    secrets = SecretStore(Backend())
    if key:
        secrets.set(KEY_NAME, "tvly-synthetic-key-0123456789")
    return build_web_search(enabled=enabled, secrets=secrets, clock=rig.clock)


def reader(rig: ChatRig, web: WebSearch | None, *, programs: list[str] | None = None):
    """The pack reader as `pa.app` wires it: the capability line follows the web state and the
    programs the owner added."""
    return ChatContextReader(
        rig.world.store,
        rig.clock,
        sources=rig.env.sources,
        notes=rig.notes,
        log=rig.log,
        skills=rig.skills,
        retriever=rig.env.retriever,
        shipped_skills=lambda: skills_view(shipped_skills(), web),
        program_skills=lambda ctx: list(programs or []),
        capability_gaps=lambda: capability_gaps(web),
    )


def pack_of(rig: ChatRig, context: ChatContextReader, event=None):
    state = TurnState("turn_x", "msg_x", rig.clock.now())
    return context.build(
        rig.ctx,
        state,
        "hello",
        session_id=None,
        before_seq=None,
        message_event=event,
    )


def not_available(text: str) -> str | None:
    return next((ln for ln in text.split("\n") if ln.startswith("Not available")), None)


# --- item 1: the capabilities line --------------------------------------------------------------


def test_a_telegram_turn_without_a_tavily_key_says_web_search_is_not_set_up(rig: ChatRig) -> None:
    conn = telegram_connection(rig)
    event = stored_message(rig, "weather in Ghent?", conn=conn)
    pack = pack_of(rig, reader(rig, web_service(rig, key=False)), event)
    line = not_available(pack.text)
    assert line is not None
    assert "web search (not set up; the owner runs `john onboard web`" in line
    assert "This chat: Telegram (connected)." in pack.text
    # It sits with the channel line, in the first section, not somewhere the allocator drops.
    assert pack.sections[0].name == "chat" and line in pack.sections[0].text


def test_a_terminal_turn_gets_the_same_line(rig: ChatRig) -> None:
    conn = telegram_connection(rig)
    event = stored_message(rig, "weather in Ghent?", chat_id=CLI_CHAT_ID, conn=conn)
    line = not_available(pack_of(rig, reader(rig, web_service(rig, key=False)), event).text)
    assert line is not None and "`john onboard web`" in line


def test_a_turn_with_no_message_event_still_gets_the_line(rig: ChatRig) -> None:
    line = not_available(pack_of(rig, reader(rig, None)).text)
    assert line is not None and "`john onboard web`" in line


def test_web_search_turned_off_names_the_setting_not_the_onboarding(rig: ChatRig) -> None:
    web = web_service(rig, key=True, enabled=False)
    line = not_available(pack_of(rig, reader(rig, web)).text)
    assert line is not None and "PA_WEB_SEARCH" in line and "john onboard web" not in line


def test_web_search_that_is_ready_is_not_listed(rig: ChatRig) -> None:
    web = web_service(rig, key=True)
    text = pack_of(rig, reader(rig, web, programs=["files: read a folder"])).text
    assert not_available(text) is None


def test_no_added_servers_is_stated_and_an_added_one_is_not(rig: ChatRig) -> None:
    web = web_service(rig, key=True)
    assert "MCP servers (none added)" in (not_available(pack_of(rig, reader(rig, web)).text) or "")
    added = pack_of(rig, reader(rig, web, programs=["files: read a folder"]))
    assert not_available(added.text) is None


def test_a_source_that_is_not_connected_stays_in_coverage_only(rig: ChatRig) -> None:
    """One place per fact: the capability line never repeats a source's `Connect it with`."""
    line = not_available(pack_of(rig, reader(rig, web_service(rig, key=False))).text)
    assert (
        line is not None and "john whatsapp pair" not in line and "john onboard google" not in line
    )


def test_the_line_fits_the_chat_share_with_the_longest_state(rig: ChatRig) -> None:
    from pa.agents.chat_context import SHARES

    conn = telegram_connection(rig)
    event = stored_message(rig, "hi", conn=conn)
    pack = pack_of(rig, reader(rig, web_service(rig, key=False)), event)
    chat = pack.sections[0]
    assert chat.name == "chat" and chat.tokens <= SHARES["chat"]


# --- item 2: a local search says it is local ----------------------------------------------------


async def test_every_search_result_starts_with_the_local_scope_marker(rig: ChatRig) -> None:
    rig.message("ana", "Ana: lunch on Friday at one")
    for scope in ("messages", "memory", "tasks", "chats"):
        script = Script([Call("search", {"q": "lunch", "scope": scope}), "ok"])
        await rig.turn(script, f"find lunch ({scope})")
        returned = script.shown[1].rsplit("]\n", 1)[-1]
        assert returned.startswith(LOCAL_SCOPE_LINE + "\n"), scope


async def test_a_failed_search_and_a_site_search_carry_a_marker_too(rig: ChatRig) -> None:
    script = Script([Call("search", {"q": "lunch", "scope": "sites"}), "ok"])
    await rig.turn(script, "look in my sites")
    returned = script.shown[1].rsplit("]\n", 1)[-1]
    assert returned.startswith(SITES_SCOPE_LINE + "\n") and "error:" in returned
    bad = Script([Call("search", {"q": ""}), "ok"])
    await rig.turn(bad, "search")
    assert bad.shown[1].rsplit("]\n", 1)[-1].startswith(LOCAL_SCOPE_LINE + "\n")


def test_the_marker_is_not_in_the_tool_description(rig: ChatRig) -> None:
    from pa.agents.chat_tools import core_tools

    search = next(t for t in core_tools(edits=True) if t.name == "search")
    assert "not the web" not in (search.description or "")


# --- item 3: an exact repeat is re-asked once --------------------------------------------------


def previous_exchange(rig: ChatRig, reply: str, *, outcome: str = "answered") -> Turn:
    """An earlier exchange in the current session, then the owner's new message (returned)."""
    first = rig.log.record_owner_message(
        rig.ctx,
        connection_id=CONTROL_CONN,
        chat_id=CONTROL_CHAT,
        provider_message_id="pm_a",
        text="what is the weather?",
    )
    rig.log.record_reply(rig.ctx, first, reply, plan={"outcome": outcome})
    return rig.log.record_owner_message(
        rig.ctx,
        connection_id=CONTROL_CONN,
        chat_id=CONTROL_CHAT,
        provider_message_id="pm_b",
        text="and tomorrow?",
    )


async def ask_again(rig: ChatRig, script: Script, turn: Turn, **kw: object):
    return await rig.turn(
        script,
        turn.text,
        session_id=turn.session_id,
        before_seq=turn.seq,
        message_event=turn.event_id,
        **kw,  # type: ignore[arg-type]  # test passthrough
    )


async def test_an_exact_repeat_gets_one_reask_with_the_code_note(rig: ChatRig) -> None:
    turn = previous_exchange(rig, "I cannot check the weather.")
    # Whitespace and case differ; the words are the same.
    script = Script(["I cannot  CHECK the weather.\n", "Tomorrow I do not know either."])
    result = await ask_again(rig, script, turn)
    assert script.calls == 2 and result.model_calls == 2
    assert REPEAT_NOTE in script.shown[1] and REPEAT_NOTE not in script.shown[0]
    assert result.text == "Tomorrow I do not know either."
    assert result.plan["repeat_reask"] == 1


async def test_a_second_repeat_is_sent_as_it_is(rig: ChatRig) -> None:
    turn = previous_exchange(rig, "I cannot check the weather.")
    script = Script(["I cannot check the weather."])  # the last step repeats
    result = await ask_again(rig, script, turn)
    assert script.calls == 2  # one re-ask, never two
    assert result.outcome is ChatOutcome.ANSWERED
    assert result.text == "I cannot check the weather."
    assert result.plan["repeat_reask"] == 1


async def test_the_reask_respects_the_episode_budget(rig: ChatRig) -> None:
    """With one call left the repeat is sent: a re-ask must not fail the turn."""
    turn = previous_exchange(rig, "I cannot check the weather.")
    one_call = EpisodeBudget(episode_id=EpisodeId(new_id("episode")), max_calls=1)
    script = Script(["I cannot check the weather.", "never reached"])
    result = await ask_again(rig, script, turn, episode=one_call)
    assert script.calls == 1
    assert result.outcome is ChatOutcome.ANSWERED
    assert result.text == "I cannot check the weather."
    assert result.plan["repeat_reask"] == 0


async def test_the_reask_is_charged_to_the_episode(rig: ChatRig) -> None:
    turn = previous_exchange(rig, "I cannot check the weather.")
    script = Script(["I cannot check the weather.", "Different now."])
    result = await ask_again(rig, script, turn)
    assert result.episode.calls_used == 2


async def test_a_different_reply_and_a_first_turn_are_not_reasked(rig: ChatRig) -> None:
    turn = previous_exchange(rig, "I cannot check the weather.")
    script = Script(["Tomorrow is another day."])
    result = await ask_again(rig, script, turn)
    assert script.calls == 1 and result.plan["repeat_reask"] == 0
    fresh = Script(["I cannot check the weather."])
    first = await rig.turn(fresh, "hello")
    assert fresh.calls == 1 and first.plan["repeat_reask"] == 0


async def test_a_failure_line_is_not_a_previous_reply(rig: ChatRig) -> None:
    turn = previous_exchange(rig, "I could not finish that.", outcome="unreliable")
    script = Script(["I could not finish that."])
    result = await ask_again(rig, script, turn)
    assert script.calls == 1 and result.plan["repeat_reask"] == 0


async def test_a_repeat_after_a_record_line_compares_the_words_only(rig: ChatRig) -> None:
    first = rig.log.record_owner_message(
        rig.ctx,
        connection_id=CONTROL_CONN,
        chat_id=CONTROL_CHAT,
        provider_message_id="pm_c",
        text="note it",
    )
    rig.log.record_reply(
        rig.ctx,
        first,
        "Done, noted.\nAdded: a line",
        plan={"outcome": "answered", "record_lines": 1},
    )
    turn = rig.log.record_owner_message(
        rig.ctx,
        connection_id=CONTROL_CONN,
        chat_id=CONTROL_CHAT,
        provider_message_id="pm_d",
        text="again",
    )
    script = Script(["Done, noted.", "Noted already."])
    result = await ask_again(rig, script, turn)
    assert script.calls == 2 and result.plan["repeat_reask"] == 1


# --- item 4: an unreliable turn records why ----------------------------------------------------


class Respond(Script):
    """A scripted model whose every request goes to `fn` (to fail in a chosen way)."""

    def __init__(self, fn) -> None:  # a test double
        super().__init__([])
        self._fn = fn

    @property
    def model(self) -> FunctionModel:
        async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            self.shown.append("")
            return self._fn()

        return FunctionModel(
            respond, model_name="synthetic-chat", profile={"supports_thinking": True}
        )


def activity(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == ACTIVITY_LOGGER]


async def test_an_empty_model_output_is_recorded_as_empty_output(
    rig: ChatRig, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=ACTIVITY_LOGGER)
    script = Respond(lambda: ModelResponse(parts=[], usage=RequestUsage(input_tokens=9)))
    result = await rig.turn(script, "hello")
    assert result.outcome is ChatOutcome.UNRELIABLE
    assert result.plan["reason"] == "empty_output"
    assert "area=chat code=empty_output" in activity(caplog)


async def test_a_tool_call_written_as_text_that_never_ends_is_recorded(
    rig: ChatRig, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=ACTIVITY_LOGGER)
    written = '<tool_call>{"name": "calendar_read", "arguments": {"day": "2026-10-26"}}</tool_call>'
    result = await rig.turn(Script([written]), "what is on Monday?")
    assert result.outcome is ChatOutcome.UNRELIABLE
    assert result.plan["reason"] == "tool_call_as_text"
    assert "area=chat code=tool_call_as_text" in activity(caplog)


async def test_a_model_error_records_its_class_and_not_its_text(
    rig: ChatRig, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=ACTIVITY_LOGGER)

    def fail() -> ModelResponse:
        raise ModelHTTPError(500, "synthetic-chat", body="SECRET-BODY-TEXT")

    result = await rig.turn(Respond(fail), "hello")
    assert result.outcome is ChatOutcome.MODEL_UNAVAILABLE
    assert result.plan["reason"] == "model_error"
    assert result.plan["reason_detail"] == "ModelHTTPError"
    assert "SECRET-BODY-TEXT" not in str(result.plan) + "".join(activity(caplog))
    assert "area=chat code=model_error" in activity(caplog)


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("reason", list(WaitReason))
async def test_a_hosted_wait_ends_the_turn_with_one_sentence_for_its_reason(
    rig: ChatRig, reason: WaitReason, language: str
) -> None:
    """D1.7e item 6: the sentence of the reason, in the owner's language; never "took too long",
    never "try again" at once, and the reason code (not the text) in the stored plan."""

    def wait() -> ModelResponse:
        raise HostedWait(reason)

    result = await rig.turn(Respond(wait), "hello", language=language)
    # The stored text is the plain form: the styled one marks a command with backticks.
    sentence = FALLBACK[language][FALLBACK_KEY[reason]].replace("`", "")
    assert result.outcome is ChatOutcome.MODEL_UNAVAILABLE
    assert result.text == sentence
    assert result.plan["reason"] == "model_waiting" and result.plan["reason_detail"] == reason.value
    for stock in ("budget", "unavailable", "unreliable"):
        assert result.text != FALLBACK[language][stock]
    assert FALLBACK["en"]["budget"] not in result.text  # "That took too long"


async def test_a_timeout_is_recorded(rig: ChatRig, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=ACTIVITY_LOGGER)

    def slow() -> ModelResponse:
        raise TimeoutError

    result = await rig.turn(Respond(slow), "hello")
    assert result.outcome is ChatOutcome.MODEL_UNAVAILABLE
    assert result.plan["reason"] == "timeout"
    assert "area=chat code=timeout" in activity(caplog)


async def test_a_fault_after_a_model_call_records_its_class(
    rig: ChatRig, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=ACTIVITY_LOGGER)

    def bug() -> ModelResponse:
        raise RuntimeError("a bug with SECRET-TEXT")

    result = await rig.turn(Respond(bug), "hello")
    assert result.outcome is ChatOutcome.UNRELIABLE
    assert result.plan["reason"] == "turn_failed"
    assert result.plan["reason_detail"] == "RuntimeError"
    assert "SECRET-TEXT" not in str(result.plan) + "".join(activity(caplog))


async def test_an_answered_turn_has_no_reason(rig: ChatRig) -> None:
    result = await rig.turn(Script(["fine"]), "hello")
    assert "reason" not in result.plan


# --- item 6: how long a replayed taint lasts (AD-30 11; measured, the rule is unchanged) ------


async def test_a_replayed_tainted_reply_taints_only_the_window_after_the_read(
    rig: ChatRig,
) -> None:
    """Changed in D4.20. A reply from a turn that read other people's text taints the turns that
    replay it, inside the window of three exchanges. Their own replies are stored tainted but not
    `tainted_direct`, and such a reply is replayed as a fixed note that taints nothing, so the
    taint ends when the read leaves the window. Before, it lasted for the rest of the session. A
    stored reply without the flag (the first one here) counts as a direct read."""

    def owner(n: int) -> Turn:
        return rig.log.record_owner_message(
            rig.ctx,
            connection_id=CONTROL_CONN,
            chat_id=CONTROL_CHAT,
            provider_message_id=f"t_{n}",
            text=f"hello {n}",
        )

    first = owner(0)
    rig.log.record_reply(rig.ctx, first, "Found it.", plan={"outcome": "answered", "tainted": True})
    taints: list[bool] = []
    for n in range(1, 6):  # five more turns, none of which calls a tool
        turn = owner(n)
        result = await ask_again(rig, Script([f"Answer {n}."]), turn)
        assert result.state is not None and result.state.tool_calls == 0
        taints.append(bool(result.plan["tainted"]))
        rig.log.record_reply(rig.ctx, turn, result.text, cited=result.cited, plan=result.plan)
    assert taints == [True, True, True, False, False]
    rig.log.start_session(rig.ctx)
    fresh = owner(6)
    clean = await ask_again(rig, Script(["Clean."]), fresh)
    assert clean.plan["tainted"] is False
