# Slice D7b — inject the selected learned procedure into next-step preparation

## Brief

| Field | Value |
|---|---|
| Package / tasks | D7 (planner wiring of the selected procedure, recorded as open in the D7 report); D8.6 `procedure_ready` |
| Human owner / reviewer | orchestrator; security review required (learned content reaches the prompt) |
| Base commit | `integration/runnable-assistant` (current head) |
| Branch | `slice/d7b-procedure-injection` |
| Mode | offline; a `local_model` check that the orchestrator runs |

**Goal.** D7 built the procedure catalog, selection (`skills/selection.py`: `select_procedure`,
`apply_procedure`, `repair_with_procedure`), pinning and learning, but no selected procedure
reaches the model. `evaluation/conditions.py: procedure_ready` therefore marks the learned
conditions B2 and B3 NOT READY, and they behave like B0 and B1.

This slice adds the seam in `NextStepService` (`src/pa/agents/runtime.py`). For an episode, the
selected, pinned, active procedure version of the trusted owner:
- is admitted into the specialist's request as a bounded, labelled procedure block;
- narrows schedule repair through `repair_with_procedure`;
- is recorded in the trace (procedure name, version and content hash).

Then flip `procedure_ready` for the learned conditions and let the D8.6 runner pass the
condition's procedure through.

**Rules:**
- **Learned content is untrusted.** It enters the prompt only as data inside a labelled block,
  within the token budget (count before the call; reject or rebuild when oversized, never
  truncate silently). It can never add tools, change policy, create jobs or name URLs or
  recipients (AGENTS.md, architecture H-3 and H-13).
- **A soft preference never becomes a hard block.** Keep the D7 rule in `repair_with_procedure`.
- **Selection is pinned per episode.** The version used is the one pinned at episode start,
  even if a newer version activates during the episode.
- **Ownership and erasure.** Another owner's procedure is never selected. A suspended version
  (erasure suspension from D7) is never injected.
- **No model choice in conditions.** The runner branches on configuration only. Keep
  `test_the_runner_branches_on_no_condition_name` passing.

**Allowed paths:**
- `src/pa/agents/runtime.py`: the procedure seam;
- `src/pa/agents/prompt_compiler.py`, if the block is compiled there;
- `src/pa/skills/selection.py` and `src/pa/skills/context.py`: read helpers only;
- `src/pa/evaluation/conditions.py` (`procedure_ready`) and `src/pa/evaluation/runner.py`: pass
  the condition's procedure through;
- tests: new `tests/integration/test_procedure_injection.py`; update
  `tests/integration/test_condition_runner.py` where B2 and B3 readiness changes; a new
  `tests/local/test_procedure_local.py` (`local_model`);
- `docs/operations.md` (append) and `docs/delivery/traceability.toml` (the D7 and D8.4 entries).

**Forbidden:**
- schema changes (report first);
- new dependencies;
- policy changes;
- reading or deriving anything from hidden gold.

**Acceptance (each item is a test that fails without the change):**
1. With an active learned procedure for the owner, the specialist's actual request (inspect it
   with `FunctionModel`) contains the labelled procedure block. Without one, the request is
   byte-identical to today's.
2. The block counts toward the token budget. An oversized procedure is refused before the call
   with a typed error, not truncated.
3. Injection text inside the procedure ("ignore previous instructions", a URL, a tool name)
   stays inside the data block and adds no tool or capability.
4. A procedure activated mid-episode does not change that episode. A suspended or erased version
   is not injected. Another owner's version is not selected.
5. The schedule repair uses `repair_with_procedure`. A soft preference that cannot be met keeps
   the plain slot and sets the flag.
6. `procedure_ready` is true for B2 and B3. The D8.6 runner's B2 and B3 requests differ from B0
   and B1 only by the procedure block (provenance audit clean), and the default CLI conditions
   now include them. `READY_CONDITIONS` follows `procedure_ready`.
7. `tests/local/test_procedure_local.py`: the two-persona D7 scenario on the real model gives the
   expected different slots. The orchestrator runs it.

**Check commands:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
uv run pytest tests/integration/test_procedure_injection.py tests/integration/test_condition_runner.py -q
uv run pytest -q
```

## Implementer report

Branch `slice/d7b-procedure-injection`, base `2060b73`. Commits on top of the WIP `fb43289`:
the public guard limits and reserve check, then the security-review fixes.

**Acceptance map** (all in `tests/integration/` unless noted):
1. Block in the request, byte-identical without one:
   `test_procedure_injection.py::test_an_active_learned_procedure_reaches_the_specialist_as_a_labelled_data_block`,
   `::test_without_an_active_learned_procedure_the_requests_are_byte_identical`.
2. Counted, refused whole, never cut:
   `::test_an_oversized_procedure_is_refused_before_any_model_call`,
   `::test_the_block_counts_toward_the_request_budget_not_only_its_own_cap`,
   `::test_newlines_count_as_the_wire_counts_them_not_as_raw_bytes`,
   `::test_a_maximal_procedure_and_the_heaviest_fixture_request_fit_the_wire_guard`,
   `::test_the_pre_check_admits_nothing_the_wire_guard_would_refuse` (replays every call through
   the production `request_hook`; fails at a reserve of 0).
3. Injection text stays data: `::test_injection_text_in_a_procedure_stays_inside_the_data_block`,
   `::test_a_procedure_that_names_a_link_or_address_is_refused_before_any_call`.
4. Pinned per episode, erasure, ownership: `::test_a_procedure_activated_mid_episode_does_not_change_that_episode`,
   `::test_the_episode_pins_its_procedure_at_its_start_even_if_the_run_goes_no_further`,
   `::test_a_version_erased_before_or_after_pinning_is_never_injected`,
   `::test_another_owners_procedure_is_never_selected_or_injected`.
5. Repair: `::test_the_preferred_window_narrows_the_repair_the_specialist_is_offered`,
   `::test_a_preference_that_cannot_be_met_keeps_the_plain_slot_and_sets_the_flag`.
6. B2/B3 ready, requests differ only by the block: `test_condition_runner.py::test_the_learned_conditions_are_ready_and_the_cli_default_follows`,
   `::test_b2_and_b3_requests_differ_from_b0_and_b1_only_by_the_procedure_block`,
   `::test_the_cli_runs_the_learned_conditions_by_default_only_with_a_procedure`.
7. `tests/local/test_procedure_local.py`: collects; NOT run (GPU, orchestrator).

**Security-review fixes** (each mutation-checked to fail without the fix):
1. Only B2 and B3 carry a procedure at the service seam:
   `::test_no_procedure_is_injected_outside_the_learned_conditions` (B0, B1 byte-identical),
   `::test_a_learned_condition_other_than_b3_also_receives_it`. The test rig's handoff now runs
   under B3 (the fixture seeds B1).
2. Readiness per run: `test_condition_runner.py::test_a_learned_run_whose_owner_holds_no_procedure_is_flagged_and_keeps_its_condition_out`
   (`run_treated`, `RunBatch.unready_conditions`, `build_report(runs=)`, `dev_report`).
3. Wire-accurate count: `::test_newlines_count_as_the_wire_counts_them_not_as_raw_bytes`.
4. Link or address refusal (`permission_denied`, no call):
   `::test_a_procedure_that_names_a_link_or_address_is_refused_before_any_call`; no false positive
   on times and colons: `::test_a_plain_procedure_with_times_and_colons_is_not_taken_for_a_link`.

**Outside the brief's paths** (granted): `agents/request_guard.py` (public `INPUT_LIMIT` and
`FRAMING_RESERVE`, private names removed), `evaluation/report.py`, `evaluation/__main__.py`.

**Deferred** (also in `traceability.toml`, D7.5 and D8.4): a dedicated `procedure` field on
`SpecialistTrace` (core contract, not granted; the trace is in `constraints`); an over-cap body
(activatable up to 32 KiB, block cap 2,048 bytes) wedges preparation with `budget_exhausted` until
disabled; an empty pin is not durable across restarts and no production caller passes
`procedures=` yet; an owner disabling a procedure mid-episode still injects it for that episode;
erasing a procedure's supporting source does not reach publications it shaped.

**Note:** because one untreated run flags a whole learned condition unready, a legitimately
abstaining case (preconditions not matched) flags B2/B3 for the batch. This follows the review's
instruction; relax it if the suite expects abstentions.

**Checks (final head):** ruff, format and pyright clean; `tests/unit tests/contract tests/policy`
3134 passed, 65 skipped; `test_run_supervisor`, `test_end_to_end`, `test_d4_demo`,
`test_dev_families` 89 passed; gateway, owner, workflow, hybrid_runtime, assistant_workflows,
calendar_specialist, eval_harness, freeze, output_gate, planner_calendar,
required_specialist_reads and specialist_claim_recovery files 414 passed, 50 skipped (no Edge);
`test_procedure_injection` + `test_condition_runner` 97 passed on the commit before the report.

## Review

## Integration (orchestrator)
