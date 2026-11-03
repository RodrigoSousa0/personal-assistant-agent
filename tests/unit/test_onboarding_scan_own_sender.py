"""A bridge failure while connecting WhatsApp is a typed `source_unavailable`, never a crash."""

from __future__ import annotations

from typing import Any

import pytest

from pa.connectors.whatsapp import BridgeHistoryGone
from pa.core.results import ErrorCategory, PaError
from pa.ops.onboarding import _scan_own_sender  # pyright: ignore[reportPrivateUsage]


class _GoneLog:
    def read(self, after_seq: int | None, limit: int) -> Any:
        raise BridgeHistoryGone("history before the floor is gone")


def test_a_pruned_bridge_log_is_source_unavailable() -> None:
    with pytest.raises(PaError) as caught:
        _scan_own_sender(_GoneLog())  # pyright: ignore[reportArgumentType]
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
