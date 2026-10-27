"""The real local model as the quarantined labeller of learned workflows (D5.6b).

Never offline CI. The integration owner runs it, one at a time (single GPU):
`uv run pytest -m local_model -k labeller`.
No browser is needed. The offers come from the synthetic fixture pages through the same structure
analysis discovery uses, the real model labels them through `LabelSession`, and the choice is
checked the way discovery checks it, except that rows are read from the offers' own samples.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic_ai import models

from pa.agents.llm import build_agent_model
from pa.browser.fixtures import sites
from pa.core.clock import ModelReplayClock
from pa.ops.config import Settings
from pa.workflows.distill import (
    LABELLER_BUDGET,
    MAX_LABELLER_CALLS,
    LabelSession,
    admission_estimate,
    bindings_from_labels,
)
from pa.workflows.model import FLIGHT_FIELDS, build_flight_option
from pa.workflows.trace import LabelKind, analyse_form, analyse_results, parse_markup

pytestmark = [pytest.mark.local_model, pytest.mark.anyio]

NOW = datetime(2026, 10, 26, 9, tzinfo=UTC)
SLOTS = tuple(sorted(FLIGHT_FIELDS))
PAGES = {
    "site_a": lambda: sites.site_a().routes[("/search", tuple(sorted(sites.SITE_A_QUERY.items())))],
    "site_b": lambda: sites.site_b().routes[
        ("/results", tuple(sorted(sites.SITE_B_QUERY.items())))
    ],
}


def session(monkeypatch: pytest.MonkeyPatch) -> LabelSession:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    # BaseSettings supports _env_file; its synthesized signature omits that private option.
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    return LabelSession(build_agent_model(settings), ModelReplayClock(NOW))


@pytest.mark.parametrize("site", sorted(PAGES))
async def test_the_real_model_labels_a_result_row_within_budget(
    site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    analysis = analyse_results(parse_markup(PAGES[site]()))
    assert analysis is not None
    estimate = admission_estimate(LabelKind.RECORDS, SLOTS, analysis.offers)
    assert estimate <= LABELLER_BUDGET.input_limit  # admission would refuse it before any call
    labeller = session(monkeypatch)
    labels = await labeller.label(LabelKind.RECORDS, SLOTS, analysis.offers)
    # A valid labelling: every field once, only offered ids, one element per field.
    assert set(labels) == FLIGHT_FIELDS
    assert set(labels.values()) <= {offer.element_id for offer in analysis.offers}
    assert len(set(labels.values())) == len(labels)
    usage = labeller.usage
    assert 1 <= usage.calls <= MAX_LABELLER_CALLS
    # The real prompt, counted by the server, fits the labeller's budget and the estimate.
    assert 0 < usage.input_tokens <= LABELLER_BUDGET.input_limit
    assert 0 < usage.output_tokens <= LABELLER_BUDGET.output_tokens
    # And it is the right labelling: a row built from the chosen elements validates as a flight.
    offers = {offer.element_id: offer for offer in analysis.offers}
    raw = {field: offers[element].sample for field, element in labels.items()}
    option = build_flight_option(raw, observed_at=NOW, page_url="https://flights.fixture.invalid/")
    assert option.offer_id in {"FX-101", "FX-102", "FX-103"}
    assert option.departure_airport == "BRU" and option.arrival_airport == "LIS"
    assert bindings_from_labels(labels, analysis.offers)


async def test_the_real_model_labels_the_search_form_inputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    form = analyse_form(parse_markup(sites.site_b().routes[("/", ())]))
    assert form is not None
    slots = ("arrival_airport", "departure_airport", "outbound_date")
    labeller = session(monkeypatch)
    labels = await labeller.label(LabelKind.FORM, slots, form.inputs)
    by_label = {offer.element_id: offer.sample for offer in form.inputs}
    assert {slot: by_label[element] for slot, element in labels.items()} == {
        "departure_airport": "From",
        "arrival_airport": "To",
        "outbound_date": "Departure date",
    }
    assert 0 < labeller.usage.input_tokens <= LABELLER_BUDGET.input_limit
