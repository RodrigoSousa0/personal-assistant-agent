# AD-37: Tasks v2 (steps, owner edits, waiting) and visible agents (a planner role, code routing)

- **Status:** adopted by Rodrigo on 24 November 2026 (his instruction to implement the teacher-note
  improvements); the design below is the orchestrator's, built in slices TV2-a and TV2-b on
  `integration/teacher-improvements`.
- **Owner request, in Rodrigo's words (24 Nov):** "implement all the improvements from the teacher
  notes". The two teacher remarks this record answers: "the tasks system is too simple" and "maybe
  add multi agents".
- **Background:** the deep review of 18 November, section 4.1 (F4, F6, F17, F18, two dead states,
  `next_action` never written), and the proposals of the same day, sections 2 (P0.3, P1) and 3 (T2,
  T3, T4, T7): `docs/delivery/deep-review-2026-11-18.md` and
  `docs/delivery/teacher-feedback-proposals-2026-11-18.md`. Both were committed on
  `integration/teacher-improvements` at `32feaa0`, after this record's base `6e07f2d`.
- **Amends:**
  - Proposals T3. Step states are `todo`, `done` and `skipped` (not also `doing` and `blocked`). The
    planner adds at most six typed steps per obligation revision directly, with no owner accept tap.
    Per-step evidence, per-step receipts and `depends_on` are not built.
  - Proposals P1. The planner's output has no `slot` field.
  - The evaluation's role set: the orchestrator role goes (section 4).
  - `SpecialistTrace.orchestrator_calls` stays a core field and is written 0 from TV2-b on.
- **Unchanged:**
  - Action policy, the effects gateway, the exact one-use approval, owner identity from a trusted
    transport.
  - H-3: no standing schedule. Every reminder here is one finite job derived from one revision or
    from one owner message.
  - Model output is untrusted data. No model-facing capability writes text into a step, creates a
    job or schedule, or changes an obligation's state.
  - The episode budget (8 calls, 120 s, 2 repairs), the 6,144-token input cap, no hosted fallback.
  - An obligation closes only on its kind's closure predicate or the owner's `/done`. A step never
    closes one.
  - `OBLIGATION_TRANSITIONS`. Active to `waiting_external` and back (and `waiting_user` to
    `waiting_external`) were always in the table and were never used; no transition is added.
  - The revision rule of `plan_link` (F4) and everything else in section 5.

## 1. Steps

### 1.1 Table `obligation_steps` (migration 038)

| Column | Meaning |
|---|---|
| `step_id`, `owner_id`, `obligation_id` | identity; `(owner_id, obligation_id)` references `obligations`, `ON DELETE CASCADE` |
| `ordinal` | 1 to 20, unique per obligation, assigned by the repository (next free number); it is the number the owner types in `/step #h <n>` and is never reused |
| `kind` | `check_calendar`, `research`, `decide`, `book`, `pay`, `submit`, `reply`, `confirm`, `custom`; one step per kind per obligation except `custom` (partial unique index) |
| `label` | only a `custom` step has one: the owner's text, one single-spaced line of 1 to 120 characters; every other kind's words are rendered by code from the kind |
| `due_offset_days` | optional, -60 to 0: days before the obligation's due (0 is the due day). Stored relative, so `/due` moves every step with it |
| `state` | `todo`, `done`, `skipped` |
| `origin` | `template`, `planner`, `owner`; a `custom` step is always `owner` (checked in SQL and in the record) |
| `obligation_revision` | the obligation's revision when the step was added |
| `revision` | the step's own compare-and-set counter |
| `created_at`, `updated_at` | aware UTC, stored as fixed-width text |

`due_offset_days` and `obligation_revision` are not in the brief's column list: the first is where the
planner's offsets go, the second records which revision a planner or template step belongs to.

### 1.2 Where steps come from

1. **The kind template, when an obligation becomes active.** That is every path that ends in
   `active`: created active, linked from proposed to active, accepted, reopened to active,
   created by the owner. Applying the template again adds nothing (one step per kind).

   | Kind | Template steps (no offsets: a guessed date is worse than none) |
   |---|---|
   | travel | check_calendar, research, decide, book, confirm |
   | bill | pay, confirm |
   | deadline | submit, confirm |
   | meeting | check_calendar, reply |
   | other | none |

2. **The planner role** (section 3): at most six typed steps per obligation revision, kinds and
   offsets only. Kinds the obligation already has, in any state, are dropped, so a step the owner
   skipped is not planned again.
3. **The owner:** a `custom` step in their own words (`/step #h add <text>`).

The repository (`pa.db.obligation_steps.StepRepository`) holds the data rules (one per kind, the
20-step cap, six per plan, text only in an owner step), so both callers get them by construction.

### 1.3 Progress and changes

- Progress is done / (total - skipped), shown as `2/4` in `/tasks`, `/why` and `/plan` when the
  denominator is above 0 (`step_progress` in `pa.core.models`).
- A step changes by a compare-and-set on its own `revision`. A command delivered twice finds the
  step already in that state and changes nothing.
- **A step change does not move the obligation's revision and writes no obligation event.** An
  obligation revision cancels pending approvals (`stale_revision`), re-derives reminders, starts a
  new preparation with model calls and sends a new "prepared" notice (deep review F4). Ticking off a
  step must cost none of that. The step row (`state`, `revision`, `updated_at`) is its record.
- A step never creates a job, a schedule, an effect or an approval, and its state never closes the
  obligation.

### 1.4 Erasure

The obligation's own erasure path is kept: the obligation row stays and its derived text is
redacted. The trigger `erase_obligation_step_labels` (038) redacts every `custom` label to
`Source erased`, the words 010 leaves in the title. It acts on exactly the obligations whose title is
redacted: the selection of 037's `erase_obligation_and_run_text`. That is the erased event's chat
except an obligation the owner created, plus any obligation that cites the erased event. It runs in
the same erasure transaction. Typed steps hold no text and stay. Like the title, the redaction moves
no revision, and `obligation_redactions` already records it. A test pins the two selections as
equal.

## 2. Owner edits

Every command below works only from the owner's own channel (Telegram control chat or the
terminal), names the task by `#h` or `obl_…`, and reads and writes in one writer transaction. Its
reply is code-rendered and language-neutral, with titles and custom labels hidden under minimal
replies. A replay of the same transport message changes nothing.

| Command | Effect | State | Event reason | Obligation revision | Reminders |
|---|---|---|---|---|---|
| `/due #h <when>` | new due from the owner's words, read by the temporal resolver against the owner message's own time (the reader `/snooze` and chat task creation use), never by a model; only a certain reading; "by friday" sets the end | any open state | `owner_rescheduled` | +1 (`ObligationRepository.update_details`) | re-derived for the new revision |
| `/rename #h <text>` | new title, one line, 1 to 200 characters, the owner's words | any open state | `owner_renamed` | +1 (`update_details`) | re-derived |
| `/wait #h [until <when>]` | waiting for someone else | active or waiting_user → waiting_external | `owner_waiting` | +1 | older ones cancelled; one follow-up reminder for this revision: at `<when>` (an instant, or a day at the 08:00 digest hour), else 3 days later at 08:00 Brussels, and never later than the due's own reminder when the due is certain and earlier |
| `/resume #h` | back to active | waiting_external → active | `owner_resumed` | +1 | the active reminders derived again |
| `/remind #h <when>` | one more reminder at exactly that time (an instant, or a day at 08:00) | active or waiting_external, unchanged | none | unchanged | one job keyed by the owner's message; it cancels nothing and is carried to a later revision while it is still ahead and before the due ends |
| `/step #h <n> done` / `skip` | one step's state | unchanged | none | unchanged | none |
| `/step #h add <text>` | the owner's custom step | unchanged | none | unchanged | none |
| `/plan #h` | read: numbered steps, state, code label or owner text, "by <date>" when the due is certain and the step has an offset, progress | — | — | — | — |

- **Why `/remind` and `/step` write no obligation event.** `obligation_events` holds one row per
  obligation revision (primary key `(obligation_id, revision)`), so an event needs a new revision,
  and a new revision cancels approvals and re-runs the preparation (F4). `/snooze` already moves a
  reminder without a revision for the same reason; `/remind` follows it. `_owner_engaged` must count
  `/remind` jobs as it counts snoozes.
- **The follow-up reminder is H-3 compliant:** it is one job derived from the `owner_waiting`
  revision. When it fires, the notice asks whether the task is still waiting and names `/resume`
  and `/done`. Nothing changes state by itself. The reminder worker today delivers only reminders of
  `active` obligations. It learns to deliver a follow-up of a `waiting_external` obligation at the
  revision the job names.
- **`/resume` collides with `/resume <source>`.** The task form needs a leading `#` or `obl_`.
  Every other token keeps meaning a source, as today.
- **In chat**, `task_update` gains `reschedule`, `wait`, `resume` and `step_done` (with a step
  number). Their words about time are read by the same resolver from the owner message's time. In a
  tainted turn they are held for one owner tap, exactly as D4.20 holds `done` and `snooze`
  (`HeldEdit`, new `EditKind`s). The tap re-reads the revision and fails with `stale_revision` when
  the task moved.

## 3. The planner role

- **Card.** `RoleName.PLANNER`, a tool-free template `src/pa/agents/templates/planner.agent.md`
  whose content hash is the `prompt_version`. Thinking off, `NativeOutput(TaskPlan)`, retries 0,
  `max_output_tokens` 384, request limit 1, no tools.
- **When.** After a preparation of an active obligation revision has succeeded (fresh or replayed),
  inside the supervisor's model lock, in the same episode as that preparation (key
  `prep-<obligation>-r<revision>-a<attempt>`). Only when the episode still has a call and time.
- **One call per obligation revision.** A run row (stage `plan`, key `plan-<obligation>-r<revision>`)
  is written whatever the outcome. Any later pass that finds it does not call again. A failure is a
  typed run, never retried, and the preparation's notice is still sent.
- **Input**, code-rendered lines only:
  - the kind, the state, the due's precision and days to the due, counted by code in Brussels;
  - the tentative flag and the closure predicate;
  - the preparation's domain and status;
  - the predicate names in the result's `known` lines, which code builds as `<predicate>:
    supported`. Never its `unknown` list: that list mixes in the specialist's own words;
  - the number of observed offers;
  - the existing steps: number, kind, state, origin.

  Never the title, a quote, source text, the specialist's prose (`next_step`, its `unknown` list) or
  an owner's custom label: each of those can carry third-party words. The full request is counted
  against the 6,144-token cap before the call.
- **Output.** `TaskPlan{steps: ≤ 6 × {kind: every StepKind but custom, due_offset_days: -60..0 or
  null}}` (`pa.core.models`). Code validates it, re-reads the obligation in one short transaction,
  drops the plan if the revision moved, and appends the rest as `planner` steps
  (`StepRepository.append_typed`).
- **Budget.** With the orchestrator gone (section 4), a preparation uses at most the specialist's 6
  calls. The planner's one call fits in the same 8-call episode.
- **Hosted provider (AD-34).** `TaskPlan` joins the hosted schema and role parity tests. The
  evaluation does not run the planner (section 4), so its local-only rule is untouched.

## 4. Code routing replaces the ceremonial orchestrator

- **Today.** `NextStepService._execute` runs an orchestrator agent whose only tool is
  `ask_specialist`. Code forces that call (`required_tools`, `agents/runtime.py:1075`) and discards
  the orchestrator's text (`:1136`). That is 2 of the 8 calls of every preparation for a decision
  code already made.
- **Change.** The preparation runs the specialist agent directly, inside the pinned MCP toolset.
  The specialist's own forced reads stay. Removed: the `ORCHESTRATOR` role card, `RoleName.ORCHESTRATOR`,
  `_ORCHESTRATOR`, the outer `ChargedRoleModel` and the `ask_specialist` tool. Kept:
  `SpecialistTrace.orchestrator_calls`. Stored publications replay through
  `SpecialistPublication.model_validate_json` with `extra="forbid"`, so removing the field would make
  every stored one invalid. New runs write 0.
- **Evaluation impact** (`src/pa/evaluation/`):
  - `runner._stage_of` and `STAGE_ORCHESTRATOR`: no request carries `ask_specialist` any more, so
    the provenance stages are `triage` and `specialist`. Stage names are free text, and nothing
    stored names a stage set.
  - `sut_freeze.EVALUATION_ROLES` drops `orchestrator`, and `current_sut_freeze` stops importing
    `_ORCHESTRATOR`.
  - `SUT_FREEZE_SCHEMA` becomes 2. A schema-1 freeze names the orchestrator's prompt hash and
    already fails validation against the new role set; the version says why.
  - The conditions C0 and B0 to B3 are unchanged. What each condition admits is built before the
    specialist runs. A preparation can spend at most 6 calls instead of 8.
  - No evaluation result exists yet (the experiment has never run), so no reported number changes.
  - The fixture gates change: the "separate specialist" checks in `ops/d5_fixture.py` and
    `ops/g_fixture.py` test `specialist_calls > 0` alone.
- **What the teachers see.** The pipeline is a set of single-purpose roles over a shared ledger,
  routed by code: triage, digest, specialist, planner, plus chat and the background learners. The one
  role that decided nothing is gone, and a role with a real, typed decision takes its calls. Each
  planner call is an episode with its own run row, so every agents view and `john status` count can
  show it.

## 5. Out of scope

- The revision split between evidence appends and material changes (deep review F4). It is handled
  with the DR1 fixes and needs Rodrigo's decision. Until then a linked message still bumps the
  revision, which also means one more planner call per such revision (inside the same preparation
  episode).
- Recurrence: it needs an owner decision under H-3.
- Dependencies between tasks (`blocked_by`) and the dead `blocked` state.
- A source message that moves a date becoming a proposed change (T2's second half).
- Steps closed by code from preparation evidence (calendar read, offers seen). This is a small
  follow-up worth doing for the demo.
- Priority, areas, projects, defer dates, estimates and time blocks (T6, T9 to T11).
- Anything in the app (AD-36, on `integration/john-app`). A later APP slice shows steps, together
  with an orchestrator change to `docs/slices/APP-api-v1.md`. TV2-a must not change `tasks_to_json`
  or `why_to_json`.

## 6. Migration numbering

On `integration/teacher-improvements`, **037 is DR1a's owner-task trigger fix**
(`037_owner_tasks_survive_chat_erasure.sql`, already integrated), and **the steps are 038**. 038's
trigger copies 037's obligation selection. Any later migration that changes that selection (in the
three triggers 037 recreated) must recreate `erase_obligation_step_labels` in the same migration;
`tests/integration/test_migration_038.py` fails otherwise.

## 7. Slices

| Slice | What | Depends on |
|---|---|---|
| contract (orchestrator) | this record; migration 038; `StepKind`, `StepState`, `StepOrigin`, `ObligationStep`, `PlannedStep`, `TaskPlan`, `step_progress`, `StepId`; `StepRepository`; `ObligationRepository.update_details` | DR1a's 037 |
| TV2-a | service methods for steps and owner edits, the commands of section 2, kind templates, progress in `/why` and `/tasks`, chat `task_update` actions with D4.20 holds, waiting follow-ups | contract, and the DR1 slices merged (shared files) |
| TV2-b | the planner role and its wiring after preparation; the orchestrator replaced by code, with the evaluation changes of section 4 | contract, and the DR1 slices merged |

TV2-a and TV2-b share no file. Both may run in parallel once DR1 is merged.

## 8. Evidence a slice must give

- Offline tests only; `FunctionModel` or `TestModel` for the planner; no GPU run from a slice.
- The failure cases of each brief: 25 Oct 2026 (the repeated hour) for every time an owner types,
  stale revision, wrong owner, duplicate delivery, erasure, minimal replies, injected text in a
  title or quote never reaching the planner.
- After any change to a chat tool description or schema (TV2-a's `task_update`), the integration
  owner reruns `tests/local/test_chat_local.py` three times on the laptop before the merge
  (`docs/agents/lessons.md`, 8 Nov).
- After TV2-b, the integration owner runs `pytest -m local_model` for the preparation and the planner
  once on the laptop, when Rodrigo allows the GPU.

## 9. Choices made while drafting, for review

1. A step change and `/remind` do not move the obligation's revision and write no obligation event
   (section 2). The brief asked that every edit write an `owner_` event.
2. `/step #h add <text>` is added: the brief lets the owner add a custom step but names no command
   for it.
3. `/plan #h` is a read and never calls the planner.
4. Template steps have no offsets. The `other` kind has no template steps.
5. Two columns were added beyond the brief: `due_offset_days` and `obligation_revision`.
6. `ObligationRepository.update_details` is part of the contract, so TV2-a never edits `pa.db`.
7. The planner never sees the title, because an extracted title is model text written from
   third-party messages.
8. `SUT_FREEZE_SCHEMA` goes to 2, and `orchestrator_calls` stays in core.
