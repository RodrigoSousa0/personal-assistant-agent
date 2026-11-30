"""Draft pass (D7.6b fills it): turn pending traces into drafts, at most 2 model calls per
draft and 3 drafts a day. Today a no-op. Must never import pa.channel."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pa.action_workflows.report import PassReport

if TYPE_CHECKING:
    from pa.action_workflows.idle import IdleDeps


async def draft_pass(deps: IdleDeps) -> PassReport:
    return PassReport()
