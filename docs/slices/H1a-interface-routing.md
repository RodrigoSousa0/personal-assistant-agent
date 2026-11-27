# Slice H1a — interface routing and the chat routes (AD-38)

## Brief

| Field | Value |
|---|---|
| Package / tasks | AD-38 section 3, row H1a ([AD-38](../decisions/AD-38-one-harness-three-interfaces.md): seam table of section 1, rules R1 to R3, R6 and R7, the H0 clarifications, the security review S1 to S12 and its re-check N1 to N8). The frozen contract: [APP-api-v1.md](APP-api-v1.md), "AD-38 additions" (`POST /api/v1/chat/messages`, `GET /api/v1/chat/turns/{turn_id}`, `GET /api/v1/chat/turns`, the guard's S9 changes, "Server notes for H1a"). APP-5 review gaps G1 (`/me.features`) and G6 (a `/` line before H1c), handed to this brief by the integration owner on 27 Nov ([APP-5](APP-5-studio-on-the-harness.md) section 1.5). Also AD-30 sections 5.2, 11.1 and 12.2 (direct calendar writes, taint, button tokens) and AD-36 section 3 (the app acts as `cli`) |
| Human owner / reviewer | Rodrigo (integration owner; AD-38 section 3 gives the harness side and the `pa.appserver` routes to the orchestrator). Three-layer review (blind, edge, acceptance) plus a **security review** (required by AD-38 section 3: owner identity, the effects path, the `lan` rule, secrets in requests and responses) |
| Base commit | `d8948a3` (`integration/teacher-improvements` with TV2-a merged), merged into this brief's branch. Every line number below is from `d8948a3`. The brief was first written on `588f297`, whose code equals `b1156a2`; TV2-a changed only `chat_tools.py`, `inbound.py`, `owner_router.py`, `owner_text.py` and `cli/views.py` among the files cited, and those citations were re-checked on `d8948a3` |
| Branch | `slice/h1a-interface-routing`, cut from `integration/teacher-improvements` at `d8948a3` or a later tip (TV2-a merged; start condition met) |
| Mode | fixture only. Starlette `TestClient` or httpx ASGI transport, `FakeChannel` / `FakeOwnerChannel`, `VirtualClock`, offline `FunctionModel` / `TestModel`; no live account, no model, no GPU |

**Decisions.** Rodrigo decided D1, D2 and D4 to D7 on 27 Nov 2026, each as the brief recommended
(**Decisions** below). D3 follows from the contract. Nothing is left open for the slice.

**Start condition (met, 27 Nov 2026).**

1. **TV2-a is merged** into `integration/teacher-improvements` at `d8948a3`, which includes its
   review fixes (`6b3f019`). This brief's branch merged `d8948a3`, and the citations below were
   re-checked there. H1a and TV2-a share three source files; TV2-a's parts are final:
   - `src/pa/agents/chat_tools.py`: TV2-a rewrote the `task_update` actions. Its held paths all
     reach `hold_for_owner` (`:502-514`). A held task change goes through
     `hold_for_owner(deps, _held_task(...))` (`:1424`), and `_held_task` returns `_held_step` for
     `step_done` (`:1342-1343`, `_held_step` at `:1303`). Held note changes use `:1806` and held
     task creation `:1015`. No path appends to `state.edits` except `hold_for_owner`, and the only
     `ConfirmationRequest` is still at `:702`. So H1a's three `confirm` checks (design 7) cover
     every TV2-a path. H1a edits `guarded`, `hold_for_owner`, the calendar tools' propose step and
     `site_add` (`:1962-1991`).
   - `src/pa/channel/inbound.py`: TV2-a edited only `HELP_TEXT` (`:185`). H1a edits
     `_admit_question` (`:564-571`, D6) and exposes `_refusal_for` (`:718-722`).
   - `src/pa/channel/owner_text.py`: TV2-a added labels. H1a adds one key to `REASON` (English
     table at `:1164`, Portuguese below it).

   TV2-a's results H1a builds on, all measured on `d8948a3`:
   - The tool-schema total is **2,000 of 2,000** (1,967 before TV2-a).
   - The router's new commands, all `ObligationDecisionKind` values (`owner_router.py:83-95`,
     grammar `:105-146`), are answered by G6 like every other command: `/due`, `/rename`,
     `/remind`, `/wait` (with or without `until`), `/resume #<id>`, `/step` and `/plan`.
   - `_is_malformed_command` moved to `owner_router.py:546-554`.
2. **The orchestrator's commits are on the branch:** the decisions are recorded in this brief, and
   the eight contract notes are folded into `APP-api-v1.md` ("Added by H1a's brief (27 Nov 2026)",
   under Chat).
3. **Checked against the other open work.** MEM-1, TV2-a, TV2-b, DR1a-2, DR1b, DR1c, DR1d and the
   APP-2 screens are merged into the base. APP-5 edits only `app/` (Andrei's). Two briefs merged
   since, but whose slices have not run, share one file each with H1a, and in each case the second
   slice to merge resolves one hunk:
   - **H4a** adds `LABELS` keys to `channel/owner_text.py`, while H1a adds a `REASON` key. H4a's
     D7 trail route, which the orchestrator adds after H4a, will touch `appserver/api.py`'s route
     table.
   - **H5a** changes `ConversationLog.forget_all` in `memory/conversation.py`, while H1a changes
     `Turn`, the readers and the new methods.

   No other open work touches `ops/runtime.py`, `agents/chat_context.py` or `appserver/`. H1b, H1c
   and H2a start after H1a and build on its files (`appserver/chat.py`, `auth.py`, the turn limits).

**Traceability.** The `H1a` entry exists in `docs/delivery/traceability.toml` (status
`not_started`, decision AD-38), and the follow-up `H1a-2` entry (`not_started`) was added with the
decisions. The slice edits only the `H1a` entry.

**Why (verified on `d8948a3`).** The seams of AD-38 section 1, traced in today's code. The line
numbers AD-38 cites were from an earlier commit; these are current.

1. **Which questions the supervisor answers.**
   - `_fresh_questions` (`src/pa/ops/runtime.py:2201-2206`) calls
     `ConversationLog.unanswered(..., exclude_chats=(CLI_CHAT_ID,))`; `_answer_expired`
     (`:2420-2457`) calls `expired_unanswered(..., exclude_chats=(CLI_CHAT_ID,))` (`:2433`).
   - `unanswered` and `expired_unanswered` (`src/pa/memory/conversation.py:736-769`, `:771-804`)
     can only exclude resources, by a `NOT EXISTS` on `source_events.resource_id`. An app turn
     (`APP_CHAT_ID`) would be selected and answered as a Telegram turn; a terminal turn routed to
     the supervisor would never be selected.
   - `Turn` (`conversation.py:125-140`) has no resource or connection field, so no caller can tell
     an interface apart (H0 clarification 2).
2. **Where a reply goes.** `_answer` (`runtime.py:2459-2538`) starts Telegram typing
   (`:2463`, `:2471-2473`), records the reply, then sends through the Telegram outbox: the reply
   (`_deliver`, `:2518-2525`), the private one-use line (`:2526-2534`), confirmation cards
   (`_show_confirmations`, `:2535`, built at `:2633-2657`) and held edits (`_show_edits`, `:2536`,
   `:2659-2690`). `_answer_expired` stores the apology for every expired turn and sends one
   Telegram message (`:2456-2457`). There is no route for a reply asked from the app.
3. **The ask path needs a paired channel.**
   - The ask task starts only in `_start_channel_tasks` (`runtime.py:1222-1240`, `:1231-1232`),
     which runs when a channel is open (`_serve`, `:1376-1384`, which otherwise notes "waiting for
     the owner channel", or `_open_channel_step`, `:1196-1220`, once one opens).
   - `_ask_step` calls `_need(self._channel)` (`:2262`); `_owner_first` returns without a channel
     (`:2214`), so background work never yields to a waiting non-Telegram question.
   - `record_owner_message` needs a live control connection: `_owner_event` refuses
     `source_unavailable` without one (`conversation.py:332-334`), and
     `EventRepository._require_live_connection` refuses a connection that is not `active` or whose
     generation moved (`src/pa/db/repositories.py:625-641`). The event is stored on that connection
     with the chat ID as its resource (`conversation.py:337-347`).
4. **Two agent constructions; tools take the chat ID at construction.**
   - The supervisor builds one `ChatAgent` from the Telegram adapter (`_chat_agent_for`,
     `runtime.py:2874-2894`: `control_connection_id=adapter.connection_id`,
     `control_chat_id=adapter.chat_id`, `:2888-2889`), cached in `_chat_agent` (`:946`), dropped on
     a reopen (`:1301`).
   - The terminal builds its own (`CliAsk._chat_agent`, `src/pa/cli/ask.py:175-191`, bound to
     `CLI_CHAT_ID` at `:186`) and stores its turns on the Telegram control connection
     (`:202-209`; module text `:9-13`).
   - `ChatEnv` holds both IDs (`src/pa/agents/chat_tools.py:187-188`, passed to the command handler
     at `:226-231`). They are read at `:779` and `:863-864` (calendar intent keys), `:1025-1026`
     and `:1034-1035` (an owner-authored task's evidence: connection and resource), `:1937` (the
     own-chat pause refusal), `:1978` (`SitesCaller`), `src/pa/agents/chat_flights.py:141-142` and
     `src/pa/memory/travel_preferences.py:157-171` (preference facts' evidence).
5. **What the model is told.** `ChatContextReader._channel_text`
   (`src/pa/agents/chat_context.py:653-674`) special-cases only `CLI_CHAT_ID`; every other turn is
   named by its connection's provider (`:672`). An app turn stored on the Telegram connection would
   be told "Telegram (connected)".
6. **Reply language.** `language_for` (`runtime.py:950`) is bound to the channel's
   `TransportLanguages` map in `_bind_language` (`:1315-1322`); `_answer_expired` reads the
   channel's map directly (`:2441-2446`). An app or terminal turn has no entry.
7. **The API.** `api_routes` registers the nine reads and the two session writes only
   (`src/pa/appserver/api.py:121-127`). The guard caps bodies by `Content-Length` only
   (`src/pa/appserver/server.py:172-178`), so a chunked body is not capped and a slow body is not
   timed out (S9); only `sign_in` counts streamed bytes (`api.py:100-106`). `Sessions`
   (`src/pa/appserver/auth.py:265-303`) keeps no interface or origin. `views.me`
   (`src/pa/appserver/views.py:191-208`) has no `features`.
8. **Where an origin could be stored.** `conversation_turns` forbids a plan on an owner row
   (`src/pa/db/migrations/025_conversation_turns.sql:42`:
   `CHECK (role = 'assistant' OR (cited_json IS NULL AND plan_json IS NULL))`), so the `lan` origin
   of N1 cannot go in the owner turn's `plan_json` without a migration (D2).
9. **The hourly cap.** The Telegram loop admits questions from an in-memory deque
   (`src/pa/channel/inbound.py:564-571`); `CliAsk._admit` counts the database
   (`owner_questions_since`, `conversation.py:806-815`; `cli/ask.py:262-266`). The contract says the
   cap is "shared by all three interfaces through the database" (D6).
10. **A terminal question beside `john run`.** With the hosted model, `CliAsk` answers while the
    supervisor runs (`beside_run`, `cli/ask.py:93-97`, `:142`; retired only by H2a). Its turn sits
    unanswered in the log for the length of its model call. Today `exclude_chats=(CLI_CHAT_ID,)`
    keeps the supervisor away from it (`tests/integration/test_runtime_robustness.py:754-779`). If
    H1a simply selected every terminal turn, two model users would answer one question and run its
    tools twice.

**Goal (one sentence):** an owner question from the app (and, through the same path, from the
terminal in H2a) is stored as an owner turn with its interface's resource, answered in order by
the supervisor's one chat agent configuration with the turn's own chat ID, and read back by the
asking interface — never sent to Telegram, apologised for only where it was asked, named to the
model by its interface, answered in the transport's language, never writing from a `lan` session —
with the chat routes in `pa.appserver` exactly as frozen, `Turn.interface`, `/me.features` and the
guard's body cap and body-read timeout.

**Allowed paths:**

- `src/pa/ops/runtime.py`, **these `Supervisor` parts only**:
  - `__init__`: new fields for the per-turn agents (`_chat_agents`, replacing `_chat_agent`), the
    API's language map and an ask-task-started flag. Name each in the report.
  - `_serve` and `_start_channel_tasks`: where the ask task starts (design 3); the ask line of the
    "waiting for the owner channel" notes.
  - `_open_channel_step`: the `health.clear("ask")` line only.
  - `_reopen_channel`: the one cache line (`self._chat_agent = None` becomes clearing
    `_chat_agents`). Nothing else in it.
  - `_bind_language` and `language_for` (design 6).
  - `_build_app`: the chat dependencies (design 9).
  - The ask section: `_fresh_questions`, `_owner_first`, `_ask_step`, `_answer_expired`, `_answer`,
    `_compose`, `_chat_turn`, `_chat_agent_for`, and one new method, `_interface_connection` (D1).
  - **Not** `_deliver`, `_redeliver`, `_settle_answer` or `_retry_undelivered` (DR1b's): their
    bodies stay byte-identical; only their call sites may be gated on a Telegram turn or an open
    channel. Not `open_runtime_store` or `take_instance_lock` (DR1c).
- `src/pa/memory/conversation.py`: `Turn` (two optional fields and the `interface` property),
  `_turn`, the interface selection on `unanswered` and `expired_unanswered`, the transport-ID
  constants and predicates, and the new methods of design 1 and 9 (`record_interface_question`,
  `find_transport_message`, `turn_view`, `history`, the cap counts). The `lan` exclusion in
  `facts_pending` and `learn_turns`. **Not** `interface_of`, `APP_CHAT_ID`, `CLI_CHAT_ID` (H0's) or
  the erasure methods.
- `src/pa/agents/chat_state.py`: `TurnLimits` and the `TurnState.limits` field.
- `src/pa/agents/chat.py`: the `limits` parameter of `ChatAgent.run`, passed into `TurnState`.
- `src/pa/ops/ask_compose.py`: the `limits` parameter of `answer_chat`.
- `src/pa/agents/chat_tools.py`: `guarded`, `hold_for_owner`, `settle_calendar_action` (a
  backstop only), the propose step of `calendar_create`, `calendar_move` and `calendar_delete`,
  `site_add`, and one constant (`UNAVAILABLE_HERE`). **No** change to `_SPEC`, a tool's name,
  description, signature or schema (design 13).
- `src/pa/agents/chat_context.py`: `_channel_text` only.
- `src/pa/channel/owner_text.py`: one `REASON` key, `unavailable_here`, in the English and the
  Portuguese table.
- `src/pa/channel/inbound.py`: `_admit_question` (D6), and a public name for `_refusal_for` so the
  API can give the router's own refusal sentence (G6).
- `src/pa/channel/api_lines.py` (new): the secret-shape check and mask, and the line kind
  (question, command, exact approve) read through `OwnerRouter`.
- `src/pa/appserver/chat.py` (new): the three chat routes, the in-memory replay record, the
  per-session `POST` rate.
- `src/pa/appserver/api.py` (registering the chat routes, `features` on `/me`),
  `src/pa/appserver/server.py` (the guard's body cap and body timeout; `create_app` parameters),
  `src/pa/appserver/auth.py` (`Sessions` keeps an interface and an origin; no login-slot change),
  `src/pa/appserver/__init__.py` (its docstring, which says "read-only").
- Tests: new `tests/integration/test_chat_routes.py`, `tests/integration/test_interface_routing.py`,
  `tests/integration/test_turn_limits.py`, `tests/unit/test_api_lines.py`,
  `tests/unit/test_appserver_body_guard.py`; the deliberate changes listed under **Existing tests
  to change on purpose**.
- `docs/delivery/traceability.toml` (the `H1a` entry) and this brief's report sections.

**Frozen contracts consumed:**

- `docs/slices/APP-api-v1.md`, "AD-38 additions" as frozen at `b1156a2`, with this brief's eight
  notes folded in under Chat ("Added by H1a's brief (27 Nov 2026)").
- `pa.core`: `OwnerInterface` (`telegram`, `terminal`, `app`), `TrustedChannel` (the app and the
  terminal act as `cli`; the supervisor answers under `OWNER_CHAT`), `ErrorCategory` values,
  `OwnerCommandKind`. No new value.
- `pa.memory.conversation`: `APP_CHAT_ID`, `CLI_CHAT_ID`, `interface_of` (exact match; anything
  else is Telegram), `MAX_TURN_CHARS`.
- `pa.actions.policy.approval_mode_for` (read, never changed): how an owner-chat calendar write
  is approved.
- DR1b: the held-answer queue (`_undelivered`), its 60-minute cap (`HELD_MAX_AGE`), `unknown` never
  retried, holds that spend no attempt.
- The schema: no migration (verified in **Orchestrator contract**).

**Forbidden in this slice:**

- Any migration, `pa.core` change, `uv.lock` change, action-policy change (`actions/policy.py`,
  `actions/approvals.py`, `actions/proposals.py`).
- Any Telegram send (reply, private line, card, held edit, typing, apology) for a terminal or app
  turn.
- A new tool, a new tool parameter, or any change to a tool's description or the template
  `john.agent.md`.
- The routes and pieces of later slices: confirmations and approvals (H1b), running commands from
  the API and the `lan` command set (H1c), the terminal login slot, `/me.interface` and
  `/me.origin` and `beside_run` (H2a), the activity line (H2b; `activity` stays `null`).
- `src/pa/cli/ask.py`, `src/pa/cli/lazy_ask.py` (H2a), `src/pa/app.py`.
- Routing or checking the owner's words: the line kind comes from the router's grammar, the
  secret shapes are structural tokens (S5), nothing else reads text.
- Live calls, the real model, the GPU.

**Orchestrator contract (done before the slice, 27 Nov 2026).** No core type, migration, `uv.lock`
or policy change with the decisions taken. Checked, because the contract says "no migration":

- **Idempotency records** for stored questions are the conversation itself: a question's transport
  message ID (`app:<client_id>`, `terminal:<client_id>`) is stored in
  `conversation_turns.provider_message_id` and its text hash in `source_events.content_hash`.
  Refusals (a cap, a G6 command reply) are kept in memory for 24 hours (design 9.3). No table.
- **The caps** are counts over `conversation_turns` joined to `source_events.resource_id`, done
  inside the writer transaction that stores the turn (design 9.5). No table.
- **The `lan` origin** is carried by the transport message ID (`app:lan:<client_id>`, D2), written
  by the server from the session. No column. (The owner turn's `plan_json` cannot hold it:
  migration 025 line 42.)
- **The language** of an app or terminal turn is kept in memory by transport message ID, like
  Telegram's (design 6). No column.
- **The control connection** is the Telegram control connection (D1 = A). The dedicated local
  connection, which would need a core constant and changes to connection listings, is the
  follow-up H1a-2 (see D1).

The contract notes below are folded into `docs/slices/APP-api-v1.md`, under Chat, as "Added by
H1a's brief (27 Nov 2026)" (the integration owner allowed the edit for these notes only). Each is
additive or server-internal; the app relies on notes 1, 2 and 6:

1. **`/me.features` (G1).** `GET /api/v1/me` gains `"features": [...]`: the AD-38 capabilities this
   server serves now, from the closed set `chat`, `commands`, `confirmations`, `approvals`,
   `activity`, in that order. Written by code from the route groups the server registered (design
   10), not owner information. H1a lists `chat` when a question would be accepted (the chat routes
   are registered, the ask path is wired and a control connection resolves, D1); later slices
   append. The app treats an absent `features` as "probe" (APP-5 section 2.1).
2. **A `/` line before H1c (G6, decided by the integration owner on 27 Nov).** Until H1c serves
   commands, a line the owner router reads as a command (it starts with `/`, or its first visible
   character is a slash) answers `200 {"kind": "command", "executed": false, ...}` with the
   router's unknown-or-unavailable reply and is never stored as a question. The secret-shape check
   (step 5) runs before it; only an app session's exact `/approve` line is refused earlier, by
   step 4, as the contract already orders. Categories: D7.
3. **A `lan` session's transport message ID** is `app:lan:<client_id>` (D2). Server-internal: no
   response carries a transport message ID.
4. **A secret-shaped line leaves no replay record (D4).** A replay of a line refused by step 4 or
   step 5 is refused again, fresh, with `"repeated": false`. S5 ("nothing is stored") wins over
   S7's replay rule for these lines only.
5. **Secret shapes are masked on every read.** The question and reply text of
   `GET /api/v1/chat/turns/{turn_id}` and `GET /api/v1/chat/turns` pass the same structural check
   as step 5, and each match is replaced by the fixed `[hidden]`. A Telegram turn may hold an
   `/approve` line inside other text, which the router stores as a question; "never in any
   response" requires the mask.
6. **A question when no control connection resolves** (D1 A) is `503 source_unavailable` with a
   fixed sentence ("Pair Telegram first: john onboard telegram."), nothing stored. So is a question
   when the ask path is not wired (a fixture run without `RuntimeParts.ask`). The three chat routes
   are always registered; only `features` tells the app whether asking works.
7. **A stored question's replay lasts as long as its turn**, not only 24 hours: the transport
   message ID is unique in the log, so a replay after a restart or a day still returns the same
   `turn_id` with `"repeated": true`.
8. **The in-memory replay record is keyed by the transport message ID**, which embeds the
   interface (N8) and, for the app, the origin.

**Design, fixed:**

1. **`Turn.interface` and the joined reads (`conversation.py`).**
   - `Turn` gains `resource_id: str | None = None` and `connection_id: str | None = None`, filled
     by readers that join `source_events` on `(owner_id, event_id)`, and a property
     `interface -> OwnerInterface | None` (`interface_of(resource_id)`, `None` when the reader did
     not join). Every owner turn has an event (migration 025, `CHECK ((role = 'owner') = (event_id
     IS NOT NULL))` and its foreign key), so an inner join loses no owner turn.
   - Readers that join: `unanswered`, `expired_unanswered`, and the new `find_transport_message`,
     `turn_view` and `history`. Others are unchanged.
   - Transport-ID constants and one predicate, used by Python and by SQL fragments built from the
     same constants:
     - `API_APP_PREFIX = "app:"`, `API_TERMINAL_PREFIX = "terminal:"`, `LAN_APP_PREFIX = "app:lan:"`;
     - `turn_origin(turn) -> "loopback" | "lan" | None`: `None` for a Telegram turn; for an app turn,
       `loopback` **only** when the transport ID is `app:` followed by a 36-character lowercase
       UUID, otherwise `lan` (fail closed: an unknown shape never writes); a terminal turn is
       `loopback` (H2a's terminal sessions are loopback only).
   - **The supervisor's queue.** `unanswered` and `expired_unanswered` gain a keyword
     `routed: bool = False` and `telegram: bool = True`. With `routed=True` a turn is selected when
     its resource is the app's (`APP_CHAT_ID`); or the terminal's (`CLI_CHAT_ID`) **and** its
     transport ID starts with `terminal:` (stored through the API); or any other resource (Telegram)
     while `telegram` is true. A `CLI_CHAT_ID` turn with any other transport ID (`cli_<hex>`, stored
     by the in-process `CliAsk`) is never selected: that process answers or settles it itself (Why
     10). `exclude_chats` stays for its existing callers.
2. **The supervisor's queue in `runtime.py`.**
   - `_fresh_questions(deps, limit)` calls `unanswered(..., routed=True, telegram=self._channel is
     not None)`. Oldest first by `seq`, across interfaces: app and terminal questions join the one
     owner-first queue (R3).
   - `_owner_first` drops its channel condition (`:2214`): a waiting app question makes triage and
     preparation yield exactly as a Telegram one does.
   - The background passes that call `_fresh_questions` (owner facts, skill learner, skill work)
     yield to app questions through the same call; nothing else changes in them.
3. **The ask step without a channel (what moves).**
   - The ask task is started once, from `_serve`, whenever `self._ask is not None`, with or without
     a channel. `_start_channel_tasks` no longer starts it (it still starts the outbox, briefing,
     preparation, owner facts, the skill learner, skill work, workflow offers, the poller and the
     probe, unchanged). A flag makes a second start impossible, so a channel that opens later never
     adds a second ask loop (item 9).
   - `_serve` keeps the "waiting for the owner channel" note for preparation and drops it for ask;
     `_open_channel_step` drops its `health.clear("ask")`.
   - `_ask_step`: `channel = self._channel` (may be `None`). The recovery fence is unchanged. Then,
     in order:
     1. `if channel is not None: await self._retry_undelivered(channel)` — DR1b's call, unchanged,
        and only ever over Telegram answers;
     2. `await self._answer_expired(deps, channel)` (design 4);
     3. the oldest routed question (`_fresh_questions(deps, 1)`), answered by `_answer(deps,
        channel, turn)`. A Telegram turn is selected only while a channel is open, and is answered
        through the channel the step captured, as today (`_need(channel)` stays for that branch).
   - **DR1b's guarantees stay:** `_deliver`, `_redeliver`, `_settle_answer` and
     `_retry_undelivered` are byte-identical; `_undelivered` only ever holds a Telegram answer
     (an app or terminal reply is never an outbox action); the 60-minute cap, holds that spend no
     attempt, and `unknown` never retried are untouched. A reopen to another chat still drops the
     queue (`_reopen_channel`, unchanged apart from the cache line).
4. **Answering by interface (R2).**
   - `_answer(deps, channel, turn)`: for a Telegram turn, exactly today's path (typing, record, the
     erased-source check, `_deliver` of the reply, the private line, `_show_confirmations`,
     `_show_edits`). For an app or terminal turn: no typing; record the reply; the same
     `live_cited` check (an erased source erases the stored reply); nothing is sent. The turn limits
     (design 7) make the result carry no confirmation, no held edit and no private line for such a
     turn; if one ever appears, it is dropped, counted in a `chat interface_dropped` activity line
     with no content, and never sent (item 14 pins that it does not happen).
     `self._facts_wake.set()` as today.
   - `_answer_expired(deps, channel)`: `expired_unanswered(..., routed=True, telegram=channel is not
     None)`, then the turns are split by interface:
     - Telegram turns: as today — one apology in the transport language of the newest turn, the
       replies stored first, one `_deliver` (`:2441-2457`). With no channel they are not selected,
       so no apology is stored that nobody is sent; they get theirs when a channel opens (within
       `EXPIRED_REPLY_WINDOW`, one day).
     - App and terminal turns: each gets the apology stored as its reply (`plan={"outcome":
       "expired"}`), in **its own** transport language (`language_for(turn)`), and nothing is sent
       anywhere. The app reads it as state `expired`.
5. **One agent configuration, the turn's chat ID and connection (R1).**
   - `_chat_agent_for(deps, parts, turn)` builds the agent with `parts.agent(...)` — the
     supervisor's one `ChatParts`, model, store, owner entity, `blocking` and `sites` — and with
     `control_connection_id=turn.connection_id` and `control_chat_id=turn.resource_id`, the
     connection and resource the turn's event was stored on. Agents are cached in
     `_chat_agents: dict[tuple[str, str], ChatAgent]`, at most one per (connection, resource), and
     the whole dict is cleared where `_chat_agent` was reset (`_reopen_channel`).
   - So an owner-authored task, a held-edit preview, a calendar intent key and a preference fact
     made in an app turn carry the app's resource and the turn's connection, as `CliAsk` already
     does for the terminal (R1: "owner-authored tasks keep the resource of the interface they were
     made in"; DR1a-2's erasure view keys on the provider-ID prefix, not the resource, so it is
     unaffected). No chat tool reads the chat ID in a new way, so `chat_tools.py` needs no change
     for this.
   - Every turn is answered under the supervisor's `_ask_ctx` (`OWNER_CHAT`), as today. The app's
     turn is *recorded* under the app server's context (`cli`, `ViewDeps.ctx`); both channels may
     write an owner command event (`repositories.py:343`).
6. **What the model is told, and the language from the transport.**
   - `_channel_text` reads `interface_of(row["resource_id"])` first: `terminal` keeps "terminal (the
     owner is at their computer)"; `app` says "the John AI app (the owner reads the reply in the
     app; nothing goes to Telegram)"; `telegram` keeps today's provider-name path. Code's words,
     never the owner's. This is a pack line, so the lessons' rule for the pack header applies at
     merge (Check commands).
   - The supervisor keeps a second `TransportLanguages` (`_api_languages`). The chat route notes the
     request's `language` (`"en"`, `"pt"` or `null`) by transport message ID when it stores a
     question. `language_for(turn)` becomes interface-aware: Telegram turns read the channel's map
     (bound by `_bind_language` as today), app and terminal turns read `_api_languages`. A rebind on
     a reopen never touches the API map. After a restart both maps are empty and the language is
     `None` (English fixed lines, no "Transport language" pack line), as for Telegram today.
   - The language picks fixed lines (the apology, "could not finish", `not_done` lines) and the pack's
     "Transport language" line. It never changes identity, policy or what the model may do.
7. **Turn limits in the tool layer: "unavailable here" (N1, S12).**
   - `TurnLimits(writes: bool = True, confirm: bool = True)` in `chat_state.py`, a field of
     `TurnState`, passed by `answer_chat(..., limits=...)` and `ChatAgent.run(..., limits=...)`.
     Defaults keep today's behaviour, so `CliAsk` (which shows y/N prompts) changes nothing.
   - The supervisor sets, per turn: `writes = turn_origin(turn) != "lan"`; `confirm = turn.interface
     is OwnerInterface.TELEGRAM`. In H1a no other interface can show a confirmation, a held edit or
     a one-use code: the app's confirmations arrive with H1b, which widens `confirm` (and H2a then
     narrows it for a terminal that says no person is at it, S12/N7).
   - Enforcement, all in code:
     - **`writes` false (N1), deny by default.** At the top of `guarded`, before the body runs: a
       tool whose name is not in an explicit read set returns the fixed `UNAVAILABLE_HERE` result,
       records `not_done("unavailable_here")` as a line of the reply, and traces the tool with the
       reason. The read set is `READ_TOOLS | SKILL_READ_TOOLS | WEB_READ_TOOLS | {"skill"}`
       (`skill` only views, D4.17j) plus the owner-added program tools offered in the turn
       (`chat_mcp`, read-only by AD-29). A write tool added later without being
       placed in the read set is refused in a `lan` turn by construction (item 31). Whatever the
       taint: the check comes before the tool decides to hold anything.
     - **`confirm` false (S12).** Three places, each before anything is stored:
       - `hold_for_owner` returns `UNAVAILABLE_HERE` instead of appending a `HeldEdit` (covers task,
         note and step changes in a tainted turn, TV2-a's held paths included);
       - the calendar tools call `approval_mode_for(spec, ProposalOrigin.OWNER_CHAT, tainted=...,
         has_other_attendees=...)` with the same facts they pass to `propose`, and return
         `UNAVAILABLE_HERE` when it says `CONFIRM_TOKEN` (a tainted turn, or a move or delete of an
         event with guests), so no `awaiting_approval` action is created. The policy function is
         read, never copied;
       - `site_add` returns `UNAVAILABLE_HERE` (it always issues a one-use code).
       - Backstop: `settle_calendar_action` refuses to append a `ConfirmationRequest` when `confirm`
         is false (it would mean the policy and the pre-check disagree; item 14 pins that this
         never happens).
   - `UNAVAILABLE_HERE` is one fixed tool result, never model or owner text: `"unavailable here:
     nothing was changed or held; tell the owner this cannot be done from where they asked"`. The
     owner's record line is `not_done("unavailable_here", language)`; the new `REASON` key reads
     "not from here: use the computer or Telegram" / "não daqui: use o computador ou o Telegram".
   - Nothing is held for later: no `ChatEdits` or `ConfirmationBook` entry, no pending site code,
     no `awaiting_approval` action (items 11 to 14).
8. **Owner facts and the skill learner skip `lan` turns (N1).** `facts_pending` and `learn_turns`
   gain one condition from the design-1 constants: an app-resource turn is left out unless its
   transport ID has the loopback shape (fail closed, like `turn_origin`). The background passes
   never see a `lan` turn's text, so no note or skill comes from it.
9. **The chat routes (`pa.appserver.chat`).** Registered by `api_routes` from a `ChatDeps` the
   supervisor builds in `_build_app` when `self._ask is not None`:
   `log` (`ConversationLog` on the supervisor's store), `connection` (`_interface_connection`, D1),
   `wake` (`Supervisor.wake_ask`, called on the event-loop thread after the store returns), `notes`
   (the API language map's `note`), `per_hour` (`settings.ask_rate_per_hour`), `queue_window`
   (`EXPIRED_REPLY_WINDOW`), `clock`. Without an ask path the routes are still registered and a
   question answers 503 (contract note 6).
   1. **`POST /api/v1/chat/messages`, in the contract's order;** the first step that answers ends it:
      1. the session's `POST` rate (20 a minute per session, a sliding window on the injected clock,
         keyed by the token's hash; a `GET` never counts) → 429 `session_rate`;
      2. the body: a JSON object with exactly `client_id` (36 characters, lowercase hex and hyphens
         at positions 8, 13, 18, 23, checked character by character), `text` (1 to 4,096
         characters, not blank, no NUL) and `language` (`"en"`, `"pt"` or `null`); anything else
         → 400, nothing read or written. The transport message ID is then built by the server from
         the session: `app:<client_id>`, `app:lan:<client_id>` (a `lan` app session) or
         `terminal:<client_id>`;
      3. the replay: the in-memory record (design 9.3), then `find_transport_message` in the log.
         Same SHA-256 of the text → the first outcome with `"repeated": true` (a stored question:
         202 with its `turn_id` and its state now). Another hash → 409 `ambiguous`;
      4. an **app** session's line whose router kind is the exact `/approve` command → `200
         {"kind": "command", "executed": false, "category": "permission_denied", "reason": null,
         "repeated": false, "reply": "Approve it with the code on the approval card."}`; not stored,
         logged or recorded (D4);
      5. a secret shape (design 9.2) → 403 `permission_denied`, `secret_shaped`; not stored, logged
         or recorded. A terminal session's bare `/approve` passes to step 6;
      6. a command line (G6) → `200 {"kind": "command", "executed": false, ...}`, categories in D7,
         `reply` the router's sentence or the fixed one; never stored, `wake` never called, no model;
      7. a question → design 9.5: 202 `queued`, or 429 for a cap, 400 for a forgotten message, 503
         when no control connection resolves or no ask path is wired.
   2. **`pa.channel.api_lines`** (a channel module, because the app server may import neither `re`
      nor `pa.connectors`, `tests/policy/test_appserver_boundaries.py:121-143`):
      - `secret_shaped(text)` and `mask_secrets(text)`, by plain string scanning, no `re`: `sha256:`
        followed by 64 hexadecimal characters anywhere (this covers every `/approve` line, which
        carries one); `/sites confirm ` or `/sources confirm ` followed by a token, anywhere in the
        text (the token is a confirmation-book code, N3). Exactly these shapes; a policy test pins
        the set (item 32) so it can never grow into reading meaning.
      - `line_kind(text, owner_id, clock) -> LineKind` (`QUESTION`, `COMMAND`, `APPROVE`): runs
        `OwnerRouter.route` as a parser only, with a throwaway `InMemorySeenMessages`, no sent-message
        lookup, and an `InboundMessage` built to match the router's own config (not forwarded,
        quoted or edited). `OwnerQuestion` → `QUESTION`; an `OwnerCommand` of kind `APPROVE` →
        `APPROVE`; any other result, and any `PaError` the router raises (unknown or malformed `/`
        text, control characters) → `COMMAND`. A line with leading spaces or a fullwidth slash is a
        command (`_is_malformed_command`, `owner_router.py:546-554`), so "  /done x" never reaches
        the model.
   3. **The in-memory replay record** (`ChatRecords`, in `pa.appserver.chat`): keyed by transport
      message ID; keeps the text's SHA-256 and the outcome (`kind`, `executed`, `category`,
      `reason`, `turn_id`), never text; 24 hours on the injected clock; at most 10,000 entries,
      oldest dropped first. Dropping one only makes a later replay be evaluated fresh, which is
      safe: a stored question is still found in the log, and a refused one is refused again. Lines
      refused by steps 4 and 5 are never recorded (D4). The record's check-and-set happens without an
      `await` in between, so two identical requests cannot both pass step 3 on it; for a question
      the database settles any race (next point).
   4. **The connection.** `Supervisor._interface_connection()` (blocking; run in the route's worker
      thread) returns the control connection for app and terminal turns (D1 A): the open channel's
      `adapter.connection_id` when a channel is open and that connection is `active`; otherwise the
      one `active` connection with provider `telegram` in the store; otherwise `None` (none, or more
      than one).
   5. **Storing a question atomically with its caps.** One new method,
      `ConversationLog.record_interface_question(ctx, *, connection_id, chat_id, provider_message_id,
      text, caps, now)`, validates like `record_owner_message`, then in **one** writer transaction:
      returns the existing turn (`created=False`) when this transport ID is already stored (a replay
      never counts against a cap); else checks, in this order, the owner's hourly cap (all owner
      turns in `ASK_WINDOW` < `per_hour`) → `hourly_cap`; app and terminal turns in `ASK_WINDOW` <
      `max(1, per_hour // 2)` → `interface_cap`; unanswered routed app and terminal turns newer than
      `queue_window` < 5 → `queue_full`; then inserts through `_insert_owner_turn`. It returns a
      typed outcome (stored new, stored existing, refused with a reason). The same transport ID with
      other text raises as `_insert_owner_turn` does → 409 `ambiguous`; an erased message raises →
      400 ("That message was forgotten."). Two concurrent posts at the last free slot store exactly
      one (item 23). After a new store the route notes the language and calls `wake()`.
      `record_owner_message` itself is unchanged; Telegram keeps using it.
   6. **`GET /api/v1/chat/turns/{turn_id}`.** The ID is checked for shape first (`turn_` and 1 to 18
      digits; anything else → 404 with no read). `turn_view(ctx, seq)` reads the turn with
      `role = 'owner'` and `owner_id` = the session's owner, joined to its event, and its reply.
      A reply row's ID, another owner's turn or an unknown ID → 404. The JSON is the contract's:
      - `interface` from `Turn.interface`; `asked_at`; `question` (the owner's text, masked;
        `null` if it reads `[erased]`);
      - `state` from the reply's plan `outcome`: no reply → `queued`; `answered` → `answered`;
        `budget_exhausted` → `refused`/`budget_exhausted`; `model_unavailable` →
        `refused`/`source_unavailable`; `unreliable` → `refused`/`verifier_failed`; `expired` →
        `expired`; `erased` → `erased` (reply `null`); a reply with no plan or another outcome →
        `answered` (an older stored reply the owner already saw);
      - `reply.text` masked; `citations`: the reply's cited references in order, each checked with
        `live_cited((ref,))`, the first 20 that still exist, `kind` mapped (`event` → `message`,
        `obligation` → `task`, `fact`, `note`, `reference`, `mcp_call` → `tool`); `label` from
        existing code-owned names (a task's title through `clean_line`, a note's text through
        `clean_line`, a message's `voice.source_name(provider)` and local date, a fact's key label,
        a site's host, a program's server name), `null` when none exists and under minimal replies;
        `task_id` for a task;
      - `activity: null` (H2b); `poll_after_ms`: 1,000 while queued in the first two minutes after
        `asked_at`, 3,000 until ten minutes, 10,000 after, `null` in a final state.
      - Question and reply are shown whole under minimal replies (the contract); only labels hide.
   7. **`GET /api/v1/chat/turns?before=<turn_id>&limit=<n>`.** `history(ctx, before_seq, limit)`:
      owner turns of the owner, from all interfaces, newest page first by `seq` and returned oldest
      first within the page; `limit` 1 to 50 (default 20); `more` says whether an older owner turn
      exists; a bad `limit` or `before` → 400. Turn objects as above without `activity` and
      `poll_after_ms`. `/new` hides nothing.
   8. **Polling is a read.** Neither `GET` stores a turn, calls `wake`, touches a cap or a model.
10. **`/me.features` (G1).** `api.py` keeps the closed list `FEATURES = ("chat", "commands",
    "confirmations", "approvals", "activity")` and builds, per request, the sub-list this server
    serves: H1a's `chat` entry is present when the chat routes are registered, `ChatDeps` was given
    and `ChatDeps.connection()` resolves (one read in the worker thread). The `me` handler adds
    `"features"` to `views.me(deps)`'s object; `views.me` is unchanged. Later slices add their
    entry where they register their routes.
11. **The guard: body cap and body-read timeout (S9).** `_Guard` reads the request body itself, for
    every method, before calling the app:
    - it counts the bytes of each `http.request` message, chunked bodies included, and answers 413
      `invalid_input` as soon as the count passes `MAX_BODY_BYTES` (the `Content-Length` check
      stays as the early refusal);
    - the whole body must arrive within `body_timeout_s` (10 s in production, a `create_app`
      parameter for tests); otherwise 408 `invalid_input`, "That request took too long.", and the
      app is never called;
    - the app then receives the buffered body through a replayed `receive`. A route therefore never
      runs on a partial body. The guard's order stays: `Host` (421), size (413), the origin rule
      (403), readiness (503), the token (401), then the body read (413/408), then the route.
12. **Sessions: interface and origin (`auth.py`).** `Sessions.open(*, interface=OwnerInterface.APP,
    origin=SessionOrigin.LOOPBACK)` records both with the token's hash; `Sessions.info(token) ->
    SessionInfo | None` returns them without renewing. In H1a production opens only app/loopback
    sessions: H2a adds the terminal slot, APP-4 the `lan` listener. Tests open terminal and `lan`
    sessions directly. `SessionOrigin` (`loopback`, `lan`) is an `appserver` enum: the turn's
    origin lives in its transport ID, not in a core type.
13. **The tool-schema budget.** The core schemas are 2,000 of 2,000 tokens after TV2-a. H1a adds no
    tool, parameter, enum value or description: the limits are enforced inside tool bodies and the
    unavailable path is a tool *result*. A test pins the total to the post-TV2-a measurement and the
    tool list and descriptions to their current values (item 30).
14. **Telegram's hourly cap reads the database too (D6).** `OwnerChannelLoop._admit_question`
    keeps its deque and also refuses when `owner_questions_since(now - ASK_WINDOW) >= per_hour`,
    so a Telegram question and an app question draw on one cap.

**Decisions** (Rodrigo, 27 Nov 2026; each was the brief's recommendation):

- **Decided, D1 = A. Which control connection app and terminal turns use (AD-38 H0 clarification
  8).** `record_owner_message` needs a live connection, and R3 says the ask path works without a
  paired Telegram channel.
  - **A (decided): the Telegram control connection, whether or not the channel is
    open.** Resolved as design 9.4. This is how the terminal already stores its turns
    (`cli/ask.py:9-13`, `:202-209`), and with design 3 the ask path no longer needs an *open*
    channel: an app question is answered while Telegram is down, the token is rejected, or the
    channel failed to open. An owner who has **never** paired Telegram (no Telegram connection)
    gets a typed `503 source_unavailable` and `/me.features` without `chat`; nothing is stored.
    Cost: R3 is met for "channel not open", not for "never paired"; and forgetting the Telegram
    connection erases the app's turns with it (as it erases terminal turns today).
  - **B: a dedicated local owner connection — the follow-up slice H1a-2 (an owner without
    Telegram)**, traceability entry `H1a-2` (`not_started`). A reserved provider, one connection per
    owner, created by code on the first API question. It meets R3 fully and frees the app's
    conversation from Telegram's lifecycle. It is not in H1a because its blast radius is outside
    AD-38's H1a paths. H1a-2 must hide the local connection from, or keep it working in, each of:
    - a reserved provider constant in `pa.core` (a contract change);
    - `ConnectionRepository.list_connections`, which must hide it, or every listing shows it: the
      `/pause` and `/resume` choices (`bare_commands.py:110-120`) and the chat's source kinds
      (`agents/ask_sources.py:177-179`), which counts any unknown provider as a message source;
    - the raw listings in `/status` (`channel/status.py:160`), `john status`
      (`cli/views.py:1473-1476`) and the tools overview (`ops/tools_catalog.py:368-375`);
    - sync discovery (`runtime.py:1561`, `NON_SYNC_PROVIDERS` at `:226`);
    - identity recovery, which puts a hold on every non-forgotten connection, and the owner must
      release each by hand (`ops/recovery.py:483-488`);
    - the move from A: questions already stored on the Telegram connection stay where they are, and
      replay lookup by transport ID (design 9.3) still finds them.

    It needs its own security review. It comes before H2a if the terminal must ask through the API
    without Telegram.
  - C (rejected): Telegram's connection when one exists, else a local one. The turn's identity
    would depend on pairing state, and it carries all of B's cost.
- **Decided, D2. Where the `lan` origin of a turn is recorded (N1 "the turn records its
  origin").** In the transport message ID the server builds from the session,
  `app:lan:<client_id>`, read back by `turn_origin` with a fail-closed parse (an app turn is
  writable only with the exact loopback shape). Durable (it survives a restart, item 20), written
  only by the server, joined by nothing, no migration. Rejected: the owner turn's `plan_json`
  (migration 025 line 42 forbids it: a migration); a separate resource such as `john-app-lan`
  (it changes H0's `interface_of`, whose default is Telegram, so a missed case would send an app
  reply to Telegram: fail open); memory only (a restart would forget it: fail open).
- **Decided (S12), D3. Before H1b an app turn cannot hold a confirmation.** The contract says a tool
  needing a confirmation the asking interface cannot show answers "unavailable here" and holds
  nothing. Until H1b lists confirmations in the app, that is every confirmation: in an app turn,
  a calendar write or a task or note change **after third-party text was read**, a move or delete
  of an event with guests, and adding a site answer "unavailable here". Clean app turns still write
  the calendar directly and edit tasks and notes without a hold (AD-30 5.2, D4.20). H1b widens
  `confirm` for the app.
- **Decided, D4. A line refused by step 4 or step 5 leaves no replay record:** not even a hash;
  a replay is refused again with `"repeated": false`. S5 says nothing
  is stored for a secret-shaped line, and an approve line's hash is the hash of a credential. The
  cost is one flag that differs from S7's replay rule for these lines.
- **Decided, D5. A `lan` turn's text in later packs is an APP-4 start condition.** A later
  loopback turn's pack replays a `lan` question in its recent and earlier sections as the owner's
  own words. Plain HTTP on the home network could have altered that text in transit (AD-36 section
  3, known limit), so it could steer a later turn that may write. Not in H1a: no `lan` session can
  exist before APP-4 opens the network listener. APP-4 may not start until a turn whose pack shows
  a `lan` turn's text is tainted (the AD-30 11.1 machinery), or until that text is fenced as data.
  Rejected: doing it in H1a, which would add `chat_context.py`'s recent and earlier sections
  (MEM-1's code) to the allowed paths.
- **Decided, D6. Telegram's hourly cap also counts the database** (design 14), one method in
  `inbound.py`. Without it, ten app questions and twenty Telegram questions fit in one hour,
  against the contract's "shared through the database". Rejected: leaving Telegram's deque alone.
- **Decided, D7. The G6 reply's category.** A `/` line the router cannot parse
  (unknown, malformed, control characters) answers `"category": "invalid_input"` with the sentence
  Telegram gets for the same refusal (`_refusal_for`, `inbound.py:718-722`); a line the router
  parses as a command answers `"category": "source_unavailable"` with the fixed reply "Commands
  from the app come in a later update. Use Telegram or the terminal for now." Both
  `"executed": false`, `"reason": null`, never stored. Rejected: one `invalid_input` answer for
  both, which tells the owner a valid command is unknown.

**Acceptance behaviour** (each item maps to a test and names the defect it catches; a fake open
Telegram channel unless an item says otherwise; questions from a test-opened app or terminal
session through the real routes):

*Routing and the supervisor*

1. **An app question is answered in the app; nothing goes to Telegram.** The answer is readable as
   `answered` with the model's text; the fake Telegram adapter's log is empty; no `notify_owner`
   action exists for it; typing was never sent. *Catches: the reply routed by the Telegram adapter
   whatever the interface.*
2. **A Telegram question is unaffected.** In the same rig a Telegram question gets exactly one
   Telegram reply with today's text, template and message key; `tests/integration/
   test_delivery_reliability.py` passes with only test 12's deliberate change. *Catches: the routing
   change breaking the Telegram path or DR1b.*
3. **Two questions from two interfaces are answered in order.** A Telegram question, then an app
   question one second later (and the reverse order): one episode at a time (the `FunctionModel`
   records strictly sequential calls under `model_lock`), replies stored in question order. *Catches:
   a second queue, or two turns answered at once.*
4. **Being second is queued, not refused.** A second app question sent while the first is being
   answered is 202 `queued`, then `answered`. *Catches: refusing a second question (H0
   clarification 5).*
5. **The stale apology goes only to the asker.** An app question (`language: "pt"`) and a Telegram
   question both older than ten minutes: Telegram receives exactly one apology, in Telegram's
   language; the app turn's stored reply is the Portuguese apology, state `expired`; neither apology
   reaches the other interface. *Catches: one batch apology mixing interfaces or languages.*
6. **No channel, Telegram turns wait.** With the channel closed, an expired Telegram turn gets no
   stored apology; an expired app turn gets its own. When the channel opens, the Telegram apology is
   stored and sent once. *Catches: a Telegram turn marked answered by an apology nobody received.*
7. **The model is told which interface asked.** An app turn stored on the Telegram connection: the
   pack's chat line names the app and never Telegram; a terminal API turn says terminal; a Telegram
   turn is unchanged. *Catches: naming the channel by the connection's provider.*
8. **The turn's chat ID reaches the tools.** A clean app turn that creates an owner task: the task's
   evidence event has resource `john-app` and the turn's connection; the same from Telegram has the
   Telegram chat; the supervisor called `ChatParts.agent` with each turn's resource and no other
   `ChatParts` exists. *Catches: app tasks recorded as Telegram's chat (wrong interface, wrong
   erasure scope).*
9. **No open channel, the app still gets answers; one ask loop.** The channel factory returns
   `None` (a Telegram connection exists in the store): an app question is answered and nothing is
   sent. The channel then opens: a second app question is answered by exactly one episode, and the
   health lines show no ask note. *Catches: the ask step bound to the channel; a second ask task
   started by `_start_channel_tasks`.*
10. **No Telegram connection at all (D1 A).** The store has no Telegram connection: a question is
    503 `source_unavailable` with the fixed sentence, nothing is stored, no model call;
    `/me.features` is `[]`; `GET /api/v1/chat/turns` still answers 200. *Catches: storing on a
    made-up connection, a traceback, or advertising a chat that cannot work.*

*Turn limits (N1, S12)*

11. **A clean `lan` turn writes nothing.** In a turn from a `lan` app session the model calls each
    write tool — `calendar_create`, `calendar_move`, `calendar_delete`, `task_create`, every
    `task_update` action (TV2-a's included), `memory`, `source_set`, `site_add`, `flight_search` —
    and each gets `UNAVAILABLE_HERE`: no action row, no obligation or step change, no note change, no
    connection state change, no pending site code; the reply carries the `not_done` line. The same
    clean loopback app turn writes the calendar directly (control). *Catches: the `lan` rule left
    to the template or keyed on taint.*
12. **A tainted `lan` turn holds nothing.** The model first reads third-party text (a `search` hit
    from a fixture WhatsApp message), then calls the same writes: each gets `UNAVAILABLE_HERE`; no
    `awaiting_approval` action, no `HeldEdit`, no `ConfirmationRequest`, no private line. *Catches:
    a held edit or card created for a `lan` turn.*
13. **Reads still answer in a `lan` turn.** `calendar_read`, `search` and `skill view` answer as in a
    loopback turn. *Catches: a rule that blocks reads.*
14. **Before H1b an app turn holds nothing (D3).** A loopback app turn that becomes tainted: a
    calendar create, a task change and `site_add` answer `UNAVAILABLE_HERE`; a clean app turn's
    delete of an event with guests answers `UNAVAILABLE_HERE`; no `awaiting_approval` action, held
    edit or private line exists; `_answer`'s drop counter stays at zero; a clean app turn still
    creates a calendar event directly and changes a task without a hold. *Catches: a confirmation the
    app cannot show being created and lost.*
15. **Owner facts and the skill learner skip `lan` turns.** Seed answered `lan` and loopback app
    turns: `facts_pending` and `learn_turns` return only the loopback ones; the passes' scripted
    model never receives a `lan` turn's text. An app turn whose transport ID has an unknown shape is
    skipped too. *Catches: learning from text that came over plain HTTP; a fail-open parse.*

*The chat routes*

16. **A secret-shaped line is refused before storage and before any model.** An `/approve <id>
    sha256:<64 hex> <nonce>` line inside other text, a bare `sha256:` + 64 hex, a `/sites confirm
    ABC123` and a `/sources confirm ABC123` line: 403 `secret_shaped`; the conversation count, the
    source events and the replay record are unchanged; no log record contains the text (caplog); a
    replay is refused again with `"repeated": false`. A terminal session's bare `/approve` passes
    step 5 and gets the G6 reply, not stored. *Catches: a credential stored, logged or kept as a
    hash.*
17. **An app session's exact `/approve` is refused by step 4,** with the contract's body, not stored
    or logged. *Catches: a nonce accepted from a phone.*
18. **A `/` line before H1c (G6).** `/done obl_x`, `/rename obl_x New` and `/new` answer `200`,
    `kind: "command"`, `executed: false`, `source_unavailable`; `/frobnicate` and "  /done obl_x"
    answer `invalid_input` with the router's sentence; no turn is stored, `wake` is not called, no
    model call; `/me.features` has no `commands`. A `/sites confirm X` line gets 403 (step 5 first).
    *Catches: a command reaching the model, which has a task tool.*
19. **Replays.** Same `client_id` and text → 202, the same `turn_id`, `"repeated": true`, one turn
    stored; two identical posts at once → one turn, one `repeated`; same `client_id`, other text →
    409 `ambiguous`; a replay after a server restart (memory empty) → the same `turn_id` from the
    log; an app and a terminal session with one `client_id` → two different turns (N8); a replay of
    a cap refusal → that refusal with `"repeated": true`. *Catches: duplicate turns, key collisions,
    a lost replay after restart.*
20. **A crash between storing and answering.** A question is stored while the model lock is held by
    a fake long job; the supervisor is stopped before the ask step reaches it; a new supervisor on
    the same database answers it within ten minutes (or stores the apology after), readable with a
    new session; nothing is sent to Telegram. The same with a `lan` turn: after the restart its write
    tools still answer `UNAVAILABLE_HERE`. *Catches: an in-memory-only queue; an origin lost on
    restart.*
21. **Turn reads are owner turns of this owner.** Another owner's turn ID, an assistant row's ID, an
    unknown ID → 404; `turn_x`, `turn_` with 19 digits → 404 with no store read (a spy on the
    reader). *Catches: reading another owner's turn, or a reply row as a turn.*
22. **States and polling.** Each plan outcome maps to the contract's state and category;
    `poll_after_ms` is 1,000 at 1 min 59 s, 3,000 at 2 min 1 s and at 9 min 59 s, 10,000 at
    10 min 1 s while queued, `null` once final; 100 polls store nothing, never set the ask wake and
    call no model. *Catches: a wrong state, or a poll that counts as a question (R3).*
23. **Caps.** With `per_hour = 20`: after 10 app and terminal questions this hour the 11th is 429
    `interface_cap` while a Telegram question is still accepted; at 20 owner questions in total →
    429 `hourly_cap` (Telegram questions count, D6, and a Telegram question is refused when app
    questions filled the cap); 5 unanswered routed app and terminal questions → 429 `queue_full`;
    two concurrent posts at the last free slot → exactly one stored. Nothing is stored on a refusal.
    *Catches: a cap race; caps that forget a restart; a Telegram cap that ignores the app.*
24. **Session rate.** The 21st `POST` in a minute from one session → 429 `session_rate`; a second
    session is unaffected; `GET`s never count. *Catches: polling counted; one shared limiter.*
25. **The guard.** A chunked body with no `Content-Length` and 16 KiB + 1 bytes → 413, the route
    never runs; a body that does not complete within the timeout (0.2 s in the test) → 408
    `invalid_input`, nothing read or written; a body of exactly 16 KiB passes; the sign-in route's
    behaviour is unchanged. *Catches: a cap that trusts `Content-Length`; a slow body that holds a
    connection and runs a route on partial input.*
26. **Bodies.** An unknown field (`origin`, `interface`), a wrong type, a `client_id` with an
    uppercase letter or a missing hyphen, empty, blank, 4,097-character or NUL text, `language:
    "fr"` → 400; nothing stored. A loopback session never produces an `app:lan:` transport ID.
    *Catches: identity or origin taken from a request field.*
27. **History.** Turns from all three interfaces with their `interface`, oldest first within the
    page; `limit` 1 to 50; paging with `before`; `more`; `/new` hides nothing; a bad `limit` or
    `before` → 400; a Telegram turn whose question embeds an `/approve` line reads `[hidden]` where
    the line was, in both chat reads; a reply never holds the private one-use line. *Catches: an
    approval line served to the app.*
28. **Citations.** A reply citing a note that is later forgotten loses that citation; at most 20 in
    order; labels are `null` under minimal replies while question and reply stay whole; no label is a
    phone number or an email address (fixture handles of both shapes). *Catches: citing what no
    longer exists; personal identifiers in labels.*
29. **`/me.features`.** `["chat"]` when a question would be accepted; `[]` with no ask path or no
    control connection; values only from the closed set, in order; every listed feature's routes
    answer neither 404 nor 405. *Catches: the app turning on a feature the server does not serve.*

*Structure*

30. **The tool-schema budget is untouched.** `schema_tokens(tool_definitions())` equals the
    post-TV2-a measurement (2,000); the tool names and descriptions equal the current ones.
    *Catches: H1a spending schema tokens the budget does not have.*
31. **Deny by default.** Enumerating every tool `core_tools()`, `skill_tools()` and `web_tools()`
    register: each one outside the read set returns `UNAVAILABLE_HERE` in a `writes=False` turn
    without running its body (a spy), and the read set holds only tools whose spec says read, plus
    the view-only `skill`. *Catches: a future write tool that forgets the rule.*
32. **The app server's boundaries.** The route table is the reads, the session routes and the three
    chat routes; `POST /api/v1/chat/messages` is the only new non-`GET`; the only store write the
    package makes is `ConversationLog.record_interface_question`, from `chat.py`'s question handler;
    the package still imports no `re`, model, provider or connector code; `pa.channel.api_lines`
    checks exactly the three secret shapes and imports no `re`. *Catches: the app server growing a
    second write path or language routing.*
33. **The CLI's own terminal turns stay the CLI's.** An unanswered `cli_<hex>` turn inside the
    window is never selected, answered or apologised for by the supervisor
    (`test_runtime_robustness.py:754` stays green, plus a test inside the ten-minute window); an
    unanswered `terminal:<uuid>` turn is answered and never sent to Telegram. *Catches: two model
    users answering one terminal question beside `john run` (Why 10).*

**Check commands:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright ; uv run pyright --pythonplatform Windows
uv run pytest tests/unit tests/policy tests/contract -q
uv run pytest tests/integration/test_chat_routes.py tests/integration/test_interface_routing.py tests/integration/test_turn_limits.py tests/integration/test_appserver_api.py tests/integration/test_delivery_reliability.py tests/integration/test_runtime_robustness.py tests/integration/test_run_supervisor.py tests/integration/test_ask_john.py tests/integration/test_john_ask.py tests/integration/test_john_ask_beside_run.py tests/integration/test_chat_compose.py tests/integration/test_chat_confirmations.py tests/integration/test_chat_edits.py tests/integration/test_chat_task_edits.py tests/integration/test_owner_facts.py tests/integration/test_skill_learner.py tests/integration/test_conversation_log.py tests/integration/test_chat_context.py tests/integration/test_memory_recall.py -q
```

The full integration suite runs once, in the integration owner's merge gate, in the background with
the 7,200,000 ms limit. **Local model (integration owner, with Rodrigo's leave for the GPU):** the
pack's chat line changes (design 6), so `uv run pytest tests/local/test_chat_local.py -m
local_model` runs three times on the laptop before the merge (lessons, 8 Nov).

**Evidence required:** the item → test map; the tail of each command above, unpiped or with its
summary line read; the measured schema total; the list of new `Supervisor` fields; the activity
log lines a `lan` refusal and a G6 reply produce (they must hold no text).

**Existing tests to change on purpose, not loosen:**

- `tests/policy/test_appserver_boundaries.py`: the route table (`:73`), "only the session route
  accepts anything but GET" (`:108-116`, which becomes the session routes and
  `POST /api/v1/chat/messages`), and the module docstring that says read-only; the new structural
  test of item 32 replaces the blanket no-write claim with "one write, through the conversation
  log".
- `tests/integration/test_delivery_reliability.py:936-953` (test 12): `sup._chat_agent` becomes
  `sup._chat_agents`; the test still proves a reopen drops every cached agent.
- `tests/unit/test_chat_budgets.py`: one assertion added (item 30); no ceiling raised.
- `tests/integration/test_appserver_api.py:456` (`test_me_has_exactly_the_documented_keys`, keys
  at `:420`): `features` joins the documented keys (contract note 1).

Expected to stay green unchanged: `tests/integration/test_runtime_robustness.py:255-290` and `:754`,
`tests/integration/test_john_ask.py:229` and `:501` (`exclude_chats` is kept),
`tests/unit/test_owner_interface.py`. Any other test that must change is listed in the report as a
deliberate change.

**Accepted limits (Evidence):**

- With D1 A, an owner who never paired Telegram cannot ask from the app (typed 503), and forgetting
  the Telegram connection erases app turns stored on it, as it erases terminal turns today.
- The in-memory replay record, the session `POST` rate and the API language map are lost on a
  restart (N6's rule): a stored question is still found by its transport ID; a refused line is
  evaluated fresh; the language falls back to English.
- A `lan` turn's text is replayed in later packs as the owner's words (D5, an APP-4 start
  condition).
- A message citation's label is the source name and date only, without the chat's name (no
  code-owned chat label exists outside WhatsApp's display names).
- The model is not told up front that a turn cannot write; it learns from the `UNAVAILABLE_HERE`
  result. A code-written "Not available" pack line is a follow-up.

**Out of scope / follow-ups:**

- **H1a-2, an owner without Telegram** (D1 B): the local owner connection and every listing,
  status, sync and recovery path it touches; its own contract change and security review.
- H1b: the app's confirmations and the exact-approval code; it widens `TurnLimits.confirm` for the
  app and terminal and wires `GET /api/v1/confirmations`.
- H1c: commands from the API (R4, the parity test, the `lan` read-only command set); `commands` in
  `features`.
- H2a: the terminal login slot, `/me.interface` and `/me.origin`, `beside_run` retired, the terminal
  as an API client, the no-person flag narrowing `confirm`.
- H2b: the activity line; `activity` in `features`.
- APP-4: the `lan` listener, plus D5 as its start condition.
- The owner-facts and skill-learner tasks still start with the channel (unchanged); running them
  without one is not needed for R3.

## Implementer report

- Slice / branch / base → head commit:
- Files changed:
- Contracts consumed / changes requested:
- Commands run (real output tails):
- Acceptance evidence (item → test):
- Failure cases covered / not covered:
- Limitations, assumptions, open questions:

## Review

- Verdict: approve · changes required · blocked
- Findings (severity, file:line, failure scenario, fix):
- Verified vs assumed:

## Integration (orchestrator)

- Merged as commit:
- Checks on the integrated commit (incl. `-m local_model`, three runs of `test_chat_local.py`):
- Ledger updated (`docs/delivery/status.md`): human minutes, AI elapsed, GPU time, provider waits
