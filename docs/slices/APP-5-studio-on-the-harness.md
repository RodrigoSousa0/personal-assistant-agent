# Slice APP-5 — John Studio's design and mechanics on the harness

**Owner request, Rodrigo, 27 November 2026.** Andrei sent a standalone prototype, "John Studio".
Rodrigo: "Just adapt the app design and mechanics and wire it into the current harness, review how
everything is going to work." The stack stays React (AD-36). The rule is AD-38's: one harness,
three interfaces (terminal, Telegram, app); "the app shouldn't be separate from the cli and
telegram, just an easier way to visualise memory and information and communicate with john AI".

This page has two parts:

- **Part 1** is the review Rodrigo asked for: how every Studio screen and mechanic works once it
  sits on the harness.
- **Part 2** is the slice brief for building it now in `app/`.

Studio was read as reference material: `README.md`, `index.html`, `style.css`, `app.js` and
`launch.py`. It was not run, and none of its files are copied. The contract is
`docs/slices/APP-api-v1.md` at `b1156a2`, which includes the AD-38 additions merged with H0.

# Part 1 — How it works end to end

## 1.1 What Studio is, and what changes

**Studio as received.**
- **Its own server.** `launch.py` serves a static page on `127.0.0.1:8765`, which is the app
  server's port (`PA_APP_PORT`). The two cannot run together.
- **Reads by shelling out.** It reads John by running `uv run john tasks|inbox|status|doctor
  --json`, once for each read. While `john run` runs, that is a second process opening the store,
  with a 45-second timeout per call. `doctor` probes Ollama.
- **Data kept in the browser.** It keeps done, snooze, quick-added tasks, memory facts, sent
  reminders, the lead time and the theme in `localStorage` under one key (`john-app-v1`).
- **Chat.** Its chat answers from what is on screen and routes the owner's words with regexes
  ("remind me", "done", "remember"). By its own README it "is not John's model".
- **Demo mode.** A demo mode shows invented items.

**What APP-5 keeps.**
- The layout and hierarchy:
  - a header (greeting, "N things need you", date);
  - one focus card with a deadline ring;
  - the day as a timeline;
  - short sections with "Show N more".
- The Tasks screen: grouped lists, a detail panel on wide screens, search and filter chips.
- The Memory screen: a list of notes with Forget.
- The More screen: John's status and checks.
- The theme switch, the Ctrl/Cmd+K search and command palette, the one-line quick add, Done and
  Snooze on a row, and a toast after an action.

**What changes.**
- **Reads.** Everything is read from `/api/v1` of the app server. That server runs inside
  `john run` (AD-36 section 2), shares the store and the writer, and never starts a second model
  user.
- **Actions.** Every action is one of two things, so Telegram and the terminal give the same
  answer (R4):
  - a router command through `POST /api/v1/chat/messages`;
  - an AD-38 confirmation or approval route.
- **Chat.** A question is an owner turn in the one owner-wide conversation, with the resource
  `john-app`. The supervisor's one chat agent configuration answers it (R1), and the app reads
  the reply back. It is never sent to Telegram (R2).
- **The browser keeps nothing about John.** It keeps only the session token and per-viewer UI
  preferences.
- **Dropped:**
  - the launcher, the CLI bridge, `/api/mode` and demo mode;
  - every browser-side copy of John's state;
  - the regex chat;
  - browser reminders;
  - export.

## 1.2 Screen by screen

Notes on the table:
- "Now" means it works on the read API at `b1156a2`.
- "Meanwhile" is what the screen shows until its route lands: a fixed, honest state, never
  invented data. Section 2.4 has the wording.
- **Owner tap.** A tap in an authenticated loopback session is the owner's command, with the same
  trust as the terminal (AD-36 section 3, `TrustedChannel.CLI`).
- **LAN.** Every row with an effect is refused for a `lan` session
  (`403 permission_denied`, `lan_read_only`). The app hides those controls when `/me.origin` is
  `lan` (S1, N1).

| # | Studio mechanic | Data in the harness | Action, and who decides | Now / waits for | Meanwhile | Dropped or changed, and why |
|---|---|---|---|---|---|---|
| 1 | Header: greeting, "N things need you", date, "N due" | `/me.needs_attention`; `/today.now` and `/today.date`; `/me.zone` | none | now | — | The greeting hour and the date use the owner's zone, not the browser's. The "Live / Demo data" pill becomes John's state (`/me.run_state`, `/me.provider`). Demo mode is dropped |
| 2 | Today focus card with ring | 1. the approval in `/inbox.items` that expires soonest (`expires_at`); 2. else the proposed task in `/tasks` due soonest; 3. else the first id in `/today.overdue`; 4. else the first id in `/today.due_today`. The due comes from `/tasks` by id | approval: the card's code flow (row 21); proposal: Accept / Dismiss; task: Done / Snooze (rows 19, 20) | read now; approvals H1b; task actions H1c | the approval line or the commands line | The ring empties toward an instant deadline (Hyaline: "the expiry ring emptying"). A date-only due shows its day word and no ring, never an invented time. The beam only on an open approval (Hyaline 07). "Mark done" and "Snooze 3 h" no longer write `localStorage` |
| 3 | Day timeline (00–24, "now" marker) | `/today.calendar[].at` (a start only: no end and no ID); `/tasks` dues that are instants on that day; `/inbox.items[].expires_at` on that day | none | now | — | The day is `/today.date`, 00:00 to 24:00 in `/me.zone`: 25 hours on 25 Oct 2026, 23 on 29 Mar 2026. Shape and colour mark the kind; the same items are also an accessible list |
| 4 | "Needs you" / "Also needs you" | approvals: `/inbox.items` (preview, `expires_at`; `more` = not listed); proposals: `/tasks` with state `proposed`; held changes: `GET /api/v1/confirmations` | approval: the code flow (row 21); proposal: `/accept <id>` and `/dismiss <id>`; held change: Yes or No, with a tap or a code as `confirm_with` says (R5.2, R5.3) | read now; Accept and Dismiss H1c; held changes and approvals H1b | approvals and commands lines | Not built from `/today.waiting`, which holds at most 8 lines with proposals first, so approvals can fall off. APP-2's Today also adds `/tasks` proposals to it, so every proposal shows twice against a real server; APP-5 fixes that |
| 5 | "Due in 24 hours" | `/today.due_today` and `/today.overdue` (the digest's own lists), with the rows' details from `/tasks` | Done / Snooze (H1c) | read now | commands line | The heading says "Due today" and "Overdue", which is what the data is. The app does not compute its own 24-hour window: it would disagree with the briefing. Gap G2 proposes the window as a digest section |
| 6 | "Anything John cannot see" | `/today.sources` (code-written text); `/sources` (`state`, `problem`, `fix`); `/status.problems` (`area`, `code`, `fix[{command, note}]`) | none in the app. A fix is a terminal command, shown as text (`john onboard google`) | now | — | Hyaline rule 5: the blind spot is also named beside "Needs you". Copy is offered only where the Clipboard API exists, which needs a secure context: on loopback, not on the phone over plain HTTP |
| 7 | Chat | `POST /api/v1/chat/messages`; `GET /api/v1/chat/turns/{turn_id}` (polled at `poll_after_ms`); `GET /api/v1/chat/turns` (history, all three interfaces) | the owner's turn, answered by the supervisor's one agent configuration with the same budget, taint and caps (S8: app and terminal at most 10 of 20 an hour, 5 queued) | H1a; typed commands H1c; activity line H2b | chat line, composer disabled (as APP-2) | The regex replies and "answers from the screen" go: John's model answers, with citations. Nothing about the chat is stored in the browser |
| 8 | Chat suggestion chips | sent as the owner's question, in the language shown | as row 7 | H1a | disabled with the composer | Each chip is a real question and counts against the hourly cap |
| 9 | Tasks: groups, search, filters, detail panel | `/tasks` (`state`, `kind`, `title`, `due`, `due_is`, `due_uncertain`, `prepared`, `handle`). Overdue and due today come from the ids in `/today`. Approvals come from `/inbox`. The detail comes from `/tasks/{id}` (why, evidence, history, reminders, preparation, actions and receipts) | by state: `proposed` gets Accept / Dismiss, every other open state Done / Snooze | read now; actions H1c | commands line, with the exact Telegram command (`/done #3f2a9c`) | Search filters the loaded titles on the client. Studio's "Done" filter is hidden: no view lists finished tasks (gap G3). "Restore" and the browser-hidden done and snoozed items go |
| 10 | Memory with Forget | `/memory`: notes (`id`, `kind`, `text`, `source`, `pinned`, `last_used_at`), fact counts, skills, `conversation_turns` | `/memory forget <id>`, `/memory pin <id>`, `/memory unpin <id>`, run at once in a loopback session (contract N3; a forget needs the deletion manifest). Before a forget the app asks once in the UI | read now; actions H1c; sources and a preview of what a forget reaches H5a; "also forget the message" H5b | commands line | "Saved in this browser" goes. Adding a note has no router command, so "Tell John something" opens Chat ([decision] D4) |
| 11 | More: John's status | `/status` (`verdict`, `runtime.state`, `runtime.last_tick`, `problems`, `decisions`, `tasks`) and `/me` | none | now (APP-2 never read `/status`) | — | Codes such as `area` and `code` get en and pt words; an unknown code is shown as written |
| 12 | More: doctor checks | no view yet. `doctor_to_json` (`pa.cli.views`) is already the terminal's view model | none: `doctor` stays a terminal verb (R4) | gap G4 | "Run `john doctor` in the terminal for the full checks." | The shell-out to `john doctor --json` goes |
| 13 | Reminder lead time (the bell; 0, 1, 3 or 6 h) | John's own reminder jobs (`/tasks/{id}.reminders`), sent to Telegram (R2) | a reminder is moved with `/snooze` now, and set with `/remind` after TV2-a | — | — | **Dropped.** A browser-only rule duplicates John's reminders, John cannot see it, and it works only while the page is open |
| 14 | Browser notifications | none: proactive messages go to Telegram (R2); no view lists what was delivered (gap G5) | — | [decision] D2 | the tab title shows `(N) John AI` from `/me.needs_attention` | Recommended: no system notifications. The Notification API needs a secure context: it works on 127.0.0.1, not on the phone over plain HTTP |
| 15 | Theme (Dusk / Day) | per viewer: `localStorage` `john.theme` and `john.solid`, as in APP-2 | — | now | — | Studio's dusk and day are Hyaline's dusk and day with two accent presets (Lagoon `#5fe0d0`, Orchid `#e3a6ff`) used as gradients, plus continuous motion. [decision] D1 |
| 16 | Export or erase "this app's data" | export: never through the API (contract: "Memory export is never run from the API"; `john memory export` is a terminal verb). Erase: the conversation is forgotten with `/forget chat` (it answers what would be erased) and then `/forget chat confirm` | `/forget chat confirm` is held as a `command` item and confirmed with the app code (R4 named exception 2) | `/forget chat` H1c; confirm H1c + H1b | "In Telegram or the terminal: `/forget chat`" | Export goes. "Erase" becomes "Sign out and clear this browser": `DELETE /api/v1/session`, then the app's own keys are removed |
| 17 | Ctrl/Cmd+K search and commands | the loaded `/tasks`, `/memory` and `/inbox`; places; app commands (theme, refresh, sign out); task actions when commands are on | the same calls as the screens. With no match, "Ask John: <text>" sends the text as a question | search and navigation now; "Ask John" H1a; actions H1c | — | The palette never reads free text as a command: no regex, and no `/` line from the palette |
| 18 | Quick add ("Call mum tomorrow 18:00") | the owner's words verbatim as a chat question. John's `task_create` tool reads the time with the D4.10 resolver against the message's own time | as row 7 | H1a | disabled, with the chat line | **Dropped:** the regex time parser and local tasks ("added here"). [decision] D3 |
| 19 | Done | `/done <task id>` through `POST /api/v1/chat/messages` | owner tap; the router's handler makes the transition or refuses with a category | H1c | commands line | The toast shows the router's reply. There is no Undo: the router has no reopen command |
| 20 | Snooze (Studio: 3 hours) | `/snooze <task id> in 3h`, `/snooze <task id> tomorrow 09:00`, or the owner's own words, read by `snooze_target` | owner tap | H1c | commands line | The app sends `in 3h`: a bare `3h` reads as 03:00 and is asked back (`HOURS_OR_CLOCK`). A snoozed task stays listed with its new reminder |
| 21 | Approve a proposal | `GET /api/v1/approvals/{action_id}`; `POST .../code`; `POST /api/v1/approvals/{action_id}`; `POST .../deny` | the owner types the 6-character app code shown on the card (R5.1). No one-tap approve, never a nonce, never `reissue`; loopback only | H1b | "Approve it in Telegram, or with `john inbox` in the terminal." | Studio's "decide in Telegram" stays only as the meanwhile line |
| 22 | Refresh button | re-reads the routes of the visible screen | none | now | — | It goes through the one-read-in-flight guard (section 2.3, item 6) |
| 23 | Toast | code-written replies (router, approval, confirmation), rendered as text | — | now (local), and with every action | — | There is no Undo (row 19) |

## 1.3 The three core flows

**A. Asking John a question in the app (H1a; the activity line H2b).**

1. The owner types "When is my flight to Lisbon?" and presses Send.
   - The app makes a `client_id`: a UUID v4 from `crypto.getRandomValues`. `randomUUID` needs a
     secure context, and the phone uses plain HTTP.
   - It sends `POST /api/v1/chat/messages` with `{client_id, text, language}`.
2. The server runs its checks in order:
   1. the session's POST rate;
   2. the body's shape;
   3. a seen `client_id`, which replays the first outcome;
   4. a pasted `/approve` line, refused in an app session;
   5. secret shapes, refused before anything is stored;
   6. a line starting with `/` is a command (flow B);
   7. anything else: the caps, then `record_owner_message` with `APP_CHAT_ID`, then `wake_ask()`.
   It answers `202 {"kind": "question", "turn_id": "turn_215", "state": "queued",
   "poll_after_ms": 1000}`.
3. The app shows the question and typing dots. It polls `GET /api/v1/chat/turns/turn_215`:
   - one request at a time, waiting `poll_after_ms` (1 s, then 3 s, then 10 s);
   - paused while the tab is hidden;
   - a poll is a read: it never wakes the ask step and never counts against a cap.
   From H2b, `activity` gives a stage, a tool, calls and seconds. The app writes the sentence
   itself, in en or pt ("Reading your calendar · 2 of 8 steps · 4 s").
4. The supervisor answers in its owner-first queue under the model lock, with the turn's chat ID
   (R1, R3). The reply is stored and nothing is sent to Telegram (R2).
5. The next poll gives a final state, and polling stops:
   - `answered`: the reply as text, with citations; a task citation links to that task;
   - `refused`: a fixed line for its category;
   - `expired`: the stored apology;
   - `erased`.
6. Failures:
   - a 429 gives its own line for its reason (`hourly_cap`, `interface_cap`, `queue_full`,
     `session_rate`);
   - a 503 or a lost answer: Retry sends the same `client_id`, and the first outcome comes back
     with `repeated: true`;
   - a 401 shows the sign-in screen.
   A question asked from a `lan` session is allowed; its turn runs with every write tool answering
   "unavailable here" (N1).

**B. Ticking a task done (H1c).**

1. On the row or in the detail panel, the owner taps Done.
   - The button exists only for open tasks that are not `proposed`; a proposed task gets Accept
     and Dismiss instead.
   - In a `lan` session the button is hidden.
2. The app sends `POST /api/v1/chat/messages` with `{client_id, "text": "/done obl_...",
   "language"}`. The text comes from one builder in `api/harness.ts`, with the task's `id` from
   `/tasks`.
3. The server runs the same `OwnerRouter` and command handler as Telegram and the terminal (R4,
   the parity test of H1c). The answer:
   - `200 {"kind": "command", "executed": true, "reply": "Done: Pay the electricity bill."}`;
   - or `executed: false` with a category, for example a wrong state or `stale_revision`. That is
     an answer, not an HTTP error.
4. The app shows `reply` in a toast as text, then re-reads `/tasks`, `/today` and `/me`.
   - `executed: false` shows the router's reply and no success word.
   - `403 lan_read_only` shows "Do this on the computer."
   - A lost answer is retried with the same `client_id`. The replay has `repeated: true` and
     `reply: null`, and the app shows its own "Done." line.
5. No second confirmation is asked: `/done` is not one of R4's held commands, and the owner's tap
   is the owner's command. Telegram and `john` would do exactly the same.

**C. Approving a proposal (H1b).**

1. "Needs you" lists the approval from `/inbox`. Opening it reads
   `GET /api/v1/approvals/{action_id}`, which gives:
   - `label` and `expires_at`;
   - `payload_hash`;
   - `preview`, a list of typed parts, shown even when minimal replies are on.
   A quoted part is boxed with its origin (`third_party`, `model` or `owner`). A long part is
   folded, always with "Show full", because the server never cuts it (N2). An `altered` part says
   that it was changed for display.
2. The owner taps "Get a code". The app sends `POST .../code` with `{payload_hash}`. The server
   answers `{code: "K7Q-4MZ", expires_at}`:
   - bound to the action, the hash and this session;
   - valid for two minutes, used once;
   - kept in the server only as a hash.
3. The owner reads the code on the card and types it into the PinInput. The app sends
   `POST /api/v1/approvals/{action_id}` with exactly `{payload_hash, code}`.
4. The server checks, in order:
   - the shape;
   - that the session is `loopback`;
   - that the action is an `exact` one;
   - an identical retry;
   - that no decision exists yet;
   - the action's window;
   - that this session holds the code, and that the code has not expired;
   - the hash;
   - the code itself (three wrong tries end it).
   Then, in one writer transaction, it spends the code and makes the exact approval, by the stored
   verified line or by a token minted and spent there and then. The answer is
   `{state: "ready", reply}`.
5. The app shows the reply. The card collapses to one row (Hyaline ApprovalCard "after the
   decision"). The dispatch and its receipt appear later in the task's `actions`.
6. Each refusal has its own line, chosen from `category` and `reason`:
   - `hash_mismatch` ("Open it again");
   - `already_decided`;
   - `approval_expired`;
   - a wrong code;
   - `superseded_or_decided`;
   - `recovery_hold`.
   Deny sends `POST .../deny` with `{payload_hash}` and needs no code. The app never sends a nonce
   or an `/approve` line, and never calls a reissue path.

## 1.4 What works now, and what waits for which slice

- **Now, on the read API at `b1156a2`:**
  - the header, the focus card, the timeline and the "Needs you" list (read only);
  - "Due today" and "Overdue", and the blind spots;
  - Tasks with groups, search and the detail panel;
  - Memory (read);
  - More: status, sources, what John did, settings, "this browser", about;
  - the palette for search and navigation;
  - theme, refresh, toasts and the title count.
- **H1a:** chat questions and history, the suggestion chips, quick add, "Ask John" in the palette,
  and "Tell John something" in Memory.
- **H1b:** approval cards with the app code, Deny, and held changes (a tap or a code).
- **H1c:** typed commands in the composer; Done, Snooze, Accept and Dismiss; Memory forget, pin
  and unpin; `/forget chat`. Its confirm step also needs H1b.
- **H2a:** `/me.interface` and `/me.origin`, so the app can hide controls in a `lan` session. No
  `lan` session exists until APP-4.
- **H2b:** the activity line while a turn is queued.
- **Later, outside APP-5:**
  - H4a/H4b: the follow-through trail in the task detail;
  - H5a: where each memory item came from, and a preview of what a forget reaches;
  - H5b: forgetting a note offers to forget its message;
  - TV2-a: `/remind`, `/due`, `/rename` and steps, through a later contract addition;
  - APP-4: the phone.

## 1.5 Gaps: data Studio needs that no view gives

R6 says that new information gets a view model first, rendered by the terminal too. Each gap below
is a proposal for the integration owner: a contract change is an orchestrator commit, never part
of APP-5. Until a gap is closed, APP-5 shows the fixed state named in section 1.2.

| Gap | Studio needs | Proposed view model / contract addition | Rendered by the terminal as |
|---|---|---|---|
| G1 | to know which AD-38 routes the server serves, without sending a write | `/me.features`: a list of route groups the server registered (`chat`, `commands`, `confirmations`, `approvals`, `activity`), written by code from its route table | not owner information, so R6 does not apply |
| G2 | "due in the next 24 hours" | a `due_soon` list in `build_digest` (instants within 24 h, date-only tomorrow), shown as a `/today` section | the daily briefing and `john status` |
| G3 | the "Done" filter | a `closed` list (tasks closed in the last 7 days, with how they closed) in the tasks view model, in `/api/v1/tasks` | `john tasks --closed` |
| G4 | doctor checks in More | `GET /api/v1/checks`: `doctor_to_json` over the checks that need neither the model nor `--load`, computed by the server at most once a minute and carrying `checked_at`. `detail` holds paths and addresses, so it is `null` for a `lan` session | `john doctor` (already the same view model) |
| G5 | browser notifications, if D2 chooses them | a `NoticesView`: the proactive messages delivered in the last 24 hours, as a code-written kind and time, never the body | a section of `john inbox` |
| G6 | a safe app before H1c | **what H1a does with a line starting with `/` before H1c lands.** If H1a stores it as a question, "/done obl_..." reaches the model, which has a task tool. Proposal: H1a parses with the router and answers a command line with the router's unknown-command reply (`kind: "command"`, `executed: false`) until H1c wires execution | n/a. APP-5 never sends a `/` line while `commands` is off |
| G7 | to add a memory note without the model, if D4 chooses it | a router command `/remember <text>` in all three interfaces (R4), writing an owner note | `john` and Telegram, through the same router |

## 1.6 Security notes on adopting Studio

- **The port.** Studio's launcher binds John's port. APP-5 ships no launcher, and Studio must never
  run beside `john run`.
- **Storage.** Studio kept the owner's facts and quick-added tasks in `localStorage`, readable by
  any script on the origin. APP-5 keeps no John data in the browser, and a test proves it.
- **Markup.** Studio writes `innerHTML` for its hints and its ring. APP-5 renders untrusted text
  only as React text nodes, and the build test already forbids `dangerouslySetInnerHTML`.
- **Secure-context APIs.** `crypto.randomUUID`, `Notification` and the Clipboard API need a
  secure context: loopback is one, the phone's plain HTTP is not. APP-5 makes the `client_id`
  with `crypto.getRandomValues` and checks for the other two before using them.
- **The app's first write calls.** APP-5 adds them, so it gets a security review (AGENTS.md;
  AD-38 reviews every slice on these routes).

# Part 2 — The slice

## Brief

| Field | Value |
|---|---|
| Package / tasks | AD-36 section 1 (screens); AD-38 R1 to R7 (one harness, three interfaces); `docs/slices/APP-api-v1.md` at `b1156a2`, including the AD-38 additions; Rodrigo's decision of 27 Nov 2026 (above). The app half of AD-36's APP-3; its server half is H1a, H1b and H1c |
| Human owner / reviewer | Rodrigo (accountable). Andrei reviews the adaptation of his Studio, since AD-38 section 3 gives him `app/`. Three-layer review, the `vectorlab-ux-skills:ux-audit` checklist, and a security review |
| Base commit | `integration/teacher-improvements` at `b1156a2` |
| Branch | `slice/app-5-studio-on-the-harness` |
| Mode | fixture only: no server, no model, no live source |

**Goal (one sentence):** the app takes Studio's layout, screens and mechanics on the existing read
API. Actions and chat sit behind one client module: each shows an honest waiting state until its
AD-38 route answers, then switches on by itself. Nothing about John is kept in the browser.

**Allowed paths:**
- `app/**`, except:
  - `app/design/hyaline/**` (read-only reference);
  - `app/package.json` and `app/package-lock.json` (no new package; stop and report if one seems
    needed).
- `src/pa/appserver/static/**` and `src/pa/appserver/build_info.py`, regenerated only by
  `npm run build`, never edited by hand.

**Frozen contracts consumed:**
- `docs/slices/APP-api-v1.md` at `b1156a2`:
  - the reads (`me`, `status`, `today`, `tasks`, `tasks/{id}`, `inbox`, `memory`, `agents`,
    `sources`);
  - the session routes;
  - the AD-38 additions (chat, confirmations, approvals, the app code, typed previews, the `lan`
    rule, refusals with `reason`, polling).
  Derive the TypeScript types from it and from the named builders in `src/pa/cli/views.py`
  (`status_to_json`, `inbox_to_json`).
- AD-36 section 1 and Hyaline's five laws and 07-assistant rules (`app/design/hyaline/project/`);
  `app/src/lib/motion.ts`.
- The router's grammar as it stands at `b1156a2`, for the exact command texts: `/accept`,
  `/dismiss`, `/done`, `/snooze`, `/memory forget|pin|unpin`, `/forget chat`.

**Forbidden in this slice:**
- any Python source other than the generated `build_info.py`, the API contract, the AD records, and
  the docs other than this brief's report;
- new npm packages, CDN or remote assets, inline `<script>` or `<style>`, `dangerouslySetInnerHTML`
  and `innerHTML`;
- any write call outside `app/src/api/client.ts` (session) and `app/src/api/harness.ts`;
- any write to a route the contract does not list;
- a nonce, an `/approve` line or a reissue path in any request;
- John data in `localStorage`, `sessionStorage`, IndexedDB, the Cache API or a service worker;
- parsing the owner's or John's words with regexes or keyword lists. The app checks structure
  only: a leading `/`, lengths, shapes;
- demo, placeholder or invented data in the built app;
- copying files from the Studio prototype.

### 2.1 The harness module (`app/src/api/harness.ts`)

The one place that switches the app from waiting to working. Every write call to an AD-38 route
lives here.

1. **Features.** `useFeatures()` returns `chat`, `commands`, `confirmations` and `approvals`, each
   `"on"` or `"waiting"`.
   - When `/me.features` is present (gap G1), it wins.
   - Otherwise:
     - `chat` is on when `GET /api/v1/chat/turns?limit=1` answers 200, and waiting on 404;
     - `confirmations` and `approvals` are on when `GET /api/v1/confirmations` answers 200;
     - `commands` stays waiting, because the only safe test for it is G1 (see G6).
   - The probes run at sign-in, on Refresh, and every 5 minutes while the tab is visible.
   - A 404 here is "waiting", never an error screen. Any other failure keeps the last known value.
     A 401 goes to sign-in.
2. **Questions.** `ask(text, language)` sends the question and returns its turn.
   - The `client_id` is a UUID v4 from `crypto.getRandomValues`.
   - It retries the same `client_id` up to three times on a network failure or a 503.
   - `pollTurn(turnId)` waits `poll_after_ms`, keeps one request in flight, pauses while the tab
     is hidden, and stops at `answered`, `refused`, `expired`, `erased` or a 404.
   - `history(before?)` pages `GET /api/v1/chat/turns`.
3. **Commands.** The exact texts come from builders, and nothing else composes them:
   - `done(id)` → `/done <id>`;
   - `snooze(id, "3h")` → `/snooze <id> in 3h`; `snooze(id, "tomorrow")` →
     `/snooze <id> tomorrow 09:00`; `snooze(id, words)` → `/snooze <id> <owner's one line>`;
   - `accept(id)`, `dismiss(id)`;
   - `memoryForget(ref)`, `memoryPin(ref)`, `memoryUnpin(ref)`;
   - `forgetChat()` → `/forget chat`; `forgetChatConfirm()` → `/forget chat confirm`, which comes
     back `held`.
   They are sent only while `commands` is on. The answer is a `command` or a `held` result.
4. **Approvals:** `approvalCard`, `approvalCode`, `approve(id, payloadHash, code)` and
   `deny(id, payloadHash)`.
5. **Confirmations:** `confirmations()`, `confirmationCode(id, digest)` and
   `answer(id, "yes" | "no", digest, code?)`. A code is sent only for a `yes` to a `code` item.
   The list is read again after every answer, and when a turn named in `turn_id` reaches a final
   state.
6. **Errors.** Every refusal maps from `category` and `reason`, never from the status or the
   message, to an en and pt line. An unknown reason gets a general line.

### 2.2 Screens (design fixed; owner choices marked [decision])

1. **Shell and header.**
   - Keep the APP-2 shell breakpoints: a tab bar under 720px, a nav bar from 720 to 1023px, a
     sidebar from 1024px.
   - Above the content, Studio's header:
     - an eyebrow line: the greeting by the owner-zone hour, or the place's subtitle;
     - the title: "N things need you" (`/me.needs_attention`), or "You are all caught up";
     - the date, from `/today.date`;
     - the tools: Search ("Ctrl K", or "⌘K" when `navigator.platform` starts with "Mac"),
       Refresh and Theme. There is no bell.
   - The document title is `(N) John AI`.
   - The run-state pill shows `/me.run_state` and "on this computer" or "on Claude".
2. **Today**, in this order:
   1. quick add (2.2.8);
   2. the focus card (row 2);
   3. "Today at a glance" (row 3);
   4. "Needs you" (row 4), with a blind-spot line when a source is failing;
   5. "Overdue" and "Due today" (row 5);
   6. "Calendar";
   7. "Quiet for a while" (`stale`);
   8. "John cannot see" (row 6), only when something is wrong.
   - Sections show at most 4 or 6 rows, then "Show N more" or "Show less". That state lives in
     memory only.
   - An empty "Needs you" says "Nothing needs you right now."
   - "Later" lives in Tasks.
3. **Tasks** ([decision] D5, recommended Studio's list).
   - Groups, with empty groups hidden:
     - "Needs approval" (`/inbox`);
     - "Suggested" (`proposed`);
     - "Overdue" and "Due today" (by the ids in `/today`);
     - "Later" (open, with a due);
     - "No date".
   - A tasks-v2 state (waiting for you, waiting on others, blocked) shows as a badge on the row.
   - Search filters the titles. The filter chips are All, Due today and Later.
   - On a desktop, the existing TaskDetail sits in a panel beside the list. On a phone and a
     tablet, it is a pushed screen.
   - The actions follow the state (row 9).
   - Snooze offers "3 hours", "Tomorrow morning" and "Other…" (one line of the owner's own
     words).
4. **Chat** (Hyaline OwnerChat, Thread and Composer).
   - The history, with "Show earlier". A turn asked elsewhere carries "from Telegram" or "from the
     terminal".
   - States as in flow A. Citations: a `task` citation links to the task; any other kind shows
     its label as text.
   - The composer:
     - takes 1 to 4,096 characters; Enter sends and Shift+Enter makes a new line;
     - a line starting with `/` is not sent while `commands` is waiting, and the commands line
       shows instead;
     - questions may queue (up to 5, S8).
   - A `held` answer shows its confirmation card inline.
   - Suggestion chips (row 8).
5. **Approvals and held changes.**
   - An approval card follows Hyaline ExactApproval:
     - the preview parts (quoted parts boxed, with their origin and `altered`, folded with
       "Show full");
     - the time left;
     - "Get a code", then the code shown as `XXX-XXX`, then a PinInput, then "Approve this
       change";
     - "Deny".
   - Confirmation cards follow `confirm_with`: Yes and No for `tap`; the same code steps as an
     approval for `code`.
   - After a decision a card collapses to one row.
6. **Memory.**
   - "About you" (profile notes) and "Things to remember". Each note shows "You said" or "John
     noted", and whether it is pinned.
   - Forget, after one "Forget this note?" step in the UI, and Pin or Unpin.
   - "Skills John learned"; "John has read N messages in this chat".
   - Search. "Tell John something to remember" ([decision] D4).
   - No export control anywhere.
7. **More.**
   - Status (row 11), Checks (row 12), Sources and What John did (as APP-2).
   - Settings: theme, solid surfaces, sign out.
   - "This browser": what it keeps (the sign-in, the theme, solid surfaces, the last screen) and
     "Sign out and clear this browser".
   - About: version, build, and the Ctrl or ⌘ K hint.
   - There is no reminder lead time and no export.
8. **Quick add** ([decision] D3).
   - One line on Today. Enter sends the words verbatim as a chat question.
   - John's reply appears in a toast with "Open chat".
   - The placeholder suggests a phrasing ("Remind me to call the dentist tomorrow at 18:00").
     Nothing is parsed, and nothing is added locally.
9. **Palette (Ctrl/Cmd+K, or the Search button).**
   - A modal dialog with a combobox and a listbox.
   - It lists places, app commands and loaded items (tasks, approvals, notes), filtered by
     substring.
   - ArrowUp and ArrowDown move; Enter runs; Escape closes and returns focus to the opener; Tab
     stays inside.
   - With no match and `chat` on: "Ask John: <text>", which sends the text as a question and opens
     Chat.
10. **Notifications** ([decision] D2, recommended: none). No `Notification` call and no permission
    request. The title count and the in-app count are enough.

### 2.3 Rules kept from APP-2, and fixes

1. **Sign-in.**
   - Keep the `#login=` exchange before React renders, and the one calm 401 screen.
   - Any 401, from a read or a write, goes to it.
   - Two handoff follow-ups are in scope, because APP-5 rewrites the shell:
     - a `#login=` that arrives as a `hashchange` in an already loaded tab is exchanged once and
       removed;
     - a refused login link no longer clears a still-valid stored token. At `b1156a2`, `api()`
       clears the token on every 401, including the refused `POST /session`.
2. **Storage.** The allowed keys are exactly `john_session_token`, `john.theme`, `john.solid` and
   `john.place` (the last screen). Every access is wrapped in try/catch.
3. **Language.** Every new string is in `en.ts` and `pt.ts`. The chrome follows `/me.language`.
   The chat sends that language. Code-rendered server text is shown as it comes.
4. **Untrusted text.** It is rendered only as React text nodes: titles, notes, evidence, chat
   questions and replies, citation labels, preview parts.
5. **Motion and the laws.**
   - Motion comes only from `lib/motion.ts`, with one entrance per view. Beyond that, only the
     motion Hyaline 07 allows: typing dots, the expiry ring, and a BorderBeam on the one open
     approval.
   - No drifting backdrop, spinning border or gradient title.
   - `MotionConfig reducedMotion="user"`: under reduced motion, no transforms and no beam.
6. **Polling.**
   - Keep the 5-second reads while the tab is visible.
   - Add the in-flight guard the handoff lists: at `b1156a2`, `useResource` can start a read of a
     path while the previous read of that path is still open.
   - Turn polling follows `poll_after_ms`; the feature probes run every 5 minutes.
7. **Error boundary.** Keep the top-level boundary, and add one per screen so a fault in one
   screen keeps the shell.
8. **Build.** `npm ci`, `npm test`, `npm run build` and `npm run check-build`, then the Python app
   tests. Commit the rebuilt `static/` and `build_info.py`.

### 2.4 Waiting states (fixed text, en and pt)

One component, `<Waiting feature=... />`, with `role="status"`. It looks unlike the error state
and shows no invented data.
- **chat:** "Chat in the app arrives with the next John update. Message John on Telegram, or run
  `john` in the terminal, meanwhile."
- **commands:** "Done, Snooze, Accept and Dismiss arrive with the next John update. In Telegram or
  the terminal: `/done #3f2a9c`." The exact command is built from the row's handle.
- **approvals:** "Approve it in Telegram, or with `john inbox` in the terminal."
- **checks:** "Run `john doctor` in the terminal for the full checks."
- **lan:** "Do this on the computer." On approval cards: "Approve on the computer."

### 2.5 Decisions for Rodrigo

- **[decision] D1, palette.** Studio's "dusk" is Hyaline's dusk with two accent presets, Lagoon
  and Orchid, used as gradients, plus a drifting glow and a spinning border.
  - (a) Keep Hyaline Mono, as APP-2 does.
  - (b) **Recommended:** make Lagoon the one accent. It is Studio's teal, and a Hyaline preset
    with 4.5:1 contrast in both themes, swapped as four tokens in `app.css`.
  - (c) Take Studio's palette whole. That breaks laws 3 to 5.
  With (a) or (b): drop Orchid, the gradient title and the continuous motion. The ring follows
  Hyaline ("empties as time runs out"), and the beam appears only on an open approval.
- **[decision] D2, browser notifications for a John reminder that already went to Telegram.**
  - **Recommended: no.** R2 sends proactive messages to Telegram, so a browser notice is a second
    ping. The app cannot tell what was delivered (G5). The API needs a secure context, so it
    never works on the phone, and it asks for a permission.
  - If yes later: G5 first, loopback only, and only while the page is open.
- **[decision] D3, quick add.**
  - **Recommended:** the owner's words verbatim as a question, with a placeholder that suggests
    a phrasing.
  - Not recommended: a fixed prefix such as "Add a task:". It puts code-written words into the
    owner's turn.
  - Later, if wanted: an `/add` router command, in all three interfaces (R4).
- **[decision] D4, "Tell John something to remember".**
  - **Recommended:** it opens Chat with the composer focused. John's memory tool saves the note
    (AD-30).
  - Alternative: G7's `/remember` command, a harness slice.
- **[decision] D5, Tasks on a desktop.**
  - **Recommended:** Studio's grouped list with a detail panel. It scales to many tasks, and it is
    what Rodrigo asked to adopt.
  - Alternative: keep APP-2's board.

**Decided by the orchestrator (27 Nov 2026), on Rodrigo's instruction to adapt Studio's design and
mechanics on the harness in React:** D1 (b) Lagoon as the one accent; D2 no browser notifications;
D3 the owner's words verbatim; D4 opens Chat; D5 Studio's grouped list with a detail panel. Each
follows the recommendation above and the Hyaline laws of AD-36 §1; Rodrigo may revisit any of them.

**Contract questions for the integration owner, not in APP-5** (G6 and G1 go to the H1a brief; G2,
G3 and G4 become a small server-side view slice after H1a; G5 and G7 are not needed, since D2 and D4
chose neither):
- G1: `/me.features`.
- G6: what H1a does with a `/` line before H1c. This needs an answer in the H1a brief.
- G4: the checks route and its `lan` rule.
- G2 and G3: the `due_soon` and `closed` view models.
- G5 and G7: only if D2 or D4 choose them.

### Acceptance behaviour

Vitest with Testing Library. Each item maps to a test. Fixtures in `app/src/api/fixtures/` match
the contract exactly and use synthetic names only. Add fixtures for:
- `/status` and `/inbox`;
- `/me` with and without `features` and `origin`;
- turns in every state, and history;
- command, held and question answers;
- confirmations of both kinds;
- an approval card, a code answer, and every refusal `reason`.

1. **Shell** (`studio-shell.test.tsx`).
   - At 375px: five places, Search, Refresh and Theme, no bell, no horizontal overflow.
   - At 1280px: the sidebar.
   - The greeting follows the owner-zone hour in en and pt. With a fake clock at 21:30Z on
     24 Nov 2026 (22:30 in Brussels) it says "Good evening" and "Boa noite".
   - The title is `(3) John AI` with `needs_attention: 3`, and `John AI` with 0.
2. **Focus card** (`today.test.tsx`).
   - It picks, in order: the approval that expires soonest; else the proposal due soonest; else
     the first overdue; else the first due today; else "Nothing needs you right now."
   - The ring appears only for an instant. A date-only due shows its day word.
   - The beam appears only on an approval, and not under reduced motion.
3. **Timeline.**
   - Dots for calendar `at`, task instants due on that day and approval expiries on that day;
     none for a date-only due.
   - On 25 Oct 2026, 12:00 in Brussels sits at 13/25 of the track (52%).
   - The same items are an accessible list.
4. **Needs you.**
   - It is built from `/inbox` and `/tasks`.
   - A proposal present both in `/today.waiting` and in `/tasks` appears once (the APP-2
     duplicate).
   - Nine proposals and one approval show all ten.
5. **Tasks** (`tasks.test.tsx`).
   - The groups and their members, by data, with overdue and due today taken from the ids in
     `/today`.
   - State badges. Search is case-insensitive.
   - The chips are All, Due today and Later; there is no Done chip.
   - A panel at 1280px; a pushed screen at 375px.
6. **Actions waiting.** With `commands` waiting, Done, Snooze, Accept and Dismiss are disabled
   with the commands line, which shows `/done #<handle>` as text. No `POST` is made.
7. **Actions on**, with `features` including `commands`:
   - Done sends exactly one `POST /chat/messages` with body
     `{"client_id": <uuid v4>, "text": "/done obl_...", "language": "en"}`.
   - Snooze sends `/snooze obl_... in 3h` and `/snooze obl_... tomorrow 09:00`.
   - A proposed task offers Accept and Dismiss, which send `/accept` and `/dismiss`.
   - The reply appears in a toast as text. `executed: false` shows the router's reply.
     `repeated: true` with a `null` reply shows "Done.".
   - A network failure is retried with the same `client_id`.
   - `/tasks`, `/today` and `/me` are read again afterwards.
8. **`client_id`.** It is a valid UUID v4 even with `crypto.randomUUID` undefined.
9. **Chat waiting** (`chat.test.tsx`). With `/chat/turns` answering 404: the composer and chips
   are disabled with the chat line, and no `POST` is made.
10. **Chat on.**
    - A send gets 202 and `queued`. The turn is polled after `poll_after_ms` (fake timers) with
      never two polls in flight, and polling pauses while the tab is hidden.
    - `answered` shows the reply, and a task citation links to `#/tasks/obl_...`.
    - `refused`, `expired` and `erased` show their lines.
    - Polling stops at a final state.
    - The activity line is written from its fields, in en and pt.
11. **History.** `GET /chat/turns?limit=20` loads; "Show earlier" sends `before`; the
    `telegram` and `terminal` labels show.
12. **Chat refusals.**
    - `hourly_cap`, `interface_cap`, `queue_full`, `session_rate`, `secret_shaped` and
      `lan_read_only` each show their own en and pt line, and nothing is shown as sent.
    - A 503 offers Retry with the same `client_id`.
    - A `/` line with `commands` waiting is not sent. With `commands` on, a `held` answer shows its
      confirmation card.
13. **Approvals** (`approvals.test.tsx`).
    - While waiting: the approval line, and no code button.
    - While on:
      - the preview parts render, quoted parts boxed with their origin and `altered` marked;
      - a 500-character quoted part is folded, and "Show full" shows all of it;
      - "Get a code" posts `{"payload_hash": ...}`, and the code shows on the card;
      - Approve posts exactly `{"payload_hash", "code"}`;
      - `ready` shows the reply;
      - `hash_mismatch`, `already_decided`, `approval_expired`, a wrong code, and
        `superseded_or_decided` each show their own line;
      - Deny posts `{"payload_hash"}`.
    - No request body contains `nonce` or `/approve`, and no path contains `reissue`.
14. **Confirmations.**
    - A `tap` Yes posts `{"answer": "yes", "digest"}` with no code.
    - A `code` item asks for a code first, then posts it.
    - No posts with no code.
    - The list is read again after every answer. `already_decided` removes the card, with its
      line.
15. **LAN.** With `/me.origin` `lan`:
    - no Done, Snooze, Accept, Dismiss, Forget, Pin, Approve, Deny, Yes or No controls;
    - the lines "Approve on the computer." and "Do this on the computer.";
    - the chat composer still works;
    - a `403 lan_read_only` from any write shows the same line.
16. **Memory** (`memory.test.tsx`).
    - Forget asks once in the UI, then sends `/memory forget n3`. Pin and Unpin send their
      commands.
    - The waiting state shows when `commands` is off.
    - "Tell John something to remember" opens Chat and sends nothing by itself.
    - No export control exists.
17. **More** (`more.test.tsx`).
    - Status renders from `/status`: the verdict in words, the runtime state, "last active", and
      each problem's fix as text.
    - The checks line shows while `/checks` answers 404.
    - "Sign out and clear this browser" sends `DELETE /session` and removes only the four
      allowed keys.
    - There is no lead-time control.
18. **Palette** (`palette.test.tsx`).
    - Ctrl+K and Meta+K open it, and so does the Search button. Focus starts in the input.
    - The list filters places, commands, task titles and notes, all as text.
    - The arrow keys and Enter work. Escape closes it and returns focus. Tab stays inside.
    - With no match and `chat` on, "Ask John" sends one question and opens Chat. With `chat`
      waiting it offers nothing that sends.
    - It never sends a `/` line.
19. **Quick add** (`quickadd.test.tsx`).
    - While waiting it is disabled with the chat line.
    - While on, "Call the dentist tomorrow 18:00" is sent as exactly that text.
    - No local task appears.
20. **Storage** (`storage.test.tsx`).
    - Render every screen and run every action against the fixtures.
    - Afterwards, the `localStorage` keys are a subset of the four allowed. No stored value
      contains a fixture title, note text, question or reply.
    - `sessionStorage` is empty. `indexedDB.open` and `navigator.serviceWorker.register` are never
      called.
    - With D2 as recommended, the `Notification` constructor is never called, and
      `requestPermission` is never called.
21. **Sign-in** (additions to `signin.test.tsx`).
    - A 401 from a write shows the sign-in screen.
    - A refused `#login=` with a valid stored token keeps the session.
    - A `#login=` `hashchange` is exchanged once and removed.
22. **Polling** (additions to `polling.test.tsx`).
    - A slow `/today` read is not started again while it is open.
    - The feature probes run at most once per 5 minutes.
    - `/me.features` overrides the probes.
    - A 500 from a probe keeps the last value and shows no error screen.
23. **Untrusted text.** `<img src=x onerror=alert(1)>` in a title, a note, a question, a reply, a
    citation label and a preview part renders as text, and no element is created.
24. **Build** (`build.test.ts`).
    - Replace "the app makes no write call other than the session" with this: `POST` and `DELETE`
      appear only in `api/client.ts` (the session) and `api/harness.ts`, and only to paths the
      contract lists.
    - `localStorage` is used only in `api/client.ts` and `lib/theme.ts`.
    - No `innerHTML`, no remote URL, no inline script or style.
25. **Reduced motion and language.** Under reduced motion no transform animation runs and no beam
    shows. With `language: "pt"`, every new screen's chrome is Portuguese.
26. **Build checks.** `npm run typecheck`, `npm test`, `npm run build` and `npm run check-build`
    pass on the committed build. So do `tests/unit/test_app_build.py` and the Python app tests
    below.

**Check commands:**

```powershell
cd app ; npm ci ; npm run typecheck ; npm test ; npm run build ; npm run check-build ; cd ..
uv run pytest tests/unit/test_app_build.py tests/unit/test_appserver_auth.py tests/policy/test_appserver_boundaries.py tests/integration/test_appserver_api.py -q
uv run ruff check . ; uv run ruff format --check .
```

**Evidence required:**
- test names for each item, and the real output tails;
- screenshots at 375px and 1280px in dusk, and of Today in day, saved under the scratchpad, not
  in the repository:
  - Today (focus card and timeline);
  - Tasks with the panel;
  - Chat, both waiting and with an answered fixture turn;
  - an approval card with a code;
  - Memory, More, and the palette open;
- the `ux-audit` result and the build hashes.

**Out of scope / follow-ups:**
- the Python routes (H1a, H1b, H1c, H2a, H2b) and every contract change (G1 to G7);
- phone pairing (APP-4);
- the TV2 commands and steps;
- the trail (H4b), memory sources and the forget preview (H5a);
- notifications, unless D2 changes.

## Implementer report

- Slice / branch / base → head commit: APP-5 / `slice/app5-studio-on-the-harness` / `588f297` → the
  commit titled "APP-5: adapt Studio's design and mechanics onto the harness".
- Files changed: all under `app/src`, plus `app/vite.config.ts` (test timeout only) and the rebuilt
  `src/pa/appserver/static/**` and `build_info.py`.
  - `api/harness.ts` (new): the one module for chat, commands, approvals, confirmations, features.
  - `api/refusals.ts`, `state/{features,chat,actions,toasts}`, `lib/{dayTime,today,useNow}`: new.
  - `components/{Header,Palette,Focus,Timeline,Ring,Waiting,PreviewParts,CodeStep,ApprovalCard,
    ConfirmationCard,TaskActions}`: new. `Shell`, `ErrorBoundary`: changed.
  - Screens `Today`, `Tasks`, `TaskDetail`, `Chat`, `Memory`, `More`: rebuilt on the shared reads.
  - `api/client.ts` (reason on errors; a refused login is not a sign-out; `exchangeLoginCode`,
    `endSession`), `api/useResource.ts` (in-flight guard, `refreshAll`), `App.tsx` (hashchange
    login, sign-out and clear, per-screen boundary), `lib/theme.ts` (`john.place`), `i18n` en/pt,
    `styles/app.css` (Lagoon, four tokens).
  - Tests: new `studio-shell`, `today`, `tasks`, `actions`, `chat`, `approvals`, `memory`, `more`,
    `palette`, `quickadd`, `storage`, `harness`, `daytime`; extended `signin`, `polling`,
    `untrusted`, `language`, `reducedMotion`, `build`, `token`, `states`, `App`.
- Contracts consumed / changes requested: `docs/slices/APP-api-v1.md` at the base, as is. No server
  change was needed. Open for the integration owner: G1 (`/me.features`) is the only way `commands`
  turns on (G6); G2, G3, G4 as in section 1.5. Nothing else.
- Commands run (real output tails), in `app/`:
  - `npm test` → exit 0, `Test Files 25 passed (25)`, `Tests 264 passed (264)`.
  - `npm run typecheck` → exit 0. `npm run build` → exit 0, `Wrote build_info.py for 97 source files.`
  - `npm run check-build` → exit 0, `App build is current (97 source files, 27 built files).`
  - Root: `uv run pytest tests/unit/test_app_build.py tests/unit/test_appserver_auth.py
    tests/policy/test_appserver_boundaries.py tests/integration/test_appserver_api.py -q` → exit 0,
    `249 passed in 193.41s`. `uv run ruff check .` → `All checks passed!`. `uv run pyright` →
    `0 errors, 0 warnings, 0 informations`. (The Playwright timeouts did not occur in this run.)
- Acceptance evidence (item → test file):
  1 shell → `studio-shell.test.tsx` · 2 focus card, 3 timeline, 4 Needs you → `today.test.tsx` ·
  5 tasks → `tasks.test.tsx` · 6, 7, 8 actions and `client_id` → `actions.test.tsx`,
  `harness.test.ts` · 9 to 12 chat → `chat.test.tsx` · 13 to 15 approvals, confirmations, lan →
  `approvals.test.tsx`, `actions.test.tsx`, `memory.test.tsx`, `chat.test.tsx` · 16 → `memory.test.tsx` ·
  17 → `more.test.tsx` · 18 → `palette.test.tsx` · 19 → `quickadd.test.tsx` · 20 → `storage.test.tsx`,
  `build.test.ts` · 21 → `signin.test.tsx`, `token.test.ts` · 22 → `polling.test.tsx` ·
  23 → `untrusted.test.tsx` · 24 → `build.test.ts` · 25 → `reducedMotion.test.tsx`, `language.test.tsx` ·
  26 → the commands above.
- Failure cases covered / not covered: duplicate delivery (same `client_id` on retry and replay),
  network loss and 503 (three retries, then a Retry button), every refusal reason, expired and
  superseded approvals, hash mismatch (code voided), wrong code, lan session, hostile markup in
  every untrusted field, throwing storage, DST day lengths (23 and 25 hours), a hidden tab, a gone
  turn (404), a probe returning 500. Not covered: a real server (fixture only, as briefed), a real
  screen reader, the three-way parity of command replies (server side, H1c).
- Limitations, assumptions, open questions:
  - **Palette has no Done or Snooze.** Row 17 lists "task actions when commands are on", but
    acceptance 18 says the palette never sends a `/` line. I followed the acceptance: the palette
    navigates, searches and asks; actions are on the task.
  - **Checks:** the app does not read `/checks` (not in the contract); the line shows always.
  - **"John cannot see"** on Today uses `/today.sources` text with a link to Sources; the
    `problem` and `fix` text are in More, Sources, and the status page shows fix commands.
  - **Ring length:** the server gives no window start, so a ring is full when the app first sees
    the deadline and empties from there (never an invented window).
  - **Shared reads:** `/today`, `/tasks`, `/inbox` (and `/confirmations` when on) are read once at
    app level and shared, so the header, palette, Today and Tasks agree, and an action re-reads all.
  - Dev only: `?fixtures=all` serves every AD-38 route with moving dates, for looking at the screens;
    the built app does not contain it (the existing build test checks this).
  - Tests that fire the Ctrl+K shortcut or sign out wait 30 ms first: effects of the signed-in
    screen run after the first paint; a person cannot be that fast.
  - `vite.config.ts` gained `testTimeout: 20000` and `setup.ts` `asyncUtilTimeout: 4000`: the walk
    through tests were red only under parallel load.
  - **Screenshots** (saved under the scratchpad `shots/`, not in the repository): `today-1280-dusk`,
    `today-1280-day`, `today-375-dusk`, `tasks-1280-dusk` (list with the detail panel),
    `tasks-375-dusk`, `chat-1280-dusk` (answered turns with citations and the "from Telegram" and
    "from the terminal" labels), `chat-waiting-375-dusk` (fixed chat line, disabled composer and
    chips), `approval-1280-dusk` (card with the code `K7Q-4MZ`, six boxes filled, boxed quoted part
    with its origin), `palette-1280-dusk`, `more-status-1280-dusk`. They show Lagoon as the single
    accent in both themes, no horizontal overflow at 375, and the tab bar under the content.
    Memory and More index were checked in the tests and in the status shot, not photographed.
  - **ux-audit:** the skill's full catalog walk was not run (no install root for it here). Hard gate
    scored by hand against the working set: no banned styling; no modal beyond the palette (a
    command dialog by design); destructive actions (Forget, Deny, sign out and clear) are named and
    confirmed or are not irreversible; copy verb-first; motion is `lib/motion.ts` plus the three
    Hyaline ones, reduced motion honoured (tested); 375px has no overflow (checked in the browser);
    tap targets 48px. Pattern and screenshot rows were judged from the images above.
  - **Build hashes:** from `build_info.py` after the final build (read the file, not this page).

**Review fixes.** Security review: (1) `send()` refuses a secret shape locally (`/approve`,
`sha256:` plus 64 hex in either case, `/sites confirm`, `/sources confirm`): no request, the
`refSecret` line, the field cleared, nothing echoed; a command the server refuses as
`permission_denied` is stored as a fixed placeholder, never the typed text; quick add and the
palette use the same path. (2) A `lan` session sends no `/` line (`refLan`). (3) `ConfirmationCard`
voids its code when the item's digest changes. (4) Only questions are retried automatically; a
command is sent once and a lost answer or 503 shows Retry (in the composer or a toast), which
resends the same `client_id`. (5) Untrusted inline text is wrapped in `<bdi>`; a quoted part with no
origin reads "Unknown source" (en, pt). (6) `lookup()` (own keys only) serves every table keyed by a
server string. (7) `makeT` expands parameters in one pass. Slice review: (8) "Needs you" gains one
"<name> needs fixing" line per failing source (names from `/sources`, one unnamed line per digest
entry if it is unread; not from `/status.problems`, which names areas, not sources); the header, the
nav badge and the tab title use that list's length, `/me.needs_attention` only until the lists load,
and a state with only a held change says "Something is waiting for your answer". The Sources page
now shares the app-level `/sources` read. (9) The pt test waits for a settled marker. The tests are
in `review-fixes.test.tsx`, with the retry tests in `actions.test` and `harness.test` rewritten.
After the fixes: `npm test` 26 files, 291 tests, exit 0; typecheck, build and check-build exit 0;
the four Python files 249 passed.

## Review

- Verdict: approve · changes required · blocked
- Findings (severity, file:line, failure scenario, fix):
- Verified vs assumed:

## Integration (orchestrator)

- Merged as commit:
- Checks on the integrated commit:
- Ledger updated (`docs/delivery/status.md`): human minutes, AI elapsed, GPU time, provider waits
