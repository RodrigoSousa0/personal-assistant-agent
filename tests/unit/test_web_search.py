"""D5.8: the query guard, the numbered hits and the owner's rate caps (offline, synthetic).

`scrub_query` is a structural data-loss guard: it strips shapes (e-mail, IBAN, phone or card digit
runs), never words. These tests pin both halves of that claim: the shapes go, and ordinary words,
dates and short numbers stay."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from pa.connectors.tavily import RawHit, TavilyClient
from pa.core.clock import VirtualClock
from pa.core.results import ErrorCategory, PaError
from pa.ops.secrets import SecretStore
from pa.web.search import (
    KEY_NAME,
    MAX_QUERY_CHARS,
    WebLimits,
    WebSearch,
    WebSearchState,
    numbered_hits,
    scrub_query,
    web_search_state,
)

# Synthetic, well-formed values: an example e-mail address, a documented example IBAN, a made-up
# phone number and a made-up card number.
EMAIL = "jane.doe+trips@example.org"
IBAN = "BE71 0961 2345 6769"
IBAN_COMPACT = "GB82WEST12345698765432"
PHONE = "+32 470 12 34 56"
CARD = "4111 1111 1111 1111"


@pytest.mark.parametrize(
    ("raw", "gone"),
    [
        (f"train to Lisbon, mail {EMAIL} please", [EMAIL, "jane.doe", "example.org"]),
        (f"pay {IBAN} for train", [IBAN, "0961", "6769"]),
        (f"pay {IBAN_COMPACT} for train", [IBAN_COMPACT, "WEST"]),
        ("pay FR14 2004 1010 0505 0001 3M02 606 for train", ["2004", "3M02", "606"]),
        ("pay NL91ABNA0417164300 for train", ["NL91", "0417164300"]),
        (f"call {PHONE} about trains", ["470", "12 34 56"]),
        ("call 0470/12.34.56 about trains", ["0470", "12.34"]),
        (f"card {CARD} hotel", ["4111", "1111"]),
        ("card 4111111111111111 hotel", ["4111111111111111"]),
    ],
)
def test_each_personal_shape_is_removed_before_the_query_leaves(raw: str, gone: list[str]) -> None:
    clean = scrub_query(raw)
    assert all(part not in clean for part in gone), clean
    assert "train" in clean or "hotel" in clean  # the rest of the query survives


@pytest.mark.parametrize(
    "raw",
    [
        "train Brussels Lisbon",
        "trein naar Lissabon op 2026-10-30",
        "vols Paris 30/10/2026",
        "flights 30.10.2026",
        "iPhone 15 Pro 256 GB price",
        "ICE 123 Berlin",
        "Wetter München morgen",
        "天気 東京",
    ],
)
def test_ordinary_words_dates_and_short_numbers_are_kept(raw: str) -> None:
    assert scrub_query(raw) == raw


def test_the_guard_matches_shapes_in_any_language_and_never_reads_meaning() -> None:
    assert scrub_query(f"mijn rekening {IBAN} bank bij de bank") == "mijn rekening bank bij de bank"
    assert scrub_query(f"meu email é {EMAIL} obrigado") == "meu email é obrigado"


def test_a_query_is_cut_at_200_characters_and_controls_become_spaces() -> None:
    clean = scrub_query("word " * 100)
    assert len(clean) <= MAX_QUERY_CHARS and clean.endswith("word")
    assert scrub_query("a\x00b\n\tc‮d") == "a b c d"


def test_a_huge_query_is_cut_before_the_patterns_run() -> None:
    assert len(scrub_query("ab 1 " * 200_000)) <= MAX_QUERY_CHARS


@pytest.mark.parametrize("raw", ["", "   ", EMAIL, IBAN, f"{PHONE} {CARD}"])
def test_a_query_with_nothing_left_is_invalid_input(raw: str) -> None:
    with pytest.raises(PaError) as caught:
        scrub_query(raw)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


# --- the hits -----------------------------------------------------------------------------------


def raw_hits(*urls: str) -> tuple[RawHit, ...]:
    return tuple(RawHit(f"Title {n}", url, f"Snippet {n} " * 80) for n, url in enumerate(urls, 1))


def test_hits_are_numbered_from_one_with_host_title_and_a_capped_snippet() -> None:
    hits = numbered_hits(
        raw_hits("https://Rail.Example.org/a?utm_source=x", "http://b.example.net/")
    )
    assert [(h.number, h.host) for h in hits] == [(1, "rail.example.org"), (2, "b.example.net")]
    assert hits[0].title == "Title 1" and len(hits[0].snippet) <= 240
    assert hits[0].url == "https://rail.example.org/a"  # tracking parameter dropped


def test_a_hit_that_cannot_be_read_is_dropped_so_every_number_works() -> None:
    hits = numbered_hits(
        raw_hits(
            "ftp://files.example.org/a",
            "https://user:pw@example.org/",  # pragma: allowlist secret
            "https://10.0.0.1/admin",
            "https://localhost/x",
            "https://example.org:8443/x",
            "javascript:alert(1)",
            "https://ok.example.org/p",
            "https://ok.example.org/p?utm_medium=y",  # the same page again
        )
    )
    assert [(h.number, h.host) for h in hits] == [(1, "ok.example.org")]


def test_at_most_five_hits_are_kept() -> None:
    urls = [f"https://site{n}.example.org/" for n in range(9)]
    assert [h.number for h in numbered_hits(raw_hits(*urls))] == [1, 2, 3, 4, 5]


def test_a_hit_repr_never_shows_its_address() -> None:
    (hit,) = numbered_hits(raw_hits("https://secret-path.example.org/token/abc"))
    assert "secret-path" not in repr(hit).replace(hit.host, "")
    assert "token/abc" not in repr(hit)


def test_title_and_snippet_lose_control_characters() -> None:
    (hit,) = numbered_hits((RawHit("Ti\x00tle\n<x>", "https://a.example.org/", "sn‮ip\r\npet"),))
    assert "\n" not in hit.title and "\x00" not in hit.title
    assert hit.snippet == "sn ip pet"


# --- the owner's caps ---------------------------------------------------------------------------


def make_web(clock: VirtualClock, **limits: int) -> WebSearch:
    client = TavilyClient(
        lambda: "key", transport=httpx.MockTransport(lambda r: httpx.Response(500))
    )
    return WebSearch(
        client,
        lambda: WebSearchState.ON,
        clock,
        limits=WebLimits(**limits),  # type: ignore[arg-type]  # ints
    )


def test_five_searches_an_hour_then_rate_limited_until_the_hour_passes() -> None:
    clock = VirtualClock(datetime(2026, 11, 2, 9, 0, tzinfo=UTC))
    web = make_web(clock, per_hour=5, per_day=20)
    for _ in range(5):
        web.reserve()
    with pytest.raises(PaError) as caught:
        web.reserve()
    assert caught.value.category is ErrorCategory.RATE_LIMITED
    clock.advance(timedelta(minutes=61))
    web.reserve()  # the window moved on


def test_twenty_searches_a_day_then_rate_limited_until_the_day_passes() -> None:
    clock = VirtualClock(datetime(2026, 11, 2, 0, 0, tzinfo=UTC))
    web = make_web(clock, per_hour=5, per_day=20)
    for _ in range(20):
        web.reserve()
        clock.advance(timedelta(minutes=15))  # four an hour: the hourly cap never bites
    with pytest.raises(PaError) as caught:
        web.reserve()
    assert caught.value.category is ErrorCategory.RATE_LIMITED
    clock.advance(timedelta(hours=24))
    web.reserve()


# --- the state ----------------------------------------------------------------------------------


class Backend:
    def __init__(self, held: dict[str, str] | None = None) -> None:
        self.held = held or {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.held.get(username)

    def set_password(self, service: str, username: str, password: str) -> None:
        self.held[username] = password

    def delete_password(self, service: str, username: str) -> None:
        self.held.pop(username, None)


def test_the_state_follows_the_setting_and_the_keyring() -> None:
    backend = Backend()
    store = SecretStore(backend)
    assert web_search_state(True, store) is WebSearchState.NO_KEY
    assert web_search_state(True, None) is WebSearchState.NO_KEYRING
    store.set(KEY_NAME, "synthetic-key-12345")
    assert web_search_state(True, store) is WebSearchState.ON
    assert web_search_state(False, store) is WebSearchState.OFF  # the setting wins over the key
    store.delete(KEY_NAME)
    assert web_search_state(True, store) is WebSearchState.NO_KEY


def test_an_unreadable_keyring_is_not_set_up_not_a_crash() -> None:
    class Broken(Backend):
        def get_password(self, service: str, username: str) -> str | None:
            raise OSError("locked")

    assert web_search_state(True, SecretStore(Broken())) is WebSearchState.NO_KEY


def test_a_fullwidth_at_sign_does_not_hide_an_email_address() -> None:
    clean = scrub_query("mail jan" + chr(0xFF20) + "gmail.com about trains")
    assert "jan" not in clean
    assert "gmail" not in clean
    assert "trains" in clean
