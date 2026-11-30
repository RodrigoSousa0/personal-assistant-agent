"""Upkeep pass (D7.6e): signals, reviews and the curator, in that order, with no model call.
Must never import pa.channel, and never reads the channel or the undo book of the deps."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pa.action_workflows.curator import curate, prune_traces
from pa.action_workflows.report import PassReport
from pa.action_workflows.review import review_pass
from pa.action_workflows.signals import derive_signals

if TYPE_CHECKING:
    from pa.action_workflows.idle import IdleDeps

_LOG = logging.getLogger(__name__)


async def upkeep_pass(deps: IdleDeps) -> PassReport:
    def work() -> int:
        return derive_signals(deps) + review_pass(deps) + curate(deps) + prune_traces(deps)

    try:
        return PassReport(count=await deps.blocking(work))
    except Exception as exc:  # upkeep is best effort: a fault must not stop the supervisor
        _LOG.warning("action workflow upkeep failed (%s)", type(exc).__name__)
        return PassReport()
