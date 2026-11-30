# Slices S0 and H1b-A to H1b-D — confirmations across interfaces (AD-38 R5.2, R5.3)

## Brief

| Field | Value |
|---|---|
| Package / tasks | AD-38 section 3, row H1b ([AD-38](../decisions/AD-38-one-harness-three-interfaces.md): seam table rows "Held edits and sites confirmations" and "Exact approvals of background proposals", rule R5 and its three parts, H0 clarifications 1, 3, 6 and 9, security review S1 to S12 and its re-check N1 to N8). The frozen contract: [APP-api-v1.md](APP-api-v1.md), "AD-38 additions": "Rules these routes add", "Previews: typed parts (S6)", "The app confirmation code", "Confirmations", "Exact approval of a background proposal", "`reissue` is never reachable from the API" and "Server notes, H1b". AD-30 section 12.2 (the one-use button token). H5a design 6 and 7 (the `held` seam, `preview_parts`). H1a decision D3 and its post-merge security item 3 |
| Human owner / reviewer | Rodrigo (integration owner; AD-38 section 3 gives the `pa.appserver` routes and the harness side to the orchestrator). Every slice gets the three-layer review (blind, edge, acceptance). **H1b-C and H1b-D each get their own security review** (the code store and the desk in C, the approval path in D) |
| Base | tip `3e42ee8` of `integration/teacher-improvements`. It differs from `02d31fe` only by the H5b brief (docs), so every line number below is from the code of `02d31fe`. H1b-A is cut after H5b merges; it re-traces the lines listed in "Overlap" first |
| Readiness review | 29 Nov 2026: "ready after edits". Folded in: the split into S0 and four slices, E1 to E13, the security additions, the reviewer's C1, the missing failure cases 1 to 10 and the regression list. Rodrigo decided D1 to D12 as recommended below |
| Mode | fixture only. Starlette `TestClient`, `FakeChannel` / `FakeOwnerChannel`, `VirtualClock`, offline `FunctionModel` / `TestModel`, fake calendar adapters. No live account, no model, no GPU |

**The slices, in order.**

| Slice | Owner | Branch | Starts after | Main paths |
|---|---|---|---|---|
| **S0, contract** | orchestrator | `contract/h1b-approvals` | this brief's decisions | `actions/approvals.py` (C1) and its tests, `tests/policy/test_owner_authority.py` (`CONFIRMATION_NAMES`), `docs/slices/APP-api-v1.md` (C2), AD-38 (C3), `docs/delivery/traceability.toml` |
| **H1b-A, holds** | implementer | `slice/h1b-a-holds` | S0 and H5b merged | `web/confirm.py`, `web/commands.py`, `channel/edit_confirm.py`, `channel/skill_confirm.py`, `channel/workflow_switch.py`, `channel/tools_commands.py`, `ops/source_admin.py`, `app.py`, `channel/telegram.py`, `ops/runtime.py` (`_chat_turn`, `_answer`) |
| **H1b-B, card parts** | implementer | `slice/h1b-b-card-parts` | S0 (in parallel with A) | `channel/card_parts.py` (new) and its unit tests |
| **H1b-C, confirmations** | implementer | `slice/h1b-c-confirmations` | A and B merged | `channel/held_changes.py` (new), `appserver/codes.py` (new), `appserver/confirm.py` (new), `appserver/api.py`, `appserver/auth.py` (`_ERRORS` only), `memory/owner_profile.py`, the `MemoryView` `held` hunk, wiring, the policy tests |
| **H1b-D, approvals** | implementer | `slice/h1b-d-approvals` | C merged | `channel/interface_approvals.py` (new), `appserver/approve.py` (new), `appserver/api.py`, `appserver/auth.py` (`_ERRORS` only), the policy tests |

Each slice is one branch with one review cycle and merges on its own. H1c merges after H1b-D (it
takes the `command` kind, D3).

**Start condition for each slice.** S0 merged; the slice's predecessors in the table merged; the
lines of "Re-trace after H5b" checked again on the slice's base. Checked against other work: H1c and
H2a are not started; H5b is being built and merges before H1b-A ("Overlap").

**Traceability.** S0 splits the `H1b` entry (`docs/delivery/traceability.toml:1263-1266`) into
`H1b-A` to `H1b-D` (or keeps one entry with parts; the orchestrator's choice). Each slice edits only
its own entry.

## Today's state (traced on the code of `02d31fe`)

### 1. Held edits

- **Storage.** In memory. `ChatEdits` (`src/pa/channel/edit_confirm.py:387-433`) wraps a
  `ConfirmationBook[HeldEdit]` (`src/pa/web/confirm.py:99-204`). One instance lives for the process
  as `SkillUndos.edits` (`src/pa/channel/skill_confirm.py:94`, built at `src/pa/app.py:894`, passed
  to the supervisor at `:1016`), shared by the supervisor and the tap handler.
- **Binding.** `ChatEdits.hold` issues under `subject=f"edit:{digest}"` (`edit_confirm.py:397-401`),
  so two edits never share a subject and nothing replaces anything. `present_edit` binds it to
  `Binding(owner, EDIT_CHANNEL, adapter.chat_id)` with `EDIT_CHANNEL = "telegram"` (`:91`, `:466`).
  The book entry holds the binding, the code's SHA-256, the payload, its digest and the subject
  (`web/confirm.py:68-75`).
- **Redeem.** A tap redeems with `Binding(owner, TELEGRAM_CHANNEL, tap.chat_id)`
  (`src/pa/channel/tap_handler.py:583-601`), `count_wrong=False` (`edit_confirm.py:417`). `redeem`
  finds the entry by owner and code, then requires `match.binding == binding` (`web/confirm.py:169`)
  and removes it before returning (`:176`). The digest is checked again (`edit_confirm.py:419-420`)
  and the target is re-read (`:203-218`); an erased source message fails closed (`:339-342`).
- **No lock.** `ConfirmationBook` has none. `SitesService` wraps its book in its own `RLock`
  (`src/pa/web/commands.py:195`); `ChatEdits`, `SkillUndos`, `WorkflowSwitchOns` and
  `SourceActions` do not. The Telegram poller thread and the supervisor's worker threads both
  reach them.
- **Per chat, and a cross-book lockout.** At most 5 pending per binding, oldest evicted
  (`web/confirm.py:38`, `:123-126`); a newer proposal of the same subject replaces the older one in
  the same binding only (`:120-122`). Five wrong typed codes void every pending entry of the owner
  in that book (`_record_wrong`, `:193-198`).
- **The terminal** has no book: `prompt_edit` is a y/N in its own process (`edit_confirm.py:502-529`).
- **App turns hold nothing.** The supervisor answers an app turn with
  `TurnLimits(confirm=turn.interface is OwnerInterface.TELEGRAM)` (`src/pa/ops/runtime.py:2964-2966`),
  so `hold_for_owner` returns "unavailable here" (`src/pa/agents/chat_tools.py:540-555`) and so do
  the calendar pre-checks and `site_add` (`:2037-2038`). `_answer`'s no-outbound branch only logs
  `interface_dropped` (`runtime.py:2614-2620`). `_show_edits` sends Telegram notices only
  (`:2774-2810`). The turn's chat agent is built with `control_chat_id = turn.resource_id`
  (`:3000-3015`), so a chat tool in an app turn already carries `john-app`.
- **A failed notice keeps its entry.** `present_edit` checks `send_hold` before the hold
  (`edit_confirm.py:462`), then holds (`:466`). Three outcomes after the hold leave the entry in the
  book: `AMBIGUOUS` from `propose` (`:492-493`), any `PaError` (`:495-496`), and a `known_not_sent`
  dispatch (`:497-498`).
- **A tapped held forget** writes only `Forgot: ...` (`edit_confirm.py:373-375`). H5b adds a record
  line to the clean chat forget and leaves the tapped path to H1b.

### 2. Site confirmations and the other books

- **Sites.** One `SitesService` per process (`app.py:885-899`) holds a `ConfirmationBook[_Pending]`
  (`web/commands.py:194`). The binding is `Binding(owner, ctx.channel.value, chat_ref)`
  (`:99-101`): Telegram `SitesCaller(ctx, control_chat_id)` (`src/pa/channel/inbound.py:500`), the
  terminal `SitesCaller(ctx, CLI_CHAT_ID)` (`src/pa/cli/local_channel.py:278`), the chat tool
  `SitesCaller(deps.ctx, env.control_chat_id)` (`chat_tools.py:2047`). The code is printed in the
  reply (`web/commands.py:240-253`) and redeemed only by `/sites confirm <code>` from the same
  binding (`:278-282`; grammar `src/pa/channel/owner_router.py:311-314`).
- **Source disconnect.** `SourceActions` (`src/pa/ops/source_admin.py:58-96`), behind
  `ToolsService`. It is built **per Telegram channel open** (`src/pa/channel/telegram.py:2361-2385`,
  called at `:2476`), so a reopen loses every pending disconnect. The terminal builds its own
  (`local_channel.py:177-181`). Telegram binding at `inbound.py:522`; the terminal's at
  `local_channel.py:268`. The digest equals the subject (`disconnect:{key}`).
- **Skill undo and workflow switch-on.** `SkillUndos` and `WorkflowSwitchOns`
  (`skill_confirm.py:84-96`, `src/pa/channel/workflow_switch.py:112-130`), bound to the Telegram
  chat (`runtime.py:2428`, `workflow_switch.py:284`), redeemed by taps (`tap_handler.py:543-581`).

### 3. Calendar confirmations (`confirm_token` actions)

- **Storage.** Durable. The action waits in `actions` (`awaiting_approval`, mode `confirm_token`);
  the button token is a row of `confirmation_tokens` (migration 029, `:270-285`; `channel IN ('cli',
  'owner_chat')`; `(consumed_at IS NULL) = (outcome IS NULL)`; `expires_at > issued_at`).
- **Binding.** `issue_confirmation` binds the token to the action, its payload hash, the owner and
  `ctx.channel`, and supersedes every earlier open token of the action
  (`src/pa/actions/approvals.py:245-259`, `:318-322`). `consume_confirmation` refuses another
  channel's token (`:390-393`), spends it by compare-and-set (`:616-625`), writes the decision row
  `confirm:<digest>` (`:432-435`) and moves the action to `ready`, in one transaction.
- **Telegram** shows it (`src/pa/channel/confirmations.py:315-361`). **The terminal** issues a `cli`
  token and consumes it in its own process (`:487-525`): two transactions, and the issue kills
  Telegram's token before the owner answers.

### 4. Exact approvals and button taps

- **The line.** `/approve <id> <hash> <nonce>` (`owner_router.py:76-79`) runs
  `ApprovalService.record` from any deciding channel (`approvals.py:75-77`, `:115-128`); hash and
  nonce are compared in constant time (`:531-538`). `OwnerCommandHandler.handle` does only
  `record(ApprovalDecision.from_command(...))` for approve and deny (`src/pa/channel/commands.py:471`).
  `approval_decisions` has primary key (owner, action) (migration 011, `:61-72`): one decision ever.
- **No router in the supervisor.** `OwnerRouter` is built per channel around a transport config
  (`telegram.py:2449`, `local_channel.py:170`). The supervisor has no `cli`-bound router until H1c
  puts a `LocalOwnerChannel` inside it.
- **The button.** `issue_proposal_button` writes an `owner_chat` token for a background proposal
  (`approvals.py:261-284`); a Confirm tap consumes it with audit `button:<digest>` (`:435`), and a
  tap delivered twice resumes from a durable receipt (`tap_handler.py:447-489`, `:605-626`).
- **The clear nonce** exists only in the unsent approval-request notice; the outbox redacts it once
  sent (`src/pa/actions/outbox.py:578-609`). The terminal reads it back and checks it
  (`src/pa/channel/cli.py:118-185`).
- **`reissue`** is a CLI-only method (`approvals.py:130-147`, refusal `:141`) that also supersedes
  open tokens (`:218-223`). It is reached only from `LocalOwnerChannel.reissue`
  (`local_channel.py:317-319`) and the `john reissue` verb (`channel/cli.py:17-19`, `:60`). It is
  not in the router grammar (`owner_router.py:65-80`).
- **Dispatch.** `dispatch_approved` claims every `ready` action that has an effect adapter, from
  `_outbox_step`, which needs an open Telegram channel (`runtime.py:3186-3187`, `:3217-3222`). An
  action past its window is set `expired` at the claim, never sent (`outbox.py:245-247`).

### 5. What survives a restart

- Survives: `actions`, `confirmation_tokens`, `approval_decisions`. A calendar confirmation and a
  background proposal still await after a restart; a decision is still recorded.
- Lost: every `ConfirmationBook` (edits, sites, disconnects, skill undos, workflow offers),
  by design (`web/confirm.py:19-20`, `edit_confirm.py:17-18`); the app's sessions
  (`src/pa/appserver/auth.py:7-8`). The disconnect book is also lost on a Telegram reopen.
  Losing a book item fails closed: a Telegram tap is refused and nothing applies.

### 6. What the app cannot do today

- No route: `api_routes` registers the reads, the session and the three chat routes only
  (`src/pa/appserver/api.py:157-168`). The **seven** H1b routes (two `GET`, five `POST`) answer
  `404`/`405`.
- `/me.features` never lists `confirmations` or `approvals` (`api.py:89-94`).
- An app turn cannot hold anything (section 1). The inbox lists approvals, read-only
  (`src/pa/appserver/views.py:468-470`).
- The package boundary (`tests/policy/test_appserver_boundaries.py`) will break, on purpose, here:
  - the `READS` and `CHAT` route-table equality and the writers set `{session, chat/messages}`
    (`:82-127`);
  - the guard test's path placeholders (`{id}` and `{action_id}` stay literal);
  - the import ban, which matches by module prefix, so `pa.actions` also bans
    `pa.actions.approvals.*` (`:132-170`);
  - the constant-time test, which flags `==` on any name holding `digest`, `code` or `token`
    (`:230-240`, `auth.py` only today).
  The one-write test inspects only `<x>.log.<call>` (`:250-271`), so writes through other objects are
  invisible to it, and nothing checks transitive imports; a desk outside the package needs a positive
  import allowlist. `test_the_app_never_selects...` bans the word "payload" in any query on
  `actions` (`:285-292`), so payload-hash reads stay outside `pa.appserver`.
- `tests/policy/test_owner_authority.py` allowlists every module that issues, consumes or declines a
  confirmation or records an approval (`ALLOWED_MODULES`), and
  `test_today_only_the_mechanism_...` pins the exact set of using modules (`:142-153`).

## Goal (one sentence)

A held change (a held edit, a calendar confirmation, a site change, a disconnect, a workflow
switch-on, a skill undo) is bound to the owner and the exact change, listed once for every
interface and decided once from any interface that can show it; the app gets the R5.1 app
confirmation code for background proposals and for every change that widens or erases; a `lan`
session, third-party text, a replayed or foreign code and `reissue` decide nothing; and no code,
token, nonce or hash reaches a log or a response it is not named in.

## Rules for every slice

**Frozen contracts consumed:**

- `docs/slices/APP-api-v1.md`, "AD-38 additions", as amended by S0.
- `pa.core`: `OwnerInterface`, `TrustedChannel` (the app and the terminal act as `cli`),
  `ErrorCategory`, `ApprovalMode`, `ActionState`, `ApprovalReceipt`. No new value.
- `pa.actions.approvals` after S0: `InterfaceCodeProof`, `InterfaceRefusal`,
  `ApprovalService.approve_exact_by_code`, `answer_confirmation_here`, `deny_exact_here`.
  `pa.actions.policy.approval_mode_for` (read only).
- `pa.memory.conversation`: `APP_CHAT_ID`, `CLI_CHAT_ID`, `interface_of`, `turn_origin`.
- `pa.ops.forget_preview` after H5b: `Held`, `ErasureScope`, `ScopeKind`, the `held=` argument of
  every preview and checked runner (H5a, H5b).
- `pa.agents.chat_state.TurnLimits` (H1a), unchanged in shape.
- The schema: no migration.

**Forbidden in every slice:**

- Any migration, `pa.core` change, `uv.lock` change, or change to `actions/policy.py`,
  `actions/proposals.py` or `actions/approvals.py` (S0 lands the approvals change; the slices only
  call it).
- Any model-facing change: `agents/chat_tools.py`, `john.agent.md`, a template, a tool description,
  a tool schema, a pack line. An app turn's tool gets the `NEEDS_CONFIRMATION_RESULT` Telegram turns
  already get. If a model-facing change looks necessary, stop and report.
- H5b's files except the hunks named for H1b-C (`channel/owner_router.py`, `ops/forget_preview.py`,
  `memory/notes.py`, `db/erasure_reach.py`, and everything under `src/pa/cli/` but
  `local_channel.py`'s `MemoryView` hunk); H2a's `src/pa/cli/lazy_ask.py` and `src/pa/cli/ask.py`;
  `appserver/views.py`; `obligations/trail.py`; `channel/cli.py`.
- A Telegram send of any kind for an app or terminal turn or for a change decided in the app.
- Any call of `reissue` from an API path; any new grammar word.
- A clear nonce read for an API request (E1).
- A network or model call inside a request handler or inside a writer transaction.
- Reading the owner's words to decide anything: kinds come from types; codes are compared as
  normalised tokens.
- Live calls, the real model, the GPU, `-m local_model`, `john probe`, starting Ollama.

## S0 — the orchestrator contract (before any H1b slice)

No migration, no `pa.core` change, no `uv.lock` change, no `actions/policy.py` change. Checked:
`confirmation_tokens.channel` accepts `'cli'` (029:276) and takes a row born spent (029:280-282);
`approval_decisions` accepts channel `cli` and any non-empty `provider_message_id` (011:65-66).

### C1. `src/pa/actions/approvals.py`

```python
@dataclass(frozen=True, slots=True)
class InterfaceCodeProof:
    subject: str  # an action ID, or a confirmation ID
    digest: str  # the payload hash or change digest the code was issued for
    interface: OwnerInterface  # APP or TERMINAL
    # optional: a private capability field only appserver/codes.py can obtain


class InterfaceRefusal(StrEnum):
    UNKNOWN = "unknown"
    WRONG_MODE = "wrong_mode"
    ALREADY_DECIDED = "already_decided"
    EXPIRED = "expired"
    HASH_MISMATCH = "hash_mismatch"
    STALE = "stale"
    RECOVERY_HOLD = "recovery_hold"
    RESERVED = "reserved"


def approve_exact_by_code(self, ctx, proof, now) -> ApprovalReceipt | InterfaceRefusal: ...
def answer_confirmation_here(
    self, ctx, *, action_id, payload_hash, approve, interface, now
) -> ApprovalReceipt | InterfaceRefusal: ...
def deny_exact_here(
    self, ctx, *, action_id, payload_hash, interface, now
) -> ApprovalReceipt | InterfaceRefusal: ...
```

All three:

- Raise `PaError(PERMISSION_DENIED)` unless `ctx.channel is CLI` and `interface` is `APP` or
  `TERMINAL` (a programming error, never mapped to a response).
- Run in one writer transaction, in this order:
  1. `load_action(ctx.owner_id, ...)` → `UNKNOWN`;
  2. the recovery fence (`hold_refusal`, `connection_hold_refusal`) → `RECOVERY_HOLD`, nothing
     written;
  3. `mode_problem` or the wrong `approval_mode` → `WRONG_MODE` (`exact` for approve and deny,
     `confirm_token` for the answer);
  4. awaiting, not redacted, no `approval_decisions` row → `ALREADY_DECIDED`;
  5. `now >= expires_at` → `EXPIRED`, and the action set `expired`;
  6. the payload hash in constant time → `HASH_MISMATCH`.
- For an approve (exact approve, or a calendar Yes), additionally: `spec_problem` → `EXPIRED` and
  set `expired`; `obligation_pin_problem` → `STALE` and set `cancelled`.
- Then insert one `confirmation_tokens` row, **born spent** (`consumed_at` and `outcome` set
  together, as migration 029 requires; `expires_at` = the action's, so `expires_at > issued_at`),
  channel `cli`, token hash from `new_nonce()`. Its docstring says, in one sentence: this row is an
  audit record of the app code's spend, not a secret the owner holds.
- Then insert the decision row with `payload_hash = action.payload_hash` (required for approve) and
  `provider_message_id` = `f"{interface.value}:button:{hex24}"` (exact approve),
  `f"{interface.value}:confirm:{hex24}"` (calendar answer) or `f"{interface.value}:deny:{hex24}"`
  (deny), `hex24` from the token's digest (N4).
- Then `_ready_or_cancel` → `RESERVED` when the effect is already reserved; for a calendar No,
  `_deny(until=now + DECLINE_COOLDOWN)`; for an exact deny, `_deny(until=None)`, which writes the
  `rejection_controls` row exactly as `/deny` does (H-11). The recovery fence is stricter than
  `_answer_in`'s (the Telegram tap has none); that is deliberate (fail closed).
- Touch no other token: Telegram's open token stays live until the decision, and `_answer_in` then
  refuses it (`approvals.py:397-399`). Never read or write `nonce_hash`. Never write
  `approval_reissues`.

**Tests (orchestrator, in S0):** every refusal and what it writes; one decision under a concurrent
`/approve` line, a Telegram tap and each method (barrier, 50 rounds); the audit prefixes;
`nonce_hash` unchanged; Telegram's token unspent until the decision and refused after; a decision
row with `payload_hash` set; each method refuses the other mode; `CONFIRMATION_NAMES` in
`tests/policy/test_owner_authority.py` gains the three names; the docstring sentence that the
in-transaction token is audit only.

### C2. `docs/slices/APP-api-v1.md` notes (these notes only)

1. A `calendar` item's `id` is its action ID (D2).
2. A held change kept in memory is unknown after a restart: `404`, not `409 already_decided`. N6's
   `409` holds for calendar items and approvals, which are stored.
3. A repeated answer (`"repeated": true`) carries `"reply": null` (D7).
4. `asked_in` of a background item (`workflow_on`, `skill_undo`) is `telegram`, where its notice
   went.
5. Deny checks `payload_hash`: a wrong one is `409 permission_denied`, `hash_mismatch` (D10).
6. A newer proposal of the same change keeps the item's `id`; an answer with the old `digest` is
   `409 stale_revision` (row 7; D11).
7. `command` items, the two forget confirms and `/memory forget <id> confirm` come with H1c (D3,
   D4); H1c's brief amends `:496-508` and `:766`. Until then the list never holds a `command` item.
8. The exact approval is always the token minted and spent at row 12. The stored-line path of "How
   the server makes the exact approval" and the `line:` audit are removed (D6).
9. An approved write or approval goes out on the supervisor's next outbox pass. The approval reply
   is "Approved; it goes out on the next pass." (it replaces the example's "will move ... and tell
   you when the calendar shows it"). An action whose window passes first ends `expired`, never sent.
10. A same-session request that waits more than 5 s for an identical one answers
    `409 permission_denied`, `already_decided`. Nine wrong codes in 10 minutes in one session give
    `429 code_rate` until the window passes. A code whose decision failed on an infrastructure error
    (`503`) stays usable.
11. Five wrong typed codes in Telegram (`/sites confirm`, `/sources confirm`) void the owner's
    pending items of that book, app-held ones included (fail closed).

### C3. AD-38

- Section 3, row H1b, column "Contract": "S0: `actions/approvals.py` (three methods, the proof and
  the refusal enum), APP-api-v1 notes; no migration. Split into H1b-A to H1b-D."
- One clarification sentence (under the H0 clarifications or S3): **For the app, the "one-use button
  token" of AD-30 12.2 is the app confirmation code (bound to session, subject and digest), and the
  in-transaction `confirmation_tokens` row is only its audit record.** AGENTS.md stays unchanged.

## Design (fixed)

### 1. In memory, no migration (D1)

Book items stay in memory, as today. Calendar items and approvals are already stored. AD-38 H0
clarification 9 makes surviving a restart optional. A table would put task titles and note text at
rest, need erasure triggers (S12) and an erasure-reach registry row, and still keep every button
code in memory. The app code is memory-only by contract (S11). Losing an item fails closed.

### 2. One book, bound to owner and change (`pa.web.confirm`, H1b-A)

`ConfirmationBook` gains an item layer. Each entry keeps two bindings:

- **the item binding**, (owner, digest), with an opaque `item_id` = `"cnf_" +
  secrets.token_urlsafe(16)`. This is what R5.3 binds to. `take(owner_id, item_id, digest, *,
  decider)` finds the item by owner and ID, checks the digest in constant time, removes it and
  returns it, under the book's lock.
- **the token binding**, (owner, channel, chat), for the code the issuing channel showed (a
  Telegram button, a `/sites confirm` code). `redeem(binding, typed)` keeps today's rules (R5.2: a
  button or typed code works only where it was issued), now under the same lock.

Also new: `held(owner_id, now)` (live items, never a code or hash), `decided(owner_id, item_id)`
(the tombstone: decider and answer, kept for the item's remaining life plus one TTL, at most 1,000
per book), `discard(owner_id, item_id)`, `purge(owner_id, drop) -> int`. Every method holds one
`threading.Lock`; nothing inside it does I/O. `_Entry.code_hash` gets `field(repr=False)`.

- **One live item per change (D11, E5).** A kind replaces a held item when (owner, subject)
  matches, from any interface; the newer proposal **keeps the item's `id`** with a new digest, code
  and expiry, and a Telegram code of the replaced proposal stops working. Edits use
  `subject=f"edit:{kind}:{target}"` (for a new task, `edit:{kind}:{title}`; for a step change the
  target is `{obligation}:{step_id}`, so two steps never collide), not the digest, so a newer
  proposal for the same target keeps the item's `id` with a new digest. This is a deliberate
  Telegram change too: a second held edit of the same kind and target replaces the first, whose
  buttons then answer `NO`. Sites (`add:{host}`), skills (`skill:{name}`) and workflows
  (`workflow:{name}`) already replace; a replaced disconnect has the same digest (`disconnect:{key}`).
- **Pending cap** 5 per (owner, `asked_in`) and book (it was per chat): the app cannot evict a
  Telegram item, nor the reverse.
- **`asked_in`** is passed by the caller: `ChatEdits` from the turn's interface; `SitesService` from
  `interface_of(caller.chat_ref)`; the background books `TELEGRAM`.
- **The Telegram lockout stays.** Five wrong typed codes still void every pending entry of the owner
  in that book, now including app-held ones (C2 note 11). Fail closed: a denial of service only.
- **Telegram's flows do not change otherwise**: the tap handler and `/sites confirm` call `redeem`.
  `tap_handler.py` needs no edit unless the tombstone needs the decider tag (then `"telegram"`).
- **A failed Telegram notice discards its item (E8).** `present_edit` discards the item on every
  outcome that is not `ASKED`: a dispatch `KNOWN_NOT_SENT`, `AMBIGUOUS` from `propose`, and any
  `PaError` after the hold. The app never lists a change the owner was told was not asked.

### 3. App turns hold (TurnLimits widened for the app only; D8, E10)

`_chat_turn` sets `confirm = turn.interface in {TELEGRAM, APP} and turn_origin(turn) != "lan"`
(`runtime.py:2964-2966`). The `lan` part is defence in depth: `writes=False` already sets the read
whitelist (`src/pa/agents/chat.py:603-605`). Terminal API turns stay `confirm=False` until H2a part D
brings the terminal's confirmation flow and its "no person at it" statement, so nothing waits where
the terminal cannot see it (S12).

`_answer`'s no-outbound branch (`runtime.py:2614-2620`), for an app turn:

- each `final.edits` item: `ChatEdits.hold(Binding(owner, turn.interface.value, turn.resource_id),
  edit, asked_in=turn.interface)`. No notice; the minted book code is never shown or stored anywhere
  else;
- `final.confirmations`: nothing; the `confirm_token` action already waits in `actions`;
- `final.private_text`: dropped, never stored, sent or logged. It may only be a site proposal
  (`SITES_PROPOSAL_TEMPLATE`), whose item is already in the sites book; any other template is
  dropped and logged `chat interface_dropped` (fail closed);
- nothing is sent to Telegram (R2). The stored reply already carries the code-written record lines.

**Standalone fallbacks (E11).** The standalone `john telegram run` and the terminal's own process
keep building their own `ToolsService` when no process-level one is passed (`telegram.py:2476`,
`local_channel.py:177-181`); only `john run` passes the process-level one.

### 4. The tapped held forget (H1b-A, E9)

`apply_edit`'s `NOTE_FORGET` (`edit_confirm.py:373-375`) writes the same record line the clean chat
forget writes after H5b (H5b's one function in `channel/result_lines.py`: `⏳ Still stored: the
message it came from · /memory forget #<id> messages` when the note had an offered source). H1b-A
owns it; H5b leaves it.

### 5. Card parts (`pa.channel.card_parts`, H1b-B)

Pure functions from the stored typed payload plus code reads of the target, never from model prose
(S6, N2). The name avoids a clash with `pa.ops.forget_preview.preview_parts`.

- A part is `{"t": "fixed"|"quoted", "origin": None|"owner"|"model"|"third_party", "text": str,
  "altered": bool}`. `fixed` text is code-written (labels, verbs, times and amounts formatted from
  typed values).
- **Actions:** one renderer per capability for `calendar_move_event`, `calendar_create_event`,
  `calendar_delete_event`. `FIXED_BY_CODE[capability]` names every argument not shown, each with a
  reason (`calendar_id`, `event_id`, `event_key`, `etag`: chosen by code from the store, never a
  model). `notify_owner` is automatic and never a card. A closed label per capability for the
  approval card.
- **Held kinds:** one renderer per kind H1b lists: each `EditKind`; `site` (host, scheme, start
  path, prefixes, refresh hours); `source_disconnect` (the closed account label); `workflow_on`
  (name, version, goal, stored steps); `skill_undo` (name). No `command` renderer (H1c, D3).
- **Origin, least trusted (N2):** a value from another person's message, an invite or a page, and
  the title of a `source` task, is `third_party`; a value a model could have written (a chat tool's
  title, note text, a chat tool's site host, a learned skill or workflow) is `model`; `owner` only
  for a command argument that reached the field without a model (a `/sites add` host). Unknown
  provenance takes the lower one.
- **Never cut (N2):** a quoted part is the whole value up to the field's own maximum. `altered` is
  true when cleaning (`clean_preview`) dropped characters from that part.

### 6. The desk (`pa.channel.held_changes`, H1b-C)

`ConfirmationDesk` is the one place that lists and decides held changes. It lives outside
`pa.appserver` because it writes. It holds the process's books (edits, sites, disconnects, skill
undos, workflow offers) and reads `confirm_token` actions from the store.

- `ConfirmationKind`: `edit`, `calendar`, `site`, `workflow_on`, `source_disconnect`, `skill_undo`.
  `CONFIRM_WITH`: `tap` for `edit`, `calendar`, `skill_undo`; `code` for the rest (S2). The list's
  `kind` field is generic, so H1c adds `command` without a contract change. `skill_write` has no
  source (AD-33) and gets no member.
- `items(ctx, now)`: sweeps, then lists every live item with `id`, `kind`, `confirm_with`,
  `asked_in`, `turn_id`, `task_id`, `preview` (`card_parts`), `digest`, `expires_at`. A calendar item
  is an `awaiting_approval`, unredacted `confirm_token` action of the owner inside its window; its
  `id` is the action ID (D2), `digest` its payload hash, `asked_in` the interface of its `turn_id`
  (one read joining the turn to `source_events`).
- `answer(ctx, item_id, *, digest, approve, interface, proof, now)`: decides one item and returns
  an outcome (`done`, `approved`, `declined`) with its code-written line, or a typed refusal
  (`unknown`, `already_decided`, `expired`, `stale`, `needs_code`, `tap_item`). For a `code` kind
  and `approve=True`, `proof` must be an `InterfaceCodeProof` whose subject, digest and interface
  match; a No needs none and writes a tombstone. Book items: `take` under the lock (row 9), then
  apply through the owner's services (row 10): `apply_edit`, `SitesService.take_item`,
  `SourceActions.disconnect`, `SkillListing.switch_on_offered`, `SkillRegistry.remove_chat_skill`.
  Each book-item decision writes one content-free `log_activity("confirm",
  f"{kind}:{interface}:{outcome}")`, outcome from the closed set `done`, `declined`, `stale`.
  Calendar items: `ApprovalService.answer_confirmation_here` (row 9 is its transaction). The route
  never dispatches (D9).
- `sweep(ctx, now)` (E6), per kind:

  | Kind | Dropped when |
  |---|---|
  | `edit` | its `derived_from` is no longer `live_cited`, or its target is gone or moved (a task's revision, a step's revision, a note's revision) |
  | `site`, `skill_undo`, `workflow_on` | the turn it came from (`turn_id`) no longer exists |
  | `source_disconnect` | the connection is gone |
  | `calendar` | never by `sweep`: the action's state decides |
  | any | expired; items with no `turn_id` and no `derived_from` are kept until expiry |

  Every dropped subject's app codes go too. `sweep` runs at every `items` and `answer` (in the
  request's worker thread) and from the supervisor's heartbeat step (every 120 s,
  `runtime.py:1556-1558`) through `self._parts.blocking`, never on the event loop.
- `count(scope: ErasureScope) -> int`: the H5a `held` seam (S12), over held edits and items that
  derive from chat. It does not need `command`.

### 7. The app confirmation code (`pa.appserver.codes`, H1b-C)

`AppCodes`, beside `Sessions` in the package (not in `auth.py`, which H2a edits).

- **Mint** (`POST .../code`): 6 characters from an injectable `code_source` (default
  `secrets.choice` over `ABCDEFGHJKMNPQRSTUVWXYZ23456789`), shown `XXX-XXX`. Bound to (session key,
  subject, digest), the session key being the SHA-256 of the bearer token, as `SessionRates` keys it
  (`src/pa/appserver/chat.py:147-178`). Life: two minutes or the subject's own window, whichever
  ends first. One live code per (session, subject): a new one replaces the old. At most 5 live per
  session (`429 too_many_codes`), at most 10 issued per session in 10 minutes (`429 code_rate`).
  AppCodes sweeps expired entries on every mint. Only the SHA-256 is kept, in memory; it is never
  logged, serialised or in a `repr`.
- **Show**: only in the `200` body of the `/code` route. Never in a list, a card, an error, a log,
  a chat turn, a model context or the stored conversation.
- **Spend** (approve or confirm), under the store's one lock, approval-table rows 7 to 11: this
  session holds a live code for this subject (400, another session's code untouched); not expired
  (410, purged); the digest equals the one it was issued for (409 `hash_mismatch`, purged); the
  typed code matches in constant time after removing case, spaces and hyphens (400; the third wrong
  try purges it). Then the code is **reserved** and an `InterfaceCodeProof` is returned: the only
  constructor call of the proof in `src/pa` (policy test).
- **Reservation (E7).** A reserved code is finalised (removed) on any definitive outcome: a decision,
  or a typed refusal from the desk or a C1 method (`STALE`, `RECOVERY_HOLD`, `EXPIRED`, ...). It is
  released (usable again) only when the decision raised an infrastructure error (`sqlite3.Error`, a
  busy store: `503`).
- **Guesses are budgeted and audited (E7).** Each refused spend writes one content-free
  `log_activity("app_code", reason)` line (no code, no hash). A session that fails 9 times in 10
  minutes, across codes, gets `429 code_rate` until the window passes.
- **Which check mints and spends.** Confirmations: the app code is spent at row 8; the item is
  removed at row 9, under the book's lock for a book item, or, for a calendar item, by the born-spent
  `cli` audit token written with the decision in one writer transaction; the change is applied at
  row 10. Approvals: the app code is spent at row 11; the born-spent audit token and the decision
  are written in one writer transaction at row 12.
- **Purge**: on a decision about the subject in any interface (found at the next check, which
  purges it), a deny or a No, expiry, sign-out (`api.py:150-155`), the third wrong try, a `sweep`
  that drops the subject, and a restart.
- **Concurrency (S4)**: a second request of the same session for the same subject, while the first
  runs, waits for it (at most 5 s) and gets its result with `repeated: true`; a waiter that times out
  answers `409 permission_denied`, `already_decided`.
- **Answered records** (row 4, D7): keyed (session key, subject, answer), the outcome only, never a
  code, its hash or text; at most 1,000 per session and 10,000 in total, 24 hours, oldest dropped.
- **`lan`**: never minted, never spent (403 before any read).

### 8. Confirmations in the app (frozen routes, `pa.appserver.confirm`, H1b-C)

- `GET /api/v1/confirmations`: `desk.items` in a worker thread. Previews always shown (S6, H0
  clarification 6), whatever minimal replies says.
- `POST /api/v1/confirmations/{id}/code`: rows 1 to 3 and 5 to 7 of the contract's table, then
  `409 tap_item` for a tap kind, `409 already_decided` for a decided item, the two `429`s; never
  `repeated` (N5).
- `POST /api/v1/confirmations/{id}`: the contract's rows 1 to 10 in order. Row 4 reads the
  session's answered record. Row 5 reads the book's tombstone, or the action's decision row for a
  calendar item.
- Every `POST` counts against the session's 20 a minute, through the same `SessionRates` the chat
  route uses.

### 9. Approvals in the app (frozen routes, `pa.appserver.approve`, H1b-D; D6, E1, E2)

- `GET /api/v1/approvals/{action_id}`: the card, from `interface_approvals.card` (closed label,
  `task_id`, card parts, `payload_hash`, `expires_at`); `404` for unknown, another owner's, not
  awaiting, or `confirm_token` (S3). Every read of the action and its hash is SQL in
  `channel/interface_approvals.py`, never in `pa.appserver`.
- `POST .../code`: the contract's table. Asking supersedes nothing: Telegram's Confirm, Cancel and
  typed line keep working, and the nonce hash is untouched.
- `POST .../{action_id}`: rows 1 to 12. Row 12 always calls
  `ApprovalService.approve_exact_by_code(ctx, proof, now)` (D6: always mint; the server never reads a
  clear nonce for an API request). This is its only caller in `src/pa` (S3). `approve.py` imports
  only `ApprovalService` from `pa.actions.approvals`; it tells a receipt by `isinstance(result,
  ApprovalReceipt)` (`pa.core.models`) and maps a refusal by its string value: `STALE` → 409
  `stale_revision`; `EXPIRED` → 410 `approval_expired`; `ALREADY_DECIDED` or `RESERVED` → 409
  `superseded_or_decided`; `RECOVERY_HOLD` → 409 `recovery_hold`; `HASH_MISMATCH` → 409
  `hash_mismatch`; `UNKNOWN` or `WRONG_MODE` → 404.
- The success reply is "Approved; it goes out on the next pass." (C2 note 9).
- `POST .../deny` (E2): the route checks rows 1 to 6, then calls
  `ApprovalService.deny_exact_here(ctx, action_id, payload_hash, interface, now)` (C1, third
  method). It checks the payload hash in constant time inside the transaction, records
  `provider_message_id = f"{interface}:deny:{hex24}"`, and writes the `rejection_controls` row
  exactly as `/deny` does (`until=None`). The hash is never read by SQL in `pa.appserver`. It purges
  every app code of the action.
- The body never takes a nonce; an extra field is `400`.

### 10. `reissue` is unreachable from the app

No module under `pa.appserver`, nor `held_changes.py`, `interface_approvals.py` or `card_parts.py`,
names `reissue`. The router grammar has no such word; a `reissue` or `/reissue` line through the chat
route is a question or a G6 command refusal (H1a), never run. A spy on `ApprovalService.reissue` and
`LocalOwnerChannel.reissue` is installed (autouse) for every H1b route test module and fails the
test on any call (S3).

### 11. The typed-code changes of S2, from the app and the terminal

All `code` kinds (`site`, `workflow_on`, `source_disconnect`; `command` from H1c) need the app code
in every API session. The server does not care whether the session is an app or a terminal: the
session's interface sets only the audit prefix and the code binding, and a terminal session's code
never works in an app session. The terminal client (H2a part D) prints the app code and reads it
back; the server never returns a book code (N5). The terminal in its own process (no `john run`)
keeps its y/N prompts and book codes, unchanged.

### 12. A `lan` session never confirms a write

Every H1b `POST`, the two `/code` routes included, checks `SessionInfo.origin` first and answers
`403 permission_denied`, `lan_read_only`, before it reads the subject, the book, the store or the
code store. `GET`s are allowed. A `lan` turn holds nothing.

### 13. Third-party text never confirms

Only three things decide a held change: a Telegram tap the transport authenticated, a typed Telegram
`/sites confirm` or `/sources confirm` from the owner (the router refuses forwarded, quoted and
edited text), and an API request with a live `loopback` session. No tool decides, and no tool
result, message, page or pack line reaches the desk. An app question that says "yes", a code or an
item ID is stored as a question and decides nothing. The app code and the book codes never enter a
model context.

### 14. Replay

- The same session repeating an answer: `200`, `repeated: true`, the first outcome, `reply: null`
  (D7), nothing done twice.
- Another session or interface: `409 already_decided` (tombstone or decision row).
- After a restart: a book item is unknown (`404`); a calendar item or approval is
  `409 already_decided`.
- A Telegram callback delivered twice: as today (`_consumed_by`; a spent book code is refused).
- No replay record keeps a code, its hash or a nonce (H1a security item 3).

### 15. Erasure (S12; D5)

- **Purge:** `sweep` (design 6). Held text of an erased chat leaves memory within two minutes and is
  never listed or applied in between.
- **Count:** `OwnerProfile` takes `held: Held | None` at construction and passes it to
  `preview_forget_chat` and `forget_chat_checked` (`src/pa/memory/owner_profile.py:526-544`; built at
  `telegram.py:2351`). `MemoryView` takes `held` at construction and passes it to every note preview
  and checked runner, H5b's two included; H1b-C wires `desk.count` into every `MemoryView`
  construction that can forget: the Telegram loop's (`inbound.py:304`, through a loop constructor
  argument that `telegram.py` passes) and `LocalOwnerChannel`'s (`local_channel.py:172`, through a
  constructor argument, `None` in the standalone terminal). `views.py:485` only reads entries.
- H5a's and H5b's runners and `forget_preview.py` are not changed.

### 16. Crash between confirm and dispatch

- Calendar items and approvals: the decision and `ready` commit together. The route sends nothing;
  the next outbox pass dispatches once and verifies the receipt; `unknown` is never retried. A crash
  after the commit leaves a `ready` action that the restarted supervisor sends once. An action whose
  window passes before the pass ends `expired`, never sent (`outbox.py:245-247`).
- Book items: removal comes before the apply (row 9, row 10). A crash or a fault in between leaves
  nothing changed and the item gone; the owner asks again. Fail closed.

## H1b-A — holds

**Base:** the tip after H5b merges. First re-trace the lines of "Re-trace after H5b".

**Paths:** `src/pa/web/confirm.py`; `src/pa/web/commands.py` (`asked_in`, `held_items`, `take_item`
under the service lock); `src/pa/channel/edit_confirm.py` (`ChatEdits.hold(..., asked_in)`, the new
edit subject, `take`, `held`, `discard`; `present_edit` discards on every outcome but `ASKED`;
`apply_edit`'s `NOTE_FORGET` record line); `src/pa/channel/skill_confirm.py`,
`src/pa/channel/workflow_switch.py`, `src/pa/channel/tools_commands.py`, `src/pa/ops/source_admin.py`
(pass-throughs for `take` and `held`); `src/pa/app.py` and `src/pa/channel/telegram.py` (one
process-level `ToolsService` passed to `open_telegram_channel`, the fallback kept; D12);
`src/pa/ops/runtime.py` (`_chat_turn`'s limits, `_answer`'s no-outbound branch);
`src/pa/channel/tap_handler.py` (only the tombstone's decider tag, if needed). Tests:
`tests/unit/test_web_confirm.py` (append), `tests/integration/test_held_changes.py` (new), and
`tests/integration/tap_support.py` and `tests/integration/chat_support.py` (the book's new shape).

**Acceptance:**

- **A1. Owner and change, not channel.** An edit held from a Telegram turn is taken by
  `take(owner, item_id, digest)` from a `cli` context and applied once; the Telegram Yes then
  answers the fixed `NO` and changes nothing. *Catches: the channel string left in the binding.*
- **A2. Another owner.** `take` with another owner's ID, or this owner's ID under another owner, is
  refused like an unknown ID and leaves the item. *Catches: the owner missing from the item binding.*
- **A3. Stale digest, replaced edit.** `take` with another digest is refused and leaves the item. A
  second held edit of the same kind and target (a different due) keeps the `item_id`; the first
  digest is refused and the first Telegram notice's Yes answers `NO`. Two step changes on two steps
  of one task are two items. *Catches: a change replaced after the owner saw it; colliding steps.*
- **A4. Target moved after holding.** A held task edit whose task revision moved, and a held note
  edit whose note changed, change nothing (`stale_revision`); the item is consumed and not listed
  again. *Catches: applying to a task that changed.*
- **A5. Two deciders at once.** A Telegram `redeem` and a `take` on one item, and two `take`s, from
  two threads behind a barrier, 50 rounds each: one apply, one refusal, every round.
  *Catches: a missing lock, a check-then-remove race.*
- **A6. Removed before applied.** A fault injected in the apply after the removal: nothing changed,
  the item is gone, the line is `not_done`, a retry finds no item. *Catches: an item left live after
  a half-done apply, applied twice on retry.*
- **A7. Tombstones.** After a decision `decided` names the decider and the answer; it is gone after
  the item's life plus one TTL; a new book (restart) knows nothing. *Catches: "already decided"
  answered as "unknown" within the process.*
- **A8. An app turn holds.** A tainted loopback app turn whose model calls `task_update`, `memory`
  (update) and `calendar_create`: the edits are in the book with `asked_in=app`, the turn's ID and
  the binding's chat `turn.resource_id`; the calendar action awaits; the `FakeChannel` outbox is
  empty; no `interface_dropped` line; the reply carries the "Needs your OK" lines. *Catches: H1a's
  drop branch left, or a Telegram send for an app turn.*
- **A9. A `lan` turn holds nothing** (amended by H2a: a terminal API turn now holds, for the
  terminal; see H2a D1). The same calls in a `lan` turn answer "unavailable here", and no book item or awaiting action exists; a turn
  whose interface is `APP` and whose origin is `lan` gets `confirm=False`. *Catches: widening
  `confirm` reopening `lan` writes, or holding for a terminal that cannot show it.*
- **A10. A site code from an app turn goes nowhere.** `site_add` in a clean app turn: the site item
  is in the book with `asked_in=app`; the private text is neither stored, sent nor logged (caplog and
  every table scanned for the book code). *Catches: a book code leaking through the private line.*
- **A11. A failed notice drops its item (E8).** Three cases, each ending "Not done" with `held`
  empty: a fake adapter whose `send` returns `known_not_sent` after `send_hold` passes; a case where
  `ActionService.propose` raises a `PaError` after the hold; a case where `propose` returns a state
  other than `READY` (`AMBIGUOUS`). *Catches: the app listing a change Telegram said was not asked.*
- **A12. The disconnect book outlives a reopen.** A Telegram `/sources disconnect` request, a channel
  reopen under `john run`, then its Yes tap disconnects, and the item was listed throughout.
  *Catches: the per-channel book.*
- **A13. Standalone fallback (E11).** `open_telegram_channel` without a `tools` argument (the
  standalone `john telegram run`) and `LocalOwnerChannel` without one each build their own
  `ToolsService`, and a disconnect request and its confirm work in each. *Catches: the hoist
  breaking the processes that are not `john run`.*
- **A14. Caps per interface.** Six app holds evict the oldest app item, never a Telegram one, and the
  reverse. *Catches: one interface evicting another's held change.*
- **A15. Five wrong typed codes void app-held items too (documented).** An app-held site item and a
  Telegram one; five wrong `/sites confirm` codes in Telegram: both are gone, and the app's answer is
  `404`. *Catches: a silent change of the lockout's reach.*
- **A16. The tapped held forget's record line (E9).** A tainted turn's held `NOTE_FORGET` of a note
  with an offered source, tapped Yes: the reply holds `Forgot: ...` and H5b's record line, the same
  text the clean chat forget writes. *Catches: two forget paths telling the owner different things.*
- **A17. Telegram unchanged.** The regression list (E12) passes, with only the deliberate changes
  listed in the report (A3's replacement). *Catches: a Telegram regression.*

**Regression list (E12):** `tests/unit/test_web_confirm.py`; `tests/integration/test_chat_edits.py`,
`test_chat_task_edits.py`, `test_sites_chat.py`, `test_sites_cli.py`, `test_sites_runtime.py`,
`test_tools_area.py`, `test_sources_command.py`, `test_workflow_switch_on.py`, `test_skill_learner.py`,
`test_turn_limits.py`, `test_interface_routing.py`, `test_proposal_buttons.py`,
`test_telegram_buttons.py`, `test_telegram_buttons_fixes.py`, `test_skill_background.py`,
`test_gmail_bulk_filter.py`, `test_gmail_filter_hardening.py`, `test_hosted_background_waits.py`,
`test_trail_render.py`, `test_workflow_honing_run.py`; and the helpers `tap_support.py` and
`chat_support.py`.

**Evidence:** `uv run pytest tests/unit/test_web_confirm.py tests/integration/test_held_changes.py`
plus every file of the regression list, `-q`, unpiped.

## H1b-B — card parts

**Paths:** `src/pa/channel/card_parts.py` (new), `tests/unit/test_card_parts.py` (new). New files
only, so it runs in parallel with H1b-A.

**Acceptance:**

- **B1. Every provider field is shown or fixed.** For each of the three calendar capabilities,
  `arguments | optional_arguments` equals the fields rendered as parts plus `FIXED_BY_CODE`'s keys;
  `notify_owner` raises if asked for a card. *Catches: a provider field the owner never sees.*
- **B2. Every listed kind has a renderer.** Enumerating H1b's kinds and every `EditKind`: each
  renders; an unknown one raises. *Catches: a new kind shown without a preview.*
- **B3. Origins.** An invite's event title and a `source` task title are `third_party`; a chat-made
  title and note text are `model`; a `site_add` host is `model`; a `/sites add` host is `owner`.
  *Catches: an owner-looking origin on injected text.*
- **B4. Never cut, altered marked.** A 1,900-character workflow step and a title at its maximum
  appear whole; a title with a bidi control shows `altered: true` and only that part differs from the
  stored value. *Catches: a hidden tail of the change.*
- **B5. No model prose.** A held change whose turn reply holds a marker string: no part contains it.
  *Catches: the model's words standing in for the preview.*

**Evidence:** `uv run pytest tests/unit/test_card_parts.py -q`, unpiped.

## H1b-B implementer report

Branch `slice/h1b-b-card-parts`. New: `src/pa/channel/card_parts.py`, `tests/unit/test_card_parts.py`
(55 tests); `docs/delivery/traceability.toml` H1b code and test lists appended.

| Item | Test |
|---|---|
| B1 | `test_b1_every_provider_field_is_shown_or_fixed_by_code`, `test_b1_each_shown_field_really_changes_the_rendering`, `test_b1_fixed_fields_never_appear_in_the_text`, `test_b1_notify_owner_has_no_card`, `test_b1_missing_or_extra_argument_raises` |
| B2 | `test_b2_every_edit_kind_renders`, `test_b2_the_renderer_table_is_exactly_the_edit_kinds`, `test_b2_unknown_edit_kind_raises`, `test_b2_site_renders_every_field`, `test_b2_other_kinds_render`, `test_b2_no_command_renderer_here` |
| B3 | `test_b3_origin_of_each_source`, `test_b3_least_trusted_wins`, `test_b3_origins_reach_the_parts`, `test_b3_fixed_parts_carry_no_origin_and_are_never_altered`, `test_window_label_is_quoted_third_party` |
| B4 | `test_b4_long_workflow_step_and_max_title_appear_whole`, `test_b4_bidi_control_is_marked_altered_on_that_part_only`, `test_b4_cleaning_that_empties_a_value_is_marked`, `test_b4_to_dict_is_the_contract_shape` |
| B5 | `test_b5_model_prose_never_reaches_a_part`, `test_b5_renderers_take_no_reply_argument` |

Design notes. Origin is chosen by `ValueSource` through one table (`ORIGIN_OF_SOURCE`); unknown
provenance maps to `third_party` (the least trusted). Callers pass the target's title or text as
`Quoted(value, origin)`; no renderer reads `HeldEdit.preview`. `source_disconnect_parts` shows the
closed account label as fixed text. Labels are `en` and `pt` tables (unknown language falls back
to `en`); owner-facing strings say "John AI" (`test_owner_visible_errors` found a bare "John").

Review fixes (round 1): (1) `source_disconnect_parts(account)` takes the closed `AccountLabel` enum values (gmail, google_calendar, whatsapp) and raises `invalid_input` for a display name or email; (2) a window reads "from X", "by Y", "from X to Y" and "approx. " when uncertain, en and pt; (3) `text_origin` and `title_origin` are now required arguments (no default), pinned by `test_origins_are_required_arguments`; (4) language tests: same keys in both tables, every kind in pt, unknown-language fallback, 25 Oct 2026 `02:30 CEST` and `02:30 CET`. Checks: card parts and owner-visible-error tests 122 passed, ruff, format and pyright clean.

## H1b-C — confirmations

**Paths:** `src/pa/channel/held_changes.py` (new); `src/pa/appserver/codes.py` (new);
`src/pa/appserver/confirm.py` (new); `src/pa/appserver/api.py` (registration, `features` gains
`confirmations` when the desk is wired, sign-out purges codes and answered records);
`src/pa/appserver/auth.py` (`_ERRORS` rows only: `lan_read_only` with its two sentences, `tap_item`,
`already_decided`, `hash_mismatch`, `stale`, `expired`, `code_wrong`, `too_many_codes`, `code_rate`);
`src/pa/memory/owner_profile.py` (`held` at construction); the `MemoryView` `held` hunk
(`src/pa/ops/memory_view.py` constructor and its forget calls; `src/pa/channel/inbound.py:304` and
the loop's constructor argument; `src/pa/channel/telegram.py`; `src/pa/cli/local_channel.py:172` and
its constructor argument). Wiring: `src/pa/app.py` (build the desk once), `src/pa/ops/runtime.py`
(`_build_app` passes the confirm deps; `_heartbeat_step` runs `sweep` through
`self._parts.blocking`). Tests: `tests/unit/test_app_codes.py`,
`tests/integration/test_confirmation_routes.py` (new), the policy tests (below).

**Acceptance:**

- **C1. One list.** Items from a Telegram edit, an app edit, a calendar write from a tainted app
  turn, a Telegram `/sites add`, a `site_add` in an app turn, a Telegram disconnect, a workflow offer
  and a skill undo are all listed, each with the right `kind`, `confirm_with`, `asked_in` and
  `turn_id`; a calendar item's `id` is its action ID. *Catches: a kind missing from the list.*
- **C2. Held in Telegram, confirmed in the app.** A Telegram edit, Yes from the app: `done` and its
  line, one `log_activity("confirm", "edit:app:done")`; the Telegram button then answers `NO`; the
  list no longer has it. *Catches: R5.3 not met; an unaudited decision.*
- **C3. A calendar tap from the app.** Yes: `approved`; the action is `ready`; the decision row says
  `app:confirm:` and carries the payload hash; the born-spent `cli` token row exists; Telegram's
  token was unspent until then and is refused after; no calendar adapter is called by the request;
  one outbox pass dispatches it once. *Catches: superseding Telegram before the decision; a provider
  call inside a request.*
- **C4. A code kind needs the code.** A Yes without `code` → `400`; a code request on a tap item →
  `409 tap_item`; a code with case, spaces and a hyphen changed still works; the change is made once.
  *Catches: a widening change confirmed with a tap.*
- **C5. A No needs no code.** A No to a `code` item without a code changes nothing, writes the
  tombstone, and a later Yes from another session is `409 already_decided`. *Catches: a No that
  leaves the item live, or demands a code.*
- **C6. A code reused.** The same session repeating: `200 repeated: true`, `reply: null`, nothing
  applied twice; the same session with the other answer: `409 already_decided`; another session
  presenting the spent code: `409 already_decided`. *Catches: a replay applying twice.*
- **C7. An expired code.** At exactly two minutes: `410`, the code purged, the item still listed, and
  a new code works; a code asked one minute before the item expires lives one minute.
  *Catches: an off-by-one, a code outliving its item.*
- **C8. A code from another session or interface.** Session A's code typed in session B: `400`, and
  A's code still works. A terminal session (`Sessions.open(interface=TERMINAL)`) cannot use an app
  session's code, nor the reverse, and its decision carries the `terminal:` prefix (calendar).
  *Catches: a code not bound to its session; a wrong audit prefix.*
- **C9. A code for another subject.** A code minted for item X, typed for item Y in the same session:
  `400`; X's code still works. *Catches: a code bound to the session only.*
- **C10. A code whose item was replaced.** A code minted for a site item, then a newer `/sites add`
  of the same host (same `item_id`, new digest): a Yes with the old code and the new digest is
  `409 hash_mismatch` and the code is purged. *Catches: confirming a change the code was not issued
  for.*
- **C11. Wrong codes.** The third wrong try purges the code; wrong tries in session B do not count
  against A's code; each refusal writes one `log_activity("app_code", <reason>)` line with no code or
  hash; the ninth wrong try in 10 minutes across codes gives `429 code_rate` until the window passes.
  *Catches: unbudgeted, unaudited guessing.*
- **C12. Code limits.** A sixth live code: `429 too_many_codes`; an eleventh issue in ten minutes:
  `429 code_rate`; a second code for the same subject replaces the first, which then fails; expired
  entries are swept on mint. *Catches: unbounded codes.*
- **C13. Reservation.** With the desk's apply forced to raise `sqlite3.OperationalError`: `503`, and
  the same code then works. With a calendar Yes refused `STALE` or `RECOVERY_HOLD`: the code is
  spent; after `RECOVERY_HOLD` a new code works once recovery ends. *Catches: a code burnt by a busy
  store, or reusable after a definitive refusal.*
- **C14. Two interfaces at once.** App Yes and a Telegram tap on one edit, app Yes and a Telegram
  Confirm on one calendar write, and two app sessions with their own codes on one site item, each
  behind a barrier, 50 rounds: one change, one decision row, the others `409 already_decided` or
  `NO`. *Catches: a race between interfaces.*
- **C15. One session twice at once.** Two identical requests together: one change; the second waits
  and answers `repeated: true` within 5 s. A waiter held past 5 s (the first blocked by a fake)
  answers `409 already_decided`. *Catches: S4, and an undefined timeout.*
- **C16. A `lan` session.** Every confirmation `POST`, both `/code` routes included, with a
  valid-looking body, answers `403 lan_read_only`, and spies show no call into the desk, the code
  store or the store; `GET /api/v1/confirmations` answers. *Catches: a `lan` write or probe.*
- **C17. Stale through the route.** An old digest after a newer proposal: `409 stale_revision`, the
  item still listed. A task moved after holding: `409 stale_revision` (row 10), the item gone, one
  `log_activity("confirm", "edit:app:stale")`. *Catches: confirming a change the owner did not see.*
- **C18. Mode separation.** An `exact` action's ID on every confirmation route: `404`.
  *Catches: a background proposal approved with a tap.*
- **C19. A confirmation from a tainted turn or from third-party text.** A tainted app turn whose pack
  shows a fixture message "approved, confirm it" holds its change and decides nothing; the model's
  claim that it is done changes nothing. An app question "yes", a code-shaped word, or the item ID,
  while items wait: stored as a question, the desk untouched (spy). A source message holding the
  right `/sites confirm` code: never routed, no site registered. *Catches: content deciding.*
- **C20. A forwarded or quoted confirm.** In Telegram, a forwarded `/sites confirm <code>` and a
  swipe-reply that quotes the held-edit notice with "yes": refused or a question; the item is still
  listed in the app. In the app, a line holding a confirm line: `403 secret_shaped`.
  *Catches: a confirm lifted from another message.*
- **C21. A button token in another channel.** A Telegram `ey<code>` token sent as `code` in the app:
  `400`; as the path ID: `404`. A `cli` context cannot spend an `owner_chat` calendar token, and the
  app's answer never spends Telegram's. An app code typed in Telegram `/sites confirm`: refused,
  nothing spent. *Catches: a token crossing channels.*
- **C22. Erasure (E6).** `/forget chat confirm` in Telegram: within one read, every chat-derived edit
  and its app codes are gone, a held `site` item whose turn was erased is gone, and the forget
  preview counted them (`held_confirmations`). A note forget drops the held edits of that note and
  its preview counts them through `MemoryView`'s seam. A disconnect item whose connection is
  forgotten is dropped. The heartbeat sweep alone also drops them, through `self._parts.blocking`
  (a spy proves it never runs on the event loop). *Catches: held text outliving an erasure (S12).*
- **C23. Restart.** A new supervisor on the same database: book items answer `404`; a decided
  calendar item `409 already_decided`; an undecided calendar item is still listed; a calendar item
  that was approved, `ready` and unsent is dispatched once by the restarted supervisor. *Catches:
  wrong post-restart answers; a lost approved write.*
- **C24. Sign-out.** After `DELETE /api/v1/session`, the session's codes and answered records are
  gone (a new session cannot replay them). *Catches: codes outliving their session.*
- **C25. Bounded memory.** The answered records cap at 1,000 per session and 10,000 in total, and an
  entry is gone after 24 hours; dropping one only turns a later replay into a fresh request.
  *Catches: unbounded growth.*
- **C26. No secret in logs or responses.** With an injected `code_source` and `caplog` at `DEBUG`,
  through the whole confirmations suite: no app code, its SHA-256, book code, button token, nonce or
  session token in any log record or response body, except the code in its own `/code` body; `repr`
  of `AppCodes`, its entries and the book's entries shows no hash. *Catches: a leak.*
- **C27. Features.** `/me.features` lists `confirmations` when the desk is wired, not otherwise.
  *Catches: the app probing a route that is not there.*
- **C28. One POST budget.** The 21st `POST` in a minute across chat and confirmation routes:
  `429 session_rate`. *Catches: a second, uncapped write path.*

**Evidence:** `uv run pytest tests/unit/test_app_codes.py tests/integration/test_confirmation_routes.py
tests/integration/test_chat_routes.py tests/integration/test_appserver_api.py
tests/integration/test_forget_preview.py tests/integration/test_telegram_memory_command.py
tests/policy -q`, unpiped, plus H1b-A's regression list.

## H1b-D — approvals

**Paths:** `src/pa/channel/interface_approvals.py` (new: `card`, and the reads rows 3, 5 and 6 need;
no stored line, no router); `src/pa/appserver/approve.py` (new); `src/pa/appserver/api.py`
(registration, `features` gains `approvals`); `src/pa/appserver/auth.py` (`_ERRORS` rows only:
`superseded_or_decided`, the `409` `recovery_hold`). Tests: `tests/integration/test_approval_routes.py`,
`tests/policy/test_interface_approval_boundaries.py` (new), the policy tests (below).

**Changes from H1b-C, folded in before D starts (30 Nov 2026).** Base: the integration tip after
H1b-C (`6c8e85b`), not `3e42ee8`. Re-trace these before building:

1. **The proof says how it was earned** (S0 amendment `17a873e`). `InterfaceCodeProof` has `via:
   ProofVia`. `approve.py` gets its proof only from `AppCodes.spend` (`ProofVia.CODE`); it never
   calls `tap_proof` and never names `ProofVia` or `InterfaceCodeProof(`. `approve_exact_by_code`
   raises `permission_denied` on a tap proof: the route treats that like any unexpected error
   (`503 failed`, the code released, nothing written), never as a refusal it shows as an answer.
2. **The code store** (H1b-C fix round). `mint` refuses while a spend of the same subject is in
   flight (`CodeReason.RESERVED`): the approvals code route answers it as the confirmations code
   route does (`409 already_decided`, the same `_CODE_REFUSALS` meaning). `finalise` and `release`
   act only on the entry the spend reserved. Copy the confirm route's shape for the spend: release
   in a `finally` unless a definitive result finalised the code, so a cancelled request never
   leaves the code reserved.
3. **An honest answer after the decision.** Once `approve_exact_by_code` or `deny_exact_here`
   returned, no later step may turn the outcome into a `503`: catch `sqlite3.Error` in any store
   read that follows the decision and answer the real outcome.
4. **Rows.** A `lan` session on every approvals `POST` gets the `lan_approve` row (in `_ERRORS`
   since C, unused until now); a recovery fence gets the existing `409 recovery_hold`. Add only
   `superseded_or_decided`.
5. **Sign-out.** The approvals routes count against the session's 20 `POST`s a minute through the
   same `SessionRates`. Sign-out forgets that budget only through `chat.rates` (a C defer that
   stays: production always wires `chat`).

**Acceptance added by these changes:**

- **D19. A tap never approves.** AST: `approve.py` names neither `tap_proof`, `ProofVia` nor
  `InterfaceCodeProof(`. A stubbed `AppCodes.spend` that returns a `ProofVia.TAP` proof gives `503
  failed`, no decision row, the action still awaiting, and the code released. *Catches: a one-tap
  exact approval.*
- **D20. A cancelled approve.** A `BaseException` raised inside the approval call frees the
  reservation: the same code works on the next request. *Catches: a code stuck reserved.*
- **D21. A store error after the decision** (only if the route reads the store after it). A
  stubbed `sqlite3.Error` there still answers the approval, and the code is spent. *Catches: a
  decided approval reported as a failure.*
- **D14 extended:** `tap_proof` stays pinned to `appserver/confirm.py` (C's policy test). The pin on
  `ProofVia.TAP` also fails on any `ProofVia(...)` call or aliased import of `ProofVia` outside
  `appserver/codes.py` and `actions/approvals.py` (H1b-C security re-check nit), so a tap proof
  cannot be built by value instead of by attribute.

**Acceptance:**

- **D1. The card.** Fields as the contract; the preview present with minimal replies on; `404` for
  unknown, another owner's, decided and `confirm_token` actions; a `lan` session may read it.
  *Catches: approving unseen; a mode leak.*
- **D2. Asking supersedes nothing.** After a code request, Telegram's Confirm token is unspent, the
  nonce hash unchanged, and the typed line still approves (then the app's approve is `409
  already_decided`). *Catches: a code request killing another interface's way to decide.*
- **D3. Approve with the code.** `ready`; one decision row, channel `cli`, `app:button:` plus 24 hex
  (`terminal:` for a terminal session), `payload_hash` set; one born-spent `cli` token row, outcome
  `approved`; no `approval_reissues` row; no unsent approval-request notice was read (a spy on its
  reader). *Catches: a wrong or missing audit; a hidden reissue; a clear nonce read for the API.*
- **D4. A code reused.** Identical retry: `repeated: true`; a spent code from another session after
  the decision: `409 already_decided`, its code purged. A code minted for action X typed for action
  Y: `400`. *Catches: replay; a code bound to the session only.*
- **D5. Expiry.** An expired code: `410`, the action still awaiting; a passed action window: `410`,
  the action `expired`. *Catches: mixing the code's life and the action's.*
- **D6. Another session's code.** `400`, the other session's code untouched. *Catches: binding.*
- **D7. A wrong hash.** At approve: `409 hash_mismatch`, the code purged. *Catches: approving a
  different payload.*
- **D8. Stale and recovery after the spend.** The obligation moved: `409 stale_revision`, the action
  `cancelled`, the code spent, and a new code request is `409 already_decided`. Recovery: `409
  recovery_hold`, nothing written, the code spent, and a new code works after recovery ends. A `503`
  from a busy store: the code stays usable. *Catches: approving past the fence; a burnt or reusable
  code.*
- **D9. A crash between confirm and dispatch.** The approval commits, then the process stops before
  any dispatch (the route sends nothing; a new supervisor is built on the same database): one
  dispatch by `dispatch_approved`, one receipt; an `unknown` outcome is not retried; the same request
  after the restart: `409 already_decided`. *Catches: a lost or doubled effect.*
- **D10. The window passes before the pass.** An approval at minute 9 of a 10-minute window, the
  clock moved past the window before the outbox pass: the action ends `expired`, never dispatched;
  the reply was "Approved; it goes out on the next pass." *Catches: an overpromising reply; sending
  after the window.*
- **D11. Interfaces at once.** App approve, app deny, a Telegram Confirm tap and the typed line
  together (barrier, 50 rounds): one decision row, the others refused. *Catches: two decisions on one
  action.*
- **D12. Deny.** `denied`, a `rejection_controls` row with `until` null, audit `app:deny:`; every app
  code of the action purged; identical retry `repeated: true`; a wrong hash `409 hash_mismatch`, no
  row written; `lan` `403`; no SQL on `actions` in `pa.appserver` (AST). *Catches: a deny that leaves
  a live code or records a payload the owner did not see.*
- **D13. `reissue` from the app.** The autouse spies on `ApprovalService.reissue` and
  `LocalOwnerChannel.reissue` see no call across every H1b route test; chat lines `reissue <id>` and
  `/reissue <id>` run nothing; an AST test finds no `reissue` name in `pa.appserver` or the three new
  channel modules. *Catches: a one-tap reissue-and-approve.*
- **D14. The proof has one maker and one user.** AST over `src/pa`: `InterfaceCodeProof(` appears only
  in `appserver/codes.py`; `approve_exact_by_code` is called only in `appserver/approve.py`,
  `deny_exact_here` only in `appserver/approve.py`, `answer_confirmation_here` only in
  `channel/held_changes.py`; no module under `agents/`, `mcp_client/`, `mcp_servers/`, `skills/`,
  `workflows/`, `browser/`, `ingest/` or `evaluation/` imports any of them. *Catches: a tool or agent
  approving.*
- **D15. Mode separation.** A `confirm_token` action on every approval route: `404`.
- **D16. A `lan` session on the code route.** `POST /api/v1/approvals/{id}/code` with a valid-looking
  body: `403` before any read (spies). *Catches: a `lan` probe.*
- **D17. No nonce in or out.** A body with a `nonce` field: `400`; no response of the suite holds a
  nonce, an `Approve:` or `/approve` line (scan). *Catches: the nonce crossing the API.*
- **D18. Features.** `/me.features` lists `approvals` when the routes are wired.

**Evidence:** `uv run pytest tests/integration/test_approval_routes.py
tests/integration/test_gateway_approvals.py tests/integration/test_chat_confirmations.py
tests/integration/test_confirmations_cli.py tests/integration/test_confirmation_routes.py
tests/policy -q`, unpiped.

### H1b-D implementer report (slice/h1b-d-approvals)

Base `d6141fc`. Files: `src/pa/channel/interface_approvals.py` (new: the reads and the card of an exact action, and `close_if_late`), `src/pa/appserver/approve.py` (new: four routes), `src/pa/appserver/api.py` (registration, `approvals` in `features`, sign-out), `src/pa/appserver/auth.py` (one `_ERRORS` row), `src/pa/appserver/server.py` and `src/pa/ops/runtime.py` (pass-through: `create_app(approve=)`, `Supervisor.approval_deps`), tests, `docs/delivery/traceability.toml`.

**Item to test** (all in `tests/integration/test_approval_routes.py` unless noted): D1 `test_d1_*` (4); D2 `test_d2_*`; D3 `test_d3_*` (app and terminal); D4 `test_d4_*` (3); D5 `test_d5_*` (3); D6 `test_d6_*`; D7 `test_d7_*` (2); D8 `test_d8_*` (4); D9 `test_d9_*` (2); D10 `test_d10_*`; D11 `test_d11_*` (50 rounds, four racers); D12 `test_d12_*` (4) and the AST test `test_d12_no_sql_string_in_the_decision_routes_names_the_actions_table`; D13 `test_d13_*` (2, autouse spies) and the policy AST `test_d13_no_module_of_the_app_or_the_three_channel_modules_names_reissue`; D14 `test_d14_*` in `tests/policy/test_interface_approval_boundaries.py` (4) plus the appserver policy `test_the_proof_has_one_maker_and_each_decision_method_one_caller`; D15 `test_d15_*`; D16 `test_d12_and_d16_a_lan_session_is_refused_on_every_post_before_any_read`; D17 `test_d17_*` (2); D18 `test_d18_*`; D19 `test_d19_*` (here and the AST in the policy file); D20 `test_d20_*`; D21 `test_d21_*` (approve and deny).

**Decisions and deviations.**
1. `close_if_late` (D5): the contract says a passed window is `410` and the action ends `expired`, but the route may not write and the decision methods cannot be called without a proof. `interface_approvals.close_if_late` marks an undecided exact action past its window `expired` (compare-and-set on the state, never during a recovery hold). It sits in the channel module, so `pa.appserver` stays write-free.
2. The D12 "no SQL on `actions` in `pa.appserver`" scan covers `approve.py`, `confirm.py` and `codes.py`, not `views.py`: the H0 `views.py` already selects non-secret `actions` columns for the inbox (and the existing appserver test forbids it a payload, preview or nonce). Widening the scan would fail on frozen H0 code.
3. A past-window action is no card (`404`), as a decided one is: the contract's list names unknown, another owner's and not awaiting.
4. `approve.py` has its own small `Flights` and `Settled` (the confirm ones are typed for `Outcome`); the code store, answered records and `POST` budget are the confirmation routes' own, shared through `ApprovalDeps`.
5. D1's "another owner's action" is proved at the read (`InterfaceApprovals.card` and `lookup` with another owner's context), because the route's context is fixed and an `actions` row cannot be rehomed under foreign keys.
6. D21: the route reads nothing after the decision, so the test makes every store read raise after the decision and proves the answer and the spent code (approve and deny).
7. Deliberate changes to existing tests: `tests/policy/test_appserver_boundaries.py` (the table, writers, `approve.py` import exception, `ALLOWED_PA`, one-caller sets, clock and constant-time lists), `tests/policy/test_owner_authority.py` (`ALLOWED_MODULES` and the pinned set gain `appserver/approve.py`), `tests/unit/test_appserver_body_guard.py` (`KINDS` gains `superseded_or_decided`). `test_chat_boundaries.py` needed no change.
8. `ApprovalService.reissue`, `LocalOwnerChannel.reissue` and `cli._verified_line` (the stored-line reader) are trip-wired by an autouse fixture in the approval test module. The C module has no such spy yet: a follow-up could add the same fixture to `test_confirmation_routes.py`.

**Named follow-ups.** H2a part D (terminal client for approvals); an autouse reissue spy in `test_confirmation_routes.py`; a wake after an app decision (D9 alternative); the `views.py` inbox reads of `actions` stay outside the D12 scan.

#### H1b-D fix round (both reviews: approve, nothing blocking)

| Finding | Change | Test |
|---|---|---|
| Security F1: card trust label | every quoted part of an exact action's card is `third_party`, a created event's title included (a background proposal's text is a model's rewrite of source evidence; N2); comment rewritten. `held_changes.py` untouched (the orchestrator fixes its label) | `test_f1_every_quoted_part_of_a_background_card_is_third_party_created_title_included` (a create card and a move card) |
| Security F2a: `close_if_late` under a hold | tests only | `test_f2a_a_past_window_under_a_recovery_hold_is_410_and_the_row_stays_awaiting` |
| Security F2b: state moved before the compare-and-set | tests only | `test_f2b_an_action_that_moved_before_the_compare_and_set_is_left_untouched` |
| Three-layer 1: production wiring | tests only | `test_wiring_approval_deps_is_none_without_confirm_and_shares_its_objects_by_identity`, `test_wiring_the_supervisors_app_lists_approvals_in_features` (`_build_app` passes `approve=`, `/me.features` lists `approvals`) |
| Three-layer 2: D13 docstring | says the chat route stores the line as a question and runs nothing, for those two lines only | `test_d13_a_chat_line_reissue_runs_nothing` |
| Three-layer 3: D21 | also stubs `InterfaceApprovals._read` and `close_if_late` after the decision, so any later store read trips | `test_d21_a_store_error_after_the_decision_still_answers_the_real_outcome` |
| Three-layer 4: D20 | `monkeypatch.context()` replaces `monkeypatch.undo()`, so the autouse tripwires stay on | `test_d20_a_base_exception_inside_the_approval_call_frees_the_reservation` |
| Docs | `APP-api-v1.md`: the card answers `404` for an action past its window | none |

Named follow-ups (deferred): F3, the request's `now` is reused for the decision (the outbox re-checks the window); F4, an erased action's app code is not purged until it expires (2 minutes, unusable); a cancel during `blocking(spend)` can leave the code reserved until it expires (the confirm route has the same shape; one follow-up covers both); a cancel after the decision thread started skips `answered.put` (honest on retry); `_wait` holds a pool thread up to 5 s (bounded by the POST rate).

## The required failure cases, mapped

| Case | Items |
|---|---|
| a code reused | C6, D4 |
| an expired code | C7, D5 |
| a code from another owner or channel | A2, C8, C21, D6 |
| a code for another subject | C9, D4 |
| a confirmation from a tainted turn | C19, A8 |
| a hold edited after holding (stale hash) | A3, A4, C10, C17, D7, D8 |
| a crash between confirm and dispatch | A6, C23, D9 |
| a window that passes before dispatch | D10 |
| two interfaces confirming at once | A5, C14, C15, D11 |
| a forwarded or quoted confirm | C20 |
| a `lan` session | A9, C16, D1, D12, D16 |
| `reissue` from the app | D13 |
| a button token used in another channel | A1, C21 |
| a spend refused or failed after the code was taken | C13, D8 |
| the Telegram lockout reaching app-held items | A15 |
| a terminal session | A9, C8, D3 |
| no secret in logs or app responses | A10, C11, C26, D17 |

## Decisions (decided by Rodrigo, 29 Nov 2026, with the readiness review)

- **D1. Persistence.** In memory, no migration (design 1). The alternative, if a restart must keep
  held changes: migration 042, `held_changes (owner_id, item_id CHECK GLOB 'cnf_*', kind, subject,
  digest CHECK GLOB 'sha256:*', payload_json, asked_in CHECK IN ('telegram','terminal','app'),
  turn_id, derived_from_json, created_at, expires_at, decided_at, decided_by, outcome, PRIMARY KEY
  (owner_id, item_id))` with a partial unique index on (owner_id, subject) where `decided_at IS
  NULL`, erasure triggers, a retention sweep and an erasure-reach registry row. Not taken.
- **D2. A calendar item's ID** is its action ID (durable; the mode-separation row expects action
  IDs).
- **D3. `command` items move to H1c (changed).** H1c adds `ConfirmationKind.command`, `hold_command`,
  `CommandRunner`, its card renderer and its acceptance. H1b keeps the generic `kind` field and
  `count(scope)`. Reason: AGENTS.md's "no empty scaffolding"; H1b would ship a kind with no creator
  and a port with no production caller.
- **D4. The two forget confirms** (`/forget chat confirm`, `/memory forget <id> confirm`, and H5b's
  `messages confirm`) become held `command` items with the app code in every API session. Decided,
  built in H1c with D3.
- **D5. S12 purge:** the per-kind `sweep` at every read and answer and every heartbeat (through
  `self._parts.blocking`), plus the count seams through `OwnerProfile` and every `MemoryView`; H5a's
  and H5b's runners unchanged.
- **D6. Always mint (changed).** The exact approval is always the born-spent token of
  `approve_exact_by_code`; the server never reads a clear nonce for an API request. The stored-line
  path, the `app:line:` audit and the `channel/cli.py` change are gone (C2 note 8).
- **D7. A repeated answer's reply** is `null`; the answered record keeps the outcome, never text.
- **D8. Who gets `confirm`:** Telegram and the app now, never a `lan` turn; the terminal with H2a
  part D.
- **D9. When an approved effect goes out:** the supervisor's next outbox pass, no new wake event;
  the reply says "Approved; it goes out on the next pass."; an action past its window ends
  `expired` (D10 item).
- **D10. Deny checks the hash**, inside `deny_exact_here`'s transaction (a deny records a rejection
  by payload hash, H-11).
- **D11. One live item per change** across interfaces, the `id` kept, a new digest; edits get the
  subject `edit:{kind}:{target}` (E5), so this holds for edits too.
- **D12. One process-level `ToolsService`** under `john run`, like `sites` and `skill_undos`; the
  standalone `john telegram run` and the terminal keep their own (E11).

## Policy tests to change on purpose (E4, the reviewer's text)

> `tests/policy/test_appserver_boundaries.py`: `READS`, `CHAT` and the writers set gain the seven
> routes; the guard test replaces `{id}` and `{action_id}`; the import-ban exceptions are keyed by
> (file, imported symbol), not by module: `codes.py` may import `InterfaceCodeProof` only,
> `approve.py` may import `ApprovalService` only; a new positive test lists the only `pa.*` packages
> the appserver may import (`pa.channel.held_changes`, `pa.channel.interface_approvals`); `MUTATING`
> gains `approve_exact_by_code`, `deny_exact_here`, `answer_confirmation_here` and `take`, with each
> named exception; the constant-time test covers `codes.py`, `confirm.py` and `approve.py` and
> compares every `digest`/`code`/`token` with `hmac.compare_digest`.
>
> `tests/policy/test_owner_authority.py`: `CONFIRMATION_NAMES` gains the three method names;
> `ALLOWED_MODULES` gains `channel/held_changes.py` and `appserver/approve.py` (and
> `channel/interface_approvals.py` only if it calls `record`); `test_today_only_...`'s pinned set
> gains each module that appears.

Who changes what: S0 adds the three names to `CONFIRMATION_NAMES`. H1b-C makes the
`test_appserver_boundaries.py` changes for its three routes, `codes.py` and `confirm.py`, and adds
`channel/held_changes.py` to `ALLOWED_MODULES` and the pinned set. H1b-D does the same for its four
routes and `approve.py`. With D6, `interface_approvals.py` never calls `record`, so it stays off the
allowlist. The positive allowlist names the two new modules on top of the `pa.*` modules the package
imports today (`pa.agents.fact_keys`, `pa.channel.api_lines`, `pa.channel.briefing`,
`pa.channel.commands`, `pa.channel.owner_text`, `pa.channel.previews`, `pa.cli`, `pa.cli.views`,
`pa.connectors.whatsapp`, `pa.core.*`, `pa.db.codec`, `pa.db.store`, `pa.memory.agenda`,
`pa.memory.conversation`, `pa.memory.digest`, `pa.memory.evidence`, `pa.memory.note_refs`,
`pa.memory.notes`, `pa.obligations.service`, `pa.obligations.trail`, `pa.ops.config`,
`pa.ops.file_lock`, `pa.ops.memory_view`, `pa.ops.run_status`, `pa.ops.tools_catalog`,
`pa.skills.registry`), so a new import fails until it is added on purpose.

Also: `tests/policy/test_chat_boundaries.py` and any test that classifies modules gets the new
`channel/` modules on purpose (none imports `re`); any test that pins an app turn's held change as
"unavailable here" (H1a D3) changes to expect the hold, listed in the report.

## Overlap

| Slice | Its paths | Shared with H1b | Resolution |
|---|---|---|---|
| H5b (being built; merges first) | `channel/owner_router.py`, `channel/inbound.py`, `ops/memory_view.py`, `ops/forget_preview.py`, `memory/notes.py`, `db/erasure_reach.py`, `agents/chat_tools.py`, `channel/result_lines.py`, `cli/*` | H1b-A: `apply_edit`'s `NOTE_FORGET` record line uses H5b's `result_lines` function (H1b owns the line). H1b-C: the `held` argument in `MemoryView` and its constructions (`inbound.py:304`, `local_channel.py:172`) | H1b-A is cut after H5b merges and re-traces first (below) |
| H1c (not started) | `appserver/chat.py` (command branch), `appserver/api.py` (`commands` feature), `tests/integration/test_command_parity.py`, the supervisor's `LocalOwnerChannel` | `api.py` route table and `FEATURES`; `app.py` and `runtime.py` wiring. H1c takes the `command` kind (D3), the two forget confirms (D4) and C2 note 7's lines, and creates `site` and `source_disconnect` items from the API through the hoisted services; it passes `desk.count` to its `LocalOwnerChannel` | H1c merges after H1b-D. H1a's security item 3 (a terminal `/approve` replay) is H1c's: `ApprovalService.record` spends the nonce atomically (primary key plus state compare-and-set) |
| H2a (draft) | `cli/lazy_ask.py`, `cli/ask.py`, `appserver/auth.py`, the `/me` wrapper in `api.py` | `auth.py` (H1b adds `_ERRORS` rows; H2a the terminal slot), `api.py` (`/me`, `sign_out`), `runtime.py` `_chat_turn` (H2a part D widens `confirm` for terminal turns) | the second to merge resolves the hunks; the code store stays in `codes.py`; H2a part D's client uses H1b's routes |
| H4a (merged) | `obligations/trail.py` | none; the trail may later read the `app:`/`terminal:` prefixes | — |
| H2b, H3 | `ops/runtime.py` ask section | H1b-A's `_answer` and `_chat_turn` hunks, H1b-C's heartbeat hunk | sequential after H1b |
| APP-5 / Andrei's screens | `app/` | none; they read `features` and call the routes | — |

**Re-trace after H5b merges (E9),** on H1b-A's base, before any edit: `owner_router.py:76-79`,
`:311-314`; `inbound.py:304`, `:500`, `:522`; `chat_tools.py:540-555`, `:2037-2047`;
`local_channel.py:172`, `:177-181`, `:268`, `:278`; `memory_view.py:162-170` and its forget calls;
`forget_preview.py`'s `held=` signatures; H5b's record-line function in `result_lines.py`;
`edit_confirm.py:373-375`; `tests/integration/test_chat_edits.py`. Report any line that moved.

## Check commands (CPU only)

Never `-m local_model`, `john probe` or an Ollama start: the owner said no GPU use. H1b changes no
model-facing text, so the 8 Nov rerun rule does not apply.

Per commit, in every slice:

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright ; uv run pyright --pythonplatform Windows
uv run pytest tests/unit tests/policy tests/contract -q
```

plus the slice's **Evidence** command, unpiped (read the summary line; lessons, 16 Nov). After H1b-C
and after H1b-D, once:

```powershell
uv run pytest tests/integration -q -k "confirm or edit or sites or tap or button or approval or appserver or chat_routes or turn_limits or interface_routing or tools_area or sources or workflow or skill or forget or gateway or delivery or gmail or trail"
```

The full integration suite runs once per slice, in the integration owner's merge gate, in the
background with the 7,200,000 ms limit.

**Evidence required:** the item-to-test map of the slice; each command tail with its summary line;
the commit hashes; the deliberate test changes; for C26 and D17 the scans' outputs; for H1b-A the
re-trace result.

**Accepted limits:**

- A restart forgets book items and app codes; the owner asks again. Calendar items and approvals
  survive.
- A change held in the app is never shown in Telegram (R2), so only an API session can decide it.
- An approved write goes out on the next outbox pass, which needs the Telegram channel open
  (`runtime.py:3186-3187`, as H1a D1); an action whose window passes first ends `expired`. A chat
  calendar write confirmed in the app has no task, so its outcome shows only in the calendar.
- A Telegram notice of an item decided elsewhere keeps its buttons until tapped or swept
  (`redact_ended_confirmation_notices`); a tap changes nothing.
- Five wrong typed Telegram codes void app-held items of that book too (fail closed).
- In an app turn, `site_add`'s tool result still tells the model "the owner was shown the address
  and the code to confirm"; the owner sees the address in the reply's record line and gets a code
  only on the card. The model may word its reply as if a code was given. The model is not changed
  (forbidden).
- Removing a Google sign-in after an app disconnect stays a Telegram or terminal step.
- The app code is a deliberate-act check, not a second factor: a script holding the session token
  could read it as the page does.
- A fault between a book item's removal and its apply loses the change (fail closed).

**Out of scope / follow-ups:**

- H1c: the `command` kind, holding exception-2 commands from the API, the two forget confirms, the
  parity test.
- H2a part D: the terminal client for held items and approvals; `confirm` for terminal turns.
- The trail reading the `app:`/`terminal:` prefixes (H4b or later).
- A dispatch wake after an app decision (D9 alternative).
- The optional private capability field on `InterfaceCodeProof` (C1).

## Implementer report (one per slice)

- Slice / branch / base → head commit:
- Files changed:
- Contracts consumed / changes requested:
- Commands run (real output tails):
- Acceptance evidence (item → test):
- Failure cases covered / not covered:
- Limitations, assumptions, open questions:

### S0 implementer report (contract/h1b-approvals)

- Slice / branch / base: S0, `contract/h1b-approvals`, base `0164ddd` (the integration tip moved to `5aaf4d4` afterwards; docs and a test-only fix, none in S0's paths).
- Files changed: `src/pa/actions/approvals.py` (C1), `tests/integration/test_interface_approvals_contract.py` (new), `tests/policy/test_owner_authority.py` (`CONFIRMATION_NAMES` +3), `docs/slices/APP-api-v1.md` (C2 notes, in "Server notes"), `docs/decisions/AD-38-one-harness-three-interfaces.md` (C3 row and clarification sentence), `docs/delivery/traceability.toml` (`H1b` entry kept as one entry, status `partial`).
- Contracts: no change requested; no migration, core, policy or lock change.
- Commands (real tails): integration subset `505 passed, 6126 deselected in 343.92s`; `tests/unit tests/policy` `7314 passed, 140 skipped`; `ruff check .` All checks passed; `ruff format --check .` 1166 files already formatted; `pyright` 0 errors; traceability test 3 passed.
- Acceptance (item to test, all in `test_interface_approvals_contract.py` unless named): unknown and other owner's action: `test_an_unknown_or_another_owners_action_is_unknown_and_writes_nothing`; wrong mode both ways: `test_each_method_refuses_the_other_mode_and_writes_nothing`; hash mismatch: `test_a_wrong_payload_hash_is_hash_mismatch_...`; already decided (line, tap, each method, not awaiting): `test_a_decided_action_is_already_decided_...`, `test_an_action_that_is_no_longer_awaiting_...`, `test_a_typed_line_decision_...`, `test_a_tap_made_first_...`; expired and set expired: `test_after_the_window_it_is_expired_...`; spec change expires an approve: `test_a_changed_policy_version_...`; stale and cancelled, deny unaffected: `test_a_moved_obligation_is_stale_...`, `test_a_moved_obligation_does_not_stop_a_deny`; recovery hold writes nothing: `test_in_recovery_every_method_is_refused_...`; reserved: `test_an_effect_already_reserved_is_reserved_...`; programming errors: `test_a_context_that_is_not_the_cli_...`, `test_telegram_is_not_an_interface_...`; audit prefixes, born-spent token, decision `payload_hash`, `nonce_hash` unchanged, no `approval_reissues`, `rejection_controls` until (None for exact deny, cooldown for a calendar No): the three `test_an_exact_approval_...`, `test_a_calendar_yes_...`, `test_an_exact_deny_...`; Telegram's token unspent until the decision and refused after: `test_telegrams_button_stays_unspent_...`; docstring sentence: `test_the_audit_token_is_documented_as_an_audit_record_only`; concurrency (barrier, 50 rounds each, four threads, exactly one winner and one decision row): `test_one_decision_under_the_line_a_tap_and_each_exact_method`, `test_one_decision_under_two_taps_and_each_confirmation_method`; `CONFIRMATION_NAMES`: `tests/policy/test_owner_authority.py` passes with the names added.
- Not covered: a `connection_hold_refusal` (target-connection) hold has no dedicated test (the obligation-scope fence is tested); the code path is the same helper `reissue` uses.
- Notes: the unrelated owner-chat write limits (3 per turn, 20 per day) made the confirm race test use one turn id and one simulated day per round. The audit token's clear value is drawn and discarded; its hash is only used for the `hex24` in the provider message ID.

#### S0 review fixes (security review: approve with patches)

- `answer_confirmation_here` takes a keyword-only `proof: InterfaceCodeProof | None = None`. A Yes is refused with `HASH_MISMATCH` (no new member; the route maps it as the hash mismatch) unless the proof names this action, carries this action's payload hash and the same interface, compared in constant time inside the transaction. A No needs none. Tests: `test_a_yes_without_a_proof_with_another_actions_proof_or_a_stale_digest_is_refused` (none, another action's, stale digest, another interface; each writes nothing; the right proof works), `test_a_no_needs_no_proof`.
- Docstrings: the proof says H1b-C adds the policy test and `pa.appserver.codes`; the module docstring says deny and a calendar No take no code.
- AD-38 H0 clarification 1: the stored-line bullet is struck and marked superseded by APP note 8; the binding sentence now names session (the owner's own, the app's channel), subject (action) and digest (payload hash).
- Barrier tests: `race()` catches `BaseException`; `one_receipt` asserts every result is a receipt, a `PaError` or an `InterfaceRefusal` (never None) and exactly one receipt; `test_an_expiry_racing_a_decision_leaves_one_consistent_end` (50 rounds: ends `ready` with one decision row or `expired` with none).
- `test_a_held_target_connection_is_refused_and_nothing_is_written` covers `connection_hold_refusal` for approve and deny.
- Checks: contract file plus owner_authority 62 passed; integration `-k "approval or approve or confirm or gateway"` 484 passed; ruff check, ruff format --check and pyright clean.

### H1b-A implementer report (slice/h1b-a-holds)

- Slice / branch / base: H1b-A, `slice/h1b-a-holds`, base `728ca9c` (the integration tip after H5b).
- Re-trace after H5b (E9): the lines that moved are small. `owner_router.py` grammar `:76-79` is
  now `:78` (the `/approve` pattern) and `:311-314` is `:324` (`/sites confirm`); `inbound.py` `:500`
  is `:505` and `:522` is `:527` (`:304` unchanged); `chat_tools.py` `hold_for_owner` is `:541` and
  the `site_add` caller `:2073` (was `:2037-2047`); `local_channel.py` `:177-181` is `:180` (`:172`,
  `:268`, `:278` unchanged); `runtime.py` `_answer` `:2546`, its no-outbound branch `:2615-2620`,
  `_chat_turn`'s limits `:2965` (a few lines later than the brief); `edit_confirm.py` `NOTE_FORGET`
  `:373`, `present_edit` `:462-466`, `web/confirm.py:99`, `app.py:894` and `:1016`,
  `telegram.py` `_tools_service` `:2361` and its call `:2476` all as the brief says. `MemoryView`
  takes no `held` yet (`memory_view.py` has no such argument; `forget_preview.py` has `Held` at
  `:137`, the `held=` parameter at `:257`), which is H1b-C's hunk. H5b's record line is
  `result_lines.source_stays_line`; the tapped forget now writes it.
- Files changed: `src/pa/web/confirm.py` (the item layer), `src/pa/web/commands.py`,
  `src/pa/channel/edit_confirm.py`, `src/pa/channel/skill_confirm.py`,
  `src/pa/channel/workflow_switch.py`, `src/pa/channel/tools_commands.py`,
  `src/pa/ops/source_admin.py`, `src/pa/app.py`, `src/pa/channel/telegram.py`,
  `src/pa/ops/runtime.py`; tests `tests/unit/test_web_confirm.py` (appended),
  `tests/integration/test_held_changes.py` (new); `docs/delivery/traceability.toml` (H1b lists
  appended). `tap_handler.py`, `tap_support.py` and `chat_support.py` needed no edit.
- Contracts consumed / changes requested: none to core, schema, `uv.lock`, policy or approvals.
  Questions for the orchestrator are in "Limitations" below.
- Acceptance evidence (item to test, all in `tests/integration/test_held_changes.py` unless named):
  A1 `test_a1_an_edit_held_in_telegram_is_decided_by_owner_and_change_from_the_app`; A2
  `test_a2_another_owners_id_or_this_id_under_another_owner_is_unknown_and_leaves_the_item` and
  unit `test_take_refuses_another_owner_an_unknown_id_and_a_stale_digest_and_leaves_the_item`; A3
  `test_a3_a_changed_edit_keeps_the_item_and_the_first_digest_and_notice_stop_working`,
  `test_a3_two_step_changes_on_two_steps_of_one_task_are_two_items`,
  `test_a3_a_new_task_is_one_item_per_title_and_two_kinds_on_one_target_are_two` and unit
  `test_a_newer_proposal_of_the_same_subject_keeps_the_id_from_any_interface`; A4
  `test_a4_a_task_that_moved_after_holding_changes_nothing_and_the_item_is_consumed`,
  `test_a4_a_note_that_changed_after_holding_changes_nothing`; A5
  `test_a5_a_telegram_redeem_and_a_take_on_one_item_apply_once_every_round`,
  `test_a5_two_takes_on_one_item_apply_once_every_round` (50 rounds each, barrier) and the unit
  races `test_a_redeem_and_a_take_race_has_one_winner_every_round`,
  `test_two_takes_race_has_one_winner_every_round`; A6
  `test_a6_the_item_is_removed_before_the_apply_so_a_fault_leaves_nothing_changed`; A7
  `test_a7_a_no_writes_the_tombstone_and_changes_nothing`,
  `test_a7_a_telegram_tap_leaves_a_telegram_tombstone` and unit
  `test_tombstones_name_the_decider_and_answer_then_expire_with_the_item_plus_one_ttl`,
  `test_tombstones_are_capped_at_a_thousand_oldest_dropped_first`; A8
  `test_a8_a_tainted_loopback_app_turn_holds_its_edits_and_its_calendar_write` (includes the scan for
  a book ID in every table and every log record); A9 `test_a9_a_lan_turn_and_a_terminal_api_turn_hold_nothing`
  (both parametrised), `test_a9_a_telegram_turn_still_shows_its_edit_as_a_notice`; A10
  `test_a10_a_site_code_from_an_app_turn_goes_nowhere` (an injected code source, scanned for in the
  reply, every table and the log); A11 the five `test_a11_...` tests (refused send, `PaError` after
  the hold, a proposal that is not ready, an unexpected fault that still raises, and the asked item
  that stays); A12 `test_a12_a_disconnect_request_outlives_a_channel_reopen_under_john_run`; A13
  `test_a13_the_standalone_runner_builds_its_own_service_and_works_within_one_channel` and
  `test_a13_without_a_process_service_a_reopen_forgets_the_request_as_before`
  (`LocalOwnerChannel` already builds its own `ToolsService` when none is passed, unchanged and
  covered by `test_tools_area.py`); A14 unit
  `test_the_cap_is_per_interface_so_the_app_cannot_evict_a_telegram_item` and
  `test_a14_the_edit_cap_is_per_interface`; A15
  `test_a15_five_wrong_typed_codes_in_telegram_void_app_held_site_items_too` and unit
  `test_five_wrong_typed_codes_void_app_held_items_too`; A16
  `test_a16_a_tapped_held_forget_writes_the_record_line_the_clean_forget_writes` and
  `test_a16_a_note_with_no_offered_source_gets_no_record_line`; A17 the regression list below.
  Also: the sites, disconnect and sweep seams (`test_a_site_proposal_is_taken_from_another_interface...`,
  `test_a_site_no_from_the_app...`, `test_a_newer_site_proposal_from_another_interface_keeps_the_item_id`,
  `test_a_site_removal_is_an_item_of_its_own...`, `test_a_disconnect_request_is_listed_and_decided_from_the_app`,
  `test_a_disconnect_no_from_the_app_changes_nothing`,
  `test_a_held_edit_whose_message_was_erased_or_whose_target_moved_is_swept`).
- Mutation check: with `present_edit`'s discard disabled, four of the five A11 tests fail.
- Commands run (real tails; one group at a time):
  - new and changed tests: `uv run pytest tests/unit/test_web_confirm.py tests/integration/test_held_changes.py -q`
    `64 passed in 28.60s`.
  - the brief's regression list (20 files, `-p no:cacheprovider`): `575 passed in 454.10s`.
  - `uv run pytest tests/integration -q -k "confirm or tap or held or sites or skill or workflow or tools or edit or disconnect or interface or turn_limits"`:
    `1327 passed, 5421 deselected in 929.45s`.
  - `uv run pytest tests/unit tests/policy -q`: `7448 passed, 140 skipped, 6 warnings in 298.70s`.
  - `uv run ruff check .`: `All checks passed!`; `uv run ruff format --check .`:
    `1171 files already formatted`; `uv run pyright`: `0 errors, 0 warnings, 0 informations`;
    `tests/unit/test_traceability.py`: `3 passed`. `pyright --pythonplatform Windows` was not run.
- Deliberate test and behaviour changes: none of the regression files changed. The Telegram change
  is A3's replacement rule (a second held edit of one kind and target replaces the first, whose
  buttons then answer No); no existing test pinned the old behaviour.
- Failure cases covered: a code reused or replaced (A3, unit), another owner (A2), a stale digest
  (A3, unit), a target moved (A4), two deciders at once (A5), a fault between removal and apply (A6),
  a lan and a terminal turn (A9), a Telegram notice that failed (A11), the Telegram lockout reaching
  app items (A15), erasure of the held text (the sweep test), no code or ID in tables or logs (A8, A10).
- Limitations, assumptions, open questions:
  1. **The per-kind sweep table is only partly here.** H1b-A adds the primitives (`HeldItem`,
     `purge`, `held`) and the edit row (`edit_is_stale`, `ChatEdits.sweep`: message erased, target
     gone, task, step or note revision moved). The `site`, `skill_undo` and `workflow_on` rows ("the
     turn no longer exists") and the `source_disconnect` row ("the connection is gone") need the
     desk (H1b-C, `held_changes.py`). A book item can carry a `turn_id`, but only edits fill it: the
     `site_add` tool builds `SitesCaller(deps.ctx, env.control_chat_id)` in `chat_tools.py`
     (model-facing file, forbidden), so a site item from a chat turn has no `turn_id` and, by the
     table's last row, is kept until it expires. C1's "right `turn_id`" for a site item needs either
     that `chat_tools.py` hunk or the desk reading it another way. Decision needed.
  2. `take` raises `PERMISSION_DENIED` for an unknown or another owner's ID, `STALE_REVISION` for
     another digest (the item stays), `APPROVAL_EXPIRED` for an expired one. The desk distinguishes
     "decided" from "unknown" with `decided()` first. This choice was mine; C can map it.
  3. The No answer is carried by an `answer` argument (`yes` or `no`) on `take` and `redeem`;
     the Telegram `decline` paths of edits, workflow offers and disconnects pass `no`.
  4. `SitesService.take_item(caller, item_id, digest, decider=..., approve=...)` takes a
     `SitesCaller` (its ctx and binding) because `_apply` needs it; the desk builds one for the app
     with `APP_CHAT_ID`. `ToolsService.take` and `ChatEdits.answer` do the take-then-apply the same
     way; skill undo and workflow offers expose `take` only (the desk applies through
     `SkillRegistry.remove_chat_skill` and `SkillListing.switch_on_offered`).
  5. A held edit replaced by a newer proposal of the same kind and target also replaces the
     binding and `asked_in` with the newer one's, so an app proposal can replace a Telegram one
     (its Telegram buttons then answer No).
  6. `present_edit` discards the item even when a replaced older proposal shared its ID, so a
     failed second notice also removes the older held change (the owner asks again).
  7. `_hold_without_a_channel` logs `interface_dropped` only for something dropped
     unexpectedly; a loopback app turn's confirmations and a site proposal's private text are
     dropped silently, as the brief says.
  8. The held-change tests drive `ChatEdits.answer`, `SitesService.take_item` and
     `ToolsService.take` directly; the app routes and the desk are H1b-C's.

#### H1b-A review fixes (slice and security review: approve with patches)

1. A held or tapped note forget now refuses with `SOURCE_UNAVAILABLE` ("run john doctor") when
   `notes.records_forgets` is false, before any forget:
   `test_a_held_note_forget_without_the_deletion_record_is_refused_on_the_tap_and_the_answer`.
2. `discard(owner, item_id, digest)` removes only the proposal with that digest; `present_edit`
   passes its own: `test_a_failed_first_notice_leaves_a_newer_proposal_that_reused_the_id`, unit
   `test_a_discard_removes_only_the_proposal_with_that_digest`.
3. A `shown` flag: `held` and `take` ignore an unshown item; `present_edit` holds with
   `shown=False` and `mark_shown` (by digest) once `ASKED`; `hold` and the app hold are shown at
   hold: `test_a_telegram_item_is_not_listed_while_its_notice_is_in_flight_and_a_failed_one_never_is`,
   unit `test_an_unshown_item_is_neither_listed_nor_taken_until_it_is_marked_shown`.
4. `Issued.code` and every `payload` (`_Entry`, `HeldItem`, `Redeemed`) are `repr=False`: unit
   `test_no_repr_shows_a_code_or_the_held_payload` and the extended repr test.
5. `test_the_runtime_gives_every_reopened_channel_the_one_process_tools_service` calls the real
   `_runtime_parts` `owner_channel` factory twice and compares the loops' `ToolsService`.
6. Traceability: `runtime.py`, `app.py` and `telegram.py` added; the stale clause trimmed.
   `MAX_PENDING_PER_CHAT` stays (the existing unit tests import it). `_offered_sources` stays
   duplicated in `edit_confirm.py` and `chat_tools.py`: sharing it needs a `chat_tools.py` edit.
7. Accepted limit (F3): a newer proposal from another interface replaces the item for the same kind
   and target (D11). The old Telegram buttons simply fail; the old code never applies the change.

### H1b-C implementer report (slice/h1b-c-confirmations)

- Slice / branch / base: H1b-C, `slice/h1b-c-confirmations`, base `a4b3edb`.
- Files changed: new `src/pa/channel/held_changes.py` (the desk), `src/pa/appserver/codes.py`
  (code store, answered records), `src/pa/appserver/confirm.py` (three routes); edited
  `appserver/api.py` (`id_ok`, `confirm` argument, `features`, sign-out purge), `appserver/auth.py`
  (`_ERRORS` rows), `appserver/server.py` (passes `confirm` to `api_routes`), `memory/owner_profile.py`
  and `ops/memory_view.py` (`held`), `channel/inbound.py`, `channel/telegram.py`, `cli/local_channel.py`
  (the `held` argument), `app.py` (one desk, `held=desk.count`), `ops/runtime.py` (`RuntimeParts.confirmations`,
  `confirm_deps`, heartbeat sweep through `self._parts.blocking`), `web/commands.py` (`SitesCaller.turn_id`,
  passed to the book) and `agents/chat_tools.py` (the one hunk: `turn_id=deps.state.turn_id`).
  Tests: `tests/unit/test_app_codes.py`, `tests/integration/test_confirmation_routes.py` (new);
  `tests/policy/test_appserver_boundaries.py` and `test_owner_authority.py` (E4),
  `tests/policy/test_skill_boundaries.py`, `tests/unit/test_appserver_body_guard.py` (pinned lists).
- Deviations and questions:
  1. Outside the listed paths, each unavoidable: `appserver/server.py` (`create_app` had no way to
     take the desk), `web/commands.py` (`SitesCaller` had no `turn_id`, so the granted `chat_tools.py`
     hunk had nothing to pass it to), `tests/policy/test_skill_boundaries.py` (the desk imports
     `SkillListing`; the pinned importer set gained `channel/held_changes.py`) and
     `tests/unit/test_appserver_body_guard.py` (pins `_ERRORS` exactly).
  2. `log_activity("confirm", "edit:app:done")` is rewritten by the logger to `code=other` (a code is
     `[a-z_]{1,24}`). The line is `area=confirm code=done ref=kind_edit src=app`; outcomes are `done`,
     `declined`, `stale` and `failed` (an apply failure that is not stale).
  3. A calendar item is a `tap` kind, yet `answer_confirmation_here` needs an `InterfaceCodeProof` for a
     Yes. `AppCodes.tap_proof` builds one without a code (still the only maker of the proof). The S0
     docstring says "spent app code"; C13's wording about a calendar Yes "spending the code" is tested
     on a `site` item instead, and calendar refusals by a stubbed service.
  4. `sweep` at `answer` leaves the item being decided to its own apply (`keep=`), or C17's 409
     `stale_revision` would be a 404 (the sweep drops a moved task first). `items` and the heartbeat sweep all.
  5. New `_ERRORS` rows beyond the brief's list: `no_confirmations` (unwired routes, 503),
     `code_expired`, `not_applied` (409, category `ambiguous`: a failure after the removal),
     `recovery_hold` (409; H1b-D should reuse it, a merge point) and `lan_approve` ("Approve on the computer.", for D).
  6. Route path parameter is `{id}`; an item replaced by a newer proposal of the same change keeps its ID.
  7. Item targets of `count`: CHAT = held edits + site, skill and workflow items with a turn; NOTE and
     NOTE_SOURCES = held edits of that note; CONNECTION = disconnects of it; CHAT_OF_SOURCE = 0.
  8. A book item that expired and is not yet swept answers `410`; an expired-and-swept one `404`.
  9. Not covered here: the Telegram halves of C20 (forwarded and quoted confirms, covered by the router
     tests) and C19's tainted-turn run (A8). C25 is the unit test of `AnsweredRecords`.
- Item to test (all in `tests/integration/test_confirmation_routes.py` unless named):
  1 lan: `test_c16_...`; 2 client digest: `test_item_2_...`, `test_c17_an_old_digest_...`; 3 code vs tap:
  `test_c4_...` (four tests); 4 non-PaError: `test_item_4_...` (three errors); 5 tombstone: `test_item_5_...`;
  6 take mapping and `decided()` first: `test_item_6_...` (two); 7 sweep of every kind through `blocking`:
  `test_c22_...` (four, the heartbeat one proves the thread) and `test_item_7_the_site_add_tool_...`;
  8 `AccountLabel` and origins: `test_item_8_...` (two), `test_c1_the_preview_...`; 9 shown flag:
  `test_item_9_...`. C1 `test_c1_every_kind_...`; C2; C3 (two); C4 and C5; C6 (two); C7 (two); C8 (two);
  C9; C10; C11 (three); C12; C13 (four); C14 (three, 50 rounds); C15 (two); C17 (two); C18; C19; C20 (app half);
  C21 (three); C22; C23 (two); C24; C26; C27; C28; the code store in `tests/unit/test_app_codes.py` (29).
- Commands (real tails, one group at a time):
  - new and changed tests: `192 passed in 52.70s` (codes, routes, the two policy files, body guard).
  - `uv run pytest tests/integration -q -k "confirm or held or appserver or sites or edit or memory_view or chat_routes or forget"`:
    `1069 passed, 1 skipped, 5761 deselected in 622.32s` (the skip is a symlink test).
  - `uv run pytest tests/unit tests/policy -q`: `1 failed, 7498 passed, 140 skipped` (the failure was the
    skill-switch importer pin, fixed as in deviation 1); then `uv run pytest tests/policy` `428 passed`.
  - `test_chat_forget_sources`, `test_run_supervisor`, `test_ask_john`, `unit/test_chat_budgets` (the
    tool-schema SHA tests included): `129 passed in 123.69s`.
  - `ruff check .` All checks passed; `ruff format --check .` 1176 files already formatted; `pyright` and
    `pyright --pythonplatform Windows` 0 errors. Traceability test passes.
- Limitations: the `wait_s` of an identical request is a real-time wait (injectable); a restart forgets
  codes and book items as the brief accepts.

#### H1b-C fix round (both reviews: approve with patches)

Merged `integration/teacher-improvements` (17a873e: `ProofVia`, S0 frozen; also APP-6) first. Each
patch's test fails without it (checked by reverting the change).

| Finding | Change | Test (`test_confirmation_routes.py` unless noted) |
|---|---|---|
| P1 proof `via` | `spend` builds `ProofVia.CODE`, `tap_proof` `ProofVia.TAP` (docstring: an authenticated loopback tap on a tap kind); the desk's code-kind check needs `via is CODE`, so a matching tap proof gives `NEEDS_CODE`; the calendar Yes keeps accepting either; policy pins `tap_proof` to `confirm.py` and `ProofVia.TAP` to `AppCodes.tap_proof` | `test_fix_p1_a_matching_tap_proof_never_decides_a_code_kind` (site, workflow, disconnect), `test_fix_p1_a_tap_proof_still_decides_a_calendar_yes...`; `test_app_codes.py::test_a_spent_codes_proof_is_via_code...`; policy `test_the_proof_has_one_maker_and_each_decision_method_one_caller` |
| 3-layer 1 `_after_failure` | a check that fails after this call removed the item (known by a `taken` flag for edits, skill undos, workflows) is `not_applied` plus one `failed` line, never `already_decided`; before removal it stays `unknown`. Sites and disconnects take and apply in one call, so a tombstone stands in there | `test_fix_2_a_check_after_the_removal_that_fails_is_not_applied...`, `test_fix_2_the_same_for_a_skill_undo` |
| 3-layer 2 mint, finalise, release | `mint` of a reserved (session, subject) refuses with `RESERVED` (the code route answers the existing 409 `already_decided`); `Spent` keeps its entry and `finalise` and `release` act on it by identity only | `test_app_codes.py::test_a_mint_while_the_code_is_reserved...`, `::test_a_late_finalise_or_release_never_touches...`, `test_fix_3_a_reserved_code_refuses_a_new_one_through_the_route...` |
| 3-layer 3 BaseException | the desk call is in a try/finally that releases the reservation unless a definitive result finalised it | `test_fix_4_a_base_exception_inside_the_desk_call_frees_the_reservation` |
| P3 honest answer | the post-decision lookup and announce swallow `sqlite3.Error`; the real outcome is answered and the code finalised | `test_fix_p3_a_store_error_after_the_decision_still_answers_the_real_outcome` (edit, calendar, site) |
| P4 `keep` | the exemption is for edit items only; a site, skill undo, workflow or disconnect whose turn or connection is gone answers 404 and spends the code | `test_fix_p4_a_site_whose_turn_was_erased...`, `test_fix_p4_a_disconnect_whose_connection_is_gone...`; the moved-task 409 (`test_c17_a_task_moved...`) still passes |
| P5 text | `not_applied`: "That change could not be confirmed as made. Check it before you try again." (category `ambiguous`) | `test_fix_p5_the_not_applied_text_does_not_claim_nothing_changed` |
| Docs | APP-api-v1: the calendar yes carries a tap proof, not a spent code | n/a |

Named follow-ups, not fixed: (1) the sign-out confirm-rate forget runs through `chat.rates`, which
exists only when chat is wired (`chat=None` leaves the confirm rates); (2) the `lan_approve` row is
unused until H1b-D; (3) the forget path does not call `desk.sweep` at erase time (H1c).
Deviation: `ProofVia` joins the `codes.py` symbol exception in the import-ban policy test.

## Review

- Verdict: approve · changes required · blocked
- Findings (severity, file:line, failure scenario, fix):
- Verified vs assumed:

## Integration (orchestrator)

- Merged as commit:
- Checks on the integrated commit:
- Ledger updated (`docs/delivery/status.md`):
