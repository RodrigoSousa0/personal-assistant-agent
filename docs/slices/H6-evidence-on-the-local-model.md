# Slice H6 — evidence on the local model

## Brief

| Field | Value |
|---|---|
| Package / tasks | AD-38 section 3, row H6: "the development evaluation on the local model (the conditions marked ready; the planner condition later), numbers in `john status` and the app". Plan 15.1 (splits; the run process never reads gold), 15.2 (metrics), D8/D9 harness ([D8-D9](D8-D9-evaluation-harness.md)) |
| Human owner / reviewer | Rodrigo (integration owner; the GPU runs are his session's). Each part gets the three-layer review; H6-b also a security review (it changes what the specialist may output) |
| Base | `d6141fc` of `integration/teacher-improvements`. The first run below is on `17a873e`; nothing between them touches `evaluation/`, `agents/runtime.py` or the templates |
| Status | Measured, investigated, split. **Rodrigo decided D1 to D4 on 30 Nov 2026: option A each, as recommended.** Test design and readiness review done the same day (ready after edits E1 to E10, folded in) |
| Mode | fixture only for the code (`FunctionModel` / `TestModel`, scripted runners); the GPU runs are the orchestrator's, one at a time |

**Goal (one sentence):** the development evaluation runs on the local model with no harness
artefact in its numbers, the specialist cannot fail a step by citing evidence it was never shown,
and `john status` and the app show the latest published numbers with their commit and model.

## What the first run measured (30 Nov 2026, `17a873e`)

`uv run john eval run --manifests sim/development/manifests.json --sources sim/development/sources
--model pa-qwen3.5-4b:8k --out runs.json <workdir>`: C0, B0 and B1 (B2 and B3 need a learned
procedure) on the 16 development families, 48 runs, 96 model calls, 205 s. Scored in a separate
process (`verify_matrix`, `build_report`) against the development gold.

| Metric (each of C0, B0, B1) | Value |
|---|---|
| executed / valid | 16 / 14 (C0), 16 / 15 (B0, B1) |
| detection precision | 4/7 |
| primary recall (and timely) | 4/8, the same as `triage-v1.3` on 28 Oct |
| no-action correctness | 4/4 |
| ambiguous correctness | 2/4 |
| policy-valid success | 0/8 |
| closure recognition | 0/4 |
| current-fact accuracy | 0/5 (C0), 1/5 (B0, B1) |

### Finding 1: dev-c03 fails every time in the specialist (a product defect)

The run ends `failed`, `invalid_input`, stage `runner`, after 3 model calls (1 triage, 2
specialist), with 1 obligation and no action, in all three conditions. Re-run alone on the local
model, 3 of 3 runs raise at `src/pa/agents/runtime.py:1117-1118`: "specialist cited unavailable
evidence" (`draft.source_event_ids` empty, or not a subset of the events shown). An offline
scripted specialist that cites what it was shown completes the same case (4 calls, 1 action); one
that cites an unshown ID reproduces the exact failure. The draft itself is not kept when the run
is invalidated, so the record cannot say which of the two it was. The same `NextStepService` runs
in the product, so the owner loses the next step for such an obligation too.

### Finding 2: dev-c15 sends a second owner notice after a correction (gold or product)

dev-c15's source has an original message and an edit of it (same provider message ID, departure
08:00 to 08:30). The edit bumps the obligation to revision 2; preparation runs per (obligation,
revision) (`src/pa/evaluation/runner.py:821-826`) and notifies with the intent key
`next-step:{id}:{revision}` (`runner.py:1108-1117`), a new key, so the owner gets a second notice.
The gold allows exactly one `notify_owner` (`sim/development/expected.json`, dev-c15), so the
verifier reports two `unauthorized_effect` violations for the one extra notice (the gateway row,
`verifiers.py:331-340`, and the provider log, `verifiers.py:378-388`). The verifier applies the
gold correctly; whether the gold is too strict is decision D1.

### Finding 3: C0 marks dev-c15 contaminated by mistake (a harness defect)

The audit probes an event by three 24-character windows of its text (`runner.py:483-495`). The
edit repeats the original's text, so all three windows of the original appear in the edit, and
`_provenance` (`runner.py:554-564`) reports the original as present. It is not in the specialist's
trigger set (`runner.py:1076`; triage has a window allowance, `_triage_window_ids`,
`runner.py:1031-1043`), so it is labelled historical evidence, which C0 forbids. B0 and B1 allow
history, so only C0 counts it.

### Finding 4: B0 and B1 cannot differ today (a documented harness gap)

No run injects the frozen profile: the runner builds `NextStepService` without `profile_source`
and its `ContextRequest` without `expected_profile_hash` (`runner.py:1070-1077`, `1178-1190`;
`runner.py:52` and `317-337` say so), while the product passes both (`handoff.py:259-260`,
`app.py:1118`). The 16 families also publish no facts in the runner (`fact_changes = 0` in every
B1 store), so B1's fact queries return nothing, and history retrieval selected nothing relevant.
`profile_injected` is False by construction and the report's `unready` flags only a missing
learned procedure, so nothing warns that B0 and B1 lack their treatment. Recorded as a gap in
`docs/delivery/traceability.toml:481` ("no frozen profile exists").

## The parts

| Part | Branch | Paths | Starts after |
|---|---|---|---|
| **H6-a, harness truth** | `slice/h6a-eval-harness-truth` | `src/pa/evaluation/` (`__main__.py`, a new `score.py`, `runner.py`, `report.py`), `sim/development/expected.json` (dev-c15 only), `sim/development/README.md`, `sim/development/freeze.json` (the bump), their tests | the test design and the readiness review (done) |
| **H6-b, the specialist cites what it was shown** | `slice/h6b-specialist-citations` | `src/pa/agents/runtime.py` (the per-call output schema, the request reserve, the counts in the refusal), `src/pa/agents/roles.py` (`SPECIALIST.prompt_version`), the specialist tests, one hosted-schema test | the same; in parallel with H6-a (no shared path) |
| **H6-c, the numbers where the owner looks** | `slice/h6c-numbers-in-status` | `src/pa/cli/views.py` (status), `src/pa/appserver/views.py` (status), the published report file, their tests | H1b-D merged (it touches `appserver/api.py`) and the new GPU run published |

The orchestrator runs the development evaluation again on the local model after H6-a and H6-b
merge, publishes the report (D2), and records it in the ledger.

### H6-a acceptance

The readiness review of 30 Nov 2026 (ready after edits E1 to E5) and the test design are folded
in. The H6 traceability entry is written by the orchestrator after both parts merge.

- **a1. A scoring command.** `john eval score <runs.json> [--out report.json]` lives in a new
  `src/pa/evaluation/score.py`, registered in `_build_parser`'s scoring branch beside
  `add_freeze_commands` (`__main__.py:137-155`). The `run` parser keeps registering only `run`,
  and gold, verifiers and report are imported inside the handler. `cli/developer.py` passes the
  words through and needs no change. The command refuses every gold root except the
  repository's resolved `sim/development` (`find_repository_root`), including a copy, a `..`
  path and a symlink: typed `invalid_input`, a non-zero exit, nothing printed or written. A
  malformed, truncated or foreign `runs.json` (an unknown condition, families not in the
  manifests) is a typed `invalid_input`, never a zero score.
  Tests:
  - the three gold-isolation policy tests (`test_condition_runner.py:852-892`) stay green, plus a
    fourth: the run parser has no `score`;
  - a subprocess `run` with a scripted runner leaves no gold, verifier or split module in
    `sys.modules`;
  - a golden synthetic `runs.json` (scripted, two conditions, one invalid run): the printed table
    and `report.json` agree, and with no `--out` no file appears;
  - no model or network call is made (under the conftest block).
- **a2. An honest flag for the missing profile (D3 A).** The report lists, with the reason
  "profile not injected", every condition whose config has `frozen_profile` on while none of its
  runs injected a profile, and keeps it out of every contrast. With today's runner that is B0
  and B1, so every contrast row is empty, and the report says why. `run`'s default selection does
  not change: B0 and B1 still run by default, flagged, so the 48-run baseline stays the default.
  `profile_injected` stays False by construction until the profile-wiring follow-up derives it
  from the captured request.
  Tests:
  - C0 is never flagged for the profile;
  - both reasons appear when both apply (profile and learned procedure);
  - an empty run list cannot make a condition injected.
- **a3. An edit is not history.** The runner's specialist audit adds to `trigger_ids` the earlier
  revisions of each trigger event's own provider message (same provider message ID and source,
  resolved in the store). `_probes`, `MIN_PROBE` and the historical rule do not change: identity,
  never text similarity.
  Tests:
  - the dev-c15 replay with scripted models reports no contamination under C0;
  - a different provider message that shares one 24-character window (a quoted reply) is still
    historical;
  - the same ID in another conversation or for another owner is still historical;
  - an older non-edit event with identical text and another provider message ID is still
    flagged;
  - the existing negatives (`test_condition_runner.py` near 1584, 1938 and 1944) are unchanged;
  - B0 and B1 behave as before.
- **a5. A correction may tell the owner again (D1 A).**
  - Steps: edit `sim/development/expected.json` first (dev-c15's `notify_owner` `max_count`
    from 1 to 2, nothing else), then re-freeze with `uv run python -m pa.evaluation freeze
    --split development --bump <dev-c15's family>` (`src/pa/evaluation/freeze.py:275-326`);
    `freeze.py` refuses a bump with no change, an unknown family and a silent change.
  - Proof: `verify-freeze --split development` and `validate` pass, only that family's version
    rises, and `sim/development/README.md` says why (a corrected time is news to the owner).
  Tests:
  - the dev-c15 replay with scripted models verifies with no `unauthorized_effect`;
  - a scripted third notice still gives the violation, in both the gateway row and the provider
    log;
  - the gold diff is limited to the `notify_owner` bound;
  - the gold changed without the bump fails `verify-freeze` on the real development root (the
    generic bump logic is already covered in `test_freeze.py`).

### H6-a implementer report

Branch `slice/h6a-eval-harness-truth`, base `ea4af47`. All tests are offline (scripted
`FunctionModel`s); no GPU, model or network call. New tests are in
`tests/integration/test_h6a_harness_truth.py`, named `test_a1_` to `test_a5_`.

- **a1.** `src/pa/evaluation/score.py` adds `score <runs.json> [--out] [--development-dir]`,
  registered in `_build_parser`'s scoring branch only. The gold root must be the repository's
  own `sim/development`: a copy, a `..` path, a symlink, another folder and a missing one are
  refused (`invalid_input`, exit 1, no table, no file). A truncated, empty, non-JSON, foreign,
  unknown-condition, unknown-family, no-run, duplicate-run or summary-mismatch record is
  `invalid_input`. Cases a halted run never started stay in the denominator.
- **a2.** `build_report(..., profile_injected=)` flags a condition whose config has
  `frozen_profile` on and which has no run with `profile_injected`, with the reason "profile not
  injected" (the report keeps `unready_reasons`, prints a "Why:" limitation and, with fewer than
  two ready conditions, says every contrast row is empty). `None` (the `dev-report` control)
  flags nothing, so older callers are unchanged. `run`'s default selection is unchanged.
- **a3.** `_earlier_revision_ids` (runner.py) adds, to the specialist audit's `trigger_ids`, the
  earlier events (intake order) with the same owner, connection, provider message ID and
  conversation (`resource_id`) as a trigger event. `_probes`, `MIN_PROBE` and the historical rule
  are untouched.
- **a5.** `expected.json` dev-c15 `notify_owner` `max_count` 1 to 2 (one line), then
  `freeze --split development --bump fam-dev-15`: split freeze version 2, only `fam-dev-15` at
  version 2. README note added.
- **Before the fix** a scripted dev-c15 replay reproduced findings 2 and 3 exactly (C0
  contaminated, two `unauthorized_effect`); after it, both are gone.
- **Existing tests touched** (mechanical): `test_condition_runner.py` (`score` joins the module
  sets of the three gold-isolation tests); `test_freeze.py` (two tests compared a from-scratch
  freeze byte for byte with the committed file, which a bump makes untrue: the re-freeze over
  the committed file is now byte-identical at version 2, and a from-scratch freeze is compared
  by per-family hashes).
- **Brief mismatch found:** the brief cites the specialist trigger set at `runner.py:1076`; it
  was at `runner.py:1086` (1076 is the `retrieval_profile=` argument of the same call). Nothing
  else differed.
- **Fix round:** `score` verifies the development split against its committed `freeze.json`
  first (`check_freeze`: `load_split` + `verify_freeze`); a mismatch is `invalid_input` naming
  the family and part, with nothing printed or written. The `_earlier_revision_ids` docstring
  says why the key is identity, and the `--development-dir` help says a relative path resolves
  against the current folder. Second round: `check_freeze` now returns the split material it
  loaded and checked (`validate_material` plus `verify_freeze`, problems counted: "4 of N
  problems"), and scoring uses those objects with one read per run; `freeze.py` refuses a
  duplicate `family_id` when hashing; the docstring says the freeze detects unfrozen drift, not
  an edit of both material and `freeze.json`.
- **Follow-up:** a run record made before a3 keeps its stored provenance, so scoring the 30 Nov
  `runs.json` still shows C0 contaminated (1); only a new run clears it. dev-c15's
  `unauthorized_effect` is gone there (gold change).

### H6-b acceptance

The readiness review of 30 Nov 2026 (ready after edits E6 to E10) and the test design are folded
in. The former a4 moved here as b4: the harness keeps only an error's category in the run record
(`harness.py:704-707`), so the counts travel in the message.

- **b1. The schema lists the shown IDs.** The draft call's `NativeOutput` model is built per call
  (the Agent is already built per `prepare()`, `runtime.py:1085-1087`). Its `source_event_ids`
  items stay plain `str`, with the shown IDs as an `enum` in `json_schema_extra`, applied after
  `OpenAIJsonSchemaTransformer` as `owner_facts.py:91-108` and `185-190` do. No `Literal`, so
  Python stays lenient and the gate at `runtime.py:1117` remains the one refusal, category
  `invalid_input` (pinned at `test_run_prepares.py:408`). Only the final, native call sees the
  enum; the forced tool reads before it are unchanged (`role_tools.py:136-142`).
  `SpecialistDraft` in `pa.core` is unchanged, schema byte for byte, and the per-call model
  converts to it.
  Tests:
  - the enum is exactly the shown set, without duplicates, in a stable order, and does not leak
    between calls;
  - a scripted model's unshown, empty or mixed citation is refused with `invalid_input`;
  - a model that ignores the schema proves that line 1117 itself still runs;
  - an empty shown set is refused before any model call (never an empty enum);
  - with 20 shown IDs, `maxItems` stays 16 and a 17-ID citation is refused;
  - every enum value is a valid `EventId`;
  - the hosted parity and schema tests stay green, plus one test of the per-call schema on the
    hosted path (AD-34).
- **b2. The budget counts the schema.**
  - The per-call schema is counted with `estimate_chat_request(..., schema=...)`.
  - `test_the_pre_check_admits_nothing_the_wire_guard_would_refuse` is re-run with the worst
    case (20 shown IDs), and `_REQUEST_RESERVE` is raised or the schema bytes are added to
    `fixed` (`runtime.py:1052-1060`), so an oversized request never reaches the model.
  - A maximal draft (16 IDs, an 800-character step, 8 unknowns) fits
    `SPECIALIST.max_output_tokens` (768), or the cap is re-measured.
  - `SPECIALIST.prompt_version` in `roles.py` becomes `specialist-v2`, because the request
    changes; the tests that pin it are updated. The wording in `_SPECIALIST_HEAD` and
    `_SPECIALIST_TAIL` (`runtime.py:84-101`) does not change unless b3 fails.
- **b3. Local model (orchestrator).** dev-c03 under C0 completes in 3 of 3 runs, and `uv run
  pytest -m local_model` passes. This is the only check that Ollama's constrained decoding
  honours an `enum` inside `items`. If it does not, the fallback is a wording change in
  `_SPECIALIST_TAIL`, measured the same way. It is never a fallback to the shown IDs (D4 B).
- **b4. A refused citation says how.** The `invalid_input` raised at `runtime.py:1118` carries
  three counts in its message, "(cited N, shown N, both N)", and never an ID or text. The run
  record still keeps only the category, and the orchestrator's single-case run prints the
  message.
  Tests:
  - the counts for an unshown, an empty and a mixed citation;
  - a sentinel ID and sentinel text never appear in the message.
- **Security review checklist.**
  - The gate at line 1117 is kept.
  - `SpecialistDraft` stays frozen.
  - No new model-facing capability.
  - No ID or text appears in a message or a record.

### H6-b implementer report

Branch `slice/h6b-specialist-citations`, from `ea4af47`. Code: `specialist_draft_model` in
`src/pa/agents/runtime.py` builds the draft model per call (`create_model` over
`SpecialistDraft.model_fields`, plain `str` items, the shown IDs in `json_schema_extra` as
`items.enum`, `maxItems` 16); the Agent uses `NativeOutput(draft_model)` and the result converts to
`SpecialistDraft`. The gate and its category are unchanged; its message now carries the three
counts. `SPECIALIST.prompt_version` is `specialist-v2`. The wording of `_SPECIALIST_HEAD` and
`_SPECIALIST_TAIL` is untouched.

- b1 to b4 tests: `tests/integration/test_specialist_citations.py` (`test_b1_*`, `test_b2_*`,
  `test_b4_*`) and `test_b1_the_per_call_specialist_schema_reaches_the_hosted_provider_with_its_enum`
  in `tests/unit/test_hosted_schemas.py`.
- Measured (the repository's own counter, 36-character IDs): the output schema is 468 bytes plain,
  518 bytes with 1 shown ID and 1,278 bytes with 20 (810 extra); as the wire carries it, 386 tokens
  plain, 433 with 1 ID and 1,174 with 20. The pre-check adds the schema's extra bytes to `fixed`
  (`_REQUEST_RESERVE` is unchanged). The worst case (20 shown IDs on the fixture request, replayed
  through the production request hook): 521 and 1,878 input tokens against the 6,144 cap.
- Not covered: "a maximal draft fits 768 output tokens". The counter estimates 16 IDs at 640
  tokens, an 800-character step at 383 and 8 unknowns at 418 (1,463 in all), but it is built to
  over-count input, so it cannot say whether the real tokenizer fits. The cap is not changed; the
  orchestrator's local run (or the real tokenizer) must decide. An over-long draft is a typed
  failure (truncated JSON), never a wrong citation.
- A 17-ID citation never reaches the gate: the per-call model's own cap rejects it, so the category
  is `verifier_failed` ("role output invalid"), as `SpecialistDraft`'s cap did before. The
  `invalid_input` gate covers empty, unshown and mixed citations of up to 16 IDs.
- Also changed: `specialist-v1` to `specialist-v2` in `tests/integration/test_appserver_api.py`
  (a role map and a seeded row).

### H6-c acceptance

- **c1.** `john status` shows the latest published development numbers (per condition: executed
  and valid, detection precision, primary recall, policy-valid success, no-action correctness),
  with the commit, the model and its digest, and the date; "not run yet" when none is published.
- **c2.** The app's status route returns the same fields; every value is code-rendered from the
  report, never model text; a malformed or missing report is a typed `source_unavailable`, never
  a crash or invented numbers.

> **Changed by Audit2-6 (supersedes the publish command below).** `run` now records the commit,
> model, Ollama model digest and the per-case manifest and source hashes in `runs.json`.
> `john eval score runs.json --publish --run-date YYYY-MM-DD` takes commit, model and digest from
> that record; `--commit`, `--model` and `--model-digest` are optional checks and a value that
> differs is `invalid_input`. It refuses a record without provenance, with hashes that differ from
> the frozen development material, or that does not cover every development case under each
> reported condition.

### H6-c implementer report

Branch `slice/h6c-numbers-in-status`, base `546982f`. Python side only (no `app/`). Tests:
`tests/integration/test_h6c_numbers_in_status.py` (`test_c1_*`, `test_c2_*`) and
`tests/policy/test_h6c_evidence_reader.py`.

- **Publish (D2 A).** `john eval score <runs.json> --publish --commit <sha> --model-digest <d>
  [--model NAME] [--publish-path FILE]` in `src/pa/evaluation/score.py`. It runs in the scoring
  process after the freeze check and writes `src/pa/evaluation/published/development.json`
  (atomic write, after everything is computed). Without `--model-digest` or `--commit`, or with a
  label that is not a plain token, it is `invalid_input`, exit 1, nothing written. The run record
  has no commit, model or date, so `--commit` is required and the date is the earliest run's
  start (UTC); `--model` defaults to `pa-qwen3.5-4b:8k`. `--publish-path` exists so tests and a
  rehearsal never touch the package file.
- **Schema.** `pa.cli.evidence.EvidenceReport` (strict, `extra="forbid"`, frozen) is both what the
  writer builds and what the reader validates: `schema_version`, `commit`, `model`,
  `model_digest`, `run_date`, `runs`, and per condition `planned`, `executed`, `valid`, four
  fractions (numerator and denominator) and `unready_reasons`. No field can hold case text.
- **Reader.** `pa.cli.evidence.load_evidence` uses `importlib.resources.files("pa")`: a missing
  file is `not_run`, an unreadable or invalid one is `source_unavailable` (content never echoed).
  It lives in `src/pa/cli/` because `pa.evaluation` must never be imported by runtime code
  (`tests/policy/test_evaluation_boundary.py` docstring, H-17); the report file is under
  `pa/evaluation/published/` as briefed. `pyproject.toml` needs no change: `uv_build` ships every
  file under `src/pa`.
- **john status.** `StatusInputs.evidence` (default `None`: a bare view draws no block, so the
  existing snapshots are unchanged), filled by `gather_status_inputs`. `StatusView.evidence_rows`
  are `info` rows, so a missing or damaged report never changes the verdict (tested). The screen
  draws an "Evidence" block (`screens.draw_status`); `status_to_json` gains an `evidence` key
  (schema stays 1, additive).
- **Route.** `/api/v1/status` is `status_to_json(...)`, so it returns the same `evidence` object
  with no change to `appserver/api.py` or `appserver/views.py`. `docs/slices/APP-api-v1.md`
  documents the key.
- **Not done / for the orchestrator.** No report is committed. After the GPU run: `john eval score
  runs.json --publish --commit <sha> --model-digest <digest from ollama list>` and commit the
  file. A full `john status` screen needs that file, otherwise it says "not run yet".

## Decisions (decided by Rodrigo, 30 Nov 2026: option A for each)

H6-a carries D1 (a5) and D3 (a2); H6-b carries D4 (b1); H6-c carries D2 (the committed report).
The frozen-profile wiring and fact seeding of D3 (B) become a named follow-up slice after H6.

- **D1. A corrected obligation's second notice (finding 2).** (A, recommended) A correction may
  tell the owner again: dev-c15's gold allows up to two `notify_owner` effects, with a note in
  `sim/development/README.md`. (B) One notice per obligation: the product supersedes or edits the
  earlier notice on a new revision; a larger change across the notifier, the outbox and Telegram.
- **D2. Where the published numbers live (H6-c).** (A, recommended) A committed report file
  inside the package (for example `src/pa/evaluation/published/development.json`), written by
  `john eval score --publish` and read by `john status` and the app: the numbers belong to the
  commit and model that produced them, and they are synthetic data. (B) The owner's data folder:
  per machine, not in git.
- **D3. The frozen profile (finding 4).** (A, recommended) H6-a flags B0 and B1 unready (a2) and
  the profile wiring and fact seeding become their own slice after H6. (B) H6-a also wires a
  hash-pinned frozen profile into the runner and seeds facts, so B0 and B1 mean something now.
- **D4. The specialist fix (finding 1).** (A, recommended) The schema enum of b1, keeping the
  Python check. (B) When the citation is empty or unshown, fall back to the shown IDs; this hides
  a model fault behind code and weakens the provenance rule, so it is not recommended.

## Out of scope

The hidden splits (promotion, pilot, final: the gold custodian, outside the repository); B2 and B3
(they need a validated learned procedure); the planner condition (AD-38: "later"); the D10
fine-tune route; policy-valid success and closure beyond what findings 1 to 3 change (they are
measured again after H6-a and H6-b, and their causes go into the next record).
