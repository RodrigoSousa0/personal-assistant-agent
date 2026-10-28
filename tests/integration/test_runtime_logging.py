"""D11.2 part 2 (comparison item 8): `pa run` writes content-free activity lines and a heartbeat.

The supervisor harness of the D3.7 tests drives it on a virtual clock. The activity logger is read
through `caplog`; nothing here touches a log file or a provider. Synthetic data only.
"""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from pathlib import Path
from typing import Any

import anyio.lowlevel
import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage

from pa.channel.telegram import TelegramApiError
from pa.connectors.fake_provider import FakeItem, FakePage
from pa.core.models import EventKind
from pa.core.results import ErrorCategory, PaError
from pa.ops.logging import ACTIVITY_LOGGER, parse_activity_line
from pa.ops.run_status import read_run_status
from pa.ops.runtime import HEARTBEAT_S, TriageDeps
from tests.integration.d6_support import OWNER as WORLD_OWNER
from tests.integration.test_run_supervisor import (
    START,
    NullLinker,
    VirtualTime,
    make_rig,
    provider,
    running,
    seed,
    world_rig,
)

pytestmark = pytest.mark.anyio

BODY = "SYNTHETIC-BODY-zanzibar-review"


def activity(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == ACTIVITY_LOGGER]


def watch(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=ACTIVITY_LOGGER)


async def test_start_stop_and_new_items_are_logged_with_counts_and_no_content(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    watch(caplog)
    db = tmp_path / "pa.db"
    seed(db, ("conn_mail", "fake_mail"))
    vt = VirtualTime()
    mail, _ = provider(
        vt,
        {
            None: FakePage(
                tuple(FakeItem(f"m{n}", f"{BODY} {n}", kind=EventKind.MESSAGE) for n in range(3)),
                final_token="t",
            )
        },
    )
    rig = make_rig(tmp_path, {"conn_mail": mail}, db=db)
    rig.vt = vt
    rig.parts.clock, rig.parts.sleep = vt.clock, vt.sleep
    async with running(rig.supervisor()):
        await vt.run_for(timedelta(minutes=3))
    lines = activity(caplog)
    assert lines[0] == "area=run code=started"
    assert "area=sync code=synced n=3 src=fake_mail" in lines
    assert lines[-1] == "area=run code=stopped"
    assert BODY not in "\n".join(lines) and "m0" not in "\n".join(lines)


async def test_a_quiet_source_logs_no_changes_once_not_every_interval(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    watch(caplog)
    db = tmp_path / "pa.db"
    seed(db, ("conn_mail", "fake_mail"))
    rig = make_rig(tmp_path, db=db)
    mail, times = provider(rig.vt)
    rig.parts.registry.register("fake_mail", lambda connection: mail)
    async with running(rig.supervisor()):
        await rig.vt.run_for(timedelta(hours=1))
    assert len(times.at) >= 3  # it ran several times...
    assert activity(caplog).count("area=sync code=no_changes src=fake_mail") == 1  # ...logged once


async def test_a_rate_limit_is_logged_once_per_streak_with_the_source_only(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    watch(caplog)
    db = tmp_path / "pa.db"
    seed(db, ("conn_mail", "fake_mail"))
    rig = make_rig(tmp_path, db=db)
    mail, times = provider(
        rig.vt, fail_with=PaError(ErrorCategory.RATE_LIMITED, f"slow down {BODY}")
    )
    rig.parts.registry.register("fake_mail", lambda connection: mail)
    async with running(rig.supervisor()):
        await rig.vt.run_for(timedelta(minutes=20))
    assert len(times.at) >= 3
    lines = activity(caplog)
    assert lines.count("area=run code=rate_limited src=fake_mail") == 1
    assert BODY not in "\n".join(lines)


async def test_a_rejected_token_logs_that_the_channel_stopped(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    watch(caplog)
    rejected = TelegramApiError(ErrorCategory.PERMISSION_DENIED, "telegram rejected the bot token")
    rig, _, _channel = world_rig(tmp_path, script=[rejected])
    seed(rig.db, ("conn_mail", "fake_mail"), owner=WORLD_OWNER)
    async with running(rig.supervisor(WORLD_OWNER)):
        await rig.vt.run_for(timedelta(minutes=5))
    lines = activity(caplog)
    assert lines.count("area=run code=channel_stopped") == 1
    assert "token" not in " ".join(lines).lower().replace("channel_stopped", "")


async def test_triage_results_are_logged_by_job_id(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    watch(caplog)
    db = tmp_path / "pa.db"
    seed(db, ("conn_mail", "fake_mail"))
    vt = VirtualTime()
    mail, _ = provider(
        vt,
        {
            None: FakePage(
                (FakeItem("m1", f"{BODY} Vens cá no Natal?", kind=EventKind.MESSAGE),),
                final_token="t",
            )
        },
    )
    answer = json.dumps(
        {
            "kind": "travel",
            "commitment": "none",
            "owner_must_act": False,
            "when_quote": None,
            "destination_quote": None,
            "origin_airport_quote": None,
            "title": f"{BODY} title",
        }
    )

    async def respond(messages: Any, info: Any) -> ModelResponse:
        await anyio.lowlevel.checkpoint()
        return ModelResponse(
            parts=[TextPart(answer)], usage=RequestUsage(input_tokens=200, output_tokens=40)
        )

    model = FunctionModel(
        respond,
        model_name="synthetic-triage",
        profile={"supports_thinking": True, "supports_json_schema_output": True},
    )
    rig = make_rig(
        tmp_path,
        {"conn_mail": mail},
        db=db,
        triage=lambda store: TriageDeps(model, NullLinker(), frozenset({"owner_handle"})),
    )
    rig.vt = vt
    rig.parts.clock, rig.parts.sleep = vt.clock, vt.sleep
    async with running(rig.supervisor()) as sup:
        await vt.run_for(timedelta(minutes=3))
        job_ids = {
            j.job_id for j in sup.store.jobs.list_jobs(sup.ctx) if j.kind.value == "triage_window"
        }
    finished = [line for line in activity(caplog) if line.startswith("area=job code=finished")]
    assert len(finished) == 1
    assert finished[0].split("ref=")[1] in job_ids
    assert BODY not in "\n".join(activity(caplog))


async def test_every_logged_line_parses_as_a_known_shape(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """`john logs` drops lines it cannot parse, so a shape drift would silently hide activity."""
    watch(caplog)
    seed(tmp_path / "pa.db", ("conn_mail", "fake_mail"))
    rig = make_rig(tmp_path, db=tmp_path / "pa.db")
    mail, _ = provider(rig.vt, {None: FakePage((FakeItem("m1", BODY),), final_token="t")})
    rig.parts.registry.register("fake_mail", lambda connection: mail)
    async with running(rig.supervisor()):
        await rig.vt.run_for(timedelta(minutes=2))
    lines = activity(caplog)
    assert lines
    for line in lines:
        assert (
            parse_activity_line(f"2026-10-26T09:00:00Z INFO {ACTIVITY_LOGGER} {line}") is not None
        )


async def test_the_status_file_is_rewritten_every_two_minutes_with_nothing_else_changing(
    tmp_path: Path,
) -> None:
    """Heartbeat: `updated_at` is the last tick, so a quiet but alive supervisor never reads as
    stuck, and a dead one stops advancing it."""
    rig = make_rig(tmp_path)
    async with running(rig.supervisor()):
        await rig.vt.run_for(timedelta(seconds=1))
        first = read_run_status(rig.db)
        await rig.vt.run_for(timedelta(minutes=10))
        second = read_run_status(rig.db)
    assert first is not None and second is not None
    assert second["heartbeat_s"] == int(HEARTBEAT_S)
    gap = rig.vt.clock.now() - START
    assert gap >= timedelta(minutes=10)
    from datetime import datetime

    advanced = datetime.fromisoformat(str(second["updated_at"])) - datetime.fromisoformat(
        str(first["updated_at"])
    )
    assert advanced >= timedelta(
        minutes=9
    )  # ticked about every two minutes although nothing changed
