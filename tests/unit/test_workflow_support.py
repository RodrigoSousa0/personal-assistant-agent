"""The publish helper explains a failed first run instead of raising a bare StopIteration.

On 28 Oct a hosted Windows runner stopped the first run of `publish` at its first `goto`, so
fewer step outcomes than steps came back and `_pinned` raised "coroutine raised StopIteration"
with nothing about why. These tests need no browser: they feed `pin_from` the result such a run
produced.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.integration.workflow_support import (
    T0,
    describe_run,
    make_env,
    pin_from,
    workflow_a,
)

from pa.core.results import ErrorCategory, Failure
from pa.workflows.model import StepOutcome, WorkflowRunResult, WorkflowStop


def first_goto_failed() -> WorkflowRunResult:
    """What the replay returns when the cold browser's first `goto` timed out."""
    return WorkflowRunResult.model_validate(
        {
            "run_id": "wfrun_x",
            "workflow_id": "flights_a",
            "version": 1,
            "stop": WorkflowStop.FAILED,
            "failure": Failure(
                category=ErrorCategory.SOURCE_UNAVAILABLE, message="the page did not load (timeout)"
            ),
            "steps": (
                StepOutcome(
                    index=0,
                    op="goto",
                    ok=False,
                    category=ErrorCategory.SOURCE_UNAVAILABLE,
                    elapsed_ms=10040,
                ),
            ),
            "navigations": 0,
            "started_at": T0,
            "finished_at": T0,
            "elapsed_ms": 13459,
        }
    )


def test_a_first_run_that_stopped_at_its_first_goto_is_reported_with_its_failure(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    with pytest.raises(AssertionError) as raised:
        pin_from(env, workflow_a(), (), first_goto_failed())
    text = str(raised.value)
    assert "observed 1 of 2 planned" in text
    assert "stop=failed" in text
    assert "source_unavailable: the page did not load (timeout)" in text
    assert "0:goto:source_unavailable@10040ms" in text
    assert "elapsed_ms=13459" in text and "navigations=0" in text


def test_a_run_that_completed_but_skipped_steps_is_still_refused_not_pinned(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    short = first_goto_failed().model_copy(update={"stop": WorkflowStop.COMPLETED, "failure": None})
    with pytest.raises(AssertionError, match="observed 1 of 2 planned"):
        pin_from(env, workflow_a(), (), short)


def test_the_description_names_the_browser_boundary_events_that_were_seen(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.browser._event("popup_blocked")  # a stray tab is one way a cold start loses its page
    assert "boundary_events=('popup_blocked',)" in describe_run(first_goto_failed(), env.browser)
