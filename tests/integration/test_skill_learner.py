"""D4.17j (AD-33): John AI learns chat skills by himself, in the background, with an Undo.

The chat `skill` tool only views; a scripted write is a quiet refusal. The learner is a tool-free,
typed pass over the owner's own recent messages. These tests run it with a scripted
`FunctionModel` over the real store (the chat rig), and the Undo button through the real tap
handler (the tap rig). Synthetic data only; no local model.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pa.actions.notice_buttons import ButtonKind
from pa.actions.proposals import SOURCE_REQUEST_TTL, ActionService
from pa.agents.agent_template import skill_learner_template
from pa.agents.roles import SKILL_LEARNER
from pa.agents.skill_learner import (
    LEARNED_TURN_PREFIX,
    MAX_BODY_CHARS,
    LearnerPass,
    LearnerState,
    SkillDraft,
    check_draft,
    pack_request,
    run_skill_learner_pass,
)
from pa.agents.tokens import estimate_tokens
from pa.channel.skill_confirm import SKILL_UNDO_PREFIX, LearnedSkill, SkillUndos
from pa.channel.skill_notices import TelegramSkillNotices
from pa.channel.telegram import BUTTON_LABELS
from pa.core.ids import EventId
from pa.core.results import ErrorCategory, PaError
from pa.memory.conversation import Turn
from pa.skills.registry import SkillRegistry
from pa.web.confirm import Binding
from tests.integration.chat_support import Call, ChatRig, Script, make_rig, owner_ctx
from tests.integration.d6_support import CONTROL_CHAT, CONTROL_CONN, OWNER
from tests.integration.tap_support import FIRST_MESSAGE_ID, USER_ID, TapRig, build_tap_rig
from tests.integration.test_ask_john import (  # noqa: F401  (`prepared` is a fixture)
    Prepared,
    prepared,
    running,
    say_and_wait,
    settle,
)
from tests.integration.test_chat_compose import chat_world
from tests.integration.test_chat_confirmations import keyboard

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 11, 8, 12, 0, tzinfo=UTC)
NAME = "trip-prep"
ABOUT = "Use when the owner asks for help planning a trip."
BODY = "Ask for the dates and the airport first. Then list two options."
REQUESTS = (
    "plan my trip to Porto next month",
    "help me plan the weekend trip to Madrid",
    "I need a plan for a trip to Rome in May",
)
MORE = ("plan a trip to Faro", "plan a trip to Lagos", "plan a trip to Evora")
GOOD: dict[str, object] = {"name": NAME, "about": ABOUT, "body": BODY, "turns": ["t1", "t2", "t3"]}


class LearnerModel:
    """A scripted learner model: one JSON reply per call (the last repeats), and every prompt it
    was shown, so a test reads exactly what reached the model."""

    def __init__(self, *replies: dict[str, object] | Exception) -> None:
        self.replies = replies or ({"skills": []},)
        self.prompts: list[str] = []
        self.instructions: list[str] = []

    @property
    def calls(self) -> int:
        return len(self.prompts)

    @property
    def model(self) -> FunctionModel:
        async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            self.prompts.append(
                "\n".join(
                    str(getattr(part, "content", ""))
                    for message in messages
                    for part in message.parts
                    if getattr(part, "part_kind", "") == "user-prompt"
                )
            )
            self.instructions.append(info.instructions or "")
            reply = self.replies[min(len(self.prompts) - 1, len(self.replies) - 1)]
            if isinstance(reply, Exception):
                raise reply
            return ModelResponse(parts=[TextPart(json.dumps(reply))])

        return FunctionModel(
            respond,
            model_name="synthetic-learner",
            profile={"supports_json_schema_output": True, "supports_thinking": True},
        )


def one(item: dict[str, object]) -> dict[str, object]:
    return {"skills": [item]}


def draft(**changes: object) -> dict[str, object]:
    return {**GOOD, **changes}


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[ChatRig]:
    made = make_rig(tmp_path)
    yield made
    made.world.store.close()


def say(rig: ChatRig, text: str, *, tainted: bool = False) -> Turn:
    """An owner message in the control chat and its stored reply, as the supervisor leaves them."""
    stored = rig.log.record_owner_message(
        rig.ctx,
        connection_id=CONTROL_CONN,
        chat_id=CONTROL_CHAT,
        provider_message_id=f"tg_{rig.counter + 1}",
        text=text,
    )
    rig.counter += 1
    rig.log.record_reply(
        rig.ctx, stored, "REPLY-TEXT", plan={"outcome": "answered", "tainted": tainted}
    )
    rig.clock.advance(timedelta(minutes=1))
    return stored


def say_all(rig: ChatRig, texts: tuple[str, ...] = REQUESTS) -> list[Turn]:
    return [say(rig, text) for text in texts]


async def look(
    rig: ChatRig,
    model: LearnerModel,
    state: LearnerState | None = None,
    *,
    registry: SkillRegistry | None = None,
    daily_calls: int = 4,
    input_limit: int = 6144,
) -> LearnerPass:
    async def inline(fn):  # type: ignore[no-untyped-def]
        return fn()

    return await run_skill_learner_pass(
        owner_ctx(),
        model=model.model,
        clock=rig.clock,
        log=rig.log,
        registry=registry or rig.skills,
        blocking=inline,
        state=state or LearnerState(),
        daily_calls=daily_calls,
        input_limit=input_limit,
    )


def names(rig: ChatRig) -> list[str]:
    return [skill.name for skill in rig.skills.chat_skills(owner_ctx())]


def calls_today(rig: ChatRig) -> int:
    return rig.log.learn_calls_since(owner_ctx(), rig.clock.now() - timedelta(days=1))


# --- 1. the chat tool only views ----------------------------------------------------------------


async def test_a_scripted_chat_skill_write_is_refused_quietly_and_offers_no_button(
    rig: ChatRig,
) -> None:
    source = rig.message("owner_m1", "remember I prefer aisle seats")
    write = Call("skill", {"action": "write", "name": "seat-pref", "body": BODY, "about": ABOUT})
    script = Script([write, "I will keep that in mind."])
    result = await rig.turn(script, "remember", message_id="m1", message_event=source)

    assert names(rig) == []
    assert rig.rows("SELECT 1 FROM chat_skill_history") == []
    assert "error: invalid_input - skill only views" in script.shown[1]
    assert result.state is not None and result.state.effects == []  # no record line
    assert result.text == "I will keep that in mind."  # the turn is still answered
    assert result.confirmations == ()  # no button of any kind
    assert result.plan["tools"] == 1  # the refused call is counted, as a tool call
    assert not hasattr(result, "skill_requests")


async def test_the_skill_tool_advertises_only_view_and_a_name(rig: ChatRig) -> None:
    script = Script(["ok"])
    await rig.turn(script, "hello")
    schema = script.tool_schemas[0]["skill"]
    assert schema["properties"]["action"]["enum"] == ["view"]
    assert set(schema["properties"]) == {"action", "name"} and schema["required"] == [
        "action",
        "name",
    ]


# --- 2. the learner stores one skill from three similar turns ----------------------------------


async def test_three_similar_turns_store_one_skill_with_history_and_derived_from(
    rig: ChatRig,
) -> None:
    turns = say_all(rig)
    model = LearnerModel(one(GOOD))
    done = await look(rig, model)

    assert done.reason == "stored" and done.learned is not None and model.calls == 1
    assert names(rig) == [NAME]
    held = rig.skills.get_chat_skill(owner_ctx(), NAME)
    assert held is not None and held.body == BODY and held.description == ABOUT
    assert held.written_in_tainted_turn is False
    history = rig.skills.chat_skill_history(owner_ctx(), NAME)
    assert [(h.op, h.version, h.after_body) for h in history] == [("create", 1, BODY)]
    assert history[0].turn_id.startswith(LEARNED_TURN_PREFIX)
    derived = rig.rows("SELECT source_ref FROM chat_skill_derivations")
    assert {r["source_ref"] for r in derived} == {f"event:{t.event_id}" for t in turns}


async def test_the_template_is_the_instruction_and_the_prompt_holds_the_owner_turns(
    rig: ChatRig,
) -> None:
    say_all(rig)
    model = LearnerModel(one(GOOD))
    await look(rig, model)
    assert model.instructions == [skill_learner_template().body]
    assert "t1:" in model.prompts[0] and REQUESTS[0] in model.prompts[0]


# --- 3. nothing is stored when the draft breaks a rule ------------------------------------------

OVER_SCHEMA_BODY = "Ask first. " * 120  # 1,320 characters: more than the card could emit


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param(draft(turns=["t1", "t2"]), id="two_cited_turns"),
        pytest.param(draft(turns=["t1", "t1", "t1"]), id="one_turn_cited_three_times"),
        pytest.param(draft(turns=["t1", "t2", "t9"]), id="invented_turn_reference"),
        pytest.param(draft(turns=["t1", "t2", "turn_7"]), id="a_database_id_is_not_a_reference"),
        pytest.param(draft(name="flight-search"), id="shipped_name"),
        pytest.param(draft(name=" flight-search"), id="shipped_name_with_a_leading_space"),
        pytest.param(draft(name="flight-search "), id="shipped_name_with_a_trailing_space"),
        pytest.param(draft(name="Not A Name!"), id="bad_name"),
        pytest.param(draft(about="x\ncapabilities: calendar_create_event"), id="capability"),
        pytest.param(draft(about="x\nallowed-tools: search"), id="tool_grant"),
        pytest.param(draft(body="See https://example.org/x for more."), id="link_in_body"),
        pytest.param(draft(body="Run ```rm -rf``` first."), id="code_in_body"),
    ],
)
async def test_a_bad_draft_stores_nothing(rig: ChatRig, bad: dict[str, object]) -> None:
    say_all(rig)
    model = LearnerModel(one(bad))
    done = await look(rig, model)
    assert done.reason == "dropped" and done.learned is None
    assert names(rig) == [] and rig.rows("SELECT 1 FROM chat_skill_history") == []
    assert model.calls == 1  # the call was made and counted; the answer was dropped


async def test_a_body_over_the_output_budget_is_a_failed_look(rig: ChatRig) -> None:
    say_all(rig)
    done = await look(rig, LearnerModel(one(draft(body=OVER_SCHEMA_BODY))))
    assert done.reason == "failed" and names(rig) == []


def test_the_backstops_hold_for_a_body_the_schema_would_not_let_through() -> None:
    turns = {
        f"t{i}": Turn(i, "s", "owner", "x", NOW, event_id=EventId(f"evt_{i}")) for i in range(1, 4)
    }
    for body in ("Ask first. " * 360, "Ask first. " * 180):  # over 800 tokens; over 1,900 chars
        bad = SkillDraft.model_construct(**draft(body=body))  # type: ignore[arg-type]
        with pytest.raises(PaError):
            check_draft(bad, turns, taken=frozenset())


def test_a_body_at_the_cap_fits_the_output_budget_of_the_card() -> None:
    """Prose at every cap (the estimator is conservative: unbroken letters count far more)."""
    prose = ("Ask for the dates and the airport first. Then list two options. " * 30)[
        :MAX_BODY_CHARS
    ]
    full = {
        "skills": [
            {
                "name": "trip-prep-for-weekends-and-holidays-abroad",
                "about": ("Use when the owner asks for help planning a trip. " * 5)[:200],
                "body": prose,
                "turns": ["t12", "t11", "t10", "t9", "t8"],
            }
        ]
    }
    assert len(prose) == MAX_BODY_CHARS
    assert estimate_tokens(json.dumps(full)) <= SKILL_LEARNER.max_output_tokens


async def test_a_leading_space_does_not_let_a_draft_replace_an_existing_skill(
    rig: ChatRig,
) -> None:
    rig.seed_skill(NAME, "Use for trips.", "Ask dates.")
    before = rig.skills.chat_skill_history(owner_ctx(), NAME)
    say_all(rig)
    done = await look(rig, LearnerModel(one(draft(name=f" {NAME}"))))
    assert done.reason == "dropped"
    held = rig.skills.get_chat_skill(owner_ctx(), NAME)
    assert held is not None and held.body == "Ask dates." and held.version == 1
    assert rig.skills.chat_skill_history(owner_ctx(), NAME) == before


class StaleView(SkillRegistry):
    """A registry whose name checks miss an existing skill (a race between check and write)."""

    def chat_skills(self, ctx):  # type: ignore[no-untyped-def]
        return ()

    def scope_of(self, ctx, name):  # type: ignore[no-untyped-def]
        return None


async def test_a_write_that_replaced_a_skill_is_put_back_and_dropped(rig: ChatRig) -> None:
    rig.seed_skill(NAME, "Use for trips.", "Ask dates.")
    say_all(rig)
    stale = StaleView(rig.world.store, rig.clock)
    done = await look(rig, LearnerModel(one(GOOD)), registry=stale)
    assert done.reason == "dropped" and done.learned is None
    held = rig.skills.get_chat_skill(owner_ctx(), NAME)
    assert held is not None and (held.description, held.body) == ("Use for trips.", "Ask dates.")


async def test_a_turn_whose_reply_has_no_taint_mark_is_not_read(rig: ChatRig) -> None:
    for text in REQUESTS:
        stored = rig.log.record_owner_message(
            rig.ctx,
            connection_id=CONTROL_CONN,
            chat_id=CONTROL_CHAT,
            provider_message_id=f"tg_{rig.counter + 1}",
            text=text,
        )
        rig.counter += 1
        rig.log.record_reply(rig.ctx, stored, "ok", plan={"outcome": "answered"})  # no `tainted`
        rig.clock.advance(timedelta(minutes=1))
    model = LearnerModel(one(GOOD))
    done = await look(rig, model)
    assert done.reason == "few_new_messages" and model.calls == 0


async def test_a_name_the_owner_removed_is_not_learned_again_and_is_listed_to_the_model(
    rig: ChatRig,
) -> None:
    say_all(rig)
    assert (await look(rig, LearnerModel(one(GOOD)))).reason == "stored"
    undos = SkillUndos(rig.clock)
    held = rig.skills.get_chat_skill(owner_ctx(), NAME)
    assert held is not None
    code = undos.offer(rig.binding(), LearnedSkill(NAME, held.content_hash))
    assert undos.undo(owner_ctx(), rig.skills, rig.binding(), code, turn_id="u1").removed

    rig.clock.advance(timedelta(hours=25))
    say_all(rig, MORE)
    again = LearnerModel(one(GOOD))
    done = await look(rig, again)
    assert done.reason == "dropped" and names(rig) == []
    assert f"{NAME}: removed by the owner; do not learn again" in again.prompts[0]


async def test_an_existing_or_turned_off_name_is_not_taken(rig: ChatRig) -> None:
    rig.seed_skill(NAME, "Use for trips.", "Ask dates.")
    say_all(rig)
    done = await look(rig, LearnerModel(one(GOOD)))
    assert done.reason == "dropped"
    held = rig.skills.get_chat_skill(owner_ctx(), NAME)
    assert held is not None and held.body == "Ask dates." and held.version == 1

    rig.clock.advance(timedelta(hours=7))
    rig.skills.set_chat_skill_enabled(owner_ctx(), NAME, False)
    say_all(rig, MORE)
    again = await look(rig, LearnerModel(one(GOOD)))
    assert again.reason == "dropped"
    held = rig.skills.get_chat_skill(owner_ctx(), NAME)
    assert held is not None and held.body == "Ask dates." and not held.enabled


async def test_a_model_that_answers_nothing_stores_nothing(rig: ChatRig) -> None:
    say_all(rig)
    done = await look(rig, LearnerModel({"skills": []}))
    assert done.reason == "none" and names(rig) == []


async def test_an_answer_that_is_not_the_typed_shape_is_a_failed_look(rig: ChatRig) -> None:
    say_all(rig)
    done = await look(rig, LearnerModel({"skills": [GOOD, GOOD]}))  # at most one skill
    assert done.reason == "failed" and names(rig) == []
    assert calls_today(rig) == 1


async def test_a_typed_refusal_from_the_model_is_a_failed_look_and_not_an_exception(
    rig: ChatRig,
) -> None:
    """As for owner facts: the hosted model raises a `PaError` where the local one gives a bad
    answer. The look is over and counted, and nothing is stored."""
    say_all(rig)
    refused = LearnerModel(PaError(ErrorCategory.VERIFIER_FAILED, "the hosted model refused"))
    done = await look(rig, refused)
    assert done.reason == "failed" and names(rig) == []
    assert calls_today(rig) == 1


def test_check_draft_accepts_a_clean_draft_and_names_a_taken_name() -> None:
    turns = {
        f"t{i}": Turn(i, "s", "owner", "x", NOW, event_id=EventId(f"evt_{i}")) for i in range(1, 4)
    }
    ok = check_draft(SkillDraft.model_validate(GOOD), turns, taken=frozenset())
    assert ok.name == NAME and len(ok.turns) == 3
    with pytest.raises(PaError) as exc:
        check_draft(SkillDraft.model_validate(GOOD), turns, taken=frozenset({NAME}))
    assert exc.value.category is ErrorCategory.INVALID_INPUT


# --- 4. only the owner's own, untainted words reach the model ----------------------------------


async def test_third_party_text_and_replies_never_reach_the_learner(rig: ChatRig) -> None:
    rig.message("ana_1", "Ana: THIRD-PARTY-TEXT about flights", rig.clock.now())
    rig.message("ana_2", "WhatsApp: THIRD-PARTY-WA book me a hotel", rig.clock.now())
    say_all(rig)
    model = LearnerModel(one(GOOD))
    await look(rig, model)
    prompt = model.prompts[0]
    assert "THIRD-PARTY" not in prompt and "REPLY-TEXT" not in prompt
    shown = [line for line in prompt.splitlines() if line[:1] == "t" and line[1:2].isdigit()]
    assert [line.split(": ", 1)[1] for line in shown] == [json.dumps(t) for t in REQUESTS]


async def test_a_tainted_turn_is_never_shown_or_cited(rig: ChatRig) -> None:
    say_all(rig)
    say(rig, "TAINTED-TURN plan a trip to Oslo", tainted=True)
    model = LearnerModel(one(draft(turns=["t1", "t2", "t3", "t4"])))  # t4 does not exist
    done = await look(rig, model)
    assert "TAINTED-TURN" not in model.prompts[0]
    assert done.reason == "dropped" and names(rig) == []


async def test_two_clean_turns_and_a_tainted_one_make_no_call(rig: ChatRig) -> None:
    say_all(rig, REQUESTS[:2])
    say(rig, "TAINTED-TURN plan a trip to Oslo", tainted=True)
    model = LearnerModel(one(GOOD))
    done = await look(rig, model)
    assert done.reason == "few_new_messages" and model.calls == 0


async def test_an_erased_turn_is_not_shown(rig: ChatRig) -> None:
    turns = [*say_all(rig), say(rig, "GONE-TURN plan a trip to Bern")]
    with rig.world.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE source_events SET retention = 'erased' WHERE event_id = ?",
            (str(turns[-1].event_id),),
        )
    model = LearnerModel({"skills": []})
    await look(rig, model)
    assert "GONE-TURN" not in model.prompts[0]


# --- 5. spacing, the daily cap and the budget ---------------------------------------------------


async def test_a_look_waits_six_hours_and_for_three_new_messages(rig: ChatRig) -> None:
    say_all(rig)
    model = LearnerModel({"skills": []})
    state = LearnerState()
    assert (await look(rig, model, state)).reason == "none" and model.calls == 1

    rig.clock.advance(timedelta(minutes=1))
    say_all(rig, MORE)
    assert (await look(rig, model, state)).reason == "spacing"  # three new, but too soon
    assert (await look(rig, model, LearnerState())).reason == "spacing"  # the mark is stored
    assert model.calls == 1

    rig.clock.advance(timedelta(hours=6))
    assert (await look(rig, model, state)).reason == "none" and model.calls == 2  # six hours

    rig.clock.advance(timedelta(minutes=1))
    say_all(rig, ("plan a trip to Bern", "plan a trip to Nice"))
    rig.clock.advance(timedelta(hours=6))
    assert (await look(rig, model, state)).reason == "few_new_messages"  # only two since
    assert model.calls == 2

    say(rig, "plan a trip to Graz")
    assert (await look(rig, model, state)).reason == "none" and model.calls == 3


async def test_at_most_one_learned_skill_a_day(rig: ChatRig) -> None:
    say_all(rig)
    assert (await look(rig, LearnerModel(one(GOOD)))).reason == "stored"
    rig.clock.advance(timedelta(hours=7))
    say_all(rig, MORE)
    second = LearnerModel(one(draft(name="trip-two")))
    done = await look(rig, second)
    assert done.reason == "one_a_day" and second.calls == 0 and names(rig) == [NAME]

    rig.clock.advance(timedelta(hours=18))
    done = await look(rig, second)
    assert done.reason == "stored" and names(rig) == [NAME, "trip-two"]


async def test_at_most_twenty_four_chat_skills(rig: ChatRig) -> None:
    for index in range(24):
        rig.seed_skill(f"skill-{index}", "Use for tests.", "Ask first.")
    say_all(rig)
    model = LearnerModel(one(GOOD))
    done = await look(rig, model)
    assert done.reason == "full" and model.calls == 0 and len(names(rig)) == 24


async def test_the_daily_call_cap_holds_and_is_counted_before_the_call(rig: ChatRig) -> None:
    say_all(rig)
    dying = LearnerModel(RuntimeError("the call died"))
    with pytest.raises(RuntimeError):
        await look(rig, dying, daily_calls=1)
    # The mark was written before the call, so a restart (fresh state) does not repeat the look.
    assert calls_today(rig) == 1
    assert (await look(rig, dying, LearnerState(), daily_calls=1)).reason == "spacing"
    rig.clock.advance(timedelta(hours=7))
    say_all(rig, MORE)
    done = await look(rig, dying, LearnerState(), daily_calls=1)
    assert done.reason == "capped" and dying.calls == 1


async def test_a_window_too_large_makes_no_call_and_counts_none(rig: ChatRig) -> None:
    say_all(rig)
    model = LearnerModel(one(GOOD))
    done = await look(rig, model, input_limit=200)
    assert done.reason == "too_large" and done.worked and model.calls == 0
    assert calls_today(rig) == 0
    assert (await look(rig, model, input_limit=200)).reason == "spacing"  # it is not retried


def test_the_request_drops_the_oldest_turns_until_it_fits_and_counts_the_whole_prompt() -> None:
    template = skill_learner_template()
    turns = [Turn(i, "s", "owner", f"plan trip number {i} " * 8, NOW) for i in range(1, 31)]
    full = pack_request(turns, (), template=template, input_limit=10**6)
    assert full is not None and len(full.aliases) <= 40
    assert len(full.aliases) == 30
    small = pack_request(turns, (), template=template, input_limit=2000)
    assert small is not None and 3 <= len(small.aliases) < 30
    kept = [turn.seq for turn in small.aliases.values()]
    assert kept[-1] == 30 and 1 not in kept  # the newest stay, in time order
    assert list(small.aliases) == [f"t{i}" for i in range(1, len(kept) + 1)]
    assert pack_request(turns, (), template=template, input_limit=50) is None


async def test_a_model_that_is_down_is_looked_for_again_and_not_counted(rig: ChatRig) -> None:
    say_all(rig)
    down = LearnerModel(ModelAPIError("synthetic-learner", "connection refused"))
    done = await look(rig, down)
    assert done.unavailable and not done.worked
    assert calls_today(rig) == 0
    up = LearnerModel(one(GOOD))
    assert (await look(rig, up)).reason == "stored"  # no six-hour wait after a model that was down


# --- 6. the Undo ---------------------------------------------------------------------------------


def learned(rig: ChatRig) -> tuple[SkillUndos, str, LearnedSkill]:
    rig.seed_skill(NAME, ABOUT, BODY)
    held = rig.skills.get_chat_skill(owner_ctx(), NAME)
    assert held is not None
    undos = SkillUndos(rig.clock)
    item = LearnedSkill(held.name, held.content_hash)
    return undos, undos.offer(rig.binding(), item), item


def test_undo_removes_the_skill_and_keeps_the_history(rig: ChatRig) -> None:
    undos, code, _ = learned(rig)
    answer = undos.undo(owner_ctx(), rig.skills, rig.binding(), code, turn_id="undo_1")
    assert answer.removed and answer.line == f"✅ Skill removed: {NAME}"
    assert names(rig) == []
    assert [h.op for h in rig.skills.chat_skill_history(owner_ctx(), NAME)] == ["create", "remove"]


def test_a_replayed_expired_or_foreign_undo_does_nothing(rig: ChatRig) -> None:
    undos, code, item = learned(rig)
    foreign = (
        Binding(str(OWNER), "telegram", "999"),  # another chat
        Binding("owner_other", "telegram", CONTROL_CHAT),  # another owner
        Binding(str(OWNER), "cli", CONTROL_CHAT),  # another channel
    )
    for binding in foreign:
        answer = undos.undo(owner_ctx(), rig.skills, binding, code, turn_id="undo_x")
        assert not answer.removed and names(rig) == [NAME]
    assert undos.undo(owner_ctx(), rig.skills, rig.binding(), code, turn_id="u1").removed
    rig.seed_skill(NAME, ABOUT, BODY)  # the same skill again
    replay = undos.undo(owner_ctx(), rig.skills, rig.binding(), code, turn_id="u2")
    assert not replay.removed and names(rig) == [NAME]

    fresh = undos.offer(rig.binding(), item)
    rig.clock.advance(timedelta(minutes=11))
    late = undos.undo(owner_ctx(), rig.skills, rig.binding(), fresh, turn_id="u3")
    assert not late.removed and names(rig) == [NAME]


def test_an_undo_never_removes_text_it_was_not_offered_for(rig: ChatRig) -> None:
    undos, code, _ = learned(rig)
    rig.skills.write_chat_skill(
        owner_ctx(),
        f"---\nname: {NAME}\ndescription: {ABOUT}\n---\nThe owner's own newer text.\n",
        turn_id="turn_owner",
        tainted=False,
    )
    answer = undos.undo(owner_ctx(), rig.skills, rig.binding(), code, turn_id="u1")
    assert not answer.removed and names(rig) == [NAME]


# --- 7. the notice and the Undo button through Telegram -----------------------------------------


@pytest.fixture
def taps(tmp_path: Path) -> Iterator[TapRig]:
    built = build_tap_rig(tmp_path, skills=True)
    yield built
    assert built.fake.violations == []
    built.close()


def notify(taps: TapRig) -> str:
    registry = SkillRegistry(taps.w.store, taps.w.clock)
    registry.write_chat_skill(
        taps.ctx,
        f"---\nname: {NAME}\ndescription: {ABOUT}\n---\n{BODY}\n",
        turn_id="learn_turn_1",
        tainted=False,
    )
    held = registry.get_chat_skill(taps.ctx, NAME)
    assert held is not None and taps.skills is not None
    code = taps.skills.offer(
        Binding(str(OWNER), "telegram", str(USER_ID)), LearnedSkill(NAME, held.content_hash)
    )
    failed = TelegramSkillNotices(taps.ctx, taps.w.store, taps.adapter, taps.w.clock).present(
        code, NAME, ABOUT, BODY
    )
    assert failed is None
    index = len(taps.fake.sent) - 1
    (button,) = taps.ordered_buttons(FIRST_MESSAGE_ID + index)
    assert button.kind is ButtonKind.SKILL_UNDO
    return button.token_id


def stored(taps: TapRig) -> list[str]:
    return [s.name for s in SkillRegistry(taps.w.store, taps.w.clock).chat_skills(taps.ctx)]


def test_the_notice_names_the_skill_and_has_one_undo_button(taps: TapRig) -> None:
    token = notify(taps)
    text = str(taps.fake.sent[0]["text"])
    assert text == f"\U0001f4dd I learned a skill: {NAME} — {ABOUT}\n{BODY}"  # the whole text
    assert token.startswith(SKILL_UNDO_PREFIX)
    keys = taps.fake.sent[0]["reply_markup"]["inline_keyboard"][0]
    assert [k["text"] for k in keys] == [BUTTON_LABELS[ButtonKind.SKILL_UNDO]]
    assert stored(taps) == [NAME]  # telling the owner changes nothing


def test_the_undo_tap_removes_the_skill_once_and_a_second_tap_does_nothing(taps: TapRig) -> None:
    token = notify(taps)
    taps.tap(token)
    taps.poll()
    assert stored(taps) == []
    assert any(str(m["text"]) == f"✅ Skill removed: {NAME}" for m in taps.fake.sent)
    registry = SkillRegistry(taps.w.store, taps.w.clock)
    assert [h.op for h in registry.chat_skill_history(taps.ctx, NAME)] == ["create", "remove"]

    before = len(taps.fake.sent)
    taps.tap(token)
    taps.poll()
    assert len(taps.fake.sent) == before and stored(taps) == []


def test_an_expired_undo_tap_does_nothing(taps: TapRig) -> None:
    token = notify(taps)
    taps.w.clock.advance(timedelta(minutes=11))
    taps.tap(token)
    taps.poll()
    assert stored(taps) == [NAME]


def test_the_notice_holds_no_code_once_it_ends(taps: TapRig) -> None:
    token = notify(taps)
    code = token[len(SKILL_UNDO_PREFIX) :]
    with taps.w.store.db.reader() as conn:
        held = conn.execute(
            "SELECT 1 FROM actions WHERE payload_json LIKE ?", (f"%{code}%",)
        ).fetchall()
    assert len(held) == 1
    taps.tap(token)
    taps.poll()
    with taps.w.store.db.reader() as conn:
        left = conn.execute(
            "SELECT 1 FROM actions WHERE payload_json LIKE ? OR preview LIKE ?",
            (f"%{code}%", f"%{code}%"),
        ).fetchall()
    assert left == []


def test_an_unanswered_notice_is_redacted_when_the_undo_expires(taps: TapRig) -> None:
    token = notify(taps)
    code = token[len(SKILL_UNDO_PREFIX) :]
    taps.w.clock.advance(SOURCE_REQUEST_TTL + timedelta(minutes=1))
    ActionService(taps.w.store).redact_ended_confirmation_notices(taps.ctx, taps.w.clock.now())
    with taps.w.store.db.reader() as conn:
        left = conn.execute(
            "SELECT 1 FROM actions WHERE payload_json LIKE ?", (f"%{code}%",)
        ).fetchall()
    assert left == []


# --- 8. erasure ----------------------------------------------------------------------------------


async def test_erasing_a_cited_owner_turn_removes_the_learned_skill(rig: ChatRig) -> None:
    turns = say_all(rig)
    assert (await look(rig, LearnerModel(one(GOOD)))).reason == "stored"
    with rig.world.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE source_events SET retention = 'erased' WHERE event_id = ?",
            (str(turns[1].event_id),),
        )
    assert names(rig) == []
    history = rig.skills.chat_skill_history(owner_ctx(), NAME)
    assert [h.op for h in history] == ["create", "erase"]
    assert all(h.after_body is None for h in history)  # the text went with the message


async def test_forgetting_the_chat_removes_the_learned_skill(rig: ChatRig) -> None:
    say_all(rig)
    assert (await look(rig, LearnerModel(one(GOOD)))).reason == "stored"
    rig.log.forget_all(owner_ctx())
    assert names(rig) == []


# --- 9. the whole supervisor ---------------------------------------------------------------------


class Mixed:
    """One scripted model for both roles: a plain chat reply, and the learner's one draft."""

    def __init__(self) -> None:
        self.learner_prompts: list[str] = []
        self.chat_calls = 0

    @property
    def model(self) -> FunctionModel:
        async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            if "# Skill learner" in (info.instructions or ""):
                self.learner_prompts.append(
                    "\n".join(
                        str(getattr(p, "content", ""))
                        for m in messages
                        for p in m.parts
                        if getattr(p, "part_kind", "") == "user-prompt"
                    )
                )
                return ModelResponse(parts=[TextPart(json.dumps(one(GOOD)))])
            self.chat_calls += 1
            # Distinct words each turn: an exact repeat of the previous reply is re-asked (D4.17k).
            return ModelResponse(parts=[TextPart(f"Noted ({self.chat_calls}).")])

        return FunctionModel(
            respond,
            model_name="synthetic-mixed",
            profile={"supports_json_schema_output": True, "supports_thinking": True},
        )


async def test_the_supervisor_learns_in_idle_time_and_tells_the_owner_with_an_undo(
    prepared: Prepared,  # noqa: F811
) -> None:
    mixed = Mixed()
    world = chat_world(prepared, mixed)  # type: ignore[arg-type]  # duck-typed: has `.model`
    ask = world.parts.ask
    assert ask is not None

    def with_learner(store):  # type: ignore[no-untyped-def]
        deps = ask(store)
        return None if deps is None else replace(deps, skill_undos=SkillUndos(world.vt.clock))

    world.parts.ask = with_learner
    async with running(world.supervisor):
        for text in REQUESTS:
            await say_and_wait(world, text)
        await settle(world, lambda: bool(world.query("SELECT 1 FROM chat_skills")), seconds=1800)
        await settle(world, lambda: len(world.replies()) >= 4)
    assert world.query("SELECT name, version FROM chat_skills") == [(NAME, 1)]
    assert mixed.chat_calls == 3 and len(mixed.learner_prompts) == 1
    assert "Noted." not in mixed.learner_prompts[0]  # replies are never shown to the learner
    notice = world.replies()[-1]
    assert notice == f"\U0001f4dd I learned a skill: {NAME} \u2014 {ABOUT}\n{BODY}"
    index = len(world.fake.sent) - 1
    assert [b["text"] for b in keyboard(world, index)] == [BUTTON_LABELS[ButtonKind.SKILL_UNDO]]
    await world.close()


async def test_without_the_switch_the_supervisor_never_calls_the_learner(
    prepared: Prepared,  # noqa: F811
) -> None:
    mixed = Mixed()
    world = chat_world(prepared, mixed)  # type: ignore[arg-type]
    async with running(world.supervisor):
        for text in REQUESTS:
            await say_and_wait(world, text)
        await settle(world, lambda: False, seconds=1200)
    assert mixed.learner_prompts == [] and world.query("SELECT 1 FROM chat_skills") == []
    await world.close()
