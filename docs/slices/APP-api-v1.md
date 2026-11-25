# John AI app API, version 1 (frozen for APP-1 and APP-2; AD-38 additions frozen for H1a to H2b)

The contract between the app server (`src/pa/appserver/`, APP-1) and the app (`app/`, APP-2).
Decisions: [AD-36](../decisions/AD-36-john-ai-app.md) and, for chat, confirmations, approvals and
the terminal session, [AD-38](../decisions/AD-38-one-harness-three-interfaces.md) (section
[AD-38 additions](#ad-38-additions-chat-confirmations-approvals-the-terminal-session)). A change
to this file is an orchestrator commit, never part of a slice.

## Rules for every route

- **Base path and format.** Every route is under `/api/v1`. Bodies are JSON in UTF-8, and every
  response object carries `"schema": 1`.
- **Authentication.** Every route except `POST /api/v1/session` needs
  `Authorization: Bearer <session token>`. Without a valid one the answer is
  `401 {"schema":1,"error":{"category":"permission_denied","message":"Sign in with john app."}}`.
  - There is no cookie. Browsers send a cookie to every port on `127.0.0.1`, so another local
    server could receive it (security review of APP-1, 24 Nov).
  - The app keeps the token in `localStorage`, which is scoped to its own origin, port included,
    and sends it on every call. Nothing is sent automatically, so there is no cross-site request
    forgery.
  - A token lives 30 days from its last use and at most 90 days in all.
- **Origin.** Every `/api` request must also pass the origin rule:
  - an `Origin` header, when present, is `http://127.0.0.1:<port>` or `http://localhost:<port>`;
  - `Sec-Fetch-Site`, when present, is `same-origin` or `none`.

  Otherwise the answer is 403 with a fixed body.
- **Errors.** The body is `{"schema": 1, "error": {"category": <ErrorCategory value>, "message":
  <fixed code-written sentence>}}`.
  - Status codes: 400 `invalid_input`; 401 `permission_denied`; 403 `permission_denied` (origin
    rule); 404 not found (category `invalid_input`, message "Not found."); 409 `stale_revision`;
    413 `invalid_input` (body over 16 KiB); 415 `invalid_input` (a `POST` that is not JSON); 421
    for a wrong `Host`; 500 `source_unavailable` (an unexpected fault, fixed sentence); 503
    `source_unavailable` (John is starting or stopping, or the store is busy).
  - A message never echoes request text, source text, a path or an exception string.
  - The AD-38 routes also use 202, 409 with other categories, 410 and 429; see that section.
- **Times.** Instants are UTC RFC 3339 with a `Z`, written by the project's `_utc_text`. The app
  shows them in `Europe/Brussels` (the zone is in `/me`). Date-only values are `YYYY-MM-DD`.
- **Untrusted text.** Text that may come from other people is passed as plain strings, already
  through the project's `clean_line` / `safe_text`. This covers titles, previews, quotes, sender
  handles and note text.
  - The app renders such text only as text, never as HTML.
  - When the owner's minimal-replies setting is on, these fields are `null`, as on every other
    screen. The one exception is the preview on an AD-38 approval or confirmation card, which is
    always shown (the owner never approves unseen).
- **Never in any response:** an approval nonce or its suffix, an `Approve:` or `/approve` line, a
  button token, a keyring value, a device token, or a full prompt or message body beyond the quotes
  named here. Two exceptions: the session token, which appears only in the body of a successful
  `POST /api/v1/session`, and the app confirmation code of AD-38 R5.1, which appears only in the
  body of a successful `POST /api/v1/approvals/{action_id}/code`.

## Session (APP-1)

| Route | Body | Answer |
|---|---|---|
| `POST /api/v1/session` | `{"code": "<one-time login code>"}` | `200 {"schema": 1, "token": "<session token>"}`; `401` for an unknown, used or expired code. A wrong code never spends a valid one, and there is no lockout (the code is 256 bits) |
| `DELETE /api/v1/session` | — (with the bearer token) | `204`; the token no longer works |

## Reads (APP-1)

### `GET /api/v1/me`

```json
{"schema": 1, "app_version": "1.1.0", "build": "c3c559e94f4a", "zone": "Europe/Brussels",
 "language": "en", "minimal_replies": false, "provider": "local", "run_state": "running",
 "approvals_waiting": 1, "needs_attention": 2}
```

- `language` is the owner's saved language preference: `"en"`, `"pt"` or `null`.
- `provider` is `"local"` or `"anthropic"`.
- `needs_attention` counts approvals waiting, proposed tasks and failing sources.

### `GET /api/v1/status`

Exactly `status_to_json(build_status_view(gather_status_inputs(...)))` from `pa.cli.views`
(schema 1, the `john status --json` shape).

### `GET /api/v1/today`

```json
{"schema": 1, "now": "2026-11-24T08:00:00Z", "date": "2026-11-24",
 "sections": [
   {"kind": "waiting", "items": [{"text": "Approve moving 'Team sync' to 15:00", "task_id": "obl_...", "action_id": "act_...", "at": null}]},
   {"kind": "due_today", "items": [{"text": "Pay the electricity bill", "task_id": "obl_...", "action_id": null, "at": null}]},
   {"kind": "overdue", "items": []},
   {"kind": "calendar", "items": [{"text": "Team sync", "task_id": null, "action_id": null, "at": "2026-11-24T14:00:00Z"}]},
   {"kind": "stale", "items": []},
   {"kind": "sources", "items": [{"text": "Gmail: sign-in expired", "task_id": null, "action_id": null, "at": null}]}
 ]}
```

- The data comes from the briefing's typed digest (`pa.channel.briefing.build_digest`). No model
  is called.
- `kind` is one of `waiting`, `due_today`, `overdue`, `calendar`, `stale`, `sources`, always in
  that order, and a section with no items is still present.
- `text` is code-rendered, with untrusted parts cleaned; it is `null` under minimal replies.

### `GET /api/v1/tasks`

```json
{"schema": 1,
 "tasks": [{"id": "obl_...", "handle": "#3f2a9c", "state": "proposed", "kind": "travel",
            "title": "Christmas trip to Lisbon", "due": "2026-12-24", "due_is": "by",
            "due_uncertain": false, "prepared": true, "updated_at": "2026-11-23T19:02:11Z"}],
 "counts": {"proposed": 1, "active": 3, "waiting_user": 0, "waiting_external": 0, "blocked": 0}}
```

- Every open and proposed task, not capped at 10, built from the same reads as
  `build_tasks_view(show_all=True)` plus the obligation's `kind`, its short handle
  (`pa.channel.owner_text.task_handle`) and whether a preparation exists for its current revision.
- `state` is an `ObligationState` value. `due` uses the shape of `_due_json` in `pa.cli.views`.

### `GET /api/v1/tasks/{id}`

```json
{"schema": 1,
 "why": { "...": "exactly why_to_json(build_why_view(...))" },
 "kind": "travel", "handle": "#3f2a9c",
 "evidence": [{"source": "WhatsApp, Family", "quote": "vamos a Lisboa no Natal?", "read_at": "2026-11-20T21:14:03Z", "dropped": false}],
 "history": [{"at": "2026-11-20T21:14:09Z", "revision": 1, "state": "proposed", "reason": "created"}],
 "reminders": [{"at": "2026-12-23T07:00:00Z", "state": "pending"}],
 "preparation": {"at": "2026-11-21T08:03:00Z", "text": "Three flights found; the cheapest leaves 23 Dec 18:40."},
 "actions": [{"id": "act_...", "label": "Move a calendar event", "state": "confirmed", "outcome": "confirmed", "at": "2026-11-22T10:00:00Z", "receipt": "read back from Google Calendar"}]}
```

- `evidence`: one entry per evidence span. `source` is a code-rendered label of the connection and
  the chat; it is never a phone number or an email address. `quote` is the span's text, or `null`
  once the raw text has been dropped (AD-31; then `dropped` is true) and under minimal replies.
- `history` comes from `ObligationService.history`; `reason` is the event's code reason, for
  example `created`, `linked`, `owner_done`, `snoozed`.
- `reminders` are the reminder jobs for this obligation, any revision; their states are `pending`,
  `done`, `cancelled` and `held`.
- `preparation` is the stored draft for the current revision, or `null`.
- `actions` are the actions pinned to this obligation. `label` is a code label of the capability.
  `outcome` is `confirmed`, `known_not_sent`, `unknown` or `null` while not dispatched. `receipt` is
  a code-rendered line, or `null`.

### `GET /api/v1/inbox`

Exactly `inbox_to_json(build_inbox_view(...)[0])` from `pa.cli.views` (schema 1): approvals
waiting, with preview, expiry and whether an approve line exists. Never the line or its code.

### `GET /api/v1/memory`

```json
{"schema": 1,
 "notes": [{"id": "n3", "kind": "profile", "text": "Lives in Kortrijk", "source": "owner", "pinned": true, "last_used_at": "2026-11-24T07:58:00Z", "created_at": "2026-11-02T10:11:00Z"}],
 "facts": [{"label": "Travel preferences", "count": 3}],
 "skills": [{"name": "trip-preps", "state": "on", "learned_at": "2026-11-12T09:00:00Z"}],
 "conversation_turns": 214}
```

- The data comes from the D11.12 memory view (`pa.ops.memory_view`): the same entries, the same
  short IDs and the same rules on what is shown.
- `source` is `"owner"` when the owner stated the note and `"derived"` when John wrote it from a
  message.
- `facts` are counts by a code label. Fact values are not listed in version 1.

### `GET /api/v1/agents`

```json
{"schema": 1,
 "runs": [{"id": "ep_...", "role": "specialist", "task_id": "obl_...", "started_at": "2026-11-21T08:02:51Z",
           "calls_used": 3, "calls_cap": 8, "seconds": 14.2, "seconds_cap": 120, "outcome": "completed",
           "provider": "local"}],
 "roles": [{"role": "triage", "runs_today": 12}]}
```

- The data comes from `EpisodeRepository.list_runs`, newest first, at most 100.
- `outcome` is a `RunStatus` or typed-failure value. A field the run record does not keep is
  `null`, never invented.
- `roles` counts today's runs per role.

### `GET /api/v1/sources`

```json
{"schema": 1, "sources": [{"name": "Gmail", "state": "ok", "last_sync_at": "2026-11-24T07:55:00Z", "next_due_at": "2026-11-24T08:00:00Z", "problem": null, "fix": null}]}
```

- The data comes from the status view and the tools overview (`pa.ops.tools_catalog`).
- `state` is `ok`, `paused`, `failing` or `off`.
- `problem` and `fix` are the code-written texts `john status` already shows.

## AD-38 additions: chat, confirmations, approvals, the terminal session

**Added by AD-38 H0 (25 November 2026), built in H1a/H1b/H1c/H2a; the activity line in H2b.**
Frozen so the app's chat, confirmation and approval screens can be built before the routes exist.
Until the slice that builds a route lands, the server answers it as any path it does not serve:
`404` for a `GET`, `405` for a `POST`, both `invalid_input`. For the app, this section replaces
AD-36 section 4's "Chat" and "Approve" (AD-38 section 4).

| Route | What it is for | Built in |
|---|---|---|
| `POST /api/v1/chat/messages` | send one line: a command runs at once, anything else is stored as a question | H1a (questions), H1c (commands) |
| `GET /api/v1/chat/turns/{turn_id}` | read one turn: queued (with its activity line), answered, refused, expired or erased | H1a; `activity` H2b |
| `GET /api/v1/chat/turns` | the conversation history, all three interfaces | H1a |
| `GET /api/v1/confirmations` | held edits, site changes and calendar writes waiting for a Yes or No | H1b |
| `POST /api/v1/confirmations/{id}` | answer one, once, from any interface | H1b |
| `GET /api/v1/approvals/{action_id}` | the approval card of a background proposal | H1b |
| `POST /api/v1/approvals/{action_id}/code` | ask for an app confirmation code for that card | H1b |
| `POST /api/v1/approvals/{action_id}` | approve with the typed code | H1b |
| `POST /api/v1/approvals/{action_id}/deny` | the owner's standing No | H1b |
| `POST /api/v1/session` (changed), `GET /api/v1/me` (changed) | the terminal login slot; the session's interface | H2a |

### Rules these routes add

- **The same guard.** Every route passes the guard of AD-36 section 3 unchanged: the `Host` check
  (421), the 16 KiB body cap (413), the origin rule (403), readiness (503) and the bearer token
  (401). No CORS, no cookie, no WebSocket, no server-sent events. The response headers are the ones
  the guard already adds (the CSP, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`,
  `Referrer-Policy: no-referrer`, and `Cache-Control: no-store` on `/api`).
- **Who is asking.** The owner, the trusted channel (`cli`, AD-36 section 3) and the interface
  (`app` or `terminal`) come from the session the bearer token names. The interface is written into
  the session when it is opened ([the terminal session](#the-terminal-session-h2a-r7)). No request
  field, header or path names an owner, a channel, a chat or an interface.
- **Bodies.** A `POST` body is one JSON object with exactly the fields listed for its route. A
  missing field, a wrong type, an unknown field or a value out of range is `400 invalid_input` with
  a fixed sentence, and nothing is read or written first. (`POST /api/v1/session` keeps its APP-1
  rule: extra fields are ignored.)
- **IDs in paths** are checked for shape before any read: `turn_` and 1 to 18 digits for a turn; 1
  to 80 characters of `A-Z a-z 0-9 _ -` for an action or a confirmation. A bad shape and an unknown
  ID give the same `404`.
- **Statuses.** These routes also use 202 (a question was stored), 409 with `permission_denied` or
  `ambiguous` as well as `stale_revision`, 410 `approval_expired` and 429 `rate_limited`. The app
  branches on `error.category`, never on the status or the message.
- **Polling, not streaming.** A queued question's reply and its activity are read by polling
  `GET /api/v1/chat/turns/{turn_id}`. Streaming was considered and not taken:
  - a browser `EventSource` cannot send `Authorization: Bearer`, and AD-36 section 3 rules out both
    things that would replace it (a cookie, a token in a URL);
  - an open stream holds one of the server's 64 connections, and the supervisor's shutdown grace,
    for as long as the turn runs (up to 120 s of model time, longer while it waits for the model).

  The app keeps at most one request per route in flight, waits `poll_after_ms` between polls and
  stops at a final state. A poll is a read: it never stores an owner question, never wakes the ask
  step and never calls a model (R3).
- **Never in any response**, besides the list in the rules above:
  - a confirmation-book code (a held edit's or a site change's), a `/sites confirm` line, or a
    calendar or proposal button token;
  - the private one-use line a chat turn sends as its own message;
  - an `Approve:` or `/approve` line in a chat reply, a command reply or an activity line.

  A payload hash is not a secret (the Telegram approve line shows it) and is returned where named.
- **Text the server returns** (the owner's question, John's reply, previews, citation labels,
  command replies) is plain strings, rendered only as text, never as HTML.
  - The owner's question and John's stored reply are the owner's own conversation and are shown
    whole, as the terminal session shows them: minimal replies change what Telegram sends, not the
    stored conversation.
  - Citation labels follow the untrusted-text rule above: `null` under minimal replies.
  - **Approval and confirmation card previews are always shown**, minimal replies or not. Code
    renders them from the typed payload, never from model text, and the owner must never approve
    or confirm unseen (AD-38 H0 clarification 6).

### Chat (H1a; commands H1c)

#### `POST /api/v1/chat/messages`

One line the owner typed.

```json
{"client_id": "2f1c9a4e-6b0d-4c47-9a53-0d6f1d2a9b7e", "text": "When is my flight to Lisbon?", "language": "pt"}
```

- `client_id`: a UUID the app makes for this message (36 characters, lowercase hex and hyphens). A
  retry of the same message after a lost answer sends the same `client_id` and gets the same turn,
  so nothing is asked twice. It is an idempotency key only: the server derives the transport
  message ID from it and the session's interface. It never names an owner, a chat or a turn.
- `text`: 1 to 4,096 characters (`MAX_TURN_CHARS`), no NUL.
- `language`: `"en"`, `"pt"` or `null`, the language the app is shown in. It picks the language of
  code-written fixed lines (the stale-question apology, a "could not finish" line), as Telegram's
  `language_code` does (H1a: "the language from the transport"). It never changes identity, policy
  or what the model may do.

**A command** (a line the owner router reads as a command: it starts with `/`) runs at once
through the same `OwnerRouter` and command handler as Telegram and the terminal. It is not a
conversation turn. R4 applies: the same reply and the same refusal category in all three
interfaces, proven by the parity test (H1c).

```json
{"schema": 1, "kind": "command", "executed": true, "category": null, "reply": "Done: Pay the electricity bill."}
```

- `200` always. `executed: false` with a `category` is a refusal the router answered (no task with
  that ID, a wrong state, `stale_revision`): an answer, not an HTTP error. `reply` is the router's
  code-written reply, plain text.
- A reply that would carry a one-use code carries none. Today that is `/sites add` and
  `/sites remove`: the proposal is listed in `GET /api/v1/confirmations` (kind `site`) and
  confirmed there.
- Only the router's grammar runs here. The `john` verbs outside it (`onboard`, `pairing`, `doctor`,
  `skin`, `service`, `reissue` and the other setup and admin verbs) are not commands of this route
  and get the router's unknown-command reply, as in Telegram. Memory export is never run from the
  API.
- **A pasted `/approve` line: a named exception to R4** (AD-38 H0 clarification 4).
  - In an **app** session, a line the router's grammar reads as the exact
    `/approve <action> <hash> <nonce>` command is refused before it runs:

    ```json
    {"schema": 1, "kind": "command", "executed": false, "category": "permission_denied", "reply": "Approve it with the code on the approval card."}
    ```

    Nothing is approved, and the line is never echoed, logged or stored. Accepting it would put a
    nonce in a request body, sent as plain HTTP from a phone (AD-36 section 3, known limit).
  - A **terminal** session keeps accepting it as the owner's own exact approval, decided once
    whichever interface spends it (R5.1). It is never echoed, logged or stored in the
    conversation.

**Anything else is a question.** The server stores it as an owner turn in the one owner-wide
conversation (`ConversationLog.record_owner_message`), with the resource of the session's
interface: `APP_CHAT_ID = "john-app"` for an app session, `CLI_CHAT_ID = "john-cli"` for a terminal
session. Then it calls `wake_ask()`. The supervisor's one chat agent configuration answers it under
the model lock, with the same budget, taint and reply rules as a Telegram turn (R1, R3). The reply
is stored and read back by the app; it is never sent to Telegram (R2).

```json
{"schema": 1, "kind": "question", "turn_id": "turn_215", "state": "queued", "poll_after_ms": 1000}
```

- `202`. `state` is the turn's state now: `queued` for a new question.
- **Questions queue; being second is never refused** (R3, AD-38 H0 clarification 5). John answers
  one turn at a time per owner, in the order the questions were stored, from all three interfaces,
  as Telegram's questions are answered today. A question sent while an earlier one is unanswered
  is stored all the same, and its state is `queued` until John answers it.
- The same `client_id` with the same text returns the same `turn_id` (`202`), whatever state the
  turn is in by then.

| Status | Category | When |
|---|---|---|
| 400 | `invalid_input` | the body is not as above; the text is empty, too long or has a NUL; the message was forgotten since |
| 409 | `ambiguous` | this `client_id` was already used with other text |
| 429 | `rate_limited` | the owner's hourly question cap (`PA_ASK_RATE_PER_HOUR`, shared by all three interfaces through the database), the only refusal for asking. Nothing was stored |
| 503 | `source_unavailable` | John cannot store the question now (starting or stopping, or the store busy) |

#### `GET /api/v1/chat/turns/{turn_id}`

One owner turn and its reply, from any interface (one conversation per owner, R1).

```json
{"schema": 1, "turn_id": "turn_215", "interface": "app", "asked_at": "2026-11-25T09:14:02Z",
 "question": "When is my flight to Lisbon?",
 "state": "answered", "category": null,
 "reply": {"at": "2026-11-25T09:14:09Z", "text": "Your flight leaves on 23 December at 18:40.",
           "citations": [{"kind": "task", "label": "Christmas trip to Lisbon", "task_id": "obl_..."}]},
 "activity": null, "poll_after_ms": null}
```

- `interface` is `telegram`, `terminal` or `app` (`OwnerInterface`), derived by code from the
  question's stored resource (`pa.memory.conversation.interface_of`). A reply's interface is its
  question's.
- `state` comes from the stored reply's plan outcome:

  | `state` | Meaning | `reply` | `category` |
  |---|---|---|---|
  | `queued` | stored, no reply yet: waiting behind an earlier question or background work, or being answered (`activity` says which, from H2b) | `null` | `null` |
  | `answered` | John answered (outcome `answered`) | the reply | `null` |
  | `refused` | the turn ended without an answer and John said so in a fixed line | that line, `citations: []` | `budget_exhausted` (outcome `budget_exhausted`: the episode budget ran out); `source_unavailable` (`model_unavailable`: the model could not be reached or waits for a hosted limit); `verifier_failed` (`unreliable`: code could not use the model's output) |
  | `expired` | too old to answer when John got to it (10 minutes, `STALE_QUESTION_AFTER`); the fixed apology is the reply, stored for the interface that asked and sent nowhere else (R2) | the apology | `null` |
  | `erased` | the question or its reply was erased (a forgotten source, a reply that cited too much to keep) | `null` | `null` |

  A queued question that waits more than ten minutes (behind a long turn, or while the machine
  slept) gets the apology instead of an answer (`expired`), as a Telegram question does; until the
  apology is stored it stays `queued`. The app polls until a final state. `/forget chat` removes
  turns altogether (then `404`).
- `question` is the owner's own text; `null` once erased.
- `reply.text` is John's stored reply, plain text. It never holds the private one-use line a turn
  sends as its own message (an approval request's code). For a `terminal` or `app` turn that line
  is not sent at all: the proposal waits in `GET /api/v1/inbox` and is approved with the app
  confirmation code below.
- `citations` are the sources the reply rests on that still exist (`live_cited`), at most 20, in
  the reply's order.
  - `kind` is one of `task`, `note`, `message`, `fact`, `reference`, `tool`.
  - `label` is a code-rendered plain string (a task title, a note, "WhatsApp, Family, 20 Nov"),
    never a phone number or an email address; `null` under minimal replies.
  - `task_id` is the task's ID for `kind: "task"`, else `null`.
- `activity`: the activity line while `queued` (below); `null` in every other state, and always
  `null` until H2b lands.
- `poll_after_ms`: how long the app waits before polling this turn again. 1,000 while queued in
  the first two minutes, 3,000 until ten minutes, 10,000 after; `null` in a final state.
- `404` for an unknown turn ID or another owner's.

#### The activity line (H2b)

`activity` while `state` is `queued`:

```json
{"stage": "tool", "tool": "calendar", "calls_used": 2, "calls_cap": 8, "seconds": 4.1, "since": "2026-11-25T09:14:05Z"}
```

- `stage` is one of `waiting` (stored; an earlier question or background work holds the model), `model`
  (a model call is running), `tool` (a tool is running), `writing` (the reply is being stored).
- `tool` is set only for `stage: "tool"`: one of `calendar`, `tasks`, `notes`, `memory`, `search`,
  `web`, `flights`, `sites`, `skills`, `other`.
- `calls_used` and `calls_cap` are the episode's model calls (cap 8); `seconds` is its active time
  (cap 120); `since` is when this stage began. A value the run record does not keep is `null`,
  never invented.
- Code writes these fields from the running turn's episode and tool records. There is no
  sentence: the app writes one from the fields in its own language (en, pt). Nothing from the
  model, a tool argument or a tool result is ever in it.

#### `GET /api/v1/chat/turns?before=<turn_id>&limit=<n>`

The conversation for the chat screen's history.

```json
{"schema": 1, "turns": [{"...": "turn objects as above, without activity and poll_after_ms"}], "more": true}
```

- Every owner turn of the owner's conversation, from all three interfaces, each labelled with its
  `interface`; oldest first within the page.
- `limit` is 1 to 50 (default 20). Without `before`, the newest turns; with it, the turns older
  than that one. `more` says whether older turns exist. A bad `limit` or `before` is `400`.
- `/new` starts a new session but hides nothing here.

### Confirmations and held edits (H1b; R5.2, R5.3)

#### `GET /api/v1/confirmations`

Everything waiting for the owner's Yes or No, whichever interface asked.

```json
{"schema": 1, "items": [
  {"id": "cnf_7Qx...", "kind": "edit", "asked_in": "telegram", "turn_id": "turn_212", "task_id": "obl_...",
   "preview": "Move the reminder of #3f2a9c to Fri 27 Nov 09:00", "digest": "sha256:...", "expires_at": "2026-11-25T09:24:00Z"},
  {"id": "act_...", "kind": "calendar", "asked_in": "app", "turn_id": "turn_214", "task_id": null,
   "preview": "Add 'Dentist' on Mon 30 Nov 10:00", "digest": "sha256:...", "expires_at": "2026-11-25T09:26:00Z"},
  {"id": "cnf_2Lm...", "kind": "site", "asked_in": "terminal", "turn_id": null, "task_id": null,
   "preview": "Add docs.example.org to trusted sites", "digest": "sha256:...", "expires_at": "2026-11-25T09:30:00Z"}
]}
```

- `kind`:
  - `edit`: a task or note change asked for in a chat turn that read other people's text, held for
    the owner (D4.20);
  - `site`: a trusted-site change (D5.7);
  - `calendar`: a calendar write from a chat turn that read other people's text, or the delete of
    an event with guests (a `confirm_token` action, AD-30).
- `id` is an opaque server handle. It is never the code the Telegram buttons carry or that
  `/sites confirm` takes, and the app never parses it.
- `asked_in` is the interface where the change was asked (`OwnerInterface`); `turn_id` the chat
  turn that held it, or `null` (a command); `task_id` the task it changes, or `null`.
- `preview` is rendered by code from the held change's typed fields (untrusted parts cleaned,
  never model text). It is always present, minimal replies or not.
- `digest` names the exact held change (for `calendar`, the action's payload hash). The app sends
  it back with the answer, so what runs is what the owner saw.
- An item can go at any time: answered in another interface, expired, or forgotten by a restart.
  The list is the truth. The app reads it again after every answer, and when a turn named in
  `turn_id` reaches a final state.

#### `POST /api/v1/confirmations/{id}`

```json
{"answer": "yes", "digest": "sha256:..."}
```

`answer` is `"yes"` or `"no"`.

```json
{"schema": 1, "id": "cnf_7Qx...", "outcome": "done", "reply": "Reminder moved to Fri 27 Nov 09:00."}
```

- `outcome`: `done` (the held edit or site change was applied), `approved` (the calendar write was
  approved and goes out through the action path; its result shows in the reply record or the
  task's `actions`), `declined` (nothing changed).
- `reply` is the code-written result line, plain text.
- **Bound to the owner and the change, once (R5.3).** A change held in one interface can be
  confirmed in any other. The first answer wins and ends the others. Surviving a restart is
  optional.
- **A site change in the app is a tap plus `digest`.** Telegram's rule of typing the code back
  (D5.7) is replaced in the app by the tap and the digest, because the app is an authenticated
  owner session (as the terminal's y/N is). The code never leaves the server.
- A calendar `yes` makes the server issue the app's own confirmation token for that action and
  spend it in the same request (R5.2: each interface issues its own token, a new one supersedes
  the old, one decision ends the others). The token never leaves the server. The app and the
  terminal both act as `cli`, so the channel alone cannot tell them apart; `pa.appserver` binds the
  app's token to the app session.

| Status | Category | When |
|---|---|---|
| 400 | `invalid_input` | the body is not as above |
| 404 | `invalid_input` | unknown ID, another owner's, or one the server no longer holds |
| 409 | `stale_revision` | `digest` is not the held change (a newer proposal replaced it), or the task or note changed since it was held. Nothing ran |
| 409 | `permission_denied` | already answered, in this or another interface |
| 410 | `approval_expired` | past `expires_at` (ten minutes for an edit or a site change; the token's life for a calendar write) |
| 503 | `source_unavailable` | John is starting or stopping, or the store is busy |

### Exact approval of a background proposal (H1b, R5.1)

A proposal John made in the background (a calendar move it prepared, for example) is an `exact`
action. It is approved only by the exact one-use approval of its action ID, payload hash and
nonce, decided once whichever interface spends it (R5.1). The app never sees the nonce and never
reissues one. It uses an **app confirmation code**: the owner asks for a code on the approval card,
reads it there and types it back; only then does the server submit the exact approval through the
router. There is no one-tap approve.

**How the server spends the exact approval** (AD-38 H0 clarification 1). The clear nonce is kept
only while the approval request is unsent; after that the database holds only its hash. So:

- while the request notice is still unsent, the server submits the stored `/approve` line;
- otherwise, it spends a one-use token it minted when it issued the app code, in the AD-30 12.2
  button form, bound to the action ID, the payload hash, the owner and the channel. Minting it
  supersedes the action's Telegram Confirm button; the typed Telegram line keeps working until one
  decision is recorded.

The `ApprovalService` entry point for `cli` in `exact` mode is H1b's change to
`actions/approvals.py`, owned by the orchestrator. The one-use and payload-hash rules are
unchanged: this is the approval AGENTS.md describes as "typed or given by the one-use button
token".

#### `GET /api/v1/approvals/{action_id}`

The approval card of one action awaiting the owner's exact approval (an item of
`GET /api/v1/inbox`).

```json
{"schema": 1, "action_id": "act_...", "label": "Move a calendar event", "task_id": "obl_...",
 "preview": "Move 'Team sync' from 14:00 to 15:00 on Tue 24 Nov", "payload_hash": "sha256:...",
 "expires_at": "2026-11-25T09:24:00Z"}
```

- `label` is the capability's code label. `expires_at` is the action's own approval window.
- `preview` is rendered by code from the action's typed payload, never from model text. Unlike the
  inbox's, it is always present, minimal replies or not: the owner never approves unseen.
- `404` for an unknown action, another owner's, or one not awaiting an exact approval. A
  `confirm_token` calendar write is in `GET /api/v1/confirmations` instead.

#### `POST /api/v1/approvals/{action_id}/code`

```json
{"payload_hash": "sha256:..."}
```

```json
{"schema": 1, "action_id": "act_...", "code": "K7Q-4MZ", "expires_at": "2026-11-25T09:16:02Z"}
```

- The code is 6 characters from `ABCDEFGHJKMNPQRSTUVWXYZ23456789` (no 0, O, 1, I or L), shown as
  `XXX-XXX`. Typed back, case, spaces and hyphens are ignored.
- It is bound to the action ID, the payload hash the app sent (which must be the action's) and
  **this session**. The session binding is `pa.appserver`'s, since the app and the terminal both
  act as `cli` and the channel alone cannot tell them apart. It lives two minutes, or until the action's own window ends if that is sooner,
  and it is used once. A new code for the same action and session replaces the old one, which stops
  working.
- It is never the nonce, a part of it or a button token, and nothing about it helps anyone build
  the `/approve` line.
- The server keeps only its SHA-256, in memory, compared in constant time, and never logs it.
  Signing out or a restart ends every code.
- It is a deliberate-act check, not a second factor. It makes approving a typed act per card,
  bound to that card and that session, for two minutes. A script holding the session token could
  read it like the page does; keeping scripts out of the page is the session token's job (the CSP,
  text-only rendering, the origin rule).

| Status | Category | When |
|---|---|---|
| 400 | `invalid_input` | the body is not as above |
| 404 | `invalid_input` | as for the card |
| 409 | `permission_denied` | `payload_hash` is not the action's, or a decision was already recorded in any interface |
| 410 | `approval_expired` | the action's own window has passed |
| 429 | `rate_limited` | more than 10 codes asked by this session in 10 minutes |

#### `POST /api/v1/approvals/{action_id}`

```json
{"payload_hash": "sha256:...", "code": "K7Q4MZ"}
```

```json
{"schema": 1, "action_id": "act_...", "state": "ready", "reply": "Approved. John AI will move 'Team sync' and tell you when the calendar shows it."}
```

- The body has exactly these two fields; a nonce is never accepted here.
- Only after every check below passes does the server submit the exact approval of this action ID
  and payload hash through the owner router, as the owner's decision on the `cli` channel. It is
  decided once, whichever interface spends it first.
- `state: "ready"` means approved. The dispatch and its receipt follow in the supervisor; the
  outcome shows in the task's `actions` (`GET /api/v1/tasks/{id}`).

The checks run in this order. The first that fails answers, and nothing after it runs. Each
refusal has a fixed sentence; a missing code and a wrong code share one, so no answer says whether
another session holds a code.

| # | Check | Refusal | The code afterwards |
|---|---|---|---|
| 1 | the body and the `action_id` have the right shape | 400 `invalid_input` / 404 | untouched |
| 2 | the action exists, is this owner's and is an `exact` action | 404 `invalid_input` | untouched |
| 3 | it still awaits approval: no decision recorded, not cancelled. **A replayed code** finds the decision its first use recorded | 409 `permission_denied` | spent |
| 4 | the action's own window is open | 410 `approval_expired` | spent |
| 5 | this session holds a live code for this action. **A code issued to another session** is not this session's: it is refused as a wrong code, and the other session's code stays usable | 400 `invalid_input` | the other session's: untouched |
| 6 | the code's two minutes have not passed. **An expired code** (ask for a new one; the action's own window is untouched) | 410 `approval_expired` | spent |
| 7 | `payload_hash` equals the hash the code was issued for and the action's. **A wrong hash** (open the card again and ask for a new code) | 409 `permission_denied` | spent |
| 8 | the typed code matches, compared in constant time. **A wrong code** | 400 `invalid_input` | counts; the third wrong try voids it |
| 9 | the router records the approval | its refusal, typed: 409 `stale_revision` (the task moved on and the action was cancelled), 410 `approval_expired`, 409 `permission_denied` (decided meanwhile, or a recovery hold) | spent |

#### `POST /api/v1/approvals/{action_id}/deny`

```json
{"payload_hash": "sha256:..."}
```

```json
{"schema": 1, "action_id": "act_...", "state": "denied", "reply": "Not approved. John AI will not propose this again."}
```

The owner's standing No, exactly as `/deny <action>` through the router (H-11: the same change is
not proposed again). No code: a denial sends nothing. Refusals as for the code request, without
the 429.

#### `reissue` is never reachable from the API

No route calls `ApprovalService.reissue` or `LocalOwnerChannel.reissue`, for an app session or a
terminal session, and `reissue` is not in the router grammar the chat route runs. A new approve
line stays a terminal verb (`john reissue`), run in the terminal's own process on the owner's
screen. H1b adds a policy test that `pa.appserver` references neither.

### The terminal session (H2a, R7)

While `john run` runs, `john` and `john ask` are clients of these routes: a question goes to
`POST /api/v1/chat/messages`, and the terminal polls `GET /api/v1/chat/turns/{turn_id}` for the
activity line and the answer. There is never a second model user: `beside_run` is retired. When
`john run` is not running, the terminal works alone, as today.

#### Two login slots

| Slot | File | Minted by | The session's interface |
|---|---|---|---|
| app | `<data dir>/app/login.json` | `john app` | `app` |
| terminal | `<data dir>/app/login-terminal.json` | the `john` terminal, when it finds `john run` listening | `terminal` |

- Each slot holds one live code with the APP-1 rules: 256 bits, kept as its SHA-256, two minutes,
  used once, mint and redeem under the slot's file lock, no lockout. Minting in one slot never
  replaces the other's code, so opening the app never spoils a terminal's sign-in, nor the
  reverse.
- `POST /api/v1/session` keeps its body, `{"code": "<one-time login code>"}`. The server looks for
  the code in both slots, and **the slot that holds it decides the session's interface**, written
  into the session at redeem time. A field such as `interface` or `slot` in the body is ignored like
  any other extra field. The answer gains the label:

  ```json
  {"schema": 1, "token": "<session token>", "interface": "terminal"}
  ```
- `GET /api/v1/me` gains `"interface": "app"` or `"terminal"`: the calling session's.
- A phone's device token (APP-4) is an `app` session.
- A terminal session's token lives only in the terminal process's memory, is never written to
  disk, and is signed out (`DELETE /api/v1/session`) when the terminal exits. Its time limits are
  the APP-1 ones.

#### What a terminal session does

- Its questions are stored with `CLI_CHAT_ID`, so their interface is `terminal`: the reply is read
  in the terminal, and the stale apology goes only there (R2).
- While `john run` runs, its commands go through the same chat route as its questions (R4, AD-38
  H0 clarification 7), and a pasted `/approve` line is accepted there. The terminal-only verbs,
  `reissue` and approving by ID with the code's last four characters stay in the terminal's own
  process and never reach the API.
- **When the API is unavailable**, the terminal says so in one typed sentence
  (`source_unavailable`), never a traceback and never a second model:
  - no `listening.json`, or a process ID in it that is not running;
  - a refused connection;
  - `421` (another program holds the port) or `503` (John is starting or stopping);
  - an answer that is not this API's JSON.

  The terminal reads the port from `listening.json`, talks only to `127.0.0.1` on it, and builds
  its HTTP client with `follow_redirects=False` and `trust_env=False`.

### Server notes for H1a to H2b (the orchestrator's; the app does not rely on them)

- **H1a.** Turn reads join `source_events` on the turn's `event_id` for its resource and call
  `interface_of`. `_fresh_questions`, `_answer_expired` and `unanswered` select by interface
  instead of excluding `CLI_CHAT_ID`. `_answer` skips every Telegram send for a `terminal` or `app`
  turn: the reply, the private line, confirmations, held edits and typing. App and terminal
  questions join the one owner-first queue, oldest first, like Telegram's.
- **H1b, the exact approval.** As "How the server spends the exact approval" above: the stored
  line comes from the unsent notice (`build_inbox_view`), and the token from the new
  `ApprovalService` entry point. The app codes and their session binding live in `pa.appserver`,
  beside `Sessions`.
- **H1c.** The pasted-`/approve` refusal for app sessions is decided on the router's parsed
  command (its kind), never by matching the text.
- **H1b, confirmations.** `ConfirmationBook` entries for held edits and site changes bind to
  (owner, change digest) instead of (owner, channel, chat). The book's code stays on the server,
  and `id` maps to the entry. Whether pending entries survive a restart is H1b's choice; the
  contract allows either.
- **H2a.** A second `LoginCodes` on `login-terminal.json`; `Sessions.open` records the interface
  with the token's hash, and `Sessions.valid` returns it.
- **H2b.** The activity fields come from the running turn's `ChatBudget` and tool-call records, in
  memory; nothing is stored for them.

## Actions (APP-3) and devices (APP-4)

Chat and approvals are in the [AD-38 additions](#ad-38-additions-chat-confirmations-approvals-the-terminal-session)
above. Until APP-3 adds its own routes, a task or memory action (accept, dismiss, done, snooze,
pin, forget, pause) is the router command sent through `POST /api/v1/chat/messages` (for example
`/done <task id>`), with the router's reply and refusal category (AD-36 section 4: every owner
action goes through the same command router). Dedicated action routes (APP-3) and devices (APP-4)
are defined in their own briefs and added to this file by an orchestrator commit before those
slices start.
