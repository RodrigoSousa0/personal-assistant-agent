"""Shared synthetic world for the D4.17b chat-agent tests.

The D6 world (one owner, a chat connection, the control connection, the fake calendar and the
effects gateway) plus a calendar connection, owner notes, the chat skills registry and the context
pack reader, wired into a `ChatAgent` the way `pa run` wires it. The model is a scripted
`FunctionModel`: each step is a tool call or a final text, and every request it receives is
recorded so a test can read what the model was given. All names, texts and times are synthetic.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    TextPart,
    ToolCallPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from pa.agents.ask_sources import SourceStatusReader
from pa.agents.chat import ChatAgent
from pa.agents.chat_context import ChatContextReader, Pack
from pa.agents.chat_state import TurnState
from pa.agents.chat_tools import ChatEnv
from pa.agents.role_tools import ChatBudget
from pa.agents.shipped_skills import shipped_skills
from pa.core.clock import VirtualClock
from pa.core.ids import EpisodeId, EventId, new_id
from pa.core.models import EpisodeBudget, TrustedChannel, TrustedContext
from pa.memory.conversation import ConversationLog, Turn
from pa.memory.digest import (
    DigestFields,
    DigestItem,
    DigestKind,
    Relation,
    canonical_key,
    write_digest_items,
)
from pa.memory.identity import IdentityService
from pa.memory.notes import NoteKind, NoteSource, OwnerNotes
from pa.memory.retrieval import EvidenceRetriever
from pa.skills.registry import SkillRegistry
from pa.web.confirm import Binding
from tests.integration.ask_support import World, build_world, put_event, put_message, start_world
from tests.integration.d6_support import (
    CONTROL_CHAT,
    CONTROL_CONN,
    OWNER,
    ctx,
)

__all__ = [
    "Asked",
    "Call",
    "ChatRig",
    "Script",
    "ask",
    "build_pack",
    "make_rig",
    "owner_ctx",
    "reader_with",
    "rig_over",
    "say",
    "section_text",
    "seed_digest",
]


@dataclass(frozen=True)
class Call:
    """One scripted tool call."""

    name: str
    args: dict[str, Any] = field(default_factory=dict)


def say(text: str) -> str:
    return text


Step = str | Call | Callable[[str], "str | Call"]


@dataclass
class Script:
    """A scripted model: step n answers request n (the last step repeats). A step is a final text,
    a tool call, or a function of everything the model was shown so far."""

    steps: Sequence[Step]
    shown: list[str] = field(default_factory=list)  # one rendering of all messages per request
    tool_names: list[list[str]] = field(default_factory=list)
    tool_schemas: list[dict[str, Any]] = field(default_factory=list)  # name -> JSON schema

    @property
    def calls(self) -> int:
        return len(self.shown)

    @property
    def model(self) -> FunctionModel:
        async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            seen = render_messages(messages, info.instructions)
            self.shown.append(seen)
            self.tool_names.append([t.name for t in info.function_tools])
            self.tool_schemas.append(
                {t.name: t.parameters_json_schema for t in info.function_tools}
            )
            step = self.steps[min(len(self.shown) - 1, len(self.steps) - 1)]
            if callable(step):
                step = step(seen)
            if isinstance(step, Call):
                parts: list[Any] = [
                    ToolCallPart(step.name, step.args, tool_call_id=f"call_{len(self.shown)}")
                ]
            else:
                parts = [TextPart(step)]
            return ModelResponse(
                parts=parts, usage=RequestUsage(input_tokens=400, output_tokens=30)
            )

        return FunctionModel(
            respond, model_name="synthetic-chat", profile={"supports_thinking": True}
        )


def render_messages(messages: list[ModelMessage], instructions: str | None) -> str:
    """Everything a request carries as text: instructions, user text, tool calls and returns,
    retry prompts. What a test scans for tokens the model must never see."""
    out: list[str] = [instructions or ""]
    for message in messages:
        for part in message.parts:
            content = getattr(part, "content", None)
            if isinstance(part, ToolCallPart):
                out.append(f"[tool call {part.tool_name} {json.dumps(part.args)}]")
            elif content is not None:
                out.append(str(content))
    return "\n".join(out)


def owner_ctx(channel: TrustedChannel = TrustedChannel.OWNER_CHAT) -> TrustedContext:
    return ctx(OWNER, channel)


async def inline[T](fn: Callable[[], T]) -> T:
    return fn()


@dataclass
class ChatRig:
    world: World
    env: ChatEnv
    log: ConversationLog
    notes: OwnerNotes
    skills: SkillRegistry
    context: ChatContextReader
    clock: VirtualClock
    ctx: TrustedContext
    counter: int = 0
    input_limit: int = 6144

    def seed_note(
        self,
        text: str,
        event: EventId,
        *,
        kind: NoteKind = NoteKind.NOTE,
        key: str | None = None,
    ) -> str:
        """A note as the background owner-facts pass stores it (D4.17h: the chat agent cannot
        save): a model line derived from the owner's message `event`. Returns the note ID."""
        change = self.notes.save(
            self.ctx,
            kind=kind,
            text=text,
            source=NoteSource.MODEL_FROM_MESSAGE,
            turn_id="turn_seed",
            key=key,
            derived_from=(f"event:{event}",),
        )
        return str(change.note.note_id)

    def binding(self) -> Binding:
        """Where the rig's chat turns run: the owner, the Telegram channel, the control chat."""
        return Binding(str(OWNER), "telegram", CONTROL_CHAT)

    def seed_skill(self, name: str, about: str, body: str, *, event: EventId | None = None) -> None:
        """A chat skill as the background learner stores it (D4.17j: the chat agent cannot write
        one): written through the registry, citing the owner's message `event` when given."""
        self.skills.write_chat_skill(
            self.ctx,
            f"---\nname: {name}\ndescription: {about}\n---\n{body}\n",
            turn_id="seed_skill",
            tainted=False,
            derived_from=() if event is None else (f"event:{event}",),
        )

    def agent(self, script: Script) -> ChatAgent:
        return ChatAgent(script.model, self.clock, self.env, input_limit=self.input_limit)

    async def turn(
        self,
        script: Script,
        text: str,
        *,
        message_id: str | None = None,
        message_event: EventId | None = None,
        sent_at: datetime | None = None,
        session_id: str | None = None,
        before_seq: int | None = None,
        language: str | None = None,
        minimal: bool = False,
        episode: EpisodeBudget | None = None,
        budget: ChatBudget | None = None,
    ) -> Any:
        self.counter += 1
        mid = message_id or f"msg_{self.counter}"
        return await self.agent(script).run(
            self.ctx,
            text,
            sent_at=sent_at or self.clock.now(),
            message_id=mid,
            turn_id=f"turn_{mid}",
            session_id=session_id,
            before_seq=before_seq,
            message_event=message_event,
            episode=episode or EpisodeBudget(episode_id=EpisodeId(new_id("episode"))),
            language=language,
            minimal=minimal,
            budget=budget,
        )

    def event(
        self,
        key: str,
        title: str,
        start_local: str,
        end_local: str,
        *,
        guests: bool = False,
        etag: str = "etag-1",
        stranger: bool = False,
    ) -> EventId:
        """A calendar event in the store and in the fake provider (same ID, same ETag)."""
        stored = put_event(
            self.world,
            key,
            title,
            start_local,
            end_local,
            revision=etag,
            stranger=stranger,
            guests=guests,
        )
        self.world.calendar.add_event(
            key,
            datetime.fromisoformat(start_local).astimezone(UTC),
            datetime.fromisoformat(end_local).astimezone(UTC),
            etag=etag,
            summary=title,
            other_attendees=guests,
        )
        return stored

    def message(self, key: str, body: str, observed: datetime | None = None) -> EventId:
        return put_message(self.world, key, body, observed or self.clock.now())

    def rows(self, sql: str, *args: Any) -> list[Any]:
        with self.world.store.db.reader() as conn:
            return list(conn.execute(sql, args).fetchall())


def rig_over(world: World, *, edits: bool = True) -> ChatRig:
    """A rig over a world that already exists (with or without a calendar connection)."""
    store, clock = world.store, world.clock
    notes = OwnerNotes(store, clock)
    skills = SkillRegistry(store, clock)
    log = ConversationLog(store, clock)
    sources = SourceStatusReader(store)
    retriever = EvidenceRetriever(store)
    context = ChatContextReader(
        store,
        clock,
        sources=sources,
        notes=notes,
        log=log,
        skills=skills,
        retriever=retriever,
        shipped_skills=shipped_skills(),  # as `pa.app` wires it
    )
    # A real entity: a flight task writes its destination slot for the owner (D6.8).
    owner_entity = (
        IdentityService(store, clock).create_entity(owner_ctx(), "Synthetic Owner").entity_id
    )
    env = ChatEnv(
        store=store,
        clock=clock,
        owner_id=OWNER,
        control_connection_id=CONTROL_CONN,
        control_chat_id=CONTROL_CHAT,
        owner_entity=owner_entity,
        notes=notes,
        skills=skills,
        sources=sources,
        context=context,
        blocking=inline,
        calendar=world.calendar,
        calendar_id="cal_primary",
        edits_enabled=edits,
        retriever=retriever,
    )
    return ChatRig(world, env, log, notes, skills, context, clock, owner_ctx())


def make_rig(tmp_path: Path, *, edits: bool = True) -> ChatRig:
    """The D6 world plus the owner's calendar connection, as `pa run` has it after setup."""
    return rig_over(start_world(build_world(tmp_path)), edits=edits)


# --- MEM-1: memory recall helpers ----------------------------------------------------------------


@dataclass
class Asked:
    """One owner turn the way both transports run it: the question is stored first, the agent runs
    on the stored turn, and the reply is stored with the references it cited."""

    result: Any
    turn: Turn
    reply: Turn | None


async def ask(
    rig: ChatRig,
    script: Script,
    text: str,
    *,
    message_id: str | None = None,
    chat_id: str = CONTROL_CHAT,
    sent_at: datetime | None = None,
    minimal: bool = False,
) -> Asked:
    """Store `text` as the owner's message, run a chat turn on the stored turn (as
    `ask_compose.answer_chat` does) and store the reply. A redelivery (the same `message_id`)
    returns the turn that is stored already."""
    rig.counter += 1
    mid = message_id or f"pm_{rig.counter}"
    turn = rig.log.record_owner_message(
        rig.ctx,
        connection_id=CONTROL_CONN,
        chat_id=chat_id,
        provider_message_id=mid,
        text=text,
        sent_at=sent_at,
    )
    result = await rig.agent(script).run(
        rig.ctx,
        turn.text,
        sent_at=turn.created_at,
        message_id=mid,
        turn_id=turn.turn_id,
        session_id=turn.session_id,
        before_seq=turn.seq,
        message_event=turn.event_id,
        episode=EpisodeBudget(episode_id=EpisodeId(new_id("episode"))),
        language=None,
        minimal=minimal,
        budget=None,
    )
    reply = rig.log.record_reply(rig.ctx, turn, result.text, cited=result.cited, plan=result.plan)
    return Asked(result, turn, reply)


def build_pack(
    rig: ChatRig,
    text: str,
    *,
    session_id: str | None = None,
    before_seq: int | None = None,
    reader: ChatContextReader | None = None,
    message_event: EventId | None = None,
) -> tuple[Pack, TurnState]:
    """The pack for `text` as the context reader builds it, and the turn state it filled."""
    state = TurnState("turn_x", "msg_x", rig.clock.now())
    pack = (reader or rig.context).build(
        rig.ctx,
        state,
        text,
        session_id=session_id,
        before_seq=before_seq,
        message_event=message_event,
    )
    return pack, state


def reader_with(rig: ChatRig, **options: Any) -> ChatContextReader:
    """A context reader over the rig's store with the rig's own wiring, and `options` (a budget, a
    scan limit) changed."""
    return ChatContextReader(
        rig.world.store,
        rig.clock,
        sources=rig.env.sources,
        notes=rig.notes,
        log=rig.log,
        skills=rig.skills,
        retriever=rig.env.retriever,
        shipped_skills=shipped_skills(),
        **options,
    )


def section_text(pack: Pack, name: str) -> str:
    """The text of one pack section, or an empty string when it was not kept."""
    return next((s.text for s in pack.sections if s.name == name), "")


def seed_digest(
    rig: ChatRig,
    text: str,
    sources: Sequence[EventId],
    *,
    kind: DigestKind = DigestKind.PLAN,
    relation: Relation | None = None,
    when: str | None = None,
    with_whom: str | None = None,
    from_owner: bool = False,
    window_id: str = "win_mem",
    about: str | None = None,
) -> str:
    """One chat-digest line as the digest step stores it, resting on `sources`. Returns the note
    ID. The text is synthetic."""
    fields = DigestFields(kind, text, relation, when, with_whom, about)
    write_digest_items(
        rig.world.store,
        rig.clock,
        rig.ctx,
        [DigestItem(fields, tuple(sources), from_owner)],
        window_id=window_id,
    )
    stored = rig.notes.get_by_key(rig.ctx, NoteKind.INFO, canonical_key(fields))
    assert stored is not None
    return str(stored.note_id)
