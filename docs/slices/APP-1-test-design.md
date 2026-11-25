# APP-1 test design (test-architect, 24 November 2026)

Ranked failure cases for [APP-1](APP-1-app-server.md). The brief's section "Decisions after test design" settles every point below that offered a choice; where they differ, the brief wins.

APP-1 test cases, ranked by risk (impact x likelihood). Mapping: "A#" is a numbered acceptance item in the brief, "D#" is a design item, "NEW" means the brief has no case for it. I read the brief, AD-36, APP-api-v1.md, lessons.md, and grepped runtime.py for signal and drain handling. I did not run anything. Layers: U = tests/unit, I = tests/integration (Starlette TestClient plus the synthetic store), P = tests/policy, C = tests/contract.

Faking rules for the whole slice:
- Use an injected clock. Never use `time.sleep`.
- Use a real `login.json` under `tmp_path` and a real `file_lock`.
- Use the real SQLite store from the existing fixtures. Do not mock the repositories.
- Use no model: set `models.ALLOW_MODEL_REQUESTS=False` and put a tripwire on any agent or model construction.
- Use real uvicorn only for the lifecycle cases (L1 to L4), and only on an ephemeral loopback port.

## A. Authentication and owner identity (highest risk)

**S1. Login code is single-use, including the race (A6 "code reused", sharpened).**
- Layer: U for the store, I for HTTP.
- Setup: mint a code with the clock at T.
- Action: two concurrent `POST /api/v1/session` calls with the same valid code, using anyio task-group threads or two clients.
- Expected: exactly one 204 with one Set-Cookie. The other is 401 with the fixed body. `login.json` holds no entry afterwards.
- Why it matters: this catches a read-compare-delete that is not atomic under the OS lock. The brief says "under an OS lock" for minting only. Require that verify and delete take the same lock.

**S2. A wrong code does not burn or leak the real code, and the "one use" clause is pinned (D2, ambiguity).**
- Layer: U.
- The brief says "deletes the code (one use, even when wrong-but-present codes exist)". That is ambiguous.
- Setup: a minted code C.
- Action: POST a wrong code W, then POST C.
- Expected, as the brief must pick one:
  - (a) W is 401 and C still works. This is the safe choice against a local attacker who burns the owner's code. Rate-limit instead.
  - (b) W burns C.
- Recommendation: (a) plus a failed-attempt counter. With (a), N wrong guesses (N=5) lock sign-in for a fixed period under the injected clock, and the lock returns the same 401 body.
- The 256-bit code makes guessing infeasible, but a local attacker can still deny service under (b). Pin whichever the brief chooses, so a refactor cannot flip it silently.

**S3. Expiry boundary (A6, sharpened).**
- Layer: U.
- Action: use the injected clock at expires_at - 1 s, expires_at exactly, and expires_at + 1 s.
- Expected: valid, then 401 at the boundary (define it as exclusive), then 401.
- Also, an expired code is deleted or ignored, and a new `john app` replaces the old code. Check that only one code is live at a time, so a stale code cannot be used after a newer one is minted.
- Time: `expires_at` is stored as aware UTC. A naive datetime in `login.json` is rejected as 401, not a 500.
- Also run one clock case across the DST change (25 Oct 2026, 03:00 to 02:00, local). The 2-minute window is computed in UTC, so it must be exactly 120 s of elapsed time across the fall-back.

**S4. Session fixation and cookie flags (A6 and D2, partly NEW).**
- Layer: I.
- Setup: send a request carrying a client-chosen `john_session=attacker` cookie, and separately sign in while holding that cookie.
- Expected:
  - The server never adopts a client-supplied value. The new cookie value is fresh and 32 random bytes, and the old cookie still returns 401.
  - Signing in twice yields two different values.
  - The Set-Cookie header has exactly `HttpOnly`, `SameSite=Strict` and `Path=/`.
  - No `Domain` attribute is set, so the cookie stays host-only.
  - `Max-Age` or `Expires` is consistent with the 30-day idle expiry.
  - `Secure` is deliberately absent over loopback HTTP. Pin that choice with a comment so nobody adds `Secure` and breaks sign-in.
- Check `localhost` versus `127.0.0.1`: cookies are host-bound, so the browser must always be sent to one canonical origin. `john app` must open `127.0.0.1`. Test that the printed URL is `127.0.0.1` and never `localhost`.

**S5. Session lifecycle (A6 "session before restart", sharpened).**
- Layer: U and I.
- Case 1: build app instance 1 and sign in. Build a new `create_app` on the same store. The old cookie returns 401.
- Case 2 (idle expiry): requests at day 29 keep the session alive, with the idle clock sliding. A gap of 30 days + 1 s gives 401.
- Case 3 (session cap): the in-memory session table is bounded. 10,000 sign-ins do not grow it without limit.
- Case 4 (logout): `DELETE /api/v1/session` returns 204 with `Max-Age=0`. The same cookie then gets 401 on a read.
- Case 5 (unauthenticated logout): `DELETE` with no cookie returns 204 or 401 as defined, and never a 500.
- The cookie value is never stored. Only the hash is, so a heap or JSON dump of the session table must not contain the raw token.

**S6. Code in a URL is never accepted, and never reaches a server-visible place (A6 `?code=`, extended).**
- Layer: I.
- Cases that must all return 401:
  - `POST /api/v1/session?code=<valid>` with an empty body.
  - `GET /?code=<valid>`, which must not be accepted either.
  - A code in a header.
  - A code in a form body.
  - A code in JSON under another key.
- A valid code in the body works only as `application/json` `{"code": ...}`.
- Extras: a non-string `code` (a number, a list, an object, null) and an oversized body (1 MB) return 400 or 401 with the fixed message, never 500, and the body is not echoed.
- The 2xx and 4xx responses never contain the code, and no `Location` header exists.
- After a successful exchange, the server answers `/` (the SPA shell). The Referrer-Policy header is `no-referrer`, so a code in the fragment cannot leak through Referer.
- Fragment note: the server never sees it, so the test is that `john app` builds `#login=`, never `?login=`.

**S7. Constant-time compare and hash-only storage (D2).**
- Layer: U and P.
- A policy test (AST or source scan) asserts `hmac.compare_digest` is used on hashes, with no `==` on code or session material in `auth.py`.
- A test that `login.json` contains `sha256(code)` and not the code, and is owner-only (POSIX 0600; on Windows, assert the ACL helper the repo already uses, or note the gap). It is also not world-readable on the Linux CI.
- A timing test is not reliable offline. State that, and rely on the AST check.

**S8. No owner identity from the request (D4 of AD-36, partly NEW).**
- Layer: I.
- Cases: send headers `X-Owner`, `X-Owner-Id`, `X-Forwarded-For`, `X-Forwarded-Host`, `X-Telegram-User-Id`, and query or body fields `owner`, `owner_id`, `owner_ref`, `channel`, on every authenticated route.
- Expected: responses are identical to the plain request, and every store read uses the configured owner.
- A task of another owner (a second owner in the store) is never listed in `/tasks`, `/inbox`, `/today`, `/memory`, `/agents` or `/status`, and never in `/tasks/{id}` (see R1).
- A policy test: `api.py` and `views.py` call the repositories only with the owner from `create_app`'s injected owner context, never from `request.*`.
- Also check that the channel used is `TrustedChannel.CLI`, by recording the channel on a spy service.

**S9. Auth before route, 401 body fixed (A6 "no cookie").**
- Layer: I.
- Parameterise over every route in the contract, plus unknown `/api/...` paths.
- Expected, byte-for-byte: 401 `{"schema":1,"error":{"category":"permission_denied","message":"Sign in with john app."}}`. No route detail and no difference between an existing and an unknown API path without a cookie.
- Cases: a malformed cookie (empty, 10 KB, non-ASCII, duplicate `john_session` cookies) returns the same 401.
- Unknown `/api/v1/zzz` with a cookie returns the 404 fixed body, and without a cookie returns 401, so route existence is not probed.
- Two verbs on the same route (POST to a GET route) return 405 with the fixed error JSON, and still carry the security headers.
- Unauthenticated static: define what is served without a cookie (the SPA shell must be, to host the login page). Assert it contains no data.

## B. Host, Origin, CSRF, rebinding

**H1. Host check is exact (A6 "wrong Host" extended).**
- Layer: I.
- Must return 421 with the security headers:
  - `evil.example:8765`.
  - `192.168.1.5:8765`.
  - `127.0.0.1` with no port, and the wrong port `127.0.0.1:8766`.
  - `localhost.evil.example:8765`.
  - `127.0.0.1.evil.example:8765`.
  - `LOCALHOST:8765`. Specify case handling.
  - `127.0.0.1:8765@evil.example`.
  - `[::1]:8765`.
  - The empty Host and a missing Host.
  - Two Host headers.
  - Host with a trailing dot, `localhost.:8765`.
  - Host with a space or tab.
  - A userinfo form.
- Allowed: `127.0.0.1:<port>` and `localhost:<port>`, using the configured `PA_APP_PORT`, not 8765. Run with a non-default port.
- Also test a valid cookie plus a bad Host: the result is 421 and not 200, so a rebound page cannot read data. Also a bad Host plus no cookie: the result is 421 (Host first, as design item 3 says).
- The 421 body is fixed and does not echo the Host.
- Absolute-form request lines (`GET http://evil/ HTTP/1.1`) can only be tested with real uvicorn. Put one case in L1 using a raw socket.

**H2. CSRF on the session endpoints (NEW, a gap in the brief).**
- Layer: I.
- SameSite=Strict covers browser cookie use, but the login POST has no cookie to protect. The risks to test:
  - Login CSRF: a cross-site page posts an attacker's code to log the browser into an attacker session. With a one-use code that the attacker does not hold, this is low risk, and it only matters if codes leak.
  - Logout CSRF: `DELETE /api/v1/session` from another origin.
- Require these checks, as the brief currently says nothing about Origin:
  - A request with an `Origin` header that is not `http://127.0.0.1:<port>` or `http://localhost:<port>` on `POST` or `DELETE /api/v1/session` returns 403 or 421 with the fixed body and no state change. The same code is then still valid.
  - `Origin: null` is rejected.
  - A missing Origin (curl, tests) is allowed only if `Sec-Fetch-Site` is absent or `same-origin` or `none`. `Sec-Fetch-Site: cross-site` or `same-site` is rejected.
  - A `text/plain` or form-encoded content type on POST is rejected with 400 or 415 (a simple request cannot be sent as JSON cross-site without a preflight).
- If the orchestrator decides not to add Origin checking, then say so in the brief and downgrade this case to one pinned test of current behaviour (the preflight blocks it). I recommend adding it, since it is a few lines.

**H3. No CORS, preflight, methods (A8 extended).**
- Layer: I.
- `OPTIONS /api/v1/me` with `Origin` and `Access-Control-Request-Method` returns 401, 405 or 404 without any `Access-Control-*` header, whatever the Host, cookie or Origin.
- Also `Vary` and `Allow` do not reveal methods in a harmful way.
- Test that `create_app` has no `CORSMiddleware`. Check `app.user_middleware`.
- Also `TRACE` or `HEAD` on API routes behave and carry the headers.

**H4. Security headers on every response (A8).**
- Layer: I.
- Parameterise over every route and every outcome: 200, 204, 401, 404, 405, 409, 421, 500, the static file, the SPA fallback, and a 404 for a missing static file.
- Each has the exact CSP string from design item 3, `X-Frame-Options: DENY`, `nosniff`, and `Referrer-Policy: no-referrer`. `Cache-Control: no-store` is on every `/api` response including errors and 204. Also `Set-Cookie` on 204 login carries `no-store`.
- Force a 500 through a view that raises, and assert the body is the fixed error body with no traceback, path or exception text, and that headers are still present. This means the headers must be added by middleware that wraps the exception handler. The 500 body must not contain the exception text or the file path.
- No `Server: uvicorn` version leak is a nice-to-have. Set `server_header=False` in `Config`. Add one line in the test.
- The `Content-Type` of every API response is `application/json; charset=utf-8`. This matters for nosniff.
- Static files carry the right type, and the SPA fallback is `text/html`.
- Check also that the CSP blocks inline script: the built index.html must not need `'unsafe-inline'`. A test that scans the committed `index.html` for inline `<script>` without `src`, and inline `on*=` handlers, is a cheap catch (it only reads APP-2's output, so it is allowed). Do not use a regex on natural language. This is HTML structure. Use `html.parser`. If APP-2's output already has an inline script, that is a finding to report, not a thing to fix here.

## C. Information leaks

**P1. Nothing secret in any JSON (A7, strengthened).**
- Layer: P with I fixtures.
- Setup: a pending approval with a known nonce `NONCE`, a known suffix, a known button token, a known keyring value in a secret store fake, a known login code and session value.
- Action: walk every route as an authenticated client with minimal replies off, and then on, and record every response body AND header AND the `Set-Cookie` value.
- Expected: none contains the nonce, its last four characters (see the caveat), the button token, `Approve:` or `/approve` as a substring, the keyring value, or the cookie value in a body.
- Caveat: a four-character suffix can collide by chance with ordinary text (hex-like IDs, handles). Choose a suffix that is not a substring of any fixture ID, for example `zQ7!`, and assert before the scan that the suffix does not occur in the fixtures (guards against a vacuous or flaky check).
- Also scan the log capture (see Y1).
- Add a positive control: a deliberately leaking stub view is detected by the scanner, so the test is not vacuous.
- Cover `/inbox` especially: it has "whether an approve line exists". Assert the boolean is there and the line is not.
- Also assert that `why` and `status` `*_to_json` outputs contain no nonce for a store with a nonce (they are the existing builders; this proves that reuse is safe).
- Do not run the scan only on one task. Include a task with an action of every outcome (`confirmed`, `known_not_sent`, `unknown`, null).

**P2. Minimal replies on every route (A4, strengthened).**
- Layer: I.
- A4 says "every untrusted-text field in every route". Make it table-driven so a new field cannot be forgotten:
  - A schema table in the test lists, per route, the fields that are untrusted text. This covers `/today` item `text`, `/tasks` `title`, `/tasks/{id}` `evidence[].quote`, `evidence[].source`, `why` text fields, `preparation.text`, `/memory` `notes[].text`, `facts[].label`, `skills[].name` (user-created skill names are untrusted), `/agents` `task_id` (an ID, not text), `/sources` `name`, `problem` and `fix`, `actions[].label` and `receipt`, `/status` fields.
  - The fixture puts a unique marker string in every untrusted source: title, quote, sender, note, skill name, source name or label.
  - With minimal on, the marker appears in no response at all (substring scan of the whole body, not only the named fields). That catches a field the table forgot.
  - With minimal off, the marker appears, cleaned.
- Also check these explicitly under minimal: `/me.minimal_replies` is true, and the key set is identical (fields present as `null`, not removed), so the app does not break.
- Decide in the brief whether code-rendered source labels such as "WhatsApp, Family" count as untrusted. The chat name is source text. The contract says `source` is "code-rendered", but the chat title is third-party text. Test that it is cleaned and `null` under minimal.
- Minimal is read per request, not once at startup. Toggle the setting between two requests, with the injected setting, and the second request reflects it (lessons: "A check made once at start-up goes stale").

**P3. Cleaning of untrusted text, invisible Unicode (A5, strengthened).**
- Layer: I with U for the cleaner use.
- Fixture titles and quotes with:
  - `<script>alert(1)</script>`.
  - U+202E, U+202D and U+2066 to U+2069 (bidi).
  - U+200B to U+200F, U+2060 and U+FEFF (zero width).
  - Tag characters U+E0000 to U+E007F.
  - Control characters including NUL, ESC and `\r\n`.
  - Lone surrogates and an unpaired U+D800 (the store may hold one from a provider).
  - A 100 KB string.
  - `"</script><img src=x onerror=...>"` and `"\u2028"`.
- Expected:
  - The returned string has no character from the invisible and bidi classes and no control characters. Assert with `unicodedata.category`, not a regex on words.
  - The length is within the `clean_line` limits.
  - `<script>` may remain as inert text. The server must not add markup, and must not HTML-escape and double-escape. Pin which: JSON is raw text, escaping is the frontend's job. Assert the JSON `Content-Type` and that the response decodes as UTF-8 with no 500 on the lone surrogate.
  - Every untrusted field passes through the cleaner. A spy on `clean_line` and `safe_text` records that all marker-bearing fields went through. The test proves this by output, not by the spy alone.
- Also a JSON body whose serialisation fails (NaN, a non-UTF-8 string) is the fixed 500, not an empty 200.

**P4. Same 404 for unknown, other-owner and malformed IDs (A3, strengthened).**
- Layer: I.
- Cases:
  - An unknown valid-shape ID.
  - Another owner's real ID.
  - A malformed ID: empty segment, `%00`, `../`, `%2e%2e`, a 10 KB ID, a unicode ID, an ID with a slash, and an ID with a query.
  - An ID that exists but was erased.
- Expected: byte-identical bodies and equal status (404) and equal headers, and no timing signal that is detectable offline (state that).
- Also `/tasks/{id}` never returns a task the owner dismissed by mistake. Not needed beyond defining behaviour for a closed task (200 with history, or 404?). The brief says "open and proposed" for the list only. Pin the detail behaviour for done and dismissed tasks.
- The 404 message is exactly "Not found." with category `invalid_input` per the contract.

**P5. Error messages never echo input (contract rule).**
- Layer: I.
- Send each of these:
  - A malformed JSON body.
  - A JSON array body.
  - A body with a 1 MB string.
  - An invalid UTF-8 body.
  - A `Content-Length` mismatch.
  - A huge header.
  - A path containing the marker.
- Expected: the response text never contains the marker. The category is in the `ErrorCategory` set. The status is in the contract's list (400, 401, 404, 409, 421, 503). A 413, 405 or 415 that the framework generates still carries the JSON error shape.
- The brief must say what a body-size cap is (for example 4 KB on the session endpoint). A test sends 1 MB and gets a fast 400 without buffering all of it. This is a denial-of-service guard and is NEW.

## D. Static serving

**F1. Path traversal and SPA fallback (D4, NEW tests).**
- Layer: I with a `tmp_path` static folder, plus one test on the real committed folder.
- Setup: a static folder that contains `index.html`, `assets/app.js`, and a sibling file outside the folder (`secret.txt`, a `.env`) and a symlink inside the folder pointing outside (skip the symlink case on Windows runners without privilege, with an explicit skip reason).
- Requests:
  - `/../secret.txt`.
  - `/%2e%2e/secret.txt`.
  - `/..%2fsecret.txt`.
  - `/assets/../../secret.txt`.
  - `/assets/%2e%2e/%2e%2e/secret.txt`.
  - `/..\\secret.txt`.
  - `/C:/Windows/win.ini`.
  - `/%5c..%5csecret.txt`.
  - A UNC-like `//server/share`.
  - `/assets/app.js%00.png`.
  - `/assets/app.js::$DATA`. This is an NTFS alternate data stream and is a Windows-only threat.
  - `/CON`, `/nul`, `/assets/aux.js` (Windows device names).
  - An encoded slash `%2f`.
  - Trailing dots and spaces on a name (Windows).
  - A very long path.
  - The symlink to outside.
- Expected: none returns the outside content. Each returns either the SPA `index.html` (non-`/api` path that is not a file, per design item 4) or 404. No 500. No path in the body. A traversal path is never answered with the fallback if it resolves outside, which is fine, but pin that the body is the `index.html` and never the secret.
- Real-resolve check: the implementation resolves the path with `Path.resolve()` and checks `is_relative_to(root.resolve())`. Do not use string-prefix checks. A test with a sibling folder named `static-evil` next to `static` catches the `startswith` bug (`/static-evil/x` shares the prefix).
- No directory listing: `GET /assets/` and `/assets` return the fallback or 404, never a listing.
- Also dotfiles in the static folder (for example a stray `.env`, `.git`, and a `*.map`) are not served. Pin: serve only the build's files, or at least confirm that the committed `static/` has no source maps and no dotfiles (a test over the real folder).
- `/api/...` never falls back to `index.html`. `GET /api/v1/nope` returns the JSON 404 and not HTML. `/api` and `/api/` likewise.
- The fallback does not apply to a path with a file extension that is missing, for example `/assets/missing.js`. That should be 404, not HTML served as JavaScript (which hides real build errors). Pin your choice.
- Static GET needs no cookie, or does? Pin it. If it needs none, then the built shell is public to any local process, which is fine. Include the Host check anyway.
- `HEAD` and `Range` requests on static files do not break, and a conditional request works. Low priority.
- MIME types: `.js` is `text/javascript`. Windows registry quirks can make `mimetypes` return `text/plain` for `.js` and `.css`, which with nosniff blocks the app. Make a test that asserts `Content-Type` for `.js`, `.css`, `.woff2` and `.svg` explicitly, and that the server does not depend on the Windows registry. Starlette `StaticFiles` uses `mimetypes`. This is a known real Windows defect, so rank it high.
- SVG served from static with a CSP of `default-src 'self'` is OK. Mention it.

## E. Read-only guarantees and read correctness

**R1. Contract shape per route (A1, A2) plus owner isolation.**
- Layer: I.
- A1 as written is good. Add:
  - Key-set equality, so extra keys fail too (exactly the documented keys), and the types, including `null` versus missing.
  - `schema` equals 1 in every object.
  - Time strings end with `Z` and parse as aware UTC.
  - Date-only values stay `YYYY-MM-DD`.
  - Unknown due stays null with `due_uncertain` true.
  - `/status`, `/inbox` and `/why` equal the existing `*_to_json` for the same store. Compare after JSON round trip, with the clock injected so `now` is the same.
- A2: 25 tasks returns 25, in a stable order. Counts equal the sum for each state. `prepared` is true only when a preparation exists for the current revision, and false after a revision bump (a stale preparation from revision 1 when the obligation is at revision 2 gives false and `preparation: null`).
- Tasks in states `done`, `dismissed`, `superseded` and `expired` are not listed.
- Owner isolation (S8): a second owner's rows appear nowhere.
- DST: a task due 2026-10-25 02:30 local, an ambiguous time. `/today` and `/tasks` show the date and instants without a crash. A fixture with a `due` that falls in the repeated hour must yield a stable UTC. The `now` injected at 2026-10-25T01:30:00Z (03:30 local after the shift? check: the fold ends at 01:00 UTC) and at 00:30Z (02:30 CEST) both give the correct `date` in `/today` ("date" is the Brussels date). Add the 23:30Z on 24 Oct case, where the Brussels date is already the 25th.
- A date that is out of range (year 1, year 9999) in a fixture does not 500 (lessons: range-check every untrusted date).
- `/agents`: at most 100 runs (insert 120), newest first, `roles` count only today's runs by the owner's zone day, a run with unknown fields gives null, and `seconds` is a number. A run from another owner does not appear.
- `/memory`: pinned flag, `source` is `owner` or `derived`, and the short IDs match what `john memory` prints for the same store. Add a test that `john memory` output is unchanged (the brief's "no change" claim for `memory_view`). A golden-text comparison before and after is the best evidence. Name it.
- `/sources`: states are within the four listed values. A failing source has `problem` and `fix` and a paused source has none.
- `/me`: `build` equals `build_info`, `provider` is derived from the setting, `approvals_waiting` and `needs_attention` equal the same counts the other routes show (consistency across routes).
- Contract test for the document: parse `APP-api-v1.md` JSON examples and compare key sets with the live responses, so docs and code cannot drift. The examples contain `...` placeholders, so only compare top-level and listed keys. This is a nice-to-have.

**R2. Read-only: no writer, no model, no I/O inside a transaction (NEW, a gap; the brief states it only as "forbidden").**
- Layer: I and P.
- Case 1 (no write): wrap the store's connection in a spy or use a read-only SQLite connection (`mode=ro` URI or `PRAGMA query_only=ON`). Run every read route. Assert zero writer-lock acquisitions and zero `BEGIN IMMEDIATE`, zero INSERT/UPDATE/DELETE statements (use `sqlite3.Connection.set_trace_callback`), and that `PRAGMA data_version` of the file and a content checksum of every table (counts plus a hash of the rows) are unchanged after a full sweep. The sweep includes the 401, 404 and 421 paths.
- Case 2 (side effects that look like reads): `build_digest` and `gather_status_inputs` can touch state, for example by updating "last_used_at" on memory notes, marking reminders, or refreshing source health. The test above catches that.
- Case 3 (no model): a tripwire fails the test if any model, agent, Ollama or Anthropic client is constructed or any socket other than the loopback TestClient is opened. `tests/conftest.py` already blocks non-loopback network, so also assert that `ALLOW_MODEL_REQUESTS` stays False. Add a policy scan (AST) of `src/pa/appserver/*.py` for imports of `pydantic_ai`, `pa.agents`, `httpx`, `requests`, `subprocess`, `socket` (other than uvicorn), `webbrowser` outside the `john app` command, `os.system`, `eval`/`exec`. `webbrowser` and `subprocess` live in the CLI command module, not in `appserver`. This mirrors the repo's policy suites.
- Case 4 (no I/O inside a transaction): not directly testable. State that the read functions open a short read and close it before serialisation. Test via the trace callback that no statement runs between the route's response being built and a transaction end. An easier proxy is that a slow serialiser does not hold a read transaction open (assert `in_transaction` is False when the response is rendered).
- Case 5 (concurrent writer): start a long write transaction held by the supervisor's writer, via a second connection with `BEGIN IMMEDIATE` held while the API reads. WAL allows reads, so the request must return 200 within a bound and must not block on or take the writer lock. Then the writer commits and later requests see the new data. A request that arrives while the DB is locked returns the typed 503 `source_unavailable`, never a hang or a 500 with an exception string. Check this with a connection busy-timeout.
- Case 6: hammering 200 requests from 8 threads while a writer inserts rows must not raise `database is locked` into the caller, and the writer's own transactions are never delayed beyond an assertion bound (record the maximum writer wait with a monotonic fake). Mark the timing part as best effort and use counts, not wall time, as the assertion (no failed writes, all requests 200 or 503).
- Case 7 (event loop): a sync SQLite read inside an async route blocks the supervisor's loop. The brief must say whether the views run in a thread (`anyio.to_thread`) or inline. The integration test: while a slow read (a fake view that sleeps via a thread-blocking call) is in progress, a supervisor heartbeat coroutine keeps ticking. This catches the case where the whole supervisor stalls on a dashboard request. Also use the project's rule "one writer": the reads use a read connection created per call or per thread, never the writer's connection across threads (sqlite3 `check_same_thread`).
- Case 8: an erased obligation, an erased message and an erased note do not appear in any route (erasure and derived copies). A fixture erases a source message and then `/tasks/{id}` evidence shows `quote: null, dropped: true` (AD-31), and the quote text appears nowhere else in the JSON, including `why` and `history`.

## F. Lifecycle (supervisor)

**L1. uvicorn config and signal handling (D1, A9).**
- Layer: C for the facts, I for the runtime.
- Before anything else, a contract test that pins the uvicorn 0.54 facts the brief wants verified, so a bump fails loudly:
  - `inspect.signature` of `uvicorn.Config`, `uvicorn.Server.serve` and `Server.install_signal_handlers`.
  - The mechanism the code uses to turn signal handling off. In recent uvicorn the supported mechanism is the `capture_signals` context manager (`Server.capture_signals`) and `serve()` calls it. Overriding by a subclass with `capture_signals` as a no-op context manager or `install_signal_handlers` that does nothing is common. Name which one is used and test it.
  - The test fails if the override is a no-op against a name that does not exist (a typo gives silent breakage).
- Behaviour test with real uvicorn on an ephemeral loopback port, in the supervisor's event loop:
  - Record `signal.getsignal(SIGINT)` and, on Windows, `SIGBREAK` and `SIGTERM`, before starting the server and after it has started and after it stops. The handlers must be identical. Uvicorn's default replaces the handlers with its own and re-raises the captured signal on exit, and that clobbers the supervisor's `install_stop_signals` (SIGTERM and SIGBREAK). This is the real defect to catch.
  - Send a stop through the supervisor's own mechanism (call `Supervisor.request_stop()`, line 987). The server task ends, the supervisor drains and exits 0. The server's `should_exit` is set, not by a signal.
  - Ctrl-C semantic (cancellation of the main task): the server task is cancelled inside the task group and exits within the grace period, and no "Task was destroyed but it is pending" or "Exception ignored" is emitted (capture warnings with `-W error` in that test).
  - On Windows, `os.kill(pid, signal.CTRL_BREAK_EVENT)` against a child process running the real supervisor, then assert a graceful exit and a stopped listener. Mark this `local` or Windows-only, or an owner gate (see Gaps), since sending console events to a pytest process is dangerous. Do not send CTRL_C or CTRL_BREAK to the pytest process itself.
- `Config` choices to assert: `host="127.0.0.1"` exactly (never `localhost`, which can resolve to `::1` or a LAN-resolving name, and never `0.0.0.0`; a policy test over the Config object the supervisor builds), `access_log=False` (a request line with a path and a query would be logged by uvicorn's default access logger, which breaks "no title, quote or code in logs" and is the main leak route in A12), `server_header=False`, `lifespan="on"` or `"off"` defined, `log_config=None` (so uvicorn does not call `logging.config.dictConfig` and replace the project's handlers, which would drop the project's redaction), `proxy_headers=False` (so `X-Forwarded-*` cannot change client or scheme), and `forwarded_allow_ips` unset.
- A policy test that `host` is a literal `127.0.0.1` in the source and that no code path passes any other host value, including from settings (there is no `PA_APP_HOST`). Add a check that `PA_APP_PORT` rejects 0, 1023, 65536, `"abc"` and `-1` with a typed config error at settings load, and accepts 1024 and 65535.
- Check the actual bound socket address: after the server starts, `server.servers[0].sockets[0].getsockname()[0] == "127.0.0.1"`. No second socket exists (`len(sockets) == 1`, so no dual stack).
- Another host on the LAN cannot connect: this cannot be tested offline (Gaps).

**L2. Port in use (A9).**
- Layer: I.
- Setup: bind a socket on an ephemeral port and listen, then start the supervisor with `PA_APP_PORT` set to it.
- Expected:
  - The health line is exactly `app: port <n> in use` (use the real text the brief picked).
  - The supervisor does not fail: its other loops keep running (assert one ingest or heartbeat loop ticks after the failure) and it exits 0 on stop.
  - The uvicorn failure path calls `sys.exit(1)` inside `Server.startup` when binding fails (it logs and exits via `SystemExit`). An uncaught `SystemExit` would kill the supervisor, or be swallowed by the task group in an odd way. This is a real trap. The test has to prove that `SystemExit` is caught around `serve()` (and that `BaseException` handling does not swallow a `KeyboardInterrupt` or a cancel). This is the single most likely defect in A9.
  - Also port in use by another instance of `john run`. The instance lock already refuses a second instance. Make sure the lock check happens first and is unchanged.
  - Another error such as permission denied is a different health line or the same typed one, but never an exception string with a path. Pin the text.
- Port occupied on `localhost` IPv6 only (`::1:8765` held by another program) does not collide with `127.0.0.1`. Skip or note.
- A dead listener at runtime (the server task crashes after start): the supervisor logs a health line and keeps running, without restarting in a tight loop. A bounded restart or no restart, as the brief decides. Add a test with a fake server that raises in `serve()`.

**L3. Enabled and disabled (A9).**
- Layer: I.
- `PA_APP_ENABLED=false` means the socket is never opened (a connect attempt on the port is refused, and `uvicorn.Server` is never constructed), and the health shows the app as off. With `true` (the default), it starts. Parse values `"false"`, `"0"`, `"False"`, and `"no"` the way the settings model does. Do not write a keyword list, since this is config parsing by Pydantic bool.
- The supervisor does not start the server in modes that must not listen, for example a one-shot or `--once` mode, doctor, or an import of the supervisor in tests. A test that building the supervisor object alone opens no socket.
- The start happens after the stores are ready: a request in the first moments gets 503 `source_unavailable` (John starting). A test with a lifespan or readiness flag that is false returns 503 with the fixed body, and with headers and the Host check first. Same during stop: after stop is requested, new requests get 503 until the socket closes.

**L4. Stop and drain (A9).**
- Layer: I.
- A slow in-flight request (a fake view that waits on an event) during stop: the server finishes it, or is cancelled when the grace expires, and the supervisor's total shutdown stays within `run_shutdown_grace_s` + a small bound (assert with the injected or fake clock where possible, otherwise measured with a generous bound and a fake grace of 1 s).
- A keep-alive connection that stays idle does not hold the shutdown for the whole grace (uvicorn `timeout_graceful_shutdown` set below the supervisor grace). Test that the Config value is less than or equal to the grace. A hung client with a half-sent body does not block stop.
- After stop, the port is free: a new bind to the port succeeds right after (this proves the socket was closed, which matters for a fast restart). Note that `SO_REUSEADDR` handling differs on Windows (it lets two sockets bind the same port, a known Windows hazard that can make the port-in-use test pass wrongly). In the L2 test use `SO_EXCLUSIVEADDRUSE` for the squatting socket on Windows, or pick the pattern the repo already uses. Otherwise, the squatter on Windows may allow uvicorn to bind as well and the test never produces "in use". This is a test-meaningless trap, so list it under Must not do.
- The session table and login code are not persisted on stop. (A restart signs the browser out: S5.)
- Do not log at INFO the line "Uvicorn running on http://127.0.0.1:8765", or do (it has no secret). Fine either way, but with `log_config=None` pin what is logged.

## G. `john app`

**J1. Command behaviour (A10, D5).**
- Layer: I with a fake lock holder, a fake `webbrowser.open`, a fake Edge finder and fake `subprocess.Popen`.
- Cases:
  - No instance lock held: one sentence containing "john run", exit code 1, no code minted (assert `login.json` absent or unchanged, and no stale code left that could be used later).
  - `PA_APP_ENABLED=false`: says the app is off and how to enable it, exit code per the brief (state it, probably 1), and no code is minted.
  - `--no-open` with a running instance: prints a URL on `127.0.0.1:<PA_APP_PORT>` with a `#login=<code>` fragment. The code is accepted exactly once by `POST /api/v1/session` against an app built from the same `login.json` and the same injected clock. A second POST returns 401. The URL has no query string.
  - The output contains the code only inside the URL, and exactly once (count occurrences of the code in stdout and stderr is 1, and 0 in the log capture).
  - Edge found: `Popen` is called with an argument list (not a shell string, `shell=False`) whose `--app=` argument is the URL. The URL is passed as a single argv entry. Edge not found: falls back to `webbrowser.open` (which accepts the URL).
  - Neither works: prints the URL and exits 0 (the brief says the URL is printed, so decide the exit code, and pin it).
  - Edge paths come from the standard install locations and environment variables such as `ProgramFiles(x86)`. They are never taken from user input or from the PATH (a planted `msedge.exe` in the working directory must not be run). Test with a fake path.
  - The `msedge --app` command passes no code on a command line that other users can see in a process list. The fragment URL is on the command line, so the code is visible to local processes for up to 2 minutes (the 2-minute expiry and one-use bound the damage). This is an accepted residual risk and the brief should state it. It is a Gap (below), not a test.
  - `john app` run twice quickly: the second code replaces the first (S3). The first now returns 401. Document it.
  - Race: `john app` is called as `john run` is stopping. The code file left in `app/login.json` is harmless because codes expire. Test that a stale file from a previous run, with an expired code, does not break the next `john app` (corrupt `login.json`, a truncated file, a file of 0 bytes, wrong types, a future `expires_at` far beyond 2 min, 10 years). A malformed or over-long-lived file is treated as no code (401), never a crash, and never as a valid code. Reject any `expires_at` more than 2 min + a small skew in the future, so a tampered file cannot make a code long-lived.
  - The lock: two `john app` processes at once serialise on `file_lock`, both succeed, and the file is valid JSON at the end (no torn write; use a write-to-temp-then-replace).
  - File permission: created owner-only (see S7). On Windows, the check is that the file is under the data dir (`<data_dir>/app/`) and that a note is made about ACL inheritance (Gap).
  - The URL host is built from the literal `127.0.0.1` and the validated port, not from settings strings, so a malicious `PA_APP_PORT` value cannot inject (`8765/evil` is rejected at settings load).
  - The code never goes to the log (Y1) and never appears in `--help` output, exceptions or tracebacks. A failure in the middle of the command (a simulated `OSError` when writing the file) prints a fixed sentence, not the traceback with the code.
  - The command works without a model, without the keyring, and without a database write. (`john app` must not open the DB writer. Assert that no write took place.)

## H. Logging

**Y1. No code, cookie, title, quote or body in logs (A12, strengthened).**
- Layer: I and P.
- Capture the project's log handler plus the root and the `uvicorn.*` loggers at DEBUG with `caplog` and a file handler.
- Run the whole of A1 to A10, plus S1 to S6, H1, F1 and P5, with markers in the fixtures (a unique marker in the title, quote, note, sender, a login code and the cookie value).
- Expected: none of the markers appears in any record's message, args, `exc_text` or `extra`, and no log record contains a request body or a query string.
- Include the error paths. A 500 from a view logs the exception type, not `str(exc)`, which can contain a title or path from SQL or a validation error. Pydantic validation errors echo input values, so a validation error on the session body (`{"code": "<value>"}`) is the leak route. Feed a 400 whose body has the marker and check the log.
- Uvicorn's access log is the main source (path and query). Config has `access_log=False` (L1). A real-uvicorn case: send `GET /api/v1/tasks/<marker-id>?x=<marker>` with real uvicorn and confirm that the marker is absent from every log record. TestClient does not exercise the uvicorn logger, so one real-server request is needed.
- Also the Starlette `ServerErrorMiddleware` prints tracebacks to the `uvicorn.error` logger. Check that an exception in a route logs nothing that includes request data.
- Positive control: the capture works. A deliberate `logger.info(marker)` is seen, so the test is not vacuous.
- A project rule about redacting may exist in `pa.ops.logging`. Check what it covers and reuse it.

## I. Build hash

**B1. The build-hash test (A11, D6).**
- Layer: U.
- Do not re-implement the algorithm in a way that shares a bug with `build-meta.mjs`. Better, one fixed test vector: a tiny synthetic tree in `tmp_path` with 3 files (including one CRLF text file, one binary file with a NUL byte and CRLF inside, one file in a subfolder, and one with a non-ASCII name). The expected hash is hard-coded in the test, computed once by actually running `node app/scripts/build-meta.mjs` logic on that tree (or by hand from the spec). Both the Python function and, where Node is available, the `.mjs` must produce the same hash. If Node is not available on the runner, the test uses the hard-coded value only. This guards against the Python test just agreeing with itself.
- Algorithm details to pin with cases:
  - Sorting is by POSIX path with bytewise (code point) order, not locale order, and not the OS order. The test uses names like `B.txt`, `a.txt`, `a/b`, `a-b` where the order differs between case-insensitive and byte sorts.
  - `\0` separators: two trees `{"a": "b"}`+`{"c": ""}` and `{"ab": ""}` must hash differently (no concatenation ambiguity). Also files `a\0` swapped with their path.
  - Path separator on Windows is `/`, never `\`.
  - CRLF to LF only for files without a NUL byte. A binary file with `\r\n` stays unchanged. A lone `\r` stays unchanged (only `\r\n` pairs change).
  - Files in `node_modules`, `.git`, `dist` and `.DS_Store`, `Thumbs.db` are excluded, as the Node script defines. The sources set is `app/src`, `app/public`, `app/index.html`, the configs and the lockfile, so that a new config file that the Node script includes but the Python test forgets is caught: the file list itself is compared to the script's list. Compare the list of included paths (not only the hash) so a mismatch gives a readable failure.
  - Empty directories do not matter. Symlinks: pin or skip.
  - A BOM and an encoding change count, since bytes are hashed.
  - `core.autocrlf` effect: on a Windows checkout with CRLF in files, the hash must still match (this is the reason for the CRLF rule). A test copies the committed sources with CRLF forced into a temp tree and checks the hash still matches the committed constant. The same for the output.
- The committed hashes: `SOURCE_SHA256` and `OUTPUT_SHA256` equal the recomputed ones on the committed tree. These are read-only for this slice. If they fail on the first run, it is a finding for APP-2 / the orchestrator, not something to patch here. State that in the brief.
- Mutation tests (A11): in a temp copy, flip one byte in a source file and a built file, and each changes only its own hash (the other is unchanged). Also adding a file, deleting a file and renaming a file change the hash. Also a changed lockfile changes the source hash. Also a change that CRLF-normalises to the same bytes does not change it.
- The `build_info.py` format: both values are 64 lowercase hex characters, and they are not equal to the hash of the empty tree.
- Check that `static/` actually contains `index.html` and at least one asset, and that every `/assets/...` referenced from `index.html` exists in `static/` (a missing referenced chunk would break the shipped app silently). Parse with `html.parser`.
- Test speed: it hashes the full tree. Keep under a few seconds, and do not need Node installed (the CI may not have Node).
- The hash line carries the inline allowlist marker (a detect-secrets matter). The pre-commit hook is the check there. A policy test that the repo's secret scan still passes is overkill. Skip.

## J. Policy and structural tests (tests/policy/test_appserver_boundaries.py)

**X1. Route table is exactly the contract and read-only (Forbidden list, A6).**
- Layer: P.
- Enumerate `app.routes` and assert the set of `(method, path)` pairs equals the documented set: the 9 GETs, `POST` and `DELETE` on `/api/v1/session`, plus the static mount and fallback. Any other method on any route (PUT, PATCH, and POST on a GET path) is not routed. A new route added by mistake fails the test.
- Only `/api/v1/session` accepts a non-GET.
- Every route other than `POST /session` is wrapped by authentication: iterate the table with no cookie and expect 401 (or 421 for a bad host), so a route added without auth fails. This is better than a decorator check.
- A module-scan policy test (AST) for `src/pa/appserver/`:
  - No import of `pa.actions` dispatch, adapters, or a provider client.
  - No call to a method on a service whose name starts with a mutating verb. A list of names is allowed here, since it checks code, not natural language: forbid `.approve`, `.dispatch`, `.execute`, `.submit`, `.send`, `.write`, `.commit`, `.begin_immediate`, `.enqueue`, `.schedule` and similar. Better, the policy asserts that `appserver` code only calls the allowlisted read functions, the list of which is in the test. This follows the repo's classification-policy style.
  - Classification: each new module under `pa/appserver` is classified in whatever "learning-boundary" or module-classification policy test exists (lessons: D5.6f merge failed because two new modules were never classified). Check the existing policy tests that enumerate `src/pa` modules and make sure `pa.appserver.*` and `pa.ops.runtime` changes pass them. The orchestrator should run the whole policy suite and not only the new file.
  - `TrustedChannel.CLI` is the only channel referenced.
  - No `os.environ` reads in `appserver` modules (settings are injected), no keyring access, and no import of `pa.secrets` or a keyring library.
  - No `eval`, `exec`, `pickle`, `yaml.load`, `subprocess` or `shell`, and no regex on natural language (the repo rule). The scan flags `re.` use in `appserver` for review. Path or Host validation by `re` is structural, not natural language, and is fine, but state that so the review does not trip.
- `pa.appserver` imports `pa.core` types unchanged, and defines no private variant of shared records. A scan for classes named like core types.
- Dependencies: `starlette` and `uvicorn` are direct in `pyproject.toml` and `uv.lock` is unchanged by this slice (no new dependency). A test or git-diff check that `uv.lock` is untouched.
- `src/pa/channel/telegram.py`: only one docstring sentence changes (a diff check in review, not a test).

## K. Other cases

**M1. Duplicate and out-of-order sign-in and request ordering (NEW, small).**
- A duplicate `POST /session` with the same body from a retrying client: the second is 401 and the first cookie stays valid.
- A request carrying two valid sessions (cookie header with two `john_session` values): reject, or take the first, and pin it.
- A cookie with trailing whitespace or quotes: 401.

**M2. 421 and 401 precedence (design item 3).**
- Covered under H1 and S9. Add the matrix: {good, bad Host} x {no cookie, bad cookie, good cookie} x {session POST, API GET, static GET}. Expected outcomes are pinned in one table test so the order cannot be swapped.

**M3. Idle sliding and the clock.**
- The injected clock is the only time source in `auth.py`. A policy scan: no `datetime.now`, `time.time` or `time.monotonic` calls in `auth.py`/`views.py`/`api.py` except through the injected clock (ruff DTZ already checks naive datetimes). The test advances only the injected clock and nothing else.

## Must not do (makes tests meaningless)

1. Do not test the Host check by setting `base_url` on TestClient only. TestClient defaults to `testserver` as Host, so every test would give 421 unless you set `base_url="http://127.0.0.1:<port>"`. Use the correct base URL for happy paths and send explicit `headers={"Host": ...}` for the failing ones. Also assert at least one happy-path request returns 200, or a global 421 makes every negative test pass vacuously.
2. Do not assert "401" for a missing-cookie case without first showing the same request with a valid cookie returns 200. Each negative test needs its positive twin, in the same test.
3. Do not mint the login code with a mock of `secrets.token_urlsafe`, a fixed value, or a stub `file_lock`. Use the real functions and read `login.json` from disk. Do not patch `hmac.compare_digest` or `sha256`.
4. Do not run the nonce scan only on `json.dumps(response.json())` of one route. Scan raw bytes of every response (body and headers) across every route.
5. Do not build the policy scan's fixture with a nonce that is also an ID or a substring of other fields. Do not let the four-character suffix be a common substring.
6. Do not reuse the same fixture store for the minimal-replies test and the normal test without a unique marker per field. If markers are shared, a leak in one field is hidden by another.
7. Do not check the 404 sameness only on status. Compare the full body bytes and the headers.
8. Do not test port in use with `SO_REUSEADDR` on the squatter, and on Windows use exclusive binding. Otherwise uvicorn can bind the same port and the test turns into a false "port free" or hangs.
9. Do not hard-code port 8765 in tests. Use an ephemeral port picked by binding to 0 and closing (accept the small race) or pass the open socket. Parallel pytest workers and a dev `john run` on 8765 would collide. And never start a listener on 8765 during tests.
10. Do not fake the supervisor stop by calling `server.should_exit = True` directly in the lifecycle test. That skips the supervisor's own stop path. Drive it through `request_stop` and the real task group.
11. Do not use `time.sleep` for expiry. Do not compare `now` to wall-clock, or call `datetime.now` in the test.
12. Do not use a mocked uvicorn `Server` for the signal-handler test. The defect lives in uvicorn's real `capture_signals`. Use real uvicorn and compare `signal.getsignal` before and after. Restore handlers in a `finally`, so a failed test does not leave pytest with a broken SIGINT.
13. Do not send CTRL_C_EVENT or CTRL_BREAK_EVENT to the pytest process. Use a child process or leave it to the owner gate.
14. Do not satisfy the build-hash test by calling the same Python function that the test is checking against `build_info` to produce the expected value for the mutation test. The mutation test must assert the hash differs from the committed constant and from the clean-copy hash, and the clean-copy hash must first equal the committed constant.
15. Do not "fix" a failing hash by editing `build_info.py` or the static folder in this slice. Those are APP-2's.
16. Do not use real user names, real chat names, real phone numbers or emails in fixtures. Do not read `%LOCALAPPDATA%\personal-assistant-agent\`. `data_dir` is `tmp_path`.
17. Do not make the log test pass by capturing only the project logger. Capture root plus `uvicorn`, `uvicorn.access`, `uvicorn.error`, `starlette`, `anyio`, `httpx` and `asyncio`.
18. Do not weaken CSP checks to `startswith` or `in`. Compare the full header value to the one string in design item 3. The brief's design item 3 is the one place that fixes the value.
19. Do not mock `StaticFiles`. Serve a real folder.
20. Do not place secrets in the test as bare literals that detect-secrets flags. Generate them in the test at runtime.

## Gaps and owner-gate items (offline tests cannot show these)

1. **Real browser behaviour.** SameSite=Strict, HttpOnly, the fragment never being sent, CSP actually blocking inline script, X-Frame-Options, and the Referrer-Policy in a real Edge and a real Edge `--app` window. Rodrigo (or Andrei) runs `john run`, then `john app`, signs in once, reloads, confirms that a second use of the same link fails, and that the address line or history does not keep the code (an Edge app window has no address bar. A normal browser keeps the URL with the fragment in history. State this: the code is spent, so the history entry is inert after use or after 2 minutes).
2. **Windows console signals with the real supervisor.** CTRL+C and CTRL_BREAK or `taskkill` (without /F) in a real terminal with `john run` and the server up, then confirm graceful exit, the port freed (`netstat`), and no stack trace. The offline test checks only that handlers are untouched.
3. **LAN reachability.** From a second device on the Wi-Fi, a connection to `<pc-lan-ip>:8765` is refused (the bind is loopback only). Windows Firewall prompts: running a Python listener for the first time can raise a Defender firewall dialog. On loopback this normally does not, but confirm (and record) it, since a prompt on a demo would be bad. Owner gate. Also the antivirus or an Edge policy that blocks `--app`.
4. **Edge discovery.** Edge install paths on the owner's machine, and whether `msedge --app=` works with a fragment URL, and that the window uses a fixed profile (the sign-in cookie persists between app windows only if the same profile is used). Edge's `--app` with the default profile shares cookies with the normal browser. Say whether that is acceptable.
5. **Command-line exposure.** The code is visible in the process list of other local users for up to 2 minutes. Accepted by the one-use and 2-minute design. The owner decides if that is acceptable on a shared PC.
6. **File ACL on Windows.** `login.json` "owner-only" cannot be proven with POSIX modes on Windows. Either use the repo's existing Windows ACL helper if one exists, or the owner confirms (`icacls`) that the data folder inherits user-only rights.
7. **Hostname resolution of `localhost`.** Browsers map `localhost` to 127.0.0.1 or ::1. The server binds IPv4 only, so a browser that tries `::1` first falls back. Confirm that `http://localhost:8765` opens (it may be slow). `john app` uses 127.0.0.1 so the real path is fine.
8. **A real DNS-rebinding attempt.** A real rebinding attack (a name that resolves first to a public address and then to 127.0.0.1) needs a controllable DNS and a browser. Offline we test only the Host header logic. Owner gate or security-reviewer manual step, optional.
9. **Long-running behaviour.** 30-day idle session expiry, memory growth of the session table, and a `john run` that runs for days with the server up. Not testable offline. A fake clock covers the logic only.
10. **Real SQLite contention with the real supervisor workload.** The concurrency tests use a synthetic writer. Whether a real ingest burst plus dashboard polling stays responsive on the owner's machine is an owner-gate observation (the app polling the API every few seconds while a model call runs). Check that the app's polling does not stall the supervisor on the GPU job. APP-2 decides the polling rate.
11. **Real uvicorn 0.54 on Windows under the Python 3.12 Proactor loop.** anyio's backend and uvicorn's loop setup (it may call `asyncio.set_event_loop_policy` or choose a loop through its `loop="auto"` setting that is incompatible with the Proactor loop the supervisor uses). Set `loop="none"` or `"asyncio"` and keep the supervisor's loop. The offline test covers this in CI on both Ubuntu and Windows, which is why the real-uvicorn cases (L1 to L4) should run on both and not be skipped on Windows. Anything the CI cannot do (a physical Windows machine) goes to Rodrigo.

## Cross-reference: brief items with no case yet, and suggested brief edits

- A1 to A12 are all covered above (S1, S3, S5, S6, S9 for A6, P2 for A4, P3 for A5, P1 for A7, H4 for A8, L2 to L4 for A9, J1 for A10, B1 for A11, Y1 for A12).
- NEW and not in the brief at all: H2 (Origin / Sec-Fetch-Site on the session endpoints), S2 (the wrong-code policy), R2 (read-only proof), F1 (traversal and MIME on Windows), L1 (signal restore and `SystemExit`), Y1 (uvicorn access log), P5 (body-size cap, no echo), X1 (route table and auth coverage).
- Decisions the brief must make so the tests have one answer: the wrong-code behaviour (S2, recommend not burning plus an attempt limit); Origin policy (H2); boundary exclusive at expiry (S3); detail view of a closed task (P4); `john app` exit code when no browser opens (J1); whether static files need a cookie (F1); the body-size cap (P5); whether views run in a thread (R2 case 7); the `Config` flags `access_log=False`, `log_config=None`, `proxy_headers=False`, `server_header=False`, `timeout_graceful_shutdown` (L1, L4).
- Likely defects, in order of how likely I think each is on a first implementation: (1) uvicorn's default signal capture clobbering the supervisor's handlers; (2) uvicorn bind failure raising `SystemExit` through the supervisor; (3) uvicorn's access log writing the request path to the log; (4) `login.json` read-compare-delete without holding the lock; (5) a view that does a write as a side effect of a read (last-used timestamps); (6) the Windows MIME registry for `.js`; (7) the 500 handler or validation error echoing input; (8) a missing `Origin` check on the session endpoints; (9) a `startswith` path check in static serving; (10) minimal replies missing a field that was added later (use the marker scan).
