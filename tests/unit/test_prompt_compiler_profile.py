"""D3.14b item 5: the compiled prompt's trace keeps the retrieval profile that selected its
history, so a captured request can say which lane ran (D4.9)."""

from __future__ import annotations

import pytest
from tests.unit.test_prompt_compiler import _built, _compile  # pyright: ignore[reportPrivateUsage] - shared synthetic builders

from pa.core.models import ContextCondition


@pytest.mark.parametrize("profile", ["lexical", "hybrid", None])
def test_the_compiled_trace_carries_the_builders_retrieval_profile(profile: str | None) -> None:
    built = _built(ContextCondition.B1)
    built = built.model_copy(
        update={"trace": built.trace.model_copy(update={"retrieval_profile": profile})}
    )

    compiled = _compile(built)

    assert compiled.trace.retrieval_profile == profile
