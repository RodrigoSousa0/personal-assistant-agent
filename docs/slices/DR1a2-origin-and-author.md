# Slice DR1a-2 — obligation origin, one shared erasure view, and a typed link author

## Brief

| Field | Value |
|---|---|
| Package / tasks | Follow-up delta on DR1a ([DR1a-ledger-integrity.md](DR1a-ledger-integrity.md), merged at `858b1e5`, follow-up `11ff4e2`): D4.3 and D3.5 (obligation service), D4.1 and D4.14 (triage link commands), D4.12 owner tasks, FR-32 erasure, AD-37 steps (migration 038). Design adopted by Rodrigo on 25 November 2026 |
| Human owner / reviewer | Rodrigo (integration owner) for part A after a readiness review; three-layer review plus security review (erasure) for part B |
| Base commit | `ff9b976` (`integration/teacher-improvements`) |
| Branch | part A: an integration-owner commit on `integration/teacher-improvements`; part B: `slice/dr1a2-origin-and-author`, cut after part A and merged back |
| Mode | fixture only. No live account, no model call |

**What this changes, in one line:** the same behaviour as DR1a, with "this obligation is a task the owner created" stored once as a write-once column and selected once through a view, instead of copied into five SQL places, and with the merged `owner_authored` bool replaced by a three-valued `LinkAuthor`.

**Why (verified on `ff9b976`):**

- **The rule is written five times.** Migration 037 inlines "non-empty evidence and every reference's `provider_id` GLOBs `owner_command:task:*`" into `erase_obligation_and_run_text`, `record_obligation_redaction` and `erase_action_payloads`; migration 038 copies it into `erase_obligation_step_labels` (`038_obligation_steps.sql:58-84`, "Same selection as 037's …"); and `retention._staged_research_of` copies it again (`src/pa/db/retention.py:427-446`). The Python rule is a sixth definition (`is_owner_authored`, `src/pa/obligations/service.py:103-109`). Each copy re-scans `evidence_json` with `json_each` on every erasure, and the next erasure-aware table would be a seventh copy.
- **The bool hides a case.** `ObligationLinkCommand.owner_authored` (`src/pa/core/models.py:1909`) is true only when there are quotes and every quoted and every new message is the owner's own typed wording (`_owner_wrote`, `src/pa/ingest/triage.py:286-299`, used at `:408-413`). False covers both "a window where the owner and someone else wrote" and "nobody's wording was the owner's", which a later rule (deep review F11: a contact's message making the owner's confirmed task tentative) needs to tell apart.
- **Two functions share the name `is_owner_authored`:** the obligation rule above, and `pa.memory.flags.is_owner_authored(provider_id)` (`src/pa/memory/flags.py:46`), which also accepts chat messages. Moving the first into `pa.core` must not blur them.
- **Why a write-once column is safe here.** An owner task's evidence never gains a reference from someone else: owner chat messages and owner commands get a *cancelled* triage job on purpose, so they are never windowed or triaged (`src/pa/memory/conversation.py:371-372`, `src/pa/channel/commands.py:1218`), and evidence only grows (`merge_evidence`). Part A still enforces this at the write boundary rather than rely on it.

**Goal:** one definition of an owner task (in `pa.core`), stored once per row and read once (through one view) by every erasure path, with exactly the selection DR1a shipped; and a link author that keeps DR1a's cancel rule and its security exclusions while saying which of the non-owner cases happened.

## Part A — integration-owner contract commit (after a readiness review)

One commit, `DR1a-2: obligation origin, shared erasure view, link author`, that keeps the whole suite green on its own:

1. **`pa.core` holds the owner-task rule.** Move `OWNER_TASK_PREFIX` and `is_owner_authored(obligation)` from `src/pa/obligations/service.py:99-109` into `src/pa/core/models.py`, next to `OWNER_COMMAND_PROVIDER_PREFIX` (`:147`). `service.py` imports them, so every importer keeps working (`chat_context.py`, `chat_flights.py`, `chat_tools.py`, `prepared_offers.py`, `staleness.py`, `ops/prepare.py`, `workflows/research.py`, `channel/edit_confirm.py`, tests). The rule is unchanged. The docstring names the different `pa.memory.flags.is_owner_authored(provider_id)` so the two are not confused.
2. **`LinkAuthor` replaces the bool.** In `pa.core`: `class LinkAuthor(StrEnum)` with `owner`, `mixed`, `others`; `ObligationLinkCommand.author: LinkAuthor = LinkAuthor.OTHERS` replaces `owner_authored: bool = False`, with the docstring rewritten. Triage computes it over the quoted messages plus every new message of the window (the messages DR1a already checks):
   - `owner`: at least one quote, and `_owner_wrote` is true for every considered message (exactly the merged true-set);
   - `mixed`: at least one quote, and the considered messages include at least one for which `_owner_wrote` is true and at least one for which it is false;
   - `others`: no quote, or `_owner_wrote` is false for every considered message.
   Named on purpose: an owner-typed quote in a window where someone else also wrote a new message is `mixed` (the merged rule already refused it as the owner's cancel). `_owner_wrote` and `_OWNER_TYPED_KINDS` stay as they are, so a forwarded message, an email and every kind outside `{MESSAGE, EDIT}` never counts as the owner's wording (security M1): on its own it is `others`, next to an owner-typed line it is `mixed`, never `owner`. `decide()` reads `command.author is LinkAuthor.OWNER` where it read `command.owner_authored` (`service.py:161`); no other decision changes.
3. **Migration `040_obligation_origin.sql`.**
   1. `ALTER TABLE obligations ADD COLUMN origin TEXT NOT NULL DEFAULT 'source' CHECK (origin IN ('source', 'owner'))` (precedent: `019_event_flags_heads.sql:22`).
   2. Backfill once: `origin = 'owner'` with the exact predicate of 037 (non-empty `evidence_json`, and no element whose `coalesce(json_extract(value, '$.provider_id'), '')` fails `GLOB 'owner_command:task:*'`). This is the last place the predicate appears in SQL. The backfill fires `context_obligations_update` (006) and bumps each owner's context epoch once; expected.
   3. Write-once: `obligation_origin_is_fixed BEFORE UPDATE OF origin ON obligations WHEN NEW.origin IS NOT OLD.origin` → `RAISE(ABORT, 'obligation origin is fixed')`.
   4. One view: `CREATE VIEW chat_erasable_obligations AS SELECT owner_id, obligation_id, revision, connection_id, resource_id FROM obligations WHERE origin = 'source'` (precedent: `retrieval_eligible`, migrations 005 and 019).
   5. Drop and recreate `erase_obligation_and_run_text`, `record_obligation_redaction`, `erase_action_payloads` (from 037) and `erase_obligation_step_labels` (from 038) with their chat-wide clause reading the view; every other part of the four bodies stays byte-identical to 037 and 038, including the unchanged "cites the erased event" clause.
4. **The repository owns `origin`.** `ObligationRepository.insert` (`src/pa/db/obligations.py:228`) writes `origin` from `is_owner_authored(obligation)`; no caller passes it. `ObligationRepository.update` (`:258`) refuses an update whose evidence would change `is_owner_authored` against the row's stored `origin`, so `origin = 'owner'` ⇔ `is_owner_authored(evidence)` holds after every write:
   - the check is atomic: the `UPDATE` carries `AND origin = ?` (the origin the new evidence implies) next to its revision compare-and-set, and when no row is updated the method re-reads the row in the same writer transaction;
   - precedence: a revision that moved is `stale_revision` (as today); a revision that matches with an origin that does not is `invalid_input`; either way the row is unchanged;
   - `update_details` (`:285`) never writes evidence and needs no guard. Today only `insert` and `update` write `evidence_json` in `src` (`obligations.py:232`, `:262`; callers in `service.py` and `ingest/retraction.py:275`), and evidence only grows.
   - Known bypasses, outside production code: a raw `INSERT INTO obligations` without `origin` gets `source` (correct for every test fixture except a raw owner-task insert, which would then be erasable), and `INSERT OR REPLACE` or `DELETE` + `INSERT` can set a new origin. No production writer does either; part B pins that.
5. **Tests that pin the bool, changed in the same commit** (mechanical; no assertion is loosened):

   | File | Change |
   |---|---|
   | `tests/unit/test_owner_authored_flag.py` | Renamed `tests/unit/test_link_author.py`. Each `owner_authored is True` becomes `author is LinkAuthor.OWNER`; each `is False` names its value: contact cancel + owner "ok" → `mixed`; owner-only quote → `owner`; no quote → `others`; quote spread over owner and contact → `mixed`; contact quote with an owner line → `mixed`; travel-command dump keeps `owner`; model quoting only the owner's word in a contact's cancel → `mixed`; owner-only window → `owner`; mixed window with every quote the owner's → `mixed`; the kind table → `owner` for `MESSAGE`/`EDIT`, `others` for every other kind; forwarded alone → `others`; owner line + forwarded → `mixed`; sent email quoting a contact → `others` |
   | `tests/unit/test_obligation_rules.py` | The `command()` helper takes `author: LinkAuthor = OTHERS`; `owner_authored=True` → `author=OWNER`; each `[False, True]` parametrisation becomes `[OTHERS, MIXED, OWNER]`, with `MIXED` expected to behave as `OTHERS` |
   | `tests/integration/test_obligation_service.py` | The `cmd()` helper the same (`:174`, `:190`); the cancel cases at `:572`, `:846` and `:1151-1242` pass `author=` and parametrise over the three values |
   | `tests/unit/test_contracts.py` (`:702-716`) | The default is `OTHERS`; each of the three values survives the `TravelCommand` built from `model_dump()`; the creation key does not depend on `author` |
   | `tests/integration/d6_support.py` (`:417`) | `author=LinkAuthor.OWNER` for the "Afinal no Natal…" fixture |
   | `tests/integration/test_migration_037.py` | Unchanged. Its upgrade tests stop at 037; its full-world tests (`test_forget_chat_keeps_the_owners_task_and_redacts_an_extracted_one`, `:421`; `test_erasing_a_chat_message_keeps_the_staged_research_of_an_owner_task`, `:559`) run every migration, 040 included, and must pass as they are: they are part of the equivalence evidence |
   | `tests/integration/test_migration_040.py` (new) | Column, backfill, write-once trigger, view, and the four recreated bodies against 037/038 with only the chat-wide clause different (reuse the comparison of `test_migration_037.py:321`; allow 038's "Same selection as 037's" comment to change) |
   | `tests/integration/schema_support.py` (`downgrade_newest`, `:45`) and `test_schema_downgrade.py` | The update-safety fixtures (DR1c) undo the newest migration, which becomes 040: `downgrade_newest` learns to undo it (drop the view and the write-once trigger, recreate the four 037/038 trigger bodies, remove the column), and `test_schema_downgrade.py` proves it gives the schema of 039 |
   | `tests/integration/test_migration_038.py` (`:146`, `test_the_step_trigger_selects_exactly_what_037s_title_trigger_selects`) | Keeps its check on a database at 038; on a database at 040 the two triggers read the same view, which the check states instead of comparing their inline text |
   | Schema snapshot tests and tests that list the views or triggers, or count `context_obligations_update` firings | Updated for one new view, one new trigger, four recreated triggers and one epoch bump per owner at migration |
   | References to `test_owner_authored_flag.py` in docs or CI | Follow the rename |

   No test asserts `SUPPORTED_SCHEMA_VERSION == 39` exactly (all compare with the live constant or use `>=`), so the version needs no test change. Part A leaves the inline GLOB in `retention._staged_research_of`; the suite stays green because that copy still selects the same rows, and the scan test that would flag it is part B's.

## Part B — slice `slice/dr1a2-origin-and-author`

**Allowed paths:** `src/pa/db/retention.py` (`_staged_research_of` only); tests under `tests/unit`, `tests/integration` and `tests/policy` for the behaviour below.

**Frozen contracts consumed:** everything of part A (`is_owner_authored` and `LinkAuthor` in `pa.core`, migration 040, the repository's ownership of `origin`); `_owner_wrote` and `_OWNER_TYPED_KINDS`; the DR1a decisions (`decide`, sticky owner closure, `dismiss_open_task`, the Dismiss tap's revision pin, security M2).

**Forbidden:** a further core, migration or repository change (stop and report); any change to what `decide()` decides; any use of `mixed` to grant anything (it is information only in this slice); `src/pa/ops/runtime.py` (DR1b, AD-36 app wiring).

**Design, fixed:**

- `_staged_research_of` selects the obligations of the erased event's chat from `chat_erasable_obligations` instead of its inline copy, plus every obligation that cites the event (unchanged).
- A policy test scans every `.py` file under `src/pa` and every migration numbered 041 or higher for the owner-task GLOB (`owner_command:task:*`) and fails on a hit. Migrations 037 to 039 are immutable history and 040 holds the one backfill, so they are not scanned: the rule stays in one SQL place from here on.

**Acceptance behaviour** (each item maps to a test):

1. **Equivalence of selection.** On databases populated with every `Shape` of `test_migration_037.py` (owner task, two owner tasks, chat message, provider message, both mixed orders, the `_`, wildcard and case look-alikes, contains-the-prefix, prefix-without-separator, no evidence, a reference without a provider ID, the family-chat shapes) and each erased event (a control-chat message no obligation cites, the owner-task event, a family-chat message that one obligation cites): the set of obligations 037's inline predicate selects on the database at 039 equals the set the view (plus the cites clause) selects after 040, and both equal `_expected_reach`.
2. **Equivalence of effect (differential).** Twin databases from one fixture, one left at 039 and one migrated to 040, receive the same erasure: the rows of `obligations` (title, due label, next action), `obligation_redactions`, `actions` (state, `redacted`, payload and preview) and `obligation_steps` (custom labels) are identical; `_staged_research_of` on the 040 twin returns what 037's SQL (kept in the test as the oracle) returns on the 039 twin.
3. Backfilled `origin` equals `is_owner_authored` for every shape; a row whose reference has no provider ID is `source`.
4. `origin` comes from the insert path: an owner task from `create_owner_authored`, and an owner flight task from `create_flight_task` (which calls it), are `owner`; an extracted obligation is `source`; an `UPDATE` of `origin` aborts; other updates of the row still work.
5. The update guard: an update that would add a reference that is not an owner-task event to an `owner` obligation, or make a `source` obligation's evidence all owner-task events, is `invalid_input`, and the row is unchanged.
6. `/forget chat` end to end on the full world: the owner's task, its reminder and its pending action survive; an extracted task of the same chat is redacted; erasing the owner-task event itself still redacts its task; forgetting the connection still redacts every owner task.
7. `LinkAuthor`, beyond the renamed cases: a quote spread over two owner-typed lines → `owner`; an owner-typed quote with another person's new message in the window → `mixed`; an owner-typed line plus an `EMAIL` event → `mixed`; only a forwarded message and an email → `others`.
8. Failure case, injected text: the value never depends on message text, only on `is_owner`, `forwarded` and `event_kind`. An owner line whose text says "approved" or "owner_command:task:x" is `owner` only by those three fields, and a contact's line with such text is never `owner`. A third party cannot reach `origin = 'owner'` through a provider ID that imitates the prefix: the 037 look-alike shapes, plus invisible-Unicode variants (a zero-width character inside `owner_command:task:`), are `source`.
9. `decide()` treats `mixed` exactly as `others` for every cancel case (same-key open, same-key closed, one candidate, several candidates).
10. Failure case, duplicate delivery: the same triage window processed twice gives `UNCHANGED` the second time and creates or cancels nothing (commands are recomputed by `derive_command`, `triage.py:306`, never stored).
11. Failure case, restore: a backup taken at 039 with owner-task and extracted rows, restored with this code, migrates to 040 with the right `origin` on every row; a `/forget chat` afterwards keeps the owner's task. Check the order of the restore's deletion-manifest reconcile against the migration (`backup.py`, the building copy).
12. Failure case, crash: a failure injected after the `ALTER` and the backfill, before the view and the triggers, rolls the whole migration back (the runner applies pending migrations in one `BEGIN IMMEDIATE`, `connection.py`): the version stays 39 and the 037/038 triggers are still in place. Reapplying 040 to a database at 040 is refused by the version check.
13. Write-once boundaries: an `UPDATE` that sets `origin` to its current value succeeds; `source` → `owner` and `owner` → `source` abort.
14. Per-trigger completeness after the recreation: the obligation title, due label and next action; the `obligation_redactions` row; the action's state, payload, preview and `redacted`; the custom step label; and `runs.output_json` of the chat's windows (010's second statement, kept in the recreated body).
15. Idempotence: erasing an already erased event changes nothing (`OLD.retention <> 'erased'`).
16. The view scopes by owner: with two owners and two chats each, an erasure in one owner's chat reaches only that owner's `source` rows of that chat (plus any of theirs that cite the event); the backfill bumps the context epoch of each affected owner and of no other owner.
17. `pa.core` exports exactly one `is_owner_authored`, the obligation rule; `pa.memory.flags.is_owner_authored` is untouched and is not re-exported from `pa.core`.
18. No production writer bypasses the repository: no `INSERT OR REPLACE INTO obligations`, no `DELETE FROM obligations` followed by an insert, and no `INSERT INTO obligations` outside `ObligationRepository` in `src/pa` (policy test).
19. The policy scan of the design fails when the owner-task GLOB is pasted into a new migration (041 and later) or into a `.py` file under `src/pa`.

**Check commands:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
uv run pytest tests/unit tests/policy -q
uv run pytest tests/integration -q -k "migration_037 or migration_038 or migration_039 or migration_040 or obligation or triage or erasure or forget or retention or link_author or steps"
```

**Evidence required:** test names per item, the real command output tails, and for items 1 and 2 the shape × erased-event table with the selected IDs on both sides.

## Equivalence: why the view selects exactly what 037 selected

Let `owned(r)` be 037's predicate over a row's `evidence_json`: non-empty, and every reference's provider ID (missing read as `''`) GLOBs `owner_command:task:*`. 037's chat-wide clause selects the rows of the erased chat with `NOT owned(r)`; the view selects the rows with `origin = 'source'`.

- At migration time the backfill sets `origin = 'owner'` with `owned(r)` itself, so `origin(r) = 'source'` ⇔ `NOT owned(r)` for every existing row.
- After that, `owned(r)` can change only when `evidence_json` changes. The repository is the only writer: `insert` sets `origin` from `is_owner_authored`, and `update` refuses an evidence change that would flip it; the trigger refuses any change of `origin` itself. For any row written through the repository, `is_owner_authored` and `owned` agree: `provider_id` is a required string in `EvidenceRef`, `str.startswith` and `GLOB` with a literal prefix and a trailing `*` accept the same strings, and an empty evidence list is not owned in both.
- So `origin(r) = 'source'` ⇔ `NOT owned(r)` holds for every row at every point after 040, and the four triggers and `_staged_research_of` select the same rows they selected under 037 and 038. Acceptance items 1 and 2 check this on every evidence shape the 037 tests use, including the look-alikes 037 was written against.

**Out of scope / follow-ups:**

- Using `mixed` anywhere (for example F11: a contact's message must not make the owner's confirmed task tentative).
- Renaming `pa.memory.flags.is_owner_authored` to remove the homonym.
- Removing the per-erasure JSON scans that remain elsewhere (the "cites the erased event" clauses).
- F4 (one revision counter, decision 1 in [teacher-feedback-proposals-2026-11-18.md](../delivery/teacher-feedback-proposals-2026-11-18.md) §8) and the FR-32 intent question recorded in DR1a.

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
- Checks on the integrated commit:
- Ledger updated (`docs/delivery/status.md`):
