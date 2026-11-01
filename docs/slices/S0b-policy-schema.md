# S0b: policy revision 3, owner-chat calendar writes, owner notes, chat skills, and the evaluation freeze (AD-30 §5, §8)

Read `docs/decisions/AD-30-john-ai-chat-agent.md`, AGENTS.md (amended for AD-30 on 1 Nov) and `docs/agents/lessons.md` first. Read the existing code before changing it:
- `src/pa/actions/` (policy, proposals, approvals, outbox, receipts, adapters, `calendar_events`);
- `src/pa/connectors/calendar_write.py`;
- `src/pa/skills/registry.py` and `src/pa/skills/chat.py`;
- `src/pa/db/migrations/` 025–027;
- `src/pa/evaluation/freeze.py`.

**Integration-owner grant for this slice:**
- core types;
- the DB schema and **migration 029** (028 is taken by the D5.7 part 2 branch, which merges first, so build 029 on the assumption that 028 exists, and expect a rebase-free hand merge);
- action policy, raised to **revision 3**.

No `uv.lock` change.

## Build

### 1. Proposal origin

- Add an `origin` field to `ActionProposal` and the `actions` table. Its values:
  - `owner_chat`: the authenticated owner's own chat turn;
  - `worker`;
  - `triage`;
  - `specialist`;
  - `schedule_repair`;
  - `notification`.
- The value is set by the code path that builds the proposal, never by a model argument.
- Existing rows migrate to their current path's origin. If that is unknown, use `worker`.
- The canonical payload hash does not include `origin`: it is metadata on the action row. The approval mode, however, is derived from `origin`, `capability` and `taint`. Say how you keep that tamper-proof (it is stored at proposal time in the same transaction and never updated).

### 2. Approval modes (policy revision 3)

- For `calendar_create_event`, `calendar_move_event` and the new `calendar_delete_event`:
  - **`origin=owner_chat` and `tainted=false`:** the approval is `direct`. Dispatch is claimed without any owner approval step, and the rest is unchanged: atomic claim, adapter, receipt verifier, and `unknown` never retried.
  - **`origin=owner_chat` and (`tainted=true` or the delete target has other attendees):** the approval is `confirm_token`, a one-use, code-issued token.
    - It is bound to the action ID and payload hash and is stored hashed.
    - It expires after 10 minutes and is consumed once.
    - The transport shows it as a button. The `callback_data` carries an opaque token ID, never the payload hash.
    - Provide `issue_confirmation(action_id) -> token_id` and `consume_confirmation(token_id, owner, channel) -> Approved | typed failure` in `actions/approvals.py`. The transport wiring is D4.17.
  - **Any other origin:** the exact one-use approval, as today. The evaluated pipeline is unchanged.
- `tainted` is a proposal field the caller sets when third-party text entered the turn. Code sets it; the model never does.
- Limits for `owner_chat` calendar writes: at most 3 per turn (per `turn_id`) and 20 per owner per rolling 24 h. When exceeded, refuse with typed `rate_limited` and dispatch nothing.
- Revision 2 to 3: consent is never carried across a policy change, so pending revision-2 actions expire on upgrade (plan 24.8). This is the existing behaviour; test it.

### 3. `calendar_delete_event` capability

- Policy spec: `PROVIDER_WRITE`. Its approval mode follows §2. `retry_known_not_sent = False`. Arguments: exactly `calendar_id` and `event_key`, plus the `etag` precondition.
- **Adapter.**
  - `calendar_write.py`: `DELETE /calendars/{id}/events/{event}?sendUpdates=none` with `If-Match: <etag>`.
    - 412 is `known_not_sent` with the stale marker.
    - 404 or 410 before dispatch is `known_not_sent` ("already gone").
    - A transport loss after send is `unknown`.
  - `FakeCalendar` supports delete.
- **Verifier** `calendar.readback_deleted`: read by ID and pass when the event is 404, 410 or `status=cancelled`.
- The preview and the receipt line are code-rendered, language-neutral: `Deleted: <title> · 2026-11-07 15:00 (Europe/Brussels)`.
- The payload is built and checked in `actions/calendar_events.py`, as for create and move.
- No new OAuth scope is needed: `calendar.events.owned` covers delete. Confirm this from the Google docs with context7 or the API reference and cite it.

### 4. Owner notes store (model-written memory, AD-30 §5.1)

- **Migration 029 tables:**
  - `owner_notes`: `id`, `owner`, `kind` (`note`/`profile`), `key` (optional canonical key), `text`, `created_at`, `updated_at`, `source` (`owner_stated` / `model_from_message`), `turn_id`;
  - `owner_note_history`: before, after, op, at, turn;
  - `owner_note_derivations`: note ID mapped to source refs (`derived_from`).
- Erasure: when a referenced source is erased or retracted, the derived notes are erased by trigger, with the same pattern as the existing derived-data erasure. Test it.
- **Service** `src/pa/memory/notes.py` with `save`, `update`, `forget`, `list`:
  - one statement per entry;
  - per-entry and total caps: notes total 2,200 characters and profile total 1,375 characters, from Hermes (MIT, attribution row);
  - when full, evict the least recently used `model_from_message` entries first, never `owner_stated`, and return what was evicted so the reply line can say so;
  - every call writes history.
- **Rendering for the context pack:** `render_notes(owner, budget_tokens)`. Profile first, then notes; whole entries only; with a coverage line.
- No model or agent code here. D4.17 wraps it as tools.

### 5. Chat skill scope

- Add a `scope` to skill pointers and catalog: `procedure` (existing, the study) and `chat` (new).
- Chat skills:
  - are text-only `SKILL.md`, at most about 800 tokens;
  - declare no capability, and validation refuses any capability or tool grant;
  - can be created or updated through a registry API with history;
  - are excluded from intake selection, `selection.py` and catalog hashes.
- Existing shipped skills keep their scope (the `chat-tools` family stays as it is, unless a test shows it must move; say which).
- Update `tests/policy/test_skill_boundaries.py` to the AD-30 rule:
  - the model may write chat skills through the registry API only;
  - an owner-consent value is still issued only by `ChatSkills` / the registry for effect skills.

### 6. Evaluation freeze and boundary (AD-30 §8)

- `evaluation/freeze.py` gains a system-under-test freeze record:
  - the prompt-text hashes of the evaluation roles (triage, specialist, orchestrator, labeller, skill author);
  - the tool-schema hashes;
  - the retrieval configuration;
  - the model name and digest field (filled on the laptop);
  - the policy revision.
- A check refuses a run whose live hashes differ from the frozen record.
- Policy test: `pa.evaluation` imports no chat module (`pa.channel.chat_tools`, `pa.agents.ask*`, the future `pa.agents.chat*`, `pa.memory.notes`, and chat skill APIs).

## Acceptance (each test fails without the change; offline, fakes only)

**Origin and approval:**
- `origin` is set by the path and survives a restart.
- An `owner_chat`, untainted create dispatches with no approval, verifies, and is idempotent across a crash and replay (the same `event_key`, a 409 means exists).
- A tainted one stays pending until `consume_confirmation`. A wrong owner, a wrong channel, an expired token or a reused token fails, and nothing is dispatched.
- A worker-origin proposal still needs the exact approval line.
- The fourth write in a turn and the 21st in 24 h are refused with `rate_limited`.

**Calendar delete:**
- confirmed;
- 412 gives stale and `known_not_sent`;
- 404 before dispatch gives "already gone";
- a transport loss gives `unknown` and is never retried;
- an event with guests gets `confirm_token`.

**Policy revision:** a pending revision-2 action expires under revision 3.

**Owner notes:**
- caps;
- eviction order;
- history rows;
- erasure through derivations;
- `render_notes` gives whole entries and a coverage line.

**Chat skills:**
- a capability grant is refused;
- chat skills are absent from intake selection and the catalog hash;
- the history row is written.

**Evaluation:**
- the freeze record round-trips;
- a changed prompt hash refuses the run;
- the import-boundary policy test.

**Migration 029:** applies forward on a populated database; the existing migration tests stay green.

## Paths

- **Allowed:**
  - `src/pa/core/` (the proposal fields only);
  - `src/pa/actions/*`;
  - `src/pa/connectors/calendar_write.py`;
  - `src/pa/db/migrations/029_*.sql` and the repositories;
  - `src/pa/memory/notes.py` (new);
  - `src/pa/skills/registry.py`, `validation.py`, `selection.py`, `chat.py` (scope only);
  - `src/pa/evaluation/freeze.py` and a new boundary test;
  - tests, `THIRD_PARTY_NOTICES.md` (the Hermes caps attribution row), `docs/upstream-reuse.md`, `docs/operations.md` (a short section), `docs/delivery/traceability.toml`.
- **Forbidden:**
  - any agent or prompt code;
  - Telegram or CLI wiring (that is D4.17);
  - `uv.lock`;
  - changing the evaluation conditions' behaviour.

## Rules

- AGENTS.md applies.
- Commits are `S0b: …`, with no AI attribution and never `--no-verify`. Push without force.
- Write per-step logs to `s0b-<step>.log` in the scratchpad. Run integration last, with the maximum timeout.
- Report the commits, the test for each acceptance item, all 8 gate exit lines, and any decision you had to take.
