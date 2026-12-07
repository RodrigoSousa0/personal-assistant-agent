"""`john run` holds the model lock for its whole life (review finding 8).

The terminal takes `john-model.instance.lock` for one turn. If `john run` started during that turn
the two would share the GPU and recovery could mark the terminal's in-flight calendar write
`unknown`. Synthetic data only.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pa.cli.ask import model_lock_base
from pa.core.results import PaError
from pa.ops.backup import instance_lock
from pa.ops.runtime import InstanceBusy
from tests.integration.test_run_supervisor import make_rig, running, seed

pytestmark = pytest.mark.anyio


async def test_run_refuses_to_start_while_a_terminal_turn_holds_the_model_lock(
    tmp_path: Path,
) -> None:
    seed(tmp_path / "pa.db")
    rig = make_rig(tmp_path)
    with instance_lock(model_lock_base(rig.db)), pytest.raises(InstanceBusy) as busy:
        await rig.supervisor().run()
    assert "instance lock" in str(busy.value)
    # the refused start left nothing locked behind
    with instance_lock(rig.db):
        pass


async def test_a_terminal_turn_is_busy_while_run_holds_the_model_lock(tmp_path: Path) -> None:
    seed(tmp_path / "pa.db")
    rig = make_rig(tmp_path)
    async with running(rig.supervisor()):
        with pytest.raises(PaError) as busy, instance_lock(model_lock_base(rig.db)):
            pytest.fail("the terminal took the model while `john run` held it")
        # CliAsk.answer turns exactly this message into SESSION_BUSY_LINE
        assert "instance lock" in str(busy.value)
