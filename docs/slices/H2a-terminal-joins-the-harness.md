# Slice H2a — the terminal joins the running harness (AD-38 R7)

## Brief

| Field | Value |
|---|---|
| Package / tasks | [AD-38](../decisions/AD-38-one-harness-three-interfaces.md) section 3 row H2a; R3, R7; S1, S5, S8, S10, S12; N5, N7, N8; H0 clarifications 7, 9. Contract: [APP-api-v1.md](APP-api-v1.md) "The terminal session (H2a, R7)", the `POST /api/v1/session` and `GET /api/v1/me` row, "Server notes" H2a. Deferred to H2a by [H1a](H1a-interface-routing.md) ("Review") and [H1b](H1b-confirmations-across-interfaces.md) ("H2a part D": the terminal prints the app code and reads it back; terminal API turns stay `confirm=False` until H2a). Replaces D11.13 (`beside_run`) |
| Owner / reviewer | Rodrigo (integration owner). Three-layer review plus a **security review** (new sign-in path, the owner's words over a socket, a token in a terminal, held changes decided from a terminal) |
| Base / branch | `546982f` on `integration/teacher-improvements` (HEAD `498113b` adds one plan line); every `file:line` re-traced on it. `slice/h2a-terminal-harness`, cut after the contract commit |
| Mode | fixture only: Starlette `TestClient`, real uvicorn on a free loopback port where a socket matters, a squatter socket, `VirtualClock`, offline `FunctionModel`. No live account, model or GPU |

**Start condition.** H1a merged (`9957f7e`, fixes `27d0031`). **H1b merged** (S0 `889f0aa`, A `a4b3edb`, B `31f6931`,
C `528c145`, D `ab08297`): the desk, app code store, confirmation and approval routes exist and accept a `terminal`
session (`confirm.py:460-462`, `approve.py:491-494`). **H1c runs in parallel and is unmerged**: until it lands the
chat route answers every command `LATER_UPDATE` (`chat.py:71`, `:580-589`), so the terminal's `/` commands stay in its
own process (Q1); the held-item client is generic over `kind`, so H1c's `command` items need no change here. The
contract commit is on the branch. **Records** (last commit): traceability `H2a` (`traceability.toml:1275-1278`),
`status.md:158`, AD-38's Status line and its `decisions/README.md` row (lessons, 18 Nov).

### Today (traced on `546982f`)

**There is no `john ask` verb** (none in `parser.py`, `program.py`, `app.py`): the name means free text typed or piped
into the `john` session (`open_world` `program.py:724`, `Session._free_text` `session.py:444`, `LazyCliAsk.answer`
`lazy_ask.py:61`). This brief says "the terminal".

1. **`john run` up.** Local model: `RUNNING_LINE` (`lazy_ask.py:27`, `:64-65`). Hosted: `beside_run`
   (`program.py:991`, `:761`, `:985`) skips the lock (`ask.py:142`), takes `john-model` (`:147`), stores a
   `cli_<uuid>` turn (`:193`) and runs a second model; the supervisor never selects `cli_` turns (`chat.py:296-300`).
   `_memory_voice` (`program.py:813`, `:840`) is a second model user too.
2. **Approve and deny run in the terminal's process** from the stored `/approve` line: `_approve` `session.py:897`,
   `_approve_line` `:942`, `_confirm_code` `:965` (last 4 of the nonce), `_deny` `:890`, `_reissue` `:984`; piped
   input never approves (`:906-910`). Held-change y/N is `CliAsk.confirm_pending` (`ask.py:154`) via
   `CliConfirmations` (`program.py:962-972`).
3. **Server.** `sign_in` redeems only `login.json`, answer `{"schema","token"}` (`api.py:146-165`, `server.py:95`,
   `runtime.py:1604`); limits 30/90 days for all (`auth.py:33-34`, `:282`); `Sessions.open` refuses terminal+`lan`
   (`:264-265`); `/me` has no labels (`api.py:113`); `sign_out` purges rates, codes, answered records
   (`api.py:167-181`). No terminal slot. Predicate: `run_app_command` (`app.py:1305`, `:1324-1335`), `pid_alive`
   (`:1282`), `read_listening` (`server.py:83`), `lock_is_held` (`run_status.py:65`).
4. **The desk is terminal-ready, the supervisor is not.** `HeldChanges.answer` accepts `TERMINAL`
   (`held_changes.py:559-563`; site chat `:711`), but `confirm=` is Telegram and app only (`runtime.py:3058-3063`) and
   `_hold_without_a_channel` holds only for `APP` (`:2719-2728`): a terminal API turn holds nothing ("unavailable
   here", S12).

**Goal (one sentence):** while `john run` runs, a terminal question goes to the supervisor's one model user through
the local API (signed in through the terminal slot, nothing shown or typed), a change it holds is decided in the
terminal through H1b's desk and app codes, background proposals are approved and denied through H1b-D's routes, every
failure is one typed sentence, `beside_run` is gone, terminal sessions end after 12 h idle and 24 h in all, and with
no `john run` the terminal works alone as today.

### Design

1. **Two modes per question.** `LazyCliAsk.answer`: lock **not** held → local `CliAsk` unchanged (`cli_` turns, y/N
   via `CliConfirmations`, book codes, `SESSION_BUSY_LINE`, database cap). Lock **held** → `pa.cli.harness_client`
   (new); the builder is never called, no model library imported; failure is one typed refusal, never a model. A
   question begun on the API ends there. `CliAsk.answer` keeps a lock check as backstop (`api_not_listening`, no
   model).
2. **One predicate.** New stdlib-only `appserver/files.py`: path helpers, `HOST`, `find_running_app(settings, db, *,
   held, alive) -> int | None` (`run_app_command`'s condition unchanged; `server.py` re-exports; `pid_alive` moves to
   `ops/run_status.py`). Talk only to `http://127.0.0.1:<port>`; re-read per question.
3. **Sign-in.** `LoginCodes(terminal_login_file(data_dir), clock).mint()` (256 bits, SHA-256 on disk, two minutes,
   once, slot lock), posted at once; the slot that holds the code sets the interface; answer
   `{"schema":1,"token","interface":"terminal","origin":"loopback"}`; body fields `interface`, `slot`, `origin` are
   ignored. A client lock `login-terminal.client.lock` spans mint, post and proof (5 s, `signin_busy`). The token
   stays in memory and is signed out in `World.close` (`program.py:708`, `DELETE`, 1 s, errors ignored). A `401` = one
   fresh sign-in and one repeat; a second is `signin_refused`.
4. **Proof it is John's, before any text.** Design 2; the code left the slot (`LoginCodes.holds`, constant-time, under
   the lock); `GET /me` says `terminal` and `loopback`. Else sign out, send nothing, `api_not_john`.
5. **Ask and wait.** Body exactly `{"client_id","text","language"}`: fresh lowercase UUID4 per line, `en`/`pt`/`null`,
   UTF-8 with `ensure_ascii=False`; over 4,096 characters or 16,384 bytes is `too_long` before any request. One repeat
   of a `POST` that got no response, same `client_id` (`repeated: true`, `chat.py:538-573`); a received response is
   never repeated. Poll `GET /chat/turns/{id}` after `poll_after_ms` (clamped 250 ms to 10 s) to a final state; cap 12
   minutes. `httpx.Client(follow_redirects=False, trust_env=False, Timeout(10, connect=2))`, injectable transport; a
   `3xx` is `api_not_john`. `activity` stays unread (H2b).
6. **Print and refuse.** Spinner while waiting; `answered` is `Reply(text, model=text, records=())` in the gutter
   (`session.py:524`); `refused`, `expired` (apology, or `no_answer_in_time`), `erased` print their fixed lines.
   Failures are `PaError`s from the ask port, drawn by `_free_text` (`session.py:458-461`). `voice._reword_refusal`
   shows a message only from the client's table or the new `auth.error_messages()` (closed, over `_ERRORS`
   `auth.py:56`), else the category's generic copy. Client keys: `api_off`, `api_not_listening`, `api_starting`,
   `api_not_john`, `signin_refused`, `signin_busy`, `api_lost`, `not_received`, `too_long`, `unreadable`,
   `no_answer_in_time`, `answer_erased`, `question_forgotten`.
7. **Stop (Q4).** Esc (`_Stopped`, `session.py:518`) and Ctrl+C end the wait, not the question. The client keeps at
   most 5 turn IDs; before the next line `late_answers()` reads each once. `LocalOwnerChannel` gains `stop_waiting`
   and `late_answers` (like `confirm_pending`, `local_channel.py:305`).
8. **Held changes from a terminal turn.** After `answered`, `confirm_pending()` reads `GET /confirmations`, keeps
   items with this turn's `turn_id` (Q14), and at an interactive terminal only, for each: show the `preview` parts as
   code-written lines (`quoted` parts marked as quoted text); send the item's `digest` back unchanged. `tap`: y/N, No
   default (`session._confirm` `:1225`) → `POST /confirmations/{id}` `{"answer","digest"}`. `code`: `POST
   .../{id}/code`, **print the app code and read it back** (`ui.read_line`, empty cancels), answer with `code` (the
   contract's flow, N5; never a book code). **No person at it (N7, Q6):** non-interactive stdin never prompts and
   never answers (a piped "y" cannot approve); one fixed line says the change is held and expires in ten minutes.
   Refusals (`already_decided`, `stale_revision`, `approval_expired`, `404`, `429`, wrong code) are typed sentences
   from `error_messages()`.
9. **Approve and deny by ID (H1b-D, Q13).** App up and stdin interactive: `/approve <id-prefix>` and `/deny
   <id-prefix>` resolve the action ID from the local read (`session.py:1086`), then `GET /approvals/{id}` (card,
   `payload_hash`), `POST .../code`, print and read back the code, `POST .../{id}` `{"payload_hash","code"}`; deny is
   `POST .../deny` with the hash, no code. No nonce, `/approve` line or `reissue` here. The pasted three-value line,
   `reissue` and every other `/` command stay local until H1c; no `john run`, or app unusable: today's path,
   unchanged.
10. **S10.** `Sessions._live` (`auth.py:273`) takes limits from the interface stored at `open`: `TERMINAL_IDLE = 12
    h`, `TERMINAL_MAX = 24 h`; app unchanged; boundary exclusive (11:59:59 live, 12:00:00 gone); polling renews idle,
    nothing renews the total; the client re-signs in on `401`.
11. **Supervisor hunks** (the only `runtime.py` change beyond `_build_app`, `:1580-1611`): `_chat_turn` `confirm` also
    for `TERMINAL`, never `lan` (`:3058-3063`); `_hold_without_a_channel` (`:2707-2728`) holds for a non-`lan` `APP`
    or `TERMINAL` turn, binding channel and `asked_in` the turn's interface; update the comments at `:3055-3058` and
    `:2707`.
12. **Retire `beside_run`:** `lazy_ask.py:37-64`, `ask.py:93-97`, `:142`, `program.py:761`, `:985`; `RUNNING_LINE`
    leaves `src/`; `_hosted` goes if unused; `_memory_voice` returns None whenever the lock is held.
    `SESSION_BUSY_LINE` and `john-model` stay for local mode.
13. **Secrets and structure.** Login code and token never reach stdout, stderr, a log (`httpx`/`httpcore` DEBUG too),
    history, disk, a `repr` or an exception; the slot holds only a hash and is gone after sign-in; no question text in
    a log. The app code is shown once on purpose, never logged or stored. `harness_client.py` joins `CHAT_MODULES`
    (`test_chat_boundaries.py:38`): no `re`, no phrase list.

### Open choices (the slice builds the recommendation unless Rodrigo records another)

- **Q1.** `/` commands while `john run` runs: questions, held items and approve/deny by ID through the API, the rest
  local until H1c. Alt: hold H2a for H1c. Rejected: send commands now (`LATER_UPDATE`).
- **Q2.** Proof of John: design 4 (alt: predicate only; rejected). **Q3.** Two terminals: a client sign-in lock.
  **Q4.** Ctrl+C stops waiting only, late answer next line. **Q5.** Retire `beside_run` now, commits A, B, D, C: H1b
  removed the old cost (terminal holds). **Q6.** "No person at it": client friction only (alt: a body field; rejected,
  N7). **Q7.** Refusal words from `error_messages()` only. **Q8.** Start race (a local answer in flight as `john run`
  starts): accepted. **Q9.** Wait cap 12 minutes. **Q10.** No Telegram: not waiting for H1a-2. **Q11.** No `john ask`
  verb. **Q12.** One predicate, `find_running_app`.
- **Q13.** Approve/deny with `john run` up but the app unusable: today's local path (no model, no regression). Alt:
  typed `api_not_listening`; stricter, but no approving while the app is off.
- **Q14.** Prompt only for this turn's items (alt: all; re-prompts old ones every question). **Q15.** `confirm` always
  on for terminal turns; the client leaves items held when non-interactive.

### Build, paths, contract

Four commits, each green alone (ruff, format, pyright Linux and `--pythonplatform Windows`, its tests), `H2a: <part>
<summary>`, order A, B, D, C; review once after C. **A** server: `appserver/auth.py`, `api.py`, `server.py`,
`files.py` (new), `ops/runtime.py` (`_build_app`), `ops/run_status.py`, `app.py`. **B** client:
`cli/harness_client.py` (new), `lazy_ask.py`, `program.py`, `local_channel.py`, `session.py`, `voice.py`. **D** desk:
`harness_client.py`, `session.py`, `runtime.py` (design 11). **C** retire: `lazy_ask.py`, `ask.py`, `program.py`,
`docs/operations.md`, `docs/delivery/`, AD-38, README. Tests: `tests/integration/test_terminal_harness.py`,
`tests/unit/test_harness_client.py` (new); additions to `test_appserver_auth.py`, `test_cli_startup.py`.

**Consumed, not edited:** `appserver/chat.py`, `confirm.py`, `approve.py`, `codes.py`, `views.py`,
`channel/held_changes.py`; `pa.core`, `CLI_CHAT_ID`, `MAX_TURN_CHARS`, `MAX_BODY_BYTES`, `LoginCodes`.
**Forbidden:** any `pa.core`, migration, `uv.lock`, `pyproject.toml` or action-policy change; `runtime.py` beyond
`_build_app` and design 11; a new route or a change to what one accepts; any prompt, tool or template change (not
model-facing: no `-m local_model`); a call of `reissue`, or a nonce, `/approve` line or book code read, built, sent or
shown by the client; any fallback from the API to a model; commands through the API (H1c), `activity` (H2b), `/stop`
(H3); live calls, GPU, `%LOCALAPPDATA%\personal-assistant-agent\`.

**Orchestrator contract commit** (`APP-api-v1.md` "The terminal session"; no core, migration, `uv.lock` or policy
change): (1) body cap: four-byte characters can pass 16 KiB (`413 invalid_input`); send UTF-8 without `\u` escapes and
check the size first. (2) Replace "its commands go through the same chat route" with: H2a sends questions, held items
and approve/deny by ID through the API; other `/` commands stay in the terminal's process until H1c. (3) Amend
"approving by ID with the code's last four characters ... never reach the API": while `john run` listens, interactive
`/approve <id-prefix>` and `/deny <id-prefix>` use the approval routes (the terminal prints the app code and reads it
back); the pasted three-value line and `reissue` stay local. (4) Correct the notes saying a terminal turn holds
nothing (H1b brief line 368, the `runtime.py` comment). (5) Grant the two hunks of design 11.

### Acceptance behaviour (each item maps to a test and names the defect it catches)

**A, server.**
- **A1.** A terminal-slot code signs in with `interface: terminal`, `origin: loopback`, `/me` agrees; an app-slot code
  gives `app`; body fields `interface`/`slot`/`origin: lan` change nothing. *Catches: a label from a request field.*
- **A2.** Slots never spoil each other (either order); the terminal slot keeps the APP-1 rules (wrong code `401` burns
  no live code; valid at 1:59, refused at 2:00; a code is not found in the other slot).
- **A3.** S10 idle: terminal session live at T+11:59:59, gone at T+12:00:00 by `Sessions.info` and the guard (`GET
  /me` `401`); an app session still live. *Catches: one limit for all; off-by-one.*
- **A4.** S10 total: used every 6 h, live at T+23:59:59, gone at T+24:00:00; app 30/90 days unchanged
  (`test_appserver_api.py:2318`); limits follow the interface stored at `open`, nothing a request sets.
- **A5.** `lan` never meets the terminal: `Sessions.open(TERMINAL, LAN)` raises; a structural test finds every
  terminal `open` in `pa.appserver` passes `LOOPBACK`; `test_chat_routes.py:1207` stays green. *Catches: a terminal
  session reachable from the LAN.*
- **A6.** Sign-out: `204`, token `401`, rate, app codes and answered records gone. A terminal turn is
  `terminal:<client_id>` on `CLI_CHAT_ID`, answered, nothing to Telegram (E1 style, `test_chat_routes.py:1108`); an
  app token's is `app:` on `APP_CHAT_ID`.

**B, client.**
- **B1.** Valid file and lock: requests go only to `http://127.0.0.1:<port>`. No file, damaged file, other port, dead
  pid (`api_not_listening`), app off (`api_off`): zero bytes sent, its sentence. API down (refused connection) before
  sign-in: `api_not_listening`.
- **B2.** Stale lock (file present, not held), squatter on the stale port: answered locally, the squatter gets no
  byte.
- **B3.** Squatter (`free_port`, `squat`, `test_appserver_api.py:1587-1600`) answers `200`+token, HTML, `421`, `307`:
  each `api_not_john`; the code is still in the slot after `200`; no question text reaches it. *Catches: the owner's
  words sent to a program that is not John.*
- **B4.** Proxy variables set to an unreachable address: still reaches 127.0.0.1; a redirect is not followed.
- **B5.** Sign-in proof order; `/me` saying `app` or origin `lan`: token signed out, nothing posted. Two terminals in
  two threads: two tokens, no `401`, own replies; `john app` minting spoils neither.
- **B6.** One `POST`, clamped polls, none after a final state; each final state drawn.
- **B7.** Replay: response dropped once after the server stored the turn → one repeat, `repeated: true`, one turn;
  both failing → `not_received`, no third try. *Catches: a duplicate turn.*
- **B8.** Stale session: the session ends mid-poll (clock past 24 h; separately a replaced `Sessions` as after a
  restart) → `401`, one re-sign-in, same `turn_id`, old token `401`; a `401` on the `POST` → one re-sign-in, same
  `client_id`, one turn; a second `401` → `signin_refused`, no loop.
- **B9.** Esc and Ctrl+C end the wait within one interval, no request after, token valid, no re-post; the late answer
  shows once next line; at most 5 kept.
- **B10.** 4,096 × "é" accepted; the longest four-byte run within 16,384 bytes accepted, one more `too_long`, no
  request; 4,097 ASCII `too_long`; lone surrogate `unreadable`; forced `413` `too_long`; `pt`/`en`/other send
  `"pt"`/`"en"`/`null`, never `400`.
- **B11.** Each server refusal (four `429`s, `secret_shaped`, six `503`s, poll `404`, dropped connection) is one typed
  result; a message outside `error_messages()` is replaced; no traceback, no model.
- **B12.** No secret on the terminal or in logs: login code and tokens absent from stdout/stderr, caplog at DEBUG
  (`httpx`, `httpcore`), files under the data folder and `tmp_path` (byte scan), history, `repr`, exceptions; no
  question text in a log; slot file gone after sign-in.
- **B13.** `/quit`, Ctrl-D and two Ctrl-C send `DELETE` (token `401`); server gone: no raise. `harness_client.py` is
  in `CHAT_MODULES` and passes.

**C, retire.**
- **C1.** Lock held, `ollama` and `anthropic`: through the API; a failing builder never called; no model request from
  the terminal; no `cli_` turn. Every B1, B3, B11 failure: no model built or called, no turn stored. *Catches: a
  fallback that makes the terminal a second model user when the API is down.*
- **C2.** Lock held, `PA_VOICE=model`, hosted: `/memory` is the code-written listing, no model call. `RUNNING_LINE`
  and `beside_run` are absent from `src/`; no output tells the owner to stop `john run`; `docs/operations.md` says
  what the terminal does beside it.
- **C3.** No lock: local `CliAsk`, y/N, book codes, `SESSION_BUSY_LINE`, database cap as today (`test_john_ask.py`,
  `test_john_cli_session.py`, `test_confirmations_cli.py`, `test_chat_confirmations.py` pass). Lock taken between the
  check and `CliAsk.answer`: `api_not_listening`, no model.
- **C4.** API path leaves `pydantic_ai`, `fastmcp`, `mcp`, `openai`, `anthropic`, `uvicorn`, `pa.cli.ask` out of
  `sys.modules` (fresh interpreter, style of `test_cli_startup.py`).

**D, held changes and approvals.**
- **D1.** A tainted terminal turn asking for a calendar write or task edit is held (`asked_in: terminal`), not
  "unavailable here": preview, y/N, `y` posts the item's digest and prints the reply, `n` changes nothing, the item
  leaves the list; a `lan` turn still gets neither `confirm` nor a hold; Telegram and app turns unchanged (H1b-A's
  limit and hold tests extended, not loosened).
- **D2.** A site proposal (code kind): code minted and printed, read back, the right code applies it; a wrong code is
  `400` typed, the item stays, the third wrong try purges; the book code never appears in stdout; a fake `command`
  item of H1c's shape takes the same path.
- **D3.** Non-interactive stdin: nothing prompted or answered (a piped `y` or code changes nothing), one fixed line,
  item still listed. *Catches: a script approving a held change.*
- **D4.** A code from another session: an app session's code typed in the terminal is a wrong code (`400`), the app's
  stays usable; the reverse too. *Catches: codes crossing interfaces.*
- **D5.** Replay: same answer twice → one change, `repeated: true`; a different answer → `already_decided`; answered
  in the app meanwhile → `already_decided`, no change. Stale digest → `stale_revision`; past window →
  `approval_expired`; held edit after a restart → `404` "no longer held"; items of other turns or interfaces are not
  prompted.
- **D6.** `/approve <prefix>` with the app up: card read, code printed and read back, approval posted with the card's
  hash, audit prefix `terminal:button:`; H1b-D's `reissue` and typed-line spies plus one on this client fail on any
  call. Wrong code, expired code, another session's code, replay and a Telegram decision meanwhile each give a typed
  sentence and no second approval. *Catches: a one-tap approve; a nonce on the terminal.* `/deny <prefix>` posts the
  hash, no code; the action is not proposed again.
- **D7.** App unusable with `john run` up: approve/deny take today's local path (Q13); the pasted three-value line and
  `reissue` run locally with or without the lock. No `john run`: `CliConfirmations` prompts, book codes and last-4
  approve unchanged, no client built.

### Checks (CPU only; never `-m local_model` or a probe)

Per commit: `uv run ruff check . ; uv run ruff format --check . ; uv run pyright ; uv run pyright --pythonplatform
Windows ; uv run pytest tests/unit tests/policy tests/contract -q`, plus the touched integration files unpiped
(`test_appserver_*`, `test_chat_routes`, `test_harness_client`, `test_cli_startup`, `test_terminal_harness`,
`test_john_ask*`, `test_john_cli_session`, `test_cli_keyboard_session`, `test_interface_routing`,
`test_confirmation_routes`, `test_approval_routes`, `test_confirmations_cli`, `test_chat_confirmations`,
`test_chat_boundaries`). Read each summary line, not a piped exit code; over two minutes, background and wait once;
the full integration suite runs once, in the merge gate.

**Evidence:** the item → test map A1 to D7; commit hashes; real command tails; the C4 probe and the C2 source scan; the sentence
table as built; the new `Sessions` constants; the B12 scan; the D6 spy result; files changed.

**Tests changed on purpose, not loosened:** `test_john_ask.py:337` (lock held, no file → `api_not_listening`, no
model, no turn); `test_john_ask_beside_run.py` flag tests (`:83`, `:105`, `:122`, `:202`, `:212`) become C1 and C2
(its spend and two-writer tests `:242`, `:284`, `:328` stay); `test_appserver_api.py:458` and `:2287` gain `interface`
and `origin`; `CHAT_MODULES` gains `harness_client.py`; `test_appserver_boundaries.py` scans `files.py`; H1b-A's
terminal `confirm=False` assertions become D1.

**Accepted limits:** other `/` commands run in the terminal's process (a second writer) until H1c; API result lines
have no record bars; other locales send `language: null`; Q8's race; late answers live in memory (5); a `POST` that
failed twice has no turn ID; an unanswered terminal hold expires in ten minutes. **Out of scope:** H1c (commands,
parity test, H1a replay item 3), H2b, H3, H1a-2.

## Implementer report, Review, Integration

Sections as in `docs/slices/TEMPLATE.md`, left empty for the implementer, the reviewers and the orchestrator.

**Named follow-ups (security review, 30 Nov 2026; no code in H2a):**
- The login code is posted before the peer is proven. A pre-proof needs an unauthenticated hello
  endpoint; the code is one-use, lives two minutes and only John's server can redeem it.
- A code typed through the relay's `input()` can reach the POSIX readline history.
- Esc races the next question: fix with a generation counter.
- B12 is structural, because the test transport skips httpcore. httpcore 1.0.9 was read and does not
  log request headers or bodies.
- `LoginCodes.redeem` gives a 500 on a lone surrogate (existing code, an app item).
- `LocalOwnerChannel` has three `getattr` dispatches (`stop_waiting`, `late_answers`, `approve_by_id`).
- A held item from a terminal turn can be decided only in the app or the terminal: Telegram gets no
  notice for it, so the non-interactive line names the app only.
## Orchestrator decisions (30 Nov 2026)

Every open choice takes the brief's recommendation: Q1 (questions, held items and approve or deny by
ID through the API; the other `/` commands stay local until H1c), Q5 (retire `beside_run`, commits
ordered A, B, D, C), Q6 and Q15 (`confirm` always on for terminal turns; non-interactive stdin leaves
items held and says so), Q13 (today's local path when the app is unusable), Q14 (prompt only for the
items of the turn just asked), and Q2 to Q4 and Q7 to Q12 as in the draft. The five contract items are
granted to this slice: the `APP-api-v1.md` notes (body cap, commands, the verb sentence, terminal
turns hold), the correction of the H1b brief line and the `runtime.py` comment, and exactly the two
`runtime.py` hunks in `_chat_turn` and `_hold_without_a_channel`. H1c and H1a-2 run in parallel; the
orchestrator resolves overlapping hunks at merge.
