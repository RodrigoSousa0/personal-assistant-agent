# Slice TV2-a — task edits and steps

## Brief

| Field | Value |
|---|---|
| Package / tasks | [AD-37](../decisions/AD-37-tasks-v2-and-visible-agents.md) sections 1 and 2 (teacher notes: "the tasks system is too simple"). Deep review 18 Nov section 4.1: F17 (title and due never change), F18 (a timed due is reminded only at 08:00), `waiting_external` never entered. Proposals T2 (first half), T3, T4, T7 |
| Human owner / reviewer | Rodrigo; three-layer review (blind, edge, acceptance) plus security review (owner commands, chat tools, erasure) |
| Base commit | `b596087` (`contract/tasks-v2`, the AD-37 contract on `integration/teacher-improvements` at `6e07f2d`) |
| Branch | `slice/tv2a-task-edits-and-steps` |
| Mode | fixture only. No live account, no model call, no GPU |

**Start condition.** This slice edits files that the four DR1 slices own while they run:
`src/pa/obligations/service.py`, `src/pa/channel/commands.py`, `src/pa/agents/chat_tools.py`,
`src/pa/channel/edit_confirm.py`, `src/pa/channel/notifications.py` and `src/pa/channel/inbound.py`.
It starts only after DR1a to DR1d are merged into `integration/teacher-improvements`. The orchestrator
then merges the contract commit there and cuts this branch from that integrated tip, and it records
that tip here as the effective base. Line numbers below are from `6e07f2d` and will move.

**Goal (one sentence):** the owner can see and tick off a task's steps, add their own, change its
due and title, park it as waiting for someone else and bring it back, and set one exact reminder,
from Telegram, the terminal and chat. Every change is typed, fenced by a revision and consistent with
the task's reminders.

**Allowed paths:**

- `src/pa/obligations/steps.py` (new): kind templates, the owner's step service, code labels per
  kind, the plan and progress rendering inputs.
- `src/pa/obligations/service.py`: four owner edits (reschedule, rename, wait, resume). Template
  steps are seeded on every path to `active`. The follow-up reminder is derived. `_owner_engaged`
  counts `/remind` jobs.
- `src/pa/obligations/reminders.py`: `/remind` (an added one-shot job) and its carry across
  revisions; the follow-up time.
- `src/pa/channel/owner_router.py`: the grammar and the decision kinds of section 2 of AD-37.
- `src/pa/channel/commands.py`: the handlers, plus progress in `/tasks` and `/why`.
- `src/pa/channel/notifications.py`: delivering a follow-up of a `waiting_external` obligation, and
  its notice.
- `src/pa/channel/edit_confirm.py` and `src/pa/channel/tap_handler.py`: new `EditKind`s and their
  apply.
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
  `waiting_external` already exist. `ObligationLinkCommand.owner_authored` comes from DR1a.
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
   transaction on every path that leaves an obligation `active`:
   - `create_or_link_in` creating it active;
   - `plan_link` moving it from proposed to active;
   - a reopen to active;
   - `decide_proposed` accept;
   - `create_owner_authored`;
   - `resume`.

   Seeding is idempotent, because the repository adds a kind only once.
2. **Owner edits** (`ObligationService`, each `require_owner_channel`, one writer transaction, the
   obligation read inside it, a compare-and-set on `expected_revision`):
   - `reschedule(ctx, obligation_id, *, due, expected_revision, now)`: any open state, reason
     `owner_rescheduled`, `update_details`, reminders re-derived.
   - `rename(ctx, obligation_id, *, title, expected_revision, now)`: one single-spaced line of 1 to
     200 characters, reason `owner_renamed`, `update_details`, reminders re-derived.
   - `wait_external(ctx, obligation_id, *, follow_up_at, expected_revision, now)`: active or
     `waiting_user` to `waiting_external`. Reason `owner_waiting`. Older reminders are cancelled
     and one follow-up job is written for the new revision.
   - `resume(ctx, obligation_id, *, expected_revision, now)`: `waiting_external` to active, reason
     `owner_resumed`, the active reminders derived. A proposed, blocked, closed or cancelled task
     is `invalid_input` with a fixed line ("accept it first" for proposed).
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
   - The reminder worker delivers it only while the obligation is `waiting_external` at that
     revision. Its notice says the task is still waiting and names `/resume #h` and `/done #h`.
   - Normal reminders keep their `active`-only rule.
5. **`/remind`** writes one pending reminder job at the instant, keyed `remind:<obligation>:<transport
   message>`, pinned to the current revision. It cancels nothing.
   - `_derive_reminder` carries it to a new revision, the way it carries a snooze, while the
     instant is ahead and before the due ends.
   - It works for `active` and `waiting_external`.
   - No obligation event and no revision change.
6. **Steps** (`steps.py`):
   - `mark(ctx, obligation_id, ordinal, state, *, now)` for `done` or `skipped`: a
     compare-and-set on the step's revision; a step already in that state is a no-op reply.
   - `add(ctx, obligation_id, text, *, now)` adds a custom step.
   - The obligation's revision never moves.
   - Steps of a closed or cancelled task can still be read, not changed (`invalid_input`).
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
   owner's words for `reschedule` and `wait`, and a new integer `step` names the step. A clean turn
   acts. A tainted turn holds the change with new `EditKind`s (`TASK_RESCHEDULE`, `TASK_WAIT`,
   `TASK_RESUME`, `TASK_STEP_DONE`), as D4.20 does for `done` and `snooze`; `apply_edit` re-reads
   the target and fails with `stale_revision` when it moved.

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
   revision's reminders are cancelled and the new due-day reminder is 25 Oct 08:00 CET (07:00 UTC).
7. `/rename #h <text>` writes the title, reason `owner_renamed`, revision +1. The memory chunk of
   the old title is dropped (migration 026 trigger). A title over 200 characters is refused.
8. `/wait #h` moves active to `waiting_external` with one follow-up 3 days later at 08:00 Brussels.
   `/wait #h until monday 9:00` uses that time. A follow-up never falls after the due's own reminder.
   The worker delivers the follow-up and no ordinary reminder. `/resume #h` returns to active with
   normal reminders, and the old follow-up is `suppressed_stale`.
9. `/remind #h tomorrow 15:00` adds one job at that instant. The revision is unchanged and the
   due-day reminder stays pending. The job survives a later `/due` (carried) while ahead and before
   the due's end. The stale-suggestion sweep treats the task as owner-engaged.
10. Failure, stale revision: each of `reschedule`, `rename`, `wait_external` and `resume` with an
    expected revision behind gives `stale_revision` and writes nothing. A held chat edit whose task
    moved before the tap gives `stale_revision`, and so does a step whose revision moved.
11. Failure, wrong owner: a reference that matches only another owner's task gives the same "not
    found" reply as a missing one. Every service method called with a `WORKER` context gives
    `permission_denied`.
12. Failure, duplicate delivery: the same transport message delivered twice changes nothing the
    second time, for every command. `/remind` leaves one job; `/step … done` stays at revision 2.
13. Failure, erasure:
    - erasing an extracted obligation's source (and `/forget chat`) turns its custom step text into
      `Source erased`, keeps the typed steps, and progress still computes;
    - an owner-created task keeps its custom step text through `/forget chat` (037's selection);
    - erasing the owner task's own event redacts it.
14. Failure, minimal replies: under `PA_TELEGRAM_MINIMAL_REPLIES`, `/plan`, `/why` and `/tasks` show
    no title and no custom label. Code labels and progress still show.
15. Failure, injected text: a source message that contains `/step #h 1 done` or `/due #h friday` is
    never a command. In a chat turn that read it, the model's `task_update` is held for a tap, and
    declining changes nothing.
16. Chat in a clean turn: `reschedule`, `wait`, `resume` and `step_done` act directly. Their time words
    are resolved by code from the message time; a model-written ISO date is resolved like any other
    words, never taken as an instant unchecked.
17. `/resume gmail` still resumes the source. `/resume #abc123` resumes the task. `/resume abc123`
    (bare hex) is the source form.
18. Parity: every new command is reached from Telegram and the terminal
    (`test_command_parity.py`).
19. `tasks_to_json` and `why_to_json` give the same output as before for a fixture task that has
    steps.

**Check commands:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright ; uv run pyright --pythonplatform Windows
uv run pytest tests/unit tests/policy tests/contract -q
uv run pytest tests/integration -q -k "obligation or steps or owner_command or owner_router or command_parity or chat_edits or chat_tools or reminder or snooze or erasure or forget or migration_038"
uv run pytest tests/integration -q   # once, before reporting (shared views and reminders)
```

**Evidence required:** test names per item, real output tails with exit codes, and the list of
files changed. Also say whether `task_update`'s schema changed, because the integration owner then
runs `tests/local/test_chat_local.py` three times before the merge.

**Out of scope / follow-ups:** F4 (the revision split; with DR1); recurrence; dependencies and the
`blocked` state; a source message that moves a date; steps closed by code from preparation evidence;
the planner and the orchestrator (TV2-b); anything in the app.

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
- Ledger updated (`docs/delivery/status.md`): human minutes, AI elapsed, GPU time, provider waits
