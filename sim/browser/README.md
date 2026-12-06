# Named synthetic browser workflows

These pages contain invented offers and a course deadline. They are intercepted responses
inside a real installed Edge browser; there is no HTTP server, live provider or user account.
The product exposes typed `search_flights` and `read_leho` methods, never a URL, evaluation,
generic browser or HTTP tool.

`FixtureBrowser` creates a dedicated persistent profile marked for exactly one workflow.
It refuses an existing unmarked directory, separates Leho and flights, disables GPU use,
downloads, service workers and permissions, and registers HTTP and WebSocket restrictions
before navigation. Only the exact code-built search/course URL receives a response. Every
other request (including a different query on the permitted origin) is aborted. Popups and
file choosers stop the read. This is an application boundary, not a process/DNS/WebRTC sandbox.

The read has a 15-second active cap, one page, at most 16 results and an 8,192-byte witness.
The witness combines the accessibility snapshot with canonical typed DOM observations because
accessibility alone may omit identity and datetime attributes. If accessibility is unavailable,
a bounded in-memory screenshot checkpoint is taken and the workflow stops for review; no
vision interpretation or model call occurs. Login, CAPTCHA, layout changes, downloads,
unexpected navigation and uncertain state return typed stop reasons.

Flight prices are integer minor units. Code validates route, departure-airport local date,
currency, budget, stops and exact duration, rejects duplicate offer IDs and ranks only observed
valid offers. BRU and LIS are the named departure zones supported by this fixture. The current
offer schema represents outbound legs for one passenger; return-date and group requests explicitly
stop for missing support. Fare/baggage restrictions and availability uncertainty remain visible. No market-wide
cheapest or booking-completion claim is made.

`live_smoke_status` records the D5.4 blocked result: no permitted live target or verified hostile
page egress isolation exists. It makes no live request. Live Leho would additionally require
owner-managed session/storage admission; this fixture does not establish it.

Run on Windows with installed Edge (no browser download):

```powershell
uv run pytest tests/contract/test_browser_search.py tests/policy/test_browser_boundaries.py
```

The actual browser checks skip when the named Edge executable is absent. Pure validation and
nonbrowser boundary checks still run; a skipped browser test is not browser acceptance evidence.
The fixture HTML override is a trusted test-harness hook and is never exposed to an agent.

`leho_canvas.html` is the synthetic Canvas-like dashboard behind the bundled course-deadline
workflow (AD-42): a "To Do" heading and a list whose items carry an item id, a title, a course and
a `datetime` due. `pa.browser.fixtures.sites.leho_site` serves it on `leho.fixture.invalid`, with
optional changed, removed or signed-out variants for the watched-site tests. One deadline falls on
25 Oct 2026, the night Brussels leaves summer time.
