"""D5.6f acceptance 1 (the off-loop part): the ladder does its embedder and database work off the
event loop.

`WorkflowLadder.serve` is `async` for the browser. Its nominee search (under the hybrid profile a
loopback embedding request), its cache reads and writes and its ladder record are blocking; a
slow Ollama or a busy WAL must not stall the loop that the owner channel shares. The tests record
the thread each of those calls runs on. Synthetic data, a fake embedder, virtual time.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest

from pa.browser.driver import FixtureBrowser, SiteResponder
from pa.browser.fixtures.sites import SITE_A_HOST
from pa.core.results import PaError
from pa.workflows.discovery import DiscoveryRunner
from pa.workflows.interpreter import WorkflowInterpreter
from pa.workflows.ladder import WorkflowLadder
from pa.workflows.model import LadderOutcomeKind
from pa.workflows.trace import DiscoveryTarget
from tests.integration.test_observation_cache import Rig
from tests.integration.workflow_support import SEARCH, ctx, make_env

pytestmark = pytest.mark.anyio


def spy(owner: object, name: str, seen: dict[str, set[int]]) -> None:
    original = getattr(owner, name)

    def wrapper(*args: Any, **kwargs: Any) -> Any:
        seen.setdefault(name, set()).add(threading.get_ident())
        return original(*args, **kwargs)

    setattr(owner, name, wrapper)


async def test_the_nominee_search_the_cache_and_the_record_run_off_the_event_loop(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path, dense=True)
    seen: dict[str, set[int]] = {}
    spy(rig.embedder, "embed_query", seen)
    spy(rig.cache, "lookup", seen)
    spy(rig.cache, "store", seen)
    spy(rig.env.workflows, "record_ladder", seen)
    loop_thread = threading.get_ident()

    first = await rig.serve()  # a cold request: nominee search, replay, remember, record
    second = await rig.serve()  # the same typed request: the cache answers
    assert first.kind is LadderOutcomeKind.SERVED and not first.cached
    assert second.cached and rig.interpreter.runs == 1

    assert set(seen) == {"embed_query", "lookup", "store", "record_ladder"}
    for name, threads in seen.items():
        assert loop_thread not in threads, f"{name} ran on the event loop's thread"


async def test_the_interpreters_store_reads_run_off_the_event_loop(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    seen: dict[str, set[int]] = {}
    spy(env.workflows, "load_runnable", seen)
    interpreter = WorkflowInterpreter(env.workflows, env.clock)
    with pytest.raises(PaError):  # nothing is approved: the load fails before any browser use
        await interpreter.run(
            ctx(),
            "no_such_workflow",
            SEARCH,
            browser=cast(FixtureBrowser, object()),
            site=cast(SiteResponder, object()),
        )
    assert seen["load_runnable"] and threading.get_ident() not in seen["load_runnable"]


async def test_the_spy_does_see_the_event_loop_thread_when_the_work_runs_inline(
    tmp_path: Path,
) -> None:
    """The control for the first test: an inline runner puts the same calls on the loop thread,
    so that assertion is about the runner and not about an unobserved call."""

    async def inline[T](fn: Callable[[], T]) -> T:
        return fn()  # no thread hop

    rig = Rig(tmp_path, dense=True)
    seen: dict[str, set[int]] = {}
    spy(rig.embedder, "embed_query", seen)
    ladder = WorkflowLadder(
        rig.env.workflows,
        rig.memory,
        cast(WorkflowInterpreter, rig.interpreter),
        DiscoveryRunner(rig.env.workflows, rig.env.clock),
        rig.env.clock,
        targets={"site_a": DiscoveryTarget(site_key="site_a", host=SITE_A_HOST)},
        observations=rig.cache,
        blocking=inline,
    )
    await rig.serve(ladder=ladder)
    assert threading.get_ident() in seen["embed_query"]
