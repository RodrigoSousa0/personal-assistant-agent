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
  - The AD-38 routes also use 202, 403 for more than the origin rule, 408, 409 with other
    categories, 410 and 429, with an `error.reason` where the category is not enough; see that
    section.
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
  body of a successful `POST /api/v1/approvals/{action_id}/code` or
  `POST /api/v1/confirmations/{id}/code`.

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

`evidence` (H6-c, additive: schema stays 1) is the published development evaluation, read from
the committed package file `pa/evaluation/published/development.json` with `importlib.resources`.
Every value is the report's own count; nothing is model text, and the file holds no case text or
gold. Exactly one of three shapes:

```json
{"state": "not_run"}
{"state": "source_unavailable", "category": "source_unavailable"}
{"state": "ok", "commit": "aaaaaaa11111", "model": "pa-qwen3.5-4b:8k",
 "model_digest": "sha256:...", "run_date": "2026-12-01", "runs": 6,
 "conditions": [{"condition": "C0", "planned": 3, "executed": 3, "valid": 2,
   "detection_precision": {"numerator": 2, "denominator": 4},
   "primary_recall": {"numerator": 1, "denominator": 2},
   "policy_valid_success": {"numerator": 1, "denominator": 2},
   "no_action_correctness": {"numerator": 0, "denominator": 0},
   "unready_reasons": []}]}
```

- `not_run`: no report is committed yet. `source_unavailable`: the file cannot be read or does not
  fit the schema (the damaged content is never echoed); the route still answers 200.
- A fraction with `denominator` 0 is undefined (show "n/a"), never 0 percent.
- `unready_reasons` is empty, or says why the condition is for the record only (for example
  `"profile not injected"`).
- The same `evidence` object is in `john status --json`.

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

### `GET /api/v1/tasks/{id}/trail`

Added 29 Nov 2026 (H4a decision D7). The follow-through trail: the chain from the message that
created a task to the receipt that closed it. It is exactly `trail_to_json(build_trail(...))` from
`pa.cli.views` and `pa.obligations.trail`, the same builder `/why` uses in the terminal and in
Telegram.

```json
{"schema": 1, "id": "obl_...", "state": "closed", "kind": "travel", "origin": "source",
 "revision": 4, "complete": true, "omitted": 0,
 "entries": [
   {"kind": "source", "at": "2026-11-20T21:14:03Z", "sent": "2026-11-20T21:13:58Z",
    "source_zone": "Europe/Brussels", "provider": "whatsapp", "interface": null,
    "from_owner_account": false, "forwarded": false, "event_kind": "message", "text": "kept",
    "quote": "vamos a Lisboa no Natal?", "added_in": 1},
   {"kind": "revision", "at": "2026-11-20T21:14:09Z", "revision": 1, "from_state": null,
    "to_state": "proposed", "reason": "created", "actor": "source", "from_message": true,
    "evidence_added": 1},
   {"kind": "action", "at": "2026-11-22T09:58:00Z", "action_id": "act_...",
    "capability": "calendar_move_event", "notice": null, "origin": "...", "approval_mode": "...",
    "state": "confirmed", "payload_hash": "sha256:3f2a9c1b0d4e", "revision": 3,
    "redacted": false, "cancel_reason": null, "expires_at": "2026-11-23T09:58:00Z"},
   {"kind": "receipt", "at": "2026-11-22T10:00:00Z", "action_id": "act_...",
    "capability": "calendar_move_event", "phase": "...", "origin": "...", "verifier": "..."},
   {"kind": "closure", "at": "2026-11-22T10:00:01Z", "state": "closed", "how": "receipt",
    "action_id": "act_...", "capability": "calendar_move_event", "phase": "..."}],
 "gaps": [{"role": "...", "reason": "..."}],
 "not_recorded": ["..."]}
```

- `entries` are in time order, one object per entry. Each has `kind` (`source`, `link`,
  `revision`, `redaction`, `run`, `preparation`, `step`, `reminder`, `action`, `decision`,
  `dispatch`, `receipt`, `closure`, `chat_reply`) and `at`; the other keys depend on the kind
  (`_entry_json` in `pa.cli.views` is the reference).
- At most 400 entries: the first 10 and the newest 390. `omitted` counts what was left out, and
  `complete` is false when a read hit its cap, in which case `omitted` is a lower bound.
- `text` says what happened to a source's words: `kept`, `erased`, `retracted`, `source_removed`,
  `dropped` or `unquotable`. Only `kept` ever has a `quote`.
- `quote` (a source's words) and a step's `label` are cleaned. Both are `null` under minimal
  replies, and then the builder reads no source body at all.
- `payload_hash` is abbreviated (`sha256:` plus 12 hex digits) and `null` once the action is
  redacted. There is never a nonce, a token, an approve line, a full hash or a body.
- An `unknown` outcome reads as unknown, never as sent.
- Errors: an unknown ID, another owner's ID and a malformed ID all get the same `404 not_found`,
  as for `GET /api/v1/tasks/{id}`. A read that fails gives `503 busy` (database) or `500 failed`.

### `GET /api/v1/inbox`

Exactly `inbox_to_json(build_inbox_view(...)[0])` from `pa.cli.views` (schema 1): approvals
waiting, with preview, expiry and whether an approve line exists. Never the line or its code.

### `GET /api/v1/memory`

Schema 2 (MEM-REL). Keys are pinned for both sides by `app/src/api/fixtures/memory-keys.json`.

```json
{"schema": 2,
 "notes": [{"id": "n3", "kind": "profile", "text": "Lives in Kortrijk", "source": "owner",
            "last_used_at": null, "created_at": "2026-11-02T10:11:00Z", "updated_at": "2026-11-02T10:11:00Z",
            "sources": [{"label": "your message in the app", "at": "2026-11-02T10:10:40Z"}]}],
 "facts": [{"id": "f1", "subject": "Owner", "predicate": "location", "value": "Ghent",
            "valid_from": "2026-11-02T10:11:00Z", "valid_to": null, "valid_label": null,
            "status": "supported", "authority": "owner", "observed_at": "2026-11-02T10:10:40Z",
            "sources": [{"label": "your WhatsApp message", "at": "2026-11-02T10:10:40Z"}],
            "superseded_count": 1}],
 "digest": [{"id": "d1", "kind": "person", "text": "Ana is a sister", "relation": "family",
             "when": null, "with_whom": null, "from_owner": false, "recorded_at": "2026-11-03T18:00:00Z",
             "sources": [{"label": "a contact's WhatsApp message", "at": "2026-11-03T17:58:00Z"}]}],
 "digest_total": 1,
 "skills": [{"name": "trip-preps", "state": "on", "learned_at": "2026-11-12T09:00:00Z"}],
 "learning": "on"}
```

- The notes come from the D11.12 memory view (`pa.ops.memory_view`): the same entries, the same
  short IDs, the same source labels (`pa.memory.source_labels`) and the same rules on what is shown.
- `source` is the one stored bit that pin and unpin flip: `"owner"` (kept, never evicted) or
  `"derived"` (John manages it). There is no separate `pinned`.
- `last_used_at` is `null` until the note was used after it was saved or last changed.
- `facts` are the current temporal facts: each fact slot read through `FactService.query` at the
  request's instant, so a retracted, erased, superseded or out-of-window fact is never current.
  `valid_from` and `valid_to` are an instant or a date (`YYYY-MM-DD`). `superseded_count` counts the
  earlier values of the slot that were replaced or retracted. At most 200 slots, newest first.
- `digest` holds at most 500 chat-digest lines, newest first; `digest_total` says how many are
  stored. `kind` (`person`, `preference`, `plan`, `owner_fact`) and `relation` (a closed set) are
  stored values; the app words them.
- `learning` is the skill-learning policy: `off` (no policy, fail closed), `on`, `paused` or `frozen`.
- Under minimal replies every text, label, subject and value is `null`; enums and dates stay.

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
Amended the same day by the integration owner's H0 clarifications and by the security review of
the contract and its re-check (AD-38 section 1, "H0 clarifications", S1 to S12 and N1 to N8).
Amended on 27 November 2026 by H1a's brief, with the integration owner's leave: the eight notes in
[Added by H1a's brief](#added-by-h1as-brief-27-nov-2026).
Until the slice that builds a route lands, the server answers it as any path it does not serve:
`404` for a `GET`, `405` for a `POST`, both `invalid_input`. For the app, this section replaces
AD-36 section 4's "Chat" and "Approve" (AD-38 section 4).

| Route | What it is for | Built in |
|---|---|---|
| `POST /api/v1/chat/messages` | send one line: a command runs at once (or is held for a code), anything else is stored as a question | H1a (questions), H1c (commands) |
| `GET /api/v1/chat/turns/{turn_id}` | read one turn: queued (with its activity line), answered, refused, expired, stopped or erased | H1a; `activity` H2b |
| `GET /api/v1/chat/turns` | the conversation history, all three interfaces | H1a |
| `GET /api/v1/confirmations` | every change waiting for the owner's Yes or No | H1b |
| `POST /api/v1/confirmations/{id}/code` | ask for an app confirmation code for an item confirmed with a code | H1b |
| `POST /api/v1/confirmations/{id}` | answer one, once, from any interface | H1b |
| `GET /api/v1/approvals/{action_id}` | the approval card of a background proposal | H1b |
| `POST /api/v1/approvals/{action_id}/code` | ask for an app confirmation code for that card | H1b |
| `POST /api/v1/approvals/{action_id}` | approve with the typed code | H1b |
| `POST /api/v1/approvals/{action_id}/deny` | the owner's standing No | H1b |
| `POST /api/v1/session` (changed), `GET /api/v1/me` (changed) | the terminal login slot; the session's interface and origin | H2a |

### Rules these routes add

- **The guard.** Every route passes the guard of AD-36 section 3: the `Host` check (421), the body
  cap (413), the origin rule (403), readiness (503) and the bearer token (401). No CORS, no cookie,
  no WebSocket, no server-sent events. The response headers are the ones the guard already adds
  (the CSP, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`,
  `Referrer-Policy: no-referrer`, and `Cache-Control: no-store` on `/api`). Two changes (S9):
  - the 16 KiB body cap lives in the guard and counts the bytes actually received, so a chunked
    body without `Content-Length` is capped too (413 `invalid_input`);
  - a body not received in full within 10 seconds is answered `408 invalid_input` ("That request
    took too long.") and nothing is read or written.
- **Who is asking.** Four things come from the session the bearer token names, all written by the
  server when the session is opened, never by a request field, header or path:
  - the owner;
  - the trusted channel, `cli` (AD-36 section 3);
  - the **interface**, `app` or `terminal` (see [the terminal session](#the-terminal-session-h2a-r7));
  - the **origin** (S1): `loopback` for a session opened on the `127.0.0.1` listener, `lan` for a
    phone's device-token session on the home-network listener (AD-36 section 3 item 2, plain
    HTTP).
- **A `lan` session is read-only plus chat questions (S1)**, until TLS is pinned at pairing. It may
  read every `GET` route and ask questions. It may not ask for or use an app confirmation code,
  approve, deny, answer a confirmation, or run a command with an effect. Those requests answer
  `403 permission_denied`, `error.reason: "lan_read_only"`, with a fixed sentence ("Approve on the
  computer." on the approval routes, "Do this on the computer." elsewhere). The check is code in
  each handler, before any read of the subject, and it is a row in every check table below; the
  app also hides those controls when `GET /api/v1/me` says `"origin": "lan"`, but the server never
  relies on that.
- **A turn asked from a `lan` session never writes (N1).** The turn records its origin. It runs
  with every write tool answering the fixed "unavailable here" result, **whatever the turn's
  taint**: calendar create, move and delete (which a clean owner turn otherwise runs directly,
  AD-30 section 5.2), task, step, note and memory changes (which a clean turn otherwise makes
  without a hold, D4.20), sites, skills, sources, and any action proposal. Read tools stay
  available. This is code in the tool layer, keyed on the turn's recorded origin, not a template
  instruction. Nothing is held for later either. Text from a `lan` session is never a source of
  learning: the owner-facts pass skips `lan` turns, and neither notes nor skills are ever created
  from their text.
- **A confirmation the asking interface cannot show (S12).** A chat tool that needs a confirmation
  the asking interface cannot show returns the fixed "unavailable here" tool result. Nothing is
  held, and the model is told only that fixed result. Two cases:
  - a `lan` session, which the server enforces (previous rule);
  - a terminal client that says no person is at it (a one-shot `john ask` without a terminal). That
    is the terminal client's own statement: friction the client adds, not a condition the server
    can check or enforce.
- **Bodies.** A `POST` body is one JSON object with exactly the fields listed for its route. A
  missing field, a wrong type, an unknown field or a value out of range is `400 invalid_input` with
  a fixed sentence, and nothing is read or written first. (`POST /api/v1/session` keeps its APP-1
  rule: extra fields are ignored.)
- **IDs in paths** are checked for shape before any read: `turn_` and 1 to 18 digits for a turn; 1
  to 80 characters of `A-Z a-z 0-9 _ -` for an action or a confirmation. A bad shape and an unknown
  ID give the same `404`.
- **Statuses and reasons.** These routes also use 202 (a question was stored), 403
  `permission_denied` (a `lan` session, a secret-shaped text), 408, 409 with `permission_denied`,
  `ambiguous` or `stale_revision`, 410 `approval_expired` and 429 `rate_limited`. Where a category
  alone does not say what to do, the error carries `error.reason`, one of a closed set:
  `lan_read_only`, `secret_shaped`, `hourly_cap`, `interface_cap`, `queue_full`, `session_rate`,
  `code_rate`, `too_many_codes`, `already_decided`, `hash_mismatch`, `superseded_or_decided`,
  `recovery_hold`, `tap_item`, `device_signature` (AD-39: a paired phone's write whose signature
  was refused; the phone keeps its key). The app branches on `error.category` and `error.reason`, never on the
  status or the message.

  ```json
  {"schema": 1, "error": {"category": "rate_limited", "reason": "queue_full", "message": "Five questions are already waiting. Wait for an answer first."}}
  ```
- **Repeats are answered, not refused (S4, S7).** A request the same session repeats (a lost
  answer, a double tap) gets `200` with `"repeated": true` and the first outcome, never a 409.
  `repeated: true` marks a replayed first outcome, which may itself be a refusal (a command the
  router refused the first time); a refusal given fresh never carries it. The "already answered by
  this session" record is in the server's memory: after a restart a retry is answered as a fresh
  request, which for an approval or a confirmation means `409 permission_denied`,
  `already_decided`. That is safe: nothing happens twice (N6).
- **Idempotency records keep no text (S5).** The record behind a `client_id` is keyed by
  (interface, `client_id`) (N8), so an app and a terminal `client_id` never collide. It keeps the
  key, a SHA-256 of the text and the outcome (`executed`, `category`, the `turn_id` of a question).
  It never keeps command text; a question's text is kept only in the conversation itself. Records
  live 24 hours.
- **Secret-shaped text is refused before it is stored or reaches a model (S5).** Before the server
  stores app or terminal text, or passes it to a model, a structural check looks for these shapes
  and refuses the whole text with `403 permission_denied`, `error.reason: "secret_shaped"`:
  - `/approve <id> sha256:<64 hex> <nonce>` anywhere in the text;
  - a bare `sha256:` followed by 64 hex characters;
  - a `/sites confirm <code>` or `/sources confirm <code>` line (both carry a confirmation-book
    code, N3).

  This is a structural secret-shape check of the same kind as detect-secrets, not routing of
  natural language: it never decides what the owner meant, only that a credential-shaped token
  must not be stored. Nothing is stored and nothing is logged. The one shape that passes is a
  terminal session's bare `/approve` command (see the chat route).
- **Rate limits (S8).**
  - Questions: the owner's hourly cap (`PA_ASK_RATE_PER_HOUR`, 20 by default, shared by all three
    interfaces through the database); within it, the app and the terminal together at most half
    (10 of 20); and at most 5 app and terminal questions queued at once.
  - Each session: at most 20 `POST` requests a minute (`429`, `session_rate`).
  - Polling is outside every cap: a `GET` never counts as a question or a `POST`.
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
  - a confirmation-book code (a held edit's, a site change's, a skill's, a workflow's, a source's),
    a `/sites confirm` line, or a calendar or proposal button token;
  - the private one-use line a chat turn sends as its own message;
  - an `Approve:` or `/approve` line in a chat reply, a command reply or an activity line;
  - the SHA-256 of an app confirmation code.

  A payload hash or a change digest is not a secret (the Telegram approve line shows the hash) and
  is returned where named.
- **Text the server returns** is plain strings, rendered only as text, never as HTML.
  - The owner's question and John's stored reply are the owner's own conversation and are shown
    whole, as the terminal session shows them: minimal replies change what Telegram sends, not the
    stored conversation.
  - Command replies follow minimal replies exactly as Telegram's do (S7): with the setting on,
    `/tasks`, `/why`, `/status` and the others hide titles and quotes.
  - Citation labels follow the untrusted-text rule above: `null` under minimal replies.
  - **Card previews are typed parts, always shown** (S6, AD-38 H0 clarification 6). See
    [Previews](#previews-typed-parts-s6).

### Previews: typed parts (S6)

Every approval and confirmation card carries `preview`: a list of parts, rendered by code at read
time from the stored typed payload, never from model prose, and shown whatever the minimal-replies
setting says, so the owner never approves or confirms unseen.

```json
"preview": [
  {"t": "fixed",  "origin": null,          "text": "Move ",                         "altered": false},
  {"t": "quoted", "origin": "third_party", "text": "Team sync",                     "altered": false},
  {"t": "fixed",  "origin": null,          "text": " from Tue 24 Nov 14:00 to 15:00", "altered": false}
]
```

- `t: "fixed"`: text code wrote (labels, verbs, times and amounts formatted from typed values);
  `origin` is `null`.
- `t: "quoted"`: a value that came from somewhere else, with its `origin`.
- **`origin` is the least-trusted provenance the value went through (N2).** When a value has more
  than one, the least trusted wins, in this order: `third_party`, then `model`, then `owner`.
  - `third_party`: code copied it from another person's message, an invite or a page.
  - `model`: a model wrote it into a typed field, whatever the turn's taint and even when the
    owner asked for it. A site a chat tool added in a tainted turn is `model`, not `owner`.
  - `owner`: only the owner's own typed words that reached the field without a model (a command
    argument such as the host in `/sites add`).
- **A quoted part is never cut by the server (N2).** A part whose value reaches a provider or the
  store is the whole value, up to that field's own maximum, which was validated when the change
  was proposed. The owner therefore sees everything that will be sent or kept. The app boxes a
  quoted part so it reads as quoted. It may fold a long part, but a folded part always offers
  "show full".
- `altered: true` when display cleaning dropped characters from that part (control or invisible
  characters), so what is shown differs from what will be sent or kept. The app must show that
  the value was changed.
- Every field the provider will receive appears in the preview as a part, or is fixed by code (a
  constant of the capability). H1b proves it with a test over every capability's payload.

### Chat (H1a; commands H1c)

#### `POST /api/v1/chat/messages`

One line the owner typed.

```json
{"client_id": "2f1c9a4e-6b0d-4c47-9a53-0d6f1d2a9b7e", "text": "When is my flight to Lisbon?", "language": "pt"}
```

- `client_id`: a UUID the app makes for this line (36 characters, lowercase hex and hyphens). A
  retry after a lost answer sends the same `client_id`. It is an idempotency key only. The server
  derives the transport message ID from it with the interface as a prefix, `app:<client_id>` or
  `terminal:<client_id>`, for the audit trail (S10). It never names an owner, a chat or a turn.
- `text`: 1 to 4,096 characters (`MAX_TURN_CHARS`), no NUL.
- `language`: `"en"`, `"pt"` or `null`, the language the app is shown in. It picks the language of
  code-written fixed lines (the stale-question apology, a "could not finish" line), as Telegram's
  `language_code` does (H1a: "the language from the transport"). It never changes identity, policy
  or what the model may do.

The server handles a line in this order; the first step that answers ends it.

| # | Step | Answer |
|---|---|---|
| 1 | the session's `POST` rate | 429 `rate_limited`, `session_rate` |
| 2 | the body's shape | 400 `invalid_input` |
| 2a | a **`lan`** session's line the router reads as a command outside the read-only set (checked on the parsed kind, before any read) | 403 `permission_denied`, `lan_read_only`; it wins over `secret_shaped` and over `repeated` |
| 3 | this `client_id` was seen: the same text hash | the first outcome with `"repeated": true` (below) |
| 3 | this `client_id` was seen: another text hash | 409 `ambiguous` |
| 4 | an **app** session's line is the bare `/approve` command, by the router's parsed kind | the command refusal of R4's named exception (below) |
| 5 | secret-shaped text, unless it is a **terminal** session's bare `/approve` command | 403 `permission_denied`, `secret_shaped`; nothing stored |
| 6 | a command: see **A command** | 200 (a `lan` session's command with an effect never gets here: row 2a) |
| 7 | a question: see **Anything else is a question** | 202, or 429 for a cap |
| 7a | a question from a `lan` session (N1) | 202; stored with origin `lan`; every write tool of its turn answers "unavailable here", whatever the taint; the owner-facts pass and the skill learner skip it |

**A command** (a line the owner router reads as a command: it starts with `/`) runs at once
through the same `OwnerRouter` and command handler as Telegram and the terminal. It is not a
conversation turn. R4 applies: the same reply and the same refusal category in all three
interfaces, proven by the parity test (H1c), except for the two named exceptions below.

```json
{"schema": 1, "kind": "command", "executed": true, "category": null, "reason": null, "repeated": false, "reply": "Done: Pay the electricity bill."}
```

- `200`. `executed: false` with a `category` is a refusal the router answered (no task with that
  ID, a wrong state, `stale_revision`): an answer, not an HTTP error. `reply` is the router's
  code-written reply, plain text, with minimal replies applied (S7).
- **A repeated command** (same `client_id`, same text hash) is not run again: `200` with
  `"repeated": true`, the first `executed` and `category`, and `"reply": null` (the idempotency
  record keeps no text). If the first run was refused, the replay is that refusal with
  `"repeated": true`; a refusal given fresh always has `"repeated": false`.
- **A `lan` session** (S1) runs only commands whose parsed kind is in the read-only set (the
  listings and views: `/tasks`, `/why`, `/plan`, `/memory`, `/status`, `/sources`, `/skills` and `/sites`
  without a subcommand, `/help`). `/stop` is not in it: a `lan` session cannot end a turn. Any other
  command answers `403 permission_denied`,
  `lan_read_only`. The set is a fixed list of router kinds, and an unlisted kind is refused.
- A reply that would carry a one-use code carries none. `/sites add` and `/sites remove` make a
  proposal that is listed in `GET /api/v1/confirmations` (kind `site`) and confirmed there with a
  code.
- Only the router's grammar runs here. The `john` verbs outside it (`onboard`, `pairing`, `doctor`,
  `skin`, `service`, `reissue` and the other setup and admin verbs) are not commands of this route
  and get the router's unknown-command reply, as in Telegram. Memory export is never run from the
  API.
- **Named exception to R4, 1: a pasted `/approve` line** (AD-38 H0 clarification 4).
  - In an **app** session, a line the router's grammar reads as the exact
    `/approve <action> <hash> <nonce>` command is refused before it runs:

    ```json
    {"schema": 1, "kind": "command", "executed": false, "category": "permission_denied", "reason": null, "repeated": false, "reply": "Approve it with the code on the approval card."}
    ```

    Nothing is approved, and the line is never echoed, logged or stored. Accepting it would put a
    nonce in a request body, sent as plain HTTP from a phone (AD-36 section 3, known limit).
  - A **terminal** session keeps accepting the bare command as the owner's own exact approval,
    decided once whichever interface spends it (R5.1). It is never echoed, logged or stored in the
    conversation. A line with an `/approve` line embedded in other text is refused by step 5 in
    both interfaces.
- **Named exception to R4, 2: changes that widen what John reaches or keeps, or erase, need a
  code** (S2, N3). In every API session, app and terminal, these commands are never run at once.
  The server holds the exact parsed command as a confirmation item with
  `"confirm_with": "code"`. The rule has two parts:
  - **By rule:** every command whose Telegram flow issues a confirmation-book code. Today:
    - `/sites add` and `/sites remove` make a `site` item;
    - `/sources disconnect <source>` makes a `source_disconnect` item.
  - **By name** (S2): the commands that widen or erase without a book code in Telegram. Each makes a
    `command` item:
    - `/forget chat confirm`, `/memory forget <id> confirm` and `/memory forget <id> messages
      confirm` (they erase; H1b D4, H1c);
    - `/skills enable <name>` and `/skills learning on`;
    - `/sites refresh`;
    - `/sources include-sender <sender>` (it widens what John reads again).
  - **Refused by step 5:** `/sites confirm <code>` and `/sources confirm <code>`, which carry a book
    code.
  - **Not held, and run at once in a `loopback` session:** commands whose Telegram flow runs at once
    without a book code and that only narrow, view or keep. These are the forget previews (`/memory
    forget <id>`, `... messages`), `/memory pin` and `/memory unpin`, `/sources exclude-sender`,
    `/sources test`, `/sources connect` (it only answers how to connect), `/mcp disable` and
    `/mcp off`. `/mcp add`, `enable`, `on`, `review`, `try` and `forget` keep the router's own
    answer: they happen only in the terminal (AD-29).

  The server answers:

  ```json
  {"schema": 1, "kind": "held", "confirmation_id": "cnf_9Rt...", "repeated": false, "reply": "Confirm it on the card with a code."}
  ```

  The owner confirms it in `POST /api/v1/confirmations/{id}` with an app confirmation code. A
  terminal session does the same: it prints the app code and reads it back, and it never shows a
  book code. A new command that issues a book code in Telegram joins this list by the rule, and its
  parity test must expect the hold.

**Anything else is a question.** The server checks the caps, then stores it as an owner turn in
the one owner-wide conversation (`ConversationLog.record_owner_message`), with the resource of the
session's interface: `APP_CHAT_ID = "john-app"` for an app session, `CLI_CHAT_ID = "john-cli"` for
a terminal session. Then it calls `wake_ask()`. The supervisor's one chat agent configuration
answers it under the model lock, with the same budget, taint and reply rules as a Telegram turn
(R1, R3). The reply is stored and read back by the app; it is never sent to Telegram (R2).

```json
{"schema": 1, "kind": "question", "turn_id": "turn_215", "state": "queued", "repeated": false, "poll_after_ms": 1000}
```

- `202`. `state` is the turn's state now: `queued` for a new question.
- **Questions queue; being second is never refused** (R3, AD-38 H0 clarification 5). John answers
  one turn at a time per owner, in the order the questions were stored, from all three interfaces,
  as Telegram's questions are answered today. A question sent while an earlier one is unanswered
  is stored all the same, and its state is `queued` until John answers it.
- A repeated question (same `client_id`, same text hash) returns the same `turn_id` with
  `"repeated": true` (`202`), whatever state the turn is in by then.
- A question from a `lan` session is allowed (S1). It is stored with origin `lan`, and its turn
  runs with every write tool answering "unavailable here", whatever its taint (N1).

| Status | Category, reason | When |
|---|---|---|
| 400 | `invalid_input` | the body is not as above; the text is empty, too long or has a NUL; the message was forgotten since |
| 403 | `permission_denied`, `secret_shaped` | the text holds a secret shape (step 5). Nothing was stored |
| 409 | `ambiguous` | this `client_id` was already used with other text |
| 429 | `rate_limited`, `hourly_cap` | the owner's hourly cap. Nothing was stored |
| 429 | `rate_limited`, `interface_cap` | the app and the terminal together already asked 10 questions this hour. Telegram can still ask |
| 429 | `rate_limited`, `queue_full` | 5 app and terminal questions are already queued |
| 429 | `rate_limited`, `session_rate` | this session sent more than 20 `POST` requests in a minute |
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

- The turn must be an owner turn (`role = 'owner'`, S9). The ID of a reply row, an unknown ID or
  another owner's turn is `404`.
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
  | `stopped` | the owner sent `/stop` (H3): the turn ended at its next model call, before any further step; what it had already done is in the reply's record lines | the fixed line ("Stopped, as you asked." or its Portuguese twin), `citations: []` | `null` |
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
- `activity`: the activity line while `queued` (below); `null` in every other state.
- `poll_after_ms`: how long the app waits before polling this turn again. 1,000 while queued in
  the first two minutes, 3,000 until ten minutes, 10,000 after; `null` in a final state.

#### The activity line (H2b)

`activity` while `state` is `queued`:

```json
{"stage": "tool", "tool": "calendar", "calls_used": 2, "calls_cap": 8, "seconds": 4.1, "since": "2026-11-25T09:14:05Z"}
```

- `stage` is one of `waiting` (stored; an earlier question or background work holds the model),
  `model` (a model call is running), `tool` (a tool is running), `writing` (the reply is being
  stored).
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

- Every owner turn (`role = 'owner'`) of the owner's conversation, from all three interfaces, each
  labelled with its `interface`; oldest first within the page.
- `limit` is 1 to 50 (default 20). Without `before`, the newest turns; with it, the turns older
  than that one. `more` says whether older turns exist. A bad `limit` or `before` is `400`.
- `/new` starts a new session but hides nothing here.

#### Added by H1a's brief (27 Nov 2026)

Eight notes from [H1a's brief](H1a-interface-routing.md), folded in by the integration owner's leave.
Each adds to or refines the rules above; where one says otherwise, the note wins. The app relies on
notes 1, 2 and 6; the others are the server's.

1. **`/me.features` (APP-5 gap G1).** `GET /api/v1/me` gains `"features": [...]`: the AD-38
   capabilities this server serves now, from the closed set `chat`, `commands`, `confirmations`,
   `approvals`, `activity`, always in that order. Code writes it from the route groups the server
   registered; it is not owner information. H1a lists `chat` when a question would be accepted:
   the chat routes are registered, the ask path is wired and a control connection resolves (note 6).
   Each later slice adds its entry when it registers its routes. When `features` is present it wins
   over the app's probes; an app that finds no `features` probes, as before.
2. **A line starting with `/` before H1c (APP-5 gap G6).** Until H1c serves commands, a line the
   owner router reads as a command (it starts with `/`, or its first visible character is a slash)
   is never stored as a question. It answers `200` with
   `{"kind": "command", "executed": false, "reason": null, "repeated": false, ...}`:
   - a line the router cannot parse (an unknown or malformed command, control characters):
     `"category": "invalid_input"`, and `reply` is the sentence Telegram gets for the same refusal;
   - a line the router parses as a command: `"category": "source_unavailable"`, `"reply": "Commands
     from the app come in a later update. Use Telegram or the terminal for now."`

   Step 5's secret-shape check runs before this. Only an app session's exact `/approve` line is
   answered earlier, by step 4, as the table orders. No turn is stored, the ask step is not woken
   and no model is called.
3. **A `lan` session's transport message ID** is `app:lan:<client_id>`. The `lan` origin a turn
   records (N1) is this ID, written by the server from the session. An app turn whose transport ID
   is not exactly `app:` followed by a 36-character lowercase UUID is treated as `lan` (fail
   closed). No response carries a transport message ID.
4. **A secret-shaped line leaves no replay record.** A line refused by step 4 or step 5 is not
   recorded, not even as a hash. A replay of it is refused again, fresh, with `"repeated": false`.
   For these lines only, S5 ("nothing is stored") wins over the rule that a replay gets the first
   outcome with `"repeated": true`. A cap refusal (429) is not recorded either: the caps are read
   again on a replay, which gets 429 with `"repeated": false` while the cap holds and 202 once there
   is room, so no cached refusal blocks a later retry.
5. **Secret shapes are masked on every read.** Before the server returns the `question` and
   `reply.text` of `GET /api/v1/chat/turns/{turn_id}` and `GET /api/v1/chat/turns`, it runs the
   same structural check as step 5 and replaces each match with the fixed `[hidden]`. A Telegram
   turn can hold an `/approve` line inside other text (the router stores such text as a question);
   the mask keeps "never in any response" true.
6. **No usable control connection, no question.** App and terminal turns are stored on the one
   local owner connection (H1a-2), which code creates at the first question, whether or not
   Telegram is paired or open. Only a local row that is not active (a hand-edited database) makes a
   question answer `503 source_unavailable`, nothing stored, with a fixed sentence naming the cause:
   - `no_telegram` ("Pair Telegram first: john onboard telegram.") is unreachable on the question
     path since H1a-2 and kept for a future client;
   - the local connection is not active: "The app and terminal connection is not active. Run john
     doctor on the computer." (`interface_paused`);
   - the instance is in recovery (`"reason": "recovery_hold"`): "John is in recovery. Finish it in
     the terminal first.";
   - the connection changed while the question was stored: "The Telegram connection just changed.
     Send it again.";
   - the ask path is not wired: "John cannot answer questions in this setup.";
   - the store is busy: "John could not store that. Try again."

   The three chat routes are always registered; `features` (note 1) is what tells the app whether
   asking works. A dedicated local owner connection is the follow-up H1a-2.
7. **A stored question's replay lasts as long as its turn, per control connection.** A turn's
   identity is derived from the control connection and the transport message ID, so a replay after
   a restart or after more than 24 hours still returns the same `turn_id` with `"repeated": true`.
   After a re-pair (a new Telegram bot, so a new control connection), a replay of a `client_id`
   first used before it is found only while the in-memory record holds it (note 8); otherwise it is
   stored as a new question. The old turn stays readable.
8. **The in-memory replay record is keyed by the transport message ID** (`app:<client_id>`,
   `app:lan:<client_id>` or `terminal:<client_id>`). That ID embeds the interface (N8) and, for the
   app, the origin. It holds stored questions and command replies (a replayed command reply has
   `"reply": null`) for 24 hours, at most 10,000 entries, and never a refusal of note 4.

### The app confirmation code (H1b; R5.1, S2, S11)

One mechanism makes an approval, and every change that widens what John reaches or keeps or that
erases, a deliberate typed act: the owner asks for a code on the card, reads it there and types it
back. It serves `POST /api/v1/approvals/{action_id}/code` and
`POST /api/v1/confirmations/{id}/code`.

```json
{"schema": 1, "subject": "act_...", "code": "K7Q-4MZ", "expires_at": "2026-11-25T09:16:02Z"}
```

- **The code.** 6 characters drawn with `secrets.choice` from `ABCDEFGHJKMNPQRSTUVWXYZ23456789`
  (no 0, O, 1, I or L), shown as `XXX-XXX`. Typed back, case, spaces and hyphens are ignored.
- **Its binding.** The subject (an action ID or a confirmation ID), the payload hash or digest the
  app sent (which must be the subject's own), and **this session**. The session binding is
  `pa.appserver`'s: the app and the terminal both act as `cli`, so the channel alone cannot tell
  them apart.
- **Its life.** Two minutes, or until the subject's own window ends if that is sooner. Used once.
- **How many.** At most one live code per subject and session: a new one replaces the old, which
  stops working. At most 5 live codes per session (`429 rate_limited`, `too_many_codes`) and at
  most 10 issued per session in 10 minutes (`429 rate_limited`, `code_rate`).
- **Its storage.** Only its SHA-256, in the server's memory, compared in constant time. The hash is
  never serialised: never logged, written to disk, put in a response or shown in a `repr`.
- **When it ends.** It is purged on a decision about its subject in any interface, a deny or a No,
  its expiry, sign-out, the third wrong try, an erasure of the source or chat its subject came from
  (S12), and a restart.
- **Concurrency (S4).** One lock guards the store: the wrong-try counter and the spend. The spend
  removes the code atomically before the change is made, so two requests with the right code give
  one change. A second request from the same session for the same subject, while the first is
  being made, waits for it (at most 5 seconds) and gets its result with `"repeated": true`.
- **Never for a `lan` session** (S1): `403 permission_denied`, `lan_read_only`.
- **It is never** the nonce, a part of it or a button token, and nothing about it helps anyone build
  the `/approve` line.
- **What it is for.** It is a deliberate-act check, not a second factor. It makes the change a typed
  act per card, bound to that card and that session, for two minutes. A script holding the session
  token could read it like the page does; keeping scripts out of the page is the session token's
  job (the CSP, text-only rendering, the origin rule).

### Confirmations (H1b; R5.2, R5.3, S2, S12)

#### `GET /api/v1/confirmations`

Every change waiting for the owner's Yes or No, whichever interface asked.

```json
{"schema": 1, "items": [
  {"id": "cnf_7Qx...", "kind": "edit", "confirm_with": "tap", "asked_in": "telegram", "turn_id": "turn_212",
   "task_id": "obl_...", "preview": [{"t": "fixed", "origin": null, "text": "Move the reminder of #3f2a9c to Fri 27 Nov 09:00", "altered": false}],
   "digest": "sha256:...", "expires_at": "2026-11-25T09:24:00Z"},
  {"id": "cnf_2Lm...", "kind": "site", "confirm_with": "code", "asked_in": "terminal", "turn_id": null,
   "task_id": null, "preview": [{"t": "fixed", "origin": null, "text": "Add to trusted sites: ", "altered": false},
                                {"t": "quoted", "origin": "owner", "text": "docs.example.org", "altered": false}],
   "digest": "sha256:...", "expires_at": "2026-11-25T09:30:00Z"}
]}
```

- `kind`, the complete list (S12), with how each is confirmed in an API session:

  | `kind` | What is held | `confirm_with` |
  |---|---|---|
  | `edit` | a task or note change asked for in a chat turn that read other people's text (D4.20) | `tap` |
  | `calendar` | a calendar write from a chat turn that read other people's text, or the delete of an event with guests (a `confirm_token` action, AD-30) | `tap` |
  | `site` | a trusted-site change (D5.7): wider egress | `code` |
  | `command` | a command held by R4's named exception 2, by name (`/forget chat confirm`, `/skills enable`, `/skills learning on`, `/sites refresh`, `/sources include-sender`) | `code` |
  | `skill_write` | a chat skill write held for the owner (AD-30 section 14). AD-33 superseded it, so none is listed while chat skill writes stay off | `code` |
  | `workflow_on` | switching on a tested workflow (AD-33 part 2): wider egress. Made by the background offer step when a workflow's checks pass (the Telegram "Switch on" notice); no command makes one | `code` |
  | `source_disconnect` | disconnecting a source and what it erases (D11.7b). Made by `/sources disconnect <source>` | `code` |
  | `skill_undo` | removing a skill John learned (AD-33 Undo); it narrows what John keeps. Made by the background skill learner's notice | `tap` |

- `confirm_with` is set by the server from `kind`; the app follows it. A terminal session uses the
  same rule through the API: it prints the app code and reads it back, as its approve-by-ID does,
  and it never shows a book code.
- `id` is an opaque server handle. It is never the code the Telegram buttons carry or that
  `/sites confirm` takes, and the app never parses it.
- `asked_in` is the interface where the change was asked (`OwnerInterface`); `turn_id` the chat
  turn that held it, or `null` (a command or a background step); `task_id` the task it changes, or
  `null`.
- `preview` is a list of typed parts ([Previews](#previews-typed-parts-s6)), always present.
- `digest` names the exact held change (for `calendar`, the action's payload hash). The app sends
  it back, so what runs is what the owner saw.
- An item can go at any time: answered in another interface, expired, purged by an erasure, or
  forgotten by a restart (surviving one is optional). The list is the truth. The app reads it
  again after every answer, and when a turn named in `turn_id` reaches a final state.

#### `POST /api/v1/confirmations/{id}/code`

```json
{"digest": "sha256:..."}
```

Answers the [app confirmation code](#the-app-confirmation-code-h1b-r51-s2-s11), with `subject`
the confirmation ID. Refusals: as rows 1 to 3 and 5 to 7 of the table below, plus
`409 permission_denied`, `tap_item` for an item confirmed with a tap, and the two `429`s of the
code. A code request for an item that is already answered, by this session or any other, is
`409 permission_denied`, `already_decided`; a code request never answers `repeated` (N5).

#### `POST /api/v1/confirmations/{id}`

```json
{"answer": "yes", "digest": "sha256:...", "code": "K7Q4MZ"}
```

- `answer` is `"yes"` or `"no"`. `code` is required for a `yes` to an item with
  `"confirm_with": "code"`, and refused (`400`) in every other case. A No needs no code: it changes
  nothing.

```json
{"schema": 1, "id": "cnf_7Qx...", "outcome": "done", "repeated": false, "reply": "Reminder moved to Fri 27 Nov 09:00."}
```

- `outcome`: `done` (the held change was applied), `approved` (the calendar write was approved and
  goes out through the action path; its result shows in the reply record or the task's `actions`),
  `declined` (nothing changed).
- `reply` is the code-written result line, plain text.
- **Bound to the owner and the change, once (R5.3).** A change held in one interface can be
  confirmed in any other. The first answer wins and ends the others.
- **A site change, like every `code` kind, needs the typed code** (S2). It widens what John reaches,
  so the app confirms it with the same session-bound, once-only code as an approval card; that is
  the app's form of Telegram's type-the-code-back (D5.7). The book's own code never leaves the
  server. The tap stays for `edit`, `calendar` and `skill_undo`.
- **A calendar `yes`** mints the app's own confirmation token for the action and spends it in one
  writer transaction (R5.2). Nothing is superseded before that decision; Telegram's buttons keep
  working until it is recorded. The token never leaves the server. The proof the server hands
  the approval service for that `yes` is a *tap proof* (`ProofVia.TAP`: an authenticated loopback
  session answered a tap kind), not a spent code; only a `code` kind and the exact approval need
  a spent app code (`ProofVia.CODE`), and a tap proof never decides either.
- **Mode separation (S3).** This route answers `404` for the ID of an `exact` action (a background
  proposal is approved only through `POST /api/v1/approvals/{action_id}`).

The checks run in this order. The first that fails answers, and nothing after it runs.

| # | Check | Refusal |
|---|---|---|
| 1 | the body and the `id` have the right shape | 400 `invalid_input` / 404 |
| 2 | the session's origin is `loopback` | 403 `permission_denied`, `lan_read_only` |
| 3 | the item exists, is this owner's and is not an `exact` action | 404 `invalid_input` |
| 4 | this session already answered it **with the same `answer`** | `200` with `"repeated": true` and the first outcome. A different `answer` is `409 permission_denied`, `already_decided` (N5) |
| 5 | it was not answered in another session or interface | 409 `permission_denied`, `already_decided` |
| 6 | it has not expired | 410 `approval_expired` (ten minutes for a book item; the token's life for a calendar write) |
| 7 | `digest` is the held change's (not replaced by a newer proposal) | 409 `stale_revision` |
| 8 | for a `yes` to a `code` kind: the code checks of the approval table, rows 7, 8 and 10 | 400 `invalid_input` / 410 `approval_expired` |
| 9 | the item is removed from the book atomically, under the book's lock (S4); a second request finds it gone and is answered by row 4 or 5 | — |
| 10 | the change is applied after the removal; a task or note that changed since it was held is not touched | 409 `stale_revision` |
| — | John is starting or stopping, or the store is busy | 503 `source_unavailable` |

### Exact approval of a background proposal (H1b, R5.1)

A proposal John made in the background (a calendar move it prepared, for example) is an `exact`
action. It is approved only by the exact one-use approval of its action ID, payload hash and
nonce, decided once whichever interface spends it (R5.1). The app never sees the nonce and never
reissues one. It uses an [app confirmation code](#the-app-confirmation-code-h1b-r51-s2-s11); only
after the code checks does the server make the exact approval. There is no one-tap approve.

**How the server makes the exact approval** (AD-38 H0 clarification 1, S3, S11). Both paths run at
the last check of the table below, in one writer transaction:

- **the stored line,** only while the approval request notice is unsent and `_verified_line`
  confirms that the stored line's payload hash and nonce digest are the action's: the server
  submits that `/approve` line through the router;
- **otherwise, a token minted at spend time** (the request was sent, or `john reissue` replaced the
  nonce): a new `ApprovalService` method mints a one-use `cli`-channel token in the AD-30 12.2
  button form, bound to the action ID, the payload hash, the owner and the channel, and spends it
  in the same transaction. There is no standing token: asking for a code supersedes nothing, and
  Telegram's Confirm and Cancel buttons and its typed line keep working until one decision is
  recorded.

**Audit (N4).** Whichever path is taken, the decision row's `provider_message_id` starts with the
session's interface: `app:` or `terminal:`. It is followed by the path, `button:<token digest
prefix>` for the minted token or `line:<request id>` for the stored line; never `button:<digest>`
alone. A calendar confirmation from the app or the terminal is recorded the same way
(`app:confirm:…`, `terminal:confirm:…`).

The method is H1b's change to `actions/approvals.py`, owned by the orchestrator. It takes a proof
object that only the app-code verifier can build (S3). A policy test pins its one caller (the
`POST /api/v1/approvals/{action_id}` handler) and that no agent, tool or MCP module can import it.
The one-use and payload-hash rules are unchanged: this is the approval AGENTS.md describes as
"typed or given by the one-use button token".

#### `GET /api/v1/approvals/{action_id}`

The approval card of one action awaiting the owner's exact approval (an item of
`GET /api/v1/inbox`).

```json
{"schema": 1, "action_id": "act_...", "label": "Move a calendar event", "task_id": "obl_...",
 "preview": [{"t": "fixed", "origin": null, "text": "Move ", "altered": false},
             {"t": "quoted", "origin": "third_party", "text": "Team sync", "altered": false},
             {"t": "fixed", "origin": null, "text": " from Tue 24 Nov 14:00 to 15:00", "altered": false}],
 "payload_hash": "sha256:...", "expires_at": "2026-11-25T09:24:00Z"}
```

- `label` is the capability's code label. `expires_at` is the action's own approval window.
- `preview` is a list of typed parts ([Previews](#previews-typed-parts-s6)). Unlike the inbox's,
  it is always present, minimal replies or not: the owner never approves unseen.
- The card also answers `404` for an action whose approval window has passed (it can no longer be
  approved; the code routes answer `410` for it).
- `404` for an unknown action, another owner's, or one not awaiting an exact approval. Mode
  separation (S3): a `confirm_token` calendar write is `404` here and lives in
  `GET /api/v1/confirmations`.
- A `lan` session may read the card; it cannot act on it.

#### `POST /api/v1/approvals/{action_id}/code`

```json
{"payload_hash": "sha256:..."}
```

Answers the [app confirmation code](#the-app-confirmation-code-h1b-r51-s2-s11), with `subject`
the action ID. Asking for a code supersedes nothing (S3).

| Status | Category, reason | When |
|---|---|---|
| 400 | `invalid_input` | the body is not as above |
| 403 | `permission_denied`, `lan_read_only` | a `lan` session ("Approve on the computer.") |
| 404 | `invalid_input` | as for the card (a `confirm_token` action included) |
| 409 | `permission_denied`, `hash_mismatch` | `payload_hash` is not the action's |
| 409 | `permission_denied`, `already_decided` | a decision was already recorded, in any interface |
| 410 | `approval_expired` | the action's own window has passed |
| 429 | `rate_limited`, `too_many_codes` or `code_rate` | the code's per-session limits |

#### `POST /api/v1/approvals/{action_id}`

```json
{"payload_hash": "sha256:...", "code": "K7Q4MZ"}
```

```json
{"schema": 1, "action_id": "act_...", "state": "ready", "repeated": false, "reply": "Approved. John AI will move 'Team sync' and tell you when the calendar shows it."}
```

- The body has exactly these two fields; a nonce is never accepted here.
- `state: "ready"` means approved. The dispatch and its receipt follow in the supervisor; the
  outcome shows in the task's `actions` (`GET /api/v1/tasks/{id}`).

The checks run in this order. The first that fails answers, and nothing after it runs. Each
refusal has a fixed sentence; a missing code and a wrong code share one, so no answer says whether
another session holds a code.

| # | Check | Answer | The code afterwards |
|---|---|---|---|
| 1 | the body and the `action_id` have the right shape | 400 `invalid_input` / 404 | untouched |
| 2 | the session's origin is `loopback` (S1) | 403 `permission_denied`, `lan_read_only` ("Approve on the computer.") | untouched |
| 3 | the action exists, is this owner's and is an `exact` action; a `confirm_token` action is `404` (mode separation, S3) | 404 `invalid_input` | untouched |
| 4 | **an identical retry**: this session's own approval of this action already went through (S4) | `200` with `"repeated": true` and the first result; the code is not checked again, its hash is gone | gone |
| 5 | it still awaits approval: no decision recorded, not cancelled. **A replayed code** from another session finds the decision | 409 `permission_denied`, `already_decided` | purged |
| 6 | the action's own window is open | 410 `approval_expired` | purged |
| 7 | this session holds a live code for this action. **A code issued to another session** is not this session's: it is refused as a wrong code, and the other session's code stays usable | 400 `invalid_input` | the other session's: untouched |
| 8 | the code's two minutes have not passed. **An expired code** (ask for a new one; the action's own window is untouched) | 410 `approval_expired` | purged |
| 9 | `payload_hash` equals the hash the code was issued for and the action's. **A wrong hash** (open the card again and ask for a new code) | 409 `permission_denied`, `hash_mismatch` | purged |
| 10 | the typed code matches, compared in constant time, under the store's lock. **A wrong code** | 400 `invalid_input` | counts; the third wrong try purges it |
| 11 | the code is spent atomically under the lock (S4); a concurrent identical request waits and is answered by row 4 | — | spent |
| 12 | the exact approval, by the stored verified line or a token minted and spent in one writer transaction | 409 `stale_revision` (the task moved on and the action was cancelled); 410 `approval_expired`; 409 `permission_denied`, `superseded_or_decided` (a decision landed after row 5, or `john reissue` replaced the nonce of the stored line); 409 `permission_denied`, `recovery_hold` | spent |

#### `POST /api/v1/approvals/{action_id}/deny`

```json
{"payload_hash": "sha256:..."}
```

```json
{"schema": 1, "action_id": "act_...", "state": "denied", "repeated": false, "reply": "Not approved. John AI will not propose this again."}
```

The owner's standing No, exactly as `/deny <action>` through the router (H-11: the same change is
not proposed again). No code: a denial sends nothing. It purges every app code of the action.
Refusals as rows 1 to 6 of the approval table (a `lan` session included); an identical retry by the
same session is answered `200` with `"repeated": true`.

#### `reissue` is never reachable from the API

No route calls `ApprovalService.reissue` or `LocalOwnerChannel.reissue`, for an app session or a
terminal session, and `reissue` is not in the router grammar the chat route runs. A new approve
line stays a terminal verb (`john reissue`), run in the terminal's own process on the owner's
screen. The proof is behavioural (S3): a spy on `ApprovalService.reissue` is installed for the
whole route test suite, and the suite fails if any request reaches it.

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
  into the session at redeem time. A field such as `interface`, `slot` or `origin` in the body is
  ignored like any other extra field. The answer gains the labels:

  ```json
  {"schema": 1, "token": "<session token>", "interface": "terminal", "origin": "loopback"}
  ```
- `GET /api/v1/me` gains `"interface"` (`app` or `terminal`) and `"origin"` (`loopback` or `lan`):
  the calling session's.
- A phone's device token (APP-4) opens an `app` session with origin `lan`.
- **Terminal session limits (S10).** A terminal session ends after 12 hours idle and 24 hours in
  all (an app session keeps the APP-1 limits). Its token lives only in the terminal process's
  memory, is never written to disk, and is signed out (`DELETE /api/v1/session`) when the terminal
  exits.

#### What a terminal session does

- Its questions are stored with `CLI_CHAT_ID`, so their interface is `terminal`: the reply is read
  in the terminal, and the stale apology goes only there (R2).
- While `john run` runs, H2a sends questions, held items and approve and deny by ID through the
  API; the other `/` commands stay in the terminal's own process until H1c (R4, AD-38 H0
  clarification 7). The bare pasted `/approve` command is accepted by the route; an `/approve`
  line embedded in other text is refused before it is stored (S5). Every `code` confirmation kind
  is confirmed with the app code, which the terminal prints and reads back. The terminal never
  shows a confirmation-book code. A terminal turn that read third-party text holds its changes
  for the terminal (`asked_in: terminal`); a non-interactive terminal leaves them held.
- The terminal sends the question as UTF-8 without `\u` escapes and checks the size first: four-byte
  characters can pass 16 KiB (`413 invalid_input`).
- The terminal-only verbs: `reissue`, the pasted three-value `/approve` line and every other `/`
  command stay in the terminal's own process and never reach the API. While `john run` listens,
  interactive `/approve <id-prefix>` and `/deny <id-prefix>` use the approval routes instead: the
  terminal shows the card (label and preview), prints the app code and reads it back; it never
  sees a nonce.
- **When the API is unavailable**, the terminal says so in one typed sentence
  (`source_unavailable`), never a traceback and never a second model:
  - no `listening.json`, or a process ID in it that is not running;
  - a refused connection;
  - `421` (another program holds the port) or `503` (John is starting or stopping);
  - an answer that is not this API's JSON.

  The terminal reads the port from `listening.json`, talks only to `127.0.0.1` on it, and builds
  its HTTP client with `follow_redirects=False` and `trust_env=False`.

### Server notes for H1a to H2b (the orchestrator's; the app does not rely on them)

- **H1a.**
  - Turn reads require `role = 'owner'`, join `source_events` on the turn's `event_id` for its
    resource and call `interface_of`.
  - `_fresh_questions`, `_answer_expired` and `unanswered` select by interface instead of excluding
    `CLI_CHAT_ID`. `_answer` skips every Telegram send for a `terminal` or `app` turn: the reply,
    the private line, confirmations, held edits and typing. App and terminal questions join the one
    owner-first queue, oldest first, like Telegram's.
  - The secret-shape check, the caps (owner, app and terminal together, queue), the per-session
    rate and the idempotency record, keyed by (interface, `client_id`), run before
    `record_owner_message`. The transport message ID is `app:<client_id>` or
    `terminal:<client_id>`.
  - **The `lan` rule (N1).** The session's origin is recorded with the turn. The tool layer reads
    it: in a `lan` turn every write tool and write action answers the fixed "unavailable here"
    result before it runs, whatever the taint, and read tools are unchanged. The owner-facts pass
    and the skill learner skip `lan` turns, and no note or skill is ever derived from their text.
    Tests, each with a clean turn and with a tainted one:
    - a `lan` turn whose model calls a calendar create, move or delete changes nothing and gets
      "unavailable here", where the same clean `loopback` turn would write directly;
    - the same for a task, step, note or memory change, a site, a skill and an action proposal;
    - nothing is held for the turn (`GET /api/v1/confirmations` stays empty);
    - the owner-facts pass never reads a `lan` turn, and the skill learner never counts one among
      its source turns;
    - a read tool in a `lan` turn still answers.
  - The guard counts received body bytes (chunked bodies included) and stops a body read after 10
    seconds.
- **H1b, approvals.** The new `ApprovalService` method (mint and spend in one writer transaction,
  taking the verifier's proof object and writing the `app:` or `terminal:` audit prefix), its
  one-caller and no-import policy tests, the
  mode-separation tests of both routes, the `reissue` spy over the whole route suite, the stored
  line only after `_verified_line`, and the app-code store in `pa.appserver` beside `Sessions`,
  with its lock, limits and purges.
- **H1b, confirmations.** `ConfirmationBook` entries bind to (owner, change digest) instead of
  (owner, channel, chat). `redeem` takes a lock and finds and removes the entry atomically; the
  change is applied after the removal. The book and the code store are purged when the source or
  chat a held item came from is erased. Concurrency tests cover two answers at once, two codes at
  once and an identical retry. The preview test checks every capability's provider fields against
  the preview parts.
- **H1b, S0 notes (29 Nov 2026; they amend the routes above where they differ).**
  1. A `calendar` item's `id` is its action ID (D2).
  2. A held change kept in memory is unknown after a restart: `404`, not `409 already_decided`. The
     `409` of N6 holds for calendar items and approvals, which are stored.
  3. A repeated answer (`"repeated": true`) carries `"reply": null` (D7).
  4. `asked_in` of a background item (`workflow_on`, `skill_undo`) is `telegram`, where its notice
     went.
  5. Deny checks `payload_hash`: a wrong one is `409 permission_denied`, `hash_mismatch` (D10).
  6. A newer proposal of the same change keeps the item's `id`; an answer with the old `digest` is
     `409 stale_revision` (row 7; D11).
  7. `command` items, the two forget confirms and `/memory forget <id> confirm` come with H1c (D3,
     D4); H1c's brief amends the lines that mention them. Until then the list never holds a
     `command` item.
  8. The exact approval is always the token minted and spent at row 12. The stored-line path of
     "How the server makes the exact approval" and the `line:` audit are removed (D6).
  9. An approved write or approval goes out on the supervisor's next outbox pass. The approval
     reply is "Approved; it goes out on the next pass." (it replaces the example's "will move ...
     and tell you when the calendar shows it"). An action whose window passes first ends `expired`,
     never sent.
  10. A same-session request that waits more than 5 s for an identical one answers
      `409 permission_denied`, `already_decided`. Nine wrong codes in 10 minutes in one session give
      `429 code_rate` until the window passes. A code whose decision failed on an infrastructure
      error (`503`) stays usable.
  11. Five wrong typed codes in Telegram (`/sites confirm`, `/sources confirm`) void the owner's
      pending items of that book, app-held ones included (fail closed).
- **H1c.** The pasted-`/approve` refusal and R4's named exception 2 are decided on the router's
  parsed command kind, never by matching text. Exception 2's rule part is checked by a test that
  finds every command handler that issues a confirmation-book code and fails if its kind is not
  held in an API session. The `lan` read-only set is a fixed list of router
  kinds; an unlisted kind is refused. Minimal replies apply to command replies. A repeated command
  is answered from the idempotency record without running again.
- **H2a.** A second `LoginCodes` on `login-terminal.json`. `Sessions.open` records the interface
  and the origin with the token's hash, and `Sessions.valid` returns them. Terminal sessions end
  after 12 hours idle and 24 hours in all.
- **H2b.** The activity fields come from the running turn's `ChatBudget` and tool-call records, in
  memory; nothing is stored for them. A `queued` turn that is not the one being answered reads
  `stage: "waiting"` with every other field `null`.
- **H3.** `/stop` is a router command (`/stop`, no argument) on all three interfaces. It sets a flag
  on the turn being answered; the flag is read at the top of the next model call, so a tool or
  write already running always finishes first and a stop costs no model call. It acts on that one
  turn, not on queued ones. The flag is in memory: a restart between `/stop` and the stored reply
  forgets it and the question is asked again. With no turn running it answers "Nothing is
  running."
- **APP-4.** The home-network listener opens device-token sessions with origin `lan`; it never
  opens a `loopback` one.

## Setup (APP-7b, AD-40): desktop only

The routes under `/api/v1/setup/` are pinned in
[`APP-7-setup-contract.md`](APP-7-setup-contract.md), with these additions:

- **Who.** A loopback `app` session only. The network listener answers every setup path with
  `403 desktop_only` before any route runs, decided on the socket the request arrived on
  (`scope["server"]`), never a header, so a signed phone write is refused too. A `terminal` or
  `lan` session on loopback gets `403 desktop_only`; no session gets `401 signin`.
- **`POST /api/v1/setup/onboarding/{section}`** runs `doctor`, `model` or `skills` as a job;
  another known section answers `409 use_setup_route` (each `GET onboarding` row carries `run` and
  `route`, the setup route that does its work).
- **`GET /api/v1/setup/settings`** also answers `active_provider` (what runs now; `/me` shows it),
  `restart_needed` (`provider` is the saved one and differs), `model` (the active model's name)
  and `claude_key_stored` (a boolean, never the key).
- **`POST /api/v1/setup/settings`** answers `{saved: true}`, or `{saved: true, restart_needed:
  true}` when the saved provider differs from the running one. Switching to
  `anthropic` needs a stored Claude key (`409`, reason `setup_failed`, "Add your Claude key
  first.") and is confirmed with the hosted-model disclosure on the card. The provider is saved to
  `.env` and takes effect at the next start: no live swap, no fallback (AD-34).
- **`POST /api/v1/setup/restart`** (confirmed): `john run` stops gracefully and starts again from
  the saved settings in the same process; app sessions are kept.
- **Jobs** are visible only to the session that started it (another gets `404 job_not_found`); one
  job of a kind runs at a time (`409 job_running`). A confirmed update answers only
  `{schema, confirmation_id}`; its job starts once confirmed and the app reads `GET update` again.
- **New error kinds:** `desktop_only` (403), `job_not_found` (404), `setup_failed` (409; a port's
  typed refusal, fixed text), `claude_key_first` (409, reason `setup_failed`), `use_setup_route`
  (409), `job_running` (409), `pairing_replace` (409: replacing the paired Telegram owner stays in
  the terminal).
- **Secrets** (`POST secrets/{name}`) answer only `{stored: true}`; the value is never logged,
  echoed, put in a job, an activity line or an error.

## Actions (APP-3) and devices (APP-4)

Chat and approvals are in the [AD-38 additions](#ad-38-additions-chat-confirmations-approvals-the-terminal-session)
above. Until APP-3 adds its own routes, a task or memory action (accept, dismiss, done, snooze,
pin, forget, pause) is the router command sent through `POST /api/v1/chat/messages` (for example
`/done <task id>`), with the router's reply and refusal category (AD-36 section 4: every owner
action goes through the same command router). Dedicated action routes (APP-3) and devices (APP-4)
are defined in their own briefs and added to this file by an orchestrator commit before those
slices start.
