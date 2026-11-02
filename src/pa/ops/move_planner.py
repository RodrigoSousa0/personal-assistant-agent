"""`john run` proposes the calendar moves its schedule repair computed (AD-30 12.2, D4.17d).

`calendar_move_planner` (`pa.agents.handoff`) is the one production effect planner: it reads the
code-computed `ScheduleRepairResult` of a stored preparation and proposes the move, which waits for
the owner (one tap, or the exact `/approve` line). It needs the calendar connection to aim the
move at, and `john run` starts before the owner has connected a calendar, so this wrapper looks
the connection up each time a preparation is finished: no active calendar connection, no
proposal. The connection comes from the store (the owner's own connections), never from a model
or a message, and the planner is only added in personal mode behind the setting
`PA_PROPOSE_CALENDAR_MOVES` (`pa.ops.config.Settings.propose_calendar_moves`, on by default).
"""

from __future__ import annotations

from collections.abc import Collection, Sequence

from pa.agents.ask_sources import CALENDAR_PROVIDERS
from pa.agents.handoff import EffectPlanner, PlannedEffect, calendar_move_planner
from pa.core.ids import ConnectionId
from pa.core.models import ConnectionState, Obligation, SpecialistPublication, TrustedContext
from pa.db.store import Store

__all__ = ["lazy_calendar_move_planner"]


def active_calendar_connection(
    store: Store, ctx: TrustedContext, providers: Collection[str]
) -> ConnectionId | None:
    """The owner's one active calendar connection, or None when there is none or more than one
    (a second calendar is not guessed between: no proposal, and the owner is not asked)."""
    found = [
        c.connection_id
        for c in store.connections.list_connections(ctx)
        if c.provider in providers and c.state is ConnectionState.ACTIVE
    ]
    return found[0] if len(found) == 1 else None


def _serves_calendar(
    store: Store, ctx: TrustedContext, connection: ConnectionId, calendar_id: str
) -> bool:
    """Whether the chosen connection has delivered events from this calendar. The move is aimed
    at that connection's writer, so a calendar it never served is not a place to propose a write
    (the repair's calendar comes from stored data, not from the connection)."""
    with store.db.reader() as conn:
        return (
            conn.execute(
                "SELECT 1 FROM source_events WHERE owner_id = ? AND connection_id = ?"
                " AND resource_id = ? LIMIT 1",
                (ctx.owner_id, connection, calendar_id),
            ).fetchone()
            is not None
        )


def lazy_calendar_move_planner(
    store: Store, *, providers: Collection[str] = CALENDAR_PROVIDERS
) -> EffectPlanner:
    """A planner that resolves the calendar connection when it runs."""

    def plan(
        ctx: TrustedContext, obligation: Obligation, publication: SpecialistPublication
    ) -> Sequence[PlannedEffect]:
        connection = active_calendar_connection(store, ctx, providers)
        if connection is None:
            return ()
        repair = publication.result.repair
        if repair is not None and not _serves_calendar(store, ctx, connection, repair.calendar_id):
            return ()
        return calendar_move_planner(connection)(ctx, obligation, publication)

    return plan
