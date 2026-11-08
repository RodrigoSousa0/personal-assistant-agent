"""S0a: triage selection stays byte-based so the frozen experiment is unchanged (AD-30 section 8).

Evaluation conditions B0 to B3 and C0 triage through `pa.ingest.triage`. What a window may hold,
which lead-in messages are dropped and which window is refused are all decided by the old
"one token per UTF-8 byte plus 256" estimate. The shared token estimator makes the admission
guard looser, and renderers for the chat roles use it, but triage keeps its own rule so earlier
and later runs select the same text. Changing it must be a deliberate, recorded decision: this
file is the pin, and the values below were taken from the code before S0a.
"""

from __future__ import annotations

from tests.unit.test_triage_context import context, message

from pa.core.results import PaError
from pa.ingest.triage import fit_context
from pa.ingest.triage_fit import estimate_tokens, window_fits_triage


def _selection(
    new: tuple[object, ...], earlier: tuple[object, ...] = ()
) -> tuple[int, int] | tuple[str, str]:
    try:
        fitted, _prompt, estimate = fit_context(context(new, earlier))  # pyright: ignore[reportArgumentType] - synthetic messages from the shared helper
    except PaError as refused:
        return ("refused", refused.category.value)
    return (len(fitted.earlier), estimate)


def _leadin(size: int) -> tuple[object, ...]:
    return tuple(message(str(n) * size, n=n + 2) for n in range(10))


def test_triage_still_charges_one_token_per_byte_plus_framing() -> None:
    assert estimate_tokens("a" * 100) == 356
    assert estimate_tokens("明" * 100) == 556  # 3 bytes each: the byte rule, not the token meter
    assert estimate_tokens("") == 256


def test_the_fitted_selection_is_identical_to_the_one_before_the_token_meter() -> None:
    owner = message("Sim", owner=True)
    assert {
        "single_short": _selection((owner,)),
        "leadin_300x10": _selection((owner,), _leadin(300)),
        "leadin_400x10": _selection((owner,), _leadin(400)),
        "new_1500_leadin": _selection((message("a" * 1500, owner=True),), _leadin(400)),
        "new_2400_alone": _selection((message("a" * 2400, owner=True),)),
        "new_2700_alone": _selection((message("a" * 2700, owner=True),)),
        "new_2900_alone": _selection((message("a" * 2900, owner=True),)),
        "cjk_700": _selection((message("明" * 700, owner=True),)),
        "cjk_900": _selection((message("明" * 900, owner=True),)),
        "accented_1300": _selection((message("é" * 1300, owner=True),)),
        "accented_1500": _selection((message("é" * 1500, owner=True),)),
    } == {
        "single_short": (0, 3466),
        "leadin_300x10": (8, 6001),
        "leadin_400x10": (6, 5965),
        "new_1500_leadin": (2, 5790),
        "new_2400_alone": (0, 5863),
        "new_2700_alone": (0, 5696),  # D3.x fit-v2: was refused, now an excerpt of the message
        "new_2900_alone": (0, 5696),  # D3.x fit-v2: was refused, now an excerpt of the message
        "cjk_700": (0, 5563),
        "cjk_900": (0, 5196),  # D3.x fit-v2: was refused, now an excerpt of the message
        "accented_1300": (0, 6063),
        "accented_1500": (0, 5696),  # D3.x fit-v2: was refused, now an excerpt of the message
    }


def test_window_admission_is_identical_to_the_one_before_the_token_meter() -> None:
    sizes = (500, 1000, 1500, 2000, 2400, 2600, 2800)
    assert {n: window_fits_triage(["a" * n]) for n in sizes} == {
        500: True,
        1000: True,
        1500: True,
        2000: True,
        2400: True,
        2600: False,
        2800: False,
    }
    assert window_fits_triage(["a" * 800, "b" * 700, "c" * 600]) is True
    assert window_fits_triage(["a" * 1200, "b" * 1200, "c" * 1000]) is False
    assert window_fits_triage(["明" * 700]) is True
    assert window_fits_triage(["明" * 900]) is False


def test_the_triage_rule_does_not_follow_the_shared_calibration() -> None:
    """A raised factor makes the chat roles more cautious; it must not move the frozen triage
    selection, or a calibration run would silently change an evaluation."""
    from pa.agents import tokens

    estimate = tokens.estimate_wire(
        {"messages": [{"role": "user", "content": "a" * 2400}]}, calibration=tokens.calibration
    )
    tokens.calibration.observe(estimate, estimate.total * 3)
    assert estimate_tokens("a" * 100) == 356
    assert _selection((message("a" * 2400, owner=True),)) == (0, 5863)
    assert window_fits_triage(["a" * 2400]) is True
