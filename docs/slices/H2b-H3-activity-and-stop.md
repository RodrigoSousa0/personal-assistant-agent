# Slice H2b + H3: one activity stream and `/stop` (AD-38 R7, section 3 rows H2b and H3)

## Brief

| Field | Value |
|---|---|
| Package / tasks | [AD-38](../decisions/AD-38-one-harness-three-interfaces.md) section 3 rows H2b and H3; R2, R3, R7; S1, S5, S10. Contract: [APP-api-v1.md](APP-api-v1.md) "The activity line (H2b)" (`:629`), the turn read (`:272`, `:603`, `:624`), server note H2b (`:1142`). `status.md:160` and `:189` (`/stop` [DR1b]) |
| Owner / reviewer | Rodrigo (integration owner). Three-layer review plus a **security review** (a new owner command that ends a turn, and a status read from a turn that may have read third-party text) |
| Base / branch | `b449546` on `integration/teacher-improvements`; every `file:line` below was traced on it. `slice/h2b-h3-activity-and-stop`. **Build after the AD-35 slices merge**, then re-trace the three shared files |
| Mode | fixture only: a `FunctionModel` that blocks on an event, `FakeOwnerChannel`, `VirtualClock`, Starlette `TestClient`. No live account. One GPU check (below), run by the orchestrator |

**Goal (one sentence):** while a turn runs, the interface that asked sees which of a handful of stages it is in (the app's turn
poll carries it, the terminal shows it on one replaced line, Telegram keeps its typing action), and `/stop`, one router command
on all three interfaces, ends the owner's turn at its next model-call boundary and never during a dispatch.

**Allowed paths.** New: `tests/integration/test_turn_stop.py`, `tests/unit/test_turn_stage.py`. Changed, **hunks kept small**
(`chat.py`, `chat_state.py`, `runtime.py` are shared with the AD-35 slices): `agents/role_tools.py` (`ChatBudget`,
`ChargedChatModel.request`), `agents/chat.py` (one `except`, one `_styled` key, `ChatOutcome.STOPPED`), `ops/runtime.py`
(`_answer`, the `ChatDeps` and `ConversationCommands` wiring, nothing else; `chat_state.py` is not expected to change). Also
`channel/owner_router.py` (`ConversationAction.STOP`), `channel/held_commands.py` (`CONVERSATION` row), `channel/commands.py` and
`channel/conversation_text.py` (handler, two fixed lines), `channel/fallback_text.py` (the stopped reply), `appserver/chat.py`
(`turn_json`, `_state`, `ChatDeps.activity`), `cli/harness_client.py`, `cli/session.py`, `cli/render.py` (a spinner label
setter), `app/src/api/types.ts` and `harness.ts` (the field and the state; the screen is Andrei's). Tests:
`test_command_parity.py`, `test_chat_routes.py`, `tests/policy/`. Docs: `APP-api-v1.md` (the `stopped` state, the `/stop` row),
AD-38 Status, `docs/delivery/traceability.toml` (H2b, H3).

**Frozen contracts consumed:** `pa.core` (`OwnerInterface`, `ErrorCategory`, `RunStatus` unchanged, `EpisodeBudget` fields
`calls_used`, `max_calls`, `active_ms_used`), `ChatBudget`, `TurnState.on_activity`, the dispatch claim (`actions/outbox.py:185`),
`CommandRunner`, `lan_allows`. **Contract change requested (orchestrator, one small commit before the slice):** a turn state
`stopped` in `APP-api-v1.md` (Q1). Nothing else: no `pa.core`, no migration, no `uv.lock`, no action policy.

**Forbidden in this slice:** a table, column or migration; storing a stage or the stop flag; a new route; a model-facing tool or
prompt change (the model never sees `/stop`); cancelling a task, thread or tool in flight; any change to the dispatch claim,
`ActionReceipt`, `RunStatus`, approvals or held items; a retry of a stopped turn; stage text taken from the model, a tool
argument or result, or any third-party text; regexes or phrase lists on the owner's words; live calls; GPU runs by the
implementer.

## Where it lives today (traced on `b449546`)

1. **There is no stored run or episode for a chat turn.** `_answer` makes `ChatBudget(EpisodeBudget(...))` per answer
   (`runtime.py:2715`); `ChargedChatModel.request` (`role_tools.py:200-236`) counts, charges one call (`:218`), runs it and adds
   active time; `chat.py:704-708` reads the budget back. So the stage source is **this in-memory budget**, which is what the
   contract's server note says ("in memory; nothing is stored"). No table is needed.
2. **The model-call boundary** is the top of `ChargedChatModel.request`, before `episode.check_call()` (`:217`). pydantic-ai awaits
   a tool to its end before the next `request`, so a tool, and any dispatch inside it, always finishes before the next boundary.
   That is the "never during a dispatch claim" guarantee, and no claim code is touched. The outbox claim (`outbox.py:185`) serves
   background proposals and is not on the chat turn's path.
3. **Tool calls** reach `TurnState.trace` only after the call (`chat_state.py:305-316`, `on_activity(tool, category)`), so it cannot
   say "a tool is running". `request` can: the response's `ToolCallPart.tool_name` is known when the model call returns. Use that.
4. **The contract is already written:** stage `waiting|model|tool|writing`, `tool` one of ten families, `calls_used`,
   `calls_cap`, `seconds`, `since`, each `null` when unknown (`APP-api-v1.md:629-650`). `turn_json` returns `activity: None`
   (`appserver/chat.py:462-463`); `FEATURES` already names `activity` (`api.py:49`).
5. **Typing** is Telegram only: `TypingPort` (`runtime.py:381`), `_keep_typing` (`:3151`), started in `_answer` for a Telegram
   turn only (`:2710`, `:2719`). Unchanged.
6. **Commands** are one grammar: `ConversationAction` (`owner_router.py:160`), the closed table `CONVERSATION`
   (`held_commands.py:109`, unlisted means refused), the handler `ConversationCommands.handle` (`commands.py:430-445`), built in the
   supervisor (`runtime.py:1579`, `CommandRunner`) and in the Telegram loop (`inbound.py:326`). The parity table `CLASSIFIED`
   (`test_command_parity.py:1195-1230`) fails on any unclassified entry. Command replies are single fixed constants in
   `conversation_text.py` (`NEW_TEXT`), the same in every interface; model-turn fallbacks are `fallback(key, language)`
   (`fallback_text.py:93`). There is no `result_lines`-style helper to reuse here: `activity` is fields, not text.
7. **Commands run beside the model:** the app route runs them in a worker through `CommandPort` (`chat.py:208`); Telegram's poller
   (`runtime.py:1287`) and `_ask_step` (`:1436`) are separate steps, so a command is read while a model call runs. The terminal
   is the gap: `harness_client.py` sends questions only (no command path), and `session._dispatch` runs `/` words locally
   (`session.py:345`).
8. **Polling.** App: `pollTurn` at `poll_after_ms` (`app/src/api/harness.ts:210`). Terminal: `_wait` loops `_poll` and sleeps
   (`harness_client.py:418-433`) inside `ui.spinner("Thinking...")` (`session.py:453`); `on_activity` is deleted unread
   (`harness_client.py:366`).

## Design

### H2b: the activity stream

1. **Stage and family** are two closed `StrEnum`s in `agents/role_tools.py` beside `ChatBudget`: stage `waiting|model|tool|writing`,
   family the contract's ten. `ChatBudget` gains `stage`, `family`, `since` (aware UTC from the injected clock) and
   `stop_requested: bool`. No other state.
2. **Where the stage changes (by role, by tool name).** Top of `request`: `model`. After the response: if it holds a
   `ToolCallPart`, `tool` with `family = FAMILY.get(part.tool_name, other)` (an exact-name dict; the raw name is never kept and
   the arguments are never read); otherwise `writing`. `waiting` is not stored: the route reports it for a `queued` turn that is
   not the supervisor's active one. `calls_used`, `calls_cap` and `seconds` are read from `budget.episode` at poll time.
3. **Supervisor handle.** `_answer` sets `self._active = (turn.turn_id, budget)` before `_compose` and clears it in a `finally`
   (one assignment each, around `runtime.py:2715-2727`). `ChatDeps` gains `activity: Callable[[str], dict | None]` over it, like
   `connection` and `wake`, so `pa.appserver` imports nothing new (`test_appserver_boundaries.py`).
4. **Delivery to the interface that asked, nothing else.**
   - App: `turn_json(..., full=True)` returns the fields while `state == "queued"`, else `null` (`chat.py:462`). Same route, same
     poll, no field the contract does not name.
   - Terminal: `harness_client._wait` reads `turn["activity"]` and calls an `on_stage(label)` the session passes; `render.spinner`
     yields a label setter (one hunk), so **the same spinner line is replaced**, never a new line. The label is built in the
     client from the fields and is language-neutral (`model 2/8`, `tool calendar 3/8`, `writing`); the spinner adds its own
     elapsed seconds. Screen reader or non-live terminal: nothing extra (today's one `WORKING_LINE`).
   - Telegram: `_keep_typing` only. No extra message and no edit.
5. **Language.** The server sends fields, never a sentence (AD-30: code-rendered text is language-neutral; the app writes its own
   en and pt line). `cli/activity.py` is not reused: it is a per-tool prose catalogue that prints a log, which this slice must not.
6. **Nothing stored, nothing to erase.** The stage lives in a budget object that dies with the turn. `/forget chat` changes nothing
   here; a poll of an erased or answered turn returns `activity: null`.

### H3: `/stop`

1. **Grammar.** `ConversationAction.STOP` with pattern `/stop` (exact, no argument); `CONVERSATION[STOP] = RUN`; a
   `CLASSIFIED["conversation:stop"] = ("/stop", SAME)` row. The handler in `ConversationCommands.handle` asks an injected
   `stop: Callable[[], bool]` and returns `STOPPING_TEXT` or `NOTHING_RUNNING_TEXT` (two constants in `conversation_text.py`,
   the same words everywhere; parity asserts it). With no supervisor (`stop is None`, the terminal's own process) it answers
   `NOTHING_RUNNING_TEXT`, which is true: a local turn runs in that process and Ctrl+C is its stop.
2. **The flag.** `_stop_active()` on the supervisor sets `budget.stop_requested = True` on `self._active` and returns whether one
   existed. It is idempotent: a second `/stop` while the turn is still ending gets `STOPPING_TEXT`; one after it ended gets
   `NOTHING_RUNNING_TEXT`. The same callable goes to the supervisor's `CommandRunner` (app and terminal API) and to the Telegram
   loop's `ConversationCommands`.
3. **The boundary.** First lines of `ChargedChatModel.request`: `if self.budget.stop_requested: raise TurnStopped`. `TurnStopped`
   is a plain exception in `role_tools.py` (no new `ErrorCategory`: that would be a core change). It is checked before the call is
   counted, so a stop costs no model call, and it covers the first request too.
4. **The outcome.** `chat.py` catches `TurnStopped` before the generic `except Exception` (`:700`), sets `ChatOutcome.STOPPED`,
   and `_styled` maps it to `FALLBACK["stopped"]` (en and pt, like `budget`). The stored plan is
   `{"outcome": "stopped", "model_calls": n, ...}` through the existing path (`:707-720`). `state.effects` still render after the
   fixed line, so anything the turn already did (a calendar write, a held item) is reported by the code's own record lines. No
   run exists, so `RunStatus` is untouched. `action_hooks.after_turn` must not close or reopen an obligation for `stopped` (test).
5. **What a stop leaves alone.** No obligation is closed, held items and approvals stay held (the desk is not touched), nothing is
   retried: `_asks_again` and `_ask_attempts` treat `stopped` as final (`runtime.py:2736-2749`). A queued second question is not
   cancelled; it runs next, as R3 says.
6. **App.** `_state` maps outcome `stopped` to state `stopped`, category `null`, reply the fixed line (Q1).
7. **Terminal.** `/stop` must reach the supervisor while `john run` runs, so `HarnessClient` gets one method that posts the line
   through the chat route (a command, as H1c runs it) and returns the reply text; `session._dispatch` sends `stop` there when
   the lock is held and to the local channel otherwise. Esc and Ctrl+C keep their meaning (stop waiting, H2a Q4); the owner types
   `/stop` at the next prompt, or in another terminal or the app.
8. **Owner identity** is the transport's: the route's session, Telegram's paired owner. The text carries none. A forwarded or
   quoted `/stop` in Telegram is refused like any command (`owner_router.py:626`). A third party writing "stop" is source text
   and reaches no code path here.
9. **`lan`.** `lan_allows` (`api_lines.py:237-261`) is a fixed read-only set; `STOP` must **not** be in it, so a `lan` `/stop` is
   `403 lan_read_only` before the runner. A `lan` session sees the activity of its own turn through the same turn read, with the
   same closed fields.

### Orchestrator decisions (1 Dec 2026; Rodrigo: "keep H2b", "no need to overcomplicate it")

- **Q1, decided.** A stopped turn is state `stopped` in the poll, category `null`. The slice adds the state to `APP-api-v1.md` and
  `types.ts` itself (one line each); no separate contract commit.
- **Q2, decided.** A restart between `/stop` and the stored reply loses the flag and the question is asked once more (item 9 pins it).
  No migration.
- **Q3, decided.** `/stop` acts on the turn in `_answer` only, not on queued turns or background work.
- **Q4, the status card (added).** `john status` shows the published development numbers (H6-c, `pa.cli.evidence`), but the app
  server does not. The status route returns the same block, read through the same strict reader, and `types.ts` gains its type;
  the screen is Andrei's. Allowed: `src/pa/appserver/` (the status view and route), `app/src/api/types.ts`, `APP-api-v1.md`.
  Test: the route returns the committed `src/pa/evaluation/published/development.json` numbers, and `null` when the file is absent
  or invalid; nothing of the gold or the case texts reaches the response.

## Acceptance (ranked; each maps to a test)

1. **A dispatch in flight finishes.** A fake calendar tool whose write blocks on an event; `/stop` lands during it; the write
   completes and its receipt is read back; the turn then ends `stopped` before the next model call; the effect line is in the reply.
2. **Between two model calls.** A `FunctionModel` with a tool call then an answer; `/stop` after call 1: call 2 is never made
   (`budget.sent == 1`), plan outcome `stopped`, the reply is the fixed line, obligation and run rows are unchanged.
3. **Nothing running.** `/stop` with no active turn: `NOTHING_RUNNING_TEXT`, no flag set, and the next question runs normally (a
   stale flag must not stop a later turn).
4. **Double stop.** Two `/stop` in a row: both answer, one `stopped` outcome, one reply stored.
5. **From another interface.** An app turn stopped from Telegram's router and from the terminal API, and a Telegram turn stopped
   from the app: same outcome, same words in all three (extend `test_command_parity.py`; `test_c1` fails until classified).
6. **Third-party text never in a stage.** A turn that read a third-party email whose body holds a tool name, an injected "stage"
   line and a long string: every poll's `activity` holds only enum values, integers and a timestamp, no substring of the body
   appears in any response, an unknown tool name maps to `other`, and the tool arguments are never read (a spy on `args`).
7. **A stop cannot be forged or widened.** The text "/stop" inside an email or a forwarded Telegram message stops nothing; a `lan`
   `/stop` is `403 lan_read_only` and the turn runs on; a `lan` poll of its own turn shows the stage.
8. **Stop leaves state alone.** A held item and a pending approval exist before; both are unchanged after; no retry
   (`_ask_attempts`).
9. **Restart while stopping.** Drop the supervisor between the flag and the stored reply: after restart no stop is remembered and
   the question is asked once more with no duplicated effect (Q2's accepted limit, pinned by a test).
10. **Erasure and storage.** `/forget chat` during and after a turn: the poll gives `404` or `erased` with `activity: null`; a
    schema and row diff over a stopped and an unstopped turn shows no new table or column and no stage text in any row, log or
    `log_activity` line.
11. **Terminal.** `_wait` over a scripted poll sequence calls `on_stage` once per change and writes no extra line; a non-live
    terminal prints none; `/stop` with `john run` up reaches the supervisor, and without it answers "nothing running".
12. **App.** `types.ts` accepts `activity` and `stopped`; `pollTurn` ends on `stopped` as a final state.

**Boundaries:** `test_chat_boundaries.py` (`harness_client.py` stays regex-free), `tests/policy/test_appserver_boundaries.py`.

**Check commands:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright ; uv run pyright --pythonplatform Windows
uv run pytest tests/unit/test_turn_stage.py tests/integration/test_turn_stop.py tests/integration/test_command_parity.py tests/integration/test_chat_routes.py -q
uv run pytest -q
```

**GPU check (H3, orchestrator only, one at a time):** after the merge, a real `pa-qwen3.5-4b:8k` turn that makes at least one
tool call, with `/stop` sent during its first call, ends `stopped` at the next boundary; the reply is the fixed line and the GPU is
idle afterwards. The orchestrator adds a `tests/local/` case for it and quotes the real output in the integration notes.

**Evidence required:** test names and real command tails; the row diff of item 10; the GPU output.

**Out of scope / follow-ups:** cancelling queued questions or background jobs; interrupting a model call or a tool in flight; a
stage for non-chat roles (triage, extraction, briefing); a durable stop (Q2); the app screen and its wording (Andrei); Telegram
progress messages; Esc or Ctrl+C meaning `/stop`; a `john stop` verb.

## Implementer report

- Slice / branch / base to head commit: H2b + H3 (and the Q4 type), `slice/h2b-h3-activity-and-stop`,
  `d1c5aca` to the head commit of the branch (see `git log`).
- Files changed: `agents/role_tools.py` (`Stage`, `Family`, `FAMILY`, `TurnStopped`, `ChatBudget` stage
  fields, the boundary in `ChargedChatModel.request`); `agents/chat.py` (`STOPPED`, one `except`, one
  `_styled` key); `ops/runtime.py` (`_active`, `_stop_active`, `_activity`, `ChatDeps.activity`, binding
  to the Telegram loop); `appserver/chat.py` (`stopped` state, `_activity`); `channel/*` (`/stop`
  grammar, `CONVERSATION` row, handler, two fixed lines, fallback line, `set_stop` on the loop and
  channel); `cli/*` (`HarnessClient.stop` and stage labels, `LazyCliAsk.stop`, `stop_running`, spinner
  label setter, `/stop` session command and `john stop` verb, `voice` spec); `app/src/api/types.ts` and
  `harness.ts`; `APP-api-v1.md`, AD-38 Status, traceability; tests `test_turn_stage.py`,
  `test_turn_stop.py`, `tests/local/test_stop_local.py` (not run), and additions to the parity, route,
  harness, session, render, voice, screen, telegram-menu tests and five help snapshots.
- Contracts consumed / changes requested: no core, schema, `uv.lock` or policy change. `lan_allows` is
  untouched (so `/stop` is `403 lan_read_only`). Requested of the orchestrator: rebuild the app bundle
  (`npm ci`, `npm run build`: it rewrites `build_info.py` and `static/`) because `types.ts` and
  `harness.ts` changed; `tests/unit/test_app_build.py` is red until then (separate commit).
- Commands run (real output tails): see the final report.
- Acceptance evidence (item to test): 1 `test_h3_a_write_in_flight_finishes_and_the_turn_ends_before_the_next_model_call`;
  2, 3, 4, 8, 10 `test_h3_stop_between_two_model_calls_then_nothing_running_and_the_next_turn_runs`;
  5 `test_h3_stop_says_the_same_words_in_telegram_the_runner_and_the_terminal` and the `conversation:stop`
  row of `CLASSIFIED`; 6 `test_h2b_nothing_a_source_wrote_reaches_a_stage` and
  `test_an_unknown_tool_name_is_other_and_the_arguments_are_never_read`; 7
  `test_h3_a_lan_session_cannot_stop_and_sees_only_its_own_turns_stage`; 9
  `test_h3_a_restart_between_the_flag_and_the_reply_asks_the_question_once_more`; 11
  `test_h2b_on_stage_is_told_each_change_once_from_closed_fields_only`,
  `test_h2b_a_stage_change_prints_no_line_and_a_non_live_terminal_gets_no_callback`,
  `test_the_spinner_label_can_be_replaced_on_the_same_line`, `test_h3_stop_without_john_run_says_nothing_is_running`,
  `test_h3_stop_with_john_run_up_goes_to_the_supervisor_and_prints_its_line`; 12 (server side)
  `stopped` row of `test_e9_each_plan_outcome_maps_to_the_contracts_state`; the TypeScript side is not run.
- Failure cases covered / not covered: covered as listed. Not covered: a forwarded or quoted Telegram
  `/stop` (the existing c8 test covers the shared forwarded rule for every command, not this one by
  name); the GPU case (written, not run); the app screen.
- Limitations, assumptions, open questions: (1) Q4: the status route already returned the published
  numbers through the same reader (H6-c, tests c2); only the `types.ts` type was added, and the shape is
  the documented `{state: ...}` one, not null. (2) A `john stop` verb exists: the parity, help and
  menu contract tests require every session command to have one. It is the same line sent to the
  supervisor. (3) `/stop` is not in the five-command Telegram menu (an owner decision). (4) `/stop`
  while the reply is being stored answers "Nothing is running." (no model call is left). (5) `Chat.tsx`
  and `state/chat.tsx` (Andrei's) show a `stopped` turn as erased until they handle the state.
  (6) `/stop` needs the command runner, which needs the confirmation desk: in `john run` it exists.

## Review

- Verdict: approve, changes required or blocked
- Findings (severity, file:line, failure scenario, fix):
- Verified vs assumed:

## Integration (orchestrator)

- Merged as commit:
- Checks on the integrated commit (incl. the GPU check):
- Ledger updated (`docs/delivery/status.md`): human minutes, AI elapsed, GPU time, provider waits
