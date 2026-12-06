# Slice DR1a — owner tasks survive `/forget chat`; cancels and dismissals hit the right task

> **Superseded in part by [DR1a-2](DR1a2-origin-and-author.md)** (design adopted by Rodrigo,
> 25 November 2026). DR1a-2 keeps this slice's behaviour but stores "a task the owner created" as a
> write-once `obligations.origin` column read through one view (migration 040) instead of the rule
> inlined in migrations 037 and 038 and in `retention._staged_research_of`, and replaces
> `ObligationLinkCommand.owner_authored` with `LinkAuthor`. This brief stays the record of what was
> built and merged.

## Brief

| Field | Value |
|---|---|
| Package / tasks | Fixes to D4.3 and D3.5 (obligation service, owner decisions), D4.1 and D4.14 (triage link commands), D4.12 owner tasks, D4.20 held chat edits; erasure under FR-32. Findings F1, F5 and F6 of [deep-review-2026-11-18.md](../delivery/archive/deep-review-2026-11-18.md); audit items #4 and #16 of [audit-2026-11-09.md](../delivery/archive/audit-2026-11-09.md) |
| Human owner / reviewer | Rodrigo; three-layer review (blind, edge, acceptance) plus security review (erasure triggers) |
| Base commit | `2c8dc9d` (`integration/v1.2-memory`), plus the orchestrator commit below |
| Branch | `slice/dr1a-ledger-integrity`, cut from `integration/v1.2-memory` and merged back into it |
| Mode | fixture only. No live account, no model call (triage is exercised with typed extractions or `FunctionModel`) |

All line numbers are from `2c8dc9d`. The deep review read `main` at `38e2b94`. On this branch,
`src/pa/obligations/service.py`, `src/pa/ingest/triage.py`, `src/pa/channel/commands.py`,
`src/pa/core/models.py` and migrations 010 and 011 are unchanged, and all three findings still
hold. The changed files are `src/pa/agents/chat_tools.py` and the new `src/pa/channel/edit_confirm.py`
(D4.20). Migration 036 is taken (`036_memory_history_scrub.sql`), and it does not touch these
triggers.

**Why (verified on `2c8dc9d`):**

- **F1.** `/forget chat` renames every task the owner created to "Source erased", while the task's
  own text stays stored.
  - `create_owner_authored` stores an owner task with the control chat's `connection_id` and
    `resource_id` (`service.py:710`), the same pair the conversation messages use.
  - The trigger `erase_obligation_and_run_text` (migration 010) and the triggers
    `record_obligation_redaction` and `erase_action_payloads` (migration 011, lines 174-217) redact
    every obligation of that chat when any event of it is erased.
  - The docstring promises the opposite (`service.py:614-616`).
  - Reproduced on a temporary database: the title becomes `Source erased`, and the `evt_ownertask_…`
    event is still `retained` with the text.
- **F5.** Anyone's "X is cancelled" can cancel another open task.
  - Triage turns any `commitment=cancelled` into `LinkIntent.CANCEL`, whoever wrote it, and on a
    cancel it attaches every new message as evidence (`triage.py:328-336`).
  - When the same-key obligation exists but is already closed or cancelled, `decide()` falls through
    to "the one open candidate" (`service.py:148-156`). Example: Christmas, already cancelled, is
    "cancelled" again in the chat, and that cancels the open Easter trip.
- **F6.** A task extracted from a message cannot be dismissed, and an owner closure does not stick.
  - `/dismiss` works only on a proposed task or one the owner created (`commands.py:612-629`).
  - In chat, a dismissal of an extracted task is refused before it is ever held for the owner's tap
    (`_held_task`, `chat_tools.py:1141`, refusing at `:1166-1170`). The tap path refuses it again
    (`src/pa/channel/edit_confirm.py:232`). The chat tool's `_decide` is at `chat_tools.py:1110-1135`.
  - The only verb left is `/done`. `decide()` reopens an owner-closed obligation when a later
    window brings an active command with the same key (`service.py:157-166`).

**Goal:** an owner-created task keeps its title, reminders and pending actions through `/forget chat`; a cancel only reaches the obligation it names or, when the owner said it, the single open candidate; the owner can dismiss any open task, and an owner closure stays closed.

**Before the slice (orchestrator, one commit `DR1a: owner tasks are not chat derivatives; owner-authored link commands`):**

1. **Migration `037_owner_tasks_survive_chat_erasure.sql`.**
   - Drop and recreate the three triggers. In each, the chat-wide clause
     `(connection_id = NEW.connection_id AND resource_id = NEW.resource_id)` applies only to
     obligations that are **not owner-authored**.
   - Owner-authored means the same as `is_owner_authored` (`service.py:103-109`): `evidence_json` is
     non-empty and every element's `$.provider_id` starts with `owner_command:task:`.
   - Write the prefix test with `GLOB 'owner_command:task:*'` or `substr`, never `LIKE`: `_` is a
     `LIKE` wildcard.
   - The "an obligation that cites the erased event" clause stays unchanged for every obligation, so an
     erased owner-task event still redacts its task.
   - `SUPPORTED_SCHEMA_VERSION` follows by itself, because it is `len(load_migrations())`
     (`src/pa/db/connection.py:47`).
   - Add `tests/integration/test_migration_037.py`: the trigger bodies; an upgrade from 036 with
     rows; and the selection for owner-authored, extracted and mixed-evidence obligations, including a
     `_` lookalike prefix and a provider ID that merely contains the prefix.
2. **`ObligationLinkCommand.owner_authored: bool = False`** (`src/pa/core/models.py:1750`).
   - Triage sets it to true only when there is at least one quoted message and every quoted message
     has the transport's `is_owner` flag (`triage.py:306-317`). No quote means false.
   - The model never sets it, and no builder other than triage changes.
   - Check that `TravelCommand`, built from `command.model_dump()` (`triage.py:394`), still validates.

**Added after the contract commit (`ccc370b`):** `src/pa/db/retention.py`, only `_staged_research_of`
(lines 432-438). It copies the old chat-wide selection, so `/forget chat` still erases the staged
flight research of an owner task. Apply the same owner-authored exclusion as migration 037: the
GLOB prefix rule, and a missing provider ID is not the owner's. Add a test beside the migration-037
erasure test.

**Allowed paths:** `src/pa/obligations/service.py` (`decide`, its caller's read of the latest event
reason, a new owner dismissal for open extracted obligations); `src/pa/ingest/triage.py` (setting
`owner_authored`); `src/pa/channel/commands.py` (the `DISMISS` branch only);
`src/pa/agents/chat_tools.py` (`_decide` and `_held_task` only); `src/pa/channel/edit_confirm.py` (the
`TASK_DISMISS` branch only); `src/pa/channel/result_lines.py` and `src/pa/channel/owner_text.py`, only
if a fixed reply line is needed; tests under `tests/unit`, `tests/integration` and `tests/policy` for
those modules.

**Frozen contracts consumed:** `pa.core` after the orchestrator commit (no further change; stop and
report if one seems needed), `OBLIGATION_TRANSITIONS`, migration 037, the existing `ErrorCategory`
values, the owner-command grammar (no new command), and the D4.20 held-edit flow (one tap; the
taint rule unchanged).

**Forbidden:** `src/pa/ops/runtime.py`, `src/pa/channel/telegram.py`, `src/pa/actions/` (DR1b owns
delivery and the outbox; this slice never writes to `actions` directly); `src/pa/db/connection.py`
(DR1c); `src/pa/ingest/publication.py` and `src/pa/agents/context_builder.py` (DR1d); any change to
the revision rule of `plan_link` (F4 needs Rodrigo's decision); any change to taint; a
natural-language or keyword check of who wrote a message (authorship comes only from `is_owner`).

**Design, fixed:**

- **`decide()` gains an `owner_closed: bool = False` argument**, next to `system_closed`.
  - The caller derives it from the latest event reason, the way `_closed_by_system` does
    (`service.py:207-217`). Owner-closed means the reason is `owner_completed` (with its
    `owner_done:` receipt) or `owner_dismissed`.
  - The default keeps the existing tests' meaning.
- **CANCEL:**
  1. same-key obligation open → cancel it (any author, as today);
  2. same-key obligation exists but is closed or cancelled → `UNCHANGED`, never a fall-through;
  3. no same-key obligation → cancel the single open candidate only when `owner_authored` is true.
     Otherwise the result is `NO_MATCH` (none or one candidate) or `AMBIGUOUS` (several, whatever the
     author).
- **Reopen:** an `owner_closed` obligation is never reopened by a later window with the same creation
  key. A system-closed one reopens as today. One that a contact's cancel or a receipt closed also
  reopens as today when the owner commits again.
- **Owner dismissal of an open extracted obligation** (`active`, `waiting_user`, `waiting_external`,
  `blocked`; all four may move to `cancelled` in `OBLIGATION_TRANSITIONS`):
  - it moves to `cancelled` with the event reason `owner_dismissed`, and cancels its pending reminders
    under the revision compare-and-set, as `cancel_owner_authored` does (`service.py:878-886`);
  - its pending actions are not written to. They can no longer be approved or sent, because the
    existing pin check refuses an action pinned to an obligation that is not open
    (`src/pa/actions/proposals.py`, `obligation_pin_problem`; docstring at `service.py:825-830`);
  - `/dismiss #h`, the Dismiss button and the chat (`task_update action=dismiss`, held for one tap by
    D4.20 and confirmed through `edit_confirm`) all reach it through the same service method.

**Acceptance behaviour** (each item maps to a test):

1. `/forget chat` after an owner task "Call the dentist" and several chat turns. The task has its
   reminder job and an `awaiting_approval` action built the way the owner path builds it, so its
   `evidence_json` cites no chat event. Afterwards:
   - the title, due label, state, reminder and action are unchanged;
   - no `obligation_redactions` row exists for the task, and `actions.redacted` is 0;
   - every chat message is erased.
2. The same `/forget chat` still redacts an extracted obligation from that control chat, and any
   obligation elsewhere that cites an erased event. Assert it per trigger: title, redaction row,
   `actions.redacted`.
3. Mixed evidence (one owner-task reference plus one chat-message reference) is treated as extracted:
   it is redacted. Only all-owner-task evidence is protected.
4. Erasing the owner-task event itself, by forgetting the connection (`forget_connection_sources`,
   migration 010) or by erasing that event, still redacts the task.
5. Christmas `cancelled` and Easter `active` in the same chat: a later window, from a contact or from
   the owner, saying Christmas is cancelled gives `UNCHANGED`. Easter keeps its revision and
   reminder.
6. With no same-key obligation and one open candidate:
   - a contact's cancel gives `NO_MATCH`, and the candidate is untouched;
   - the owner's own cancel (the "Afinal no Natal…" case, `owner_authored=True`) cancels it;
   - with two open candidates, even the owner's own cancel gives `AMBIGUOUS`.
7. How `owner_authored` is set:
   - a window where a contact writes "cancelled" and the owner writes "ok" gives false;
   - an owner-only quote gives true;
   - no quote gives false.
8. A same-key open obligation is cancelled by a contact's cancel (an organiser calling off an event),
   as today.
9. Dismissal of an extracted task, in each of the four open states:
   - `/dismiss #h` cancels it and its reminders, and replies with the fixed line;
   - its pending action can no longer be approved, giving `stale_revision` from the pin check;
   - the same through the Dismiss button, and through chat (held, then the owner's tap).
10. Sticky closure: after `/done` (`owner_completed`) or a dismissal (`owner_dismissed`, including a
    dismissed proposal), a later owner-committed window with the same key leaves it closed or
    cancelled. There is no new reminder, no new preparation and no new-task notice.
11. A stale-swept proposal (system-closed) is brought back by a later live message with the same key,
    and so is one that a contact's cancel closed when the owner commits again.
12. Failure case, stale revision: a dismissal whose expected revision is behind gives
    `stale_revision`, and nothing is cancelled.
13. Failure case, wrong owner: a dismissal of another owner's obligation replies with
    `NOT_FOUND_TEXT`, exactly as for an unknown ID.
14. Failure case, duplicate: the same `/dismiss` twice, or a replayed button, changes nothing the
    second time and says the task is not waiting.
15. Failure case, replay: a triage window whose link was stored before this change, replayed after it,
    creates and cancels nothing new.

**Check commands:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
uv run pytest tests/unit tests/policy -q
uv run pytest tests/integration -q -k "obligation or triage or erasure or forget or owner_commands or migration_037 or edit_confirm or chat_tools or stale_proposals or body_retention"
```

**Evidence required:** test names per item, the real command output tails, and for item 1 the
before/after rows (title, state, reminder job state, action state and `redacted`) from the test.

**Existing tests to change on purpose, not loosen:**

- `tests/unit/test_obligation_rules.py`, the same-key reopen and single-candidate cancel cases:
  - add `owner_closed` and `owner_authored` where meant;
  - a same-key closed cancel changes from `NO_MATCH` to `UNCHANGED`.
- `tests/integration/test_obligation_service.py`, the cancel-with-candidate cases. The "Afinal no
  Natal" case needs `owner_authored=True`.
- `tests/integration/test_stale_proposals.py`, and the `chat_tools`, `edit_confirm` and command-parity
  tests that expect "nothing to decide" for an extracted task.
- `tests/integration/test_erasure_followups.py` and `test_body_retention.py` use extracted
  obligations and must pass unchanged.

**Out of scope / follow-ups:**

- **Decision for Rodrigo (FR-32 intent).** Should an owner task's title survive `/forget chat`, given
  that the task text then outlives the erased chat? This brief assumes yes, following the docstring
  at `service.py:614-616`.
- F4: one revision counter for evidence and material change. It needs Rodrigo's decision 1 in
  [teacher-feedback-proposals-2026-11-18.md](../delivery/archive/teacher-feedback-proposals-2026-11-18.md),
  section 8.
- Audit #5: undated tasks share one creation key, so with sticky closure an undated new commitment
  with an old key stays unchanged. The title fingerprint is a separate fix.
- Audit #6 (retracted evidence blocks linking) and audit #15 (an edit makes a second task).
- Repairing titles already wrongly redacted on an owner's database.
- Lead-in cancel quoted from the owner's later line (a contact's cancel in `context.earlier`, the owner's unrelated line quoted): candidate for the triage critic (P2). Bounded, because that cancel is not sticky.
- F23 and F24: the reply-erasure triggers (check them against D4.19e first).

## Implementer report

- Slice / branch / base → head commit: DR1a / `slice/dr1a-ledger-integrity` / `6e07f2d` (on `integration/teacher-improvements`) → see `git log` (commits `DR1a: ...`, three code commits plus the report commit). Merge target is `integration/teacher-improvements`, not `v1.2-memory`.
- Files changed:
  - `src/pa/obligations/service.py`: `decide()` gains `owner_closed`; cancel rules (same key names the obligation, `UNCHANGED` when it is over, fall-through only when `owner_authored`); `_closed_by_owner`; `dismiss_open_task` replaces `cancel_owner_authored`; erased support passes for `UNCHANGED`.
  - `src/pa/ingest/triage.py`: sets `owner_authored`.
  - `src/pa/db/retention.py`: `_staged_research_of` skips owner-authored tasks (GLOB prefix rule).
  - `src/pa/channel/commands.py`, `src/pa/agents/chat_tools.py` (`_decide`, `_held_task`), `src/pa/channel/edit_confirm.py` (`TASK_DISMISS`): any open non-proposed task is dismissed through `dismiss_open_task`.
  - Tests: `tests/unit/test_owner_authored_flag.py` (new; renamed `tests/unit/test_link_author.py` by DR1a-2), `tests/unit/test_obligation_rules.py`, `tests/integration/test_dismiss_open_task.py` (new), `test_migration_037.py` (retention test), `test_obligation_service.py`, `test_obligation_decisions.py`, `test_chat_edits.py`, `test_telegram_buttons_fixes.py`, `d6_support.py` (the Afinal cancel is `owner_authored=True`).
  - `docs/delivery/traceability.toml` (D4.3, D3.5).
- Contracts consumed / changes requested: migration 037 and `ObligationLinkCommand.owner_authored` consumed frozen. No core, schema, lock or policy change requested. `result_lines.py` and `owner_text.py` unchanged: the existing "Dismissed" line is reused.
- Commands run (real output tails): see the orchestrator's message; in this session: ruff check "All checks passed!", ruff format "1002 files already formatted", pyright "0 errors", `tests/unit tests/policy tests/contract` "7829 passed, 153 skipped" (exit 0), `tests/integration/test_migration_037.py` "24 passed" (exit 0), brief integration `-k` set: see final report.
- Acceptance evidence (item → test):
  1, 2, 4: `test_migration_037.py::test_forget_chat_keeps_the_owners_task_and_redacts_an_extracted_one` and the trigger tests (orchestrator's, passing); retention: `test_erasing_a_chat_message_keeps_the_staged_research_of_an_owner_task` (failed first).
  3: `test_a_chat_erasure_skips_only_owner_authored_obligations` (mixed shapes).
  5: `test_christmas_cancelled_again_is_unchanged_and_easter_keeps_its_revision_and_reminder`, unit `test_christmas_cancelled_again_never_falls_through...` (failed first).
  6: unit `test_a_contacts_cancel_with_no_key_match_never_reaches...`, `test_two_open_candidates_stay_ambiguous_even_for_the_owners_own_cancel`; integration `test_a_contacts_cancel_without_a_key_match...`, `test_the_owners_own_cancel_with_two_open_candidates_is_ambiguous`, and the owner's "Afinal" cases (now `owner_authored=True`).
  7: `tests/unit/test_owner_authored_flag.py`, now `tests/unit/test_link_author.py` (contact cancel + owner ok false; owner-only true; no quote false; mixed true/false cases; TravelCommand keeps the flag).
  8: `test_an_organisers_cancel_with_the_same_key_cancels_the_open_obligation`.
  9: `test_dismiss_cancels_an_extracted_task_in_every_open_state_and_its_reminders` (four states), `test_a_dismissed_tasks_pending_action_can_no_longer_be_approved` (pin check `stale_revision`), `test_dismiss_also_drops_an_invited_task_the_owner_accepted_meanwhile` (button), `test_a_task_from_a_message_can_be_dismissed_from_chat_with_one_tap` (chat, held then tap).
  10: `test_a_task_the_owner_finished_stays_closed...`, `test_a_dismissed_proposal_stays_cancelled...`, `test_a_dismissed_open_task_stays_cancelled...` (outcome `UNCHANGED`, revision, jobs, obligations and history all unchanged).
  11: `test_a_system_closed_suggestion_does_not_swallow_a_later_live_one` (existing), `test_an_obligation_a_contacts_cancel_closed_reopens_when_the_owner_commits_again`, `test_one_a_contacts_cancel_closed_comes_back_when_the_owner_commits_again`.
  12: `test_a_dismissal_whose_expected_revision_is_behind_is_stale_and_cancels_nothing`. 13: `test_a_dismissal_of_another_owners_task_is_not_found_and_changes_nothing`. 14: `test_dismissing_the_same_task_twice_changes_nothing_the_second_time` (and the button replay). 15: `test_a_window_whose_link_was_stored_before_the_rule_changed_replays_without_deciding_again`.
- Failure cases covered / not covered: all four named cases covered. Not covered: "no new-task notice" and "no new preparation" are asserted through the `UNCHANGED` outcome and unchanged jobs and obligations, not by running the notice and preparation workers.
- Limitations, assumptions, open questions:
  - Orchestrator change during the slice: `owner_authored` also requires every message in `context.new` to be the owner's (not only the quoted ones), because the model picks the quote and could quote the owner's word in a window where a contact wrote the cancel. Tests: `test_the_model_quoting_only_the_owners_word...`, `test_a_window_of_only_owner_messages...`, `test_a_mixed_window_where_every_quote_is_the_owners...`. I did not run them against the code without condition (c); the first and third fail without it by construction (their windows hold a contact message).
  - `cancel_owner_authored` is removed (renamed `dismiss_open_task`, which no longer requires owner authorship).
  - A cancel that names an already-over same-key obligation now passes `require_evidence(allow_erased=True)` for `UNCHANGED`, so a sticky closure whose support was erased does not wedge a window. This also applies to the existing proposed-only `UNCHANGED` case (earlier it raised `source_unavailable`).
  - The Dismiss button exists only on invitation notices; after an accept it now dismisses the open task.
  - Open question for Rodrigo: the same-key cancel by any author stays as briefed (organiser calling off an event).
- Review fixes (after 975f4fc):
  - `owner_authored` records who carried the words: a forwarded message, or any email event (a mail body cannot be split into the owner's lines and the quoted text), never counts for a quoted or new message (`_owner_wrote` in `triage.py`). Tests: `test_a_forwarded_cancel_is_not_the_owners_wording_and_never_cancels_the_candidate`, `test_a_forwarded_message_elsewhere_in_the_window_also_blocks_authorship`, `test_a_sent_email_whose_body_quotes_a_contacts_cancel_is_not_owner_authored` (each failed first).
  - A Dismiss tap on a task that is no longer proposed carries the notice's revision pin, like `_done` (`tap_handler._decide`); a still-proposed task works as before. Accepting revises the task, so a real accept-then-dismiss on the old notice is now refused (`test_dismiss_on_a_task_revised_since_the_notice_changes_nothing_and_is_not_sticky`); the case that works is a task whose state moved without a new revision (`test_dismiss_drops_an_open_task_that_is_still_at_the_notices_revision`). This differs from the review text, which expected an accept at the notice's revision to leave the dismiss working; that is impossible with an equality pin.
  - The dead tail in `test_the_model_quoting_only_the_owners_word...` now passes the derived command to `decide`.


## Review

- Verdict: approve · changes required · blocked
- Findings (severity, file:line, failure scenario, fix):
- Verified vs assumed:

## Review (orchestrator, 24 November 2026)

- Slice review (blind, edge, acceptance): approve; one patch (a dead test tail), fixed.
- Security review: approve with M1 (authorship by carrier: forwarded and email messages counted as
  the owner's words) and M2 (the Dismiss tap lost its revision pin), both fixed in `dc77981`.
  Scenario C of M1 (lead-in cancel) is deferred above.
- Automated commit review: authorship became an allowlist of typed or edited chat lines
  (`EventKind.MESSAGE`, `EventKind.EDIT`), so a kind added later is not the owner's wording
  (`fc5b6ed`).
- Open decision for Rodrigo: a cancel with a matching task key still cancels the task whoever
  wrote it (an organiser calling off the event). As briefed; not sticky, so the owner can reopen.
- Dismissed: in-flight actions after a dismissal (the approve, confirm and outbox claim paths
  already refuse a stale pin).
- Superseded in part: Rodrigo adopted on 25 November a redesigned contract (a write-once
  `origin` column with one shared erasure view, and a three-valued `LinkAuthor` replacing the
  `owner_authored` bool). It lands as a follow-up slice, DR1a-2, on top of what is merged here.

## Integration (orchestrator)

- Merged as commit: `858b1e5` (slice), `11ff4e2` (authorship allowlist follow-up), on
  `integration/teacher-improvements`.
- Checks on the integrated commit `858b1e5`: ruff, ruff format and pyright clean; unit, policy,
  contract and recovery 8,116 passed, 153 skipped; integration (`-k` obligation, dismiss,
  migration, triage, chat edits, command parity, buttons, retention, forget, erasure, fact,
  context) 1,298 passed, 1 skipped.
- Ledger updated (`docs/delivery/status.md`): with the DR1 package entry.
