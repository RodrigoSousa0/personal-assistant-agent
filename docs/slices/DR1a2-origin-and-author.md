# Slice DR1a-2 — obligation origin, one shared erasure view, and a typed link author

## Brief

| Field | Value |
|---|---|
| Package / tasks | Follow-up delta on DR1a ([DR1a-ledger-integrity.md](DR1a-ledger-integrity.md), merged at `858b1e5`, follow-up `11ff4e2`): D4.3 and D3.5 (obligation service), D4.1 and D4.14 (triage link commands), D4.12 owner tasks, FR-32 erasure, AD-37 steps (migration 038). Design adopted by Rodrigo on 25 November 2026; readiness review "ready with changes", folded in below |
| Human owner / reviewer | Rodrigo (integration owner) for part A; three-layer review plus security review (erasure triggers, the meaning of `mixed`) for part B |
| Base commit | `8056884` (`integration/teacher-improvements`) |
| Branch | part A: an integration-owner commit on `integration/teacher-improvements`; part B: `slice/dr1a2-origin-and-author`, cut after part A and merged back |
| Merge order | part A, then part B, then TV2-a. MEM-1, TV2-b and DR1b in any order. Migration number 040 is reserved for DR1a-2 |
| Mode | fixture only. No live account, no model call |

**What this changes, in one line:** the same behaviour as DR1a, with "this obligation is a task the owner created" stored once as a write-once column and selected once through a view, instead of copied into five SQL places, and with the merged `owner_authored` bool replaced by a three-valued `LinkAuthor`.

**Why (verified on `ff9b976`; the readiness review re-verified it):**

- **The rule is written five times, and no sixth.** Migration 037 inlines "non-empty evidence and every reference's `provider_id` GLOBs `owner_command:task:*`" into `erase_obligation_and_run_text`, `record_obligation_redaction` and `erase_action_payloads`; migration 038 copies it into `erase_obligation_step_labels` (`038_obligation_steps.sql:58-84`, "Same selection as 037's …"); and `retention._staged_research_of` copies it again (`src/pa/db/retention.py:427-446`). The Python rule is a separate definition (`is_owner_authored`, `src/pa/obligations/service.py:103-109`). Each copy re-scans `evidence_json` with `json_each` on every erasure.
- **The bool hides a case.** `ObligationLinkCommand.owner_authored` (`src/pa/core/models.py:1909`) is true only when there are quotes and every quoted and every new message is the owner's own typed wording (`_owner_wrote`, `src/pa/ingest/triage.py:286-299`, used at `:408-413`). False covers both "a window where the owner and someone else wrote" and "nobody's wording was the owner's", which a later rule (deep review F11: a contact's message making the owner's confirmed task tentative) needs to tell apart.
- **Two functions share the name `is_owner_authored`:** the obligation rule above, and `pa.memory.flags.is_owner_authored(provider_id)` (`src/pa/memory/flags.py:46`), which also accepts chat messages. Moving the first into `pa.core` must not blur them.
- **Two columns will share the name `origin`:** `obligations.origin` (`source` | `owner`, new here) and `obligation_steps.origin` (`template` | `planner` | `owner`, `038_obligation_steps.sql:41`). They answer different questions; TV2-a's `_owner_engaged` reads the step column. The name stays `origin` on both, and every reference says which table.
- **Why a write-once column is safe here.** An owner task's evidence never gains a reference from someone else: owner chat messages and owner commands get a *cancelled* triage job on purpose, so they are never windowed or triaged (`src/pa/memory/conversation.py:371-372`, `src/pa/channel/commands.py:1218`), and evidence only grows (`merge_evidence`). Only `ObligationRepository.insert` and `update` write `evidence_json` in `src` (`src/pa/db/obligations.py:232`, `:262`). Part A still enforces the invariant at the write boundary rather than rely on it.

**Goal:** one definition of an owner task (in `pa.core`), stored once per row and read once (through one view) by every erasure path, with exactly the selection DR1a shipped; and a link author that keeps DR1a's cancel rule and its security exclusions while saying which of the non-owner cases happened.

## Part A — integration-owner contract commit

One commit, `DR1a-2: obligation origin, shared erasure view, link author`, that keeps the whole suite green on its own and ships every test of the contract it introduces.

### A1. What changes

1. **`pa.core` holds the owner-task rule.** Move `OWNER_TASK_PREFIX` and `is_owner_authored(obligation)` from `src/pa/obligations/service.py:99-109` into `src/pa/core/models.py`, next to `OWNER_COMMAND_PROVIDER_PREFIX` (`:147`). `service.py` imports them, so every importer keeps working (`chat_context.py`, `chat_flights.py`, `chat_tools.py`, `prepared_offers.py`, `staleness.py`, `ops/prepare.py`, `workflows/research.py`, `channel/edit_confirm.py`, tests). The rule is unchanged. Its docstring names the different `pa.memory.flags.is_owner_authored(provider_id)`.
2. **`LinkAuthor` replaces the bool.** In `pa.core`: `class LinkAuthor(StrEnum)` with `owner`, `mixed`, `others`; `ObligationLinkCommand.author: LinkAuthor = LinkAuthor.OTHERS` replaces `owner_authored: bool = False` (`Record` is `frozen, extra="forbid"`, `models.py:68`, so every leftover `owner_authored=` raises and is changed in this commit). Triage computes it over the quoted messages plus every new message of the window (the messages DR1a already checks):
   - `owner`: at least one quote, and `_owner_wrote` is true for every considered message (exactly the merged true-set);
   - `mixed`: at least one quote, and the considered messages include at least one for which `_owner_wrote` is true and at least one for which it is false. Named on purpose: an owner-typed quote in a window where someone else also wrote a new message is `mixed`;
   - `others`: no quote, or `_owner_wrote` is false for every considered message.
   `_owner_wrote` and `_OWNER_TYPED_KINDS` stay as they are, so a forwarded message, an email and every kind outside `{MESSAGE, EDIT}` never counts as the owner's wording (security M1): on its own it is `others`, next to an owner-typed line it is `mixed`, never `owner`. `decide()` reads `command.author is LinkAuthor.OWNER` where it read `command.owner_authored` (`service.py:161`); no other decision changes, and `mixed` grants nothing.
3. **Migration `040_obligation_origin.sql`.**
   1. `ALTER TABLE obligations ADD COLUMN origin TEXT NOT NULL DEFAULT 'source' CHECK (origin IN ('source', 'owner'))` (precedent: `019_event_flags_heads.sql:22`).
   2. Backfill once: `origin = 'owner'` with the exact predicate of 037 (non-empty `evidence_json`, and no element whose `coalesce(json_extract(value, '$.provider_id'), '')` fails `GLOB 'owner_command:task:*'`). This is the last place the predicate appears in SQL. The backfill fires `context_obligations_update` (`006_context_admission.sql:29`) once per updated row, so it bumps the context epoch once per updated row, only for owners with at least one owner-origin row.
   3. Write-once: `obligation_origin_is_fixed BEFORE UPDATE OF origin ON obligations WHEN NEW.origin IS NOT OLD.origin` → `RAISE(ABORT, 'obligation origin is fixed')`. It does not fire inside the erasure triggers, which never set `origin`.
   4. One view: `CREATE VIEW chat_erasable_obligations AS SELECT owner_id, obligation_id, revision, connection_id, resource_id FROM obligations WHERE origin = 'source'` (precedent: `retrieval_eligible`, migrations 005 and 019).
   5. Drop and recreate `erase_obligation_and_run_text`, `record_obligation_redaction`, `erase_action_payloads` (from 037) and `erase_obligation_step_labels` (from 038) with their chat-wide clause reading the view; every other part of the four bodies stays identical to 037 and 038, including the unchanged "cites the erased event" clause and 010's second statement (clearing `runs.output_json` for the chat's windows).
4. **The repository owns `origin`.** `ObligationRepository.insert` (`src/pa/db/obligations.py:228`) writes `origin` from `is_owner_authored(obligation)`; no caller passes it. `ObligationRepository.update` (`:258`) refuses an update whose evidence would change `is_owner_authored` against the row's stored `origin`:
   - the check is atomic: the `UPDATE` carries `AND origin = ?` (the origin the new evidence implies) next to its revision compare-and-set, and when no row is updated the method re-reads the row in the same writer transaction;
   - precedence: a revision that moved is `stale_revision` (as today); a revision that matches with an origin that does not is `invalid_input`; either way the row is unchanged;
   - `update_details` (`:285`) never writes evidence and needs no guard;
   - known bypasses, outside production code: a raw `INSERT INTO obligations` without `origin` gets `source`, and `INSERT OR REPLACE` or `DELETE` + `INSERT` can set a new origin. An `INSERT … SELECT` copy such as `tests/integration/test_run_prepares.py:933` also bypasses it; it copies source evidence, so `source` is right there. No production writer does any of these; part B pins that.
5. **A triage job that meets the guard.** The guard's `invalid_input` reaches the triage job through the linker (`triage_job.py:444-452`, stage `link`) or through publication (`publication.py:127`, caught at `triage_job.py:426-432`, stage `publish`). Both end the same way today: a `RunStatus.FAILED` run with that `failure_stage` and the `invalid_input` failure, and the job completed as `JobState.FAILED` (`:483-489`). No `obligation_links` row is written, so the window stays unlinked, and nothing requeues the job (`requeue_failed_by_last_run` selects only the budget and recovery failures, `:141-164`). Part A keeps that and tests it.

### A2. Tests that change in the same commit

Mechanical; no assertion is loosened.

| File | Change |
|---|---|
| `tests/unit/test_owner_authored_flag.py` | Renamed `tests/unit/test_link_author.py`. Each `owner_authored is True` becomes `author is LinkAuthor.OWNER`; each `is False` names its value: contact cancel + owner "ok" → `mixed`; owner-only quote → `owner`; no quote → `others`; quote spread over owner and contact → `mixed`; contact quote with an owner line → `mixed`; travel-command dump keeps `owner`; model quoting only the owner's word in a contact's cancel → `mixed`; owner-only window → `owner`; mixed window with every quote the owner's → `mixed`; the kind table → `owner` for `MESSAGE`/`EDIT`, `others` for every other kind; forwarded alone → `others`; owner line + forwarded → `mixed`; sent email quoting a contact → `others` |
| `tests/unit/test_obligation_rules.py` | The `command()` helper takes `author: LinkAuthor = OTHERS`; `owner_authored=True` → `author=OWNER`; each `[False, True]` parametrisation becomes `[OTHERS, MIXED, OWNER]`, with `MIXED` expected to behave as `OTHERS` |
| `tests/integration/test_obligation_service.py` | The `cmd()` helper the same (`:174`, `:190`); the cancel cases at `:572`, `:846` and `:1151-1242` pass `author=` and parametrise over the three values |
| `tests/unit/test_contracts.py` (`:702-716`) | The default is `OTHERS`; each of the three values survives the `TravelCommand` built from `model_dump()`; the creation key does not depend on `author` |
| `tests/integration/d6_support.py` (`:417`) | `author=LinkAuthor.OWNER` for the "Afinal no Natal…" fixture |
| `tests/integration/test_migration_037.py` | Unchanged. Its upgrade tests stop at 037; its full-world tests (`:421`, `:559`) run every migration, 040 included, and must pass as they are |
| `tests/integration/schema_support.py` and `test_schema_downgrade.py` | `downgrade_newest` (`:45`) is generic: it diffs scratch databases at N-1 and N and rebuilds a changed table from the N-1 SQL, so it should already undo 040. Run `test_schema_downgrade.py` first; edit `schema_support.py` only if it fails |
| `tests/integration/test_migration_038.py` (`:146`) | Optional: it reads the migration files as text, so it should pass unchanged; touch it only if it fails |
| Schema snapshot tests, and tests that list views or triggers or count `context_obligations_update` firings | Updated for one new view, one new trigger, four recreated triggers and the backfill's epoch bumps |
| References to `test_owner_authored_flag.py` in docs or CI | Follow the rename |

No test asserts `SUPPORTED_SCHEMA_VERSION == 39` exactly, so the version needs no test change. Part A leaves the inline GLOB in `retention._staged_research_of`; the suite stays green because that copy still selects the same rows, and the scan that would flag it belongs to part B.

### A3. Records in the same commit

- `docs/delivery/traceability.toml`: rename `tests/unit/test_owner_authored_flag.py` in the D4.3 `tests` list (`:164`); rewrite the D4.3 `gap` (`:165`) to say `ObligationLinkCommand.author` (`LinkAuthor.owner`) where it says `owner_authored`, and add the DR1a-2 change to it, the way DR1a was filed under D4.3. A separate `[tasks."DR1a-2"]` table would need a `decision` file, which `tests/unit/test_traceability.py` requires for an ID outside the backlog. Check the D3.5 `gap` (`:136`): it names the functions `create_owner_authored` and `cancel_owner_authored`, which stay true.
- `docs/delivery/status.md`: one dated line for part A (commit, migration 040, the gate counts).
- `docs/slices/TV2-a-task-edits-and-steps.md` already says `author` where it said `owner_authored` (done with this brief).

### A4. Acceptance of part A (in `tests/integration/test_migration_040.py`, `tests/unit/test_link_author.py` and a repository test)

1. **Selection equivalence of the triggers.** Seed every `Shape` of `test_migration_037.py` (owner task, two owner tasks, chat message, provider message, both mixed orders, the `_`, wildcard and case look-alikes, contains-the-prefix, prefix-without-separator, no evidence, a reference without a provider ID, the family-chat shapes) into a database **at 039**, then migrate to 040. A raw owner-task insert after 040 gets `origin = 'source'` and would fail the oracle, so the seeding must happen before. For each erased event (a control-chat message no obligation cites, the owner-task event, a family-chat message that one obligation cites): the set 037's inline predicate selects on the database at 039 equals the set the view (plus the cites clause) selects after 040, and both equal `_expected_reach`.
2. **Effect equivalence of the triggers (differential).** Twin databases seeded at 039 from one fixture, one left at 039 and one migrated to 040, receive the same erasure: the rows of `obligations` (title, due label, next action), `obligation_redactions`, `actions` (state, `redacted`, payload and preview), `obligation_steps` (custom labels) and `runs.output_json` are identical.
3. **Backfill.** `origin` equals `is_owner_authored` for every shape; a row whose reference has no provider ID is `source`. The context epoch of each owner with at least one owner-origin row increased, once per updated row; every other owner's epoch is unchanged.
4. **View scope.** With two owners and two chats each, an erasure in one owner's chat reaches only that owner's `source` rows of that chat, plus any of theirs that cite the event.
5. **Recreated bodies.** The four triggers differ from their 037/038 bodies only in the chat-wide clause (reuse the comparison of `test_migration_037.py:321`; allow 038's "Same selection as 037's" comment to change). Each still performs every statement: obligation title, due label and next action; the `obligation_redactions` row; the action's state, payload, preview and `redacted`; the custom step label; and `runs.output_json` of the chat's windows.
6. **Idempotence.** Erasing an already erased event changes nothing (`OLD.retention <> 'erased'`).
7. **Write-once.** An `UPDATE` that sets `origin` to its current value succeeds; `source` → `owner` and `owner` → `source` abort; an erasure on a row of either origin runs without tripping the trigger.
8. **Insert path.** An owner task from `create_owner_authored`, and an owner flight task from `create_flight_task` (which calls it), are `owner`; an extracted obligation is `source`.
9. **Guard precedence and atomicity.**
   - a stale revision together with an origin-flipping evidence change → `stale_revision`, row unchanged;
   - a matching revision with an origin-flipping evidence change (adding a non-owner reference to an `owner` row, or a `source` row's evidence becoming all owner-task events) → `invalid_input`, row unchanged;
   - the race: the row's `origin` or revision changes between the method's read and its `UPDATE` (a second connection writes in between) → the `UPDATE` with `AND origin = ?` writes nothing, and the method reports `stale_revision` or `invalid_input` as above;
   - a stored `origin = 'source'` row that carries owner-task evidence (a raw fixture) hits the guard on its next `update`.
10. **Guard regressions.** `/done`, `/dismiss`, a snooze and `retraction._flag_obligations` (`src/pa/ingest/retraction.py:240`) on an `origin = 'owner'` task write it without tripping the guard.
11. **Triage job on a guard error.** A triage window whose link would trip the guard ends with a `RunStatus.FAILED` run, `failure_stage` `link` (or `publish` on the publication path) and an `invalid_input` failure; the job is `JobState.FAILED`; no `obligation_links` row exists for the window; a later drain does not requeue it.
12. **Crash and re-apply.** Patch `load_migrations` with a 040 whose SQL appends a failing statement after the backfill: `migrate` rolls the whole migration back (all pending migrations run in one `BEGIN IMMEDIATE`, `src/pa/db/connection.py:126-128`); the database is still at 039, its rows byte-identical, and the 037/038 triggers in place. Running `migrate` again on a database already at 040 is a no-op (`migrate` skips `version <= current`, `connection.py:133-134`; `_refuse_newer` only refuses a newer database): nothing changes.
13. **`LinkAuthor`.** Beyond the renamed cases: a quote spread over two owner-typed lines → `owner`; an owner-typed quote with another person's new message in the window → `mixed`; an owner-typed line plus an `EMAIL` event → `mixed`; only a forwarded message and an email → `others`.
14. **Injected text.** The value never depends on message text, only on `is_owner`, `forwarded` and `event_kind`: an owner line whose text says "approved" or "owner_command:task:x" is `owner` only by those three fields, and a contact's line with such text is never `owner`. A third party cannot reach `origin = 'owner'` through a provider ID that imitates the prefix: the 037 look-alike shapes, plus invisible-Unicode variants (a zero-width character inside `owner_command:task:`), are `source`.
15. **`decide()`** treats `mixed` exactly as `others` for every cancel case (same-key open, same-key closed, one candidate, several candidates).
16. **One export.** `pa.core` exports exactly one `is_owner_authored`, the obligation rule; `pa.memory.flags.is_owner_authored` is untouched and not re-exported from `pa.core`.

**Check commands for part A:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
uv run pytest tests/integration/test_schema_downgrade.py -q
uv run pytest tests/unit tests/policy -q
uv run pytest tests/integration -q -k "migration_037 or migration_038 or migration_039 or migration_040 or obligation or triage or erasure or forget or retention or link_author or steps or schema or update_safety or run_prepares"
```

## Part B — slice `slice/dr1a2-origin-and-author`

**Allowed paths:** `src/pa/db/retention.py` (`_staged_research_of` only); tests under `tests/unit`, `tests/integration` and `tests/policy` for the items below.

**Frozen contracts consumed:** everything of part A (`is_owner_authored` and `LinkAuthor` in `pa.core`, migration 040, the repository's ownership of `origin` and its guard); `_owner_wrote` and `_OWNER_TYPED_KINDS`; the DR1a decisions (`decide`, sticky owner closure, `dismiss_open_task`, the Dismiss tap's revision pin, security M2).

**Forbidden:** a further core, migration or repository change (stop and report); any change to what `decide()` decides; any use of `mixed` to grant anything; `src/pa/ops/runtime.py` (DR1b, the AD-36 app wiring).

**Design, fixed:**

- `_staged_research_of` selects the obligations of the erased event's chat from `chat_erasable_obligations` instead of its inline copy, plus every obligation that cites the event (unchanged).
- Two policy tests keep the rule in one SQL place and the repository the only writer (items B4 and B5).

**Acceptance of part B:**

1. **Retention equivalence.** On the twin databases of A4 item 2 (seeded at 039), `_staged_research_of` on the 040 twin returns what 037's SQL, kept in the test as the oracle, returns on the 039 twin, for every shape and erased event.
2. **`/forget chat` end to end** on the full world: the owner's task, its reminder and its pending action survive; an extracted task of the same chat is redacted; erasing the owner-task event itself still redacts its task; forgetting the connection still redacts every owner task.
3. **Restore.** The restore builds its copy with `Database(building)`, which migrates the copy to 040, then reapplies the deletion manifest on it (`src/pa/ops/backup.py:672-675`); `_reconcile_live_database` (`:594`) refuses when the live file is behind the code. So the test restores a backup taken at 039 (owner-task and extracted rows) with no live database, or with a live one already at 040: every row gets the right `origin`, and a `/forget chat` afterwards keeps the owner's task. A live database at 039 under the new code gives the restart refusal instead (DR1c's deferred item); the test states that and does not try to restore over it.
4. **No repository bypass (policy).** No `INSERT OR REPLACE INTO obligations`, no `DELETE FROM obligations` followed by an insert, and no `INSERT INTO obligations` outside `ObligationRepository` in `src/pa`.
5. **The rule stays in one SQL place (policy).** Every `.py` file under `src/pa` and every migration numbered 041 or higher is scanned for `owner_command:task:*`, for `OWNER_TASK_PREFIX` used in SQL text, and for `task:*` in SQL; a hit fails. Migrations 037 to 039 are immutable history and 040 holds the one backfill, so they are not scanned. Other spellings (`LIKE 'owner_command:task:%'`, a `substr` comparison) are not caught by the scan: reviewers check for them at review time.
6. **Regression check, duplicate delivery.** The same triage window processed twice gives `UNCHANGED` the second time and creates or cancels nothing (commands are recomputed by `derive_command`, `triage.py:306`, never stored). This re-checks existing behaviour after the field change.

**Check commands for part B:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
uv run pytest tests/unit tests/policy -q
uv run pytest tests/integration -q -k "migration_040 or retention or erasure or forget or restore or backup or triage or obligation"
```

**Evidence required (both parts):** test names per item, the real command output tails, and for A4 items 1 and 2 and B item 1 the shape × erased-event table with the selected IDs on both sides.

## Equivalence: why the view selects exactly what 037 selected

Let `owned(r)` be 037's predicate over a row's `evidence_json`: non-empty, and every reference's provider ID (missing read as `''`) GLOBs `owner_command:task:*`. 037's chat-wide clause selects the rows of the erased chat with `NOT owned(r)`; the view selects the rows with `origin = 'source'`.

- At migration time the backfill sets `origin = 'owner'` with `owned(r)` itself, so `origin(r) = 'source'` ⇔ `NOT owned(r)` for every existing row.
- After that, `owned(r)` can change only when `evidence_json` changes. The repository is the only writer: `insert` sets `origin` from `is_owner_authored`, and `update` refuses an evidence change that would flip it; the trigger refuses any change of `origin` itself. For any row written through the repository, `is_owner_authored` and `owned` agree: `provider_id` is a required string in `EvidenceRef`, `str.startswith` and `GLOB` with a literal prefix and a trailing `*` accept the same strings, and an empty evidence list is not owned in both.
- So `origin(r) = 'source'` ⇔ `NOT owned(r)` holds for every row at every point after 040, and the four triggers and `_staged_research_of` select the same rows they selected under 037 and 038. A4 items 1 and 2 and B item 1 check this on every evidence shape the 037 tests use, including the look-alikes 037 was written against.

**Out of scope / follow-ups:**

- Using `mixed` anywhere (for example F11: a contact's message must not make the owner's confirmed task tentative).
- Renaming `pa.memory.flags.is_owner_authored` to remove the homonym.
- Removing the per-erasure JSON scans that remain elsewhere (the "cites the erased event" clauses).
- Restoring over a live database that is behind the code (DR1c's deferred item).
- F4 (one revision counter, decision 1 in [teacher-feedback-proposals-2026-11-18.md](../delivery/archive/teacher-feedback-proposals-2026-11-18.md) §8) and the FR-32 intent question recorded in DR1a.

## Implementer report

Part B (slice-implementer, Sonnet).

- Slice / branch / base -> head commit: DR1a-2 part B / `slice/dr1a2-origin-and-author` / `912ed1e` -> the commit that adds this report.
- Files changed:
  - `src/pa/db/retention.py`: `_staged_research_of` selects the chat-wide part from `chat_erasable_obligations` (owner, connection and chat bound as parameters); the "cites the erased event" clause is unchanged; no inline copy of 037's GLOB rule remains.
  - `tests/integration/test_staged_research_origin.py` (new): items 1, 3 and 6.
  - `tests/policy/test_owner_task_rule_boundaries.py` (new): items 4 and 5, with self-tests of both scanners.
  - `tests/integration/schema_support.py`: comment only ("040 adds a column", not "rebuilds").
  - `docs/delivery/traceability.toml`: D4.3 gap sentence (part B done) plus the two test files and `retention.py` in its lists.
- Contracts consumed / changes requested: part A as merged (migration 040, `chat_erasable_obligations`, `is_owner_authored`, repository guard). No core, migration, schema, `uv.lock` or policy change requested.
- Commands run (real tails): see the final message of the implementer run; the policy test failed first on `db/retention.py` (the inline GLOB), then passed after the change.
- Acceptance evidence (item -> test):
  1. `test_staged_research_of_selects_at_040_what_037s_sql_selects_at_039[<event>]` for all 11 events of the 037 world on the twin databases (16 shapes plus 037's 12 look-alikes plus invisible-character look-alikes), with every obligation at revision 3 so the revision range is exercised; the oracle is 037's SQL kept in the test. `test_the_owner_task_is_the_one_row_the_chat_clause_leaves_out` shows the equivalence is not "both take everything". Selected counts (research events / 2 = obligations), identical on both sides: `evt_chat_erased` 24, `evt_chat_m1` 23, each `evt_look_*` 23, `evt_tg_5551` 23, `evt_task_aa` 25 (adds `owner_task`), `evt_task_bb` 25 (adds `other_owner_task`), `evt_family_9` 2.
  2. `test_migration_037.py::test_forget_chat_keeps_the_owners_task_and_redacts_an_extracted_one`, `test_erasing_the_owner_task_event_itself_still_redacts_the_task`, `test_forgetting_the_connection_still_redacts_the_owners_tasks` and `test_erasing_a_chat_message_keeps_the_staged_research_of_an_owner_task` (existing, green on 040 with the new `_staged_research_of`).
  3. `test_restoring_a_backup_taken_at_039_gives_every_row_its_origin_and_forget_chat_keeps_the_task` (no live database; owner task `owner`, extracted, look-alike and mixed `source`; then erasing a chat message keeps the task and redacts the rest), `test_a_restore_over_a_live_database_already_at_040_keeps_the_same_origins`, `test_a_live_database_at_039_gives_the_restart_refusal` (the refusal, live file left at 039, no `.restoring` copy). The 039 backup is a frozen file with a hand-signed sidecar, because `create_backup` needs a `Store`, which would migrate the file.
  4. `test_only_the_obligation_repository_writes_obligation_rows_in_src`.
  5. `test_no_python_file_spells_the_owner_task_rule_in_sql`, `test_no_later_migration_spells_the_owner_task_rule` (comments stripped; none numbered 041+ exists yet).
  6. `test_the_same_triage_window_processed_twice_creates_and_cancels_nothing` (real `ObligationService` behind the real triage job: CREATED once, the same command again UNCHANGED, no row count changes, a second worker pass makes no model call).
  B-extra (cosmetic): `schema_support.py` comment corrected.
- Failure cases covered / not covered: duplicate delivery, wrong-chat and wrong-owner selection (via the twin world's second chat), look-alike provider IDs, mixed evidence, no evidence, restore at 039 with and without a live 040, live 039 refusal. Not covered: `LIKE`/`substr` spellings of the rule (left to review, as the brief says); a 041+ migration that writes `obligations.evidence_json` (no number 041 exists; the bypass scan covers `src/pa/**/*.py` only).
- Limitations, assumptions, open questions:
  - The scans read string constants of the Python AST, so a docstring or comment that explains the rule is not a hit; a SQL string built by concatenation at run time (not a literal) would escape them.
  - `OWNER_TASK_PREFIX` "in SQL text" is detected as an f-string that interpolates it next to a SQL keyword; passing it only as a bound parameter is not caught.
  - Known environment failures, unchanged by this slice: the 11 Playwright tests (`tests/unit/test_probes.py` 1, `tests/policy/test_browser_boundaries.py` 1, `tests/policy/test_workflow_boundaries.py` 1, `tests/contract/test_workflow_replay.py` 8).
  - One failure outside the 11, also present on the unchanged base (verified by restoring `retention.py` and re-running): `tests/integration/test_ask_john.py::test_forget_chat_cancels_and_redacts_an_answer_that_was_not_sent_yet` (`action_text_rows` is empty, expected `known_not_sent`). It matched `-k forget` in the integration subset. It is not part B; the orchestrator should look at it (MEM-1 or an earlier merge).

## Review

- Verdict: approve · changes required · blocked
- Findings (severity, file:line, failure scenario, fix):
- Verified vs assumed:

## Integration (orchestrator)

- Merged as commit:
- Checks on the integrated commit:
- Ledger updated (`docs/delivery/status.md`):
