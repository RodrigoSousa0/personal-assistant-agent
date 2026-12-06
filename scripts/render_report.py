"""Render a report's HTML to its PDF: a developer script, not the suite.

    uv run python scripts/render_report.py                                 # implementation report
    uv run python scripts/render_report.py docs/john-ai-report-2.5.0.html  # three-page report

The HTML is the source; the PDF goes next to it. Printed with Playwright on the installed Edge
(`channel="msedge"`), A4 from the CSS, backgrounds on, a footer with the page title and page
numbers. Before printing, each screenshot is re-encoded in the page as a JPEG (long side at most
820 px, quality 0.45): the PNGs in docs/images stay the source, and the PDF has to stay within the
repository's 500 KB large-file hook. The script refuses (exit 1) when the PDF is over that limit.
"""

from __future__ import annotations

import math
import sys
from html import escape as html_escape
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
DEFAULT = ROOT / "docs" / "john-ai-implementation-v2.5.0.html"
MAX_KB = 500  # pre-commit check-added-large-files: ceil(bytes / 1024) must not exceed this
FOOTER = (
    '<div style="width:100%;font-family:Bahnschrift,Arial,sans-serif;font-size:7pt;'
    "letter-spacing:.12em;color:#4d5d68;padding:0 16mm;display:flex;"
    'justify-content:space-between"><span>{label}</span>'
    '<span><span class="pageNumber"></span> / <span class="totalPages"></span></span></div>'
)
REENCODE = """() => { for (const im of document.images) {
  const k = Math.min(1, 820 / Math.max(im.naturalWidth, im.naturalHeight));
  const c = document.createElement('canvas');
  c.width = im.naturalWidth * k; c.height = im.naturalHeight * k;
  const x = c.getContext('2d'); x.fillStyle = '#fff'; x.fillRect(0, 0, c.width, c.height);
  x.drawImage(im, 0, 0, c.width, c.height); im.src = c.toDataURL('image/jpeg', 0.45); } }"""


def render(html: Path) -> Path:
    pdf = html.with_suffix(".pdf")
    with sync_playwright() as p:
        # File access lets the page read its own screenshots back from a canvas.
        browser = p.chromium.launch(channel="msedge", args=["--allow-file-access-from-files"])
        page = browser.new_page()
        page.goto(html.resolve().as_uri())
        page.wait_for_load_state("networkidle")
        page.evaluate(REENCODE)
        page.wait_for_timeout(500)
        page.pdf(
            path=str(pdf),
            prefer_css_page_size=True,
            print_background=True,
            display_header_footer=True,
            header_template="<span></span>",
            footer_template=FOOTER.format(label=html_escape(page.title().upper())),
        )
        browser.close()
    return pdf


def main() -> int:
    html = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT
    pdf = render(html)
    kb = math.ceil(pdf.stat().st_size / 1024)
    sys.stdout.write(f"{pdf.name}: {kb} KB\n")
    if kb > MAX_KB:
        sys.stderr.write(f"over the {MAX_KB} KB limit: shorten the report or drop a screenshot\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
