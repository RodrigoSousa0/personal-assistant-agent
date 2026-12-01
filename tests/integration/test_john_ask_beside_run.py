"""D11.13: the terminal answers while `john run` runs when the model is the hosted Claude model.

The local model keeps its refusal (one GPU, one resident model). With the hosted provider the
terminal and Telegram may both be used; two terminal sessions still serialize on the `john-model`
file lock. Nothing here calls a provider: the model is a scripted `FunctionModel`, and "hosted" is
the setting the program builder reads (`_hosted`) or the flag it passes.
"""

from __future__ import annotations

import contextlib
import io
import json
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio
import pytest

from pa import app
from pa.agents import hosted_usage
from pa.agents.hosted_usage import UsageStore
from pa.cli.ask import (
    SESSION_BUSY_LINE,
    CliAsk,
    LazyCliAsk,
    model_lock_base,
)
from pa.cli.local_channel import LocalOwnerChannel
from pa.cli.program import ProgramSeams
from pa.core.clock import VirtualClock
from pa.core.ids import EntityId
from pa.core.models import RuntimeMode
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store, open_store
from pa.ops.backup import instance_lock
from pa.ops.config import ModelProvider, Settings
from pa.ops.onboarding import find_owner_entity
from pa.ops.runtime import AskDeps, database_path
from tests.integration.test_ask_john import (  # noqa: F401  (`prepared` is a fixture)
    OWNER,
    QUESTION,
    Models,
    Prepared,
    ask_world,
    distinct_answers,
    prepared,
    running,
    settle,
)
from tests.integration.test_end_to_end import World
from tests.integration.test_john_ask import CONTROL, Cli, _deps, cli_of  # noqa: F401
from tests.integration.test_john_cli_session import Script
from tests.integration.test_owner_facts_runtime import Mixed, facts_world


def hosted_cli(cli: Cli) -> CliAsk:
    """The terminal's ask path as `_ask_builder` builds it for the hosted provider."""
    return CliAsk(
        cli.deps,
        cli.ctx,
        cli.world.vt.clock,
        CONTROL,
        db_path=cli.db,
        per_hour=cli.world.settings.ask_rate_per_hour,
        store=cli.store,
        owner_entity=find_owner_entity(cli.store, cli.ctx) or EntityId("no_owner_entity_yet"),
    )


# --- C1: with `john run` up the terminal asks through the API and is never a second model ----


class ApiStub:
    """The harness client, answered by a function: no socket, no model."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def answer(self, text: str, *, on_activity: Any = None) -> str:
        self.asked.append(text)
        return "It is at 14:00 (through the API)."


@pytest.mark.parametrize("provider", [ModelProvider.ANTHROPIC, ModelProvider.OLLAMA])
def test_c1_lock_held_the_question_goes_through_the_api_and_no_model_is_built(
    tmp_path: Path, provider: ModelProvider
) -> None:
    del provider  # the path no longer depends on the provider: that is the point
    db = tmp_path / "x.db"
    api = ApiStub()
    lazy = LazyCliAsk(
        lambda: pytest.fail("built"),
        available=True,
        db_path=db,
        harness=api,  # type: ignore[arg-type]  # a stub
    )
    with instance_lock(db):
        assert "14:00" in lazy.answer(QUESTION)
    assert api.asked == [QUESTION]


def test_c1_lock_held_with_no_api_is_a_typed_refusal_never_a_model_or_a_turn(
    cli_of: Callable[..., tuple[Cli, World]],  # noqa: F811
) -> None:
    models = Models()
    cli, _ = cli_of(models)
    lazy = LazyCliAsk(lambda: pytest.fail("built"), available=True, db_path=cli.db)
    with instance_lock(cli.db):
        with pytest.raises(PaError, match="not answering"):
            lazy.answer(QUESTION)
        ask = hosted_cli(cli)  # even a hosted CliAsk built by hand refuses: the backstop
        try:
            with pytest.raises(PaError, match="not answering"):
                ask.answer(QUESTION)
        finally:
            ask.close()
    assert models.calls == [] and cli.turns() == []


def test_c2_the_memory_voice_never_calls_a_model_while_john_run_runs(
    tmp_path: Path,
) -> None:
    from pa.cli.program import _memory_voice

    called: list[int] = []

    def factory(*_a: Any) -> Any:
        called.append(1)
        raise AssertionError("a model dependency was built")

    db = tmp_path / "x.db"
    values: dict[str, Any] = {
        "data_dir": tmp_path,
        "voice": "model",
        "model_provider": ModelProvider.ANTHROPIC,
    }
    settings = Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue] - runtime-only
    seams = ProgramSeams(ask_deps=factory)
    say = _memory_voice(settings, OWNER, None, None, seams, db)  # type: ignore[arg-type]  # not used
    assert say is not None
    with instance_lock(db):
        assert say("listing") is None  # code's listing is shown as written
    assert called == []


def test_c2_beside_run_and_the_running_line_are_gone_from_the_source_and_the_docs_say_so() -> None:
    root = Path(__file__).resolve().parents[2]
    for path in (root / "src" / "pa").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "beside_run" not in text and "RUNNING_LINE" not in text, path
        assert "stop `john run` to ask here" not in text, path
    operations = (root / "docs" / "operations.md").read_text(encoding="utf-8")
    assert "beside_run" not in operations and "answers free text beside" not in operations
    assert "app API" in operations  # what the terminal does beside `john run`


def test_two_hosted_terminal_sessions_still_take_turns(
    cli_of: Callable[..., tuple[Cli, World]],  # noqa: F811
) -> None:
    models = Models()
    cli, _ = cli_of(models)
    second = hosted_cli(cli)
    try:
        with instance_lock(model_lock_base(cli.db)):
            # the first session is thinking (it holds john-model); the terminal takes turns
            assert second.answer(QUESTION) == SESSION_BUSY_LINE
        assert models.calls == [] and cli.turns() == []
        assert "14:00" in second.answer(QUESTION)
    finally:
        second.close()


def test_the_run_lock_and_the_terminal_model_lock_are_independent(
    cli_of: Callable[..., tuple[Cli, World]],  # noqa: F811
) -> None:
    """`john run` holds only its instance lock; the terminal lock stays free for a session."""
    cli, _ = cli_of(Models())
    with instance_lock(cli.db), instance_lock(model_lock_base(cli.db)):
        pass


# --- the session and the entry ----


def _entry(
    prepared: Prepared,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    lines: tuple[str, ...],
) -> tuple[str, Models]:
    models = Models(ask=distinct_answers())
    world = ask_world(prepared, models)
    settings = world.settings
    monkeypatch.chdir(Path(settings.data_dir).parent)
    monkeypatch.setenv("PA_MODE", "fixture")
    monkeypatch.setenv("PA_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("PA_RUN_OWNER", str(OWNER))
    monkeypatch.setenv("PA_MODEL_PROVIDER", provider)

    async def close() -> None:
        return None

    def deps(_s: Any, _o: Any, store: Store, _secrets: Any) -> tuple[AskDeps | None, Any]:
        assert world.parts.ask is not None
        return world.parts.ask(store), close

    out = io.StringIO()
    seams = ProgramSeams(
        stdout=out,
        env={"NO_COLOR": "1"},
        read=Script(*lines, "/quit"),
        stdin_tty=lambda: False,
        secrets=prepared.secrets,
        clock=world.vt.clock,
        history=False,
        ask_deps=deps,
    )
    with instance_lock(database_path(settings)), contextlib.redirect_stdout(out):
        assert app.main([], prog="john", seams=seams) == 0
    return out.getvalue(), models


@pytest.mark.parametrize("provider", ["anthropic", "ollama"])
def test_c1_the_session_with_the_run_lock_held_says_the_app_is_off_and_calls_no_model(
    prepared: Prepared,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    text, models = _entry(prepared, monkeypatch, provider, (QUESTION,))
    assert "its app is off" in text  # the typed sentence, in both providers
    assert "ask on Telegram" not in text and "stop `john run`" not in text
    assert models.calls == []


def test_the_free_text_gate_does_not_depend_on_the_run_lock(
    cli_of: Callable[..., tuple[Cli, World]],  # noqa: F811
) -> None:
    """`can_ask` is about a paired control connection only, so the session does not draw the
    "once Telegram is set up" screen while `john run` holds its lock."""
    cli, _ = cli_of(Models())
    channel = LocalOwnerChannel(
        cli.store,
        OWNER,
        cli.world.vt.clock,
        RuntimeMode.FIXTURE,
        control_connection=CONTROL,
        ask=LazyCliAsk(lambda: cli.ask, available=True, db_path=cli.db),
    )
    with instance_lock(cli.db):
        assert channel.can_ask


# --- the shared stores beside `john run` ----


def test_two_instances_on_one_data_dir_lose_no_spend_and_the_cap_binds_both(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The terminal's store and `john run`'s store are separate objects on one usage file."""
    monkeypatch.setattr(hosted_usage, "LOCK_WAIT_S", 60)
    clock = VirtualClock(datetime(2026, 11, 18, 12, tzinfo=UTC))
    model = "claude-haiku-5-5"
    errors: list[BaseException] = []

    def worker(store: UsageStore) -> None:
        try:
            for _ in range(15):
                held = store.reserve(input_tokens=1000, max_output_tokens=500)
                store.settle(held, input_tokens=900, output_tokens=100)
        except BaseException as exc:
            errors.append(exc)

    terminal = UsageStore(tmp_path, clock, model=model, budget_cents=10_000)
    run = UsageStore(tmp_path, clock, model=model, budget_cents=10_000)
    threads = [threading.Thread(target=worker, args=(s,)) for s in (terminal, run)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    document = json.loads((tmp_path / hosted_usage.USAGE_FILE).read_text(encoding="utf-8"))
    assert document["calls"] == 30
    assert document["spend_nano"] == 30 * terminal.cost_nano(900, 100)

    # The cap: one instance spends the budget, the other is refused.
    capped = tmp_path / "capped"
    first = UsageStore(capped, clock, model=model, budget_cents=1)
    other = UsageStore(capped, clock, model=model, budget_cents=1)
    out = 6_000_000 // hosted_usage.price_for(model).output_nano
    first.settle(
        first.reserve(input_tokens=0, max_output_tokens=out), input_tokens=0, output_tokens=out
    )
    with pytest.raises(PaError) as exc:
        other.reserve(input_tokens=0, max_output_tokens=out)
    assert exc.value.category is ErrorCategory.BUDGET_EXHAUSTED


def test_a_terminal_turn_and_a_telegram_turn_written_together_are_both_kept(
    cli_of: Callable[..., tuple[Cli, World]],  # noqa: F811
) -> None:
    cli, world = cli_of(Models())
    telegram_store = open_store(cli.db)
    telegram_log = _deps(world, telegram_store).log
    errors: list[BaseException] = []
    rounds = 25

    def write(log: Any, chat: str, prefix: str) -> None:
        try:
            for n in range(rounds):
                log.record_owner_message(
                    cli.ctx,
                    connection_id=str(CONTROL),
                    chat_id=chat,
                    provider_message_id=f"{prefix}_{n}",
                    text=f"{prefix} message {n}",
                )
        except BaseException as exc:
            errors.append(exc)

    try:
        threads = [
            threading.Thread(target=write, args=(cli.deps.log, "cli", "cli")),
            threading.Thread(target=write, args=(telegram_log, "555000111", "tg")),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        telegram_store.close()
    assert errors == []  # no "database is locked" past the busy timeout
    texts = {row[1] for row in cli.turns()}
    assert len(texts) == 2 * rounds
    assert {f"cli message {n}" for n in range(rounds)} <= texts
    assert {f"tg message {n}" for n in range(rounds)} <= texts


# --- the facts pass in `john run` reads a terminal turn ----


@pytest.mark.anyio
async def test_the_run_process_saves_a_fact_from_a_terminal_turn_and_the_next_reply_says_so(
    prepared: Prepared,  # noqa: F811
) -> None:
    mixed = Mixed()
    world = facts_world(prepared, mixed)
    cli = Cli(world)
    ask = hosted_cli(cli)
    try:
        with contextlib.nullcontext():  # the terminal's own process (no `john run` beside it)
            first = await anyio.to_thread.run_sync(ask.answer, "Hi, I am Sam.")
        assert first == "Nice to meet you, Sam."
        async with running(world.supervisor):
            await settle(world, lambda: bool(world.query("SELECT 1 FROM owner_notes")))
        assert world.query("SELECT kind, key, source FROM owner_notes") == [
            ("profile", "name", "model_from_message")
        ]
        assert len(mixed.facts_prompts) == 1 and "Hi, I am Sam." in mixed.facts_prompts[0]
        with contextlib.nullcontext():
            second = await anyio.to_thread.run_sync(ask.answer, "What next?")
        assert "Saved: The owner's name is Sam Example" in second
    finally:
        await anyio.to_thread.run_sync(ask.close)
        await anyio.to_thread.run_sync(cli.close)
        await world.close()
