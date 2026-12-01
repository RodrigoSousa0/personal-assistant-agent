"""A chat rig with the action-workflow services installed (D7.6c). Synthetic data only.

`Lab` is the D4.17b chat rig plus the real stores, index, lifecycle, runner and held-item offers.
`RunScript` is a scripted model that also answers the chooser: a request that carries the chooser's
instructions gets the next entry of `choices`, every other request the next chat step.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from pa.action_workflows.lifecycle import StoreLifecycle
from pa.action_workflows.memory import AwfIndex
from pa.action_workflows.offers import HeldOffers
from pa.action_workflows.runner import StepRunner
from pa.action_workflows.services import ActionWorkflowServices
from pa.action_workflows.store import SqliteActionWorkflowStore
from pa.action_workflows.traces import SqliteActionTraceStore
from pa.agents.chat_state import TurnLimits
from pa.channel.held_changes import ConfirmationDesk
from pa.channel.skill_confirm import SkillUndos
from pa.channel.tools_commands import ToolsService
from pa.core.action_workflows import (
    ActionWorkflow,
    ActionWorkflowState,
    ActivationVia,
    EffectClass,
    StoredActionWorkflow,
)
from pa.core.ids import EpisodeId, EventId, new_id
from pa.core.models import (
    EpisodeBudget,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.ops.source_admin import SourceActions
from pa.web.commands import SitesService
from pa.web.registry import SiteRegistry
from tests.integration.chat_support import Call, ChatRig, Script, make_rig, render_messages
from tests.integration.d6_support import OWNER

CHOOSER_MARK = "# Action chooser"


@dataclass
class RunScript(Script):
    choices: list[str] = field(default_factory=list)
    chooser_prompts: list[str] = field(default_factory=list)

    @property
    def model(self) -> FunctionModel:
        chat_requests = 0

        async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            nonlocal chat_requests
            seen = render_messages(messages, info.instructions)
            usage = RequestUsage(input_tokens=400, output_tokens=30)
            if CHOOSER_MARK in seen:
                self.chooser_prompts.append(seen)
                choice = self.choices.pop(0) if self.choices else "ambiguous"
                return ModelResponse(parts=[TextPart(json.dumps({"choice": choice}))], usage=usage)
            self.shown.append(seen)
            self.tool_names.append([t.name for t in info.function_tools])
            self.tool_schemas.append(
                {t.name: t.parameters_json_schema for t in info.function_tools}
            )
            step = self.steps[min(chat_requests, len(self.steps) - 1)]
            chat_requests += 1
            if callable(step):
                step = step(seen)
            if isinstance(step, Call):
                parts: list[Any] = [
                    ToolCallPart(step.name, step.args, tool_call_id=f"c{chat_requests}")
                ]
            else:
                parts = [TextPart(step)]
            return ModelResponse(parts=parts, usage=usage)

        return FunctionModel(
            respond,
            model_name="synthetic-chat",
            profile={"supports_thinking": True, "supports_json_schema_output": True},
        )


@dataclass
class Lab:
    rig: ChatRig
    services: ActionWorkflowServices
    undos: SkillUndos
    source: EventId  # the owner's message every draft derives from
    notices: list[tuple[str, str, str | None]] = field(default_factory=list)

    @property
    def workflows(self) -> SqliteActionWorkflowStore:
        assert isinstance(self.services.store, SqliteActionWorkflowStore)
        return self.services.store

    def activate(
        self, workflow: ActionWorkflow, *, source: EventId | None = None
    ) -> StoredActionWorkflow:
        """Draft, check and switch on, as the idle pass and the owner's code would."""
        ctx = self.rig.ctx
        ref = f"event:{source or self.source}"
        draft = self.workflows.create_draft(ctx, workflow, workflow.source_trace_id, [ref])
        checked = self.workflows.set_state(
            ctx, draft.workflow_id, 1, ActionWorkflowState.CHECKED, draft.payload_hash
        )
        via = (
            ActivationVia.OWNER_CODE
            if workflow.effect_class is EffectClass.CHANGES
            else ActivationVia.AUTO_READS
        )
        return self.services.lifecycle.activate(
            ctx, checked, via, expected_hash=checked.payload_hash
        )

    async def turn(
        self, script: Script, text: str, *, limits: TurnLimits | None = None, message_id: str = ""
    ) -> Any:
        """One owner turn as `ChatRig.turn` makes it, with the interface's limits when given. The
        same `message_id` twice is a re-delivered message."""
        rig = self.rig
        rig.counter += 1
        mid = message_id or f"msg_{rig.counter}"
        return await rig.agent(script).run(
            rig.ctx,
            text,
            sent_at=rig.clock.now(),
            message_id=mid,
            turn_id=f"turn_{mid}",
            session_id=None,
            before_seq=None,
            message_event=None,
            episode=EpisodeBudget(episode_id=EpisodeId(new_id("episode"))),
            language=None,
            minimal=False,
            budget=None,
            limits=limits,
        )

    def desk(self) -> ConfirmationDesk:
        """The confirmation desk over the same books and store, as `pa run` builds it."""
        store, clock = self.rig.world.store, self.rig.clock
        return ConfirmationDesk(
            store,
            clock,
            OWNER,
            skill_undos=self.undos,
            sites=SitesService(SiteRegistry(store), clock),
            tools=ToolsService(store, clock, mode="fixture", actions=SourceActions(store, clock)),
        )

    @property
    def cli_ctx(self) -> TrustedContext:
        return issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)

    def rows(self, sql: str, *args: Any) -> list[Any]:
        return self.rig.rows(sql, *args)


def make_lab(tmp_path: Path) -> Lab:
    rig = make_rig(tmp_path)
    store, clock = rig.world.store, rig.clock
    workflows = SqliteActionWorkflowStore(store, clock)
    index = AwfIndex(store, workflows, clock)
    undos = SkillUndos(clock)
    lab_notices: list[tuple[str, str, str | None]] = []

    class Notes:
        def present(self, stored: StoredActionWorkflow, asked_in: Any, token: str | None) -> None:
            lab_notices.append((stored.workflow.name, asked_in.value, token))

    services = ActionWorkflowServices(
        store=workflows,
        traces=SqliteActionTraceStore(store, clock),
        lifecycle=StoreLifecycle(workflows, index),
        offers=HeldOffers(undos, undos.workflows, Notes()),
        index=index,
        runner=StepRunner(),
    )
    rig.context.action_workflows = services
    source = rig.message("awf-source", "please keep my mornings free of meetings")
    return Lab(rig, services, undos, source, lab_notices)
