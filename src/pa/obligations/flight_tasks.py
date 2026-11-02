"""The one way a flight request becomes a task with a typed destination (D6.8).

An owner's request to find flights is an owner-authored task plus its destination slot; the
preparation step researches the task because of the slot, not because of its title. Two callers
make such a request: the chat tool of D4.15 and the chat agent's `flight_search` tool (D4.17).
Both go through `create_flight_task`, so the slot is written in one place, with one set of checks:

- the destination is an airport code of the closed place table (`pa.memory.places`), looked up in
  code by the caller from words the owner typed; a code that is not in the table is refused;
- the task and its slot are written for the same owner channel, which only the owner's own chat
  turn or CLI holds (`create_owner_authored` and `record_owner_slots` both require it);
- the slot is written again on a repeat of the same message: a first attempt that created the task
  and then failed (a crash, a busy database) is completed by the retry, never left slot-less, and a
  slot already there changes nothing.

Nothing here searches, books or proposes an effect.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from pa.core.clock import OWNER_TIMEZONE, Clock
from pa.core.ids import ConnectionId, EntityId
from pa.core.models import Obligation, TimeWindow, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.memory.places import is_airport_code
from pa.memory.travel_slots import record_owner_slots
from pa.obligations.service import ObligationService

__all__ = ["FlightTask", "create_flight_task"]


@dataclass(frozen=True, slots=True)
class FlightTask:
    """The task, and whether this call made it (False: the same message had made it before)."""

    obligation: Obligation
    created: bool


def create_flight_task(
    store: Store,
    clock: Clock,
    ctx: TrustedContext,
    *,
    owner_entity: EntityId,
    control_connection_id: ConnectionId,
    control_chat_id: str,
    message_id: str,
    destination_code: str,
    day: date,
    title: str,
    at: datetime,
    now: datetime | None = None,
    due: TimeWindow | None = None,
) -> FlightTask:
    """Make (or find) the owner's flight task for `message_id` and set its destination slot.

    `destination_code` is a three-letter code of the place table. `day` is the outbound day the
    owner gave, already resolved to one certain date by the caller; `due` is the window the caller
    resolved for it (left out, it is that local day). `at` is when the owner's message was sent.
    Blocking. Idempotent per `message_id`: a repeat returns the same task and writes the slot
    again if the first attempt did not get that far."""
    if not is_airport_code(destination_code):
        raise PaError(ErrorCategory.INVALID_INPUT, "the destination is not an airport of the table")
    moment = now if now is not None else clock.now()
    window = due or TimeWindow(
        start_day=day,
        end_day=day + timedelta(days=1),
        zone=OWNER_TIMEZONE,
        label=day.isoformat(),
        uncertain=False,
    )
    created = ObligationService(store).create_owner_authored(
        ctx,
        connection_id=control_connection_id,
        chat_id=control_chat_id,
        message_id=message_id,
        title=title,
        due=window,
        at=at,
        now=moment,
    )
    record_owner_slots(
        store, clock, ctx, owner_entity, created.obligation, destination=destination_code
    )
    return FlightTask(created.obligation, created.created)
