# Slice H1a-2 — an owner without Telegram

DRAFT for the orchestrator. Synthetic only. Read AGENTS.md, `docs/agents/lessons.md` and
AD-38 (R1, R3, R7, H0 clarification 8, N1, S1, S5) first.

## Brief

| Field | Value |
|---|---|
| Package / tasks | H1a-2 (`docs/delivery/traceability.toml:1258`); AD-38 H0 clarification 8; H1a decision D1 = B |
| Human owner / reviewer | Rodrigo; blind, edge, acceptance and security reviews (owner identity and erasure are touched) |
| Base commit | `546982f`, or the tip after the contract commit below |
| Branch | `slice/h1a-2-owner-without-telegram` |
| Mode | fixture only |

**Goal:** an owner with no paired Telegram can ask John from the app and the terminal, because
every app and terminal turn is stored on one dedicated local owner connection that code creates,
and no listing, sync, recovery or erasure path treats that connection as a source.

## State on 546982f: what an owner with no Telegram meets

Three refusals in a row; the first hides the others.

1. **The ask path is never built.** `src/pa/app.py:969-971`: `ask(store)` returns `None` when
   `load_binding(secrets)` is `None`, so `Supervisor._ask` is `None`. `_serve` does not start
   `_ask_step` (`runtime.py:1414-1418`), `chat_deps()` returns `None` (`runtime.py:1509-1517`),
   and `POST /api/v1/chat/messages` answers 503 `no_ask` (`appserver/chat.py:591`).
   `john run` says "Telegram not paired: John AI answers only in the terminal"
   (`runtime.py:1212-1226`), which is false for the ask path.
2. **No control connection.** If the ask path existed, `Supervisor.interface_connection`
   (`runtime.py:3120-3142`) lists `provider="telegram"` and returns `NONE`; the route answers 503
   `no_telegram` (`chat.py:596-599`, sentence `auth.py:92`) and `/me.features` omits `chat`
   (`api.py:105`). The store refuses too: `_owner_event` needs the connection to exist
   (`conversation.py:436-438`) and `record_interface_question` needs it `active`
   (`conversation.py:980-985`).
3. **The terminal.** `program.py:739-742`: `control` is `None` without a binding;
   `LazyCliAsk(available=False)` (`:758`); `LocalOwnerChannel.can_ask` is false
   (`local_channel.py:201-204`, `session.py:462` draws the free-text screen); its
   `control_connection_id` falls back to `ConnectionId("john-cli")` (`local_channel.py:168`), no
   row, so a command that stores an event fails (`commands.py:1815-1817`). `CliAsk` captures its
   connection once (`cli/ask.py:101`, `:185`, `:202-206`).

Also found, and decisive for the design:

- **`OwnerProfile` is bound to one connection** (`owner_profile.py:204-214`). `_own_chat_message`
  requires the event on it (`:264-290`); `_current_lines` and `_publish` filter facts by it
  (`:370`, `:521`). Turns on another connection would be refused as profile support.
  `FactService.query` already accepts 1 to 8 connection IDs (`facts.py:205-213`).
- **A stale control connection is used today** (the post-merge follow-up that names this slice).
  `_fresh_questions` offers a Telegram turn whatever its connection (`runtime.py:2326-2336`);
  `_answer` replies through whichever channel is open now (`:2623`, `:2685`); `_chat_agent_for`
  binds an agent to the turn's own connection (`:3097-3117`). After a re-pair an unanswered turn
  of the old bot is answered into the new chat by an agent bound to the old connection.
- `connections` has no `CHECK` on provider and no trigger reads it (grep of `migrations/`): a new
  provider string needs no migration.

## Design (the smallest that works)

**One reserved connection, always used for app and terminal turns (D1 = B, not C).** Provider
`local_owner`, ID `conn_local_owner`, principal `owner`, state `active`, one per owner, created
idempotently by `ensure_local_owner_connection(store, ctx, clock)` (a `register_connection` that
tolerates "already exists"). Callers: `Supervisor.interface_connection()` and the terminal's
`open_world`. No model, message or request field reaches it. Telegram turns stay on the Telegram
connection. The local connection never changes, so a re-pair, an unpair or a later pairing cannot
move or erase the app and terminal history.

1. **`app.py ask()`** builds `AskDeps` without a binding. `conversation_services` takes the
   profile's connection tuple `(LOCAL, *current Telegram if paired)`; `OwnerProfile` takes
   `control_connection_ids: tuple[ConnectionId, ...]` (`_own_chat_message` uses `IN (...)`,
   `_current_lines` and `_publish` pass the tuple). Code that needs the binding
   (`telegram_connection_id`) stays guarded by it.
2. **`Supervisor.interface_connection()`** returns `OK(LOCAL)` after ensuring the row, or `PAUSED`
   with a new fixed sentence when the row exists and is not active (a hand-edited database only).
   `NONE` and `AMBIGUOUS` are no longer produced; keep the enum values.
3. **Terminal:** `open_world` uses the local connection as `control` always, `available=True`;
   `CliAsk` and `LocalOwnerChannel` take it. The `john run` announcement for no Telegram says that
   Telegram is off and that the app and the terminal still answer.
4. **Stale rule in `_answer`:** a turn is answered only if its connection is the one its interface
   owns now. Telegram turn: `channel.adapter.connection_id`. App or terminal turn: `LOCAL`. Any
   other turn gets a stored fixed reply (`plan {"outcome": "expired", "reason":
   "connection_changed"}`), no model call, nothing sent, one content-free activity line. Turns that
   D1 = A left on the Telegram connection fall under the same rule.
5. **Hide the local connection.** `list_connections(..., include_local=False)` filters it by
   default (one SQL clause); doctor and the repository pass `include_local=True`. Raw sites, each
   excluded or proven harmless: `channel/status.py:160` (`john status`, `/status`),
   `cli/views.py:1644`, `ops/tools_catalog.py:372`, `ops/recovery.py:483-488` (no hold),
   `ops/runtime.py:1675` and `:3710` (add the provider to `NON_SYNC_PROVIDERS`, `:235`),
   `agents/ask_sources.py:177-179` (an unknown provider counts as a message source),
   `agents/chat_context.py:161`, `appserver/views.py:341`, `channel/bare_commands.py:114` (the
   `/pause` and `/resume` choices), `agents/chat_tools.py:653, 1570, 1632, 2030`,
   `ops/move_planner.py:33`, `web/cli.py:261`.
6. **The local connection cannot change state.** `set_connection_state` refuses any change of it
   (`permission_denied`). `FORGOTTEN` is terminal, erases owner-wide corpora
   (`repositories.py:261-277`) and writes a principal tombstone; `/pause <id>`, `/resume <id>` and
   the disconnect flows therefore refuse, and `reach_of_connection` and the forget preview never
   offer it.
7. **`john doctor`:** `check_local_owner(db_path)` after `check_fts` in `run_checks`
   (`ops/doctor.py`, near `:818`). OK: row active ("app and terminal can ask"), or absent ("created
   at the first question"). FAIL: row present but not active, or another provider, with a fix line.
   It always states "Telegram: paired / not paired" as information, never as a failure. The
   `doctor --json` schema is unchanged.
8. **Docs:** `APP-api-v1.md` server note 6 and the sentence list (`no_telegram` is unreachable on
   the question path; add the new sentence); the H1a brief's accepted-limits line on D1.

## Contract changes (integration owner, separate commit, before the slice branch)

| Change | Where | Migration |
|---|---|---|
| `LOCAL_OWNER_PROVIDER = "local_owner"`, `LOCAL_OWNER_CONNECTION_ID`, `LOCAL_OWNER_PRINCIPAL` | `src/pa/core/models.py`, next to `OWNER_COMMAND_PROVIDER_PREFIX` (`:160`) | none |
| the `set_connection_state` refusal and `list_connections(include_local=...)` | `src/pa/db/repositories.py:165, 186` (DB layer; the owner reviews it) | none |

No core type changes shape, no schema or migration (the latest stays 041), no `uv.lock`, no action
policy. The slice may not add these itself.

**Allowed paths (slice):** `src/pa/app.py`, `src/pa/ops/{runtime,doctor,recovery,tools_catalog,move_planner}.py`,
`src/pa/appserver/{chat,api,auth,views}.py`, `src/pa/memory/{conversation,owner_profile}.py`,
`src/pa/channel/{status,bare_commands,telegram}.py` (`conversation_services` only),
`src/pa/cli/{program,local_channel,ask,views}.py`, `src/pa/agents/{ask_sources,chat_tools}.py`,
`src/pa/web/cli.py`, their tests, `docs/slices/`, the `H1a-2` entry of
`docs/delivery/traceability.toml`, and the AD-38 and `docs/decisions/README.md` status lines.

**Forbidden:** schema, migrations, new core types, `uv.lock`, a Telegram call, a GPU run, a second
connection per interface, routing or checking the owner's words with regexes, a connection chosen by
the model or a request field, changes to the proactive path (notices and briefings still go to
Telegram only; with no Telegram they wait).

## Acceptance (each item is a test, named `test_h1a2_*`)

1. **No Telegram at all** (`integration/test_owner_without_telegram.py`). No binding, no Telegram
   row: `POST /api/v1/chat/messages` answers 202; the turn is stored on `conn_local_owner` with
   resource `john-app`; the supervisor, with a `None` channel, stores a reply; `/me.features ==
   ["chat"]`; no `no_ask` or `no_telegram`. *Catches: the ask path still gated by the binding.*
2. **The terminal without Telegram.** `open_world` with no binding: `can_ask` is true; `CliAsk`
   stores a `cli_` turn on the local connection and shows the reply; a command that stores an event
   (`/correct`) stores it on the local connection. *Catches: `available=False`, the `john-cli`
   fallback.*
3. **One row, created by code, idempotent.** Two first questions at once and a restart give one
   `local_owner` row with an unchanged generation (no `MOVED`); before a first ask or terminal open
   there is no row. *Catches: a duplicate connection, a bumped generation.*
4. **Telegram paired later, history kept.** Turns on the local connection, then
   `register_telegram_connection` and a Telegram turn: `history` returns all turns in order with
   interfaces `app`, `terminal`, `telegram`; an old app `turn_id` and its replay (`repeated: true`)
   still resolve; a new app question still goes to the local connection and a Telegram one to the
   Telegram connection; the owner profile reads facts from both. *Catches: history moved or hidden,
   a profile blind to local turns.*
5. **Telegram unpaired or forgotten.** `set_connection_state(telegram, FORGOTTEN)` erases Telegram
   turns; app and terminal turns and their replies remain and the app still asks. Paused and revoked
   Telegram do not affect the app. *Catches: D1 = A's erasure of app turns.*
6. **A re-pair: the stale connection is not used** (`test_interface_routing.py`). Old bot A, new bot
   B active, channel on B: (a) an unanswered Telegram turn on A gets the stored `connection_changed`
   reply, no model call, nothing delivered to B, no task or intent key on A; (b) a Telegram turn on B
   is answered as before; (c) an unanswered app turn left on A by D1 = A gets the same stored reply;
   (d) a new app question after the re-pair is stored on the local connection, channel open or
   closed (no `AMBIGUOUS`); (e) `_chat_agents` holds no agent keyed to A. *Catches: the deferred H1a
   review finding.*
7. **A `lan` session** (`test_chat_routes.py`). With no Telegram a `lan` question is stored on the
   local connection with transport `app:lan:<id>`; it runs with writes off (the database-dump test
   of N1 passes); `facts_pending` and `learn_turns` skip it; `lan` still gets 403 on every other
   write route (S1); a terminal session with `lan` origin is refused as before. *Catches: origin
   tied to the connection, a `lan` turn written as clean.*
8. **Erasure of local-connection turns** (`test_chat_forget_sources.py`). (a) `/forget chat` and
   `ConversationLog.forget_all` erase app and terminal turns, replies, events and the facts that
   cited them, and leave the row `active`; (b) the preview counts them; (c)
   `set_connection_state(local, FORGOTTEN | PAUSED | REVOKED)` raises `permission_denied` and changes
   nothing (no corpus erased, no manifest line); (d) `/pause conn_local_owner` and a disconnect of it
   refuse; (e) a replay of an erased `client_id` is `400 forgotten`, not a new turn. *Catches: the
   owner erasing the interface's identity, a revived text.*
9. **Hidden everywhere** (`tests/policy/test_local_owner_boundaries.py`). A fixture with the local
   row plus Gmail and Telegram: `/status`, `john status`, the tools overview, the `/pause` and
   `/resume` choices, the chat's source kinds (no new message source), `move_planner`, sync discovery
   (no task, no "not ready" line), recovery (no hold) and the context pack (no connection line) do
   not show it. A policy test lists every `FROM connections` SQL and `list_connections(` call and
   fails on an unclassified one, so a later listing cannot expose it silently (lessons: an
   unclassified module).
10. **`john doctor`** (`integration/test_doctor_local_owner.py`). Three worlds: no Telegram and no
    row ("app and terminal can ask; Telegram not paired", not FAIL); paired Telegram with the row
    (both reported); a row `paused` or of another provider (FAIL with a fix line). `--json` carries
    the check, `schema` unchanged; exit 1 only in the FAIL world.
11. **Recovery fence unchanged.** During recovery the question route still answers
    `503 recovery_hold`; after `john recovery` no hold exists for the local connection.
12. **Existing tests change on purpose, not loosened:** `test_chat_routes.py` e13, e14 (`NONE` now
    stores and answers) and e17; `test_appserver_api.py` `features`; `test_interface_routing.py`
    where a fake `InterfaceConnection` is injected; `test_john_ask.py` (with and without a binding).
    List each in the report.

**Check commands:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright ; uv run pyright --pythonplatform Windows
uv run pytest tests/unit tests/policy tests/contract -q
uv run pytest tests/integration/test_owner_without_telegram.py tests/integration/test_chat_routes.py tests/integration/test_interface_routing.py tests/integration/test_chat_forget_sources.py tests/integration/test_doctor_local_owner.py tests/integration/test_john_ask.py tests/integration/test_appserver_api.py -q
```

The full integration suite runs once, in the owner's merge gate (7,200,000 ms limit). Read the
summary line, never a piped exit code. No `-m local_model` run: no model-facing text changes.

**Evidence required:** the item → test map; each command's summary line; the classified list of
raw connection listings; the new `Supervisor` and `OwnerProfile` signatures; the activity line
`connection_changed` produces (no content).

## Recommendations and open points for Rodrigo

- **R-a (recommended):** B as written, not C. C keeps the identity dependent on pairing state and
  leaves the stale-connection hole for app turns.
- **R-b:** the profile spans `(local, current Telegram)`. An old, re-paired bot's facts stay out of
  the projection, as today.
- **R-c:** owner facts, the skill learner and proactive notices still need the channel (unchanged);
  with no Telegram they do not run. Follow-up, not this slice.
- **R-d:** H2a's API terminal client inherits the local connection; no change to pasted `/approve`.
- **Accepted limit:** the row does not exist until the first ask; doctor says so.

## Out of scope / follow-ups

Proactive delivery without Telegram; owner facts and skill learning without a channel; H2a's
terminal client; the `lan` listener (APP-4); the `no_ask` versus `no_telegram` clean-up.

## Implementer report / Review / Integration

As `docs/slices/TEMPLATE.md`.

## Orchestrator decisions (30 Nov 2026)

- R-a to R-d accepted as recommended: the local connection is always used for app and terminal
  turns (B); the profile spans `(local, current Telegram)`; forgetting Telegram no longer erases app
  and terminal turns (`/forget chat` still does); the local connection can never be paused, revoked
  or forgotten.
- For speed before 6 December, the contract changes (the three constants in `pa.core.models` and the
  two `repositories.py` changes) are granted to this slice as its **first commit**, titled
  `H1a-2: contract ...`, which the integration owner reviews before the rest. Nothing else in
  `src/pa/core/` or the schema may change.
