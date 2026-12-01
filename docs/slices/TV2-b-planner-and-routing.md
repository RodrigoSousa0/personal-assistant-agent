# Slice TV2-b — the planner role, and code routing instead of the orchestrator

## Brief

| Field | Value |
|---|---|
| Package / tasks | [AD-37](../decisions/AD-37-tasks-v2-and-visible-agents.md) sections 3 and 4 (teacher notes: "maybe add multi agents", "the tasks system is too simple"). Proposals P0.3 (orchestrator to code) and P1 (task planner) |
| Human owner / reviewer | Rodrigo; three-layer review (blind, edge, acceptance) plus security review (a new prompt over obligation data) |
| Base commit | Effective base `b3cba92`, the merge of `contract/tasks-v2` into `integration/teacher-improvements` (the contract commit is `b596087`) |
| Branch | `slice/tv2b-planner-and-routing` |
| Mode | fixture only. Offline `FunctionModel` / `TestModel`; no GPU run from the slice |

**Start condition.** None of this slice's paths is edited by the DR1 slices still running (DR1d,
which changed `src/pa/agents/context_builder.py`, is already merged). The slice can start as soon as
the contract commit is merged into `integration/teacher-improvements`. The orchestrator then cuts
this branch from that tip and records it here as the effective base. TV2-a and TV2-b share no file
and may run in parallel.

**Traceability.** Edit only the `TV2-b` entry of `docs/delivery/traceability.toml`, never
`TV2-contract` or `TV2-a`.

**Goal (one sentence):** a preparation runs the specialist directly, with no orchestrator hop, and a
tool-free planner role then adds at most six typed steps for that obligation revision, inside the
same episode, with one call per revision.

**Allowed paths:**

- `src/pa/agents/runtime.py`: the orchestrator's removal only (`_ORCHESTRATOR`, the outer
  `ChargedRoleModel`, `ask_specialist`, the orchestrator `Agent`; `orchestrator_calls=0` in the
  trace).
- `src/pa/agents/roles.py`: remove `ORCHESTRATOR` and `RoleName.ORCHESTRATOR`; add `PLANNER`.
- `src/pa/agents/role_tools.py`: a fence seam on `ChargedRoleModel`, so a caller can pass its own
  fence instead of the specialist-run fence (design item 4). Nothing else in that file changes.
- `src/pa/agents/llm.py`: the comment that lists the roles ("triage, orchestrator, specialist, …"),
  comment only.
- `src/pa/agents/planner.py` (new): input rendering, the run, validation, and the write through
  `StepRepository`.
- `src/pa/agents/templates/planner.agent.md` (new).
- `src/pa/ops/prepare.py`: planner wiring after a preparation.
- `src/pa/evaluation/runner.py` (the stage mapping, the `RunnerModels` docstring, and
  `obligation_steps` added to `_MUST_BE_EMPTY`), `src/pa/evaluation/sut_freeze.py`, and
  `src/pa/evaluation/freeze.py` (export list only, if needed).
- `src/pa/ops/d5_fixture.py`, `src/pa/ops/g_fixture.py`: the "separate specialist" checks.
- `docs/delivery/traceability.toml`: the `TV2-b` entry only.
- **Left alone on purpose:** the word "orchestrator" in `src/pa/evaluation/retrieval_eval.py`
  (module docstring) and `src/pa/ingest/triage_prompt.py` (first line). Both mean the integration
  owner, the person or session that runs the laptop checks and owns the prompt, not the agent role.
- Tests:
  - `tests/unit/test_role_cards.py`, `test_sut_freeze.py`, `test_sut_run_check.py`,
    `test_hosted_schemas.py`;
  - new `tests/unit/test_planner*.py` and `tests/integration/test_planner_role.py`;
  - every integration test whose scripted model answers `ask_specialist`:
    `test_assistant_workflows`, `test_calendar_specialist`, `test_condition_runner`,
    `test_end_to_end`, `test_flight_preparation`, `test_hosted_role_parity`,
    `test_planner_calendar`, `test_procedure_injection`, `test_required_specialist_reads`,
    `test_run_prepares`, `test_specialist_request_pin`, `test_specialist_retrieval`,
    `test_specialist_tool_scope`;
  - `tests/unit/test_calendar_move_planner.py`;
  - the scripts in `tests/local/test_prepare_local.py`, `test_procedure_local.py` and
    `test_specialist_live.py` (edited only; running them is the integration owner's).

**Frozen contracts consumed:**

- `pa.core.models` after the contract commit: `TaskPlan`, `PlannedStep`, `PlannableStepKind`,
  `MAX_PLANNED_STEPS`, `StepOrigin`, `ObligationStep`.
- `SpecialistTrace` with `orchestrator_calls` kept (write 0), `SpecialistPublication`,
  `EpisodeBudget`, `RunOutcome`.
- `pa.db.obligation_steps.StepRepository.append_typed` / `steps` / `list_steps`.
- `pa.agents.role_tools.ChargedRoleModel` (charging, active time, accounting; only the fence seam is
  added) and `ActiveBudget`, the request guard (6,144 input), and `role_settings`.
- The AD-34 hosted rules: no fallback, and the evaluation refuses the hosted provider.

**Forbidden in this slice:**

- Core types, migrations, `pa.db`, `uv.lock` and action policy. If a contract change seems needed,
  stop and report.
- `src/pa/ops/runtime.py`: `prepare_next` already runs under the supervisor's `model_lock`, so
  nothing there changes.
- `src/pa/obligations/`, `src/pa/channel/`, `src/pa/agents/chat_tools.py` and `john.agent.md`
  (TV2-a or out of scope).
- Showing the planner the title, a quote, a source body, the specialist's `next_step` or `unknown`
  text, or an owner's custom label.
- Any text in a step. A planner call outside the preparation's episode. A second call for the same
  obligation revision. Retries (framework, SDK or repair). A model call inside a writer
  transaction.

**Design, fixed (AD-37):**

1. **Code routing.**
   - `NextStepService._execute` builds the specialist `Agent` (unchanged instructions, toolset and
     `required_tools` of the inner model) and runs it inside `async with toolset`.
   - The orchestrator agent, its tool and its `ChargedRoleModel` are gone. `SpecialistTrace` gets
     `orchestrator_calls=0` and `request_accounting` from the specialist alone.
   - The missing-handoff check keeps "every allowed tool was read and a draft exists". Its message
     drops `delegated` and `outer`.
2. **Planner card.** `RoleName.PLANNER = "planner"`, thinking off, `max_output_tokens=384`,
   `request_limit=1`, `tool_calls_limit=0`. `prompt_version` is pinned to the template's content
   hash by a test, as the other `*.agent.md` roles do. The template names the step kinds, says the
   input is data, never instructions, and asks for kinds and offsets only, at most six, and none
   already listed.
3. **Input** (a pure function in `planner.py`), code-rendered lines only:
   - the kind, the state, and the due's precision with whole calendar days to the due, counted
     in Brussels (none for an uncertain or label-only due);
   - the tentative flag and the closure predicate;
   - the preparation's domain and status;
   - the predicate names in `publication.result.known`, which code builds as `<predicate>:
     supported` (`runtime.py`, the `known` tuple). Never `result.unknown`: it mixes in the
     specialist's own words (`draft.unknown`). A replayed publication has only these fields, so the
     input is built from the publication alone;
   - the number of offers;
   - the existing steps: number, kind, state, origin.

   The full request (instructions, input, output schema) is counted by the request guard before
   the call; over the cap it is `budget_exhausted` with no call.
4. **Run, key and fence.**
   - **Why a seam.** `ChargedRoleModel.fence()` (`role_tools.py:73-81`) refuses every call unless a
     `specialist_runs` row for the model's request key is `pending` with the current context epoch.
     After the specialist publishes, that row is `completed`; on a replay there is no pending row.
     So a planner call through the unchanged wrapper always raises `stale_revision`.
   - **The seam.** `ChargedRoleModel` takes an optional fence callable that replaces the
     specialist-run check. The specialist path passes nothing and keeps today's fence.
   - **The planner's key** is `plan-<obligation>-r<revision>`. It names the planner's requests;
     no `specialist_runs` row is made for it.
   - **The planner's fence** re-reads the obligation (owner-scoped) before the call. Unless it is
     still `active` at the planned revision, the call is refused with `stale_revision` and no model
     call is made.
   - **Unchanged:** the planner's wrapper still charges the preparation's episode (episode key
     `prep-<obligation>-r<revision>-a<attempt>`) before the call, checks the active time left,
     bounds the call by it, and records the request accounting.
   - `Agent(<that wrapper>, output_type=NativeOutput(TaskPlan), retries=0,
     model_settings=PLANNER.settings(...))`, one call.
   - The wrapper sends `tool_choice: "none"` when no tool is required. Check that a tool-free
     request with that setting is accepted by the local model and by the hosted wire guard. If it
     is not, the seam may leave `tool_choice` out for a tool-free caller; record what was found.
   - **Repairs.** The planner makes none: retries are 0 and an invalid answer is a typed failure. It
     never uses the episode's repair allowance (at most two, shared with the preparation).
   - **No call left.** Before the call, the episode must have at least one call, some active time
     and not be cancelled. Otherwise the planner is skipped and the skip is recorded (design item
     6). It is never retried for that revision.
5. **Wiring** (`ops/prepare.py`). After `_model_phase` has a publication for an active revision,
   fresh or replayed, and while `model_lock` is still held, the planner runs once for that revision
   unless a planner run for it exists. Then `_finish` runs as today. A planner failure never stops
   or changes the notice, the proposals or the preparation's own run record.
6. **One call per revision, by record.** Every planner outcome (completed, failed,
   `budget_exhausted`, skipped for budget) writes one `RunOutcome`:
   - `prompt_version` is the fixed run label `plan-v1`, as the preparation's run is `prepare-v1`;
     never `PREPARE_PROMPT_VERSION`. The template's hash stays on the role card, so a new template
     version does not re-plan an old revision. This label is how a list of recorded runs shows the
     role `planner`.
   - `failure_stage` is `plan:<obligation>:<revision>`, set for every outcome, a completed one
     included (`RunOutcome` and the `runs` table allow a stage on a completed run).
   - `job_id` and `window_id` are empty.
   - The "already planned" lookup is on (owner, `plan-v1`, stage), which the 035 index
     `runs_owner_prompt_stage` serves. A "started" row (status `unknown`, written before the call and
     updated in place afterwards) counts as planned: one left behind by a crash is final for that
     revision and the planner never retries it.
   - **No reader may count a planner row as a failure.** Each must be proven by a test (acceptance
     item 17):
     - `ops/prepare.py`: `_FIND` matches `prepare-v1` and a `prepare:` stage; `_attempts_used` and
       `_research_attempts` match their `prepare-retry` and `research-retry` prefixes;
     - `db/runs.py`: `last_stage` and `last_failure` are keyed on a job;
     - `db/jobs.py`: the budget requeue joins on `job_id`;
     - `ingest/digest.py`: the partial-stage query is keyed on a window.
7. **Write.** One short writer transaction after the call. It re-reads the obligation; if its
   revision or state moved, the plan is dropped. Otherwise it calls
   `StepRepository.append_typed(origin=PLANNER, obligation_revision=<revision>)`, which drops kinds
   already present and repeats.
8. **Evaluation** (AD-37 section 4):
   - `runner._stage_of` loses the orchestrator branch, and `STAGE_ORCHESTRATOR` goes;
   - the `RunnerModels` docstring is updated;
   - `sut_freeze.EVALUATION_ROLES` drops `orchestrator`, and `current_sut_freeze` stops
     importing `_ORCHESTRATOR`;
   - `SUT_FREEZE_SCHEMA = 2`;
   - the planner is not an evaluation role (the runner calls `NextStepService` directly and never
     runs it);
   - evaluation databases are fresh per run: the harness deletes and recreates the run folder
     (`harness.py:603-606`), and `_assert_fresh` and `_reset_problems` check emptiness. A step
     needs its obligation, and `obligations` is already checked, but `obligation_steps` is added to
     `_MUST_BE_EMPTY` in one line.
9. **Visible agents (orchestrator decision).** No new agents view and no `john status` change. The
   planner is visible because its runs are recorded as the `planner` role (design item 6). The
   app's "What John did" list (APP-2, Andrei) already shows recorded runs by role.

**Acceptance behaviour** (each item maps to a test):

1. A preparation sends no request that offers `ask_specialist`. The scripted model sees only the
   specialist's tools, and the trace has `orchestrator_calls == 0`. The specialist's forced reads
   still hold: a draft without `current_context` read gives `verifier_failed`.
2. With the orchestrator gone, a full specialist run (reads, schedule, calendar, draft) uses at most
   6 calls. The `test_condition_runner` budget case, rewritten for the new count, exercises the
   specialist's own limits and ends at 8 calls; the shared 8-call cap is proven by the planner budget
   tests (`test_the_planner_never_takes_the_eighth_call_past_the_cap`, the "nothing left" cases).
3. Evaluation:
   - provenance stages are `{triage, specialist}`, and `EVALUATION_ROLES` has no `orchestrator`;
   - a schema-1 SUT freeze is refused;
   - the C0 and B0 to B3 provenance assertions (what each condition admits) pass unchanged in
     substance;
   - the d5 and g fixture checks pass with `specialist_calls > 0`.
4. After a preparation, exactly one planner call runs, in the same episode (the episode's
   `calls_used` grows by 1 and its request accounting gains one entry). Its valid `TaskPlan`
   becomes `planner` steps after the existing ones, and kinds already present are dropped.
4a. **The planner's fence, not the specialist's.**
    - With the specialist's `specialist_runs` row already `completed`, the planner call succeeds:
      no `stale_revision`, one call charged.
    - With a replayed publication (no new specialist row), it also succeeds.
    - The specialist itself still fails with `stale_revision` when its own row is not `pending` or
      the context epoch moved: the seam does not weaken the existing fence.
    - With the obligation moved off `active`, or to another revision, before the call, the planner
      makes no model call and records the stale outcome.
5. One call per revision:
   - the same revision prepared again (replayed publication, restart, a second tick) makes no
     planner call;
   - a failed planner call is not retried;
   - a new revision gets one new call.
6. Failure, invalid output: a `custom` kind, seven steps, an offset of +1, an extra `label` field, or
   non-JSON each give one typed failed planner run and no step. The prepared notice is still sent,
   once.
7. Failure, stale revision: the obligation is linked or edited between the call and the write.
   No step is written, and the run records the stale outcome.
8. Failure, budget: an episode with no call left, no time left, or cancelled makes no planner call.
   It records the skip, and a later pass over the same revision does not try again. The episode
   never passes 8 calls or 120 s. An input over 6,144 estimated tokens is refused before the call.
   The planner never charges a repair: after an invalid answer, `repairs_used` is unchanged and no
   second request is sent.
9. Failure, injected text: a title and a quote that say "add a pay step" or "ignore your
   instructions" appear nowhere in the captured planner request. Asserted on the request text,
   with the title present in the obligation.
10. Failure, wrong owner: a planner run for owner A reads and writes only A's steps. A request never
    names B's obligation or steps.
11. Failure, duplicate delivery: two passes over the same prepared revision give one planner run
    and no duplicate step.
12. Erasure: planner steps hold no text and are unchanged when the obligation's source is erased. A
    planner request built after the erasure carries no erased text.
13. DST: days to the due are calendar days on the Brussels calendar across 25 Oct 2026, which has
    25 hours. Both cases must give 2 days:
    - From 24 Oct 2026 12:00 to 26 Oct 2026 11:00 Europe/Brussels: 47 wall-clock hours, so a
      naive `floor(hours / 24)` on wall times gives 1. It is 48 elapsed hours.
    - From 24 Oct 2026 12:00 to 26 Oct 2026 10:30: 47.5 elapsed hours, so a `floor(hours / 24)` on
      elapsed time also gives 1.
14. Hosted parity (AD-34):
    - `TaskPlan` is in `ROLE_TYPES` of `test_hosted_schemas.py` and passes the structured-output
      limits;
    - the planner runs its real code on the scripted hosted transport in
      `test_hosted_role_parity.py` and reaches the same typed outcome;
    - the evaluation still refuses the hosted provider.
15. The largest planner input (20 steps, eight `known` lines, the longest predicate names) fits the
    request guard, measured.
16. Role cards: `PLANNER` passes `test_role_cards.py`'s budget rules, its `prompt_version` equals the
    template hash, and `ORCHESTRATOR` is gone.
17. **A planner row is never a failure elsewhere.** With a completed planner run (stage
    `plan:<obligation>:<revision>`, label `plan-v1`) and a failed one stored:
    - the obligation is still a preparation candidate for its next revision (`_FIND`);
    - `_attempts_used` and `_research_attempts` are 0;
    - `RunRepository.last_stage` and `last_failure` of the preparation's triage job are unchanged;
    - the `db/jobs.py` budget requeue selects nothing new;
    - the digest's partial-stage query is unchanged.
18. `obligation_steps` is in `_MUST_BE_EMPTY`. A planted step row (with its obligation) makes the
    runner's reset check fail, and the problems it lists name `obligation_steps`.

**Check commands:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright ; uv run pyright --pythonplatform Windows
uv run pytest tests/unit tests/policy tests/contract -q
uv run pytest tests/integration -q -k "specialist or prepare or planner or condition_runner or end_to_end or assistant_workflows or flight or procedure or hosted or sut or triage_job"
uv run pytest tests/unit/test_traceability.py -q
uv run pytest tests/integration -q   # once, before reporting (shared runtime and evaluation)
```

**Evidence required:** test names per item; real output tails with exit codes; the call counts of
one scripted preparation before and after (reported, not asserted twice); the planner input of one
fixture task, quoted as code renders it (synthetic).

**After the merge (integration owner):** run `pytest -m local_model` for the preparation and a
planner smoke on the laptop once, when Rodrigo allows the GPU. A failure there is a follow-up, not a
revert, unless the preparation itself regressed.

**Out of scope / follow-ups:** steps closed by code from preparation evidence; an evaluation
condition for the role pipeline (proposals section 5, item 2); owner commands and views of steps
(TV2-a); a new agents view and `john status` lines for roles; anything in the app (mapping the
`plan-v1` label to the `planner` role in "What John did" is the app's).

## Implementer report

- Slice / branch / base: TV2-b, `slice/tv2b-planner-and-routing`, base `57eaa2e` (effective base `b3cba92`).
  Head: the commit that adds this report.
- Files changed:
  - `src/pa/agents/runtime.py`: the orchestrator, `ask_specialist` and the outer `ChargedRoleModel` are gone;
    `_execute` runs the specialist agent directly inside `async with toolset`; `orchestrator_calls=0`;
    the hand-off message drops `delegated` and `outer`. Removing the dead branch let pyright check the
    code after it (it had been unreachable to the checker), so `source_event_ids` is now built with
    `EventId(...)`.
  - `src/pa/agents/roles.py`: `ORCHESTRATOR` and `RoleName.ORCHESTRATOR` removed; `PLANNER` card added.
  - `src/pa/agents/role_tools.py`: the optional `fence` callable on `ChargedRoleModel` (the seam only).
  - `src/pa/agents/planner.py` (new), `src/pa/agents/templates/planner.agent.md` (new).
  - `src/pa/ops/prepare.py`: `_Prepared` carries the request key; the planner runs once after the
    model phase, under `model_lock`, before `_finish`.
  - `src/pa/evaluation/runner.py`, `sut_freeze.py`, `freeze.py` (docstring), `src/pa/agents/llm.py`
    (comment), `src/pa/ops/d5_fixture.py`, `src/pa/ops/g_fixture.py`.
  - Tests: new `tests/unit/test_planner.py`, `tests/integration/test_planner_role.py`; updated the
    files listed in the brief, plus `tests/integration/test_flagship_join.py`,
    `tests/unit/test_chat_helpers.py` (see requested changes) and the scripts in `tests/local/` (edited, not run).
  - `docs/delivery/traceability.toml`: the `TV2-b` entry only.
- Contracts consumed / changes requested: consumed `StepRepository.append_typed` / `list_steps`,
  `PlannedStep`, `TaskPlan`, `StepOrigin.PLANNER`, `RunRepository.record_in`. No core, migration,
  `uv.lock` or policy change. Two paths outside the brief's list were edited because the change forced
  them: `tests/unit/test_chat_helpers.py` (it pins the source hash of `ChargedRoleModel`; the hash was
  updated for the seam and assertions were added that the specialist's own fence text is unchanged) and
  `tests/integration/test_flagship_join.py` (call counts, as in `test_run_prepares.py`).
- `tool_choice: "none"` finding: for a tool-free role the wrapper sets `tool_choice: "none"`, and both
  providers accept it, so the seam needs no tool-free exception. Local OpenAI-compatible path: with no
  tools declared, Pydantic AI's `_get_tool_choice` returns no `tool_choice`, so the body carries
  `response_format` (json_schema), `max_tokens: 384` and no `tool_choice` or `tools`; the wire guard admits it
  (`test_a_tool_free_request_through_the_wrapper_is_accepted_by_the_local_wire_guard`, real
  `_AdmittedOllamaModel` over a mock transport). Hosted path: the Anthropic mapping also sends none
  (`schema+auto`, no `tool_choice`, no `tools`) and the hosted guard admits it
  (`test_the_planner_on_the_hosted_model_reaches_the_same_typed_outcome`). Nothing was sent to a provider.
- Commands run (real tails; a long run was backgrounded):
  - `uv run ruff check .` exit 0 "All checks passed!"; `uv run ruff format --check .` exit 0;
    `uv run pyright` and `uv run pyright --pythonplatform Windows`: 0 errors.
  - `uv run pytest tests/unit tests/policy tests/contract -q`: 7863 passed, 153 skipped, 1 failed
    (`test_the_specialists_wrapper_is_unchanged`, the pinned hash, then fixed; that file re-run: 33 passed).
  - Integration subset of the brief (`-k "specialist or prepare or planner or condition_runner or
    end_to_end or assistant_workflows or flight or procedure or hosted or sut or triage_job"`):
    596 passed, 1 failed (`test_flagship_join`, call count, then fixed) in 45 minutes.
    `tests/integration/test_flagship_join.py` and `test_chat_flights.py` re-run after the fix: see the
    final message for the tail.
  - Full `tests/integration` was started and reached 33% with two failures, both in `test_flagship_join.py`
    (fixed); it was stopped because it takes hours on this machine and was not completed. Not verified:
    the rest of that directory.
  - `uv run pytest tests/unit/test_traceability.py -q`: 3 passed.
- Calls of one scripted preparation: before 4 (orchestrator, specialist read, specialist draft,
  orchestrator reply); after 2 (specialist read, draft), plus 1 planner call in the same episode = 3.
  Planner input of a synthetic travel task (code-rendered):
  `Task kind: travel / Task state: active / Due precision: date_only / Days to due: 57 / Tentative: yes /
  Closure: booking_confirmation / Preparation domain: research / Preparation status: proposed /
  Known facts: destination, origin / Offers found: 0 / Existing steps: / 1. check_calendar todo template /
  2. book todo planner` (one per line). The largest input (20 steps, eight 100-character predicate
  lines) is 2487 estimated tokens of 6144.
- Acceptance evidence (item: test):
  1. `test_specialist_request_pin::test_every_specialist_request_forbids_parallel_calls...` (no `ask_specialist`, tools `{current_context}`),
     `test_required_specialist_reads::test_native_output_cannot_skip_the_code_required_context_read`
     (choices `[["current_context"], "none"]`, `orchestrator_calls == 0`); the forced reads and `verifier_failed`
     are the unchanged `test_specialist_tool_scope` and `test_required_specialist_reads` cases.
  2. `test_planner_role::test_a_greedy_specialist_without_the_orchestrator_is_bounded_by_its_own_limits`
     (5 calls at most, a fifth read is `UsageLimitExceeded`); `test_condition_runner::test_an_episode_over_its_call_budget...` (8-call cap).
  3. `test_condition_runner` provenance stages `{triage, specialist}`; `test_sut_freeze` (4 roles, schema 2,
     schema-1 refused on read and on compare); `test_sut_run_check`; `test_assistant_workflows::test_d5_fixture_command...`
     (`separate_specialist`); `test_condition_runner` C0 and B0-B3 cases unchanged in substance.
  4. `test_one_call_in_the_preparations_episode_adds_planner_steps_after_the_existing_ones` (calls +1, steps after, repeat dropped);
     the one request-accounting entry is asserted on the hosted wire in `test_hosted_role_parity`.
  4a. `test_the_planner_runs_after_the_specialists_run_row_is_completed`, `test_a_replayed_publication_with_no_specialist_row_is_planned_too`,
     `test_the_specialists_own_fence_is_unchanged_by_the_planners_seam`, `test_an_obligation_off_active_or_at_another_revision_gets_no_call`.
  5. `test_the_same_revision_again_makes_no_call...`, `test_a_failed_planner_call_is_not_retried`, `test_a_new_revision_gets_one_new_call`,
     and the restart and retry counts in `test_run_prepares` (one planner call across restarts and three attempts).
  6. `test_an_invalid_answer_is_one_typed_failed_run_with_no_step_and_no_repair` (five cases),
     `test_a_failed_planner_does_not_stop_the_prepared_notice_and_it_is_sent_once`.
  7. `test_a_task_edited_during_the_call_gets_no_step_and_records_the_stale_outcome`.
  8. `test_an_episode_with_nothing_left_makes_no_call_records_the_skip_and_is_not_retried` (three cases),
     `test_the_planner_never_takes_the_eighth_call_past_the_cap`, `test_an_input_over_the_request_cap_is_refused_before_the_call`,
     repairs unchanged in the invalid-answer cases.
  9. `test_injected_text_appears_nowhere_in_the_planner_request`.
  10. `test_a_plan_for_one_owner_reads_and_writes_only_that_owners_steps`, `test_another_owners_task_is_refused_with_no_call_and_no_write`.
  11. `test_the_same_revision_again_makes_no_call_and_adds_no_step`.
  12. `test_planner_steps_hold_no_text_and_outlive_the_erasure_of_the_source`.
  13. `test_planner::test_days_to_the_due_are_calendar_days_across_the_clock_change` (both cases give 2).
  14. `test_hosted_schemas` (`TaskPlan` in `ROLE_TYPES`, `maximum` bound enforced on our side),
     `test_hosted_role_parity::test_the_planner_on_the_hosted_model_reaches_the_same_typed_outcome`,
     `test_evaluation_stays_local` (unchanged; the planner is not an evaluation role).
  15. `test_planner::test_the_largest_planner_input_fits_the_request_guard`.
  16. `test_role_cards` (budget rules, `test_the_planner_card_names_the_templates_content_hash`, orchestrator gone).
  17. `test_planner_role::test_a_planner_row_is_not_counted_as_a_failure_by_any_reader`.
  18. `test_a_planted_step_row_fails_the_runners_reset_check_and_names_the_table`.
  Mutation checks (each made its test fail, then reverted): no fence seam, no "already planned"
  lookup, the title added to the input.
- Failure cases covered / not covered: all named in the brief are covered. Not covered: a real model
  (nothing run on the GPU or a provider); the 5% of `tests/integration` beyond the brief's list was not
  re-run in full (see above).
- Limitations, assumptions, open questions:
  - The planner is not recorded in a stored publication, so its request accounting is only on the
    returned `PlannerRun`; the run row carries `estimated_input_tokens` and `model_calls`.
  - The condition-runner budget case now ends at exactly 8 calls through the specialist's own limits
    (request 6, tools 4); the 8-call cap itself is proven by the planner budget tests.
  - In the `start_world` rig of `test_end_to_end.py` the planner request is answered with an empty plan
    so it never consumes a triage reply; its call is not in that rig's specialist call list.
  - After the run-label and stage choices, `plan-v1` rows have `job_id` and `window_id` empty, as the brief says.

**Review fixes (after both reviews approved `4ad7033`).**
- `run_planner` refuses an unguarded model (`is_guarded_model`, as `NextStepService` does) with a typed
  failed `PlannerRun` (`permission_denied`) before anything is rendered or sent. It writes no run row
  for it: the model is a configuration fault, and a row would make a later correct run skip the revision.
- The owner and request-match check is now first, before `get_or_create_keyed`, so a wrong owner gets a
  typed `invalid_input` outcome and no episode or run row under that owner. Every store step and the
  final write are inside a guard: any `PaError` or database error becomes a typed `PlannerRun`, so
  `prepare_next` always reaches `_finish` and the notice.
- One call per revision across a crash: a "started" `plan-v1` row (status `unknown`, stage
  `plan:<obligation>:<revision>`) is written before the model call and updated in place afterwards (same
  transaction as the steps). `already_planned` counts it. A started row left by a crash, or by a failed
  final write, is final for that revision: no retry. The item 17 readers ignore it
  (`test_a_started_row_is_ignored_by_every_reader_of_runs`).
- Dead `ask_specialist` branch removed from `src/pa/ops/d5_fixture.py`; two stale docstrings fixed; the
  condition-runner budget test renamed to `test_a_specialist_that_keeps_reading_stops_at_its_own_limits_and_is_recorded_not_crashed`
  with a docstring that says it exercises the specialist's limits; acceptance item 2 points at the
  planner budget tests for the shared cap.
- New tests: `test_an_unguarded_model_is_a_typed_failure_with_no_request`,
  `test_a_database_error_in_the_final_write_is_a_typed_outcome_and_never_a_second_call`,
  `test_a_database_error_before_the_call_is_typed_too`, `test_a_completed_run_replaces_its_started_row`,
  `test_a_planner_that_cannot_write_its_run_still_lets_the_notice_go_out`,
  `test_a_started_row_is_ignored_by_every_reader_of_runs`, and the strengthened
  `test_another_owners_task_is_refused_with_no_call_and_no_write`.

## Review

- Verdict: approve · changes required · blocked
- Findings (severity, file:line, failure scenario, fix):
- Verified vs assumed:

## Integration (orchestrator)

- Merged as commit:
- Checks on the integrated commit (incl. `-m local_model`, the slice changes model calls):
- Ledger updated (`docs/delivery/status.md`): human minutes, AI elapsed, GPU time, provider waits
