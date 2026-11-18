"""Shared synthetic world for the memory view tests (D11.12): the conversation-memory world of
D4.11b with owner notes on it, and a `john` runner against its database. Everything is synthetic."""

from __future__ import annotations

import contextlib
import io
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pa.app import main
from pa.cli.program import ProgramSeams
from pa.memory.notes import Note, NoteKind, NoteSource, OwnerNotes
from pa.ops.secrets import SecretStore
from tests.integration.conversation_support import OWNER, ChatWorld, owner_ctx
from tests.integration.test_john_cli_session import Script

NL = chr(10)
MODEL = NoteSource.MODEL_FROM_MESSAGE
STATED = NoteSource.OWNER_STATED


class MemoryWorld:
    """A chat world with owner notes: `model` notes cite a stored owner message, `stated` ones
    are pinned."""

    def __init__(self, cw: ChatWorld) -> None:
        self.cw = cw
        self.notes = OwnerNotes(cw.store, cw.clock)
        self.ctx = owner_ctx()

    def model(self, text: str, kind: NoteKind = NoteKind.NOTE) -> Note:
        said = self.cw.say(f"I said: {text}"[:200], advance=timedelta(seconds=1))
        return self.notes.save(
            self.ctx,
            kind=kind,
            text=text,
            source=MODEL,
            turn_id="turn_seed",
            derived_from=(f"event:{said.event_id}",),
        ).note

    def stated(self, text: str, kind: NoteKind = NoteKind.NOTE) -> Note:
        self.cw.clock.advance(timedelta(seconds=1))
        return self.notes.save(
            self.ctx, kind=kind, text=text, source=STATED, turn_id="turn_stated"
        ).note

    def texts(self) -> set[str]:
        return {n.text for n in self.notes.list(self.ctx)}


def john(
    world: MemoryWorld,
    tmp: Path,
    monkeypatch: pytest.MonkeyPatch,
    secrets: SecretStore,
    *argv: str,
    ask_deps: Callable[..., Any] | None = None,
    voice: str | None = None,
) -> tuple[int, str]:
    """Run `john <argv>` against the world's database as the personal-mode owner."""
    monkeypatch.chdir(tmp)
    monkeypatch.setenv("PA_MODE", "personal")
    monkeypatch.setenv("PA_DATA_DIR", str(tmp))
    monkeypatch.setenv("PA_RUN_OWNER", str(OWNER))
    if voice is not None:
        monkeypatch.setenv("PA_VOICE", voice)
    out = io.StringIO()
    seams = ProgramSeams(
        stdout=out,
        env={"NO_COLOR": "1", "COLUMNS": "200"},
        read=Script(),
        stdin_tty=lambda: False,
        secrets=secrets,
        history=False,
        clock=world.cw.clock,
        ask_deps=ask_deps,
    )
    with contextlib.redirect_stdout(out):
        code = main(list(argv), prog="john", seams=seams)
    return code, " ".join(out.getvalue().split())


def scripted(*replies: str | Exception) -> tuple[FunctionModel, list[str]]:
    """A model that answers with the next reply and records what it was asked."""
    asked: list[str] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        asked.append(
            "\n".join(
                str(getattr(part, "content", ""))
                for message in messages
                for part in message.parts
                if getattr(part, "part_kind", "") == "user-prompt"
            )
        )
        reply = replies[min(len(asked) - 1, len(replies) - 1)]
        if isinstance(reply, Exception):
            raise reply
        return ModelResponse(parts=[TextPart(reply)])

    return FunctionModel(respond, model_name="scripted-memory-voice"), asked


def echoing() -> tuple[FunctionModel, list[str]]:
    """A model that says one sentence of its own and repeats the notice's lines."""
    asked: list[str] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompt = NL.join(
            str(getattr(part, "content", ""))
            for message in messages
            for part in message.parts
            if getattr(part, "part_kind", "") == "user-prompt"
        )
        asked.append(prompt)
        notice = prompt.partition("Notice:" + NL)[2]
        return ModelResponse(parts=[TextPart("Here is what I remember about you." + NL + notice)])

    return FunctionModel(respond, model_name="scripted-echo"), asked
