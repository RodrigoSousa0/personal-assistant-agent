"""`john task export`: one task and its follow-through trail as a single HTML file the owner can
keep or show (SF-c idea 5).

The page is built from `trail_to_json`, so the minimal-replies setting already holds (quotes and
labels are null there) and no nonce, token, full hash or body is in it. Every value is escaped; the
page has no script, no external URL and says so in a Content-Security-Policy that allows nothing
but its own inline style.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Mapping
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import Any

from pa.core.results import ErrorCategory, PaError

__all__ = ["HASH_DIGITS", "render_proof_html", "write_proof"]

HASH_DIGITS = 6
_HIDDEN = "hidden (minimal replies)"
_CSS = (
    "body{font:16px/1.5 system-ui,sans-serif;max-width:50rem;margin:2rem auto;padding:0 1rem;"
    "color:#1b1b1b}h1,h2{line-height:1.2}table{border-collapse:collapse;width:100%}"
    "th,td{border:1px solid #bbb;padding:.3rem .5rem;text-align:left;vertical-align:top}"
    "blockquote{margin:.5rem 0;padding-left:.8rem;border-left:4px solid #bbb}"
    "code{font-family:ui-monospace,monospace}footer{margin-top:2rem;color:#555}"
)
# Closed words for the closure predicates; an unknown value is shown as the code it is.
_AWAITING = {
    "booking_confirmation": "a booking confirmation arrives",
    "payment_match": "a payment matches",
    "calendar_readback": "the calendar shows it",
    "submission_receipt": "a submission receipt arrives",
    "owner_verified": "you say it is done",
}


def _e(value: object) -> str:
    return escape("" if value is None else str(value), quote=True)


def _short_hash(value: object) -> str:
    """The first `HASH_DIGITS` hex digits of a `sha256:<hex>…` value; empty when erased."""
    if not isinstance(value, str) or not value:
        return ""
    return value.partition(":")[2][:HASH_DIGITS]


def _outcome(entries: list[Mapping[str, Any]], action: Mapping[str, Any]) -> str:
    """What became of one action, from its own state and the dispatch and receipt entries that name
    the same action ID."""
    parts = [str(action.get("state"))]
    for entry in entries:
        if entry.get("action_id") != action.get("action_id"):
            continue
        if entry.get("kind") == "dispatch":
            parts.append(f"dispatch {entry.get('outcome')}")
        elif entry.get("kind") == "receipt":
            parts.append(f"receipt {entry.get('phase')}")
    return ", ".join(parts)


def _details(entry: Mapping[str, Any]) -> str:
    rest = {k: v for k, v in entry.items() if k not in {"kind", "at", "quote"} and v is not None}
    if "payload_hash" in rest:
        rest["payload_hash"] = _short_hash(rest["payload_hash"])
    return "; ".join(f"{k}: {v}" for k, v in rest.items())


def render_proof_html(
    *, title: str, trail: Mapping[str, Any], exported_at: datetime, version: str
) -> str:
    """The proof page. `title` is "" when minimal replies hide it; `trail` is `trail_to_json`'s
    document (an `awaiting` key from the task trail is shown when present)."""
    entries: list[Mapping[str, Any]] = list(trail.get("entries") or [])
    awaiting = trail.get("awaiting")
    awaiting_text = "" if not awaiting else _AWAITING.get(str(awaiting), str(awaiting))
    quotes = [e for e in entries if e.get("kind") == "source"]
    actions = [e for e in entries if e.get("kind") == "action"]
    out = [
        "<!doctype html>",
        '<html lang="en"><head><meta charset="utf-8">',
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        "style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'\">",
        f"<title>{_e(title or 'Task')}</title><style>{_CSS}</style></head><body>",
        f"<h1>{_e(title) if title else _HIDDEN}</h1>",
        "<dl>",
        f"<dt>Kind</dt><dd>{_e(trail.get('kind'))}</dd>",
        f"<dt>State</dt><dd>{_e(trail.get('state'))}</dd>",
        f"<dt>Closes when</dt><dd>{_e(awaiting_text) or '&ndash;'}</dd>",
        f"<dt>Task</dt><dd><code>{_e(trail.get('id'))}</code></dd>",
        "</dl>",
        "<h2>Where it came from</h2>",
    ]
    for quote in quotes:
        text = quote.get("quote")
        out.append(
            f"<blockquote>{_e(text) if text else _HIDDEN}"
            f"<br><small>{_e(quote.get('provider'))}, {_e(quote.get('at'))}</small></blockquote>"
        )
    if not quotes:
        out.append("<p>No source message is recorded.</p>")
    out.append("<h2>What John did</h2>")
    if actions:
        out.append(
            "<table><tr><th>Action</th><th>Change</th><th>Outcome</th><th>Time (UTC)</th></tr>"
        )
        for action in actions:
            out.append(
                f"<tr><td>{_e(action.get('capability'))}<br><code>{_e(action.get('action_id'))}"
                f"</code></td><td><code>{_e(_short_hash(action.get('payload_hash')))}</code></td>"
                f"<td>{_e(_outcome(entries, action))}</td><td>{_e(action.get('at'))}</td></tr>"
            )
        out.append("</table>")
    else:
        out.append("<p>No action was proposed.</p>")
    out.append("<h2>Full trail</h2><ol>")
    for entry in entries:
        out.append(
            f"<li><strong>{_e(entry.get('kind'))}</strong> {_e(entry.get('at'))}"
            f"<br>{_e(_details(entry))}</li>"
        )
    out.append("</ol>")
    if trail.get("omitted"):
        out.append(f"<p>{_e(trail['omitted'])} older entries are not shown.</p>")
    stamp = exported_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
    out.append(f"<footer>Exported {_e(stamp)} by John {_e(version)}.</footer></body></html>\n")
    return "\n".join(out)


def write_proof(target: Path, page: str, *, force: bool) -> None:
    """Write `page` to `target` through a temporary file in the same folder and `Path.replace`, so a
    crash never leaves half a page. A link is never written through, even with `force`; an
    existing file is replaced only with `force`. No system error text (it names paths) is kept.

    shortcut: the exists check and the replace are two steps, so a file that appears between them
    is replaced; this is one owner's command line, not a shared folder."""
    if target.is_symlink():
        raise PaError(ErrorCategory.INVALID_INPUT, "that path is a link; choose a file name")
    if target.exists() and not force:
        raise PaError(
            ErrorCategory.INVALID_INPUT, "that file already exists, so nothing was written"
        )
    temp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(page)
        temp.replace(target)
    except OSError:
        with contextlib.suppress(OSError):
            temp.unlink()
        raise PaError(ErrorCategory.INVALID_INPUT, "the file could not be written") from None
