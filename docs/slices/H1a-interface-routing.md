# Slice H1a — interface routing and the chat routes (AD-38)

## Brief

| Field | Value |
|---|---|
| Package / tasks | AD-38 section 3, row H1a ([AD-38](../decisions/AD-38-one-harness-three-interfaces.md): seam table of section 1, rules R1 to R3, R6 and R7, the H0 clarifications, the security review S1 to S12 and its re-check N1 to N8). The frozen contract: [APP-api-v1.md](APP-api-v1.md), "AD-38 additions" (`POST /api/v1/chat/messages`, `GET /api/v1/chat/turns/{turn_id}`, `GET /api/v1/chat/turns`, the guard's S9 changes, "Server notes for H1a"), with "Added by H1a's brief (27 Nov 2026)". APP-5 review gaps G1 (`/me.features`) and G6 (a `/` line before H1c), [APP-5](APP-5-studio-on-the-harness.md) section 1.5. Also AD-30 sections 5.2, 11.1 and 12.2 (direct calendar writes, taint, button tokens) and AD-36 section 3 (the app acts as `cli`) |
| Human owner / reviewer | Rodrigo (integration owner; AD-38 section 3 gives the harness side and the `pa.appserver` routes to the orchestrator). Three-layer review (blind, edge, acceptance) plus a **security review** (required by AD-38 section 3: owner identity, the effects path, the `lan` rule, secrets in requests and responses), once, on the whole branch after part E |
| Base commit | `0d50721` (`integration/teacher-improvements`: TV2-a merged at `d8948a3`, this brief, and the H4a and H5a briefs). The code there equals `d8948a3`'s, and every line number below is from it |
| Branch | `slice/h1a-interface-routing`, cut from `0d50721` or a later tip |
| Mode | fixture only. Starlette `TestClient` or httpx ASGI transport, `FakeChannel` / `FakeOwnerChannel`, `VirtualClock`, offline `FunctionModel` / `TestModel`; no live account, no model, no GPU. The local-model reruns at merge are the integration owner's (Check commands) |

**Readiness review (27 Nov 2026): "ready with changes".** Folded in below: the integration owner's
decisions R3, R4 and R14 and the five-part slicing; the reviewer's corrections R1, R2, R5 to R13
and R15, the fail-closed note, the dependencies of `mask_secrets` and the chat route, the orphan
turns (2c) and case handling; the 13 missing acceptance items; and the later-slice overlaps.

**Decisions.** Rodrigo decided D1, D2 and D4 to D7 on 27 Nov 2026, each as the brief recommended,
and R3, R4 and R14 with the readiness review (**Decisions** below). D3 follows from the contract.
Nothing is left open for the slice.

**Start condition (met, 27 Nov 2026).**

1. **TV2-a is merged** at `d8948a3` (its review fixes `6b3f019` included). The citations below were
   re-checked there. H1a and TV2-a share three source files, and TV2-a's parts are final:
   - `src/pa/agents/chat_tools.py`: every TV2-a held path reaches `hold_for_owner`
     (`:502-514`). That covers task changes through `hold_for_owner(deps, _held_task(...))`
     (`:1424`), `_held_task` returning `_held_step` for `step_done` (`:1342-1343`, `_held_step` at
     `:1303`), note changes (`:1806`) and task creation (`:1015`). Only `hold_for_owner` appends to
     `state.edits`, and the only `ConfirmationRequest` is at `:702`. So the `confirm` checks of part
     C cover every TV2-a path.
   - `src/pa/channel/inbound.py`: TV2-a edited only `HELP_TEXT` (`:185`).
   - `src/pa/channel/owner_text.py`: TV2-a added labels.

   TV2-a's results H1a builds on, all measured on `d8948a3`: the tool-schema total is **2,000 of
   2,000** (1,967 before TV2-a); the router's new commands are `ObligationDecisionKind` values
   (`owner_router.py:83-95`, grammar `:105-146`): `/due`, `/rename`, `/remind`, `/wait` (with or
   without `until`), `/resume #<id>`, `/step`, `/plan`.
2. **The orchestrator's commits are on the branch:** the decisions are recorded here, and the
   contract notes are folded into `APP-api-v1.md` ("Added by H1a's brief (27 Nov 2026)", under
   Chat). Notes 4, 6, 7 and 8 there were brought in line with R2, R11 and R15 by this revision.
3. **Checked against other work.** MEM-1, TV2-a, TV2-b, DR1a-2, DR1b, DR1c, DR1d and the APP-2
   screens are merged. APP-5 edits only `app/` (Andrei's). Briefed but not yet run, each sharing
   files with H1a; the second slice to merge resolves the hunk:
   - **H4a:** `LABELS` keys in `channel/owner_text.py` (H1a adds a `REASON` key); its D7 trail route
     (the orchestrator's, after H4a) touches `appserver/api.py`'s route table.
   - **H5a:** `ConversationLog.forget_all`, `owner_chat_event_ids` and `sweep_owner_turns` in
     `memory/conversation.py` (H1a changes `Turn`, the readers and new methods).
   - **Later AD-38 slices that build on H1a's files** (sequential, after H1a):
     - **H5b** edits `agents/chat_tools.py` (note forgetting) beside H1a's `guarded` and
       `hold_for_owner`.
     - **H3** (`/stop`) edits `ChatAgent.run`, which H1a gives a `limits` parameter, and
       `ops/runtime.py`'s ask section.
     - **H2b** (activity) edits `ops/runtime.py`'s ask section and `appserver/chat.py`'s turn JSON
       (`activity`).
     - **H2a** edits `appserver/auth.py` (the terminal slot on H1a's `Sessions`) and the `/me`
       wrapper in `appserver/api.py` (`interface`, `origin` beside H1a's `features`).

**Traceability.** The `H1a` entry exists in `docs/delivery/traceability.toml` (status
`not_started`, decision AD-38), and the follow-up `H1a-2` entry (`not_started`) was added with the
decisions. The slice edits only the `H1a` entry.

**Why (verified on `d8948a3`).** The seams of AD-38 section 1, traced in today's code.

1. **Which questions the supervisor answers.**
   - `_fresh_questions` (`src/pa/ops/runtime.py:2201-2206`) calls
     `ConversationLog.unanswered(..., exclude_chats=(CLI_CHAT_ID,))`; `_answer_expired`
     (`:2420-2457`) calls `expired_unanswered(..., exclude_chats=(CLI_CHAT_ID,))` (`:2433`).
   - `unanswered` and `expired_unanswered` (`src/pa/memory/conversation.py:736-769`, `:771-804`)
     can only exclude resources. An app turn (`APP_CHAT_ID`) would be answered as a Telegram turn; a
     terminal turn routed to the supervisor would never be selected.
   - `Turn` (`conversation.py:125-140`) has no resource or connection field (H0 clarification 2).
2. **Where a reply goes.** `_answer` (`runtime.py:2459-2538`) starts Telegram typing
   (`:2463`, `:2471-2473`), records the reply, then sends through the Telegram outbox: the reply
   (`_deliver`, `:2518-2525`), the private one-use line (`:2526-2534`), confirmation cards
   (`:2535`, built at `:2633-2657`) and held edits (`:2536`, `:2659-2690`). `_answer_expired`
   stores the apology for every expired turn and sends one Telegram message (`:2456-2457`).
3. **The ask path needs a paired channel.**
   - The ask task starts only in `_start_channel_tasks` (`runtime.py:1222-1240`, `:1231-1232`),
     which runs when a channel is open (`_serve`, `:1376-1384`; `_open_channel_step`,
     `:1196-1220`).
   - `_ask_step` calls `_need(self._channel)` (`:2262`); `_owner_first` returns without a channel
     (`:2214`).
   - `record_owner_message` needs a live control connection: `_owner_event` refuses without one
     (`conversation.py:332-334`), and `EventRepository._require_live_connection` refuses a
     connection that is not `active` or whose generation moved (`src/pa/db/repositories.py:625-641`).
     The event is stored on that connection with the chat ID as its resource (`conversation.py:337-347`).
4. **Two agent constructions; tools take the chat ID at construction.**
   - The supervisor builds one `ChatAgent` from the Telegram adapter (`_chat_agent_for`,
     `runtime.py:2874-2894`, `:2888-2889`), cached in `_chat_agent` (`:946`), dropped on a reopen
     (`:1301`).
   - The terminal builds its own (`CliAsk._chat_agent`, `src/pa/cli/ask.py:175-191`, `CLI_CHAT_ID`
     at `:186`) and stores its turns on the Telegram control connection (`:202-209`; module text
     `:9-13`).
   - `ChatEnv` holds both IDs (`src/pa/agents/chat_tools.py:187-188`, passed to the command handler
     at `:226-231`). They are read at `:779` and `:863-864` (calendar intent keys), `:1025-1026`
     and `:1034-1035` (an owner-authored task's evidence), `:1937` (the own-chat pause refusal),
     `:1978` (`SitesCaller`), `src/pa/agents/chat_flights.py:141-142` and
     `src/pa/memory/travel_preferences.py:157-171`.
5. **What the model is told.** `_channel_text` (`src/pa/agents/chat_context.py:653-674`)
   special-cases only `CLI_CHAT_ID`; every other turn is named by its connection's provider
   (`:672`). An app turn on the Telegram connection would be told "Telegram (connected)".
6. **Reply language.** `language_for` (`runtime.py:950`) is bound to the channel's
   `TransportLanguages` map (`_bind_language`, `:1315-1322`); `_answer_expired` reads that map
   directly (`:2441-2446`). An app or terminal turn has no entry.
7. **The API.** `api_routes` registers the nine reads and the two session writes only
   (`src/pa/appserver/api.py:121-127`). The guard caps bodies by `Content-Length` only
   (`src/pa/appserver/server.py:172-178`); only `sign_in` counts streamed bytes (`api.py:100-106`).
   The error table is closed and has no `reason` (`src/pa/appserver/auth.py:51-62`, `error_body`
   `:65-68`). `Sessions` (`auth.py:135-173`) keeps no interface or origin. `views.me`
   (`src/pa/appserver/views.py:191-208`) has no `features`.
8. **Where an origin could be stored.** `conversation_turns` forbids a plan on an owner row
   (`src/pa/db/migrations/025_conversation_turns.sql:42`), so N1's `lan` origin cannot go in the
   owner turn's `plan_json` without a migration (D2).
9. **The hourly cap.** The Telegram loop admits questions from an in-memory deque
   (`src/pa/channel/inbound.py:564-571`); `CliAsk._admit` counts the database
   (`owner_questions_since`, `conversation.py:806-815`; `cli/ask.py:262-266`). The contract says the
   cap is "shared by all three interfaces through the database" (D6).
10. **A terminal question beside `john run`.** With the hosted model, `CliAsk` answers while the
    supervisor runs (`beside_run`, `cli/ask.py:93-97`, `:142`; retired only by H2a). Its turn sits
    unanswered for the length of its model call; `exclude_chats=(CLI_CHAT_ID,)` keeps the supervisor
    away from it today (`tests/integration/test_runtime_robustness.py:754-779`). Selecting every
    terminal turn would let two model users answer one question and run its tools twice.

**Goal (one sentence):** an owner question from the app (and, through the same path, from the
terminal in H2a) is stored as an owner turn with its interface's resource, answered in order by
the supervisor's one chat agent configuration with the turn's own chat ID, and read back by the
asking interface — never sent to Telegram, apologised for only where it was asked, named to the
model by its interface, answered in the transport's language, never writing from a `lan` session —
with the chat routes in `pa.appserver` exactly as frozen, `Turn.interface`, `/me.features` and the
guard's body cap and body-read timeout.

## How the slice is built: five ordered commits

One implementer builds H1a on one branch as five commits, in this order, because C, D and E share
`ops/runtime.py` and `memory/conversation.py`. Each commit is green on its own (ruff, format,
pyright on Linux and Windows, its targeted tests), so a bisect lands on a working tree. Commit
messages: `H1a: A <summary>` and so on.

| Part | What | Main paths |
|---|---|---|
| **A, guard** | the body cap, the body-read timeout and disconnect, typed error reasons, sessions with an interface and an origin | `appserver/server.py`, `appserver/auth.py`, `appserver/api.py` (error helpers) |
| **B, lines** | the secret-shape check and mask, the line kind read through the router | `channel/api_lines.py` (new), `channel/inbound.py` |
| **C, limits** | `TurnLimits`, "unavailable here", the `lan` read set, no note touch on a read-only turn | `agents/chat_state.py`, `agents/chat.py`, `ops/ask_compose.py`, `agents/chat_tools.py`, `channel/owner_text.py` |
| **D, routing** | `Turn.interface`, the supervisor's queue, the ask step without a channel, answering and apologising by interface, per-turn agents, the language, D6 | `memory/conversation.py`, `ops/runtime.py`, `agents/chat_context.py`, `channel/inbound.py` |
| **E, routes** | the three chat routes, storing a question with its caps, turn reads, `/me.features` | `appserver/chat.py` (new), `appserver/api.py`, `memory/conversation.py`, `ops/runtime.py` (`_build_app`) |

Acceptance items are numbered by part (A1, B1, ...). The three-layer review and the security review
run once, after E, on the whole branch.

## Rules for every part

**Frozen contracts consumed:**

- `docs/slices/APP-api-v1.md`, "AD-38 additions" as frozen at `b1156a2`, with the notes "Added by
  H1a's brief (27 Nov 2026)" (under Chat).
- `pa.core`: `OwnerInterface`, `TrustedChannel` (the app and the terminal act as `cli`; the
  supervisor answers under `OWNER_CHAT`), `ErrorCategory` values, `OwnerCommandKind`. No new value.
- `pa.memory.conversation`: `APP_CHAT_ID`, `CLI_CHAT_ID`, `interface_of`, `MAX_TURN_CHARS`.
- `pa.actions.policy.approval_mode_for` (read, never changed).
- DR1b: the held-answer queue (`_undelivered`), its 60-minute cap (`HELD_MAX_AGE`), `unknown` never
  retried, holds that spend no attempt.
- The schema: no migration.

**Forbidden in every part:**

- Any migration, `pa.core` change, `uv.lock` change, action-policy change (`actions/policy.py`,
  `actions/approvals.py`, `actions/proposals.py`).
- Any Telegram send (reply, private line, card, held edit, typing, apology) for a terminal or app
  turn.
- A new tool, tool parameter or enum value, or any change to a tool's description or to
  `john.agent.md`.
- The pieces of later slices: confirmations and approvals (H1b), running commands from the API and
  the `lan` command set (H1c), the terminal login slot, `/me.interface`, `/me.origin` and retiring
  `beside_run` (H2a), the activity line (H2b; `activity` stays `null`).
- `src/pa/cli/ask.py`, `src/pa/cli/lazy_ask.py`, `src/pa/app.py`, `src/pa/appserver/views.py`.
- Routing or checking the owner's words: the line kind comes from the router's grammar, and the
  secret shapes are structural tokens (S5).
- Live calls, the real model, the GPU.

**Orchestrator contract (done before the slice, 27 Nov 2026).** No core type, migration, `uv.lock`
or policy change. Checked, because the contract says "no migration":

- **Idempotency.** A stored question's identity is its turn's event ID, derived from the owner, the
  control connection and the transport message ID (`conversation.py:330-331`); the text hash is
  `source_events.content_hash`. The in-memory record holds stored questions and command replies for
  24 hours (part E). No table.
- **The caps** are counts over `conversation_turns` joined to `source_events.resource_id`, inside
  the writer transaction that stores the turn. No table.
- **The `lan` origin** is the transport message ID (`app:lan:<client_id>`, D2). No column.
- **The language** of an app or terminal turn is kept in memory by transport message ID. No column.
- **The control connection** is the Telegram control connection (D1 = A). The dedicated local
  connection is the follow-up H1a-2.

The notes are in `APP-api-v1.md` under Chat, "Added by H1a's brief (27 Nov 2026)", with the
integration owner's leave for those notes only. The app relies on notes 1, 2 and 6:

1. **`/me.features` (G1)**, from the closed set `chat`, `commands`, `confirmations`, `approvals`,
   `activity`; H1a lists `chat` when a question would be accepted.
2. **A `/` line before H1c (G6)** answers `kind: "command"`, `executed: false`, never stored;
   categories D7.
3. **A `lan` session's transport message ID** is `app:lan:<client_id>`.
4. **No replay record for refusals**: lines refused by step 4 or 5, and cap refusals, leave none.
5. **Secret shapes are masked on every read** (`[hidden]`).
6. **No usable control connection, no question**: a typed `503 source_unavailable`, one fixed
   sentence per cause (R11).
7. **A stored question's replay lasts as long as its turn**, per control connection; what a re-pair
   does (R2).
8. **The in-memory record is keyed by the transport message ID** and holds stored questions and
   command replies for 24 hours.

## Part A — the guard

**Paths:** `src/pa/appserver/server.py` (`_Guard`, `create_app`'s parameters),
`src/pa/appserver/auth.py` (`_ERRORS`, `error_body`, `Sessions`, `SessionOrigin`, `SessionInfo`),
`src/pa/appserver/api.py` (`error_response` only), `tests/unit/test_appserver_body_guard.py`
(new), additions to `tests/unit/test_appserver_auth.py`.

**Design:**

1. **The body is read by the guard (S9)**, for every method, before the app is called:
   - it counts the bytes of each `http.request` message, chunked bodies included, and answers 413
     `invalid_input` once the count passes `MAX_BODY_BYTES` (`auth.py:35`); the `Content-Length`
     check (`server.py:172-178`) stays as the early refusal;
   - the whole body must arrive within `body_timeout_s` (10 s in production, a `create_app`
     parameter for tests); otherwise 408 `invalid_input`, "That request took too long.";
   - an `http.disconnect` before the body is complete ends the request: no response is sent (nobody
     is listening), and the app is never called;
   - the app then receives the buffered body through a replayed `receive`, so a route never runs on
     a partial body.

   The order stays `Host` (421), size (413), the origin rule (403), readiness (503), the token
   (401), then the body read (413, 408), then the route.
2. **Typed error reasons (R5).** `_ERRORS` becomes `kind -> (category, message, reason | None)` and
   `error_body` writes `"reason"` when it is set; `error_response(status, kind)` keeps its signature.
   The table stays closed: the new kinds are listed here, and a test compares it to the contract's
   closed set of reasons. Each message is a fixed sentence that never echoes a request.

   | Kind | Status | Category | Reason | Message |
   |---|---|---|---|---|
   | `slow` | 408 | `invalid_input` | — | That request took too long. |
   | `bad_body` | 400 | `invalid_input` | — | That request is not valid. |
   | `forgotten` | 400 | `invalid_input` | — | That message was forgotten. |
   | `secret_shaped` | 403 | `permission_denied` | `secret_shaped` | That text holds a code or a hash, so it was not sent. |
   | `ambiguous` | 409 | `ambiguous` | — | That message ID was already used for other text. |
   | `session_rate` | 429 | `rate_limited` | `session_rate` | Too many requests. Wait a minute. |
   | `hourly_cap` | 429 | `rate_limited` | `hourly_cap` | You asked the most questions an hour allows. Try later. |
   | `interface_cap` | 429 | `rate_limited` | `interface_cap` | The app and the terminal asked their share this hour. Telegram can still ask. |
   | `queue_full` | 429 | `rate_limited` | `queue_full` | Five questions are already waiting. Wait for an answer first. |
   | `no_telegram` | 503 | `source_unavailable` | — | Pair Telegram first: john onboard telegram. |
   | `telegram_paused` | 503 | `source_unavailable` | — | The Telegram connection is paused or revoked. Fix it with john telegram status. |
   | `recovery` | 503 | `source_unavailable` | `recovery_hold` | John is in recovery. Finish it in the terminal first. |
   | `connection_moved` | 503 | `source_unavailable` | — | The Telegram connection just changed. Send it again. |
   | `no_ask` | 503 | `source_unavailable` | — | John cannot answer questions in this setup. |
   | `store_busy` | 503 | `source_unavailable` | — | John could not store that. Try again. |

3. **Sessions keep an interface and an origin.** `Sessions.open(*, interface=OwnerInterface.APP,
   origin=SessionOrigin.LOOPBACK)` records both with the token's hash; `Sessions.info(token) ->
   SessionInfo | None` returns them without renewing the idle limit. In H1a production opens only
   app/loopback sessions (H2a adds the terminal slot, APP-4 the `lan` listener); tests open
   terminal and `lan` sessions directly. `SessionOrigin` (`loopback`, `lan`) is an `appserver` enum.

**Acceptance:**

- **A1. The guard caps what it receives.** A chunked body with no `Content-Length` and 16 KiB + 1
  bytes → 413, the stub route never runs; exactly 16 KiB passes; the sign-in route behaves as
  before. *Catches: a cap that trusts `Content-Length`.*
- **A2. A slow body is refused.** A body that does not complete within the timeout (0.2 s in the
  test) → 408 `invalid_input`; the stub route never runs. *Catches: a slow body holding a connection
  and a route running on partial input.*
- **A3. A disconnect mid-body runs nothing.** `http.disconnect` before the end of the body: no
  response is sent and the stub route never runs (a spy). *Catches: a route acting on half a body
  after the client left.*
- **A4. Error bodies are typed and closed.** Every kind renders `{"schema": 1, "error":
  {"category", "message"[, "reason"]}}`; every category is an `ErrorCategory` value; every reason is
  in the contract's closed set; no message contains a request's text. *Catches: a free-text error
  or a reason outside the set.*
- **A5. Sessions.** `open` records app/loopback by default and the given interface and origin
  otherwise; `info` returns them, `None` after `close` or expiry, and does not renew. *Catches: an
  origin a request could set.*

**Evidence:** `uv run pytest tests/unit/test_appserver_body_guard.py tests/unit/test_appserver_auth.py
tests/integration/test_appserver_api.py tests/policy/test_appserver_boundaries.py -q`, unpiped.

## Part B — lines

**Paths:** `src/pa/channel/api_lines.py` (new), `src/pa/channel/inbound.py` (a public name for
`_refusal_for`, `:718-722`), `tests/unit/test_api_lines.py` (new), `tests/policy/test_chat_boundaries.py`
(`channel/api_lines.py` joins `CHAT_MODULES`, R6).

**Design.** A channel module, because the app server may import neither `re` nor `pa.connectors`
(`tests/policy/test_appserver_boundaries.py:121-143`).

1. **`secret_shaped(text)` and `mask_secrets(text)`**, by plain string scanning, no `re`:
   - a whole `/approve <id> sha256:<64 hex> <nonce>` line, anywhere in the text, nonce included
     (the one-use nonce is the secret; the hash alone is not);
   - `sha256:` followed by 64 hexadecimal characters, lowercase or uppercase, anywhere;
   - `/sites confirm` or `/sources confirm` followed by a token (or the code's two halves), anywhere
     in the text (the token is a confirmation-book code, N3).

   The command words match in any case with any whitespace between the parts, so an echoed variant
   is masked whole. Exactly these three shapes. `mask_secrets` replaces each match with `[hidden]`. It also hides a
   legitimate `sha256:` value that a reply quotes (a payload hash shown on purpose): accepted,
   because a hash is never needed in a chat read and the mask must not guess which ones are safe.
2. **`line_kind(text, owner_id, clock) -> LineKind`** (`QUESTION`, `COMMAND`, `APPROVE`): runs
   `OwnerRouter.route` as a parser only, with a throwaway `InMemorySeenMessages`, no sent-message
   lookup, and an `InboundMessage` built to match the router's own config (not forwarded, quoted or
   edited). `OwnerQuestion` → `QUESTION`; an `OwnerCommand` of kind `APPROVE` → `APPROVE`; any
   other result, and any `PaError` the router raises (unknown or malformed `/` text, control
   characters) → `COMMAND`. A line with leading spaces or a fullwidth slash is a command
   (`_is_malformed_command`, `owner_router.py:546-554`), so "  /done x" never reaches the model.
3. `inbound.py` gains `refusal_for = _refusal_for` (or a rename with the old name kept), so the API
   gives the router's own refusal sentence (D7). Nothing else in `inbound.py` changes in part B.

**Acceptance:**

- **B1. The secret shapes.** Hits: an `/approve <id> sha256:<64 hex> <nonce>` line inside other
  text, a bare `sha256:` + 64 lowercase hex, the same with uppercase hex, `/sites confirm ABC123`
  and `/sources confirm ABC123` at the start, in the middle and on a second line. Misses: 63 hex, a
  `sha256:` with a non-hex character, "sites confirm" without the slash. The mask replaces each hit
  and only the hit. *Catches: a credential passing by case or position.*
- **B2. The line kind.** `/done obl_x`, `/rename obl_x New`, `/resume #ab12cd`, `/step obl_x 2 done`,
  `/new`, `/help` → `COMMAND`; `/frobnicate`, "  /done obl_x", a fullwidth-slash line, `/done` with a
  control character → `COMMAND`; the exact `/approve <id> sha256:<64 hex> <nonce>` → `APPROVE`;
  "what time is it", "approve that" → `QUESTION`. *Catches: a command, or a disguised one, read as a
  question.*
- **B3. Structure.** `api_lines` imports no `re`, holds no phrase list (it is in `CHAT_MODULES`), and
  a policy test pins its shapes to exactly the three above. *Catches: the check growing into
  language routing.*

**Evidence:** `uv run pytest tests/unit/test_api_lines.py tests/policy -q`, unpiped.

## Part C — limits

**Paths:** `src/pa/agents/chat_state.py` (`TurnLimits`, `TurnState.limits`,
`TurnState.allowed_tools`), `src/pa/agents/chat.py` (`ChatAgent.run`'s `limits` parameter, the `lan`
read set, `_touch_rendered_notes` skipped when writes are off), `src/pa/ops/ask_compose.py`
(`answer_chat`'s `limits`), `src/pa/agents/chat_tools.py` (`guarded`, `hold_for_owner`,
`settle_calendar_action` as a backstop, the confirm pre-checks in `calendar_create`,
`calendar_move` and `calendar_delete`, `site_add`, the `UNAVAILABLE_HERE` constant),
`src/pa/channel/owner_text.py` (one `REASON` key in each table, `:1164` and below),
`tests/integration/test_turn_limits.py` (new), `tests/unit/test_chat_budgets.py` (one assertion),
and one case appended to `tests/local/test_chat_local.py` (R13).

**Design:**

1. **`TurnLimits(writes: bool = True, confirm: bool = True)`** in `chat_state.py`, passed by
   `answer_chat(..., limits=...)` into `ChatAgent.run(..., limits=...)` and kept on `TurnState`.
   The defaults keep today's behaviour, so `CliAsk` (which shows y/N prompts) changes nothing.
   Part D sets them per turn: `writes = turn_origin(turn) != "lan"`; `confirm = turn.interface is
   OwnerInterface.TELEGRAM` (H1b widens it for the app, H2a narrows it for a terminal with no
   person at it).
2. **The `lan` read set: local reads only (R3).** `agents/chat.py` defines
   `LAN_READ_TOOLS = frozenset({"calendar_read", "search", "skill"})`: the core read tools and the
   view-only `skill` tool, where the tool sets already meet, so `chat_tools.py` imports nothing new.
   When `limits.writes` is false, `ChatAgent.run` sets `state.allowed_tools = LAN_READ_TOOLS`; it is
   `None` otherwise. `web_search`, `web_read`, the flight skill's tools and every owner-added program
   tool are outside the set: they send data out, and a program call writes an `mcp_calls` row. They
   fail closed in a `lan` turn. `chat_mcp.py` needs no change.
3. **"Unavailable here".** `UNAVAILABLE_HERE` is one fixed tool result, never model or owner text:
   `"unavailable here: nothing was changed or held; tell the owner this cannot be done from where
   they asked"`. The owner's record line is `not_done("unavailable_here", language)`, with the new
   `REASON` key "not from here: use the computer or Telegram" / "não daqui: use o computador ou o
   Telegram". Enforcement, all in code:
   - **`writes` false (N1), deny by default.** At the top of `guarded` (`chat_tools.py:380`), before
     the body runs: when `state.allowed_tools` is set and the tool is not in it, return
     `UNAVAILABLE_HERE`, record the line, trace the tool with the reason. Whatever the taint: the
     check comes before any tool decides to hold anything.
   - **`writes` false, no hidden write (R4).** `ChatAgent._touch_rendered_notes` (`chat.py:528-544`,
     which updates notes' `last_used_at`) is skipped. The turn's only database change is its stored
     reply.
   - **`confirm` false (S12).** Before anything is stored:
     - `hold_for_owner` returns `UNAVAILABLE_HERE` instead of appending a `HeldEdit` (task, note and
       step changes in a tainted turn, TV2-a's held paths included);
     - **the calendar pre-check (R9)** calls `approval_mode_for(spec_for(capability),
       ProposalOrigin.OWNER_CHAT, tainted=state.tainted, has_other_attendees=guests)` and returns
       `UNAVAILABLE_HERE` when it says `CONFIRM_TOKEN`. Where `guests` comes from:
       - create: `False` (a new event has no guests), checked before `propose` (`:789`);
       - move: from `live()` (`:846-857`), checked after it and before `propose` (`:859`);
       - delete: inside `prepare()` (`:889-909`), after `prepare_calendar_delete` (`:890-898`, its
         `has_other_attendees`) and before `propose` (`:899`).

       The policy function is read, never copied, so no `awaiting_approval` action is created;
     - `site_add` returns `UNAVAILABLE_HERE` (it always issues a one-use code);
     - backstop: `settle_calendar_action` never appends a `ConfirmationRequest` (`:702`) when
       `confirm` is false (that would mean the policy and the pre-check disagree; C6 pins that it
       does not happen).
4. **The tool-schema budget.** 2,000 of 2,000 tokens. Part C adds no tool, parameter, enum value or
   description: the limits act inside tool bodies, and the unavailable path is a tool *result*.

**Acceptance:**

- **C1. A clean `lan` turn writes nothing.** The model calls each write tool: `calendar_create`,
  `calendar_move`, `calendar_delete`, `task_create`, every `task_update` action (TV2-a's included),
  `memory`, `source_set`, `site_add`, `flight_search`. Each gets `UNAVAILABLE_HERE` and leaves no
  action row, no obligation or step change, no note change, no connection change and no pending
  site code; the reply carries the `not_done` line. The same clean turn without the limit writes
  the calendar directly (control). *Catches: the rule left to the template or keyed on taint.*
- **C2. A tainted `lan` turn holds nothing.** The model first reads third-party text (a `search`
  hit from a fixture WhatsApp message), then calls the same writes: each gets `UNAVAILABLE_HERE`;
  no `awaiting_approval` action, `HeldEdit`, `ConfirmationRequest` or private line exists. *Catches:
  a held edit or card for a `lan` turn.*
- **C3. Local reads still answer; the rest fail closed (R3).** In a `lan` turn `calendar_read`,
  `search` and `skill view` answer as without the limit; `web_search`, `web_read` (web skill read,
  a fake configured search) and an owner-added program tool (`skill view <server>` first, a fake
  MCP service) get `UNAVAILABLE_HERE`, and no `mcp_calls` row and no outbound request exist.
  *Catches: data sent out, or a write made, from a `lan` turn by a "read" tool.*
- **C4. The `lan` write snapshot (R4).** A clean and a tainted `lan` turn, each over a store with
  notes in the pack: a dump of every table (rows in a fixed order) taken after the question is
  stored and again after the turn differs only by the one reply row; the writer connection's
  `total_changes` grows by exactly the reply's insert. *Catches: a hidden write such as the note
  touch.*
- **C5. Deny by default.** Enumerating every tool `core_tools()`, `skill_tools()` and
  `web_tools()` register, plus a fake owner-added program tool: each one outside `LAN_READ_TOOLS`
  returns `UNAVAILABLE_HERE` in a `writes=False` turn without running its body (a spy), and
  `LAN_READ_TOOLS` is exactly `{"calendar_read", "search", "skill"}`. *Catches: a future tool that
  forgets the rule.*
- **C6. `confirm` false holds nothing (D3).** A tainted turn with `confirm=False`: a calendar
  create, a task change and `site_add` answer `UNAVAILABLE_HERE`; a clean turn's move and delete of
  an event with guests (the fake calendar reports `other_attendees`) answer `UNAVAILABLE_HERE`; no
  `awaiting_approval` action, held edit or private line exists. A clean turn still creates an event
  directly and changes a task without a hold. *Catches: a confirmation the interface cannot show
  being created and lost.*
- **C7. The defaults change nothing.** The existing chat suites (`test_chat_compose.py`,
  `test_chat_confirmations.py`, `test_chat_edits.py`, `test_chat_task_edits.py`) pass unchanged with
  default limits. *Catches: Telegram and the terminal losing a write.*
- **C8. The schema budget is untouched.** `schema_tokens(tool_definitions())` equals 2,000 and the
  tool names and descriptions equal the current ones. *Catches: H1a spending tokens the budget does
  not have.*
- **C9. The model meets "unavailable here" (R13).** One `@pytest.mark.local_model` case appended to
  `tests/local/test_chat_local.py`: a `lan` turn asking to add a calendar event. Structural checks
  only (no reading of the model's words): the turn ends `answered`, the refused tool is called at
  most twice, and the reply carries the `not_done` record line. It runs with the three merge
  reruns. If the GPU is not available at merge, the integration owner records the gap in the
  report and the ledger.

**Evidence:** `uv run pytest tests/integration/test_turn_limits.py tests/unit/test_chat_budgets.py
tests/integration/test_chat_compose.py tests/integration/test_chat_confirmations.py
tests/integration/test_chat_edits.py tests/integration/test_chat_task_edits.py tests/policy -q`,
unpiped; the measured schema total.

## Part D — routing

**Paths:**
- `src/pa/memory/conversation.py`: `Turn` (two fields with `compare=False` and the `interface`
  property, R10), `_turn`, the transport-ID constants and `turn_origin`, the interface selection
  on `unanswered` and `expired_unanswered`, the `lan` exclusion in `facts_pending` and
  `learn_turns`. Not `interface_of`, `APP_CHAT_ID`, `CLI_CHAT_ID` or the erasure methods.
- `src/pa/ops/runtime.py`, these `Supervisor` parts only:
  - `__init__`: new fields `_chat_agents` (replacing `_chat_agent`), `_api_languages` and an
    ask-started flag; name each in the report;
  - `_serve` and `_start_channel_tasks`: where the ask task starts, and the ask note;
  - `_open_channel_step`: its `health.clear("ask")` only;
  - `_reopen_channel`: the one cache line;
  - `_bind_language` and `language_for`;
  - the ask section: `_fresh_questions`, `_owner_first`, `_ask_step`, `_answer_expired`, `_answer`,
    `_compose`, `_chat_turn`, `_chat_agent_for`, the background passes' calls to
    `_fresh_questions`, and one new method, `_interface_connection`.
  - **Not** `_deliver`, `_redeliver`, `_settle_answer` or `_retry_undelivered` (DR1b's): their bodies
    stay byte-identical, and only their call sites may be gated. Not `open_runtime_store` or
    `take_instance_lock`.
- `src/pa/agents/chat_context.py`: `_channel_text` only.
- `src/pa/channel/inbound.py`: `_admit_question` (`:564-571`, D6).
- Tests: `tests/integration/test_interface_routing.py` (new); test 12 of
  `tests/integration/test_delivery_reliability.py` (deliberate change).

**Design:**

1. **`Turn.interface` and the joined reads.**
   - `Turn` gains `resource_id: str | None = field(default=None, compare=False)` and
     `connection_id` the same way (R10: existing equality of turns is unchanged). Readers that join
     `source_events` on `(owner_id, event_id)` fill them: `unanswered`, `expired_unanswered`, and
     part E's readers. The property `interface -> OwnerInterface | None` is
     `interface_of(resource_id)`, `None` when the reader did not join. Every owner turn has an event
     (migration 025: the `role`/`event_id` check and the foreign key), so an inner join loses none.
   - Transport-ID constants and one predicate, shared by Python and by SQL fragments built from the
     same constants: `API_APP_PREFIX = "app:"`, `API_TERMINAL_PREFIX = "terminal:"`,
     `LAN_APP_PREFIX = "app:lan:"`. `turn_origin(turn) -> "loopback" | "lan" | None`: `None` for a
     Telegram turn; for an app turn, `loopback` only when the transport ID is `app:` followed by a
     36-character lowercase UUID, otherwise `lan` (fail closed); a terminal turn is `loopback`.
   - **The supervisor's queue.** `unanswered` and `expired_unanswered` gain the keywords
     `routed: bool = False` and `telegram: bool = True`. With `routed=True` a turn is selected when
     its resource is `APP_CHAT_ID`; or `CLI_CHAT_ID` and its transport ID starts with `terminal:`;
     or any other resource (Telegram) while `telegram` is true. A `CLI_CHAT_ID` turn with any other
     transport ID (`cli_<hex>`, stored by the in-process `CliAsk`) is never selected (Why 10).
     `exclude_chats` stays for its existing callers.
2. **The queue in `runtime.py`.**
   - `_fresh_questions(deps, limit, channel)` takes the channel its caller captured, never the live
     attribute (R7), and calls `unanswered(..., routed=True, telegram=channel is not None)`. Oldest
     first by `seq`, across interfaces: app and terminal questions join the one owner-first queue.
   - `_owner_first` drops its channel condition (`:2214`); it and the background passes (owner
     facts, skill learner, skill work) capture `self._channel` once per step and pass it.
3. **The ask step without a channel.**
   - The ask task is started once, from `_serve`, whenever `self._ask is not None`.
     `_start_channel_tasks` no longer starts it (the outbox, briefing, preparation, owner facts, the
     skill learner, skill work, workflow offers, the poller and the probe are unchanged). A flag
     makes a second start impossible.
   - `_serve` keeps the "waiting for the owner channel" note for preparation and drops it for ask;
     `_open_channel_step` drops its `health.clear("ask")`.
   - `_ask_step` captures `channel = self._channel` (maybe `None`) once. The recovery fence is
     unchanged. Then: `if channel is not None: await self._retry_undelivered(channel)` (DR1b's
     call, unchanged, Telegram answers only); `await self._answer_expired(deps, channel)`; the
     oldest routed question from `_fresh_questions(deps, 1, channel)`, answered by
     `_answer(deps, channel, turn)`. A Telegram turn is answered through the captured channel
     (`_need(channel)` stays for that branch).
   - **DR1b's guarantees stay.** The four DR1b methods are byte-identical; `_undelivered` only ever
     holds a Telegram answer (an app or terminal reply is never an outbox action); the 60-minute
     cap, holds that spend no attempt and `unknown` never retried are untouched; a reopen to
     another chat still drops the queue.
4. **Answering by interface (R2).**
   - `_answer`: a Telegram turn takes exactly today's path. An app or terminal turn gets no typing;
     its reply is recorded, the same `live_cited` check runs (an erased source erases the stored
     reply), and nothing is sent. Part C's limits mean the result carries no confirmation, held edit
     or private line for such a turn; if one ever appears, it is dropped, counted in a
     `chat interface_dropped` activity line with no content, and never sent.
   - **Fail closed:** a turn whose `interface` is `None` (a reader that did not join) is recorded and
     never sent anywhere, with a `chat interface_unknown` activity line. The supervisor's readers
     always join (D19).
   - `_answer_expired(deps, channel)`: `expired_unanswered(..., routed=True, telegram=channel is
     not None)`, split by interface:
     - Telegram turns: as today, one apology in the transport language of the **newest Telegram
       turn** of the batch, the replies stored first, one `_deliver`. With no channel they are not
       selected, so no apology is stored that nobody is sent.
     - App and terminal turns: each gets the apology stored as its reply (`plan={"outcome":
       "expired"}`) in its own transport language; nothing is sent.
5. **One agent configuration, the turn's chat ID and connection (R1).** `_chat_agent_for(deps,
   parts, turn)` builds with the supervisor's one `ChatParts` (`parts.agent(...)`: model, store,
   owner entity, `blocking`, `sites`) and `control_connection_id=turn.connection_id`,
   `control_chat_id=turn.resource_id`. Agents are cached in `_chat_agents: dict[tuple[str, str],
   ChatAgent]`, and the dict is cleared where `_chat_agent` was reset. So a task, a held-edit
   preview, a calendar intent key, a preference fact, and a command the model runs through the
   env's `OwnerCommandHandler` (`chat_tools.py:226-231`) all carry the app's resource and the
   turn's connection, as `CliAsk` already does for the terminal. DR1a-2's erasure view keys on the
   provider-ID prefix, so it is unaffected. Every turn is answered under `_ask_ctx` (`OWNER_CHAT`);
   the app's turn is recorded under the app server's `cli` context (both may write an owner command
   event, `repositories.py:343`).
6. **What the model is told; the language.**
   - `_channel_text` reads `interface_of(row["resource_id"])` first: `terminal` keeps "terminal (the
     owner is at their computer)"; `app` says "the John AI app (the owner reads the reply in the
     app; nothing goes to Telegram)"; `telegram` keeps the provider path. A pack line, so the local
     reruns apply at merge.
   - `_api_languages` is a second `TransportLanguages`; part E's route notes the request's
     `language` by transport message ID. `language_for(turn)` reads the channel's map for a
     Telegram turn and `_api_languages` for an app or terminal turn; a rebind never touches the API
     map. After a restart both are empty and the language is `None` (English fixed lines, no
     "Transport language" line), as for Telegram today. It picks fixed lines and the pack's
     "Transport language" line, never identity, policy or what the model may do.
7. **Owner facts and the skill learner skip `lan` turns (N1).** `facts_pending` and `learn_turns`
   leave out an app-resource turn whose transport ID is not the loopback shape (the design-1
   fragment, fail closed).
8. **`_interface_connection()` (D1 = A)**, blocking, used by part E, returns a typed result:
   - `ok(connection_id)`: the captured open channel's `adapter.connection_id` when that connection
     is `active`; otherwise the one `active` `telegram` connection in the store;
   - `none`: no `telegram` connection at all → `no_telegram`;
   - `paused`: a `telegram` connection exists, none is `active` → `telegram_paused`;
   - `ambiguous`: more than one `active` `telegram` connection and no open channel to choose →
     `no_telegram` (the owner re-pairs).
9. **Telegram's hourly cap reads the database (D6, R8).** `_admit_question` first counts
   `owner_questions_since(now - ASK_WINDOW)`; it refuses when the count reaches `per_hour`, and only
   on admit does it also check and append to its deque. A refusal by the database never takes a
   deque slot. The count and the turn's insert are separate transactions (the loop admits, then
   `record_owner_message` stores), so an app question stored between them can let one hour hold
   `per_hour + 1` questions: accepted, one question at most.

**Acceptance:** questions are stored in these tests with `record_owner_message` using the app's
or terminal's resource and transport IDs (part E's route comes later); the channel is a fake open
Telegram channel unless an item says otherwise.

- **D1. An app question is answered in the app; nothing goes to Telegram.** Its reply is stored as
  answered; the fake adapter's log is empty; no `notify_owner` action exists for it; typing was
  never sent. *Catches: the reply routed by the Telegram adapter whatever the interface.*
- **D2. A Telegram question is unaffected.** Exactly one Telegram reply with today's text, template
  and message key; `test_delivery_reliability.py` passes with only test 12's deliberate change.
  *Catches: breaking the Telegram path or DR1b.*
- **D3. Two interfaces, answered in order.** A Telegram question, then an app question one second
  later, and the reverse: strictly sequential episodes under `model_lock`, replies in question
  order. *Catches: a second queue, or two turns at once.*
- **D4. Being second is queued.** A second app question stored while the first is being answered is
  answered after it. *Catches: refusing a second question.*
- **D5. The stale apology goes only to the asker.** An app question (language `pt`) and a Telegram
  question, both older than ten minutes: Telegram receives one apology in Telegram's language; the
  app turn's stored reply is the Portuguese apology (`expired`); neither crosses over. *Catches: a
  batch apology mixing interfaces or languages.*
- **D6. A mixed expired batch.** Two Telegram turns with different transport languages and an app
  turn newer than both: the Telegram apology uses the newest **Telegram** turn's language and
  message key, never the app turn's. *Catches: the batch's last turn picked across interfaces.*
- **D7. With no channel, Telegram turns wait.** Channel closed: an expired Telegram turn gets no
  stored apology, an expired app turn gets its own. When the channel opens, the Telegram apology is
  stored and sent once. *Catches: a Telegram turn marked answered by an apology nobody received.*
- **D8. The model is told which interface asked.** An app turn on the Telegram connection: the
  pack's chat line names the app, never Telegram; a terminal API turn says terminal; a Telegram
  turn is unchanged. *Catches: naming the channel by the connection's provider.*
- **D9. The turn's chat ID reaches the tools and the command handler.** A clean app turn's
  `task_create`: the task's evidence event has resource `john-app` and the turn's connection. In a
  second app turn the model completes that task (`task_update` `done`, through the env's
  `OwnerCommandHandler`) and it is closed. The same from Telegram carries the Telegram chat.
  `ChatParts.agent` was called with each turn's resource; no other `ChatParts` exists. *Catches:
  app tasks recorded as Telegram's chat; a handler configured for another chat refusing the app's
  own task.*
- **D10. No open channel: answers, and one ask loop.** The factory returns `None` while a Telegram
  connection exists: an app question is answered and nothing is sent. The channel then opens: the
  next app question is answered by exactly one episode, and there is no ask health note. *Catches:
  the ask step bound to the channel; a second ask task.*
- **D11. The channel-open race (R7).** The channel opens while the ask step is between its
  selection and its answer of an app turn: that turn is answered with the captured state (nothing
  sent); a Telegram question stored meanwhile is answered on the next step through the new channel;
  one episode per question. *Catches: a step that reads the live attribute twice and mixes two
  states.*
- **D12. DR1b with a held Telegram answer.** The fake adapter holds sends (an outage): a Telegram
  answer is queued in `_undelivered`; an app question asked meanwhile is answered and stored;
  `_undelivered` holds only the Telegram answer; when the hold ends that answer is sent once; with
  the hold kept past 60 minutes it is dropped, as before. *Catches: an app reply entering the
  Telegram retry queue, or the queue blocking app answers.*
- **D13. An erased source erases an app reply.** A note cited by the turn is forgotten while the
  model works: the stored reply becomes the erased placeholder (`outcome: erased`), nothing is
  sent. *Catches: an app reply keeping a forgotten source's text.*
- **D14. Minimal replies on an app turn.** With minimal replies on, an app turn's stored reply is
  the whole text (no pointer), and nothing is sent. *Catches: the Telegram pointer stored as the
  app's reply.*
- **D15. Owner facts and the skill learner skip `lan` turns.** Answered `lan` and loopback app
  turns: `facts_pending` and `learn_turns` return only the loopback ones; the passes' scripted model
  never receives a `lan` turn's text; an app turn with an unknown transport-ID shape is skipped too.
  *Catches: learning from text that came over plain HTTP.*
- **D16. The transport-ID shape table.** For each of `app:<uuid>`, `app:<UUID uppercase>`,
  `app:lan:<uuid>`, `app:` + 35 characters, `app:<uuid>x`, `terminal:<uuid>`, `cli_<hex>`, a numeric
  Telegram ID, an app resource with a Telegram-shaped ID: `turn_origin`, the `routed` selection and
  the `facts_pending` / `learn_turns` fragment agree (SQL against Python). *Catches: Python and SQL
  disagreeing about which turns may write or be learned from.*
- **D17. The CLI's own terminal turns stay the CLI's.** An unanswered `cli_<hex>` turn inside the
  ten-minute window is never selected, answered or apologised for (`test_runtime_robustness.py:754`
  stays green, plus this test inside the window); an unanswered `terminal:<uuid>` turn is answered
  and never sent to Telegram. *Catches: two model users answering one terminal question.*
- **D18. D6: one cap, deque slots kept.** With `per_hour = 3`: two app turns stored this hour, then
  a Telegram question is admitted (the third) and the next is refused `rate`; a refused question
  takes no deque slot (the deque length is unchanged after the refusal); a redelivered Telegram
  update of an already stored question at the cap is not refused as rate-limited (the router's
  seen-store handles it first) and takes no slot. *Catches: two caps that ignore each other;
  refusals that consume slots.*
- **D19. A `None` interface never sends.** An unjoined `Turn` given to `_answer` is recorded and
  sent nowhere; every supervisor reader returns joined turns. *Catches: a missing join defaulting to
  Telegram.*
- **D20. The language from the transport.** An app turn whose language was noted `pt`: the pack's
  "Transport language: pt." line and the `not_done` lines in Portuguese; after a restart, `None`;
  Telegram's language still comes from the channel's map. *Catches: app turns read from Telegram's
  map or from the owner's saved language.*

**Evidence:** `uv run pytest tests/integration/test_interface_routing.py
tests/integration/test_delivery_reliability.py tests/integration/test_runtime_robustness.py
tests/integration/test_run_supervisor.py tests/integration/test_ask_john.py
tests/integration/test_john_ask.py tests/integration/test_john_ask_beside_run.py
tests/integration/test_owner_facts.py tests/integration/test_skill_learner.py
tests/integration/test_conversation_log.py tests/integration/test_chat_context.py
tests/integration/test_memory_recall.py -q`, unpiped; the list of new `Supervisor` fields.

## Part E — routes

**Paths:** `src/pa/appserver/chat.py` (new: the three routes, `ChatDeps`, the in-memory record,
the per-session `POST` rate, the turn JSON and its citation labels); `src/pa/appserver/api.py`
(registering the chat routes; the `/me` wrapper adding `features`; the closed `FEATURES` list, which
stays here and not in `chat.py`, where the phrase-list policy would read five plain words);
`src/pa/appserver/__init__.py` (its docstring); `src/pa/memory/conversation.py`
(`record_interface_question`, `find_transport_message`, `turn_view`, `history`, the cap counts);
`src/pa/ops/runtime.py` (`_build_app` only); `tests/integration/test_chat_routes.py` (new); the
deliberate changes to `tests/policy/test_appserver_boundaries.py`,
`tests/policy/test_chat_boundaries.py` (`appserver/chat.py` joins `CHAT_MODULES`, R6) and
`tests/integration/test_appserver_api.py`.

**Design:**

1. **`ChatDeps`**, built by `_build_app` when `self._ask is not None`: `log` (`ConversationLog` on
   the supervisor's store), `store` (reader connections for the citation labels), `connection`
   (`_interface_connection`), `recovering` (`store.recovery.is_recovering`), `wake`
   (`Supervisor.wake_ask`, called on the event-loop thread after the store returns), `note_language`
   (`_api_languages.note`), `minimal` (the same reader `ViewDeps.minimal` uses), `per_hour`
   (`settings.ask_rate_per_hour`), `queue_window` (`EXPIRED_REPLY_WINDOW`), `clock`. Without an ask
   path the routes are still registered and a question answers 503 `no_ask`.
2. **`POST /api/v1/chat/messages`, in the contract's order;** the first step that answers ends it:
   1. the session (R12): the handler re-reads `sessions.info(token)`; a session closed since the
      guard → 401. Then its `POST` rate: 20 a minute per session, a sliding window on the injected
      clock, keyed by the token's hash, `GET`s never counted → 429 `session_rate`. The map of
      `POST` times is bounded (R15): each entry keeps at most 20 instants and drops those older than
      a minute on every `POST`; the map holds at most `MAX_SESSIONS` (`auth.py:32`) entries, oldest
      dropped first; an entry is removed at sign-out. Dropping one only resets that session's
      minute;
   2. the body (R12): `Content-Type` not `application/json` → 415; a JSON object with exactly
      `client_id` (36 characters, lowercase hex and hyphens at positions 8, 13, 18 and 23, checked
      character by character), `text` (1 to 4,096 characters, not blank, no NUL, encodable as UTF-8,
      so a lone surrogate is refused) and `language` (`"en"`, `"pt"` or `null`); anything else →
      400 `bad_body`, nothing read or written. The server then builds the transport message ID from
      the session: `app:<client_id>`, `app:lan:<client_id>` (a `lan` app session) or
      `terminal:<client_id>`;
   3. the replay: the in-memory record (design 4), then `find_transport_message` with the resolved
      connection (design 5). Same SHA-256 of the text → the first outcome with `"repeated": true`
      (a stored question: 202 with its `turn_id` and its state now; a G6 command reply: 200 with
      the first `category` and `"reply": null`). Another hash → 409 `ambiguous`;
   4. an **app** session's line whose kind is `APPROVE` → `200 {"kind": "command", "executed":
      false, "category": "permission_denied", "reason": null, "repeated": false, "reply": "Approve it
      with the code on the approval card."}`; not stored, logged or recorded (D4);
   5. `secret_shaped(text)` → 403 `secret_shaped`; not stored, logged or recorded. A terminal
      session's bare `/approve` (kind `APPROVE`) passes to step 6;
   6. `line_kind` says `COMMAND` (or a terminal's `APPROVE`) → G6: `200 {"kind": "command",
      "executed": false, "reason": null, "repeated": false, ...}`, D7's category and reply; recorded
      for 24 hours; never stored as a question, `wake` never called, no model;
   7. a question → design 6.
3. **The question's checks before storing**, each a typed 503 (R11): no ask path → `no_ask`; the
   instance in recovery (`recovering()`) → `recovery`; `_interface_connection()` gives `none` or
   `ambiguous` → `no_telegram`, `paused` → `telegram_paused`. A `sqlite3` error anywhere in the
   handler → 503 `store_busy`.
4. **The in-memory record** (`ChatRecords`, in `chat.py`): keyed by transport message ID; keeps the
   text's SHA-256 and the outcome (`kind`, `executed`, `category`, `turn_id`), never text; each
   entry lives **24 hours** on the injected clock; at most 10,000 entries, oldest dropped first. It
   holds **stored questions and G6 command replies only**. Never recorded: lines refused by step 4
   or 5 (D4), cap refusals, 409, 400 and 503 answers. A cap refusal is the state of the caps at
   that moment, so a replay is evaluated fresh (R15): 429 again with `"repeated": false` while the
   cap holds, 202 once there is room. No cached 429 ever blocks a later retry. Dropping an entry
   only makes a later replay be evaluated fresh: a stored question is still found by design 5, a
   command reply is given again. The check-and-set has no `await` between its parts.
5. **`find_transport_message(ctx, *, connection_id, provider_message_id)` (R2)** is `find_message`'s
   digest lookup (`conversation.py:817-829`, through the `UNIQUE (owner_id, event_id)` index) joined
   to the event. A transport message ID is therefore unique **per control connection**. After a
   re-pair (a new bot, so a new control connection), a replay of a `client_id` first used before
   the re-pair is found by the in-memory record while it lives (24 hours, the same process);
   otherwise it is stored as a new question on the new connection. The old turn stays readable by
   its ID and in the history.
6. **Storing a question with its caps (R1).** `ConversationLog.record_interface_question(ctx, *,
   connection_id, chat_id, provider_message_id, text, caps, now)` validates like
   `record_owner_message`, then in **one** writer transaction returns a typed outcome, decided by
   explicit reads, never by a `PaError` category (`_insert_owner_turn` raises `INVALID_INPUT` for
   both a conflict and an erased message):
   - `existing(turn)`: the event exists, is retained, and its content hash equals the text's → 202
     `"repeated": true` (a replay never counts against a cap);
   - `conflict`: the event exists with another content hash → 409 `ambiguous`;
   - `erased`: the event exists and is not retained → 400 `forgotten`;
   - `paused` or `moved`: the connection row is not `active`, or its generation differs from the
     one read before the transaction → 503 `telegram_paused` or `connection_moved`;
   - `capped:hourly_cap`: all owner turns in `ASK_WINDOW` ≥ `per_hour`;
     `capped:interface_cap`: app and terminal turns in `ASK_WINDOW` ≥ `max(1, per_hour // 2)`;
     `capped:queue_full`: unanswered routed app and terminal turns newer than `queue_window` ≥ 5,
     checked in that order → 429 with that reason;
   - `stored(turn)`: inserted through `_insert_owner_turn` → 202 `queued`; the route notes the
     language and calls `wake()`.

   Two concurrent posts at the last free slot store exactly one. `record_owner_message` is
   unchanged; Telegram keeps using it.
7. **`GET /api/v1/chat/turns/{turn_id}`.** The ID's shape is checked first (`turn_` and 1 to 18
   digits; otherwise 404 with no read). `turn_view(ctx, seq)` reads the turn with `role = 'owner'`
   and the session's owner, joined to its event, and its reply; a reply row's ID, another owner's
   turn or an unknown ID → 404. The JSON is the contract's:
   - `interface`; `asked_at`; `question` (the owner's text through `mask_secrets`; `null` if it
     reads `[erased]`);
   - `state`, from the reply's plan `outcome`: `answered` → `answered`; `budget_exhausted` →
     `refused`/`budget_exhausted`; `model_unavailable` → `refused`/`source_unavailable`;
     `unreliable` → `refused`/`verifier_failed`; `expired` → `expired`; `erased` → `erased` (reply
     `null`); no plan or another outcome → `answered` (an older reply the owner already saw);
   - **no reply (orphans, 2c):** `queued`, unless the turn will never be answered. Then it reads
     `expired` with `reply: null`: a `cli_` terminal turn older than `STALE_QUESTION_AFTER` (its
     process answers in-line or not at all), and any other turn older than `EXPIRED_REPLY_WINDOW`
     (one day, past which no apology is sent). A turn never reads `queued` forever;
   - `reply.text` through `mask_secrets`; `citations`: the reply's cited references in order, each
     kept if `live_cited((ref,))`, the first 20; `kind` mapped (`event` → `message`, `obligation` →
     `task`, `fact`, `note`, `reference`, `mcp_call` → `tool`);
   - **labels are resolved in `chat.py`** with reader queries and the helpers `views.py` already uses
     (`clean_line`, `voice.source_name`): a task's title, a note's text, a message's source name and
     local date, a fact's key label, a site's host, a program's server name. `null` when none
     exists, and all labels `null` under minimal replies (`ChatDeps.minimal`). **The "never a phone
     number or an email address" rule (R14) covers source and sender labels:** a message label is
     the source's name and date, never its handle. The owner's own task titles and note text are
     shown as the owner wrote them and are not scrubbed;
   - `task_id` for a task; `activity: null`; `poll_after_ms`: 1,000 while queued in the first two
     minutes after `asked_at`, 3,000 until ten minutes, 10,000 after, `null` in a final state;
   - question and reply whole under minimal replies; only labels hide.
8. **`GET /api/v1/chat/turns?before=<turn_id>&limit=<n>`.** `history(ctx, before_seq, limit)`: the
   owner's turns from all interfaces, the newest page by `seq`, oldest first within it; `limit` 1 to
   50 (default 20); `more` says whether an older turn exists; a bad `limit` or `before` → 400. Turn
   objects as above without `activity` and `poll_after_ms`. `/new` hides nothing.
9. **Polling is a read:** neither `GET` stores a turn, calls `wake`, counts against a cap, or calls a
   model.
10. **`/me.features` (G1).** `api.py`'s `FEATURES = ("chat", "commands", "confirmations",
    "approvals", "activity")`; the `/me` wrapper adds the sub-list this server serves to
    `views.me(deps)`'s object (`views.me` unchanged). H1a's `chat` entry is present when `ChatDeps`
    was given and `_interface_connection()` gives `ok` (one read in the worker thread). Later slices
    add their entry where they register their routes; H2a adds `interface` and `origin` in the same
    wrapper.

**Acceptance:**

- **E1. A question through the route is answered in the app.** POST → 202 `queued`; the supervisor
  answers; GET reads `answered` with the reply; nothing reaches the fake Telegram adapter.
  *Catches: the route and the supervisor not meeting.*
- **E2. A secret-shaped line is refused before storage and before any model.** The B1 shapes
  through the route: 403 `secret_shaped`; the conversation, the source events and the record are
  unchanged; no log record holds the text (caplog); a replay is refused again with
  `"repeated": false`. A terminal session's bare `/approve` passes step 5 and gets the G6 reply,
  not stored. *Catches: a credential stored, logged or kept as a hash.*
- **E3. An app session's exact `/approve` is refused by step 4,** with the contract's body; not
  stored or logged. *Catches: a nonce accepted from a phone.*
- **E4. A `/` line before H1c (G6).** `/done obl_x`, `/rename obl_x New` and `/new` → 200,
  `executed: false`, `source_unavailable`; `/frobnicate` and "  /done obl_x" → `invalid_input` with
  the router's sentence; no turn stored, `wake` not called, no model call; `features` has no
  `commands`; a replay → 200, the same category, `"repeated": true`, `"reply": null`; a
  `/sites confirm X` line → 403 (step 5 first). *Catches: a command reaching the model, which has a
  task tool.*
- **E5. Replays.** Same `client_id` and text → 202, the same `turn_id`, `"repeated": true`, one
  turn; two identical posts at once → one turn, one `repeated`; other text → 409 `ambiguous`; after a
  server restart (memory empty) → the same `turn_id` from the log; an app and a terminal session
  with one `client_id` → two turns (N8); after a re-pair (a new active Telegram connection, memory
  empty) → a new turn on the new connection, the old one still readable. *Catches: duplicate turns,
  key collisions, a lost replay after restart.*
- **E6. A replayed cap refusal is evaluated fresh (R15).** At the queue cap a question gets 429
  `queue_full`; its replay while the queue is full → 429 again, `"repeated": false`; after an answer
  frees a slot, the same replay → 202 `queued`. *Catches: a cached 429 blocking a genuine retry.*
- **E7. A crash between storing and answering.** A question is stored while a fake long job holds
  the model lock; the supervisor stops before the ask step reaches it; a new supervisor on the same
  database answers it within ten minutes (or stores the apology after), readable with a new
  session; nothing is sent to Telegram. The same with a `lan` turn: after the restart its write
  tools still answer `UNAVAILABLE_HERE`. *Catches: an in-memory-only queue; an origin lost on
  restart.*
- **E8. Turn reads are owner turns of this owner.** Another owner's turn ID, an assistant row's ID,
  an unknown ID → 404; `turn_x` and `turn_` with 19 digits → 404 with no store read (a spy).
  *Catches: reading another owner's turn, or a reply row as a turn.*
- **E9. States, polling and orphans.** Each plan outcome maps to the contract's state and category;
  `poll_after_ms` is 1,000 at 1 min 59 s, 3,000 at 2 min 1 s and 9 min 59 s, 10,000 at 10 min 1 s,
  `null` when final; a `cli_` orphan reads `queued` at 9 minutes and `expired` (reply `null`) at 11;
  a Telegram turn with no reply reads `expired` after a day; 100 polls store nothing, never wake the
  ask step and call no model. *Catches: a wrong state; a turn queued forever; a poll counted as a
  question.*
- **E10. Caps.** With `per_hour = 20`: after 10 app and terminal questions this hour the 11th →
  429 `interface_cap` while Telegram is still admitted; at 20 owner questions in total → 429
  `hourly_cap`; 5 unanswered routed app and terminal questions → 429 `queue_full`; two concurrent
  posts at the last free slot → exactly one stored. Nothing is stored on a refusal. *Catches: a cap
  race; caps lost on restart.*
- **E11. Session rate.** The 21st `POST` in a minute from one session → 429 `session_rate`; a second
  session is unaffected; `GET`s never count; after a minute the session may post again; the map
  never exceeds its bound in a 10,001-session test. *Catches: polling counted; one shared limiter;
  an unbounded map.*
- **E12. Body checks (R12).** An unknown field (`origin`, `interface`), a wrong type, a `client_id`
  with an uppercase letter or a missing hyphen, empty, blank, 4,097-character or NUL text, a lone
  surrogate (`"\ud800"`), `language: "fr"` → 400; `Content-Type: text/plain` → 415; a session
  signed out between the guard and the handler → 401. Nothing is stored. A loopback session never
  produces an `app:lan:` transport ID. *Catches: identity or origin from a request field; a body
  that breaks the store or the log.*
- **E13. Store failures are typed 503s (R11).** No ask path → `no_ask`; recovery → `recovery`
  (reason `recovery_hold`); no Telegram connection → `no_telegram`; a paused connection →
  `telegram_paused`; the generation moved between the read and the transaction → `connection_moved`;
  a `sqlite3.OperationalError` from the store → `store_busy`. Each with its fixed sentence; nothing
  stored. *Catches: a traceback, a wrong "pair Telegram" sentence, or a half-stored question.*
- **E14. No Telegram connection at all (D1 = A).** A question → 503 `no_telegram`, nothing stored,
  no model call; `/me.features` is `[]`; `GET /api/v1/chat/turns` still answers 200. *Catches:
  storing on a made-up connection, or advertising a chat that cannot work.*
- **E15. History and masking.** Turns from all three interfaces with their `interface`, oldest first
  within a page; `limit` 1 to 50; `before` paging; `more`; `/new` hides nothing; a bad `limit` or
  `before` → 400; a Telegram turn whose question embeds an `/approve` line reads `[hidden]` in its
  place in both reads, with uppercase hex too; a reply never holds the private one-use line.
  *Catches: an approval line served to the app.*
- **E16. Citations and labels (R14).** A reply citing a note that is later forgotten loses that
  citation; at most 20, in order; under minimal replies every label is `null` while question and
  reply stay whole; a message citation from a fixture source whose sender handle is a phone number
  or an email address is labelled by the source's name and date only. *Catches: citing what no
  longer exists; a sender's identifier in a label.*
- **E17. `/me.features`.** `["chat"]` when a question would be accepted; `[]` with no ask path or no
  usable control connection; values only from the closed set, in order; every listed feature's
  routes answer neither 404 nor 405. *Catches: the app turning on a feature the server does not
  serve.*
- **E18. The app server's boundaries (R6).** The route table is the reads, the session routes and
  the three chat routes; `POST /api/v1/chat/messages` is the only new non-`GET`; the only store
  write the package makes is `ConversationLog.record_interface_question`, from `chat.py`'s question
  handler; `chat.py` is on the injected-clock list and calls neither `run` nor `transaction`; the
  package still imports no `re`, model, provider or connector code; `appserver/chat.py` and
  `channel/api_lines.py` are in `CHAT_MODULES`. *Catches: a second write path or language routing in
  the app server.*

**Evidence:** `uv run pytest tests/integration/test_chat_routes.py tests/integration/test_appserver_api.py
tests/integration/test_interface_routing.py tests/policy -q`, unpiped.

## Decisions

Rodrigo, 27 Nov 2026. D1, D2 and D4 to D7 were the brief's recommendations; R3, R4 and R14 came
with the readiness review.

- **D1 = A. The control connection for app and terminal turns (AD-38 H0 clarification 8).** The
  Telegram control connection, whether or not the channel is open (part D, design 8). An app
  question is answered while Telegram is down, the token is rejected or the channel failed to open.
  An owner who never paired Telegram gets 503 `no_telegram` and `features` without `chat`; nothing is
  stored. Forgetting the Telegram connection erases the app's turns with it, as it erases terminal
  turns today.
  - **B, the follow-up slice H1a-2 (an owner without Telegram)**, traceability `H1a-2`
    (`not_started`): a dedicated local owner connection (a reserved provider, one per owner, created
    by code on the first API question). It must hide the connection from, or keep it working in:
    - a reserved provider constant in `pa.core` (a contract change);
    - `ConnectionRepository.list_connections`, or every listing shows it: the `/pause` and `/resume`
      choices (`bare_commands.py:110-120`) and the chat's source kinds (`agents/ask_sources.py:177-179`,
      which counts any unknown provider as a message source);
    - the raw listings in `/status` (`channel/status.py:160`), `john status` (`cli/views.py:1473-1476`)
      and the tools overview (`ops/tools_catalog.py:368-375`);
    - sync discovery (`runtime.py:1561`, `NON_SYNC_PROVIDERS` at `:226`);
    - identity recovery, which puts a hold on every non-forgotten connection, each released by hand
      (`ops/recovery.py:483-488`);
    - the move from A: turns stored on the Telegram connection stay there; a replay of their
      `client_id` is found by the in-memory record only.

    It needs its own security review and comes before H2a if the terminal must ask through the API
    without Telegram.
  - C (rejected): Telegram's connection when one exists, else a local one: identity would depend on
    pairing state, at all of B's cost.
- **D2. The `lan` origin is the server-built transport ID** `app:lan:<client_id>`, read by
  `turn_origin` with a fail-closed parse. Durable (E7), written only by the server, no migration.
  Rejected: the owner turn's `plan_json` (migration 025 line 42: a migration); a separate resource
  such as `john-app-lan` (it changes H0's `interface_of`, whose default is Telegram: fail open);
  memory only (a restart forgets it: fail open).
- **D3 (from the contract, S12). Before H1b an app turn cannot hold a confirmation.** In an app
  turn, a calendar write or a task or note change after third-party text was read, a move or delete
  of an event with guests, and adding a site answer "unavailable here". Clean app turns still write
  the calendar directly and edit tasks and notes without a hold. H1b widens `confirm`.
- **D4. Lines refused at steps 4 and 5 leave no replay record**, not even a hash; a replay is
  refused again with `"repeated": false` (S5 over S7 for these lines). Cap refusals leave none
  either (R15, part E design 4).
- **D5. A `lan` turn's text replayed in later packs is an APP-4 start condition.** Plain HTTP on the
  home network could alter it in transit, and a later loopback turn may write. No `lan` session
  exists before APP-4; APP-4 may not start until a turn whose pack shows a `lan` turn's text is
  tainted (AD-30 11.1), or that text is fenced as data.
- **D6. Telegram's hourly cap also counts the database** (part D, design 9), the database first
  (R8).
- **D7. The G6 reply's category.** An unparseable `/` line → `invalid_input` with Telegram's
  sentence for the same refusal; a valid command not yet served → `source_unavailable` with "Commands
  from the app come in a later update. Use Telegram or the terminal for now." Both
  `"executed": false`, `"reason": null`, never stored.
- **R3. The `lan` read set is local reads only:** `calendar_read`, `search` and `skill view`. Web and
  program tools fail closed. Built in `chat.py` (part C, design 2).
- **R4. A read-only turn skips the note touch,** proven by a database snapshot (C4).
- **R14. The identifier rule covers source and sender labels only;** the owner's task titles and
  note text are not scrubbed (part E, design 7).

## Check commands

Per part, the part's **Evidence** command, plus for every commit:

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright ; uv run pyright --pythonplatform Windows
uv run pytest tests/unit tests/policy tests/contract -q
```

After part E, the whole branch once more with every targeted file of parts A to E. The full
integration suite runs once, in the integration owner's merge gate, in the background with the
7,200,000 ms limit. **Local model (integration owner, with Rodrigo's leave for the GPU):** the pack's
chat line and the `UNAVAILABLE_HERE` result are model-facing, so `uv run pytest
tests/local/test_chat_local.py -m local_model` runs three times on the laptop before the merge,
C9 included (lessons, 8 Nov).

**Evidence required:** the item → test map for A1 to E18; each part's command tail, unpiped or with
its summary line read; the five commit hashes; the measured schema total; the new `Supervisor`
fields; the activity lines a `lan` refusal, a G6 reply and a dropped or unknown-interface result
produce (none may hold text).

**Existing tests to change on purpose, not loosen:**

- `tests/policy/test_appserver_boundaries.py`: the route table (`:73`); "only the session route
  accepts anything but GET" (`:108-116`) becomes the session routes and `POST
  /api/v1/chat/messages`; the module docstring that says read-only; the injected-clock list gains
  `chat.py`; item E18's test replaces the blanket no-write claim with "one write, through the
  conversation log".
- `tests/policy/test_chat_boundaries.py`: `CHAT_MODULES` gains `channel/api_lines.py` (part B) and
  `appserver/chat.py` (part E).
- `tests/integration/test_delivery_reliability.py:936-953` (test 12): `sup._chat_agent` becomes
  `sup._chat_agents`; the test still proves a reopen drops every cached agent.
- `tests/unit/test_chat_budgets.py`: one assertion added (C8); no ceiling raised.
- `tests/integration/test_appserver_api.py:456` (keys at `:420`): `features` joins the documented
  `/me` keys.

Expected to stay green unchanged: `tests/integration/test_runtime_robustness.py:255-290` and `:754`,
`tests/integration/test_john_ask.py:229` and `:501` (`exclude_chats` is kept),
`tests/unit/test_owner_interface.py`. Any other change is listed in the report as deliberate.

**Accepted limits (Evidence):**

- With D1 = A, an owner who never paired Telegram cannot ask from the app (typed 503), and
  forgetting the Telegram connection erases app turns stored on it. Superseded by H1a-2 (D1 = B):
  app and terminal turns live on the local owner connection.
- After a re-pair, a replay of a pre-re-pair `client_id` is a new question once the in-memory
  record is gone (R2).
- D6's count and Telegram's insert are separate transactions: one hour may hold `per_hour + 1`
  questions (R8).
- The in-memory record, the session `POST` rate and the API language map are lost on a restart: a
  stored question is still found by its transport ID; a command reply is given again; the language
  falls back to English.
- `mask_secrets` also hides a legitimate `sha256:` value quoted in a reply.
- A `lan` turn's text is replayed in later packs as the owner's words until APP-4 (D5).
- A message citation's label is the source's name and date, without the chat's name.
- A derived `expired` (an orphan) has `reply: null`, not the apology text.
- The model is not told up front that a turn cannot write; it learns from `UNAVAILABLE_HERE`.

**Out of scope / follow-ups:**

- **H1a-2, an owner without Telegram** (D1 B).
- H1b: the app's confirmations and exact-approval code; widens `TurnLimits.confirm`.
- H1c: commands from the API (R4, the parity test, the `lan` read-only command set); `commands` in
  `features`.
- H2a: the terminal login slot, `/me.interface` and `/me.origin`, `beside_run` retired, the
  no-person flag narrowing `confirm`.
- H2b: the activity line; `activity` in `features`.
- APP-4: the `lan` listener, with D5 as its start condition.
- Owner facts and the skill learner still start with the channel (unchanged).

## Implementer report

Written by the implementer. Nothing here is claimed that was not run; "not verified" marks what
was not.

- **Slice / branch / base → head (the five part commits)**: `slice/h1a-interface-routing`, cut from
  `bf918fb`. Commits in order: A guard `8c04968`, B lines `eb20856`, C limits `4958c86`, D routing
  `9c7aad5`, E routes `46ab344`. A sixth, docs-only commit records this report.
- **Files changed**, per part:
  - **A**: `appserver/server.py` (the guard reads the body: byte count, `body_timeout_s`, disconnect,
    a replayed `receive`), `appserver/auth.py` (`_ERRORS` as `(category, message, reason)` with the 15
    new kinds, `SessionOrigin`, `SessionInfo`, `Sessions.open(interface, origin)`, `Sessions.info`),
    `tests/unit/test_appserver_body_guard.py` (new), `tests/unit/test_appserver_auth.py` (A5).
  - **B**: `channel/api_lines.py` (new: `secret_shaped`, `mask_secrets`, `line_kind`),
    `channel/inbound.py` (`refusal_for`, the old name kept), `tests/unit/test_api_lines.py` (new),
    `tests/policy/test_chat_boundaries.py` (`channel/api_lines.py` in `CHAT_MODULES`).
  - **C**: `agents/chat_state.py` (`TurnLimits`, `TurnState.limits`, `allowed_tools`),
    `agents/chat.py` (`LAN_READ_TOOLS`, `run(limits=)`, no note touch when writes are off),
    `ops/ask_compose.py` (`answer_chat(limits=)`), `agents/chat_tools.py` (`UNAVAILABLE_HERE`,
    `guarded`, `hold_for_owner`, the calendar and `site_add` pre-checks, the
    `settle_calendar_action` backstop), `channel/owner_text.py` (`REASON["unavailable_here"]`),
    `tests/integration/test_turn_limits.py` (new), `tests/unit/test_chat_budgets.py` (one
    assertion), `tests/local/test_chat_local.py` (C9).
  - **D**: `memory/conversation.py` (`Turn.resource_id`, `connection_id`, `interface`; `turn_origin`;
    the transport-ID constants; `unanswered` and `expired_unanswered` with `routed` and `telegram`;
    the `lan` exclusion in `facts_pending` and `learn_turns`), `ops/runtime.py` (the ask section),
    `agents/chat_context.py` (`_channel_text`), `channel/inbound.py` (`_admit_question` counts the
    database first), `tests/integration/test_interface_routing.py` (new),
    `test_delivery_reliability.py` (test 12 uses `_chat_agents`).
  - **E**: `appserver/chat.py` (new: the three routes, `ChatDeps`, `ChatRecords`, `SessionRates`,
    `InterfaceState`, `InterfaceConnection`, the turn JSON), `appserver/api.py` (`FEATURES`, the `/me`
    wrapper, a `chat` parameter, sign-out forgets the rate entry), `appserver/server.py`
    (`create_app(chat=)`), `appserver/__init__.py`, `channel/api_lines.py` (`describe_line`),
    `memory/conversation.py` (`record_interface_question`, `find_transport_message`, `turn_view`,
    `history`, `QuestionCaps`, `QuestionResult`, `TurnView`), `ops/runtime.py` (`interface_connection`,
    `chat_deps`, `_build_app`), `docs/delivery/traceability.toml` (the `H1a` entry only),
    `tests/integration/test_chat_routes.py` (new), `test_appserver_api.py` (`features`),
    `tests/policy/test_appserver_boundaries.py`.
- **Contracts consumed / changes requested**: none changed and none requested. No migration, no
  `pa.core`, `uv.lock` or action-policy change; `OwnerInterface`, `TrustedChannel`, `ErrorCategory`,
  `interface_of`, `APP_CHAT_ID`, `CLI_CHAT_ID` and `approval_mode_for` are read as they are. Four
  deliberate deviations from the brief's wording:
  1. `Supervisor.interface_connection` is public (not `_interface_connection`), because `ChatDeps`
     carries it to the app server; `Supervisor.chat_deps()` builds the deps and `_build_app` uses it.
     `InterfaceState` and `InterfaceConnection` live in `appserver/chat.py`.
  2. `mask_secrets` hides a whole `/approve <id> sha256:<hash> <nonce>` line. Masking only the hash
     left the one-use nonce visible (found by the E15 test), so the approve line is one of three
     shapes: the approve line, a bare `sha256:` + 64 hex, and a `/sites` or `/sources confirm <code>`.
  3. `api_lines.describe_line` returns the router's own refusal sentence with the kind (the G6 reply
     needs it); `line_kind` is a thin wrapper.
  4. `create_app(chat=None)` registers the three routes as an "unwired" set: a question answers `503
     no_ask`, the history is empty and a turn is `404` (the policy suite builds the app with no deps).
- **New `Supervisor` fields and methods**: `_chat_agents` (replaces `_chat_agent`), `_api_languages`
  (a second `TransportLanguages`), `_ask_started`, `_telegram_language` (what `language_for` was;
  `language_for` is now a method that picks the map by interface); methods `interface_connection`,
  `chat_deps`, `_record_unrouted`; constant `INTERFACE_PROVIDER`. `_owner_first` keeps its signature
  and captures `self._channel` once itself. `_deliver`, `_redeliver`, `_settle_answer` and
  `_retry_undelivered` are byte-identical to `bf918fb` (each body extracted from both revisions and
  compared).
- **Commands run** (real tails, on the final tree `46ab344`):

  ```
  uv run ruff check .                          -> All checks passed!                      exit 0
  uv run ruff format --check .                 -> 1145 files already formatted            exit 0
  uv run pyright                               -> 0 errors, 0 warnings, 0 informations    exit 0
  uv run pyright --pythonplatform Windows      -> 0 errors, 0 warnings, 0 informations    exit 0
  uv run pytest tests/unit tests/policy tests/contract -q
                                               -> 1 failed, 8169 passed, 152 skipped in 586.69s   exit 1
  uv run pytest tests/unit/test_cli_prompt.py -q          -> 37 passed, 1 skipped in 22.22s
  uv run pytest tests/integration/test_interface_routing.py tests/integration/test_turn_limits.py
        tests/integration/test_chat_routes.py -q          -> 144 passed in 200.08s            exit 0
  uv run pytest tests/integration -q -k "supervisor or runtime or ask or chat or telegram or appserver or delivery or end_to_end"
                                               -> 2002 passed, 4337 deselected in 3104.36s (0:51:44)   exit 0
  ```

  The one failure of the unit group is `tests/unit/test_cli_prompt.py::test_history_never_keeps_free_text_approvals_or_codes`
  (a terminal key-reading check in a module H1a does not touch): it passed alone and with its whole
  file straight after, and failed once while the machine was loaded. Not an H1a change, but the
  group did not end at exit 0, so it is reported, not hidden.

  Per part, before its commit: A 270 passed (body guard, auth, appserver API, boundaries); B 415
  passed (unit and policy); C 470 passed (budgets, compose, confirmations, edits, task edits, policy)
  and `test_turn_limits.py` 47 passed; D 568 passed (the thirteen files of D's evidence list, 836 s);
  E 218 passed (`test_chat_routes.py` earlier 109, `test_appserver_api.py`, `test_api_lines.py`,
  `test_traceability.py`) and 223 (routes and the two policy files). Measured schema total: 2,000
  of 2,000 (`test_c8_*` and the added assertion in `test_chat_budgets.py` assert it equals 2,000).
- **Acceptance evidence** (item → test):
  - A1 `unit/test_appserver_body_guard.py::test_a1_*` (chunked 16 KiB + 1 gives 413, exactly 16 KiB
    passes, the `Content-Length` refusal, a GET still reaches its route); A2 `test_a2_*`; A3
    `test_a3_*`; A4 `test_a4_*` (every kind, closed categories and reasons, the table equals the
    listed kinds); A5 `unit/test_appserver_auth.py::test_a5_*`.
  - B1 `unit/test_api_lines.py::test_b1_*`; B2 `test_b2_*`; B3 `test_b3_*` and
    `policy/test_chat_boundaries.py`.
  - C1 `integration/test_turn_limits.py::test_c1_*` (every write tool, every `task_update` action,
    `flight_search`, and the unlimited control); C2 `test_c2_*`; C3 `test_c3_*`; C4 `test_c4_*` (a
    whole-database dump and the writer's `total_changes`, clean and tainted, with a control that
    shows the note touch writes without the limit); C5 `test_c5_*`; C6 `test_c6_*`; C7 the four named
    chat suites, unchanged and green; C8 `test_c8_*`; C9
    `local/test_chat_local.py::test_a_lan_turn_asked_to_add_an_event_ends_answered_with_the_not_done_line`,
    **written, collected, not run** (the integration owner's, with the three merge reruns; the gap is
    recorded here and in the ledger entry).
  - D1 to D20 `integration/test_interface_routing.py::test_d1_*` to `test_d20_*` (D16 is two tests:
    the transport-ID shape table through `turn_origin`, the `routed` selection and the
    `facts_pending` / `learn_turns` fragment; D18 is two tests, in the Telegram loop harness); D2 and
    DR1b: `test_delivery_reliability.py` passes with only test 12 changed.
  - E1 `integration/test_chat_routes.py::test_e1_*` (two: injected deps, and the real supervisor
    through `chat_deps`); E2 `test_e2_*`; E3 `test_e3_*`; E4 `test_e4_*`; E5 `test_e5_*` (replay,
    restart, app and terminal, the lan ID, re-pair, two at once); E6 `test_e6_*`; E7 `test_e7_*` (two
    real supervisors, a restart, a `lan` turn that stays read-only); E8 `test_e8_*`; E9 `test_e9_*`;
    E10 `test_e10_*` (order, concurrent last slot); E11 `test_e11_*`; E12 `test_e12_*`; E13
    `test_e13_*` and the no-deps app; E14 `test_e14_*`; E15 `test_e15_*`; E16 `test_e16_*`; E17
    `test_e17_*`; E18 `test_e18_*` and `policy/test_appserver_boundaries.py` (the route table, the
    one write, the injected clock).
- **Failure cases covered / not covered**: duplicate delivery (E5, D18), a crash between storing and
  answering (E7), a foreign or reply-row turn (E8), injected `/approve` and confirm lines (B1, E2,
  E3, E15), stale questions and the per-interface apology (D5 to D7, E9), a channel opening mid-step
  (D11), a held Telegram answer beside app answers (D12), an erased source (D13), `lan` writes
  tainted and clean (C1, C2, E7), caps and their concurrency (E10), a slow, oversized or abandoned
  body (A1 to A3). Not covered, with the reason:
  - C3's owner-added **program** tool is covered by the deny-by-default test (C5) with a fake
    program tool name through the real `guarded`, not by a fake MCP service end to end. The web
    tools are covered end to end with a configured fake search that records any call.
  - C6's `settle_calendar_action` backstop is unreachable by construction (the pre-checks catch the
    case first); it has no direct test.
  - E8's "another owner" is a stored turn of the second owner of the D6 world read through this
    owner's context.
  - "The test fails without the change" was **not** shown item by item: tests were written first for
    A and B, and with the code for C to E. The C4 control, D12 and D17 show tests that bite.
- **Limitations, assumptions, open questions**:
  - The model-facing strings (`UNAVAILABLE_HERE`, the app line in the pack) are not reproven on the
    local model; the three `tests/local/test_chat_local.py` reruns and C9 are the integration owner's
    (lessons, 8 Nov). Not verified.
  - Activity lines (none holds text): a `lan` refusal is the existing activity callback's `(tool,
    "unavailable_here")`; a G6 reply writes none; a dropped result is `chat interface_dropped`; an
    unjoined turn is `chat interface_unknown`.
  - `/me.features` lists `chat` after one worker-thread read of `interface_connection`; a missing or
    paused Telegram connection removes it.
  - The E7 restart test sets `run_shutdown_grace_s` to 1 on its rig, because the first supervisor
    stops with a model call open.
  - No Playwright test was in the selections I ran. The H4a, H5a part A and APP-5 paths were not
    touched; `forget_all` is untouched.

### Review fixes

Fix round after the blind, edge, acceptance and security reviews. New commit `27d0031` (head of
the branch with the report commit below it); the five part commits are unchanged.

1. **The `lan` write through the chats search.** `search(scope="chats")` touched the notes it showed
   whenever edits were on, without asking the turn's limits. Both note touches now go through one
   helper, `chat_tools.touch_notes(env, ctx, state, ids)`, which checks `edits_enabled` and
   `limits.writes`; `ChatAgent._touch_rendered_notes` calls it too. A policy test
   (`test_notes_are_touched_from_one_helper_that_checks_the_turns_limits`) pins that every
   `<x>.notes.touch(...)` in `src/pa` is inside that helper. An integration test
   (`test_c4_a_lan_search_of_the_chats_returning_notes_writes_nothing`) runs a `lan` turn whose model
   calls `search(scope="chats")` over a seeded digest note: the whole-database dump and the writer's
   `total_changes` are unchanged, and the same turn without the limit does change them.
   **Re-check of the other allowed tools:** I read the bodies and ran them under the same dump
   check. `calendar_read` reads through `AgendaReader` (readers only). `skill` view reads the
   shipped skill table, `get_chat_skill` and, for an owner-added program, `view_server`: no writer.
   `search` scopes `messages`, `memory`, `tasks` and `sites` read through `EvidenceRetriever`,
   `AskRetrieval`, `_open_tasks` and `ReferenceReader`; the only `writer` in the retrieval module is
   `rebuild`, which search never calls. Found: no other write. Tests
   `test_c4_every_other_allowed_tool_also_leaves_the_database_unchanged` (memory, messages, tasks,
   sites, calendar_read, skill view) show an unchanged dump and `total_changes` for each.
2. **A terminal session with `lan` origin.** `Sessions.open(interface=TERMINAL, origin=LAN)` raises
   `ValueError`, and `_post` answers `403 origin` for such a session if one is ever forged. Test
   `test_fix2_a_terminal_session_with_lan_origin_is_refused_by_both_layers` (the second layer is
   shown with a patched `Sessions.info`).
3. **A `PaError` from the store.** `post_message` maps it to a typed 503: `connection_moved` ("The
   Telegram connection just changed. Send it again.") when the category is `source_unavailable` (the
   control connection is gone), `store_busy` otherwise. Tests: a connection that vanishes between
   the lookup and the store, and a store that refuses with another category.
4. **No replay record for a secret-shaped line.** `records.put` is skipped when `secret_shaped(text)`;
   a terminal `/approve` leaves no digest and its replay answers fresh (`repeated: false`). Test
   `test_fix4_*`.
5. **Citation labels** go through `mask_secrets`. Test `test_e16_a_label_that_holds_a_secret_shape_is_masked`
   (a note holding a `sha256:` shape and a confirmation code reads `keep [hidden] and [hidden] somewhere`).
6. **Replay while Telegram is paused.** A stored question's replay uses the record's turn ID and
   `turn_view` before it needs a connection, so it answers `202`, `repeated: true` while the
   connection is paused; a new question still gets `telegram_paused`. Test `test_fix6_*`. Limit:
   with the memory empty (a restart) and the connection paused, the log lookup has no connection to
   search, so the replay then gets the 503; the record covers the common case.
7. **Masking variants.** The `/approve`, `/sites confirm` and `/sources confirm` words match in any
   case with any whitespace between the parts (a tab, a newline, a no-break space), the nonce may
   follow any whitespace, and the confirm code's two halves may be split by any whitespace. Both
   `secret_shaped` and `mask_secrets` use the same scan. Parametrised unit test
   `test_b1_echoed_variants_are_masked_whole_and_the_two_functions_agree`. The cost: a newline right
   after a hash makes the next word read as the nonce and be masked too (over-masking, never a leak).
8. **Docs.** The `ChatRecords` docstring now says the record only saves a read and the database
   transaction of `record_interface_question` enforces idempotency. The brief's B1 and B3 and the
   B3 test say three shapes: the whole `/approve` line, a bare hash, the confirm codes.
9. **Tests the reviews marked weak or missing**:
   - E16: `test_e16_citations_keep_order_and_labels_show_no_phone_number_or_address` seeds a source
     whose chat and sender are a phone number and another whose are an email address; the labels
     are `Demo chat, <date>` and neither value is in any response. **What forgetting a note does:**
     migration 030's trigger erases every reply that cited it, so after the forget that turn reads
     `erased` with `reply: null`; the "note gone, the other two remain" case is shown by
     `test_e16_a_citation_whose_source_no_longer_exists_is_left_out_in_order` (a reply citing a
     source that does not exist) and by a second reply that cites only the two sources and keeps both.
   - C6: `test_c6_the_settle_backstop_never_creates_a_confirmation_without_a_way_to_show_it` calls
     `settle_calendar_action` with `confirm=False` on an `awaiting_approval` action and gets
     `UNAVAILABLE_HERE`, no confirmation and the record line.
   - A2: `test_a2_a_body_that_trickles_inside_the_timeout_and_never_completes_is_408`.
   - `test_fix9_a_replay_of_an_erased_question_is_400_forgotten` (a real `erase_event_body`).
   - `test_fix9_the_replay_record_lives_exactly_24_hours` (present at 23:59:59, gone at 24:00:00).
   - `test_fix9_the_queue_refuses_at_five_waiting_and_accepts_at_four`.

Commands run (one group at a time, real tails):

```
new and changed files (api_lines, body guard, auth, chat boundaries, turn limits, chat routes)
                                             -> 407 passed in 95.03s
uv run ruff check .                          -> All checks passed!                      exit 0
uv run ruff format --check .                 -> 1145 files already formatted            exit 0
uv run pyright                               -> 0 errors, 0 warnings, 0 informations    exit 0
uv run pytest tests/unit tests/policy -q     -> 7122 passed, 140 skipped in 274.76s     exit 0
uv run pytest tests/integration -q -k "chat or appserver or turn_limits or interface_routing or delivery"
                                             -> 1149 passed, 5208 deselected in 774.75s  exit 0
uv run pytest tests/unit/test_cli_prompt.py -q  -> 37 passed, 1 skipped in 20.46s       exit 0
```

The contract group and the Windows pyright were skipped this round, as asked. Deferred as listed by
the integration owner: terminal expiry (H2a), the body cap against multibyte text (H2a), a stale
control connection after a re-pair (H1a-2), `lan` text in later packs (APP-4), uncapped history label
queries, the two "no ask" representations.

## Review

- **Verdict:** approve, after one fix round (`27d0031`) and a re-review of it.
  - On `55dcfb7`, acceptance and security approved, and blind and edge asked for changes.
- **Main finding (blind, confirmed by the orchestrator):** a `lan` turn wrote note `last_used_at`.
  `search(scope="chats")` called `notes.touch` without checking `limits.writes`. The security
  review missed it.
  - Both touches now go through `chat_tools.touch_notes`, which checks `edits_enabled` and
    `limits.writes`.
  - A policy test keeps every `notes.touch` call inside that helper.
  - A database-dump test runs every `lan`-allowed tool and finds no change.
- **Other fixes in `27d0031`:**
  - a terminal session with `lan` origin is refused in `Sessions.open` and `_post`;
  - a `PaError` from the store gives a typed 503;
  - a secret-shaped line keeps no replay record;
  - citation labels are masked;
  - a replay while Telegram is paused gives `202 repeated`;
  - the masking matches in any case and with any whitespace;
  - the weak tests were replaced (E16, C6, A2, `400 forgotten`, the TTL boundary, the queue at 5
    and 6).
- **Deferred:**
  - terminal expiry of 12 h idle and 24 h total (S10) goes to H2a;
  - the 16 KiB body cap against 4,096 multibyte characters goes to H2a's client and a contract
    note;
  - a stale control connection on a Telegram turn after a re-pair goes to H1a-2;
  - the `lan` text in packs and the owner's-own-words validators is an APP-4 start condition,
    recorded in AD-38 S5;
  - the policy test for note touches matches only `<x>.notes.touch(` (defence in depth; the dump
    test is the evidence);
  - `view_server` and the retrieval read paths are to be traced at APP-4;
  - the label queries on history are uncapped.
- **Automated security review after merge (29 Nov 2026).** Items 1 and 2 are fixed by the orchestrator:
  `_owner_label` cleans, then masks, then clips, with a route test whose hash straddles the clip, a
  mutation check and a zero-width split case; the approve shape also hides a nonce joined by
  punctuation. Item 3 stays a named follow-up.
  1. **Mask before clipping (real, fix first).** `appserver/chat.py` `_label` clips a note,
     title or predicate with `clean_line(..., MAX_LABEL)` before `mask_secrets`. A hash cut below
     64 hex digits, or a code split by the clip, is no longer recognised, so part of it is served.
     Fix: `clean_line(mask_secrets(text), MAX_LABEL)`, with a test for a hash that straddles the
     clip.
  2. **The masker and the router can disagree on whitespace.** `api_lines._words_end` accepts any
     whitespace, newlines included, while the router accepts one space. Over-masking is harmless,
     but once `/approve <id> sha256:` is seen the masker should hide the rest of the line, so no
     nonce variant falls outside the span. Tie the span to the router's own parse.
  3. **No replay record for secret-shaped lines.** This was chosen on purpose in the fix round, so
     that no digest of the nonce stays in memory. A replayed terminal `/approve` is evaluated
     again, and that is safe today because H1a executes no command from the API. When command
     execution reaches the API, key the replay record on a value that does not derive from the
     nonce, or rely on the one-use nonce being consumed atomically.
- **Verified vs assumed:**
  - Reviewers ran the targeted files only, because the machine was shared.
  - The implementer ran:
    - unit and policy, `7122 passed`;
    - integration, `-k "chat or appserver or turn_limits or interface_routing or delivery"`,
      `1149 passed`;
    - ruff, format and pyright clean.
  - C9 and the three `test_chat_local.py` runs are not run yet. They need the owner's GPU.

## Integration (orchestrator)

- Merged as commit `9957f7e` on `integration/teacher-improvements`; fast checks on the tip:
  `ruff check` clean, the H1a, trail and chat policy files `322 passed`. The full gate is pending.
- Checks on the integrated commit (incl. `-m local_model`, three runs of `test_chat_local.py`, C9):
- Ledger updated (`docs/delivery/status.md`): human minutes, AI elapsed, GPU time, provider waits
