"""D1.7e: a hosted refusal is a wait, not a failed job.

The model-level half: which refusals are a `HostedWait`, when each ends, what one call may spend
learning it, and what is not a wait. Offline on `httpx2.MockTransport` through the helpers of the
D1.7a suite. The supervisor half is `tests/integration/test_hosted_waits.py`.
"""

from __future__ import annotations

import json
import pickle
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic_ai import Agent, models
from pydantic_ai.exceptions import (
    ModelAPIError,
    ModelConnectionError,
    ModelHTTPError,
    ModelTimeoutError,
)
from pydantic_ai.models.function import FunctionModel
from tests.unit.test_hosted_llm import (
    KEY,
    MODEL,
    T0,
    Api,
    ask,
    err,
    make,
    ok,
    settings_for,
)

from pa.agents import hosted_llm, llm
from pa.agents.hosted_llm import HostedUnavailable
from pa.agents.hosted_usage import USAGE_FILE
from pa.agents.hosted_wait import FALLBACK_KEY, HostedWait, LateHostedModel, WaitReason
from pa.agents.llm import close_agent_model, is_guarded_model, model_wait, role_settings
from pa.channel.fallback_text import FALLBACK
from pa.core.clock import VirtualClock
from pa.core.results import ErrorCategory, PaError
from pa.ingest.triage_job import never_reached_model

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def _allow_model_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)


def write_usage(tmp_path: Path, spend_nano: int, month: str = "2026-11") -> None:
    (tmp_path / USAGE_FILE).write_text(
        json.dumps(
            {
                "version": 1,
                "month": month,
                "calls": 1,
                "input_tokens": 1,
                "output_tokens": 1,
                "spend_nano": spend_nano,
            }
        ),
        encoding="utf-8",
    )


async def refused(model: Any, text: str = "hello") -> HostedWait:
    with pytest.raises(HostedWait) as caught:
        await ask(model, text)
    return caught.value


# --- the class ----------------------------------------------------------------------------------


def test_the_wait_module_never_imports_the_sdk() -> None:
    code = (
        "import sys\n"
        "import pa.agents.hosted_wait, pa.agents.llm\n"
        "assert 'anthropic' not in sys.modules, 'anthropic imported'\n"
        "assert 'pa.agents.hosted_llm' not in sys.modules, 'hosted_llm imported'\n"
    )
    result = subprocess.run(  # noqa: S603  # fixed interpreter and a fixed script
        [sys.executable, "-c", code], capture_output=True, text=True, check=False, timeout=120
    )
    assert result.returncode == 0, result.stderr[-400:]


@pytest.mark.parametrize("reason", list(WaitReason))
def test_a_wait_names_only_its_reason_and_survives_a_pickle(reason: WaitReason) -> None:
    until = T0 + timedelta(hours=1)
    wait = HostedWait(reason, until=until, model_name="claude-haiku-5-5")
    assert isinstance(wait, ModelAPIError)
    assert reason.value in str(wait)
    assert "sk-" not in str(wait) and "key" not in str(wait).replace(reason.value, "")
    copy = pickle.loads(pickle.dumps(wait))  # noqa: S301  # our own object
    assert (copy.reason, copy.until, copy.category) == (reason, until, wait.category)
    assert isinstance(wait.category, ErrorCategory)


def test_every_reason_has_a_sentence_in_both_languages() -> None:
    for reason in WaitReason:
        key = FALLBACK_KEY[reason]
        assert FALLBACK["en"][key] and FALLBACK["pt"][key]


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (ModelHTTPError(503, "m", {"error": "busy"}), False),
        (ModelHTTPError(429, "m", {"error": "slow"}), False),
        (ModelConnectionError("m", "x", phase="connect"), True),
        (ModelConnectionError("m", "x", phase="pool"), True),
        (ModelConnectionError("m", "x", phase="write"), False),
        (ModelConnectionError("m", "x", phase="read"), False),
        (ModelConnectionError("m", "x"), False),
        (ModelTimeoutError("m", "x", phase="read"), False),
        (ModelAPIError("m", "x"), False),
        (TimeoutError(), False),
        (ValueError("x"), False),
        (PaError(ErrorCategory.SOURCE_UNAVAILABLE, "x"), False),
        *[(HostedWait(reason), True) for reason in WaitReason],
    ],
)
async def test_never_reached_model_keeps_its_answer_and_adds_the_waits(
    exc: BaseException, expected: bool
) -> None:
    """Item 10: the local answers are pinned as they were; item 3: a wait never left."""
    assert never_reached_model(exc) is expected


# --- each refusal, when it ends, and what it cost (items 1, 2 and 4) ----------------------------


async def test_the_monthly_budget_waits_until_the_month_turns(tmp_path: Path) -> None:
    clock = VirtualClock(datetime(2026, 11, 30, 23, 0, tzinfo=UTC))
    api = Api()
    model = make(tmp_path, api, clock=clock, claude_monthly_budget_usd_cents=1)
    write_usage(tmp_path, 9_999_999)
    seen = model.current_wait()
    assert seen is not None and seen.reason is WaitReason.MONTHLY_BUDGET
    assert seen.until == datetime(2026, 12, 1, tzinfo=UTC)
    assert seen.category is ErrorCategory.BUDGET_EXHAUSTED
    raised = await refused(model)
    assert (raised.reason, raised.until) == (WaitReason.MONTHLY_BUDGET, seen.until)
    assert api.requests == []
    clock.advance(timedelta(hours=1))
    assert model.current_wait() is None
    await ask(model)
    assert len(api.requests) == 1


async def test_a_budget_with_room_for_the_largest_call_is_not_a_wait(tmp_path: Path) -> None:
    api = Api()
    model = make(tmp_path, api)  # 100 euros: the default
    write_usage(tmp_path, 5_000_000_000)
    assert model.current_wait() is None


async def test_the_daily_cap_waits_until_the_oldest_call_leaves_the_day(tmp_path: Path) -> None:
    clock = VirtualClock(T0)
    api = Api()
    model = make(tmp_path, api, clock=clock, claude_calls_per_day=2)
    await ask(model)
    clock.advance(timedelta(hours=1))
    await ask(model)
    seen = model.current_wait()
    assert seen is not None and seen.reason is WaitReason.DAILY_CAP
    assert seen.until == T0 + timedelta(days=1)
    assert seen.category is ErrorCategory.RATE_LIMITED
    assert (await refused(model)).reason is WaitReason.DAILY_CAP
    assert len(api.requests) == 2
    clock.advance(timedelta(hours=23))
    assert model.current_wait() is None
    await ask(model)
    assert len(api.requests) == 3


@pytest.mark.parametrize(("headers", "seconds"), [({"retry-after": "30"}, 30), ({}, 60)])
async def test_a_429_pauses_for_retry_after_or_one_minute_and_spends_one_call(
    tmp_path: Path, headers: dict[str, str], seconds: int
) -> None:
    clock = VirtualClock(T0)
    api = Api(err(429, "rate_limit_error", headers=headers), ok())
    model = make(tmp_path, api, clock=clock)
    learned = await refused(model)
    assert learned.reason is WaitReason.RATE_PAUSE
    assert learned.until == T0 + timedelta(seconds=seconds)
    assert learned.category is ErrorCategory.RATE_LIMITED
    for _ in range(3):
        assert (await refused(model)).reason is WaitReason.RATE_PAUSE
    assert len(api.requests) == 1
    seen = model.current_wait()
    assert seen is not None and seen.until == learned.until
    clock.advance(timedelta(seconds=seconds))
    assert model.current_wait() is None
    await ask(model)
    assert len(api.requests) == 2


@pytest.mark.parametrize("status", [401, 403])
async def test_a_refused_key_waits_for_ever_and_spends_one_call(
    tmp_path: Path, status: int
) -> None:
    api = Api(err(status, "authentication_error"), ok())
    model = make(tmp_path, api)
    learned = await refused(model)
    assert (learned.reason, learned.until) == (WaitReason.KEY_REJECTED, None)
    assert learned.category is ErrorCategory.PERMISSION_DENIED
    for _ in range(3):
        assert (await refused(model)).reason is WaitReason.KEY_REJECTED
    assert len(api.requests) == 1
    seen = model.current_wait()
    assert seen is not None and seen.reason is WaitReason.KEY_REJECTED
    # A rebuilt model (a new key) reaches the wire again.
    fresh = make(tmp_path, api)
    assert fresh.current_wait() is None
    await ask(fresh)
    assert len(api.requests) == 2


@pytest.mark.parametrize(
    "reply", [err(402, "billing_error"), err(400, "billing_error")], ids=["402", "billing-type"]
)
async def test_no_credit_waits_fifteen_minutes_and_spends_one_call(
    tmp_path: Path, reply: httpx2.Response
) -> None:
    clock = VirtualClock(T0)
    api = Api(reply, ok())
    model = make(tmp_path, api, clock=clock)
    learned = await refused(model)
    assert learned.reason is WaitReason.NO_CREDIT
    assert learned.until == T0 + timedelta(minutes=15)
    assert learned.category is ErrorCategory.BUDGET_EXHAUSTED
    clock.advance(timedelta(minutes=14))
    assert (await refused(model)).reason is WaitReason.NO_CREDIT
    assert len(api.requests) == 1
    clock.advance(timedelta(minutes=1))
    assert model.current_wait() is None
    await ask(model)
    assert len(api.requests) == 2


async def test_a_damaged_usage_file_waits_until_it_is_deleted(tmp_path: Path) -> None:
    api = Api()
    model = make(tmp_path, api)
    (tmp_path / USAGE_FILE).write_text("{broken", encoding="utf-8")
    seen = model.current_wait()
    assert seen is not None and (seen.reason, seen.until) == (WaitReason.USAGE_FILE, None)
    assert (await refused(model)).reason is WaitReason.USAGE_FILE
    assert api.requests == []
    (tmp_path / USAGE_FILE).unlink()
    assert model.current_wait() is None
    await ask(model)
    assert len(api.requests) == 1


async def test_a_folder_that_cannot_hold_the_usage_file_is_a_usage_wait(tmp_path: Path) -> None:
    blocker = tmp_path / "not_a_folder"
    blocker.write_text("x", encoding="utf-8")
    api = Api()
    model = make(tmp_path, api, data_dir=blocker)
    assert (await refused(model)).reason is WaitReason.USAGE_FILE
    assert api.requests == []


# --- what is not a wait (items 10 and 11 and the wire guard) ------------------------------------


@pytest.mark.parametrize(
    "reply",
    [
        err(500, "api_error"),
        err(529, "overloaded_error"),
        httpx2.ReadTimeout("slow"),
        httpx2.ReadError("lost"),
        httpx2.WriteError("lost"),
        err(400, "invalid_request_error"),
    ],
    ids=["500", "529", "read-timeout", "lost-read", "lost-write", "400"],
)
async def test_other_failures_are_not_waits_and_set_no_wait(tmp_path: Path, reply: Any) -> None:
    api = Api(reply, ok())
    model = make(tmp_path, api)
    with pytest.raises((PaError, HostedUnavailable, ModelConnectionError)) as caught:
        await ask(model)
    assert not isinstance(caught.value, HostedWait)
    assert model.current_wait() is None
    await ask(model)
    assert len(api.requests) == 2


async def test_a_refused_connect_is_a_wait_that_names_itself(tmp_path: Path) -> None:
    """It was the model library's connection error, which a triage job counts as a try: a night
    without a connection failed a window for every twelve knocks."""
    api = Api(httpx2.ConnectError("refused"))
    model = make(tmp_path, api)
    with pytest.raises(HostedWait) as caught:
        await ask(model)
    assert caught.value.reason is WaitReason.UNREACHABLE and caught.value.until is not None
    assert never_reached_model(caught.value)
    found = model.current_wait()
    assert found is not None and found.reason is WaitReason.UNREACHABLE


async def test_a_request_refused_by_the_wire_guard_is_not_a_wait(tmp_path: Path) -> None:
    api = Api()
    model = make(tmp_path, api)
    with pytest.raises(PaError) as caught:
        await ask(model, "x " * 20000)  # far over the input cap
    assert not isinstance(caught.value, HostedWait)  # one request's fault, not the account's
    assert model.current_wait() is None and api.requests == []


# --- the accessor ---------------------------------------------------------------------------------


async def test_model_wait_answers_for_hosted_and_never_for_the_local_or_test_models(
    tmp_path: Path,
) -> None:
    clock = VirtualClock(T0)
    api = Api(err(401, "authentication_error"))
    model = make(tmp_path, api, clock=clock)
    assert model_wait(model) is None
    await refused(model)
    seen = model_wait(model)
    assert seen is not None and seen.reason is WaitReason.KEY_REJECTED
    assert len(api.requests) == 1  # asking sent nothing
    local = llm.build_local_model(settings_for(tmp_path, model_provider="ollama"))
    assert model_wait(local) is None
    assert model_wait(FunctionModel(lambda m, i: None)) is None  # type: ignore[arg-type,return-value]
    await close_agent_model(local)


# --- no key at the start (item 5) -----------------------------------------------------------------


def late(
    tmp_path: Path, keys: list[str | None], api: Api, clock: VirtualClock
) -> tuple[LateHostedModel, list[int]]:
    builds: list[int] = []

    def build() -> Any:
        builds.append(1)
        return hosted_llm.build_hosted_model(
            settings_for(tmp_path),
            key_source=lambda: keys[0],
            transport=api.transport,
            clock=clock,
        )

    return LateHostedModel(build, clock, "claude-haiku-5-5"), builds


async def test_a_missing_key_waits_and_is_looked_for_once_a_minute(tmp_path: Path) -> None:
    clock = VirtualClock(T0)
    keys: list[str | None] = [None]
    api = Api()
    model, builds = late(tmp_path, keys, api, clock)
    assert is_guarded_model(model)
    assert model.model_name == "claude-haiku-5-5"
    for _ in range(50):
        seen = model_wait(model)
        assert seen is not None and (seen.reason, seen.until) == (WaitReason.NO_KEY, None)
    assert builds == [1]  # fifty passes in the same instant: one look
    clock.advance(timedelta(seconds=59))
    assert model_wait(model) is not None and builds == [1]
    clock.advance(timedelta(seconds=1))
    assert model_wait(model) is not None and builds == [1, 1]
    keys[0] = KEY
    assert model_wait(model) is not None and builds == [1, 1]  # not yet a minute
    clock.advance(timedelta(minutes=1))
    assert model_wait(model) is None and builds == [1, 1, 1]
    for _ in range(5):
        assert model_wait(model) is None
    assert builds == [1, 1, 1]  # built: never again
    assert api.requests == []


async def test_a_call_while_the_key_is_missing_is_a_wait_and_after_it_is_stored_a_call(
    tmp_path: Path,
) -> None:
    clock = VirtualClock(T0)
    keys: list[str | None] = [None]
    api = Api(ok("fine"))
    model, _ = late(tmp_path, keys, api, clock)
    agent = Agent(model, retries=0)
    settings = role_settings(thinking=False, max_tokens=64, timeout_s=3.0)
    with pytest.raises(HostedWait) as caught:
        await agent.run("hello", model_settings=settings)
    assert caught.value.reason is WaitReason.NO_KEY and api.requests == []
    keys[0] = KEY
    clock.advance(timedelta(minutes=2))
    result = await agent.run("hello", model_settings=settings)
    assert result.output == "fine" and len(api.requests) == 1
    await close_agent_model(model)


async def test_a_key_the_builder_refuses_for_another_reason_is_not_hidden(
    tmp_path: Path,
) -> None:
    clock = VirtualClock(T0)

    def build() -> Any:
        raise PaError(ErrorCategory.INVALID_INPUT, "this Claude model cannot run")

    model = LateHostedModel(build, clock, "claude-haiku-5-5")
    with pytest.raises(PaError):
        model_wait(model)


# --- review round ---------------------------------------------------------------------------------


def test_a_late_model_that_cannot_be_built_says_so_every_time_and_never_says_no_key() -> None:
    """A builder fault that is not a missing key (a Claude model the class cannot run) was
    raised once and then reported as `no_key` for the next minute."""
    clock = VirtualClock(datetime(2026, 11, 15, 12, tzinfo=UTC))
    built: list[int] = []

    def build() -> Any:
        built.append(1)
        raise PaError(ErrorCategory.INVALID_INPUT, "this Claude model cannot run here")

    late = LateHostedModel(build, clock, "claude-opus-5-5")
    for _ in range(3):
        with pytest.raises(PaError) as caught:
            late.current_wait()
        assert caught.value.category is ErrorCategory.INVALID_INPUT
        assert not isinstance(caught.value, HostedWait)
    assert built == [1]  # the fault is the configuration: asked once, remembered


def test_a_late_model_with_no_key_can_be_printed_and_compared() -> None:
    clock = VirtualClock(datetime(2026, 11, 15, 12, tzinfo=UTC))

    def build() -> Any:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "no key")

    late = LateHostedModel(build, clock, "claude-haiku-5-5")
    assert "claude-haiku-5-5" in repr(late)
    assert late == late and late != LateHostedModel(build, clock, "claude-haiku-5-5")
    assert late in {late}


def test_a_late_model_is_guarded_only_while_empty_or_holding_the_admitted_class(
    tmp_path: Path,
) -> None:
    """The wrapper was guarded whatever it held. It may only vouch for the real hosted class."""
    from pydantic_ai.models.anthropic import AnthropicModel
    from pydantic_ai.providers.anthropic import AnthropicProvider

    from pa.agents.llm import is_guarded_model

    clock = VirtualClock(datetime(2026, 11, 15, 12, tzinfo=UTC))
    real = make(tmp_path, Api(), clock=clock)

    def no_key() -> Any:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "no key")

    empty = LateHostedModel(no_key, clock, MODEL)
    assert empty.current_wait() is not None and is_guarded_model(empty)

    holding_real = LateHostedModel(lambda: real, clock, MODEL)
    assert holding_real.current_wait() is None and is_guarded_model(holding_real)

    plain = AnthropicModel(MODEL, provider=AnthropicProvider(anthropic_client=real.client))
    holding_plain = LateHostedModel(lambda: plain, clock, MODEL)
    holding_plain.current_wait()
    assert holding_plain.inner is plain and not is_guarded_model(holding_plain)


def test_the_sentences_for_a_key_and_a_budget_say_that_a_restart_is_needed() -> None:
    """A key replaced after a refusal, or a raised budget, is read when `john run` starts."""
    for language in ("en", "pt"):
        assert "`john run`" in FALLBACK[language]["hosted_key"]
        assert "`john run`" in FALLBACK[language]["hosted_budget"]
