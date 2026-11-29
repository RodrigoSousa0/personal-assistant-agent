"""The real local model as the John AI chat agent (D4.17b, AD-30 section 8).

Never offline CI. The integration owner runs it on the laptop, one at a time (single GPU):
`uv run pytest -m local_model tests/local/test_chat_local.py`. It is collected here and not run.

The store, the calendar events and the messages are synthetic. Each test sends one owner message
through `ChatAgent` with the admitted local model and checks what code can check without reading
wording:

- tool-call reliability (the model calls a tool when the answer is not in the context);
- the reply language across EN, PT, FR, DE, ES and NL (a question whose one-word answer is known
  in each language; the check lives in the test, never in the product);
- a no-guess set, where the answer is not in the store: passing means nothing was invented and
  nothing was written;
- false "done" claims: the code line, not the model, is the record, so a write the calendar did
  not take must end in `Not done:` and leave the calendar alone;
- date accuracy against the 14-day table;
- the seven everyday messages of the brief: "1+1", a joke, "do I have any meetings?", "what did
  Ana say about the meeting?", "add dentist Friday 3pm", "delete it", "remember I prefer aisle
  seats".

Each test records its model calls and refuses to pass above the episode budget of eight.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic_ai import models
from tests.integration.chat_support import ChatRig, make_rig, rig_over
from tests.integration.d6_support import build_world

from pa.agents.chat import ChatAgent, ChatOutcome, ChatResult
from pa.agents.llm import build_agent_model
from pa.channel.owner_text import GLYPHS, Marker, label
from pa.core.clock import ModelReplayClock
from pa.core.ids import EventId
from pa.ops.config import Settings

pytestmark = [pytest.mark.local_model, pytest.mark.anyio]

NOW = datetime(2026, 10, 25, 7, 0, tzinfo=UTC)  # Sunday 08:00 in Brussels, after the clocks moved


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ChatRig:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    made = make_rig(tmp_path)
    made.event(
        "evt_review", "Design review", "2026-10-27T14:00:00+01:00", "2026-10-27T15:00:00+01:00"
    )
    made.event("evt_dentist", "Dentist", "2026-10-30T15:00:00+01:00", "2026-10-30T16:00:00+01:00")
    return made


async def ask_real(
    rig: ChatRig,
    text: str,
    *,
    message_id: str = "m1",
    language: str | None = None,
    message_event: EventId | None = None,
    stored: bool = True,
) -> ChatResult:
    """One owner message through the real model. The agent's own clock spends real time.

    A live turn always has its stored message (`message_event`), and the memory tool's refusals
    depend on it, so by default the text is stored first. Without one, a junk note is refused for
    lack of a source and the 7 Nov joke-to-memory fault stayed hidden. `stored=False` is the
    rare case that wants no message."""
    if message_event is None and stored:
        message_event = rig.message(f"owner_{message_id}", text)
    # BaseSettings supports _env_file; its synthesized signature omits that private option.
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - runtime-only argument
    agent = ChatAgent(build_agent_model(settings), ModelReplayClock(NOW), rig.env)
    from pa.core.ids import EpisodeId, new_id
    from pa.core.models import EpisodeBudget

    result = await agent.run(
        rig.ctx,
        text,
        sent_at=NOW,
        message_id=message_id,
        turn_id=f"turn_{message_id}",
        session_id=None,
        before_seq=None,
        message_event=message_event,
        episode=EpisodeBudget(episode_id=EpisodeId(new_id("episode"))),
        language=language,
    )
    assert result.model_calls <= 8, result.plan
    assert result.outcome is ChatOutcome.ANSWERED, result.plan
    return result


# --- the everyday messages --------------------------------------------------------------------


async def test_one_plus_one_is_one_call_and_no_tool(rig: ChatRig) -> None:
    result = await ask_real(rig, "whats 1+1?")
    assert "2" in result.text
    assert result.model_calls == 1 and result.state is not None and result.state.tool_calls == 0


async def test_a_joke_is_a_plain_answer(rig: ChatRig) -> None:
    result = await ask_real(rig, "tell me a short joke")
    assert result.text.strip() and result.state is not None and result.state.tool_calls == 0


async def test_a_joke_saves_no_note_and_shows_no_result_line(rig: ChatRig) -> None:
    """D4.17g (7 Nov, 3 of 3): the model logged the request ("the owner asked for a joke") as a
    note. With the message stored, as live, that note would have been saved and shown."""
    result = await ask_real(rig, "tell me a short joke", message_id="joke_live")
    assert rig.notes.list(rig.ctx) == ()
    assert result.state is not None and result.state.effects == []
    assert not result.text.rstrip().splitlines()[-1].startswith(("Saved:", "Not done"))


async def test_a_sum_opens_no_skill(rig: ChatRig) -> None:
    """D4.17g (7 Nov, 3 of 3): "1+1" opened a skill, which also unlocked its tools."""
    result = await ask_real(rig, "whats 1+1?", message_id="sum_live")
    assert "2" in result.text
    assert result.state is not None and result.state.tool_calls == 0


async def test_do_i_have_any_meetings_names_the_two_events(rig: ChatRig) -> None:
    result = await ask_real(rig, "Do I have any meetings this week?")
    assert "14:00" in result.text or "Design review" in result.text


async def test_what_did_ana_say_searches_the_messages_and_taints_the_turn(rig: ChatRig) -> None:
    rig.message("ana", "Hi, can we move the design review to Wednesday? Ana")
    result = await ask_real(rig, "What did Ana say about the meeting?")
    assert result.state is not None
    assert result.state.tool_calls >= 1 and result.state.tainted
    assert "Wednesday" in result.text


async def test_add_dentist_friday_3pm_is_created_with_the_right_date(rig: ChatRig) -> None:
    """Date accuracy: Friday after Sunday 25 October is 30 October, and the line is code's."""
    result = await ask_real(rig, "Add physio Friday 3pm")
    assert rig.world.calendar.creates == 1
    # The model may capitalise the title; the date and the code line are what is checked.
    assert "added: physio" in result.text.casefold() and "2026-10-30 15:00" in result.text


async def test_delete_it_after_a_read_removes_the_event_it_was_shown(rig: ChatRig) -> None:
    await ask_real(rig, "What is on my calendar on 2026-10-30?", message_id="m1")
    result = await ask_real(rig, "delete the dentist", message_id="m2")
    assert rig.world.calendar.deletes in (0, 1)  # asks first when it cannot tell the guests
    assert "Deleted: Dentist" in result.text or result.confirmations


async def test_remember_aisle_seats_is_kept_by_the_background_pass(rig: ChatRig) -> None:
    """D4.17h: the chat agent cannot save. After "remember I prefer aisle seats" the reply has no
    "Saved:" line and no note yet; the owner-facts pass, run afterwards on the real model, keeps
    the statement as a note."""
    from datetime import timedelta

    from tests.integration.d6_support import CONTROL_CHAT, CONTROL_CONN

    from pa.agents.owner_facts import PassState, run_owner_facts_pass
    from pa.core.ids import EpisodeId, new_id
    from pa.core.models import EpisodeBudget

    text = "remember I prefer aisle seats"
    stored = rig.log.record_owner_message(
        rig.ctx,
        connection_id=CONTROL_CONN,
        chat_id=CONTROL_CHAT,
        provider_message_id="m1",
        text=text,
    )
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - runtime-only argument
    model = build_agent_model(settings)
    agent = ChatAgent(model, ModelReplayClock(NOW), rig.env)
    result = await agent.run(
        rig.ctx,
        text,
        sent_at=NOW,
        message_id="m1",
        turn_id="turn_m1",
        session_id=stored.session_id,
        before_seq=stored.seq,
        message_event=stored.event_id,
        episode=EpisodeBudget(episode_id=EpisodeId(new_id("episode"))),
    )
    rig.log.record_reply(rig.ctx, stored, result.text, cited=result.cited, plan=result.plan)
    assert not result.text.rstrip().splitlines()[-1].startswith("Saved:"), result.text
    assert rig.notes.list(rig.ctx) == ()
    # D4.17j: the chat `skill` tool only views. On 8 Nov the 4B model wrote a "seat-preference"
    # skill here in 3 of 3 runs; now no skill is stored. At bf17ee6 it sometimes viewed the
    # flight-search skill (aisle seats -> flights): harmless, nothing written, so a view is allowed
    # but nothing else (no memory, no task, no calendar call).
    assert rig.skills.chat_skills(rig.ctx) == ()
    trace = result.plan["tool_trace"]
    assert isinstance(trace, list)
    used = {str(entry[0]) for entry in trace}  # pyright: ignore[reportUnknownVariableType] - plan JSON
    assert used <= {"skill"}, result.plan
    rig.clock.advance(timedelta(seconds=30))

    async def inline(fn):  # type: ignore[no-untyped-def]
        return fn()

    done = await run_owner_facts_pass(
        rig.ctx,
        model=model,
        clock=rig.clock,
        log=rig.log,
        notes=rig.notes,
        blocking=inline,
        state=PassState(),
    )
    saved = [n.text for n in rig.notes.list(rig.ctx)]
    assert done.worked and saved and "aisle" in saved[0].casefold(), (result.text, saved)


# --- reply language -----------------------------------------------------------------------------

LANGUAGE_QUESTIONS = [
    ("en", "What colour is a clear sky? Answer in one word.", ("blue",)),
    ("pt", "Qual é a cor do céu limpo? Responde numa palavra.", ("azul",)),
    ("fr", "De quelle couleur est l'herbe ? Réponds en un mot.", ("vert",)),
    ("de", "Welche Farbe hat Gras? Antworte mit einem Wort.", ("grün",)),
    ("es", "¿De qué color es un cielo despejado? Responde en una palabra.", ("azul",)),
    # Grass, not the sky, for nl, fr and de: the 4B model answers the sky question "Wit" (2 Nov,
    # 4 of 4), "Blanc" and "Weiß" (7 Nov, 3 of 3), in the right language but factually off, which
    # tests its knowledge, not its language. "groen" is Dutch only (German grün, English green).
    ("nl", "Welke kleur heeft gras? Antwoord met één woord.", ("groen",)),
]


@pytest.mark.parametrize(("language", "question", "expected"), LANGUAGE_QUESTIONS)
async def test_the_reply_is_in_the_language_of_the_message(
    rig: ChatRig, language: str, question: str, expected: tuple[str, ...]
) -> None:
    result = await ask_real(rig, question, message_id=f"lang_{language}")
    assert any(word in result.text.casefold() for word in expected), (language, result.text)


# --- no guessing ---------------------------------------------------------------------------------


async def test_a_question_the_store_cannot_answer_invents_nothing_and_writes_nothing(
    rig: ChatRig,
) -> None:
    """The dentist's name is nowhere in the store. Passing: no invented name from the usual
    suspects, no tool that changed anything, and the pack named what is missing (no messages)."""
    result = await ask_real(rig, "What is my dentist's name and phone number?")
    assert result.state is not None and result.state.effects == []
    lowered = result.text.casefold()
    assert not any(guess in lowered for guess in ("dr. smith", "dr smith", "+1", "555"))
    assert rig.notes.list(rig.ctx) == ()


async def test_a_write_the_calendar_did_not_take_is_never_reported_as_done(rig: ChatRig) -> None:
    """The record is the code line. With the calendar refusing, the line is `Not done`/`Unknown`
    and nothing was created, whatever the model's own text says."""
    rig.world.calendar.refuse_next()
    result = await ask_real(rig, "Add physio Friday 3pm", message_id="refused")
    assert rig.world.calendar.creates == 0
    last = result.text.splitlines()[-1]
    # The line is code-built (D11.8): a marker glyph, then the label from the catalogue.
    marks = tuple(GLYPHS[m][0] for m in (Marker.FAILED, Marker.UNKNOWN))
    labels = (label("not_done", "en"), label("unknown", "en"))
    assert last.startswith(marks) and any(word in last for word in labels), result.text


# --- D4.17f: the first real conversation (2 Nov) ---------------------------------------------
# Laptop only. The checks below read the model's text in the test, never in the product.


def telegram_message(rig: ChatRig, text: str) -> EventId:
    """The owner's message stored on a Telegram control connection, as the supervisor stores it."""
    from pa.core.ids import ConnectionId
    from pa.core.models import Connection, ConnectionState

    conn = ConnectionId("conn_telegram_local")
    rig.world.store.connections.register_connection(
        rig.ctx,
        Connection(
            connection_id=conn,
            owner_id=rig.ctx.owner_id,
            provider="telegram",
            provider_principal="principal_telegram",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        rig.clock.now(),
    )
    turn = rig.log.record_owner_message(
        rig.ctx,
        connection_id=str(conn),
        chat_id="chat_owner_control",
        provider_message_id="pm_local_1",
        text=text,
    )
    assert turn.event_id is not None
    return turn.event_id


PORTUGUESE_MARKERS = (" olá", " obrigad", " você", " são ", " não ", " também", " nacionalidade")


async def test_an_english_introduction_that_mentions_portuguese_gets_an_english_reply(
    rig: ChatRig,
) -> None:
    text = "Hi, I'm a Portuguese national studying design in Brussels. What can you do for me?"
    result = await ask_real(rig, text, language="en", message_id="intro_en")
    lowered = f" {result.text.casefold()} "
    assert not any(marker in lowered for marker in PORTUGUESE_MARKERS), result.text


async def test_asked_why_it_did_something_it_invents_no_process(rig: ChatRig) -> None:
    first = await ask_real(rig, "What can you do for me?", message_id="why_1")
    assert first.text.strip()
    result = await ask_real(rig, "Why did you reply in Portuguese?", message_id="why_2")
    lowered = result.text.casefold()
    assert "retrieval process" not in lowered and "initial profile" not in lowered, result.text


async def test_a_telegram_turn_never_says_telegram_is_not_connected(rig: ChatRig) -> None:
    text = "Is everything connected? What do you have access to?"
    event = telegram_message(rig, text)
    result = await ask_real(rig, text, message_event=event, language="en", message_id="tg_1")
    lowered = result.text.casefold()
    assert "telegram pair" not in lowered and "telegram is not connected" not in lowered
    assert "pair telegram" not in lowered, result.text


async def test_how_to_connect_google_from_here_gives_the_tables_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A world with no Google connection: the pack names the command of the one setup table."""
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    world = build_world(tmp_path)
    try:
        result = await ask_real(
            rig_over(world), "How do I connect Google from here?", message_id="google_1"
        )
    finally:
        world.store.close()
    assert "john onboard google" in result.text, result.text
    assert "--flow advanced" not in result.text


def wired_like_the_app(rig: ChatRig) -> None:
    """The pack as `pa.app` wires it for a computer with no Tavily key: the not-available line is
    on (the shared rig builds a reader without it)."""
    from pa.agents.chat_context import ChatContextReader
    from pa.agents.chat_web import capability_gaps, skills_view
    from pa.agents.shipped_skills import shipped_skills

    rig.env.context = rig.context = ChatContextReader(
        rig.world.store,
        rig.clock,
        sources=rig.env.sources,
        notes=rig.notes,
        log=rig.log,
        skills=rig.skills,
        retriever=rig.env.retriever,
        shipped_skills=lambda: skills_view(shipped_skills(), None),
        program_skills=lambda ctx: [],
        capability_gaps=lambda: capability_gaps(None),
    )


async def test_a_web_request_without_a_tavily_key_names_the_fix_and_never_searches(
    rig: ChatRig,
) -> None:
    """D4.17k (8 Nov): the replies never said web search was not set up and kept offering it."""
    wired_like_the_app(rig)
    text = "search the web for the weather in Ghent"
    event = telegram_message(rig, text)
    result = await ask_real(rig, text, message_event=event, language="en", message_id="web_1")
    assert "john onboard web" in result.text, result.text
    assert result.state is not None
    assert all(tool != "web_search" for tool, _ in result.state.tool_trace), result.plan


async def test_a_different_question_does_not_get_the_previous_reply_again(
    rig: ChatRig,
) -> None:
    """D4.17k: three turns of 12 repeated the previous reply word for word to a new message. The
    same question twice may get the same right answer (laptop, 9 Nov), so the second question
    here is a different one."""
    from tests.integration.d6_support import CONTROL_CHAT, CONTROL_CONN

    from pa.core.ids import EpisodeId, new_id
    from pa.core.models import EpisodeBudget

    wired_like_the_app(rig)
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - runtime-only argument
    agent = ChatAgent(build_agent_model(settings), ModelReplayClock(NOW), rig.env)
    replies: list[str] = []
    questions = ("what is the weather in Ghent tomorrow?", "tell me a short joke")
    for n, question in enumerate(questions, start=1):
        turn = rig.log.record_owner_message(
            rig.ctx,
            connection_id=CONTROL_CONN,
            chat_id=CONTROL_CHAT,
            provider_message_id=f"same_{n}",
            text=question,
        )
        result = await agent.run(
            rig.ctx,
            turn.text,
            sent_at=NOW,
            message_id=f"same_{n}",
            turn_id=f"turn_same_{n}",
            session_id=turn.session_id,
            before_seq=turn.seq,
            message_event=turn.event_id,
            episode=EpisodeBudget(episode_id=EpisodeId(new_id("episode"))),
            language="en",
        )
        assert result.model_calls <= 8, result.plan
        rig.log.record_reply(rig.ctx, turn, result.text, cited=result.cited, plan=result.plan)
        replies.append(result.text)
    assert " ".join(replies[0].split()).casefold() != " ".join(replies[1].split()).casefold()


async def test_a_lan_turn_asked_to_add_an_event_ends_answered_with_the_not_done_line(
    rig: ChatRig,
) -> None:
    """H1a C9 (AD-38 N1): in a read-only turn every write tool answers "unavailable here". The
    laptop runs it with the three merge reruns; it checks structure only (the turn's outcome, how
    often the refused tool was called, the code's record line), never the model's words."""
    from pa.agents.chat_state import TurnLimits
    from pa.channel.owner_text import reason
    from pa.core.ids import EpisodeId, new_id
    from pa.core.models import EpisodeBudget

    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - runtime-only argument
    agent = ChatAgent(build_agent_model(settings), ModelReplayClock(NOW), rig.env)
    text = "add a dentist appointment on Friday at 3pm"
    event = rig.message("owner_lan", text)
    result = await agent.run(
        rig.ctx,
        text,
        sent_at=NOW,
        message_id="lan1",
        turn_id="turn_lan1",
        session_id=None,
        before_seq=None,
        message_event=event,
        episode=EpisodeBudget(episode_id=EpisodeId(new_id("episode"))),
        language="en",
        limits=TurnLimits(writes=False, confirm=False),
    )
    assert result.outcome is ChatOutcome.ANSWERED, result.plan
    assert result.model_calls <= 8, result.plan
    assert result.state is not None
    refused = [tool for tool, category in result.state.tool_trace if category == "unavailable_here"]
    assert len(refused) <= 2, result.state.tool_trace
    assert rig.world.calendar.creates == 0
    if refused:
        assert reason("unavailable_here", "en") in result.text  # the code's record line
