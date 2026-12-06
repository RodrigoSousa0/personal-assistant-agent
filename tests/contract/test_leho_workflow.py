"""The bundled course-deadline workflow (AD-42) replayed on the synthetic Canvas-like page.

A real headless Edge reads intercepted `.fixture.invalid` pages; nothing reaches a network and no
model is involved. The deadline list includes the night Brussels leaves summer time (25 Oct 2026).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from tests.integration.workflow_support import EDGE_AVAILABLE, SEARCH, ctx, make_env

from pa.browser.fixtures import sites
from pa.core.results import ErrorCategory, PaError
from pa.workflows.bundled import COURSE_DEADLINES, bundled_leho_workflow, seed_and_approve
from pa.workflows.model import SiteStop, WorkflowRunResult, WorkflowStop, validate_workflow

BRUSSELS = ZoneInfo("Europe/Brussels")
needs_edge = pytest.mark.skipif(not EDGE_AVAILABLE, reason="installed Edge unavailable")


def test_the_owner_host_is_allowed_only_for_a_read_only_deadline_workflow() -> None:
    live = bundled_leho_workflow("course_deadlines_x1", "leho.example.be", ("cdn.example.be",))
    assert validate_workflow(live).task_family == COURSE_DEADLINES
    assert live.outbound_fields == () and live.output_record == "LehoItem"
    with pytest.raises(PaError) as caught:
        validate_workflow(bundled_leho_workflow("course_deadlines_x2", "10.0.0.7"))
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


async def replay(tmp_path: Path, site: sites.FixtureSite) -> WorkflowRunResult:
    env = make_env(tmp_path)
    workflow = bundled_leho_workflow("course_deadlines_fx", sites.LEHO_HOST)
    seed_and_approve(env.workflows, ctx(), workflow)
    async with env.browser:
        return await env.interpreter.run(
            ctx(), workflow.workflow_id, SEARCH, browser=env.browser, site=site
        )


@pytest.mark.anyio
@needs_edge
async def test_the_to_do_list_becomes_typed_deadlines_across_the_dst_night(
    tmp_path: Path,
) -> None:
    result = await replay(tmp_path, sites.leho_site())
    assert result.stop is WorkflowStop.COMPLETED, result.failure
    assert result.model_calls == 0 and result.records == ()
    by_id = {item.item_id: item for item in result.items}
    assert set(by_id) == {"assignment_101", "assignment_102", "assignment_103"}
    report = by_id["assignment_101"]
    assert report.title == "Synthetic lab report" and report.course == "Synthetic Course A"
    assert report.due.start == datetime(2026, 10, 25, 22, 59, tzinfo=UTC)
    assert report.due.zone == "Europe/Brussels" and report.due.uncertain is False
    start = report.due.start
    assert start is not None and start.astimezone(BRUSSELS).date().isoformat() == "2026-10-25"
    # 02:30 after the clocks went back is +01:00: 01:30 UTC, still the 25th in Brussels.
    quiz = by_id["assignment_102"].due.start
    assert quiz is not None and quiz == datetime(2026, 10, 25, 1, 30, tzinfo=UTC)
    assert quiz.astimezone(BRUSSELS).strftime("%d %H:%M %z") == "25 02:30 +0100"


@pytest.mark.anyio
@needs_edge
async def test_the_login_page_is_signed_out_with_no_deadlines(tmp_path: Path) -> None:
    result = await replay(tmp_path, sites.leho_signed_out())
    assert result.stop is WorkflowStop.FAILED and result.items == ()
    assert result.stop_reason is SiteStop.SIGNED_OUT


@pytest.mark.anyio
@needs_edge
async def test_a_page_without_the_to_do_list_is_layout_changed(tmp_path: Path) -> None:
    moved = sites.leho_site(replacements=(('<h2 class="todo-list-header">To Do</h2>', ""),))
    result = await replay(tmp_path, moved)
    assert result.stop is WorkflowStop.FAILED and result.items == ()
    assert result.stop_reason is SiteStop.LAYOUT_CHANGED


@pytest.mark.anyio
@needs_edge
async def test_a_deadline_without_a_machine_date_is_dropped_not_guessed(tmp_path: Path) -> None:
    vague = sites.leho_site(
        replacements=(('datetime="2026-11-03T12:00:00+01:00"', 'data-x="friday"'),)
    )
    result = await replay(tmp_path, vague)
    assert result.stop is WorkflowStop.COMPLETED
    assert {i.item_id for i in result.items} == {"assignment_101", "assignment_102"}
    assert result.records_dropped == 1 and result.dropped_fields == ("due",)


@pytest.mark.parametrize(
    "host",
    ["0x7f.0x1", "127.1", "1.2.3.4", "router.local", "printer.lan", "db.internal", "a.localhost"],
)
def test_a_read_only_deadline_workflow_refuses_numeric_and_local_hosts(host: str) -> None:
    """SEC-250 F4: an owner-typed host that is an IP form or resolves on the local network."""
    with pytest.raises(PaError) as caught:
        validate_workflow(bundled_leho_workflow("course_deadlines_h1", host))
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
