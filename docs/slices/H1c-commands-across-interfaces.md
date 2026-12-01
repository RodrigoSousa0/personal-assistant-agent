# Slice H1c — commands across interfaces (AD-38 R4, R7, S2, N3, N5)

## Brief

| Field | Value |
|---|---|
| Package / tasks | AD-38 section 3 row H1c: rule R4 (one command grammar), S2 and N3 (which commands are held), N5, the H1a follow-up "terminal `/approve` replay" and the H1b follow-ups (`command` kind D3, forget confirms D4, `desk.sweep` at erase time). Contract: `docs/slices/APP-api-v1.md` "A command" (`:448-520`), "Confirmations" (`:755-790`), H1c server note (`:1099`) |
| Human owner / reviewer | Rodrigo (integration owner). Three-layer review plus a security review (the command path is the app's first write path to harness state) |
| Base | `546982f` of `integration/teacher-improvements` (H1a, H1b-A..D merged) |
| Branch | `slice/h1c-commands` |
| Mode | fixture only. Starlette `TestClient`, `FakeOwnerChannel`, `VirtualClock`, fake adapters. No live account, no model, no GPU |

**Goal (one sentence):** Every command of the owner router runs in the app (and in a terminal API
session) through the supervisor's one `LocalOwnerChannel` with the same reply and refusal as Telegram
and the terminal, except the named exceptions, which are held as confirmation items and decided with
an app code; a parity test over the three interfaces proves it.

**Allowed paths:** new `src/pa/channel/held_commands.py`, `src/pa/channel/api_commands.py`,
`tests/integration/test_command_routes.py`, `tests/unit/test_held_commands.py`. Changed:
`channel/held_changes.py`, `channel/card_parts.py` (one renderer), `cli/local_channel.py`,
`appserver/chat.py`, `appserver/api.py` (`features`), `app.py`, `ops/runtime.py` (command deps,
erase-time sweep). Additive only: `item_id: str = ""` on `SitesReply`/`SiteProposal`
(`web/commands.py`) and `ToolsReply` (`channel/tools_commands.py`). Tests:
`test_command_parity.py`, `test_chat_routes.py` (the G6 rows), `tests/policy/test_appserver_boundaries.py`,
`test_owner_authority.py`. Docs: `APP-api-v1.md`, AD-38 (Status, N3 sentence), `docs/decisions/README.md`,
`docs/delivery/traceability.toml` (entry H1c).

**Frozen contracts consumed:** `pa.core` (`OwnerInterface`, `TrustedChannel`, `ErrorCategory`),
`ApprovalService.record`, `InterfaceCodeProof`/`ProofVia`, `ConfirmationBook`, `AppCodes`/`AnsweredRecords`,
the desk's `answer`, `lookup`, `items`, `sweep`, `count`. Only the desk gains the new kind.

## Today's state (traced on 546982f)

1. **App chat route.** `_post` (`appserver/chat.py:519`) runs no command. After the secret-shape step
   (`:578`) a line the router does not read as a question gets `executed: false`: `source_unavailable` +
   `LATER_UPDATE` for a parseable command (`:71`, `:584`), the router's sentence for an unparseable one
   (`describe_line`, `api_lines.py:201`). The app's bare `/approve` is refused (`:575-577`). The replay
   record (`ChatRecords`, `:104-143`) is in memory, 24 h, no text. **No command is held and none runs.**
   `FEATURES` names `commands` (`api.py:47`); `features()` never emits it (`:102`).
2. **Terminal.** `LocalOwnerChannel` (`cli/local_channel.py:112`) routes with a throwaway
   `InMemorySeenMessages` and a fresh `cli_<uuid>` per line (`:172`, `:214`). Holds bind to `CLI_CHAT_ID`
   (`:272`, `:282`) and the book code is in the reply. It builds its own `SitesService`/`ToolsService`
   unless given them. Errors are `str(exc)` (`:260`), not Telegram's fixed text.
3. **Telegram.** `OwnerChannelLoop.process` (`channel/inbound.py:339-390`) routes with
   `DurableSeenMessages` (`owner_router.py:507`, survives a restart), refuses forwarded or quoted lines
   (`owner_router.py:626`) and sends fixed refusal text. Minimal replies change only `/memory`
   (`inbound.py:126`, `:463`).
4. **Supervisor.** No command router. It owns the shared `SitesService` (`app.py:896`), `ToolsService`
   (`:910`), `ConfirmationDesk` (`:926`) and `AskDeps.log`/`.profile` (`runtime.py:415-440`), which
   `ConversationCommands` needs (`commands.py:428`). The heartbeat sweeps the desk (`runtime.py:1613`);
   forget does not (H1b follow-up 3).
5. **The desk** has six kinds (`held_changes.py:106`), `CONFIRM_WITH` (`:123`), five books (`:236`),
   `sweep` (`:799`), `count` (`:876`), `_take_and_apply` (`:685`). A `command` kind needs a member, a
   `CODE` entry, a book, a preview, an apply case, a sweep verdict and a `count` branch. `confirm.py`
   and `codes.py` are generic on `kind`.
6. **Proposals.** `/sites add|remove` and `/sources disconnect` already make a desk item when the
   binding's `chat_ref` is `john-app` (`interface_of`, `web/commands.py:244`, `source_admin.py:107`).
   Only the reply is wrong for the API: it carries the book code and `/sites confirm <code>`
   (`web/commands.py:240-253`), and nothing carries the item ID.
7. **Boundary.** `pa.appserver` may not import `pa.actions` or `pa.web`
   (`test_appserver_boundaries.py:132-170`), so the route calls the runner through an injected port,
   as `ChatDeps` does for `connection` and `wake`.

## Design (fixed unless marked "orchestrator decides")

### 1. One behaviour per router request, decided on types

`held_commands.behaviour(routed)` maps the router's typed result (class and action enum, never text)
through one closed table to `RUN`, `PROPOSE` (make a service item, drop the code), `HOLD(kind)` (a
`command` item), or `REFUSE`. Unlisted means `REFUSE` (fail closed). The table:

| Router result | In an API session |
|---|---|
| `/sites add`, `/sites remove`; `/sources disconnect` | `PROPOSE`: run through the service with the session's chat ref; answer `held` with the item's ID; never the code or its text |
| `/forget chat confirm`; `/memory forget <id> confirm`; `/memory forget <id> messages confirm`; `/skills enable`; `/skills learning on`; `/sites refresh`; `/sources include-sender` | `HOLD`: kind `command`, `confirm_with: code` |
| `/sites confirm`, `/sources confirm` | refused earlier by the secret shape (`chat.py:578`), unchanged |
| bare `/approve` | app: refused (`:577`, unchanged); terminal: runs (H0 clarification 4) |
| everything else (views, task edits, `/accept`..., `/deny`, `/correct`, `/pause`, `/resume`, `/new`, `/memory` show, forget and pin previews, `/skills disable|learning off`, `/sources exclude-sender|test|connect`, `/mcp disable|off`) | `RUN` |
| `/mcp add|enable|on|review|try|forget` | `RUN`: the router's own "terminal only" answer (AD-29) |
| a `lan` session | only the read-only set runs (below); any other result is `403 lan_read_only` |

The `lan` read-only set is a fixed list of `(class, action)` pairs: `/status`, `/tasks`, `/why`,
`/plan`, `/help`, `/skills` list and detail, `/sites` list, `/tools`, `/sources`, `/sources senders`,
`/sources <name>`, `/mcp`, `/mcp <server>`, `/memory` show. (The contract's `/inbox` is not a router
command; fix that line.)

### 2. `HeldCommand` and the `command` kind

- `HeldCommand(kind: HeldCommandKind, argument: str)` is frozen. `kind` is a closed `StrEnum` (one
  member per held row above). `argument` is the router-parsed token (skill name and version, note ID,
  sender, host), already stripped of control characters by the router. `digest()` is the canonical hash
  of `(kind, argument)`; `subject` is `command:{kind}:{argument}` so a newer identical request keeps the
  item's ID (book rule).
- `CommandHolds` wraps `ConfirmationBook[HeldCommand]` under its own lock, with `held`, `decided`,
  `purge`, `take`, as the sites and disconnect services do. Binding is
  `Binding(owner, interface, chat_ref)`; `asked_in` is the session's interface; `turn_id` is empty.
- The desk gets `ConfirmationKind.COMMAND` (`CODE`), a seventh `_Book`, and a take-and-apply case.
  Apply re-runs the request through the same `LocalOwnerChannel` branch Telegram's service uses and
  returns its reply; a typed refusal after the take is `not_applied` (H1b rule). A No takes the item
  and applies nothing.
- Card: `card_parts.command_parts(kind, argument)`: a fixed label per kind (code-written, `pt`/`en`)
  and the argument as a `quoted` part with `origin: owner`, never cut (N2). For the forget confirms the
  card says what is erased "as of now" and never lists counts it cannot keep true; the digest does not
  include counts (Telegram's confirm previews again and erases what is there; same here).
- `sweep`: a `command` whose target is gone (a note for a forget, a skill for enable) is dropped.
  `count(scope)`: a note scope counts the held forget-confirms for that note (so the H5a preview says
  they go too); a chat scope counts none (a command holds no chat text).
- No model-facing change. `hold_command` has exactly one caller, the runner.

### 3. `LocalOwnerChannel` (additive; the terminal alone is unchanged)

`chat_id: str = CLI_CHAT_ID` replaces the literals at `:272`/`:282` (the app's holds bind to
`john-app`); `seen` (the supervisor passes `DurableSeenMessages`, so a replay is refused by the router,
atomically and across a restart, keyed on the transport ID and never on the nonce: this closes H1a
security item 3); `run(..., message_id=)` (the API passes `app:<id>` or `terminal:<id>`, so the audit ID
of `/deny` and `/approve` carries the interface, N4); a `hold` seam called after `route` and before any
service runs; in the API path a refusal is Telegram's fixed sentence, never `str(exc)`.

### 4. Runner and route

`pa.channel.api_commands.CommandRunner.run(line, *, interface, origin, message_id, language, minimal)`
returns `CommandOutcome(kind: done|held, executed, category, reply, confirmation_id)`. It lives outside
`pa.appserver` because it writes, caches a `LocalOwnerChannel` per `(control connection, interface)`
(the connection comes from `interface_connection()` at call time and only `/correct` uses it; none is
`source_unavailable`, as the terminal without a pairing), and is built once in `app.py` beside
`confirmations` from the shared sites, tools, desk and `ConversationCommands(ask.log, ask.profile)`. It
reaches the route as `ChatDeps.commands`. Commands need no paired Telegram channel and no model.

In `chat.py` the `LATER_UPDATE` step becomes: the `lan` check first (before any read), the runner call
in `blocking(...)`, the contract's `command` or `held` JSON, then the replay record (`executed`,
`category`, the held ID; never text). An in-flight claim per transport ID (as `confirm.py`'s flights)
makes a double post wait and answer `repeated`. After an erasing command the runner calls `desk.sweep`
at once (the heartbeat stays the backstop). `features()` lists `commands` when the runner is wired.
Delete `LATER_UPDATE` and its tests.

### 6. The parity test (`test_command_parity.py`, extended)

Three rigs over identical synthetic worlds: Telegram (the loop), terminal (`LocalOwnerChannel`
alone, today's rig) and app (a `TestClient` over `create_app` with a real runner). The route is run
once with an `app` session and once with a `terminal` session. The table is built from the router's
grammar tables, so a new command fails until it is classified `SAME`, `HELD(kind)`, `APP_REFUSED` or
`SECRET`. `SAME` compares reply words (`same_words`) and category; a refusal compares the fixed
sentence. `HELD` expects Telegram or the terminal to run or propose and the API to answer `held` and
change nothing.

## Acceptance (each item is a test; "Catches" names the defect)

- **C1 Parity table.** Every grammar entry is classified; `SAME` entries give the same words and
  category in all three. *Catches:* a command the app answers differently, or a new one nobody
  classified.
- **C2 Hold by rule.** For each grammar sample, spy `ConfirmationBook.issue` while Telegram runs it;
  every sample that issues a book code is `PROPOSE` or `HOLD` in the API. *Catches:* a new
  code-issuing command that the app runs at once (`APP-api-v1.md:1099`).
- **C3 Hold by name.** Each `HOLD` row answers `held` (200, `repeated: false`), changes nothing (a dump
  of the changed tables is equal before and after), and is listed with `confirm_with: code` and typed
  parts. The narrowing twins (`/skills disable`, `learning off`, `exclude-sender`, the forget previews)
  run at once. *Catches:* a held command that ran, or a narrowing one that was held.
- **C4 Approve runs once, as shown.** A code for a `command` item runs the same service call once, the
  reply equals Telegram's, a second answer is `409 already_decided`. If the target changed after the
  card (note edited, skill removed) the answer is `stale` and nothing runs. *Catches:* running a
  different change than the card showed.
- **C5 Proposals drop the code.** `/sites add|remove` and `/sources disconnect` from an API session
  answer `held` with the desk item's ID; the response, `caplog` and the activity log hold no book code
  and no `/sites confirm` text; `asked_in` is `app` or `terminal`. *Catches:* a book code reaching the
  app (N5).
- **C6 A `lan` session.** Every non-read-only kind answers `403 lan_read_only` before the runner,
  router, store or desk is touched (spies at zero) and makes no item; the read-only set runs; an
  unlisted kind is refused. *Catches:* a phone on the home Wi-Fi changing state.
- **C7 A tainted turn.** After an app turn that read a third-party message saying `/forget chat
  confirm`, no item, command or code exists; a stored question whose text is a command line stays a
  question; a model reply or tool result holding a command line never reaches the runner (spy; its one
  caller is the route, by an AST test). *Catches:* third-party or model text running a command.
- **C8 Forwarded or quoted.** The body takes exactly three fields: `forwarded` or `quoted_message_id`
  gives `400 invalid_input` and runs nothing; `> /done x` is a question. Telegram's forwarded and quoted
  lines stay `permission_denied` (a parity row). *Catches:* a quote read as a command.
- **C9 Replay.** Same `client_id` and text runs once (handler spy), `repeated: true`, `reply: null`;
  other text is `409 ambiguous`; a fresh `ChatRecords` over the same database (a restart) still runs
  once and answers `repeated: true`, `permission_denied`; two simultaneous posts run once (barrier, 50
  rounds); a held replay returns the first item ID and makes no second item. *Catches:* a double `/done`
  or a second forget after a retry or a restart.
- **C10 Terminal `/approve`.** Same `client_id`: one decision. Another `client_id`, same line:
  `already_decided`. Two at once: one `approval_decisions` row. App session: still refused and
  unrecorded. No nonce or its hash in memory, logs or any response. *Catches:* the H1a item 3 replay.
- **C11 Another owner.** A desk and runner for owner A cannot list, look up, hold or decide owner B's
  items (`unknown`); a line from another sender handle is `SourceContent`, not run. *Catches:*
  cross-owner leakage in the new book.
- **C12 A code from another session.** A `command` item's code fails in session B (`400 code_wrong`),
  in a terminal session when an app one minted it, for another digest, and once spent; nine wrong codes
  give `429 code_rate`. *Catches:* a code usable outside its session, subject and digest (N5).
- **C13 Erasure.** `/forget chat confirm` approved from the app: the runner sweeps at once (spy: one
  call, no heartbeat), so held items from the chat and their codes are gone before the next request; a
  held `/memory forget <id> confirm` whose note is erased elsewhere is dropped; the H5a note preview
  counts held forget-confirms; no argument is in any log. *Catches:* held text that outlives erasure.
- **C14 Fixed text, minimal replies.** A refusal is Telegram's sentence for its category, never
  `str(exc)`; `/memory` under minimal replies is the pointer; other replies are whole. *Catches:* an
  exception message or ID leaking.
- **C15 No Telegram send, audit prefix.** An API command adds no outbox row; the decision row of `/deny`
  and `/approve` has `provider_message_id` starting `app:` or `terminal:`. *Catches:* R2 and N4.
- **C16 Supervisor wiring.** With the real `Supervisor` and no Telegram paired: `/tasks` answers
  through the one runner, `/correct` is `source_unavailable`, `/me.features` lists `commands` only when
  wired. *Catches:* a second command service, or commands that need Telegram.
- **C17 Boundaries.** No new banned import in `pa.appserver`; `hold_command` and `CommandRunner.run`
  have one caller each; the autouse `reissue` spy passes; nothing under `agents/` or templates
  changed; `CONFIRMATION_NAMES` and the owner-authority module set are updated. *Catches:* a
  model-facing or approval-path side door.

## Forbidden in this slice

- Any migration, `pa.core` change, `uv.lock` change, or change to `actions/*` or the router grammar.
- Any model-facing change (`agents/`, `john.agent.md`, a template, a tool schema).
- A book code, nonce, hash or argument in a response, log or record; deciding a kind from the owner's
  words (types only); a Telegram send for an API command; any call of `reissue`.
- A network or model call inside a writer transaction; the real model, the GPU, `-m local_model`.
- The terminal client (H2a part D) and any app screen.

## Check commands

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright ; uv run pyright --pythonplatform Windows
uv run pytest tests/unit tests/policy tests/contract -q
uv run pytest tests/integration/test_command_parity.py tests/integration/test_command_routes.py tests/integration/test_chat_routes.py tests/integration/test_confirmation_routes.py -q
uv run pytest tests/integration -q    # once, in the integration owner's gate; background, 7,200,000 ms
```

**Evidence required:** test names per C-item, exit codes (not piped output), the parity table printed
once, and a mutation check: C2, C6, C9 and C13 each fail with their fix reverted.

## Decisions (none is Rodrigo's; orchestrator decides)

1. **The forget confirms are held.** AD-38 N3 and `APP-api-v1.md:504-506` say `/memory forget` runs at
   once; H1b D4 (decided) holds `/memory forget <id> confirm` and `messages confirm`. Default: follow
   D4 (they erase) and amend N3 and the contract in this slice. The previews run at once.
2. **`item_id` on the reply.** Default: add it additively to `SitesReply` and `ToolsReply`. Alternative:
   look the item up by subject in `held_items`, which needs no change in `pa.web` but can pick a
   neighbour after a replace.
3. **`/sites refresh` as a `command` item.** The contract lists it by name, yet it only marks a site
   due (`web/commands.py:384`). Default: keep it held (the contract, S2), not a design change.
4. **A command replay after a restart.** Default: `repeated: true`, `permission_denied`, no text; the
   first outcome is not recoverable. Alternative: store the outcome code durably (a migration; no).

## Out of scope / follow-ups

- H2a part D: the terminal client that prints and reads back the app code. H2b: activity lines.
- Surviving a restart for held items (still optional, D1 of H1b).
- Dedicated action routes (APP-3), devices and the `lan` listener (APP-4).
- Contract fixes made here, docs only: `/inbox` is not a router command; `kind: "held"` and the
  restart replay noted; H1b C2 note 7 closed.

## Orchestrator decisions (30 Nov 2026)

All four "orchestrator decides" items take the brief's default: the forget confirms are held
`command` items (H1b decision D4, which Rodrigo made; AD-38 N3 and `APP-api-v1.md` are amended in this
slice to match); `item_id` is added to `SitesReply`, `SiteProposal` and `ToolsReply`; `/sites refresh`
is a held `command` item; a replay after a restart answers `repeated: true` with `permission_denied`.
The slice may edit AD-38's status line and N3 sentence, `APP-api-v1.md`, `docs/decisions/README.md`,
the H1c traceability entry and `tests/policy/test_owner_authority.py`'s pinned sets.
