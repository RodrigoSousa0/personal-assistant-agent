"""Check pass (D7.6c fills it): dry-run each draft against its source run, then reject it or
switch a reads workflow on. Today a no-op. Must never import pa.channel."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pa.action_workflows.report import PassReport

if TYPE_CHECKING:
    from pa.action_workflows.idle import IdleDeps


async def check_pass(deps: IdleDeps) -> PassReport:
    return PassReport()
