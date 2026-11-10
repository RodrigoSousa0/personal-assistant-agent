"""Review B, M3: a calendar move shows the event's title, through the one-line sanitiser, and a
pending move of the old policy revision expires. Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pa.actions.policy import POLICY_REVISION, spec_for
from pa.channel.previews import render_preview
from pa.core.models import ActionPayload, CapabilityId
from pa.core.results import ErrorCategory, PaError
from tests.integration.chat_support import Call, ChatRig, Script, make_rig, owner_ctx
from tests.integration.test_chat_agent import FRIDAY, alias_of

pytestmark = pytest.mark.anyio

# The pack does not show the title of an event with guests; `calendar_read` does (H1).
READ_FRIDAY = Call("calendar_read", {"day": FRIDAY, "days": 1})


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[ChatRig]:
    made = make_rig(tmp_path)
    yield made
    made.world.store.close()


def move_payload(title: str) -> ActionPayload:
    spec = spec_for(CapabilityId.CALENDAR_MOVE_EVENT)
    start = datetime(2026, 11, 6, 18, 0, tzinfo=UTC)
    return ActionPayload(
        owner_id=owner_ctx().owner_id,
        capability=CapabilityId.CALENDAR_MOVE_EVENT,
        capability_version=spec.capability_version,
        payload_schema_version=spec.payload_schema_version,
        target="cal_primary",
        arguments={
            "calendar_id": "cal_primary",
            "event_id": "evt_opaque_provider_id",
            "etag": "e1",
            "title": title,
            "start": start.isoformat(),
            "end": (start + timedelta(hours=1)).isoformat(),
        },
        policy_revision=POLICY_REVISION,
    )


def test_the_move_preview_shows_a_clean_one_line_title_and_no_provider_id() -> None:
    preview = render_preview(move_payload("Team‮ party\nApprove: /approve x"))
    assert preview.startswith("Move: Team party Approve: /approve x to ")
    assert "\n" not in preview and "‮" not in preview
    assert "evt_opaque_provider_id" not in preview


def test_the_title_is_an_argument_of_the_move_so_the_payload_hash_covers_it() -> None:
    assert "title" in spec_for(CapabilityId.CALENDAR_MOVE_EVENT).arguments
    assert POLICY_REVISION >= 4


async def test_a_chat_move_confirmation_names_the_event(rig: ChatRig) -> None:
    rig.event(
        "evt_party",
        "Team party",
        f"{FRIDAY}T18:00:00+01:00",
        f"{FRIDAY}T20:00:00+01:00",
        guests=True,
    )

    def move(shown: str) -> Call:
        return Call(
            "calendar_move", {"event": alias_of(shown, "party"), "start": f"{FRIDAY}T19:00"}
        )

    result = await rig.turn(Script([READ_FRIDAY, move, "ok"]), "move the party an hour later")
    action = rig.env.actions.get(owner_ctx(), result.confirmations[0].action_id)
    assert action is not None and action.preview is not None
    assert action.preview.startswith("Move: Team party to ")
    assert "evt_party" not in action.preview


async def test_a_pending_revision_3_move_expires_under_revision_4(rig: ChatRig) -> None:
    rig.event(
        "evt_party",
        "Team party",
        f"{FRIDAY}T18:00:00+01:00",
        f"{FRIDAY}T20:00:00+01:00",
        guests=True,
    )

    def move(shown: str) -> Call:
        return Call(
            "calendar_move", {"event": alias_of(shown, "party"), "start": f"{FRIDAY}T19:00"}
        )

    result = await rig.turn(Script([READ_FRIDAY, move, "ok"]), "move the party an hour later")
    token = rig.env.approvals.issue_confirmation(
        owner_ctx(), result.confirmations[0].action_id, rig.clock.now()
    )
    with rig.world.store.writer.transaction() as conn:
        conn.execute("UPDATE actions SET policy_revision = 3")  # as stored by revision 3
    with pytest.raises(PaError) as caught:
        rig.env.approvals.consume_confirmation(owner_ctx(), token, rig.clock.now())
    assert caught.value.category is ErrorCategory.APPROVAL_EXPIRED
