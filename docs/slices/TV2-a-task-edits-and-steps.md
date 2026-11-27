# Slice TV2-a — task edits and steps

## Brief

| Field | Value |
|---|---|
| Package / tasks | [AD-37](../decisions/AD-37-tasks-v2-and-visible-agents.md) sections 1 and 2 (teacher notes: "the tasks system is too simple"). Deep review 18 Nov section 4.1: F17 (title and due never change), F18 (a timed due is reminded only at 08:00), `waiting_external` never entered. Proposals T2 (first half), T3, T4, T7 |
| Human owner / reviewer | Rodrigo; three-layer review (blind, edge, acceptance) plus security review (owner commands, chat tools, erasure) |
| Base commit | Effective base `912ed1e` on `integration/teacher-improvements` (DR1a, DR1b, DR1c, DR1d, the tasks v2 contract, TV2-b, MEM-1 and DR1a-2 part A merged; the contract commit is `b596087`) |
| Branch | `slice/tv2a-task-edits-and-steps` |
| Mode | fixture only. No live account, no model call, no GPU |

**Start condition.** This slice edits files that the DR1 slices own while they run:
`src/pa/obligations/service.py`, `src/pa/channel/commands.py`, `src/pa/agents/chat_tools.py`,
`src/pa/channel/edit_confirm.py`, `src/pa/channel/notifications.py` and `src/pa/channel/inbound.py`.
It starts only after DR1a, DR1b and DR1c are merged into `integration/teacher-improvements` (DR1d
already is). The orchestrator then merges the contract commit there, cuts this branch from that
integrated tip, and records the tip here as the effective base. Line numbers below are from `6e07f2d`
and will move.

**Traceability.** Edit only the `TV2-a` entry of `docs/delivery/traceability.toml`, never
`TV2-contract` or `TV2-b`.

**Since the brief was written (orchestrator, 25 November 2026).**

- **Tool-schema budget.** After MEM-1 the core tool schemas measure 1,967 tokens against the 2,000
  cap (`SCHEMA_BUDGET`, `tests/unit/test_chat_budgets.py`), and the skill-read room is 747 against
  its 700 floor. `task_update`'s growth must fit in the 33 tokens left: reuse existing parameters
  (no new step-number parameter if an existing one can carry it), keep descriptions short, measure
  with the project's meter and report the numbers. If it cannot fit, stop and report; the
  orchestrator decides.
- **DR1a-2 part A** renamed `ObligationLinkCommand.owner_authored` to `author: LinkAuthor`
  (`owner`, `mixed`, `others`); only `owner` grants the keyless cancel. `obligations.origin`
  (`source` | `owner`) is not `obligation_steps.origin` (`template` | `planner` | `owner`):
  `_owner_engaged` reads the step column.
- **TV2-b** removed the orchestrator and added the planner (`planner.py`, `plan-v1` runs, steps
  of origin `planner`); a planner step is not an owner step.
- **AD-38** (one harness, three interfaces) is adopted. TV2-a's chat and command changes stay as
  briefed; later slices (H1b) move held-edit bindings to the owner and the change, so keep
  `TASK_KINDS` additions in one place.
- **Known environmental failure, not yours:** 11 Playwright tests time out on `Page.screenshot` on
  this machine at every commit (workflow replay, browser and workflow boundaries, probes).

**Goal (one sentence):** the owner can see and tick off a task's steps, add their own, change its
due and title, park it as waiting for someone else and bring it back, and set one exact reminder,
from Telegram, the terminal and chat. Every change is typed, fenced by a revision and consistent with
the task's reminders.

**Allowed paths:**

- `src/pa/obligations/steps.py` (new): kind templates, the owner's step service, code labels per
  kind, the plan and progress rendering inputs.
- `src/pa/obligations/service.py`: four owner edits (reschedule, rename, wait, resume). Template
  steps are seeded whenever a new revision leaves the obligation `active`. The follow-up reminder
  is derived. `_owner_engaged` counts `/remind` jobs, `owner`-origin steps and steps not in `todo`.
- `src/pa/obligations/reminders.py`: `/remind` (an added one-shot job) and its carry across
  revisions; the follow-up time.
- `src/pa/channel/owner_router.py`: the grammar and the decision kinds of section 2 of AD-37.
- `src/pa/channel/commands.py`: the handlers, plus progress in `/tasks` and `/why`.
- `src/pa/channel/notifications.py`: delivering the follow-up and `/remind` jobs of a
  `waiting_external` obligation, and the follow-up notice.
- `src/pa/channel/edit_confirm.py` and `src/pa/channel/tap_handler.py`: new `EditKind`s (added to
  `TASK_KINDS`), the step pin on `HeldEdit`, and their apply.
- `docs/delivery/traceability.toml`: the `TV2-a` entry only.
- `src/pa/agents/chat_tools.py`: the `task_update` actions.
- `src/pa/channel/result_lines.py`, `owner_text.py`, `bare_commands.py`, `inbound.py` (help and
  fixed lines only).
- `src/pa/cli/session.py`, `src/pa/cli/program.py`, `src/pa/cli/views.py`: the terminal forms,
  parity, and `TaskItem` and `WhyView` fields with defaults. `tasks_to_json` and `why_to_json` stay
  byte for byte the same.
- Tests under `tests/unit`, `tests/integration`, `tests/contract` and `tests/policy` for these
  modules, including `tests/integration/test_command_parity.py`.

**Frozen contracts consumed:**

- `pa.core.models` after the contract commit: `StepKind`, `StepState`, `StepOrigin`,
  `ObligationStep`, `PlannedStep`, `step_progress`, `ERASED_STEP_LABEL`, `MAX_STEPS_PER_OBLIGATION`
  and `MAX_STEP_LABEL_CHARS`.
- `OBLIGATION_TRANSITIONS`, unchanged. Active ↔ `waiting_external` and `waiting_user` →
  `waiting_external` already exist. `ObligationLinkCommand.author` (`LinkAuthor`) comes from DR1a-2, which replaces DR1a's `owner_authored`.
- `pa.core.ids.StepId`.
- Migration 038 (`obligation_steps`, the one-per-kind index, `erase_obligation_step_labels`).
- `pa.db.obligation_steps.StepRepository`: `steps`, `at_ordinal`, `append_typed`, `add_custom`,
  `set_state`, `list_steps`, `steps_by_obligation`.
- `pa.db.obligations.ObligationRepository.update_details`.
- `pa.memory.temporal_resolve` (reader only), `pa.obligations.reminders.snooze_target` and the
  D4.20 held-edit flow (one tap, taint rule unchanged).

**Forbidden in this slice:**

- Core types, migrations, `pa.db`, `uv.lock` and action policy. If a contract change seems needed,
  stop and report.
- TV2-b's files: `src/pa/agents/runtime.py`, `roles.py`, `planner.py`, `templates/`,
  `src/pa/ops/prepare.py` and `src/pa/evaluation/`.
- `src/pa/ops/runtime.py`.
- Any model call. A new job kind, a recurring or standing schedule.
- A step that creates a job, an effect or an approval, or closes an obligation.
- Moving the obligation's revision on a step change or `/remind`.
- Reading the owner's words with regexes, keyword or phrase lists. Times go to the resolver; the
  grammar matches structure only.
- Editing `john.agent.md`. If a tool description must change, keep it to the schema and say so.
- Live calls.

**Design, fixed (AD-37):**

1. **Templates** (`steps.py`, applied with `StepRepository.append_typed(origin=TEMPLATE)`). travel:
   check_calendar, research, decide, book, confirm; bill: pay, confirm; deadline: submit, confirm;
   meeting: check_calendar, reply; other: none. No offsets. They are seeded in the same
   transaction whenever a new revision leaves an obligation `active`:
   - `create_or_link_in` creating it active;
   - `plan_link` moving it from proposed to active, or linking while it stays active;
   - a reopen to active;
   - `decide_proposed` accept;
   - `create_owner_authored`;
   - `reschedule` and `rename` of an active task;
   - `resume`.

   Seeding is idempotent, because the repository adds a kind only once.

   **Existing tasks (orchestrator decision): no migration backfill.** An active obligation made
   before this slice has no steps until its next material revision change, which seeds its kind's
   template. `/step #h add <text>` works on any open task, with or without steps.
2. **Owner edits** (`ObligationService`, each `require_owner_channel`, one writer transaction, the
   obligation read inside it, a compare-and-set on `expected_revision`):
   - `reschedule(ctx, obligation_id, *, due, expected_revision, now)`: any open state, reason
     `owner_rescheduled`, `update_details`, reminders re-derived.
   - `rename(ctx, obligation_id, *, title, expected_revision, now)`: one single-spaced line of 1 to
     200 characters, reason `owner_renamed`, `update_details`, reminders re-derived.
   - `wait_external(ctx, obligation_id, *, follow_up_at, expected_revision, now)`: active or
     `waiting_user` to `waiting_external`. Reason `owner_waiting`.
     - The earlier revision's derived reminders and snoozes are cancelled.
     - Pending `/remind` jobs are kept, carried to the new revision.
     - One follow-up job is written for the new revision.
   - `resume(ctx, obligation_id, *, expected_revision, now)`: `waiting_external` to active, reason
     `owner_resumed`. The follow-up is cancelled and the normal reminders are derived again; a
     snooze cancelled by `/wait` does not come back. Pending `/remind` jobs are carried.
   - A proposed, blocked, closed or cancelled task is `invalid_input` for `wait_external` and
     `resume`, with a fixed line ("accept it first" for proposed).

   `/rename` and `/due` move the revision on purpose: a new title or due is material, and the F4
   cost (pending approvals become stale, a new preparation and notice) is accepted. The revision
   split is a follow-up.
3. **Times from the owner's words.** `/due`, `/wait … until`, `/remind` and the chat actions read
   the owner's words with the resolver against the owner message's own sent time in Brussels. That
   is the reader of chat task creation (`chat_tools._resolve_owner_words`); move it to a shared
   module if both need it. `/remind` and `/wait … until` take the `snooze_target` rules (an instant,
   or a day at 08:00). `/due` stores `due_window(...)`. Only a certain reading is used.
   - The repeated hour of 25 Oct 2026 is asked, as `/snooze` asks; `CEST` or `CET` picks.
   - A skipped hour, a past moment and words the reader did not use are refused with the
     `/snooze` problem lines.
4. **The follow-up time** is `follow_up_at`, else 3 days after the command at 08:00 Brussels
   (`next_digest_time`). It is never later than the due's own reminder when the due is certain and
   earlier. The job's key carries the role `follow_up` and the revision.
   - **What a waiting task reminds (orchestrator decision).** While a task is `waiting_external`,
     the reminder worker delivers only its follow-up job and the owner's own `/remind` jobs, at the
     revision each job names. Any other reminder of that task is not delivered.
   - The follow-up notice says the task is still waiting and names `/resume #h` and `/done #h`.
     Nothing changes state by itself.
   - Normal reminders keep their `active`-only rule.
5. **`/remind`** writes one pending reminder job at the instant, keyed `remind:<obligation>:<transport
   message>`, pinned to the current revision. It cancels nothing.
   - `_derive_reminder` and `wait_external` carry it to a new revision, the way a snooze is
     carried, while the instant is ahead and before the due ends.
   - It works for `active` and `waiting_external`.
   - At most 5 pending `/remind` jobs per task. A sixth is refused with a fixed sentence and writes
     nothing.
   - No obligation event and no revision change. `/remind` is not a chat action.
   - H-3: each job is finite and derived from one owner message or one revision. Nothing
     reschedules itself.
6. **Steps** (`steps.py`):
   - `mark(ctx, obligation_id, ordinal, state, *, now)` for `done` or `skipped`: a
     compare-and-set on the step's revision; a step already in that state is a no-op reply.
   - `add(ctx, obligation_id, text, *, now)` adds a custom step.
   - The obligation's revision never moves.
   - Steps of a closed or cancelled task can still be read, not changed (`invalid_input`).
   - Steps keep no history: the row holds the latest state and `updated_at` only.
   - `_owner_engaged` treats a task as owner-engaged when it has an `owner`-origin step or any step
     not in `todo`, so the stale-suggestion sweep and the one-time tidy never cancel it.
7. **Grammar** (owner router, whole-line match, every router rule first):
   - `/due <ref> <when>`, `/rename <ref> <text>`, `/remind <ref> <when>`;
   - `/wait <ref>` and `/wait <ref> until <when>`;
   - `/resume <ref>`, only when `<ref>` starts with `#` or `obl_`. Any other token stays the
     source form `/resume <source>`.
   - `/step <ref> <n> done`, `/step <ref> <n> skip`, `/step <ref> add <text>`;
   - `/plan <ref>`.

   `<ref>` is `_TASK_REF`, `<n>` is 1 or 2 digits, and `<text>` and `<when>` are `_FREE_TEXT`. The
   handler enforces the 200- and 120-character limits.
8. **Views.**
   - `/plan` lists `n. <label> — <state>`, with "by <date>" when the due is certain and the step has
     an offset (the due day minus the offset days, on the Brussels calendar), and a progress line.
   - `/tasks` and `/why` add `2/4` when the denominator is above 0.
   - Kind labels are code text. A custom label goes through `safe_text`, and minimal replies hide
     it, as they hide titles.
9. **Chat.** `task_update` gains `reschedule`, `wait`, `resume` and `step_done`. `until` holds the
   owner's words for `reschedule` and `wait` (code derives any job from them), and a new integer
   `step` names the step. A clean turn acts.
   - A tainted turn holds the change with new `EditKind`s (`TASK_RESCHEDULE`, `TASK_WAIT`,
     `TASK_RESUME`, `TASK_STEP_DONE`), as D4.20 does for `done` and `snooze`.
   - All four are added to `TASK_KINDS` in `channel/edit_confirm.py`.
   - For the first three, `apply_edit` re-reads the obligation and fails with `stale_revision` when
     its revision moved.
   - **A held `step_done` pins the step.** `HeldEdit` carries the step's `step_id` and the step's
     own revision (new fields, covered by the digest). `apply_edit` re-reads that step and fails
     with `stale_revision` when its revision moved. The obligation's revision is not compared for a
     step.

**Acceptance behaviour** (each item maps to a test):

1. Accepting a proposed travel obligation gives five `todo` template steps in order. A bill gets
   pay and confirm; an owner-created task gets none. A proposed obligation has no steps. Accepting
   again, reopening, or a link that keeps it active adds nothing.
2. `/step #h 2 done` and `/step #h 3 skip` move one step each. The obligation's revision is
   unchanged, and an action awaiting approval for that obligation can still be approved (proof that
   no F4 cascade runs). `/why` and `/tasks` show `1/4`.
3. `/step #h add <text>` adds a numbered custom step. A 121-character or multi-line text is refused
   with a fixed line, and the 21st step is refused.
4. `/plan #h` lists every step with its number, label, state, "by <date>" where it applies, and
   progress. It never calls a model.
5. `/due #h friday 10:00`, sent Thursday 22 Oct 2026 23:30 Brussels and handled Monday 26 Oct, is read
   against the message time: Friday 23 Oct, which has passed, so it is refused. It does not become
   30 Oct.
6. DST. `/due #h 25 oct 02:30` asks which 02:30. `/due #h 25 oct 02:30 CET` stores 01:30 UTC. The old
   revision's reminders are cancelled and the new reminder is an hour before the instant, 25 Oct
   00:30 UTC (the existing `reminder_time` rule for an instant due). 25 Oct 08:00 CET (07:00 UTC)
   is the date-only case (`/due #h 25 oct`). Corrected after review: the reviewer confirmed the
   existing rule is right and the first wording of this item was wrong.
7. `/rename #h <text>` writes the title, reason `owner_renamed`, revision +1. The memory chunk of
   the old title is dropped (migration 026 trigger). A title over 200 characters is refused.
8. `/wait #h` moves active to `waiting_external` with one follow-up 3 days later at 08:00 Brussels.
   `/wait #h until monday 9:00` uses that time. A follow-up never falls after the due's own reminder.
   - The earlier revision's derived reminder and a pending snooze are cancelled by `/wait`.
   - A pending `/remind` job is kept, carried to the waiting revision.
   - `/resume #h` returns to active with normal reminders derived again: the follow-up is
     cancelled or `suppressed_stale`, the cancelled snooze does not come back, and the `/remind`
     job is carried.
9. **A waiting_external task ignores normal reminders.** With a task waiting, the worker delivers
   its follow-up and its `/remind` job, and delivers no other reminder of that task: a leftover
   normal reminder job for the waiting revision, and one for an older revision, are both
   suppressed.
10. `/remind #h tomorrow 15:00` adds one job at that instant. The revision is unchanged and the
    due-day reminder stays pending. The job survives a later `/due` (carried) while ahead and
    before the due's end. Five pending `/remind` jobs are accepted; the sixth is refused with a
    fixed sentence and writes nothing. One that has fired no longer counts.
11. **Owner-engaged.** The stale-suggestion sweep and the one-time tidy leave a task alone when it
    has a `/remind` job, an `owner`-origin step, or any step marked `done` or `skipped`. The same
    task with only `todo` template steps and no other sign of the owner is still swept.
12. **Existing tasks.** An active obligation created with no steps (made before this slice, set up
    with no template call) gains its kind's template steps at its next material revision change
    (a link or `/due`), and not before. `/step #h add <text>` works on it while it has no steps.
13. Failure, stale revision: each of `reschedule`, `rename`, `wait_external` and `resume` with an
    expected revision behind gives `stale_revision` and writes nothing.
    - A held chat edit whose task moved before the tap gives `stale_revision`.
    - A held `step_done` whose step revision moved gives `stale_revision`, even when the
      obligation's revision did not move.
    - A held `step_done` whose obligation moved but whose step did not still applies.
14. Failure, wrong owner: a reference that matches only another owner's task gives the same "not
    found" reply as a missing one. Every service method called with a `WORKER` context gives
    `permission_denied`.
15. Failure, duplicate delivery, through the router's durable replay store
    (`DurableSeenMessages`):
    - for `/step`, `/due` and `/rename`, deliver message A, then message B, then A again;
    - the replayed A changes nothing: `/step … done` stays at the revision A left, and `/due` and
      `/rename` add no revision and no event;
    - the same store also stops a replayed `/remind`, which leaves one job.
16. Failure, erasure:
    - erasing an extracted obligation's source (and `/forget chat`) turns its custom step text into
      `Source erased`, keeps the typed steps, and progress still computes;
    - an owner-created task keeps its custom step text through `/forget chat` (037's selection);
    - erasing the owner task's own event redacts it.
17. Failure, minimal replies: under `PA_TELEGRAM_MINIMAL_REPLIES`, `/plan`, `/why` and `/tasks` show
    no title and no custom label. Code labels and progress still show.
18. Failure, injected text: a source message that contains `/step #h 1 done` or `/due #h friday` is
    never a command. In a chat turn that read it, the model's `task_update` is held for a tap, and
    declining changes nothing.
19. Chat in a clean turn: `reschedule`, `wait`, `resume` and `step_done` act directly. Their time words
    are resolved by code from the message time; a model-written ISO date is resolved like any other
    words, never taken as an instant unchecked. `task_update` offers no `remind` action.
20. `/resume` collisions:
    - `/resume <connection ID>` still resumes that source;
    - `/resume #abc123` and `/resume obl_abc123…` resume the task;
    - `/resume abc123` (bare hex) is the source form.
    - A connection whose ID starts with `obl_` is not reached by `/resume`: the line is the task
      form, gets the task "not found" reply, and the connection's state is unchanged.
21. Parity: every new command is reached from Telegram and the terminal
    (`test_command_parity.py`).
22. `tasks_to_json` and `why_to_json` give the same output as before for a fixture task that has
    steps.

**Check commands:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright ; uv run pyright --pythonplatform Windows
uv run pytest tests/unit tests/policy tests/contract -q
uv run pytest tests/integration -q -k "obligation or steps or owner_command or owner_router or command_parity or chat_edits or chat_tools or reminder or snooze or stale or erasure or forget or migration_038"
uv run pytest tests/unit/test_traceability.py -q
uv run pytest tests/integration -q   # once, before reporting (shared views and reminders)
```

**Evidence required:** test names per item, real output tails with exit codes, and the list of
files changed. Also say whether `task_update`'s schema changed, because the integration owner then
runs `tests/local/test_chat_local.py` three times before the merge.

**Out of scope / follow-ups:** F4 (the revision split; with DR1); a step history; recurrence;
dependencies and the `blocked` state; a source message that moves a date; steps closed by code from
preparation evidence; a migration backfill of template steps (orchestrator decision: none); a chat
`remind` action; the planner and the orchestrator (TV2-b); anything in the app.

## Implementer report

- Slice / branch / base → head commit: TV2-a, `slice/tv2a-task-edits-and-steps`, `23cee0a` → the branch head (one commit, `TV2-a: ...`).
- Files changed:
  - New `src/pa/obligations/steps.py`: templates, `StepService` (`mark`, `mark_pinned`, `add`), plan entries.
  - `obligations/service.py` (four edits, seeding in `_derive_reminder`, carry of `/remind` and the follow-up, `_owner_engaged`), `obligations/reminders.py` (`add_reminder`, `follow_up_time`, `due_target`, shared owner-words reader).
  - `channel/owner_router.py`, `commands.py`, `notifications.py`, `edit_confirm.py`, `result_lines.py`, `owner_text.py`, `inbound.py`; `agents/chat_tools.py`; `cli/session.py`, `program.py`, `views.py`.
  - Outside the list, needed by parity and the screens: `cli/voice.py`, `cli/parser.py`, `cli/screens.py`. No `telegram.py` change: `/plan` opens with the `/why` mark, so the existing minimal filter hides the owner's step text. `tap_handler.py` needed none.
  - Test files: six new (service, commands, waiting reminders, chat edits, views, due target); `test_command_parity.py` and `test_chat_budgets.py` extended; expectations moved by the new command names in `test_cli_screens.py` (`HELP_80`), `test_cli_prompt.py`, `test_cli_voice.py`, `tests/contract/test_telegram_channel.py`, and six snapshots in `tests/snapshots/cli/` (`UPDATE_SNAPSHOTS=1`).
  - `traceability.toml`: `TV2-a` only.
- Contracts consumed / changes requested: consumed the frozen contract unchanged; no change to core, migrations, `uv.lock` or action policy; none requested.
- `task_update` schema changed: yes. Four actions in the enum, no new parameter (the step number rides in `until`). Core schemas 1,967 → 2,000 of 2,000 (+33); skill-read room 747 → 714 (floor 700). A separate `step` integer measured +51 and does not fit. Rerun `tests/local/test_chat_local.py` three times before merge.
- Commands run: ruff check, ruff format --check, pyright and `pyright --pythonplatform Windows` exit 0 (0 errors). `pytest tests/unit tests/policy tests/contract`: 11 failed, 7,952 passed, 152 skipped, exit 1; the 11 are the known Playwright timeouts (8 workflow replay, 1 browser boundaries, 1 workflow boundaries, 1 probes). The brief's `-k` integration set: 1 failed, 798 passed, 1 skipped, exit 1; the one failure, `test_ask_john.py::test_forget_chat_cancels_and_redacts_an_answer_that_was_not_sent_yet`, fails identically on base `23cee0a` (checked in a scratch worktree). The full `tests/integration` run was started and stopped by the pause at 17% with one early failure (not identified); it did not finish, so it is not verified. `test_traceability.py`: 3 passed.
- Acceptance evidence (item → test, in `test_task_edits_service.py` unless noted): 1 `test_accepting_a_proposed_travel_task_seeds...`, `..._bill_gets_pay...`, `test_a_link_that_keeps...`, `test_a_reopen_to_active...`; 2 `test_marking_a_step_moves_that_step_only...` and, in `test_task_edit_commands.py`, `test_step_commands_move_one_step_each...`; 3 `test_a_custom_step_is_added...`; 4 `test_plan_lists_every_step...`, `test_plan_calls_no_model...`; 5 `test_due_is_read_against_the_messages_own_time...`; 6 `test_the_repeated_hour_is_asked...`, `test_a_day_due_on_the_day_the_clocks_change...`; 7 `test_rename_*`, `test_rename_drops_the_memory_entry...`; 8 `test_wait_*`, `test_wait_keeps_a_remind_job...`; 9 `test_task_waiting_reminders.py`; 10 `test_remind_*`, `test_five_pending_remind_jobs...`; 11 the three `_swept`/engaged tests; 12 `test_an_active_task_made_without_steps...`; 13 `test_the_three_fenced_edits...`, `test_a_held_*` in `test_chat_task_edits.py`; 14 `test_every_service_method_refuses_a_worker...`, `test_another_owners_task_gets_the_same_reply...`; 15 `test_a_replayed_message_changes_nothing...`; 16 the three erasure tests; 17 `test_minimal_replies_hide...`; 18 `test_a_source_message_with_a_command_in_it...`, `test_injected_text_makes_the_model_ask...`; 19 `test_reschedule_wait_resume_and_step_done_act_directly...`, `test_a_model_written_iso_date...`, `test_task_update_gains_four_actions...`; 20 the `/resume` tests; 21 `test_command_parity.py` (due, rename, remind, wait, step, plan, task-form resume); 22 `test_the_json_of_a_task_with_steps_is_what_it_was`.
- Failure cases covered / not covered: all the brief names are covered. Mutation checks (change removed, test run, change restored): a waiting task delivering every reminder, owner steps not engaging the owner, templates not seeded, `/due` read against the handling time and a step change moving the task's revision each make a test fail; ignoring the held step's revision was masked by the repository's own compare-and-set, so `test_a_held_step_done_is_stale_even_when_the_step_was_ticked_meanwhile` was added.
- Limitations, assumptions, open questions:
  - Acceptance 6 says the new due-day reminder is 25 Oct 08:00 CET (07:00 UTC). For an instant due (02:30 CET) the existing `reminder_time` rule reminds an hour before it (00:30 UTC); 07:00 UTC is what a day due (`/due #h 25 oct`) gives. Both are tested; I kept the existing rule.
  - The step number rides in `until`; no model-facing text teaches it (`john.agent.md` is out of paths) and the 4B model's use of the new actions is unmeasured.
  - `/due` or `/rename` to the same value is a no-op reply, not a new revision. `/step add` is allowed on a proposed task, as the brief says "any open task".
  - A bare `/due` and the other new words get the generic refusal (no bare-command guidance); Telegram's menu was not extended.
  - A `/remind` job of a waiting task shows no "later" button.

**Review fixes.** After the slice and security reviews approved `0d2ef1c`: (1) `reschedule` refuses a due that is already over (`invalid_input`, "that time has passed"), so a held reschedule tapped late writes nothing; (2) a follow-up is never put in a reminders digest, it is sent on its own with its "Still waiting?, /resume, /done" wording; (3) chat `step_done` on a step already done adds no "Step done" line; (4) a held or applied `step_done` line names the step (code words for a typed step, the owner's own one line for a custom one); (5) in a clean turn the owner's own one certain time wins over the model's `until` for `reschedule` and `wait`, through `owner_time` as `task_create` does; (6) acceptance 6 corrected above. Deferred, recorded by the coordinator: a "later" button for a waiting task's `/remind`; bare-command guidance and the Telegram menu for the new commands; `/resume` restoring `active` rather than the earlier state.

## Review

- Verdict: approve · changes required · blocked
- Findings (severity, file:line, failure scenario, fix):
- Verified vs assumed:

## Integration (orchestrator)

- Merged as commit:
- Checks on the integrated commit:
- Ledger updated (`docs/delivery/status.md`): human minutes, AI elapsed, GPU time, provider waits
