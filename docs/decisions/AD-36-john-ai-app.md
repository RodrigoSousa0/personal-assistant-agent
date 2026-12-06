# AD-36: The John AI app, for desktop and phone

- **Status:** adopted by Rodrigo on 24 November 2026; the design below is the orchestrator's,
  built in slices APP-1 to APP-4 on `integration/john-app`.
- **Owner request, in Rodrigo's words (24 Nov):** "use the hyaline design system and all plugins and
  skills necessary and start building a user app for John AI, build a mobile and desktop version.
  Remember johnAI is not a coding agent it is primarily a simple assistant, so keep the app as
  simple and easy to use as possible. Also implement all the improvements from the teacher notes".
  His answers to the three questions that followed, same day:
  1. How the phone reaches John: **home Wi-Fi with QR pairing**.
  2. Stack: **React 19 + Tailwind + KokonutUI** (the full Hyaline stack).
  3. Approvals: **in the app, with a one-use code**.
- **Background:** the teachers asked for "a better interface that shows more info like the stored
  memory, tasks etc. like a dashboard" ([deep review](../delivery/archive/deep-review-2026-11-18.md),
  [proposals](../delivery/archive/teacher-feedback-proposals-2026-11-18.md) section 1). Hyaline v4 (Rodrigo's
  design system, BigBrain `60-reference/hyaline-design-system.md`) has an Assistant group drawn from
  this project's notes.
- **Amends:**
  - `docs/setup.md` and the `channel/telegram.py` docstring: "no listening port". John now listens
    on loopback while `john run` runs, and on the home network only after a phone is paired.
  - Proposals section 1.3 (a web dashboard needs a decision record first): this is that record.
- **Unchanged:** action policy; the exact one-use approval rule; owner identity from a trusted
  transport; no model-facing capability, URL, recipient or schedule; no hosted fallback; no
  telemetry; no generic HTTP, shell or browser tool for any agent.

## 1. What the app is

One app for a simple assistant, not a console. Four places and a "More" sheet:

| Place | What the owner does there | Data |
|---|---|---|
| **Today** | sees what needs them now: approvals and questions waiting, due today, overdue, the agenda, a source that needs fixing | briefing digest, inbox, status |
| **Chat** | talks to John, as in Telegram | the supervisor's chat turn |
| **Tasks** | sees every task by state; opens one to see why it exists (the quoted evidence), its history, reminders, what John prepared, proposals, approvals and receipts; accepts, dismisses, completes, snoozes | obligations, history, actions |
| **Memory** | sees what John remembers and where it came from; pins, forgets, exports | the D11.12 memory view |
| **More** | sources and their health, what John's agents did (each model episode: role, calls, seconds, outcome), devices, settings | status, tool overview, episodes |

The desktop layout puts the places in a sidebar with a detail pane; the phone layout puts them in a
bottom tab bar with sheets. Both come from the same components. Hyaline's laws apply: glass only on
a backdrop, one blur per stack, text never on the backdrop, one accent, motion only in answer to the
owner.

## 2. Where it runs

- **Server.** A new package `pa.appserver` (Starlette 1.9 and uvicorn 0.54, already in `uv.lock`
  through FastMCP, made direct dependencies). It runs **inside the `john run` supervisor process**,
  so it shares the store, the one writer, the model lock and the owner-channel services. The app's
  chat therefore never competes with the supervisor for the GPU.
- **`john app`** opens the app: on Windows, an Edge app window (`--app=`); elsewhere the default
  browser. If `john run` is not running, it says so and offers to start it. It never starts a second
  model user.
- **Frontend.** A separate Node project in `app/` (React 19, Tailwind 4, KokonutUI components from
  the shadcn registry, Motion, anime.js, lucide-react; Vite; Vitest), like `finetune/` is separate
  from the runtime lock. Exact versions, each at least 14 days old (the Dependabot rule), and a
  committed `package-lock.json` installed with `npm ci`.
- **Shipping.** The built files are committed under `src/pa/appserver/static/` so an owner never
  needs Node. `src/pa/appserver/build_info.py` records two hashes:
  - one of the sources (`app/src`, `app/public`, `app/index.html`, the configs and the lockfile),
    so a stale build fails;
  - one of the emitted files, so a hand-edited or swapped bundle fails too.

  `npm run check-build` and a Python test verify both. No build-time environment variable can
  reach the bundle (`envPrefix` matches nothing).
- **Secret scan.** The secret scan skips only the build's React chunk,
  `static/assets/vendor-react-*.js`. Minified React DOM always contains its own
  `type === "password"` input check, which detect-secrets reads as a secret.
  - Rodrigo approved skipping the built assets on 24 Nov 2026. After an automated security review
    the same day, the exclusion was narrowed to that one chunk.
  - The app's own built code, its CSS and its sources in `app/src` are scanned.
  - The two build hashes carry the inline allowlist marker the repository already uses for known
    non-secrets.
- **No external assets.** Fonts (Geist, Geist Mono; OFL) and every script are served locally.
  Licence rows go in `THIRD_PARTY_NOTICES.md` in the slice that adds each package.

## 3. Who may use it

1. **Desktop, loopback.** The server binds `127.0.0.1` on `PA_APP_PORT` (default 8765, fixed so the
   origin stays stable for the installed app). `john app` opens a one-time login link whose code
   sits in the URL fragment (never sent in a request line or logged). The page posts it once and
   receives a session token, which it keeps in `localStorage` and sends as
   `Authorization: Bearer` on every call.
   - A code is single use and expires in two minutes. A wrong code never spends it, and there is
     no lockout: the code is 256 bits, and a lockout would let any local process shut the owner
     out.
   - A token lives 30 days from its last use and at most 90 days.
   - **Why not a cookie** (security review, 24 Nov):
     - browsers send a cookie for `127.0.0.1` to every port on it, so another local server would
       receive it; `localStorage` is scoped to the app's own origin, port included;
     - a header is never sent automatically, so cross-site request forgery is impossible;
     - the cost: script in the page could read the token. The strict CSP, and rendering
       untrusted text only as text, keep that closed.
2. **Phone, home Wi-Fi, after pairing.** The server does not listen on the network until the owner
   pairs a phone. In the desktop app the owner chooses "Pair a phone". The server then:
   - starts a second listener on the PC's private address (RFC 1918 only, never a public address);
   - shows a QR code (drawn in the browser) for `http://<lan-address>:<port>/pair#<code>`, valid
     five minutes and usable once.

   The phone exchanges the code for a device token: 32 random bytes, stored only as a hash in the
   data folder with a label and a last-seen time. The owner can revoke it from Devices. Five
   failed pairing attempts lock pairing for an hour. With no paired device left, the network
   listener stops.
3. **Every request**, from either side:
   - must carry a valid session or device token as `Authorization: Bearer`;
   - must pass a `Host` check against the bound addresses (against DNS rebinding);
   - must pass the origin rule: an `Origin` of the app's own origin and a `Sec-Fetch-Site` of
     `same-origin` or `none`, when those headers are present;
   - gets no CORS;
   - is served with `Content-Security-Policy: default-src 'self'`, `X-Frame-Options: DENY` and
     `Referrer-Policy: no-referrer`.

   A request without credentials gets a fixed 401 with no detail.
4. **Owner identity.** An authenticated request acts for the configured owner as a local owner
   surface with the same trust as the `john` terminal (`TrustedChannel.CLI`). Owner identity never
   comes from a request field.

   A separate `APP` channel was considered and not taken. It would widen about ten policy
   allowlists for no gain in safety. The activity log records which surface acted.

**Known limit:** traffic on the home network is plain HTTP. Wi-Fi encryption keeps out people who
are not on the network, but someone on the same Wi-Fi could read it. A self-signed certificate
pinned at pairing is a follow-up. Without HTTPS a phone browser may refuse to install the app as a
standalone app; it still works as a page saved to the home screen.

## 4. What it may do

- **Read.** JSON under `/api/v1`, built from the existing view models wherever they exist:
  - `status_to_json`, `tasks_to_json`, `why_to_json`, `inbox_to_json`;
  - the briefing digest (`build_digest`), the D11.12 memory view, the tools overview;
  - new view models for task history (`ObligationService.history`), model episodes
    (`EpisodeRepository.list_runs`) and the effects ledger.

  Untrusted text (titles, previews, quotes, sender handles) is passed as plain strings and rendered
  only as text; no raw HTML from the server, ever.
- **Change.** Every owner action goes through the same command router as Telegram and the terminal:
  accept, dismiss, done, snooze, pin, forget, pause a source. The parity test therefore covers the
  app too.
- **Chat.** A message goes to the supervisor's own chat turn on the owner's control conversation,
  with the same budget, taint and reply rules as a Telegram turn. One turn at a time per owner.
- **Approve.** The approval card shows the code-rendered preview and the 4-character code that
  Telegram and the terminal show for the action. The owner types it (Hyaline PinInput) and the
  server runs the terminal's existing nonce-suffix approval (`cli/session.py:891-908`): it is bound
  to the action ID, the payload hash and the one-use nonce, and it is spent once. There is no
  one-tap approve.
- **Never:** reveal a nonce, token, key or `Approve:` line in JSON; create a schedule; reach a URL
  a request names; run while `john run` is stopped; change policy or settings beyond what the
  terminal already allows.

## 5. Slices

| Slice | What | Depends on |
|---|---|---|
| APP-0 | This record; `starlette` and `uvicorn` as direct dependencies; the `app/` scaffold with pinned packages and Hyaline tokens | — |
| APP-1 | `pa.appserver`: loopback server inside `john run`, login link and session token, `Host`/CSP rules, read API, static files, `john app` | APP-0 |
| APP-2 | Frontend: app shell (desktop sidebar, phone tab bar), Today, Tasks (board and detail), Memory, More (sources, agents), on the read API | APP-0 (API contract) |
| APP-3 | Chat, task actions, memory actions and approvals through the router | APP-1, APP-2 |
| APP-4 | Phone pairing on home Wi-Fi: QR code, device tokens, network listener, Devices screen; security review | APP-1 |

The teacher-note improvements that need new data (task steps and a planner role, editable due and
title, waiting-for, the agents view) follow in their own slices, with their own records where policy
or schema changes.

## 6. Evidence a slice must give

- Offline tests with Starlette's `TestClient`, no network beyond loopback.
- One negative test per rule in section 3: no credentials, a wrong `Host`, a reused or expired code,
  a revoked device, the network listener off with no paired device.
- A test that no JSON response contains a nonce, token or `Approve:` line.
- A test that a title containing `<script>` renders as text.
- Vitest for components.
- The build-hash check.
