# Slice APP-1 — the app server: loopback, sign-in, read API, `john app`

## Brief

| Field | Value |
|---|---|
| Package / tasks | AD-36 sections 2–4 and 6 (`docs/decisions/AD-36-john-ai-app.md`); the contract `docs/slices/APP-api-v1.md` (session and reads); serves the teachers' "dashboard" remark (deep review 2026-11-18) |
| Human owner / reviewer | Rodrigo; three-layer review plus security review (a new listening port) |
| Base commit | `integration/john-app` at `d38bf0c` |
| Branch | `slice/app-1-server`, forked from `integration/john-app` |
| Mode | fixture only. No live account, no model call, no GPU |

**Goal:** while `john run` runs, a server on `127.0.0.1` serves the built app and the read-only API
of `APP-api-v1.md` to a browser signed in with a one-time code from `john app`.

**Allowed paths:**
- new modules in `src/pa/appserver/`: `__init__.py`, `server.py` (Starlette app factory and the
  uvicorn lifecycle), `auth.py` (login codes, sessions, `Host` check, security headers), `api.py`
  (routes), `views.py` (the new JSON shapes: today, tasks, task detail, memory, agents, sources, me);
- `src/pa/ops/runtime.py`: only starting and stopping the server inside the supervisor's task group,
  with its health line;
- `src/pa/ops/config.py`: `PA_APP_ENABLED` (bool, default true) and `PA_APP_PORT` (int,
  1024–65535, default 8765);
- `src/pa/ops/memory_view.py`: one public read of the entries the view already builds, with no
  change to what `john memory` shows;
- `src/pa/app.py` and the CLI help or registry files that list commands: the `john app` command;
- `src/pa/channel/telegram.py`: the one docstring sentence that says the product has no listening
  port;
- `docs/setup.md` (a short "The app" section) and `docs/operations.md` (the port and the sign-in);
- tests: `tests/unit/test_app_build.py`, `tests/unit/test_appserver_auth.py`,
  `tests/integration/test_appserver_api.py`, `tests/policy/test_appserver_boundaries.py`.

**Frozen contracts consumed:**
- `pa.core`, unchanged: requests act as the owner with `TrustedChannel.CLI`, as the terminal does;
- `pa.cli.views` builders and their schema-1 JSON;
- `ObligationService.history`, `EpisodeRepository.list_runs`, `build_digest`, `build_overview`;
- `APP-api-v1.md`, `src/pa/appserver/build_info.py` and `src/pa/appserver/static/` (read-only:
  APP-2 owns them).

**Forbidden in this slice:**
- any route that changes data except `POST/DELETE /api/v1/session`;
- binding anything other than `127.0.0.1`; pairing, devices or the home network (APP-4);
- `app/`, `src/pa/appserver/static/`, `src/pa/appserver/build_info.py`;
- schema migrations, `pa.core`, action policy, approvals;
- model calls from the server; new dependencies (Starlette 1.9, uvicorn 0.54 and httpx are
  already in the lock);
- a regex or keyword check on natural language;
- logging a code, cookie, title, quote or request body.

**Design, fixed:**
1. **Server.**
   - `pa.appserver.server.create_app(...)` builds a Starlette app from injected read handles (store,
     clock, owner context, settings, static folder) so tests need no supervisor.
   - The supervisor runs one uvicorn server task with `host="127.0.0.1"`, its own `Config` and
     uvicorn's signal handling off (the supervisor owns SIGINT/SIGBREAK). Before touching it,
     verify the installed uvicorn 0.54 API with `inspect.signature`: `Server.serve`,
     `Config(...)`, and how signal capture is disabled.
   - A port in use is a health line (`app: port 8765 in use`), never a supervisor failure.
   - The server stops within the supervisor's drain grace.
2. **Sign-in.**
   - `john app` mints a code with `secrets.token_urlsafe(32)`. It stores
     `sha256(code)`, `expires_at = now + 2 min`, under an OS lock (`pa.ops.file_lock`) in
     `<data_dir>/app/login.json`, created owner-only.
   - It then opens `http://127.0.0.1:<port>/#login=<code>`: on Windows an Edge app window
     (`msedge --app=<url>` when Edge is found by its standard install paths), otherwise
     `webbrowser.open`. When neither works it prints the URL.
   - The page posts the code to `POST /api/v1/session`. The server compares hashes in constant
     time, deletes the code (one use, even when wrong-but-present codes exist), and sets
     `john_session` (32 random bytes).
   - The server keeps only the session hash, in memory, with a 30-day idle expiry; a restart signs
     the browser out.
   - A code in a query string is never accepted.
3. **Every request** passes, in order:
   - the `Host` check (`127.0.0.1:<port>` or `localhost:<port>`, else 421);
   - authentication (except session creation);
   - then the route.

   Every response carries:
   - `Content-Security-Policy: default-src 'self'; img-src 'self' data:; object-src 'none';
     base-uri 'none'; frame-ancestors 'none'`;
   - `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`;
   - `Cache-Control: no-store` on `/api`.

   There is no CORS middleware.
4. **Static files.**
   - Served from `src/pa/appserver/static/`, with `index.html` for any non-`/api` path that is not
     a file (client routes).
   - No directory listings; paths are confined to the folder.
5. **`john app`.**
   - When `john run` does not hold the instance lock, it says so in one sentence with the fix
     (`john run`) and exits 1.
   - With `PA_APP_ENABLED=false` it says the app is off and how to turn it on.
   - `--no-open` prints the URL instead of opening a window.
   - The output never contains the code except inside the URL it opens or prints.
6. **Build check.**
   - `tests/unit/test_app_build.py` recomputes both hashes with the algorithm in
     `app/scripts/build-meta.mjs` and compares them with `build_info.SOURCE_SHA256` and
     `build_info.OUTPUT_SHA256`. The algorithm: sorted POSIX paths relative to `app/` (sources) or
     to `static/` (output), each as `<path>\0<bytes>\0`, with CRLF turned to LF for files without
     a NUL byte.
   - It also proves that changing one byte in a temporary copy of a source or of a built file
     changes the matching hash.

**Acceptance behaviour** (each item maps to a test; use Starlette's `TestClient` with a synthetic
store built by the existing fixtures):
1. Every read route of `APP-api-v1.md` answers with exactly the documented keys and types for a
   synthetic owner with tasks in each state, one waiting approval, notes, a run and a failing
   source. `status`, `inbox` and `why` equal the existing `*_to_json` output for the same store.
2. `GET /api/v1/tasks` lists every open and proposed task (a store with 25 proves there is no
   10-cap), with `kind`, `handle` and `prepared`.
3. `GET /api/v1/tasks/{id}` for an unknown ID, another owner's ID and a malformed ID returns the
   same 404 body.
4. With minimal replies on, every untrusted-text field in every route is `null`.
5. A title containing `<script>alert(1)</script>` and a `‮` bidi character comes back as a
   cleaned plain string, never with markup added.
6. Failure cases:
   - no cookie → 401 with the fixed body;
   - wrong `Host` (`evil.example:8765`, `192.168.1.5:8765`) → 421;
   - code reused → 401;
   - code expired (injected clock, 2 min + 1 s) → 401;
   - code sent as `?code=` → 401;
   - a session from before a server restart → 401.
7. Policy test: no JSON body from any route contains an approval nonce, an `Approve:` or
   `/approve` line, a button token, the session cookie or the login code. Build a store whose
   pending approval has a known nonce and search every response for it and for its last four
   characters.
8. Every response, including 401 and 421, has the security headers of design item 3; no response
   has `Access-Control-Allow-Origin`.
9. The supervisor starts the server when enabled and not when `PA_APP_ENABLED=false`; a port in use
   gives the health line and the other loops keep running; a stop request ends the server task.
10. `john app` with no running instance prints the one sentence and exits 1; with a running
    instance (fake lock holder), `--no-open` prints a loopback URL whose fragment holds a code that
    `POST /api/v1/session` accepts once.
11. The build-hash test passes on the committed build and fails for a modified copy of a source and
    for a modified copy of a built file.
12. Logs: running items 1–10 writes no code, cookie, title or quote to the log file (capture the
    project log handler).

**Test design:** implement the ranked cases in [APP-1-test-design.md](APP-1-test-design.md) (S1–S9,
H1–H4, P1–P5, F1, R1–R2, L1–L4, J1, Y1, B1, X1, M1–M3), and respect its "Must not do" list.

**Decisions after test design** (they settle each point the test design left open):
1. **Wrong codes (S1, S2).**
   - A wrong code is 401 and does not burn a valid one.
   - Five wrong attempts within 10 minutes lock sign-in for 15 minutes (injected clock), with the
     same 401 body.
   - Verify and delete take the same OS lock as minting, so two posts of one valid code give one
     204 and one 401.
2. **Expiry (S3).** A code is valid while `now < expires_at`, so the boundary is exclusive.
3. **Origin and CSRF (H2).** On `POST` and `DELETE /api/v1/session`:
   - an `Origin` other than `http://127.0.0.1:<port>` or `http://localhost:<port>`, including
     `null`, gets 403 with a fixed body and changes nothing;
   - with no `Origin`, the request is allowed only when `Sec-Fetch-Site` is absent, `same-origin`
     or `none`;
   - `POST` requires `Content-Type: application/json` (415 otherwise).
4. **Task detail (P4).** `GET /api/v1/tasks/{id}` serves any of the owner's own tasks in any state,
   closed and cancelled included. Unknown, malformed and other owners' IDs get the same 404.
5. **Static files (F1).** They are served without a cookie; they hold no owner data. `/api/*` always
   needs one.
6. **Bodies (P5).** Request bodies over 16 KiB get 413 with a fixed body; no error echoes input.
7. **Read path (R2).** Views run in a worker thread (the supervisor's `blocking` helper or
   `anyio.to_thread`) on read-only connections only. A test proves that a request opens no writer
   transaction and builds no model or agent.
8. **uvicorn (L1, L4, Y1).**
   - `access_log=False`, `log_config=None` (the project's logging stays in charge),
     `proxy_headers=False`, `server_header=False`, and a graceful-shutdown timeout inside the
     supervisor's drain grace.
   - uvicorn must neither create nor change the event loop or its policy, and must not install
     signal handlers. Verify the option names on the installed version and quote them.
9. **`john app` (J1).**
   - When no browser or app window can be opened, it prints the URL and exits 0.
   - When `john run` is not running, it exits 1.
   - The Edge app window uses the owner's default Edge profile. The cookie is HttpOnly,
     SameSite=Strict and scoped to `127.0.0.1`, which is acceptable.
10. **Login file.** It is written with the repository's existing private-file helper for the data
    folder, if one exists (look for the helpers that write the WhatsApp and backup files).
    Otherwise use an atomic write in the data folder, which already carries the owner's rights.
11. **Owner gates (not offline tests):**
    - a real Edge sign-in, reload, and refusal of a second use of the link;
    - Ctrl+C and Ctrl+Break on a real `john run` with the server up, and the port freed afterwards;
    - another device on the Wi-Fi is refused (the bind is loopback);
    - no Windows Defender firewall prompt on the first loopback listen.

    These go to Rodrigo and into the slice report as open checks.
12. **Accepted limit.** The code is visible in the local process list for at most 2 minutes, and is
    used once.

**Check commands:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
uv run pytest tests/unit tests/policy tests/contract -q
uv run pytest tests/integration/test_appserver_api.py tests/integration -q -k "runtime or supervisor or appserver"
```

**Evidence required:** the test name per item; real command output tails; for item 9 the health line
text; the uvicorn API facts you verified (signature lines).

**Out of scope / follow-ups:** write routes, chat and approvals (APP-3); pairing, devices, the
network listener and TLS (APP-4); the screens (APP-2); persisting browser sessions across restarts.
