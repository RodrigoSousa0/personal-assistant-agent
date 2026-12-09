# Slice APPFIX — the app tells the truth about what works, and the screen errors from the user test

## Brief

| Field | Value |
|---|---|
| Package / tasks | APPFIX (owner request after the 2.6.2 live user test) |
| Human owner / reviewer | Rodrigo (owner), orchestrator review + slice-reviewer + ponytail-review |
| Base commit | `main` at the commit that adds this brief |
| Branch | `slice/appfix-status-truth` |
| Mode | fixture only (no live accounts, no real model) |

**Goal (one sentence):** the app's Setup and Status screens agree with `john status` about what is
connected, and the screen errors found in the live user test are fixed.

**Runs in parallel with slice MEMUI** (`docs/slices/MEMUI-people-and-map.md`), which owns
`app/src/screens/Memory.tsx`, `app/src/components/MemoryMap.tsx` and the `memory` function of
`src/pa/appserver/views.py`. Do not touch those. Both slices add strings to `app/src/i18n/en.ts`
and rebuild the static app: keep your `en.ts` additions in one block near the screens they serve,
and the orchestrator rebuilds the static files after merging both.

### Findings from the live test (owner's real setup: Claude API, Telegram paired and polling, WhatsApp linked and reading, Gmail and Calendar reading)

1. **Status screen shows false problems.** "The model — hosted_key_unreadable — Fix this on the
   computer" and "Telegram — This is not set up yet", while the CLI `john status` shows the
   Claude API working and Telegram paired with a poll seconds ago. Cause (verified):
   `src/pa/appserver/views.py::_status_inputs` calls `gather_status_inputs(..., telegram=None)` and
   never passes `hosted_key`, on purpose (the app must not probe the keyring on every idle poll);
   `src/pa/cli/views.py::_hosted_rows` then reads `hosted_key is None` as "the stored key could not
   be read", and `telegram=None` as "not set up". The raw code `hosted_key_unreadable` is also shown
   to the owner as text.
2. **Setup screen disagrees too.** "Link WhatsApp" is offered as if not linked, and "Link Telegram"
   is marked "To do", while both work. Find where the Setup screen gets these states
   (`app/src/screens/Setup.tsx`, `app/src/screens/setup/*`, the setup/status routes) and make them
   follow the same truth as finding 1.
3. **Chat evidence chips are a wall.** Under every John reply, even "Hey! What's up?", the app
   prints every evidence chip: e.g. eight identical "Google Calendar, 8 Nov" chips plus three memory
   notes. Group identical chips into one with a count ("Google Calendar · 8 Nov ×8") and show them
   behind a single "Sources (N)" disclosure, collapsed by default.
4. **Devices screen layout.** The "Get the Android app" heading sits on the card's top border
   instead of inside the card, and the cards have different widths (the pairing card is wider
   than the ones below). Make the cards one width with the heading inside.
5. **More screen links have no accessible name** (the accessibility tree lists nine bare `link`
   elements: setup, status, sources, tools, agents, devices, settings, browser, about). Give each
   its visible title as its name.
6. **"What John did" header reads "Today: 100 runs, 100 left this computer".** It should say plainly
   what it counts (for example "Today: 100 runs, all on Claude" or "100 sent to Claude"); check
   what the two numbers are in the view and word it from `en.ts`.
7. **Browser site form** (`app/src/screens/setup/Browser.tsx`): the "Web address" field sends what
   the owner typed, so `https://leho.example/` is refused with "John could not use that". Reduce the
   typed value to its host before sending (parse with `URL`, accept a bare host too), and keep the
   server's check unchanged.
8. **WhatsApp connected check never runs.** `src/pa/connectors/neonize_bridge.py:1093`
   `bool(self._client.is_connected)`: in neonize 0.5.2's async client `is_connected` is a coroutine,
   so this is always true and Python warns "coroutine 'to_thread' was never awaited" at `john run`.
   Await it properly (check the installed neonize's signature with `inspect`), and test that a
   disconnected client reads as not connected.

### Fix direction for findings 1–2 (keep the no-keyring-per-poll rule)

- Telegram for the app: build `TelegramInfo` without the keyring: the poll file and bot username
  (`TelegramFiles`) and the health lines are enough to say "paired and polling" vs "not set up";
  a recent poll proves a token is stored. Do not read the token.
- Claude key for the app: the running John already knows whether it could load the key. Pass that
  in-process fact (gathered once when the app is built, or from the runtime) as `hosted_key`, never
  a keyring read per poll. When it truly is unknown, the status row must say it is unknown here,
  not that it failed, and never print a raw code.
- Setup states follow the same inputs.

**Allowed paths:** `src/pa/appserver/views.py` (status/sources/setup parts only, not `memory`),
`src/pa/appserver/setup*.py`, `src/pa/cli/views.py` (only what 1 needs), `src/pa/connectors/neonize_bridge.py`
(finding 8 only), `app/src/screens/{Chat,Setup,Devices,More}.tsx`, `app/src/screens/setup/*`,
`app/src/components/*` used by those screens (not MemoryMap), `app/src/i18n/en.ts`,
`app/src/api/*`, app tests, Python tests for the above, and the rebuilt static app.

**Forbidden:** schema or migration changes, new dependencies, live calls, reading secrets in tests,
changing the keyring-free rule of the app's idle poll, touching MEMUI's files.

**Acceptance behaviour (each maps to a test):**

1. App status with a recent Telegram poll and a bot username but no keyring access reports Telegram
   paired; with no poll file and no username it reports not set up.
2. App status with the in-process "key loaded" fact reports the Claude API working; with it unknown
   it shows a neutral "not checked here" row, never `hosted_key_unreadable` text, never a problem.
3. Setup screen marks Telegram and WhatsApp done from the same inputs (fixture: both connected →
   no "To do", no "Link WhatsApp" call to action; neither → both offered).
4. Chat: a reply with eight identical source chips renders one chip with ×8 inside a collapsed
   "Sources" disclosure; expanding shows it; distinct sources stay separate.
5. More: every row link has an accessible name equal to its title.
6. Devices: the Android-app heading is inside its card (DOM/structure test) and the cards share the
   same width class.
7. Browser form: typing `https://leho.example/path` sends host `leho.example`; a bare host is sent
   as is; an invalid value shows the existing error.
8. Bridge: `is_connected` awaits the client and returns false for a disconnected fake client; no
   un-awaited coroutine warning (`-W error::RuntimeWarning` on that test).
9. "What John did" header wording comes from `en.ts` and states what the numbers count.

**Check commands:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
uv run pytest -q -k "status or setup or telegram or neonize or whatsapp_bridge or views"
cd app; npm ci; npm test; npm run typecheck; npm run build; npm run check-build
```

**Skills to invoke:** `ponytail:ponytail` (full) while building, `ponytail:ponytail-review` on
your diff before reporting; `design:accessibility-review` on the changed screens; render them with
fixtures (`npm run dev`, `?fixtures=all`) at 1280x800 if you have a browser tool.

**Out of scope / follow-ups:** task triage quality (newsletter and policy-update emails becoming
suggested tasks, duplicate suggestions), the Memory screen (MEMUI), the Leho reader.

## Implementer report

Branch `slice/appfix-status-truth`. Acceptance item -> test:

1. Telegram from poll, no keyring: `tests/integration/test_appfix_status_truth.py::test_a_recent_poll_with_no_keyring_reads_as_telegram_paired`, `::test_no_poll_file_and_no_username_reads_as_telegram_not_set_up`.
2. Claude key: `::test_the_claude_key_loaded_in_process_reads_as_working`, `::test_an_unknown_claude_key_is_neutral_and_never_a_raw_code` (also asserts the `notes` entry), `::test_no_stored_claude_key_is_still_a_problem`; app: `app/src/appfix.test.tsx` "Status never prints a code" and "Status notes" (neutral "Not checked here" row).
3. Setup: `test_setup_*` in the same Python file (WhatsApp linked, Telegram from a recent poll, old poll ignored, neither offered); app: "Setup follows the same truth" in `appfix.test.tsx`.
4. Chat chips: "Chat sources" in `appfix.test.tsx`.
5. More links: "More" in `appfix.test.tsx`.
6. Devices: "Devices" in `appfix.test.tsx`.
7. Browser host: "the Browser site form" in `appfix.test.tsx`.
8. Bridge: `tests/contract/test_neonize_bridge.py::test_a_client_that_answers_with_an_awaitable_reads_as_it_is` (`error::RuntimeWarning`) and `::test_a_client_whose_is_connected_is_an_async_method_reads_as_it_is`.
9. Header wording: "What John did" in `appfix.test.tsx`, `polish.test.tsx`.

Notes: the app status JSON gains a `notes` list (app only; `john status --json` unchanged). `more.test.tsx` "shown as written" test replaced by the no-raw-code behaviour. Static files not rebuilt, so the four `tests/unit/test_app_build.py` source-hash tests fail until the orchestrator rebuilds. neonize is not installed here, so the real `is_connected` shape was not inspected; the code handles property-awaitable and method forms.

## Review

## Integration (orchestrator)
