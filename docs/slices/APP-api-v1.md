# John AI app API, version 1 (frozen for APP-1 and APP-2)

The contract between the app server (`src/pa/appserver/`, APP-1) and the app (`app/`, APP-2).
Decision: [AD-36](../decisions/AD-36-john-ai-app.md). A change to this file is an orchestrator
commit, never part of a slice.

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
- **Times.** Instants are UTC RFC 3339 with a `Z`, written by the project's `_utc_text`. The app
  shows them in `Europe/Brussels` (the zone is in `/me`). Date-only values are `YYYY-MM-DD`.
- **Untrusted text.** Text that may come from other people is passed as plain strings, already
  through the project's `clean_line` / `safe_text`. This covers titles, previews, quotes, sender
  handles and note text.
  - The app renders such text only as text, never as HTML.
  - When the owner's minimal-replies setting is on, these fields are `null`, as on every other
    screen.
- **Never in any response:** an approval nonce or its suffix, an `Approve:` or `/approve` line, a
  button token, a keyring value, a device token, or a full prompt or message body beyond the quotes
  named here. The one exception is the session token, which appears only in the body of a
  successful `POST /api/v1/session`.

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

## Actions (APP-3) and devices (APP-4)

These are defined in their own briefs and added to this file by an orchestrator commit before
those slices start. Version 1 of the app shows actions as links to "do this in Telegram or the
terminal" until APP-3 lands.
