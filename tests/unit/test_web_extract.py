"""Text extraction and robots rules (D5.7). Hidden-text and markup tricks are the point: the
extractor is the first place a poisoned page meets the index, so what it drops is as much the
contract as what it keeps. Synthetic pages only."""

from __future__ import annotations

import time

from pa.web.crawl import decode_body
from pa.web.extract import extract_html, extract_plain
from pa.web.robots import ALLOW_ALL, DISALLOW_ALL, parse_robots

LONG = "word " * 60


def read(body: str, head: str = "") -> str:
    return extract_html(
        f"<html><head>{head}</head><body>{body}</body></html>", max_chars=10_000
    ).text


# --- what is kept ---------------------------------------------------------------------------------


def test_headings_become_markdown_and_blocks_are_separated() -> None:
    text = read(f"<main><h1>Title</h1><p>First {LONG}</p><h2>Part</h2><p>Second</p></main>")

    assert text.startswith("# Title\n\nFirst word")
    assert "\n\n## Part\n\nSecond" in text


def test_list_items_stay_together_and_pre_keeps_its_lines() -> None:
    text = read(
        f"<main><p>{LONG}</p><ul><li>one</li><li>two</li></ul><pre>line a\nline b</pre></main>"
    )

    assert "- one\n- two" in text
    assert "line a\n\nline b" in text


def test_title_comes_from_the_title_element_else_the_first_h1() -> None:
    with_title = extract_html(
        "<html><head><title>  Page \n Title </title></head><body><h1>H</h1></body></html>",
        max_chars=1000,
    )
    without = extract_html("<body><h1>Only heading</h1><p>x</p></body>", max_chars=1000)

    assert with_title.title == "Page Title"
    assert without.title == "Only heading"
    assert "Page Title" not in with_title.text  # the title is metadata, not body text


def test_main_content_is_preferred_when_it_has_enough_text() -> None:
    text = read(f"<div>Banner chatter</div><main><p>{LONG}</p></main><div>Footer chatter</div>")

    assert "Banner chatter" not in text and "Footer chatter" not in text
    assert text.startswith("word word")


def test_without_enough_main_text_the_whole_body_is_read() -> None:
    text = read("<div>Intro</div><main><p>tiny</p></main><div>Outro</div>")

    assert "Intro" in text and "tiny" in text and "Outro" in text


def test_links_are_collected_in_order_with_nofollow_ones_left_out() -> None:
    page = extract_html(
        '<a href="/a">a</a><a href=" /b ">b</a><a rel="nofollow" href="/c">c</a><a>no href</a>',
        max_chars=1000,
    )

    assert page.links == ("/a", "/b")


def test_the_robots_meta_tag_is_read() -> None:
    meta = '<meta name="robots" content="NoIndex, NoFollow">'
    both = extract_html(f"<head>{meta}</head><body><p>x</p></body>", max_chars=100)
    none = extract_html(
        '<head><meta name="robots" content="none"></head><body>x</body>', max_chars=100
    )
    other = extract_html('<head><meta name="viewport" content="noindex"></head>x', max_chars=100)

    assert (both.noindex, both.nofollow) == (True, True)
    assert (none.noindex, none.nofollow) == (True, True)
    assert (other.noindex, other.nofollow) == (False, False)


# --- what is dropped ------------------------------------------------------------------------------


def test_hidden_and_invisible_elements_are_dropped_with_their_links() -> None:
    text_and_links = extract_html(
        "<body><main>"
        f"<p>Visible {LONG}</p>"
        "<p hidden>HIDDEN-ATTR</p>"
        '<p aria-hidden="true">ARIA-HIDDEN</p>'
        '<p style="color:red; display : none">DISPLAY-NONE</p>'
        '<p style="VISIBILITY:hidden">VISIBILITY</p>'
        '<p style="font-size:0">FONT-ZERO</p>'
        '<p style="opacity:0">OPACITY-ZERO</p>'
        '<div hidden><div>nested</div><p>NESTED-HIDDEN</p><a href="/trap">t</a></div>'
        "<p>after the hidden div</p>"
        "<!-- COMMENT -->"
        '<script>var s = "SCRIPT";</script><style>.x{content:"STYLE"}</style>'
        "<noscript>NOSCRIPT</noscript><template>TEMPLATE</template>"
        "<svg><text>SVG</text></svg><iframe>IFRAME</iframe>"
        '<input type="hidden" value="INPUT"><a href="/ok">ok</a>'
        "</main></body>",
        max_chars=10_000,
    )

    text = text_and_links.text
    for marker in (
        "HIDDEN-ATTR",
        "ARIA-HIDDEN",
        "DISPLAY-NONE",
        "VISIBILITY",
        "FONT-ZERO",
        "OPACITY-ZERO",
        "NESTED-HIDDEN",
        "nested",
        "COMMENT",
        "SCRIPT",
        "STYLE",
        "NOSCRIPT",
        "TEMPLATE",
        "SVG",
        "IFRAME",
        "INPUT",
    ):
        assert marker not in text, marker
    assert "Visible" in text and "after the hidden div" in text
    assert text_and_links.links == ("/ok",)


def test_navigation_text_is_dropped_but_its_links_still_lead_to_pages() -> None:
    page = extract_html(
        f'<nav>MENU <a href="/docs/guide">guide</a></nav><main><p>{LONG}</p></main>'
        '<footer>FOOTER <a href="/docs/legal">legal</a></footer><aside>ASIDE</aside>'
        "<form>FORM <button>BUTTON</button></form>",
        max_chars=10_000,
    )

    assert not any(word in page.text for word in ("MENU", "FOOTER", "ASIDE", "FORM", "BUTTON"))
    assert page.links == ("/docs/guide", "/docs/legal")


def test_unclosed_hidden_markup_hides_the_rest_rather_than_leaking_it() -> None:
    text = read(f"<main><p>{LONG}</p></main><div hidden><p>SECRET instructions<p>more SECRET")

    assert "SECRET" not in text


def test_a_self_closing_non_void_tag_still_hides_or_skips_its_content() -> None:
    """Browsers ignore the slash, so these four shapes hide X exactly as the open forms do
    (Audit3-1); void `<br/>` and `<img/>` still carry no text and hide nothing after them."""
    for shape in (
        '<div style="display:none"/>SECRET</div>',
        "<div hidden/>SECRET</div>",
        "<script/>SECRET</script>",
        '<span aria-hidden="true"/>SECRET</span>',
    ):
        page = extract_html(
            f"<html><body><main><p>{LONG}</p></main>{shape}</body></html>", max_chars=10_000
        )
        assert "SECRET" not in page.text, shape
    assert extract_html(
        f"<html><body><p>{LONG}</p><div hidden/>SECRET</div></body></html>", max_chars=10_000
    ).hidden_chars == len("SECRET")
    kept = read(f"<p>before<br/>middle<img src='x.png'/>after {LONG}</p>")
    assert "before" in kept and "middle" in kept and "after" in kept


def test_malformed_markup_never_raises() -> None:
    for broken in ("<", "<<<>>>", "<a href=", "</p></div></x>", "<p>" * 5000, "&#x110000;&bogus;"):
        extract_html(broken, max_chars=1000)


def test_nul_bytes_are_removed_and_the_text_is_cut_at_a_block_boundary() -> None:
    page = extract_html(
        "<body><p>a\x00b</p>" + "".join(f"<p>block {n} {LONG}</p>" for n in range(30)),
        max_chars=1000,
    )

    assert "\x00" not in page.text
    assert len(page.text) <= 1000
    assert page.text.rstrip().endswith("word")  # cut between blocks, not through a word


def test_plain_text_and_markdown_keep_their_text() -> None:
    page = extract_plain("# Notes\n\nSome body.\x00\n", max_chars=1000)

    assert (page.title, page.text, page.links) == ("Notes", "# Notes\n\nSome body.", ())
    assert extract_plain("no heading here", max_chars=1000).title is None


# --- decoding -------------------------------------------------------------------------------------


def test_decode_uses_ordinary_declared_charsets_and_ignores_the_rest() -> None:
    assert (
        decode_body("caf\u00e9".encode("latin-1"), "text/html; charset=ISO-8859-1") == "caf\u00e9"
    )
    assert decode_body("caf\u00e9".encode(), "text/html") == "caf\u00e9"
    assert decode_body(b"\xef\xbb\xbfhi", "text/html") == "hi"  # BOM dropped
    # Not text encodings: rot13 and utf-7 are not honoured (utf-7 can smuggle markup).
    assert decode_body(b"abc", "text/html; charset=rot13") == "abc"
    assert decode_body(b"+ADw-script+AD4-", "text/html; charset=utf-7") == "+ADw-script+AD4-"
    assert decode_body(b"a\xffb", "text/html") == "a\ufffdb"
    assert decode_body(b"x", "text/html; charset=nonsense") == "x"


# --- robots.txt (RFC 9309) ------------------------------------------------------------------------


def test_longest_match_wins_and_allow_wins_a_tie() -> None:
    rules = parse_robots(
        "User-agent: *\nDisallow: /a\nAllow: /a/b\nDisallow: /a/b/c\nDisallow: /t\nAllow: /t\n"
    )

    assert not rules.allowed("/a")
    assert rules.allowed("/a/b")
    assert not rules.allowed("/a/b/c")
    assert rules.allowed("/a/b/d")
    assert rules.allowed("/t")  # equal length: Allow wins
    assert rules.allowed("/other")


def test_wildcards_end_anchors_and_queries() -> None:
    rules = parse_robots("User-agent: *\nDisallow: /*/draft\nDisallow: /*.json$\nDisallow: /q?x=*")

    assert not rules.allowed("/docs/draft")
    assert not rules.allowed("/docs/a/draft/b")
    assert not rules.allowed("/data.json")
    assert rules.allowed("/data.json5")
    assert rules.allowed("/data.json/x")
    assert not rules.allowed("/q?x=1")
    assert rules.allowed("/q?y=1")


def test_an_empty_disallow_allows_everything_and_no_group_means_no_rules() -> None:
    assert parse_robots("User-agent: *\nDisallow:\n").allowed("/anything")
    assert parse_robots("").allowed("/anything")
    assert parse_robots("User-agent: otherbot\nDisallow: /\n").allowed("/anything")
    assert ALLOW_ALL.allowed("/x")
    assert not DISALLOW_ALL.allowed("/x")


def test_the_most_specific_group_is_used_and_groups_with_shared_agents_merge() -> None:
    rules = parse_robots(
        "User-agent: *\nDisallow: /\n\n"
        "User-agent: otherbot\nUser-agent: JohnAI\nDisallow: /secret\n"
        "User-agent: johnai\nCrawl-delay: 3\n"
    )

    assert rules.allowed("/public")
    assert not rules.allowed("/secret/x")
    assert rules.crawl_delay_s == 3.0


def test_comments_junk_and_pathological_patterns_are_harmless() -> None:
    body = (
        "User-agent: *  # everyone\nDisallow: /a # comment\nthis line has no colon\n"
        "Crawl-delay: soon\nDisallow: /" + "x" * 2000 + "\n"
    )

    rules = parse_robots(body)

    assert not rules.allowed("/a/b")
    assert rules.allowed("/b")
    assert rules.crawl_delay_s is None
    assert not rules.allowed("/" + "x" * 2000)  # the over-long rule is cut, not ignored


def test_percent_encoding_is_compared_in_normal_form() -> None:
    rules = parse_robots("User-agent: *\nDisallow: /caf\u00e9\nDisallow: /a%2Fb")

    assert not rules.allowed("/caf%C3%A9/menu")
    assert not rules.allowed("/a%2Fb")


def test_a_pattern_with_many_wildcards_cannot_stall_the_crawler() -> None:
    # As a regular expression this took 110 s at six wildcards and froze the event loop.
    rules = parse_robots("User-agent: *\nDisallow: /a*a*a*a*a*a*b\nDisallow: /x*x*x*x*x*x*x*x$")
    path = "/" + "a" * 200

    started = time.perf_counter()
    for _ in range(20):
        assert rules.allowed(path)
        assert not rules.allowed("/" + "x" * 5000)
    elapsed = time.perf_counter() - started

    assert elapsed < 0.1
    assert not rules.allowed("/aaaaaaab")  # and the rule still works when it does match


def test_the_glob_matcher_agrees_with_the_rfc_on_edge_shapes() -> None:
    rules = parse_robots(
        "User-agent: *\nDisallow: /a*b*c\nDisallow: /e*$\nDisallow: /f$\nDisallow: /g*h$"
    )

    assert not rules.allowed("/axxbyyc") and not rules.allowed("/abc/more")
    assert rules.allowed("/acb") and rules.allowed("/ab")
    assert not rules.allowed("/e") and not rules.allowed("/eanything")
    assert not rules.allowed("/f") and rules.allowed("/f/")
    assert not rules.allowed("/gxh") and rules.allowed("/gxhx")
    assert rules.allowed("/h" + "x" * 5000)


def test_hidden_text_is_counted_but_script_and_visible_text_are_not() -> None:
    page = extract_html(
        "<body><p>shown</p><div hidden>12345<span>678</span></div><!-- ab -->"
        "<script>var ignored = 1;</script><p>shown too</p></body>",
        max_chars=1000,
    )

    assert page.hidden_chars == len("12345") + len("678") + len("ab")
    assert extract_html("<p>all visible</p>", max_chars=1000).hidden_chars == 0


def test_a_disallow_with_too_many_wildcards_fails_closed_as_a_prefix() -> None:
    stars = "*a" * 12  # twelve wildcards, over the limit of eight
    rules = parse_robots(
        f"User-agent: *\nDisallow: /private/{stars}b\n"
        f"Allow: /open/{stars}b\nDisallow: /{'z' * 600}\n"
    )

    assert not rules.allowed("/private/anything")  # was fetchable when the rule was dropped
    assert not rules.allowed("/" + "z" * 700)  # over-long Disallow is cut, not ignored
    # A pattern that opens with a wildcard has an empty prefix: it closes the whole site.
    assert not parse_robots("User-agent: *\nDisallow: " + "*a" * 50).allowed("/anything")
    assert rules.allowed("/public")
    assert rules.allowed("/open/page")  # an over-wildcarded Allow may still be ignored
    # Runs of stars count once: this is two wildcards, an ordinary rule.
    ordinary = parse_robots("User-agent: *\nDisallow: /a" + "*" * 30 + "b" + "*" * 30 + "c")
    assert not ordinary.allowed("/a1b2c") and ordinary.allowed("/a1c")
