"""Address rules for registered web sites (D5.7, AD-26): pure functions, no network.

Two jobs. `parse_site_url` validates what the owner types when registering a site and returns a
normalised `SiteTarget`; every refusal is a `SiteUrlRefused` with a closed `reason` and a fixed,
content-free message (the owner's text is never echoed back into a chat reply). `canonical_page_url`
and `resolve_page_url` canonicalise the addresses the crawler meets inside fetched pages, where a
bad address is simply not followed.

What is refused, and why:

* anything but `https` (`http` only when the command line asks for it; chat cannot);
* user names and passwords in the address (credentials end up in logs and referrers);
* IP literals in every notation a resolver accepts (dotted, decimal, hex, octal, IPv6), `localhost`,
  single-label names and private-use suffixes (`.local`, `.internal`, `.lan`, `.home.arpa`, ...):
  a registered site must be a public name, so the machine cannot be pointed at the local network;
* ports other than the scheme's own (443 for https, 80 for http);
* query strings in the registered address (a site is a place, not a search result);
* a host whose label mixes scripts (Latin and Cyrillic in one label is the classic homoglyph
  attack). A name that is wholly in one non-Latin script is accepted but flagged: the proposal
  shows the punycode form (`xn--...`), which is what the owner is really approving.

A name that passes here can still resolve to a private address (DNS is outside a pure function);
the fetcher checks every resolved address again before it connects (`pa.web.crawl`).
"""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit

from pa.core.results import ErrorCategory, PaError

MAX_URL_CHARS = 2048
MAX_PREFIXES = 8
MAX_PREFIX_CHARS = 200
MAX_REF_CHARS = 256  # TextItem.source_ref
MAX_QUERY_FIELDS = 16
_MAX_HOST_CHARS = 253
_MAX_LABEL_CHARS = 63

_PATH_SAFE = "!$&'()*+,;=:@-._~"
_ASCII_LABEL = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?")
_SCHEME = re.compile(r"([A-Za-z][A-Za-z0-9+.\-]*)://")
# `javascript:`, `mailto:`, `data:` ... but not `example.org:8080`.
_OPAQUE_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*:(?!\d+(?:/|$))")
_HEX_LABEL = re.compile(r"0x[0-9a-f]*")
_DOTS = str.maketrans({0x3002: ".", 0xFF0E: ".", 0xFF61: "."})  # ideographic dot forms
_PRIVATE_SUFFIXES = frozenset(
    {
        "localhost",
        "local",
        "localdomain",
        "internal",
        "lan",
        "home",
        "corp",
        "intranet",
        "private",
        "onion",
        "arpa",
        "invalid",
    }
)
# Scripts that legitimately share a label (Japanese and Korean writing systems).
_COMPATIBLE_SCRIPTS = (
    frozenset({"HAN", "HIRAGANA", "KATAKANA"}),
    frozenset({"HAN", "HANGUL"}),
)
# Query parameters that identify a visit, not a page. Dropped from every fetched address so the
# same page is not indexed once per campaign.
_TRACKING_EXACT = frozenset(
    {
        "fbclid",
        "gclid",
        "gclsrc",
        "dclid",
        "msclkid",
        "yclid",
        "igshid",
        "mc_cid",
        "mc_eid",
        "mkt_tok",
        "vero_id",
        "ref",
        "ref_src",
        "ref_url",
        "_hsenc",
        "_hsmi",
        "_ga",
        "_gl",
        "sid",
        "phpsessid",
        "jsessionid",
        "wt.mc_id",
        "oly_enc_id",
        "oly_anon_id",
        "s_cid",
    }
)
_TRACKING_PREFIXES = ("utm_", "pk_", "mtm_", "hsa_")


class UrlRefusal(StrEnum):
    EMPTY = "empty"
    TOO_LONG = "too_long"
    BAD_CHARACTERS = "bad_characters"
    NOT_HTTPS = "not_https"
    HTTP_NOT_ALLOWED = "http_not_allowed"
    CREDENTIALS = "credentials"
    IP_LITERAL = "ip_literal"
    PRIVATE_NAME = "private_name"
    ODD_PORT = "odd_port"
    BAD_HOST = "bad_host"
    MIXED_SCRIPT = "mixed_script"
    HAS_QUERY = "has_query"
    BAD_PATH = "bad_path"
    BAD_PREFIX = "bad_prefix"
    TOO_MANY_PREFIXES = "too_many_prefixes"


_MESSAGES: dict[UrlRefusal, str] = {
    UrlRefusal.EMPTY: "No address was given.",
    UrlRefusal.TOO_LONG: "The address is too long.",
    UrlRefusal.BAD_CHARACTERS: "The address contains spaces, control or invisible characters.",
    UrlRefusal.NOT_HTTPS: "Only https addresses can be registered.",
    UrlRefusal.HTTP_NOT_ALLOWED: (
        "Only https addresses can be registered here. Plain http needs --allow-http on the "
        "command line."
    ),
    UrlRefusal.CREDENTIALS: "An address with a user name or password is not accepted.",
    UrlRefusal.IP_LITERAL: "IP addresses are not accepted; give the site's public name.",
    UrlRefusal.PRIVATE_NAME: "That name is local or private, so it cannot be a trusted site.",
    UrlRefusal.ODD_PORT: "Only the standard port of the scheme is accepted (443 for https).",
    UrlRefusal.BAD_HOST: "That is not a valid site name.",
    UrlRefusal.MIXED_SCRIPT: (
        "The site name mixes alphabets in one word, which is how look-alike names are made. "
        "It is refused."
    ),
    UrlRefusal.HAS_QUERY: "Register the site's address without a query string (after the ?).",
    UrlRefusal.BAD_PATH: "The path in the address is not valid.",
    UrlRefusal.BAD_PREFIX: "A path prefix must be a plain path such as /docs.",
    UrlRefusal.TOO_MANY_PREFIXES: f"At most {MAX_PREFIXES} path prefixes per site.",
}


class SiteUrlRefused(PaError):
    """An address that cannot be registered. `reason` is closed; the message never echoes input."""

    def __init__(self, reason: UrlRefusal) -> None:
        super().__init__(ErrorCategory.INVALID_INPUT, _MESSAGES[reason])
        self.reason = reason


@dataclass(frozen=True, slots=True)
class HostName:
    """A validated public host name. `ascii` (A-labels) is the identity used everywhere;
    `display` is the Unicode form the owner would read. `is_idn` is true when they differ."""

    ascii: str
    display: str

    @property
    def is_idn(self) -> bool:
        return self.ascii != self.display


@dataclass(frozen=True, slots=True)
class SiteTarget:
    """A validated registration request. `prefixes` are normalised, without trailing slash
    (`/` alone means the whole site), and every crawled path must lie under one of them."""

    scheme: str
    host: HostName
    start_path: str
    prefixes: tuple[str, ...]

    @property
    def start_url(self) -> str:
        return f"{self.scheme}://{self.host.ascii}{self.start_path}"


@dataclass(frozen=True, slots=True)
class PageUrl:
    """A canonical page address: lower-case ASCII host, default port, normalised path, tracking
    parameters dropped and the rest sorted, no fragment."""

    scheme: str
    host: str
    path: str
    query: str

    @property
    def url(self) -> str:
        return f"{self.scheme}://{self.host}{self.path}" + (f"?{self.query}" if self.query else "")

    @property
    def ref(self) -> str:
        """The page's identity inside the index: host, path and query, no scheme."""
        return f"{self.host}{self.path}" + (f"?{self.query}" if self.query else "")


# --- host names ----------------------------------------------------------------------------------


def _script_of(char: str) -> str | None:
    """The script a letter belongs to, or None for digits, hyphens and combining marks."""
    category = unicodedata.category(char)
    if category in ("Nd", "Mn", "Mc") or char == "-":
        return None
    name = unicodedata.name(char, "")
    if name.startswith("CJK"):
        return "HAN"
    return name.split(" ", 1)[0] if name else "UNKNOWN"


def _check_unicode_label(label: str) -> None:
    if label.startswith("-") or label.endswith("-"):
        raise SiteUrlRefused(UrlRefusal.BAD_HOST)
    scripts: set[str] = set()
    for index, char in enumerate(label):
        category = unicodedata.category(char)
        if char != "-" and category not in {"Ll", "Lo", "Lm", "Mn", "Mc", "Nd"}:
            raise SiteUrlRefused(UrlRefusal.BAD_HOST)
        if index == 0 and category in {"Mn", "Mc"}:
            raise SiteUrlRefused(UrlRefusal.BAD_HOST)
        if (script := _script_of(char)) is not None:
            scripts.add(script)
    if len(scripts) > 1 and not any(scripts <= group for group in _COMPATIBLE_SCRIPTS):
        raise SiteUrlRefused(UrlRefusal.MIXED_SCRIPT)


def _punycode(label: str) -> str:
    try:
        return "xn--" + label.encode("punycode").decode("ascii")
    except UnicodeError:
        raise SiteUrlRefused(UrlRefusal.BAD_HOST) from None


def normalise_host(raw: str) -> HostName:
    """Validate a host name and return its A-label form and its Unicode form.

    Raises `SiteUrlRefused`. IP literals are recognised before any label rule, in every notation
    (`127.0.0.1`, `2130706433`, `0x7f.1`, `[::1]`): a TLD is never numeric or hexadecimal.
    """
    text = unicodedata.normalize("NFKC", raw).translate(_DOTS).lower()
    if text.endswith("."):
        text = text[:-1]
    if not text:
        raise SiteUrlRefused(UrlRefusal.EMPTY)
    if text.startswith("["):
        raise SiteUrlRefused(UrlRefusal.IP_LITERAL)
    try:
        ipaddress.ip_address(text)
    except ValueError:
        pass
    else:
        raise SiteUrlRefused(UrlRefusal.IP_LITERAL)
    labels = text.split(".")
    last = labels[-1]
    if last.isdigit() or _HEX_LABEL.fullmatch(last):
        raise SiteUrlRefused(UrlRefusal.IP_LITERAL)
    if len(labels) < 2 or labels[-1] in _PRIVATE_SUFFIXES:
        raise SiteUrlRefused(UrlRefusal.PRIVATE_NAME)
    ascii_labels: list[str] = []
    display_labels: list[str] = []
    for label in labels:
        if not label or len(label) > _MAX_LABEL_CHARS:
            raise SiteUrlRefused(UrlRefusal.BAD_HOST)
        if label.isascii():
            if not _ASCII_LABEL.fullmatch(label):
                raise SiteUrlRefused(UrlRefusal.BAD_HOST)
            if label.startswith("xn--"):
                try:
                    decoded = label[4:].encode("ascii").decode("punycode")
                except UnicodeError:
                    raise SiteUrlRefused(UrlRefusal.BAD_HOST) from None
                if (
                    not decoded
                    or decoded.isascii()
                    or unicodedata.normalize("NFKC", decoded).lower() != decoded
                    or decoded.encode("punycode").decode("ascii") != label[4:]
                ):
                    raise SiteUrlRefused(UrlRefusal.BAD_HOST)
                _check_unicode_label(decoded)
                ascii_labels.append(label)
                display_labels.append(decoded)
                continue
            if label[2:4] == "--":
                raise SiteUrlRefused(UrlRefusal.BAD_HOST)
            ascii_labels.append(label)
            display_labels.append(label)
        else:
            _check_unicode_label(label)
            encoded = _punycode(label)
            if len(encoded) > _MAX_LABEL_CHARS:
                raise SiteUrlRefused(UrlRefusal.BAD_HOST)
            ascii_labels.append(encoded)
            display_labels.append(label)
    ascii_host = ".".join(ascii_labels)
    if len(ascii_host) > _MAX_HOST_CHARS:
        raise SiteUrlRefused(UrlRefusal.BAD_HOST)
    tld = ascii_labels[-1]
    if not (tld.isalpha() or tld.startswith("xn--")):
        raise SiteUrlRefused(UrlRefusal.BAD_HOST)
    return HostName(ascii=ascii_host, display=".".join(display_labels))


# --- paths ---------------------------------------------------------------------------------------


def normalise_path(path: str) -> str:
    """Resolve dot segments and escapes so a prefix check cannot be walked around.

    Each raw segment is percent-decoded and re-encoded on its own, so `%2e%2e` is a dot segment
    and `%2F` stays inside one segment instead of becoming a separator. Empty segments collapse,
    a trailing slash is kept. Raises `SiteUrlRefused(BAD_PATH)` on control characters, a
    backslash, a NUL, bad UTF-8 or a stray `%`.
    """
    if not path.startswith("/"):
        path = "/" + path
    stack: list[str] = []
    segments = path.split("/")
    for segment in segments[1:]:
        if re.search(r"%(?![0-9A-Fa-f]{2})", segment):
            raise SiteUrlRefused(UrlRefusal.BAD_PATH)
        try:
            decoded = unquote(segment, errors="strict")
        except UnicodeDecodeError:
            raise SiteUrlRefused(UrlRefusal.BAD_PATH) from None
        if "\\" in decoded or any(unicodedata.category(c).startswith("C") for c in decoded):
            raise SiteUrlRefused(UrlRefusal.BAD_PATH)
        if decoded == "":
            continue
        if decoded == ".":
            continue
        if decoded == "..":
            if stack:
                stack.pop()
            continue
        stack.append(quote(decoded, safe=_PATH_SAFE))
    last = segments[-1]
    trailing = last == "" or unquote(last) in (".", "..")
    result = "/" + "/".join(stack)
    return result + "/" if trailing and stack else result


def _normalise_prefix(raw: str) -> str:
    text = raw.strip()
    if (
        not text
        or len(text) > MAX_PREFIX_CHARS
        or any(mark in text for mark in ("?", "#", "://"))
        or text.startswith("//")
    ):
        raise SiteUrlRefused(UrlRefusal.BAD_PREFIX)
    try:
        path = normalise_path(text)
    except SiteUrlRefused:
        raise SiteUrlRefused(UrlRefusal.BAD_PREFIX) from None
    return "/" if path == "/" else path.rstrip("/")


def path_in_prefixes(path: str, prefixes: tuple[str, ...]) -> bool:
    """True when `path` is a prefix itself or lies below it at a segment boundary: `/docs`
    admits `/docs` and `/docs/a` but not `/docsx`."""
    return any(
        prefix == "/" or path == prefix or path.startswith(prefix + "/") for prefix in prefixes
    )


def _minimal_prefixes(prefixes: list[str]) -> tuple[str, ...]:
    unique = list(dict.fromkeys(prefixes))
    if "/" in unique:
        return ("/",)
    return tuple(p for p in unique if not any(o != p and path_in_prefixes(p, (o,)) for o in unique))


# --- registration --------------------------------------------------------------------------------


def parse_site_url(
    raw: str, *, allow_http: bool = False, paths: tuple[str, ...] | list[str] = ()
) -> SiteTarget:
    """Validate a site address typed by the owner (and optional extra path prefixes).

    A bare `example.org/docs` means https. The registered prefixes are the start path (its
    directory-less form: `/docs/` becomes `/docs`) plus every `paths` entry; a prefix that lies
    under another is dropped.
    """
    text = raw.strip()
    if not text:
        raise SiteUrlRefused(UrlRefusal.EMPTY)
    if len(text) > MAX_URL_CHARS:
        raise SiteUrlRefused(UrlRefusal.TOO_LONG)
    for char in text:
        if char.isspace() or char == "\\" or unicodedata.category(char).startswith("C"):
            raise SiteUrlRefused(UrlRefusal.BAD_CHARACTERS)
    match = _SCHEME.match(text)
    if match:
        scheme = match.group(1).lower()
        rest = text[match.end() :]
    elif text.startswith("//") or _OPAQUE_SCHEME.match(text):
        raise SiteUrlRefused(UrlRefusal.NOT_HTTPS)
    else:
        scheme, rest = "https", text
    if scheme == "http":
        if not allow_http:
            raise SiteUrlRefused(UrlRefusal.HTTP_NOT_ALLOWED)
    elif scheme != "https":
        raise SiteUrlRefused(UrlRefusal.NOT_HTTPS)

    authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
    tail = rest[len(authority) :]
    if "@" in authority:
        raise SiteUrlRefused(UrlRefusal.CREDENTIALS)
    if authority.startswith("["):
        raise SiteUrlRefused(UrlRefusal.IP_LITERAL)
    if authority.count(":") > 1:
        raise SiteUrlRefused(UrlRefusal.BAD_HOST)
    host_text, _, port_text = authority.partition(":")
    if port_text:
        standard = 443 if scheme == "https" else 80
        if not (port_text.isascii() and port_text.isdigit() and len(port_text) <= 5):
            raise SiteUrlRefused(UrlRefusal.ODD_PORT)
        if int(port_text) != standard:
            raise SiteUrlRefused(UrlRefusal.ODD_PORT)
    host = normalise_host(host_text)

    tail = tail.partition("#")[0]
    path_text, question, query = tail.partition("?")
    if question and query:
        raise SiteUrlRefused(UrlRefusal.HAS_QUERY)
    start = normalise_path(path_text or "/")
    extras = list(paths)
    if len(extras) > MAX_PREFIXES:
        raise SiteUrlRefused(UrlRefusal.TOO_MANY_PREFIXES)
    default = "/" if start == "/" else start.rstrip("/")
    prefixes = _minimal_prefixes([default, *(_normalise_prefix(p) for p in extras)])
    if len(prefixes) > MAX_PREFIXES:
        raise SiteUrlRefused(UrlRefusal.TOO_MANY_PREFIXES)
    return SiteTarget(scheme=scheme, host=host, start_path=start, prefixes=prefixes)


def parse_host_argument(raw: str) -> str:
    """The host named in `/sites remove <host>`: a bare name (or an address, whose host is taken),
    validated and returned in A-label form. Raises `SiteUrlRefused`."""
    text = raw.strip()
    if "/" in text or "://" in text:
        return parse_site_url(text, allow_http=True).host.ascii
    if any(char.isspace() or unicodedata.category(char).startswith("C") for char in text):
        raise SiteUrlRefused(UrlRefusal.BAD_CHARACTERS)
    return normalise_host(text).ascii


_EDGE_PUNCTUATION = "\"'()<>[]{}.,;:!?"
# A label excludes the dot, so a dotted name can be split into labels only one way. With the dot
# in the label class (`[^\s/@:?#]+(?:\.[^\s/@:?#]+)+`) a run of dots followed by a character that
# ends the match backtracked exponentially (26 dots and a `#` took ten seconds).
_ADDRESS_TOKEN = re.compile(r"[^\s/@:?#.]+(?:\.[^\s/@:?#.]+)+(?::\d{1,5})?(?:/\S*)?")
_ALPHA_TLD = re.compile(r"[^\W\d_]{2,24}")
MAX_ADDRESSES_IN_TEXT = 4
MAX_BARE_ADDRESS_CHARS = 300  # a bare name and path; a scheme-led address may be up to 2,048


def addresses_in(text: str) -> tuple[str, ...]:
    """The web addresses the owner typed in one message, in order and without repeats: words that
    start with a scheme (`https://...`) and bare names that end in a dotted name with a letters-only
    last label (`docs.example.org/guide`). An e-mail address is not one. This only *finds* what
    the owner wrote, so that code, not a model, chooses the URL of an `add_site` request;
    `parse_site_url` still judges every candidate. At most `MAX_ADDRESSES_IN_TEXT` are returned."""
    found: dict[str, None] = {}
    for word in text.split():
        token = word.strip(_EDGE_PUNCTUATION)
        if not token or "@" in token or len(token) > MAX_URL_CHARS:
            continue
        if _SCHEME.match(token):
            found.setdefault(token)
        elif len(token) <= MAX_BARE_ADDRESS_CHARS and _ADDRESS_TOKEN.fullmatch(token):
            authority = re.split(r"[/?#]", token, maxsplit=1)[0].partition(":")[0]
            if _ALPHA_TLD.fullmatch(authority.rsplit(".", 1)[1]):
                found.setdefault(token)
        if len(found) >= MAX_ADDRESSES_IN_TEXT:
            break
    return tuple(found)


# --- addresses met while crawling ----------------------------------------------------------------


def _is_tracking(name: str) -> bool:
    lowered = name.lower()
    return lowered in _TRACKING_EXACT or lowered.startswith(_TRACKING_PREFIXES)


def canonical_page_url(url: str) -> PageUrl | None:
    """The canonical form of an absolute http(s) address, or None when it is not a page this index
    could ever hold (another scheme, credentials, an odd port, a private or IP host, an unusable
    path, or an identity longer than a source reference)."""
    if len(url) > MAX_URL_CHARS or any(
        char.isspace() or char == "\\" or unicodedata.category(char).startswith("C") for char in url
    ):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or "@" in parts.netloc or not parts.netloc:
        return None
    host_text, _, port_text = parts.netloc.partition(":")
    if parts.netloc.count(":") > 1:
        return None
    if port_text and port_text != str(443 if scheme == "https" else 80):
        return None
    try:
        host = normalise_host(host_text)
        path = normalise_path(parts.path or "/")
    except SiteUrlRefused:
        return None
    try:
        pairs = parse_qsl(
            parts.query, keep_blank_values=True, max_num_fields=MAX_QUERY_FIELDS, errors="strict"
        )
    except ValueError:
        return None
    kept = sorted((k, v) for k, v in pairs if not _is_tracking(k))
    query = urlencode(kept, quote_via=quote, safe="")
    page = PageUrl(scheme=scheme, host=host.ascii, path=path, query=query)
    return page if len(page.ref) <= MAX_REF_CHARS else None


def resolve_page_url(base: PageUrl, href: str) -> PageUrl | None:
    """Resolve a link found on `base` and canonicalise it. A `<base>` element is deliberately not
    consulted: a page cannot rebase the links of the page that carries it."""
    target = href.strip()
    if not target or target.startswith("#") or len(target) > MAX_URL_CHARS:
        return None
    if any(unicodedata.category(char).startswith("C") for char in target):
        return None
    try:
        joined = urljoin(base.url, target)
    except ValueError:
        return None
    return canonical_page_url(joined)
