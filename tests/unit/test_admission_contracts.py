from __future__ import annotations

from pa.core import models


def test_canonical_admission_contracts_exist() -> None:
    for name in (
        "RequestAccounting",
        "ContextTrace",
        "BuiltContext",
        "PromptMaterial",
        "CompiledPrompt",
        "ContextTicket",
        "PreparedContext",
        "ContextDraft",
    ):
        assert hasattr(models, name), name
