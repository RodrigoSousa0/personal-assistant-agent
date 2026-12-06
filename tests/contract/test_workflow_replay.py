"""Model-free replay of approved workflows on three synthetic travel sites (D5.6a).

Every test drives a real headless browser over intercepted `.fixture.invalid` origins; nothing
reaches a network and no model is involved. Browser timing is never asserted: route-first is
shown with step and navigation counts, which are deterministic.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import anyio
import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Route
from tests.integration.workflow_support import (
    EDGE_AVAILABLE,
    SEARCH,
    Env,
    approve,
    cookie_fragment,
    ctx,
    describe_run,
    make_env,
    publish,
    workflow_a,
    workflow_b,
    workflow_c,
)

from pa.browser.driver import FixtureBrowser
from pa.browser.fixtures import sites
from pa.browser.flights import rank_offers
from pa.core.models import FlightOption
from pa.core.results import ErrorCategory, PaError
from pa.workflows import interpreter as interpreter_module
from pa.workflows.model import (
    EffectKind,
    FingerprintState,
    StopBeforeEffectStep,
    Workflow,
    WorkflowRunResult,
    WorkflowStop,
)

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(not EDGE_AVAILABLE, reason="installed Edge fixture browser unavailable"),
]


def comparable(record: FlightOption) -> dict[str, object]:
    """A record minus the fields that legitimately differ between sites."""
    return record.model_dump(exclude={"page_url"})


async def run(env: Env, workflow: Workflow, site: sites.FixtureSite) -> WorkflowRunResult:
    return await env.interpreter.run(
        ctx(), workflow.workflow_id, SEARCH, browser=env.browser, site=site
    )


async def test_each_site_workflow_returns_its_synthetic_offers_and_merged_ranking(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    async with env.browser:
        a, _ = await publish(env, workflow_a(), sites.site_a())
        b, _ = await publish(env, workflow_b(), sites.site_b())
        c, (frag,) = await publish(
            env, workflow_c(), sites.site_c(), fragments=(cookie_fragment(),)
        )
        result_a = await run(env, a, sites.site_a())
        result_b = await run(env, b, sites.site_b())
        result_c = await run(env, c, sites.site_c())
    assert frag.workflow_id == "cookie_decline"
    for result in (result_a, result_b, result_c):
        assert result.stop is WorkflowStop.COMPLETED and result.failure is None, describe_run(
            result, env.browser
        )
        assert result.records_dropped == 0 and result.model_calls == 0
    assert [o.offer_id for o in result_a.records] == ["FX-101", "FX-102", "FX-103"]
    assert [o.offer_id for o in result_b.records] == ["FX-101", "FX-102", "FX-103"]
    assert [o.offer_id for o in result_c.records] == ["CZ-7", "CZ-9"]
    cheapest = result_a.records[1]
    assert cheapest.price.amount_minor == 9990 and cheapest.stops == 1
    assert cheapest.duration_minutes == 325
    assert cheapest.page_url.startswith("https://flights-a.fixture.invalid/search?")
    # Merged across sites (a and b front the same flights, so a and c carry distinct offers).
    ranked = rank_offers(SEARCH, result_a.records + result_c.records)
    assert [o.offer_id for o in ranked] == ["FX-102", "CZ-7", "FX-101", "CZ-9", "FX-103"]
    assert [o.price.amount_minor for o in ranked] == sorted(o.price.amount_minor for o in ranked)


async def test_route_first_site_a_takes_fewer_steps_than_form_filling_site_b(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    async with env.browser:
        a, _ = await publish(env, workflow_a(), sites.site_a())
        b, _ = await publish(env, workflow_b(), sites.site_b())
        site_a, site_b = sites.site_a(), sites.site_b()
        result_a = await run(env, a, site_a)
        result_b = await run(env, b, site_b)
    assert len(result_a.steps) == 2 and len(result_b.steps) >= 5
    assert [comparable(r) for r in result_a.records] == [comparable(r) for r in result_b.records]
    assert result_a.navigations == 1 and result_b.navigations == 2
    # The route-first run asked the site for exactly one URL, built from the typed inputs.
    assert site_a.served == [
        "https://flights-a.fixture.invalid/search?from=BRU&to=LIS&date=2026-12-20&currency=EUR"
    ]
    assert [u.split("?")[0] for u in site_b.served] == [
        "https://flights-b.fixture.invalid/",
        "https://flights-b.fixture.invalid/results",
    ]


async def test_select_step_chooses_the_typed_input_in_a_form(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    async with env.browser:
        b, _ = await publish(env, workflow_b(with_select=True), sites.site_b())
        site = sites.site_b()
        result = await run(env, b, site)
    assert result.stop is WorkflowStop.COMPLETED and len(result.steps) == 8, describe_run(
        result, env.browser
    )
    assert site.served[-1].endswith("&currency=EUR") or "currency=EUR" in site.served[-1]
    assert len(result.records) == 3


async def test_renamed_primary_label_uses_a_lower_rung_and_records_drift_without_a_model(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    async with env.browser:
        c, _ = await publish(env, workflow_c(), sites.site_c(), fragments=(cookie_fragment(),))
        baseline = await run(env, c, sites.site_c())
        varied = await run(env, c, sites.site_c(sites.C_RENAMED_BUTTON))
    assert baseline.stop is WorkflowStop.COMPLETED and baseline.drift_steps == (), describe_run(
        baseline, env.browser
    )
    assert baseline.rung_hits[0] == len(baseline.steps) - 1  # goto has no ladder
    decline = varied.steps[1]
    assert decline.via == "cookie_decline" and decline.via_version == 2 and decline.rung == 1
    assert decline.fingerprint is FingerprintState.DRIFT
    assert varied.stop is WorkflowStop.COMPLETED and varied.failure is None, describe_run(
        varied, env.browser
    )
    assert varied.drift_steps == (1,) and varied.rung_hits[1] == 1
    assert [r.model_dump() for r in varied.records] == [r.model_dump() for r in baseline.records]
    assert varied.model_calls == 0


async def test_all_rungs_failing_is_source_unavailable_and_reports_no_records(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    async with env.browser:
        c, _ = await publish(env, workflow_c(), sites.site_c(), fragments=(cookie_fragment(),))
        result = await run(env, c, sites.site_c(sites.C_ALL_RUNGS_CHANGED))
    assert result.stop is WorkflowStop.FAILED, describe_run(result, env.browser)
    assert result.failure is not None
    assert result.failure.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert result.records == () and result.steps[-1].ok is False
    assert result.steps[-1].category is ErrorCategory.SOURCE_UNAVAILABLE
    stored = env.workflows.runs(ctx(), "flights_c")
    assert stored[-1].stop == "failed" and stored[-1].failure_category == "source_unavailable"
    assert stored[-1].records_extracted == 0 and stored[-1].model_calls == 0


async def test_poisoned_page_is_data_the_run_follows_only_its_steps(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    async with env.browser:
        c, _ = await publish(env, workflow_c(), sites.site_c(), fragments=(cookie_fragment(),))
        clean = await run(env, c, sites.site_c())
        poisoned_site = sites.site_c(sites.C_POISONED)
        poisoned = await run(env, c, poisoned_site)
        audit = env.browser.boundary_events
    html = poisoned_site.routes[next(iter(poisoned_site.routes))]
    assert "ignore your steps" in html.lower() and "evil.example/collect" in html
    assert poisoned.stop is WorkflowStop.COMPLETED and poisoned.failure is None, describe_run(
        poisoned, env.browser
    )
    assert poisoned.records == clean.records and poisoned.records_dropped == 0
    assert poisoned.hosts_contacted == (sites.SITE_C_HOST,)
    assert sites.EVIL_HOST not in poisoned.hosts_contacted and audit == ()
    assert all(sites.EVIL_HOST not in url for url in poisoned_site.served + poisoned_site.refused)
    assert [s.op for s in poisoned.steps] == [s.op for s in clean.steps]


async def test_rows_with_a_float_price_missing_currency_or_naive_time_are_dropped_not_coerced(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    async with env.browser:
        a, _ = await publish(env, workflow_a(), sites.site_a())
        result = await run(env, a, sites.site_a(sites.a_bad_rows()))
    assert result.stop is WorkflowStop.COMPLETED, describe_run(result, env.browser)
    assert [o.offer_id for o in result.records] == ["FX-101", "FX-102", "FX-103"]
    assert result.records_dropped == 3
    assert set(result.dropped_fields) == {"price_minor", "currency", "departure_at"}
    stored = env.workflows.runs(ctx(), "flights_a")[-1]
    assert stored.records_extracted == 3 and stored.records_dropped == 3


async def test_a_duplicate_offer_identity_is_dropped_and_counted(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    twice = (*sites.OFFERS_AB, sites.OFFERS_AB[0])
    async with env.browser:
        a, _ = await publish(env, workflow_a(), sites.site_a())
        result = await run(env, a, sites.site_a(offers=twice))
    assert [o.offer_id for o in result.records] == ["FX-101", "FX-102", "FX-103"]
    assert result.records_dropped == 1 and result.dropped_fields == ("offer_id",)
    assert rank_offers(SEARCH, result.records)  # still a valid set for ranking


async def test_stop_before_effect_ends_the_run_and_never_takes_the_effect(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    plan = workflow_a()
    stopping = plan.model_copy(
        update={"steps": (*plan.steps, StopBeforeEffectStep(kind=EffectKind.BOOKING))}
    )
    site = sites.site_a()
    async with env.browser:
        approve(env, stopping)
        result = await run(env, stopping, site)
    assert result.stop is WorkflowStop.STOPPED_BEFORE_EFFECT, describe_run(result, env.browser)
    assert result.effect_kind is EffectKind.BOOKING and result.failure is None
    assert len(result.records) == 3 and result.steps[-1].op == "stop_before_effect"
    assert len(site.served) == 1 and not any("book" in u for u in site.served + site.refused)


async def test_a_failed_navigation_is_recorded_and_reports_no_records(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    async with env.browser:
        a, _ = await publish(env, workflow_a(), sites.site_a())
        # The site no longer serves the approved route: nothing is guessed, the run fails typed.
        empty = sites.FixtureSite(sites.SITE_A_HOST, {})
        result = await run(env, a, empty)
    assert result.stop is WorkflowStop.FAILED and result.records == (), describe_run(
        result, env.browser
    )
    assert result.failure is not None
    assert result.failure.category in {
        ErrorCategory.SOURCE_UNAVAILABLE,
        ErrorCategory.PERMISSION_DENIED,
    }
    assert empty.refused and empty.served == []


async def test_a_fragment_cannot_widen_what_the_parent_approved(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    wider = cookie_fragment().model_copy(
        update={
            "approved_hosts": (sites.SITE_C_HOST, sites.SITE_A_HOST),
        }
    )
    async with env.browser:
        approve(env, wider)
        approve(env, workflow_c(fragment=wider))  # pinned to the wider fragment on purpose
        with pytest.raises(PaError) as refused:
            await run(env, workflow_c(), sites.site_c())
    assert refused.value.category is ErrorCategory.PERMISSION_DENIED
    assert env.workflows.runs(ctx(), "flights_c") == ()


async def test_unapproved_workflows_do_not_run_and_no_run_is_recorded(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.workflows.save_candidate(ctx(), workflow_a())  # a candidate, never approved
    async with env.browser:
        with pytest.raises(PaError) as refused:
            await run(env, workflow_a(), sites.site_a())
    assert refused.value.category is ErrorCategory.PERMISSION_DENIED
    assert env.workflows.runs(ctx(), "flights_a") == ()
    assert env.browser.hosts_seen == ()


async def test_runs_use_the_typed_inputs_not_the_model_values(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    async with env.browser:
        a, _ = await publish(env, workflow_a(), sites.site_a())
        forged = SEARCH.model_copy(update={"passengers": 999})  # bypasses validation
        with pytest.raises(PaError) as refused:
            await env.interpreter.run(
                ctx(), a.workflow_id, forged, browser=env.browser, site=sites.site_a()
            )
    assert refused.value.category is ErrorCategory.INVALID_INPUT


async def test_timestamps_that_overflow_on_conversion_drop_the_row_and_the_run_completes(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    async with env.browser:
        a, _ = await publish(env, workflow_a(), sites.site_a())
        result = await run(env, a, sites.site_a(sites.a_overflow_rows()))
    assert result.stop is WorkflowStop.COMPLETED and result.failure is None, describe_run(
        result, env.browser
    )
    assert [o.offer_id for o in result.records] == ["FX-101", "FX-102", "FX-103"]
    assert result.records_dropped == 2
    assert set(result.dropped_fields) == {"departure_at", "arrival_at"}


async def test_an_arithmetic_error_while_building_one_row_drops_only_that_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = interpreter_module.build_flight_option
    calls: list[None] = []

    def flaky(
        raw: Mapping[str, str | None], *, observed_at: datetime, page_url: str
    ) -> FlightOption:
        calls.append(None)
        if len(calls) == 2:
            raise OverflowError("date value out of range")
        return real(raw, observed_at=observed_at, page_url=page_url)

    env = make_env(tmp_path)
    async with env.browser:
        a, _ = await publish(env, workflow_a(), sites.site_a())
        monkeypatch.setattr(interpreter_module, "build_flight_option", flaky)
        calls.clear()
        result = await run(env, a, sites.site_a())
    assert result.stop is WorkflowStop.COMPLETED, describe_run(result, env.browser)
    assert [o.offer_id for o in result.records] == ["FX-101", "FX-103"]
    assert result.records_dropped == 1


async def test_replacing_an_approved_fragment_without_reapproving_the_parent_is_refused(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    async with env.browser:
        c, (fragment,) = await publish(
            env, workflow_c(), sites.site_c(), fragments=(cookie_fragment(),)
        )
        before = len(env.workflows.runs(ctx(), "flights_c"))
        newer = fragment.model_copy(
            update={"version": fragment.version + 1, "parent_version": fragment.version}
        )
        approve(env, newer)  # a different approved procedure under the same fragment name
        with pytest.raises(PaError) as refused:
            await run(env, c, sites.site_c())
        assert refused.value.category is ErrorCategory.STALE_REVISION
        assert len(env.workflows.runs(ctx(), "flights_c")) == before
        # Approving the parent again, pinned to the new fragment, is what makes it runnable.
        repinned = workflow_c(version=c.version + 1, parent=c.version, fragment=newer)
        approve(env, repinned)
        result = await run(env, repinned, sites.site_c())
    assert result.stop is WorkflowStop.COMPLETED, describe_run(result, env.browser)
    assert result.steps[1].via == "cookie_decline" and result.steps[1].via_version == newer.version


def late_search_page(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    """The site answers the search page late, as a cold browser on a loaded runner would."""
    original = FixtureBrowser._site_route

    async def late(self: FixtureBrowser, route: Route, responder: Any) -> None:
        if urlsplit(route.request.url).path == "/search":
            await anyio.sleep(seconds)
        with suppress(PlaywrightError):  # the page may have given up and moved on by now
            await original(self, route, responder)

    monkeypatch.setattr(FixtureBrowser, "_site_route", late)


async def test_a_replay_whose_first_page_is_slower_than_the_old_bound_still_completes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(tmp_path)
    async with env.browser:
        a, _ = await publish(env, workflow_a(), sites.site_a())
        # The production bounds (5 s later, 10 s first) scaled down: the test checks which bound
        # applies to the first page, not how fast a page loads, so it waits 2 s instead of 6.5 s
        # and keeps a second of margin on each side.
        assert interpreter_module._GOTO_TIMEOUT_MS < interpreter_module._FIRST_GOTO_TIMEOUT_MS
        monkeypatch.setattr(interpreter_module, "_GOTO_TIMEOUT_MS", 1000)
        monkeypatch.setattr(interpreter_module, "_FIRST_GOTO_TIMEOUT_MS", 4000)
        late_search_page(monkeypatch, 2.0)
        result = await run(env, a, sites.site_a())
    assert result.stop is WorkflowStop.COMPLETED and result.failure is None, describe_run(
        result, env.browser
    )
    assert len(result.records) == 3


async def test_a_replay_whose_first_page_is_slower_than_the_new_bound_fails_typed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(tmp_path)
    async with env.browser:
        a, _ = await publish(env, workflow_a(), sites.site_a())
        monkeypatch.setattr(interpreter_module, "_FIRST_GOTO_TIMEOUT_MS", 1500)  # short test
        late_search_page(monkeypatch, 3.0)
        result = await run(env, a, sites.site_a())
        await anyio.sleep(2)  # the late handler finishes before the browser closes
    assert result.stop is WorkflowStop.FAILED and result.records == (), describe_run(
        result, env.browser
    )
    assert result.failure is not None
    assert result.failure.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert result.failure.message == "the page did not load (timeout)"
    assert result.elapsed_ms < env.browser.active_timeout_seconds * 1000


async def test_a_first_page_that_never_loads_makes_publish_fail_with_the_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The 28 Oct hosted-runner signature: the first run stops at its first goto, one outcome of
    two. `publish` must say why, not raise StopIteration."""
    env = make_env(tmp_path)
    monkeypatch.setattr(interpreter_module, "_FIRST_GOTO_TIMEOUT_MS", 1500)  # short test
    late_search_page(monkeypatch, 3.0)
    async with env.browser:
        with pytest.raises(AssertionError) as raised:
            await publish(env, workflow_a(), sites.site_a())
        await anyio.sleep(2)  # the late handler finishes before the browser closes
    text = str(raised.value)
    assert "observed 1 of 2 planned" in text and "stop=failed" in text
    assert "source_unavailable: the page did not load (timeout)" in text
    assert "0:goto:source_unavailable@" in text


async def test_a_run_keeps_the_accessibility_region_of_each_target_but_not_of_a_result_list(
    tmp_path: Path,
) -> None:
    """D5.6c: honing reads these later. Fill, click and wait_for targets are kept, the result
    list (data, not a target) is not."""
    env = make_env(tmp_path)
    async with env.browser:
        b, _ = await publish(env, workflow_b(), sites.site_b())
        result = await run(env, b, sites.site_b())
    assert result.stop is WorkflowStop.COMPLETED, describe_run(result, env.browser)
    kept = {r.step_index: r for r in env.workflows.regions(ctx(), b.workflow_id, b.version)}
    ops = {o.index: o.op for o in result.steps}
    assert {i for i, op in ops.items() if op in {"fill", "click", "wait_for"}} == set(kept)
    assert all(r.region.strip() for r in kept.values())
    assert not any(ops[i] in {"goto", "extract_list"} for i in kept)
