"""The quarantined chooser of a `pick` step (AD-35 sections 3.1, 11.3; D7.6c).

One tool-free, thinking-off model call (`ACTION_CHOOSER`) over the offered items: each is an ID and
a line code rendered, fenced as data. The model answers with one offered ID, `none` or
`ambiguous`; code accepts nothing else. An answer outside that set gets one repair call, then
counts as `ambiguous`. Every call is charged to the turn's episode before it runs (so a run
costs at most 4 of the 8 calls here, two picks with a repair each), the request is counted whole
before it is sent, and a call that fails is a typed `PaError`, never a call to another provider.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

import anyio
from anyio import fail_after
from pydantic import BaseModel, ConfigDict
from pydantic_ai import Agent, NativeOutput
from pydantic_ai.exceptions import ModelAPIError, UnexpectedModelBehavior
from pydantic_ai.models import Model
from pydantic_ai.profiles.openai import OpenAIJsonSchemaTransformer

from pa.action_workflows.runner import Choice, ChoiceContext, OfferedItem
from pa.agents.agent_template import load_template
from pa.agents.chat_context import fenced, new_fence_marker, strip_special
from pa.agents.context_budget import ACTION_CHOOSER_BUDGET
from pa.agents.llm import is_guarded_model
from pa.agents.role_tools import ChatBudget
from pa.agents.roles import ACTION_CHOOSER
from pa.agents.tokens import estimate_chat_request
from pa.core.action_workflows import DateTimeValue
from pa.core.results import ErrorCategory, PaError

CALL_TIMEOUT_S = 20.0
NONE_ANSWER = "none"
AMBIGUOUS_ANSWER = "ambiguous"
_TEMPLATE_FILE = "action-chooser.agent.md"


class ChooserAnswer(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    choice: str


class ModelChooser:
    """Satisfies `Chooser`. `calls` is how many model calls this chooser has made, which the run
    reports and the idle check caps."""

    def __init__(self, model: Model, budget: ChatBudget) -> None:
        self._model = model
        self._budget = budget
        self.calls = 0

    async def choose(self, items: Sequence[OfferedItem], context: ChoiceContext) -> Choice:
        if not is_guarded_model(self._model):
            raise PaError(ErrorCategory.PERMISSION_DENIED, "the chooser needs the guarded model")
        lines = {item.id: strip_special(item.line) for item in items}
        offered = set(lines)
        marker = new_fence_marker()
        prompt = self._prompt(marker, items, context)
        for attempt in range(2):  # the call and its one repair
            answer = await self._ask(prompt, repair=attempt == 1)
            if answer in offered:
                # Two items with the same line cannot be told apart, so neither can a pick of one.
                if list(lines.values()).count(lines[answer]) > 1:
                    return Choice.ambiguous()
                return Choice.picked(answer)
            if answer == NONE_ANSWER:
                return Choice.none()
            if answer == AMBIGUOUS_ANSWER:
                return Choice.ambiguous()
            prompt += f"\nAnswer with one of: {', '.join(sorted(offered))}, none, ambiguous."
        return Choice.ambiguous()

    @staticmethod
    def _prompt(marker: str, items: Sequence[OfferedItem], context: ChoiceContext) -> str:
        shown = [json.dumps(f"{item.id} {strip_special(item.line)}") for item in items]
        values = [json.dumps(f"{name}: {_plain(value)}") for name, value in context.inputs.items()]
        return "\n".join(
            [
                fenced(marker, "offered-items", shown),
                fenced(marker, "inputs", values or ['"none"']),
            ]
        )

    async def _ask(self, prompt: str, *, repair: bool) -> str:
        template = load_template(_TEMPLATE_FILE)
        schema = OpenAIJsonSchemaTransformer(ChooserAnswer.model_json_schema()).walk()
        estimate = estimate_chat_request(
            template.body, prompt, schema=schema, name=ChooserAnswer.__name__
        )
        if estimate > ACTION_CHOOSER_BUDGET.input_cap:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "the chooser request is too large")
        episode = self._budget.episode
        episode.check_call(repair=repair)
        self._budget.episode = episode.charged(active_ms=0, repair=repair)  # counted first
        self.calls += 1
        agent: Agent[None, ChooserAnswer] = Agent(
            self._model,
            output_type=NativeOutput(ChooserAnswer),
            instructions=template.body,
            retries=0,
        )
        started = anyio.current_time()
        try:
            with fail_after(min(CALL_TIMEOUT_S, max(1.0, episode.remaining_ms / 1000))):
                result = await agent.run(
                    prompt,
                    model_settings=ACTION_CHOOSER.settings(timeout_s=CALL_TIMEOUT_S),
                    usage_limits=ACTION_CHOOSER.usage_limits(),
                )
        except PaError:
            raise  # the hosted guard's or the budget's own typed refusal
        except UnexpectedModelBehavior:
            return ""  # an unreadable answer is not an offered ID; the caller repairs once
        except (ModelAPIError, OSError, TimeoutError) as exc:
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, "the chooser could not be reached"
            ) from exc
        finally:
            spent = max(0, round((anyio.current_time() - started) * 1000))
            current = self._budget.episode
            self._budget.episode = current.model_copy(
                update={"active_ms_used": current.active_ms_used + spent}
            )
        return result.output.choice.strip()


def _plain(value: object) -> str:
    return value.utc.isoformat() if isinstance(value, DateTimeValue) else str(value)
