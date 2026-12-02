"""D1.7e items 1, 2, 4 and 11 through the real supervisor: a hosted refusal is a wait.

The model is the real `HostedAnthropicModel` (or `LateHostedModel` for a missing key) on
`httpx2.MockTransport`, built on the supervisor's virtual clock; nothing reaches a network. The
rig is the triage rig of `test_runtime_robustness` (four waiting windows, no linker). Each reason
is put in force before the supervisor starts, by the one call that learns it where the provider
has to say so (a 401, a 402, a 429) and by the file or the clock otherwise.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic_ai import models
from pydantic_ai.models import Model

from pa.agents import hosted_llm
from pa.agents.hosted_usage import USAGE_FILE
from pa.agents.hosted_wait import HostedWait, LateHostedModel, WaitReason
from pa.connectors.fake_provider import FakeItem, FakePage
from pa.core.models import EventKind
from pa.core.results import ErrorCategory, PaError
from pa.ops.runtime import Supervisor, TriageDeps
from tests.integration.test_run_supervisor import (
    NullLinker,
    VirtualTime,
    adopt,
    make_rig,
    provider,
    running,
    seed,
)
from tests.integration.test_runtime_robustness import ANSWER, job_states
from tests.unit.test_hosted_llm import KEY, Api, ask, err, make, ok, settings_for

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def _allow_model_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)


def hosted_rig(
    tmp_path: Path, build: Callable[[VirtualTime], Model], *, items: int = 4
) -> tuple[Any, VirtualTime, Model]:
    db = tmp_path / "pa.db"
    seed(db, ("conn_mail", "fake_mail"))
    vt = VirtualTime()
    batch = tuple(
        FakeItem(f"m{n}", f"Vens cá no Natal? {n}", kind=EventKind.MESSAGE) for n in range(items)
    )
    mail, _ = provider(vt, {None: FakePage(batch, final_token="t")})
    model = build(vt)
    rig = make_rig(
        tmp_path,
        {"conn_mail": mail},
        db=db,
        triage=lambda store: TriageDeps(model, NullLinker(), frozenset({"owner_handle"})),
    )
    adopt(rig, vt)
    return rig, vt, model


def usage_state(tmp_path: Path, spend_nano: int, month: str = "2026-10") -> None:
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


@dataclass
class Case:
    reason: WaitReason
    build: Callable[[Path, Api, VirtualTime, list[str | None]], Any]
    end: Callable[[Path, VirtualTime, list[str | None]], Any]
    learned_by_a_call: bool = False


async def learn(model: Any) -> Any:
    for _ in range(2):  # a repeated 400 needs two calls: the first one fails as a bad request
        try:
            await ask(model)
        except HostedWait:
            return
        except PaError:
            continue


def build_monthly(tmp: Path, api: Api, vt: VirtualTime, keys: list[str | None]) -> Model:
    model = make(tmp, api, clock=vt.clock, claude_monthly_budget_usd_cents=5)
    usage_state(tmp, 49_999_999)
    return model


async def end_monthly(tmp: Path, vt: VirtualTime, keys: list[str | None]) -> None:
    # The rig starts on 26 October 09:00 UTC. Jump to half an hour before 1 November and let the
    # supervisor's own clock cross it: a jump while a job runs would lapse its lease.
    await vt.fast_forward(timedelta(days=5, hours=14, minutes=30))


def build_daily(tmp: Path, api: Api, vt: VirtualTime, keys: list[str | None]) -> Model:
    return make(tmp, api, clock=vt.clock, claude_calls_per_day=6)


def build_pause(tmp: Path, api: Api, vt: VirtualTime, keys: list[str | None]) -> Model:
    return make(tmp, api, clock=vt.clock)


def build_late(tmp: Path, api: Api, vt: VirtualTime, keys: list[str | None]) -> Model:
    def build() -> Any:
        return hosted_llm.build_hosted_model(
            settings_for(tmp),
            key_source=lambda: keys[0],
            transport=api.transport,
            clock=vt.clock,
        )

    return LateHostedModel(build, vt.clock, "claude-haiku-5-5")


def build_damaged(tmp: Path, api: Api, vt: VirtualTime, keys: list[str | None]) -> Model:
    (tmp / USAGE_FILE).write_text("{broken", encoding="utf-8")
    return make(tmp, api, clock=vt.clock)


async def noop(tmp: Path, vt: VirtualTime, keys: list[str | None]) -> None:
    return None


async def end_pause(tmp: Path, vt: VirtualTime, keys: list[str | None]) -> None:
    return None  # time alone: the supervisor's own clock passes `until`


async def store_key(tmp: Path, vt: VirtualTime, keys: list[str | None]) -> None:
    keys[0] = KEY


async def delete_file(tmp: Path, vt: VirtualTime, keys: list[str | None]) -> None:
    (tmp / USAGE_FILE).unlink()


CASES: dict[WaitReason, Case] = {
    WaitReason.MONTHLY_BUDGET: Case(WaitReason.MONTHLY_BUDGET, build_monthly, end_monthly),
    WaitReason.DAILY_CAP: Case(WaitReason.DAILY_CAP, build_daily, end_pause, True),
    WaitReason.RATE_PAUSE: Case(WaitReason.RATE_PAUSE, build_pause, end_pause, True),
    WaitReason.NO_KEY: Case(WaitReason.NO_KEY, build_late, store_key),
    WaitReason.KEY_REJECTED: Case(WaitReason.KEY_REJECTED, build_pause, noop, True),
    WaitReason.NO_CREDIT: Case(WaitReason.NO_CREDIT, build_pause, end_pause, True),
    WaitReason.USAGE_FILE: Case(WaitReason.USAGE_FILE, build_damaged, delete_file),
    WaitReason.MODEL_NOT_FOUND: Case(WaitReason.MODEL_NOT_FOUND, build_pause, end_pause, True),
    WaitReason.REFUSING: Case(WaitReason.REFUSING, build_pause, end_pause, True),
}
# `unreachable` is not in the table: it ends by itself after a minute and the next call
# knocks again, so "asked the provider nothing" does not hold for it. It has its own test.
REPLIES: dict[WaitReason, Any] = {
    WaitReason.RATE_PAUSE: [
        err(429, "rate_limit_error", headers={"retry-after": "3600"}),
        ok(ANSWER),
    ],
    WaitReason.KEY_REJECTED: [err(401, "authentication_error"), ok(ANSWER)],
    WaitReason.NO_CREDIT: [err(402, "billing_error"), ok(ANSWER)],
    WaitReason.MODEL_NOT_FOUND: [err(404, "not_found_error"), ok(ANSWER)],
    WaitReason.REFUSING: [err(400, "invalid_request_error")] * 2 + [ok(ANSWER)],
}


async def put_in_force(case: Case, model: Any) -> None:
    """The one call that teaches the model the reason, where only the provider can."""
    if case.reason is WaitReason.DAILY_CAP:
        for _ in range(6):
            await ask(model)
    elif case.reason in REPLIES:
        await learn(model)


def api_for(reason: WaitReason) -> Api:
    return Api(*REPLIES.get(reason, [ok(ANSWER)]))


async def test_every_reason_leases_nothing_spends_no_attempt_and_names_itself(
    tmp_path: Path,
) -> None:
    """Item 1, triage: with each of the reasons that stand in force, no window is leased, no
    attempt is spent, no request is made, and the health line names the reason code."""
    assert set(WaitReason) - set(CASES) == {WaitReason.UNREACHABLE}
    for reason, case in CASES.items():
        folder = tmp_path / reason.value
        folder.mkdir()
        api = api_for(reason)
        keys: list[str | None] = [None]
        rig, vt, model = hosted_rig(
            folder, lambda vt, c=case, f=folder, a=api, k=keys: c.build(f, a, vt, k)
        )
        await put_in_force(case, model)
        learned = len(api.requests)
        async with running(rig.supervisor()) as sup:
            await vt.run_for(timedelta(minutes=5))
            jobs = [j for j in sup.store.jobs.list_jobs(sup.ctx) if j.kind.value == "triage_window"]
            line = next(x for x in sup.health.status_lines() if x.startswith("triage:"))
            states = job_states(sup)
        assert states == ["pending"] * 4, reason
        assert all(j.lease_owner is None and j.attempt == 0 for j in jobs), reason
        assert len(api.requests) == learned, reason  # the drain asked the provider nothing
        assert line == f"triage: waiting for the Claude API: {reason.value}", line


@pytest.mark.parametrize(
    "reason",
    [
        WaitReason.MONTHLY_BUDGET,
        WaitReason.DAILY_CAP,
        WaitReason.RATE_PAUSE,
        WaitReason.NO_KEY,
        WaitReason.NO_CREDIT,
        WaitReason.USAGE_FILE,
        WaitReason.MODEL_NOT_FOUND,
    ],
)
async def test_when_the_reason_ends_the_waiting_windows_are_read_and_the_line_clears(
    tmp_path: Path, reason: WaitReason
) -> None:
    """Item 2: the month turns, the clock passes `until`, the key is stored, the file is deleted:
    the next pass reads every waiting window once, and the health line clears."""
    case = CASES[reason]
    api = api_for(reason)
    keys: list[str | None] = [None]
    rig, vt, model = hosted_rig(tmp_path, lambda vt: case.build(tmp_path, api, vt, keys))
    await put_in_force(case, model)
    before = len(api.requests)
    async with running(rig.supervisor()) as sup:
        await vt.run_for(timedelta(minutes=3))
        assert job_states(sup) == ["pending"] * 4 and len(api.requests) == before
        await case.end(tmp_path, vt, keys)
        if reason is WaitReason.DAILY_CAP:
            await vt.fast_forward(timedelta(hours=23))  # the six calls that filled the day leave it
        await vt.run_for(timedelta(hours=1, minutes=30))
        assert job_states(sup) == ["succeeded"] * 4
        assert not any(x.startswith("triage:") for x in sup.health.status_lines()), (
            sup.health.status_lines()
        )
    assert len(api.requests) == before + 4  # each window read once


async def test_a_refused_key_waits_until_the_model_is_rebuilt(tmp_path: Path) -> None:
    """Items 2 and 4: a 401 holds every later call for as long as this model lives; a model
    built again (after a restart with a new key) reads the windows."""
    api = Api(err(401, "authentication_error"), ok(ANSWER))
    rig, vt, model = hosted_rig(tmp_path, lambda vt: make(tmp_path, api, clock=vt.clock))
    await learn(model)
    async with running(rig.supervisor()) as sup:
        await vt.run_for(timedelta(hours=3))
        assert job_states(sup) == ["pending"] * 4 and len(api.requests) == 1
    fresh = make(tmp_path, api, clock=vt.clock)
    again = Supervisor(
        rig.settings,
        _with_model(rig, fresh),
        owner=sup.ctx.owner_id,
        db_path=rig.db,
    )
    async with running(again) as sup2:
        await vt.run_for(timedelta(minutes=40))
        assert job_states(sup2) == ["succeeded"] * 4


def _with_model(rig: Any, model: Model) -> Any:
    rig.parts.triage = lambda store: TriageDeps(model, NullLinker(), frozenset({"owner_handle"}))
    return rig.parts


# --- item 11: any other failure is a failing model ----------------------------------------


@pytest.mark.parametrize(
    "reply",
    [
        err(500, "api_error"),
        err(529, "overloaded_error"),
        # Second review: a provider that refuses the request itself may refuse every one. As
        # a failure of the window alone it ended a whole backlog in seconds.
        err(400, "invalid_request_error"),
    ],
    ids=["500", "529", "400"],
)
async def test_a_hosted_error_status_spends_the_window_and_stops_the_drain(
    tmp_path: Path, reply: Any
) -> None:
    api = Api(reply)
    rig, vt, _ = hosted_rig(tmp_path, lambda vt: make(tmp_path, api, clock=vt.clock))
    async with running(rig.supervisor()) as sup:
        await vt.run_for(timedelta(minutes=2))
        states = job_states(sup)
        lines = sup.health.status_lines()
    failed = states.count("failed")
    assert 1 <= failed <= 2 and states.count("pending") == 4 - failed, states
    assert any(x.startswith("triage: failing (model unavailable") for x in lines), lines
    assert not any("waiting for the Claude API" in x for x in lines)
    assert len(api.requests) <= 2  # the drain stopped after the first spent window


class Network:
    """The provider behind a connection that is down until `up` is set."""

    def __init__(self) -> None:
        self.up = False

    def __call__(self) -> Any:
        if not self.up:
            raise httpx2.ConnectError("refused")
        return ok(ANSWER)


async def test_a_night_without_a_connection_fails_no_window_and_they_are_read_when_it_returns(
    tmp_path: Path,
) -> None:
    """Second review: a connection that could not be opened was the model library's connection
    error, which a triage job counts as a try. Twelve knocks failed a window, so a laptop that
    was offline overnight lost its backlog. It is a wait now: the provider is asked again once
    a minute, no try is counted, and the health line says why."""
    network = Network()
    api = Api(network)
    rig, vt, _ = hosted_rig(tmp_path, lambda vt: make(tmp_path, api, clock=vt.clock))
    async with running(rig.supervisor()) as sup:
        await vt.run_for(timedelta(hours=6))
        jobs = [j for j in sup.store.jobs.list_jobs(sup.ctx) if j.kind.value == "triage_window"]
        assert job_states(sup) == ["pending"] * 4
        assert all(j.attempt == 0 and j.lease_owner is None for j in jobs)
        knocks = len(api.requests)
        assert 12 < knocks <= 6 * 60 + 5  # far more than twelve, and never faster than a minute
        lines = sup.health.status_lines()
        assert any("unreachable" in x or "model unavailable" in x for x in lines), lines
        network.up = True
        await vt.run_for(timedelta(minutes=10))
        assert job_states(sup) == ["succeeded"] * 4
    assert len(api.requests) == knocks + 4  # each window read once


# --- the digest pass --------------------------------------------------------------------------


async def test_a_hosted_wait_holds_the_digest_pass_and_it_resumes_when_the_wait_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Items 1 and 2, digest: while the model is not taking calls the pass looks at no window and
    makes no call (the spy is never reached), the line names the reason, and when the reason ends
    the pass runs again and the line goes."""
    import pa.ops.runtime as runtime_module
    from pa.ops.runtime import RetentionDeps

    reached: list[int] = []
    real = runtime_module.digest_next_window

    async def spy(*args: Any, **kwargs: Any) -> Any:
        reached.append(1)
        return await real(*args, **kwargs)

    monkeypatch.setattr(runtime_module, "digest_next_window", spy)
    from pydantic_ai.models.test import TestModel

    waiting: list[HostedWait | None] = [HostedWait(WaitReason.RATE_PAUSE)]
    model = TestModel()
    model.current_wait = lambda: waiting[0]  # type: ignore[attr-defined]  # the wait accessor
    rig, vt, _ = hosted_rig(tmp_path, lambda vt: model)
    rig.parts.retention = lambda store: RetentionDeps(
        rules={}, digest_providers=frozenset({"fake_mail"})
    )
    async with running(rig.supervisor()) as sup:
        await vt.run_for(timedelta(minutes=10))
        assert reached == []
        assert "digest: waiting for the Claude API: rate_pause" in sup.health.status_lines()
        waiting[0] = None
        await vt.run_for(timedelta(minutes=10))
        assert reached  # the pass looks again
        assert not any(x.startswith("digest:") for x in sup.health.status_lines())


# --- review round ---------------------------------------------------------------------------------


async def test_a_cap_reached_part_way_through_a_backlog_spends_no_attempt(tmp_path: Path) -> None:
    """The supervisor asked whether the model takes calls once a pass, not before each window.
    With a cap of two and four windows, the third was leased, refused and deferred with an
    attempt spent; twelve of those fail a window."""
    api = Api(ok(ANSWER))
    rig, vt, _ = hosted_rig(
        tmp_path, lambda vt: make(tmp_path, api, clock=vt.clock, claude_calls_per_day=2)
    )
    async with running(rig.supervisor()) as sup:
        await vt.run_for(timedelta(minutes=5))
        jobs = [j for j in sup.store.jobs.list_jobs(sup.ctx) if j.kind.value == "triage_window"]
        line = next(x for x in sup.health.status_lines() if x.startswith("triage:"))
        assert job_states(sup) == ["pending", "pending", "succeeded", "succeeded"]
        waiting = [j for j in jobs if j.state.value == "pending"]
        assert all(j.attempt == 0 and j.lease_owner is None for j in waiting)
        assert len(api.requests) == 2
        assert line == "triage: waiting for the Claude API: daily_cap", line
        await vt.fast_forward(timedelta(hours=23, minutes=50))
        await vt.run_for(timedelta(minutes=30))
        assert job_states(sup) == ["succeeded"] * 4
    assert len(api.requests) == 4  # every window read exactly once


async def test_a_model_that_can_never_be_built_holds_the_work_and_says_why(tmp_path: Path) -> None:
    """A late build fault escaped the pass. It must hold the work (nothing leased), keep the
    supervisor running and name itself in the status."""

    def build_broken(vt: VirtualTime) -> Model:
        def build() -> Any:
            raise PaError(ErrorCategory.INVALID_INPUT, "this Claude model cannot run here")

        return LateHostedModel(build, vt.clock, "claude-opus-5-5")

    rig, vt, _ = hosted_rig(tmp_path, build_broken)
    async with running(rig.supervisor()) as sup:
        await vt.run_for(timedelta(minutes=5))
        jobs = [j for j in sup.store.jobs.list_jobs(sup.ctx) if j.kind.value == "triage_window"]
        line = next(x for x in sup.health.status_lines() if x.startswith("triage:"))
        assert job_states(sup) == ["pending"] * 4
        assert all(j.attempt == 0 and j.lease_owner is None for j in jobs)
        assert "invalid_input" in line and "no_key" not in line, line
