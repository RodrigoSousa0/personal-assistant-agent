"""D7.6w: the AD-35 services as `pa.app` wires them (`pa.ops.awf_wiring`), end to end and offline.

The chat rig is the D4.17b one; the services come from `wire_action_workflows`, the function the
app calls, and the idle step is the real `action_workflow_pass`. Models are scripted
(`FunctionModel`), the database is real SQLite in `tmp_path`, the calendar is the fake one.
Synthetic data only.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pa.action_workflows import trace_hooks
from pa.action_workflows.idle import IdlePass, action_workflow_pass
from pa.action_workflows.memory import AwfIndex
from pa.action_workflows.offers import HeldOffers
from pa.action_workflows.runner import StepRunner
from pa.actions.approvals import InterfaceCodeProof, ProofVia
from pa.app import RuntimeSeams, _runtime_parts
from pa.channel.held_changes import (
    Answered,
    ConfirmationDesk,
    ConfirmationKind,
    Outcome,
    Refusal,
)
from pa.channel.skill_confirm import SkillUndos
from pa.channel.telegram import TelegramEnvironment
from pa.channel.tools_commands import ToolsService
from pa.connectors.fake_gmail import FakeGmailApi
from pa.core.action_workflows import (
    ActionWorkflowState,
    ActivationVia,
    EffectClass,
    SignalKind,
)
from pa.core.models import (
    OwnerInterface,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import open_store
from pa.memory.conversation import APP_CHAT_ID, CLI_CHAT_ID
from pa.ops.awf_wiring import (
    AwfNotifier,
    ChannelRef,
    LateCheckingIndex,
    WiredWorkflows,
    wire_action_workflows,
)
from pa.ops.runtime import database_path
from pa.ops.source_admin import SourceActions
from pa.web.commands import SitesService
from pa.web.registry import SiteRegistry
from tests.integration.action_run_support import CHOOSER_MARK, RunScript
from tests.integration.chat_support import Call, ChatRig, Script, ask, make_rig, say
from tests.integration.d6_support import OWNER
from tests.integration.telegram_support import FakeTelegram
from tests.integration.test_ask_john import Prepared, prepared  # noqa: F401  (a fixture)
from tests.integration.test_end_to_end import FakeGoogle

pytestmark = pytest.mark.anyio

DAY = "2026-11-30"
START = "2026-11-30T15:00:00+01:00"
READ_TURN = f"what is on {DAY}"
S = ActionWorkflowState


class Models:
    """The namer, the labeller and the chooser as one scripted model."""

    def __init__(self, *, choice: str = "E1", name: str = "read-the-day") -> None:
        self.choice = choice
        self.name = name
        self.roles: list[str] = []

    @property
    def model(self) -> FunctionModel:
        async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            text = info.instructions or ""
            if CHOOSER_MARK in text:
                self.roles.append("chooser")
                return ModelResponse(parts=[TextPart(json.dumps({"choice": self.choice}))])
            if "Action labeller" in text:
                self.roles.append("labeller")
                prompt = "\n".join(
                    str(getattr(p, "content", "")) for m in messages for p in m.parts
                )
                keys = set(re.findall(r"\b\d+\.[a-z_]+\b", prompt))
                labels = {
                    k: "input" if k.split(".")[1] in {"day", "start", "when"} else "const"
                    for k in keys
                }
                return ModelResponse(parts=[TextPart(json.dumps({"labels": labels}))])
            self.roles.append("namer")
            body = {"name": self.name, "use_when": "when the owner asks what is on a day"}
            return ModelResponse(parts=[TextPart(json.dumps(body))])

        return FunctionModel(respond, model_name="synthetic-awf")


class Recorder:
    """What the Telegram notice factory was asked to show: (workflow name, token)."""

    def __init__(self, *, fail: bool = False) -> None:
        self.shown: list[tuple[str, str | None]] = []
        self.fail = fail

    def __call__(self, *_: Any) -> Recorder:
        return self

    def present(
        self, code: str | None, stored: Any, language: str | None = None
    ) -> ErrorCategory | None:
        if self.fail:
            raise RuntimeError("telegram is down")
        self.shown.append((stored.workflow.name, code))
        return None


async def inline[T](fn: Callable[[], T]) -> T:
    return fn()


class Wired:
    def __init__(self, tmp_path: Path, models: Models, recorder: Recorder | None = None) -> None:
        self.rig: ChatRig = make_rig(tmp_path)
        self.models = models
        self.recorder = recorder or Recorder()
        self.undos = SkillUndos(self.rig.clock)
        self.wired: WiredWorkflows = wire_action_workflows(
            self.rig.world.store,
            self.rig.clock,
            undos=self.undos,
            model=models.model,
            ctx=self.rig.ctx,
            notices=self.recorder,
        )
        self.services = self.wired.services
        self.rig.context.action_workflows = self.services
        self.wired.index.bind(self.rig.env)  # what `pa.app` does once it has built the chat parts
        self.wired.channel.port = SimpleNamespace(adapter=SimpleNamespace(chat_id="chat_1"))  # type: ignore[assignment]
        self.rig.event("own1", "Standup", f"{DAY}T10:00:00+01:00", f"{DAY}T10:30:00+01:00")

    @property
    def ctx(self) -> TrustedContext:
        return self.rig.ctx

    async def idle(self) -> IdlePass:
        """The draft pass waits ten minutes for a correction; then one real idle look."""
        await trace_hooks.drain()
        self.rig.clock.advance(timedelta(minutes=11))
        return await action_workflow_pass(
            self.services,
            model=self.models.model,
            model_lock=anyio.Lock(),
            blocking=inline,
            ctx=self.ctx,
            channel=self.wired.channel.port,  # type: ignore[arg-type]
            undos=self.undos,
            clock=self.rig.clock,
        )

    async def settle(self) -> None:
        """Wait out the trace hook and the draft pass's ten-minute wait for a correction."""
        await trace_hooks.drain()
        self.rig.clock.advance(timedelta(minutes=11))

    def why(self) -> list[str]:
        (stored,) = self.services.store.list(self.ctx)
        return [h.reason_code for h in self.services.store.history(self.ctx, stored.workflow_id)]

    def only(self) -> Any:
        (stored,) = self.services.store.list(self.ctx)
        return stored

    def desk(self) -> ConfirmationDesk:
        store, clock = self.rig.world.store, self.rig.clock
        return ConfirmationDesk(
            store,
            clock,
            OWNER,
            skill_undos=self.undos,
            sites=SitesService(SiteRegistry(store), clock),
            tools=ToolsService(store, clock, mode="fixture", actions=SourceActions(store, clock)),
        )

    def held(self) -> Any:
        return self.desk().items(
            issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE),
            self.rig.clock.now(),
        )

    def answer(self, item: Any, *, via: ProofVia | None) -> Any:
        proof = (
            None
            if via is None
            else InterfaceCodeProof(item.id, item.digest, OwnerInterface.APP, via)
        )
        return self.desk().answer(
            issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE),
            item.id,
            digest=item.digest,
            approve=True,
            interface=OwnerInterface.APP,
            proof=proof,
            now=self.rig.clock.now(),
        )

    def rows(self, sql: str) -> list[Any]:
        return self.rig.rows(sql)


@pytest.fixture
def wired(tmp_path: Path) -> Wired:
    return Wired(tmp_path, Models())


def read_script() -> Script:
    return Script([Call("calendar_read", {"day": DAY}), say("Standup at ten.")])


def run_script() -> RunScript:
    return RunScript([Call("workflow", {"name": "read-the-day", "inputs": {"day": DAY}}), "Done."])


async def learn_reads(w: Wired, chat_id: str = APP_CHAT_ID) -> Any:
    """The source turn; the next `look` drafts it from its own trace and checks the draft."""
    turn = await ask(w.rig, read_script(), READ_TURN, chat_id=chat_id)
    await w.settle()
    return turn


async def look(w: Wired) -> IdlePass:
    return await action_workflow_pass(
        w.services,
        model=w.models.model,
        model_lock=anyio.Lock(),
        blocking=inline,
        ctx=w.ctx,
        channel=w.wired.channel.port,  # type: ignore[arg-type]
        undos=w.undos,
        clock=w.rig.clock,
    )


# --- A: end to end, reads ------------------------------------------------------------------------


async def test_a_a_reads_turn_is_drafted_checked_switched_on_run_and_undone(
    wired: Wired,
) -> None:
    w = wired
    turn = await learn_reads(w)
    assert len(w.services.traces.pending(w.ctx, 50)) == 1  # one trace for the owner turn

    report = await look(w)

    assert (report.draft.count, report.draft.model_calls) == (1, 1)  # one draft, one namer call
    assert not report.check.unavailable and report.check.count == 1  # the check pass really ran
    stored = w.only()
    assert stored.state is S.ACTIVE and stored.activated_via is ActivationVia.AUTO_READS
    assert stored.workflow.effect_class is EffectClass.READS
    assert w.services.index.indexed(w.ctx) == {stored.workflow_id}  # type: ignore[attr-defined]
    (undo,) = w.held()  # the Undo sits in the one book the desk and the tap handler share
    assert undo.kind is ConfirmationKind.SKILL_UNDO and undo.asked_in is OwnerInterface.APP
    assert w.recorder.shown == []  # the app lists the held item; nothing is sent for it
    assert w.undos.held(str(OWNER))  # the book the Telegram `ku` tap redeems from
    assert turn.turn.event_id

    script = RunScript(
        [Call("workflow", {"name": "read-the-day", "inputs": {"day": DAY}}), "Done."]
    )
    second = await ask(w.rig, script, f"what is on {DAY} please")
    assert "workflow" in script.tool_names[0]
    assert "Used workflow" in second.result.text and "read-the-day v1" in second.result.text
    (run,) = w.rows("SELECT status, mode FROM action_workflow_runs")
    assert (run["status"], run["mode"]) == ("completed", "live")

    done = w.answer(undo, via=None)  # the desk path of the Undo tap
    assert isinstance(done, Answered) and done.outcome is Outcome.DONE
    assert w.services.store.get(w.ctx, stored.workflow_id).state is S.REMOVED  # type: ignore[union-attr]
    assert w.services.index.indexed(w.ctx) == set()  # type: ignore[attr-defined]
    signals = w.rows("SELECT kind FROM action_workflow_signals")
    assert [r["kind"] for r in signals] == [SignalKind.OWNER_UNDID.value]


async def test_a_plain_index_would_leave_the_check_unavailable(tmp_path: Path) -> None:
    """The reason for the late-bound environment: the same drafts, checked through a plain
    `AwfIndex`, are never replayed."""
    w = Wired(tmp_path, Models())
    plain = AwfIndex(w.rig.world.store, w.services.store, w.rig.clock)  # type: ignore[arg-type]
    w.services = type(w.services)(
        store=w.services.store,
        traces=w.services.traces,
        lifecycle=w.services.lifecycle,
        offers=w.services.offers,
        index=plain,
        runner=w.services.runner,
    )
    await learn_reads(w)
    report = await look(w)
    assert report.check.unavailable and w.only().state is S.DRAFT


# --- B: end to end, changes ----------------------------------------------------------------------


async def learn_move(w: Wired, chat_id: str) -> Any:
    move = Call("calendar_move", {"event": "E1", "start": START})
    script = Script([Call("calendar_read", {"day": DAY}), move, say("Moved.")])
    # The owner's own words name one certain time (audit 4: a move reads it as a create does);
    # it is the same instant as the script's START.
    turn = await ask(w.rig, script, f"move the standup on {DAY} to 15:00", chat_id=chat_id)
    assert w.rig.world.calendar.moves == 1
    await w.settle()
    return turn


async def test_b_a_changes_workflow_stays_checked_and_comes_on_only_for_a_spent_code(
    tmp_path: Path,
) -> None:
    w = Wired(tmp_path, Models(name="move-the-event"))
    await learn_move(w, APP_CHAT_ID)

    report = await look(w)

    assert report.check.count == 1 and not report.check.unavailable
    stored = w.only()
    assert stored.state is S.CHECKED, w.why()
    assert stored.workflow.effect_class is EffectClass.CHANGES
    source = w.services.traces.get(w.ctx, stored.workflow.source_trace_id)
    assert source is not None and source.calls[0].chosen_id == "E1"  # the read's pick is recorded
    assert all(a.value is None for c in source.calls for a in c.args)  # blanked once decided
    (item,) = w.held()
    assert item.kind is ConfirmationKind.WORKFLOW_ON
    for via in (None, ProofVia.TAP):  # a tap never switches a change on
        assert w.answer(item, via=via) is Refusal.NEEDS_CODE
    assert w.only().state is S.CHECKED

    done = w.answer(item, via=ProofVia.CODE)
    assert isinstance(done, Answered) and done.outcome is Outcome.DONE
    assert w.only().state is S.ACTIVE and w.only().activated_via is ActivationVia.OWNER_CODE

    # The next run goes through the direct path: the picked event has a guest, so the tool
    # asks for its one-use confirmation instead of the run moving it.
    w.rig.event("shared", "Offsite", f"{DAY}T13:00:00+01:00", f"{DAY}T14:00:00+01:00", guests=True)
    call = Call("workflow", {"name": "move-the-event", "inputs": {"start": START, "day": DAY}})
    run = RunScript([call, "Asked."], choices=["E2"])
    result = await ask(w.rig, run, "please move the event")
    assert len(result.result.confirmations) == 1 and w.rig.world.calendar.moves == 1


async def test_b_a_terminal_changes_offer_falls_back_to_telegram_through_the_channel(
    tmp_path: Path,
) -> None:
    w = Wired(tmp_path, Models(name="move-the-event"))
    await learn_move(w, CLI_CHAT_ID)

    await look(w)

    assert w.only().state is S.CHECKED
    (item,) = w.held()
    assert item.kind is ConfirmationKind.WORKFLOW_ON and item.asked_in is OwnerInterface.TELEGRAM
    assert w.recorder.shown == [("move-the-event", None)]


# --- D and E -------------------------------------------------------------------------------------


async def test_d_erasing_the_source_message_erases_trace_workflow_and_chunk(wired: Wired) -> None:
    w = wired
    turn = await learn_reads(w)
    await look(w)
    stored = w.only()
    chunk = "SELECT 1 FROM retrieval_chunks WHERE corpus = 'workflow' AND source_ref LIKE 'awf:%'"
    assert len(w.rows(chunk)) == 1 and w.rows("SELECT 1 FROM action_traces")

    with w.rig.world.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE source_events SET retention = 'erased' WHERE event_id = ?",
            (turn.turn.event_id,),
        )

    assert w.services.store.get(w.ctx, stored.workflow_id) is None
    assert w.rows(chunk) == [] and w.rows("SELECT 1 FROM action_traces") == []
    assert w.held() == ()  # the Undo for it is swept from the desk


async def test_e_a_notifier_failure_does_not_break_the_check_pass(tmp_path: Path) -> None:
    w = Wired(tmp_path, Models(), Recorder(fail=True))
    await learn_reads(w, CLI_CHAT_ID)  # a terminal turn: the notice goes to Telegram

    report = await look(w)

    assert report.check.count == 1
    assert w.only().state is S.ACTIVE  # the notice failed, the workflow is still on


async def test_e_a_failed_offer_leaves_it_checked_and_the_next_look_finishes_it(
    wired: Wired, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = wired
    offers = w.services.offers
    assert isinstance(offers, HeldOffers)
    real, calls = offers.offer_undo, {"n": 0}

    def flaky(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "book unavailable")
        return real(*args, **kwargs)

    monkeypatch.setattr(offers, "offer_undo", flaky)
    await learn_reads(w)
    await look(w)
    assert w.only().state is S.CHECKED, w.why()  # not on: the Undo could not be offered first

    await look(w)
    assert w.only().state is S.ACTIVE and len(w.held()) == 1


# --- `/workflows` over the wired index and desk --------------------------------------------------


async def test_workflows_lists_a_wired_workflow_and_a_switch_on_goes_through_the_desk(
    tmp_path: Path,
) -> None:
    w = Wired(tmp_path, Models(name="move-the-event"))
    commands = w.wired.commands
    asked = {"interface": OwnerInterface.APP, "resource_id": APP_CHAT_ID}
    await learn_move(w, APP_CHAT_ID)
    await look(w)
    assert w.only().state is S.CHECKED
    listed = commands.handle(w.ctx, "list", "", **asked)
    assert "move-the-event" in listed.text and not listed.refused

    (offered,) = w.held()  # the check's own offer: the owner says no, which leaves it checked
    cli = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    declined = w.desk().answer(
        cli,
        offered.id,
        digest=offered.digest,
        approve=False,
        interface=OwnerInterface.APP,
        proof=None,
        now=w.rig.clock.now(),
    )
    assert isinstance(declined, Answered) and w.held() == ()

    reply = commands.handle(w.ctx, "on", "move-the-event", **asked)

    assert not reply.refused
    (item,) = w.held()  # a held switch-on made through the wired offers, for a typed code
    assert item.kind is ConfirmationKind.WORKFLOW_ON and item.asked_in is OwnerInterface.APP
    assert w.only().state is S.CHECKED  # the command never switches a change on by itself
    assert w.answer(item, via=ProofVia.CODE).outcome is Outcome.DONE  # type: ignore[union-attr]
    assert w.only().state is S.ACTIVE

    off = commands.handle(w.ctx, "off", "move-the-event", **asked)
    assert not off.refused and w.only().state is S.OFF
    assert w.services.index.indexed(w.ctx) == set()  # type: ignore[attr-defined]  # the real index


async def test_workflows_lists_an_active_reads_workflow_found_in_the_wired_index(
    wired: Wired,
) -> None:
    w = wired
    await learn_reads(w)
    await look(w)
    listed = w.wired.commands.handle(
        w.ctx, "list", "", interface=OwnerInterface.TELEGRAM, resource_id="chat_1"
    )
    assert "read-the-day" in listed.text
    assert w.services.index.indexed(w.ctx)  # type: ignore[attr-defined]


# --- the notifier --------------------------------------------------------------------------------


def test_the_notifier_routes_by_the_interface_that_asked(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    channel, rec = ChannelRef(), Recorder()
    notifier = AwfNotifier(rig.ctx, rig.world.store, rig.clock, channel, rec)
    stored = SimpleNamespace(workflow=SimpleNamespace(name="x"))

    notifier.present(stored, OwnerInterface.TELEGRAM, "tok")  # type: ignore[arg-type]
    assert rec.shown == []  # no open channel: the held item, or /workflows, carries it
    channel.port = SimpleNamespace(adapter=SimpleNamespace(chat_id="c"))  # type: ignore[assignment]
    notifier.present(stored, OwnerInterface.APP, "tok")  # type: ignore[arg-type]
    assert rec.shown == []  # the app lists its held item
    notifier.present(stored, OwnerInterface.TELEGRAM, "tok")  # type: ignore[arg-type]
    notifier.present(stored, OwnerInterface.TERMINAL, None)  # type: ignore[arg-type]
    assert rec.shown == [("x", "tok"), ("x", None)]  # the terminal falls back to Telegram


# --- the app's own wiring (`pa.app._runtime_parts`) ----------------------------------------------


def app_deps(
    prepared: Prepared,  # noqa: F811
    mode: RuntimeMode,
) -> tuple[Any, Any, list[int]]:
    """`pa run`'s wiring over a model that fails every request (nothing reachable)."""
    cfg = prepared.settings.model_copy(update={"mode": mode})
    requests: list[int] = []

    async def unreachable(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        requests.append(1)
        raise ModelAPIError("synthetic", "no model is reachable")

    model = FunctionModel(unreachable, model_name="synthetic-down")
    env = TelegramEnvironment(
        data_dir=cfg.data_dir,
        mode=RuntimeMode.FIXTURE,
        secrets=prepared.secrets,
        transport=FakeTelegram().transport(),
        clock=prepared.vt.clock,
    )
    parts, close = _runtime_parts(
        cfg,
        OWNER,
        RuntimeSeams(
            secrets=prepared.secrets,
            google=FakeGoogle(FakeGmailApi()),
            telegram=env,
            model=lambda: model,
            clock=prepared.vt.clock,
        ),
    )
    store = open_store(database_path(cfg))
    assert parts.ask is not None
    return parts.ask(store), (store, close), requests


def test_c_a_fixture_run_builds_no_services_and_learns_nothing(
    prepared: Prepared,  # noqa: F811
) -> None:
    deps, (store, _close), requests = app_deps(prepared, RuntimeMode.FIXTURE)
    try:
        assert deps.action_workflows is None and deps.awf_channel is None
        assert deps.awf_commands is None
        assert deps.chat_agent.context.action_workflows is None  # the hooks see nothing to feed
        assert requests == []
    finally:
        store.close()


def test_f_a_personal_run_wires_the_real_services_and_needs_no_model_to_start(
    prepared: Prepared,  # noqa: F811
) -> None:
    deps, (store, _close), requests = app_deps(prepared, RuntimeMode.PERSONAL)
    try:
        services = deps.action_workflows
        assert isinstance(services.runner, StepRunner)
        assert isinstance(services.index, LateCheckingIndex)
        assert isinstance(services.offers, HeldOffers)
        assert services.offers._undos is deps.skill_undos  # type: ignore[attr-defined]  # one book
        assert services.offers._switch_ons is deps.skill_undos.workflows  # type: ignore[attr-defined]
        assert deps.chat_agent.context.action_workflows is services
        assert deps.awf_channel is not None
        assert deps.awf_commands._offers is services.offers  # type: ignore[union-attr]  # same desk
        ctx = issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.PERSONAL)
        reader = services.index.reader(ctx, prepared.vt.clock.now())  # bound: the check can read
        assert reader is not None
        assert requests == []  # building asks the model nothing
    finally:
        store.close()
