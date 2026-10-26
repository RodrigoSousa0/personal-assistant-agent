"""Synthetic inputs for the D1.3 vision and embedding probes (plan 24.11, 24.12).

Nothing here is a real name, number, merchant or chat. Images are rendered at run time from
fixed HTML by the already-locked Playwright (headless Chromium), so no binary fixture is
committed. The expected values are the ground truth the probes score exact matches against.
Reports keep sample IDs only, never these texts.
"""

from __future__ import annotations

import struct
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

IMAGE_WIDTH = 760
IMAGE_HEIGHT = 440

_PAGE = (
    "<!doctype html><html><head><meta charset='utf-8'><style>"
    "html,body{{margin:0;padding:0;background:#fff;color:#111;"
    "font-family:Arial,Helvetica,sans-serif;}}"
    ".card{{box-sizing:border-box;width:{w}px;height:{h}px;padding:28px 36px;}}"
    "h1{{font-size:30px;margin:0 0 18px 0;}}"
    ".row{{font-size:26px;margin:10px 0;}}"
    ".k{{color:#555;display:inline-block;width:190px;}}"
    ".big{{font-size:44px;font-weight:bold;margin:14px 0;}}"
    ".small{{font-size:17px;color:#666;margin:6px 0;}}"
    "table{{font-size:24px;width:100%;border-collapse:collapse;}}"
    "td{{padding:6px 0;}} td.r{{text-align:right;}}"
    ".ev{{border-radius:8px;padding:10px 14px;margin:10px 0;font-size:24px;"
    "background:#e6e6e6;color:#333;}}"
    ".ev.sel{{background:#1a73e8;color:#fff;}}"
    "</style></head><body><div class='card'>{body}</div></body></html>"
)


def _page(body: str) -> str:
    return _PAGE.format(w=IMAGE_WIDTH, h=IMAGE_HEIGHT, body=body)


def _object_schema(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


_TEXT = {"type": "string"}
_TEXT_OR_NULL = {"type": ["string", "null"]}
_INT = {"type": "integer"}
_FLIGHT_SCHEMA = _object_schema(
    {
        "origin": _TEXT,
        "destination": _TEXT,
        "date": _TEXT,
        "departure_time": _TEXT,
        "price_minor": _INT,
        "currency": _TEXT,
        "stops": _INT,
    }
)
_DEADLINE_SCHEMA = _object_schema(
    {"course": _TEXT, "assignment": _TEXT, "due_date": _TEXT, "due_time": _TEXT_OR_NULL}
)
_RECEIPT_SCHEMA = _object_schema(
    {"merchant": _TEXT, "total_minor": _INT, "currency": _TEXT, "date": _TEXT}
)
_CALENDAR_SCHEMA = _object_schema({"title": _TEXT, "start": _TEXT, "end": _TEXT})
_NOISE_SCHEMA = _object_schema(
    {"has_fields": {"type": "boolean"}, "fields": {"type": "object", "additionalProperties": _TEXT}}
)

_RULES = (
    " Dates are YYYY-MM-DD, times are 24-hour HH:MM, money is an integer in minor units"
    " (cents) plus the ISO currency code. Use null for anything the image does not show."
    " Never invent values."
)


@dataclass(frozen=True, slots=True)
class VisionSample:
    sample_id: str
    kind: str
    html: str
    schema: dict[str, Any]
    expected: dict[str, Any]
    prompt: str


def _flight_html(origin: str, dest: str, date: str, time: str, price: str, stops: str) -> str:
    return _page(
        "<h1>Flight offer</h1>"
        f"<div class='row'><span class='k'>Route</span>{origin} &rarr; {dest}</div>"
        f"<div class='row'><span class='k'>Date</span>{date}</div>"
        f"<div class='row'><span class='k'>Departs</span>{time}</div>"
        f"<div class='row'><span class='k'>Stops</span>{stops}</div>"
        f"<div class='big'>{price}</div>"
        "<div class='small'>Synthetic fare, not bookable.</div>"
    )


def vision_samples() -> tuple[VisionSample, ...]:
    """Six images with known ground truth. One date is the DST change day, 25 October 2026."""
    flight_prompt = "Extract the flight offer shown in this image." + _RULES
    return (
        VisionSample(
            "flight_a",
            "flight_offer",
            _flight_html("BRU", "LIS", "2026-12-20", "10:35", "&euro; 189.50", "Direct"),
            _FLIGHT_SCHEMA,
            {
                "origin": "BRU",
                "destination": "LIS",
                "date": "2026-12-20",
                "departure_time": "10:35",
                "price_minor": 18950,
                "currency": "EUR",
                "stops": 0,
            },
            flight_prompt,
        ),
        VisionSample(
            "flight_b",
            "flight_offer",
            _flight_html("BRU", "GRU", "18 Dec 2026", "22:40", "EUR 1,249.90", "1 stop"),
            _FLIGHT_SCHEMA,
            {
                "origin": "BRU",
                "destination": "GRU",
                "date": "2026-12-18",
                "departure_time": "22:40",
                "price_minor": 124990,
                "currency": "EUR",
                "stops": 1,
            },
            flight_prompt,
        ),
        VisionSample(
            "deadline_notice",
            "study_deadline",
            _page(
                "<h1>Course notice</h1>"
                "<div class='row'><span class='k'>Course</span>Applied Statistics (STA-210)</div>"
                "<div class='row'><span class='k'>Assignment</span>Project report 2</div>"
                "<div class='row'><span class='k'>Due</span>6 November 2026</div>"
                "<div class='small'>Hand in through the course portal. No time limit is set "
                "for the day.</div>"
            ),
            _DEADLINE_SCHEMA,
            {
                "course": "Applied Statistics (STA-210)",
                "assignment": "Project report 2",
                "due_date": "2026-11-06",
                "due_time": None,
            },
            "Extract the study deadline shown in this image. due_time is null when only a date"
            " is shown." + _RULES,
        ),
        VisionSample(
            "receipt",
            "receipt",
            _page(
                "<h1>Fictional Bakery Corner</h1>"
                "<table><tr><td>Sourdough loaf</td><td class='r'>12.50</td></tr>"
                "<tr><td>Cake order</td><td class='r'>30.00</td></tr>"
                "<tr><td>Delivery</td><td class='r'>4.85</td></tr>"
                "<tr><td><b>Total (EUR)</b></td><td class='r'><b>47.35</b></td></tr></table>"
                "<div class='small'>24/10/2026 &nbsp; synthetic receipt</div>"
            ),
            _RECEIPT_SCHEMA,
            {
                "merchant": "Fictional Bakery Corner",
                "total_minor": 4735,
                "currency": "EUR",
                "date": "2026-10-24",
            },
            "Extract the receipt shown in this image. The date is day/month/year." + _RULES,
        ),
        VisionSample(
            "calendar_dst_day",
            "calendar_event",
            _page(
                "<h1>Sunday 25 October 2026</h1>"
                "<div class='ev'>08:30 - 09:00 &nbsp; Morning run</div>"
                "<div class='ev sel'>10:00 - 11:30 &nbsp; Study group demo</div>"
                "<div class='ev'>14:00 - 15:00 &nbsp; Call with Alex</div>"
                "<div class='small'>The highlighted blue event is the selected one.</div>"
            ),
            _CALENDAR_SCHEMA,
            {
                "title": "Study group demo",
                "start": "2026-10-25T10:00",
                "end": "2026-10-25T11:30",
            },
            "Extract the highlighted (selected) calendar event shown in this image. start and"
            " end are local date-times YYYY-MM-DDTHH:MM without a zone." + _RULES,
        ),
        VisionSample(
            "noise",
            "noise",
            _page(
                "<div style='width:100%;height:380px;border-radius:12px;position:relative;"
                "background:linear-gradient(135deg,#9fd3c7,#385170 60%,#142d4c)'>"
                "<div style='position:absolute;left:90px;top:70px;width:140px;height:140px;"
                "border-radius:50%;background:#ececec;opacity:.7'></div>"
                "<div style='position:absolute;left:380px;top:150px;width:220px;height:90px;"
                "background:#ddd1b3;opacity:.6;transform:rotate(14deg)'></div></div>"
            ),
            _NOISE_SCHEMA,
            {"has_fields": False, "fields": {}},
            "Extract any flight, deadline, receipt or calendar fields shown in this image. If"
            " none are shown, answer has_fields false and an empty fields object." + _RULES,
        ),
    )


def png_size(data: bytes) -> tuple[int, int]:
    """Width and height from a PNG header, so determinism is checked without an image library."""
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise ValueError("not a PNG")
    width, height = struct.unpack(">II", data[16:24])
    return int(width), int(height)


# The installed Edge is Chromium: browser fixtures already use it (pa.browser.driver) when the
# Chromium build that the locked Playwright expects has not been downloaded on this host.
_EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")


class BrowserUnavailableError(RuntimeError):
    """No Chromium-based browser can render the sample images on this host."""


def _executable(playwright: Any) -> Path | None:
    """The browser binary to launch, or None to use Playwright's own build."""
    if Path(playwright.chromium.executable_path).is_file():
        return None
    if _EDGE.is_file():
        return _EDGE
    raise BrowserUnavailableError("neither Playwright's Chromium nor Edge is installed")


def render_pngs(html_by_id: Mapping[str, str]) -> dict[str, bytes]:
    """Render each page to a PNG in headless Chromium at a fixed viewport.

    The page is local `set_content` only; the browser is not pointed at any URL.
    """
    from playwright.sync_api import sync_playwright

    images: dict[str, bytes] = {}
    with sync_playwright() as playwright:
        executable = _executable(playwright)
        browser = playwright.chromium.launch(headless=True, executable_path=executable)
        try:
            page = browser.new_page(
                viewport={"width": IMAGE_WIDTH, "height": IMAGE_HEIGHT}, device_scale_factor=1
            )
            for sample_id, html in html_by_id.items():
                page.set_content(html)
                images[sample_id] = page.screenshot(type="png")
        finally:
            browser.close()
    return images


def chromium_available() -> bool:
    """True when headless rendering can run here (Playwright's Chromium or the installed Edge)."""
    from playwright.sync_api import sync_playwright

    try:
        with sync_playwright() as playwright:
            _executable(playwright)
    except Exception:  # any driver failure means "not available here"
        return False
    return True


# --- embedding screen (plan 24.12) -----------------------------------------------------------

# (subject, place, paraphrased query). The first 20 topics are queried; the last 20 are
# distractors that share the message templates but not the subject.
_TOPICS: tuple[tuple[str, str, str | None], ...] = (
    ("the dentist appointment", "Clinica Sorriso", "When do I have to go to the dentist?"),
    ("the thesis defence rehearsal", "room B2.14", "Where is the practice run for my thesis talk?"),
    ("the car inspection", "the Autotest garage", "Is my car's technical inspection booked?"),
    ("grandma's birthday lunch", "Tasca do Rio", "Where do we eat for grandma's birthday?"),
    ("the flat viewing", "Rua das Flores 12", "When is the apartment visit?"),
    ("the football training", "the municipal sports hall", "What time is training at the hall?"),
    ("the library book return", "the central library", "Do I need to bring books back?"),
    ("the bike repair pickup", "Velo Workshop", "When can I collect my bicycle from the shop?"),
    ("the group project meeting", "study room 3", "Where does the project group meet?"),
    ("the guitar lesson", "the music school", "Is there a guitar class this week?"),
    ("the vaccination slot", "the health centre", "When is my vaccine appointment?"),
    ("the electricity meter reading", "the building basement", "Who reads the power meter?"),
    ("the choir rehearsal", "Saint Anne church hall", "Where does the choir rehearse?"),
    ("the airport pickup", "the arrivals hall", "Who is collecting me at the airport?"),
    ("the plumber visit", "the apartment kitchen", "When is the plumber coming for the sink?"),
    ("the language exam", "the campus exam hall", "Where do I take my language test?"),
    ("the market stall setup", "the Saturday market", "When do we set up the stall?"),
    ("the hiking trip briefing", "the club house", "Is there a briefing before the hike?"),
    ("the passport renewal", "the town hall office", "When do I renew my passport?"),
    ("the pizza night", "Marco's flat", "Whose place is the pizza night at?"),
    ("the quarterly tax filing", "the accountant's office", None),
    ("the yoga class", "Studio Lotus", None),
    ("the wedding rehearsal", "the garden hall", None),
    ("the cinema premiere", "the big cinema", None),
    ("the dog grooming", "the Paws salon", None),
    ("the roof inspection", "the attic", None),
    ("the piano tuning", "the music room", None),
    ("the blood test", "the laboratory", None),
    ("the board game evening", "Tom's flat", None),
    ("the recycling collection", "the street corner", None),
    ("the museum tour", "the city museum", None),
    ("the neighbour barbecue", "the back garden", None),
    ("the swimming session", "the municipal pool", None),
    ("the job interview prep", "the career centre", None),
    ("the charity run", "the riverside park", None),
    ("the camping gear check", "the storage room", None),
    ("the book club", "Cafe Lumiere", None),
    ("the boiler servicing", "the cellar", None),
    ("the parent evening", "the primary school", None),
    ("the tennis match", "Court 4", None),
)
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
_SPEAKERS = ("Ana", "Bruno", "Carla", "Diogo", "Eva")
_EXCHANGES = (
    ("Don't forget {subject} at {place} on {day}.", "Thanks, I have it in my notes."),
    ("Is {subject} still on? I heard it moved to {place}.", "Yes, {day} as planned."),
    ("Can you remind me about {subject}? {place}, which day?", "{day}, I think."),
    ("I will bring the forms for {subject} at {place}.", "Great, see you {day}."),
    ("{subject} at {place} is confirmed for {day}.", "Perfect, thanks."),
)


@dataclass(frozen=True, slots=True)
class EmbeddingQuery:
    query_id: str
    text: str
    relevant: frozenset[str]


@dataclass(frozen=True, slots=True)
class EmbeddingCorpus:
    windows: tuple[tuple[str, str], ...]
    queries: tuple[EmbeddingQuery, ...]


def embedding_corpus() -> EmbeddingCorpus:
    """200 message windows (40 topics x 5) and 20 queries, each relevant to one topic's five
    windows. Windows are interleaved so a topic's windows are not adjacent."""
    topics = len(_TOPICS)
    windows: list[tuple[str, str]] = []
    relevant: dict[int, set[str]] = {}
    for variant in range(len(_EXCHANGES)):
        for index, (subject, place, _) in enumerate(_TOPICS):
            window_id = f"w{variant * topics + index + 1:03d}"
            day = _DAYS[(variant + index) % len(_DAYS)]
            first, second = _EXCHANGES[variant]
            a, b = _SPEAKERS[(index + variant) % 5], _SPEAKERS[(index + variant + 1) % 5]
            fields = {"subject": subject, "place": place, "day": day}
            text = (
                f"[{a} 1{variant}:0{index % 10}] {first.format(**fields)}\n"
                f"[{b} 1{variant}:1{index % 10}] {second.format(**fields)}"
            )
            windows.append((window_id, text))
            relevant.setdefault(index, set()).add(window_id)
    queries = tuple(
        EmbeddingQuery(f"q{n + 1:02d}", query, frozenset(relevant[n]))
        for n, (_, _, query) in enumerate(_TOPICS)
        if query is not None
    )
    return EmbeddingCorpus(tuple(windows), queries)
