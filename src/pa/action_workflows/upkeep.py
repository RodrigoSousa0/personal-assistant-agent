"""Upkeep pass (D7.6e fills it): signals, reviews, the curator and the pin. Today a no-op.
Must never import pa.channel."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pa.action_workflows.report import PassReport

if TYPE_CHECKING:
    from pa.action_workflows.idle import IdleDeps


async def upkeep_pass(deps: IdleDeps) -> PassReport:
    return PassReport()
