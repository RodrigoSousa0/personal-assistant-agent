"""Address rules for registered web sites (D5.7 acceptance 10 and the scope rules of 1 and 2).

Pure functions, so this file proves each refusal one by one. Non-ASCII hosts are written with
escapes so the homoglyphs are visible in review. Every host is synthetic."""

from __future__ import annotations

import pytest

from pa.core.results import ErrorCategory
from pa.web.urls import (
    PageUrl,
    SiteUrlRefused,
    UrlRefusal,
    canonical_page_url,
    normalise_host,
    normalise_path,
    parse_host_argument,
    parse_site_url,
    path_in_prefixes,
    resolve_page_url,
)

CYR_A = "\u0430"  # Cyrillic small a, looks like Latin a
CYR_E = "\u0435"
CYR_P = "\u0440"
CYR_I = "\u04cf"  # Cyrillic small palochka, looks like a small L


def refused(raw: str, **kwargs: object) -> UrlRefusal:
    with pytest.raises(SiteUrlRefused) as caught:
        parse_site_url(raw, **kwargs)  # type: ignore[arg-type]  # test passes keyword options
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    return caught.value.reason


# --- the accepted shape -------------------------------------------------------------------------


def test_a_plain_https_address_is_normalised() -> None:
    target = parse_site_url("HTTPS://Docs.Example.ORG/Guide/#intro")

    assert (target.scheme, target.host.ascii, target.start_path) == (
        "https",
        "docs.example.org",
        "/Guide/",
    )
    assert target.prefixes == ("/Guide",)  # paths are case-sensitive, hosts are not
    assert target.start_url == "https://docs.example.org/Guide/"
    assert not target.host.is_idn


def test_a_bare_host_means_https_and_the_whole_site() -> None:
    target = parse_site_url("example.org")

    assert target.scheme == "https"
    assert (target.start_path, target.prefixes) == ("/", ("/",))


def test_a_trailing_dot_and_explicit_standard_port_are_normalised() -> None:
    assert parse_site_url("https://example.org.:443/docs").host.ascii == "example.org"


def test_extra_prefixes_are_added_and_covered_ones_dropped() -> None:
    target = parse_site_url(
        "https://example.org/docs", paths=["api", "/docs/deep", "/api/v2/", "/blog/../guides"]
    )

    assert target.prefixes == ("/docs", "/api", "/guides")


def test_the_root_prefix_swallows_every_other() -> None:
    assert parse_site_url("https://example.org/", paths=["/a"]).prefixes == ("/",)


def test_a_prefix_matches_at_a_segment_boundary_only() -> None:
    assert path_in_prefixes("/docs", ("/docs",))
    assert path_in_prefixes("/docs/", ("/docs",))
    assert path_in_prefixes("/docs/a/b", ("/docs",))
    assert not path_in_prefixes("/docsx", ("/docs",))
    assert not path_in_prefixes("/doc", ("/docs",))
    assert path_in_prefixes("/anything", ("/",))


# --- acceptance 10: what is refused -------------------------------------------------------------


def test_plain_http_is_refused_in_chat_and_allowed_by_the_command_line_flag() -> None:
    assert refused("http://example.org/docs") is UrlRefusal.HTTP_NOT_ALLOWED

    target = parse_site_url("http://example.org/docs", allow_http=True)
    assert target.scheme == "http"
    assert refused("http://example.org:8080/", allow_http=True) is UrlRefusal.ODD_PORT


@pytest.mark.parametrize(
    "raw",
    [
        "ftp://example.org/x",
        "javascript:alert(1)",
        "mailto:a@example.org",
        "data:text/html,x",
        "//example.org",
    ],
)
def test_other_schemes_are_refused(raw: str) -> None:
    assert refused(raw, allow_http=True) is UrlRefusal.NOT_HTTPS


@pytest.mark.parametrize(
    "raw",
    [
        "https://127.0.0.1/",
        "https://10.1.2.3/docs",
        "https://192.168.0.1",
        "https://169.254.169.254/latest",
        "https://172.16.5.5",
        "https://100.64.0.1",
        "https://[::1]/",
        "https://[fe80::1]/",
        "https://[2001:db8::1]:443/",
        "https://2130706433/",  # decimal form of 127.0.0.1
        "https://0x7f000001/",
        "https://0x7f.0.0.1/",
        "https://0177.0.0.1/",
        "https://127.1/",
        "https://\uff11\uff12\uff17.0.0.1/",  # full-width digits normalise to 127.0.0.1
        "https://8.8.8.8",
    ],
)
def test_ip_literals_in_every_notation_are_refused(raw: str) -> None:
    assert refused(raw) is UrlRefusal.IP_LITERAL


@pytest.mark.parametrize(
    "raw",
    [
        "https://localhost/",
        "https://LOCALHOST:443/",
        "https://intranet/",
        "https://printer.local/",
        "https://nas.lan/",
        "https://router.home.arpa/",
        "https://svc.internal/",
        "https://app.localhost/",
        "https://hidden.onion/",
    ],
)
def test_local_and_private_names_are_refused(raw: str) -> None:
    assert refused(raw) is UrlRefusal.PRIVATE_NAME


@pytest.mark.parametrize(
    "raw",
    [
        "https://user@example.org/",
        "https://user:pass@example.org/",  # pragma: allowlist secret  # refused input
        "https://:token@example.org/",
        "https://example.org@evil.example/",
    ],
)
def test_credentials_in_the_address_are_refused(raw: str) -> None:
    assert refused(raw) is UrlRefusal.CREDENTIALS


@pytest.mark.parametrize(
    "raw",
    [
        "https://example.org:8443/",
        "https://example.org:80/",
        "example.org:22",
        "https://example.org:0/",
        "https://example.org:99999/",
        "https://example.org:abc/",
    ],
)
def test_ports_other_than_the_scheme_standard_are_refused(raw: str) -> None:
    assert refused(raw) is UrlRefusal.ODD_PORT


def test_a_label_that_mixes_scripts_is_refused_as_a_homoglyph() -> None:
    assert refused(f"https://{CYR_A}pple.example.org/") is UrlRefusal.MIXED_SCRIPT
    # An already-encoded look-alike is decoded and checked the same way.
    label = "xn--" + (CYR_A + "pple").encode("punycode").decode("ascii")
    assert refused(f"https://{label}.example.org/") is UrlRefusal.MIXED_SCRIPT


def test_a_whole_script_name_is_accepted_but_flagged_with_its_punycode_form() -> None:
    name = CYR_A + CYR_P + CYR_P + CYR_I + CYR_E  # all Cyrillic, reads like "apple"

    target = parse_site_url(f"https://{name}.example.org/docs")

    assert target.host.is_idn
    assert target.host.display == f"{name}.example.org"
    assert target.host.ascii.startswith("xn--")
    assert target.host.ascii.endswith(".example.org")
    assert target.host.ascii != target.host.display
    # The same site given as punycode is the same identity.
    assert parse_site_url(f"https://{target.host.ascii}/docs").host == target.host


def test_a_latin_name_with_accents_is_idn_but_not_mixed() -> None:
    target = parse_site_url("https://caf\u00e9.example.org")

    assert target.host.is_idn
    assert target.host.ascii == "xn--caf-dma.example.org"


@pytest.mark.parametrize(
    "raw",
    [
        "https://exa mple.org/",
        "https://example.org/a b",
        "https://exa\u200bmple.org/",  # zero-width space
        "https://example.org/\u202eevil",  # bidi override
        "https://example.org/a\nb",
        "https://example.org\\@evil.example/",
    ],
)
def test_whitespace_control_and_invisible_characters_are_refused(raw: str) -> None:
    assert refused(raw) is UrlRefusal.BAD_CHARACTERS


@pytest.mark.parametrize(
    "raw",
    [
        "https://-example.org/",
        "https://example-.org/",
        "https://exa_mple.org/",
        "https://exa%6dple.org/",
        "https://.example.org/",
        "https://example..org/",
        "https://ab--cd.example.org/",
        "https://example.c0m/",
        "https://" + "a" * 64 + ".example.org/",
    ],
)
def test_malformed_host_names_are_refused(raw: str) -> None:
    assert refused(raw) in {UrlRefusal.BAD_HOST, UrlRefusal.EMPTY}


def test_a_query_string_is_refused_but_a_fragment_is_dropped() -> None:
    assert refused("https://example.org/search?q=x") is UrlRefusal.HAS_QUERY
    assert parse_site_url("https://example.org/docs#top").start_path == "/docs"
    assert parse_site_url("https://example.org/docs?").start_path == "/docs"


def test_empty_and_overlong_input_are_refused() -> None:
    assert refused("   ") is UrlRefusal.EMPTY
    assert refused("https://example.org/" + "a" * 3000) is UrlRefusal.TOO_LONG


def test_bad_prefixes_are_refused() -> None:
    for prefix in ("https://other.example/x", "/a?b=1", "//other", "", "/a\\b"):
        assert refused("https://example.org/", paths=[prefix]) is UrlRefusal.BAD_PREFIX
    too_many = [f"/p{n}" for n in range(9)]
    assert refused("https://example.org/", paths=too_many) is UrlRefusal.TOO_MANY_PREFIXES


def test_a_refusal_never_echoes_the_input() -> None:
    with pytest.raises(SiteUrlRefused) as caught:
        parse_site_url("https://user:secret-token@example.org/")  # pragma: allowlist secret

    assert "secret-token" not in str(caught.value)
    assert "example.org" not in str(caught.value)


# --- paths cannot be walked around --------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("/docs/../admin", "/admin"),
        ("/docs/%2e%2e/admin", "/admin"),
        ("/docs/%2E%2E/%2e/x", "/x"),
        ("/docs/./a//b/", "/docs/a/b/"),
        ("/a/b/..", "/a/"),
        ("/../../x", "/x"),
        ("/docs/a%2Fb", "/docs/a%2Fb"),  # an encoded slash stays inside one segment
        ("/caf\u00e9", "/caf%C3%A9"),
        ("/%7Euser", "/~user"),
        ("/", "/"),
    ],
)
def test_normalise_path(raw: str, expected: str) -> None:
    assert normalise_path(raw) == expected


@pytest.mark.parametrize("raw", ["/a%00b", "/a%zz", "/a%", "/a%5Cb", "/a%0Ab", "/a\\b", "/%ff"])
def test_normalise_path_refuses_unsafe_paths(raw: str) -> None:
    with pytest.raises(SiteUrlRefused) as caught:
        normalise_path(raw)
    assert caught.value.reason is UrlRefusal.BAD_PATH


def test_a_dot_segment_cannot_escape_the_registered_prefix() -> None:
    target = parse_site_url("https://example.org/docs")
    base = canonical_page_url("https://example.org/docs/a")
    assert base is not None

    for href in ("../admin", "/docs/../admin", "%2e%2e/admin", "/docs/%2e%2e/admin", "../../admin"):
        page = resolve_page_url(base, href)
        assert page is not None
        assert not path_in_prefixes(page.path, target.prefixes), href


# --- host argument for remove -------------------------------------------------------------------


def test_remove_accepts_a_host_or_an_address_and_returns_the_identity() -> None:
    assert parse_host_argument("Docs.Example.ORG") == "docs.example.org"
    assert parse_host_argument("https://docs.example.org/x") == "docs.example.org"
    assert normalise_host("EXAMPLE.org.").ascii == "example.org"
    with pytest.raises(SiteUrlRefused):
        parse_host_argument("127.0.0.1")
    with pytest.raises(SiteUrlRefused):
        parse_host_argument("a b")


# --- addresses found while crawling -------------------------------------------------------------


def test_tracking_parameters_are_dropped_and_the_rest_sorted() -> None:
    page = canonical_page_url(
        "HTTPS://Example.org/a/b?utm_source=x&b=2&fbclid=abc&a=1&UTM_Medium=m&gclid=g#frag"
    )

    assert page == PageUrl("https", "example.org", "/a/b", "a=1&b=2")
    assert page is not None
    assert page.ref == "example.org/a/b?a=1&b=2"
    assert page.url == "https://example.org/a/b?a=1&b=2"
    only_tracking = canonical_page_url("https://example.org/a?utm_campaign=x&ref=home")
    assert only_tracking is not None
    assert only_tracking.query == ""


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "mailto:a@example.org",
        "ftp://example.org/",
        "https://user:pw@example.org/",  # pragma: allowlist secret  # refused input
        "https://example.org:8443/",
        "https://127.0.0.1/x",
        "https://localhost/x",
        "https://[::1]/",
        "https://example.org/a\\b",
        "https://example.org/a b",
        "https://example.org/%00",
        "https://example.org/" + "a" * 300,
        "https://example.org/?" + "&".join(f"k{n}=v" for n in range(40)),
    ],
)
def test_addresses_that_cannot_be_pages_are_not_followed(url: str) -> None:
    assert canonical_page_url(url) is None


def test_relative_links_resolve_against_the_page_and_other_hosts_stay_other_hosts() -> None:
    base = canonical_page_url("https://example.org/docs/intro/")
    assert base is not None

    assert resolve_page_url(base, "setup")
    assert resolve_page_url(base, "setup").ref == "example.org/docs/intro/setup"  # type: ignore[union-attr]  # checked on the line above
    assert resolve_page_url(base, "/docs/x?utm_source=a").ref == "example.org/docs/x"  # type: ignore[union-attr]  # same
    other = resolve_page_url(base, "//evil.example/docs")
    assert other is not None and other.host == "evil.example"
    assert resolve_page_url(base, "#section") is None
    assert resolve_page_url(base, "javascript:void(0)") is None
    assert resolve_page_url(base, "") is None
    assert resolve_page_url(base, "mailto:x@example.org") is None
