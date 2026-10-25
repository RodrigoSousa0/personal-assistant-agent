# Slice D10 — offline training-route project (dataset, leakage checks, scripts, stage report)

Read `docs/slices/CLOUD-SESSION-ENV.md` first: no local test runs are possible; CI is the gate.

## Brief

| Field | Value |
|---|---|
| Package / tasks | D10.1 (dataset + checks), D10.2–D10.4 (scripts only, not run); plan 15.3, 24.8 ("Gold and split custody", source-only held-out inference); architecture AD-14; FR-26 |
| Human owner / reviewer | Rodrigo (D10); Andrei reviews synthetic labels and the result |
| Base commit | branch head when the worktree is created |
| Branch | `slice/d10-finetune-route` |
| Mode | offline; **no training, no GPU, no model download, no lock resolution in this session** |

**Goal:** a separate `finetune/` project, never in the runtime lock, with a deterministic
stdlib-only dataset builder for 20 synthetic training windows and 8 disjoint checks, leakage and
label-permutation tests, ready-to-run train/export/evaluate scripts for Rodrigo's GPU, and a
stage-report template — so that D10's bounded route attempt is one command sequence away.

**Allowed paths:** new `finetune/` (`pyproject.toml`, `README.md`, `dataset.py`, `train.py`,
`export.py`, `evaluate.py`, `templates.py` or `data/` as you see fit, `Modelfile.template`),
new `docs/probes/training-roundtrip.md` (stage-report **template** with every stage marked
`not_run`), new root tests `tests/unit/test_finetune_dataset.py` (and similar). Nothing in
`src/`, no change to the root `pyproject.toml` or `uv.lock`.

**Design decisions (orchestrator, fixed):**

1. `finetune/pyproject.toml` is its own uv project (`requires-python = ">=3.12,<3.13"`), with the
   training stack only as an optional extra (`train = [...]` — list candidate packages with
   lower bounds and a comment that versions are unverified until Rodrigo locks them). **Do not
   create `finetune/uv.lock`** (no network here); the README tells Rodrigo to run
   `cd finetune && uv lock && uv sync --extra train`. The root project must not depend on it.
2. `dataset.py` uses the standard library only (root tests import it by file path with
   `importlib.util.spec_from_file_location`, so no package install is needed). It builds windows
   from small synthetic template families (fictional names, no real numbers/addresses) covering
   travel, deadline, bill, meeting and no-action, including missing/ambiguous fields and
   abstention ("Natal" stays an uncertain label; no invented dates or airports). Labels use exactly
   the field names of `pa.core.models.TriageExtraction` (`kind`, `commitment`, `owner_must_act`,
   `when_quote`, `destination_quote`, `origin_airport_quote`, `title`); a root test asserts the
   field set equals `TriageExtraction.model_fields`, and that every label validates as a
   `TriageExtraction` and every non-null quote occurs verbatim in its window.
3. Splits: 20 train / 8 check windows; **disjoint by template family and by synthetic identity**
   (no family or person name appears in both); deterministic for a fixed seed; output JSONL in a
   chat-message format (system prompt, user window, assistant JSON label for train; checks
   written as two files: `checks.inputs.jsonl` with source windows only and
   `checks.labels.jsonl` evaluator-only).
4. Leakage and permutation: `build_check_requests(inputs)` builds the inference requests from
   source windows only; a test proves permuting `checks.labels.jsonl` leaves the requests
   byte-identical, and that no label string occurs in the request file beyond the window text.
   Duplicate windows across splits are rejected; manifest hashes (SHA-256 of each file) are
   written to `manifest.json`.
5. `train.py` / `export.py` / `evaluate.py`: import heavy packages **inside functions** only so
   ruff/compile stay clean without them; refuse to run without CUDA (`train.py`) or without a
   loopback Ollama (`evaluate.py`, base URL must be loopback); log config, dataset hashes,
   steps, losses, peak memory, errors; `train.py` defaults to ~20 QLoRA steps on a configurable
   base (`--base`, documented candidates: the operational `qwen3.5:4b` family and the earlier
   text-only Qwen3-4B-Instruct-2507 option, both **unverified** for 8 GB); `export.py` writes a
   GGUF/adapter plus a Modelfile from `Modelfile.template` with the same chat template and
   `num_ctx 8192`; `evaluate.py` runs the 8 checks **after a serving restart**, buffered JSON,
   thinking off, counts invalid/truncated outputs as failures, and writes a result table.
   Nothing in these scripts uploads data anywhere.
6. `docs/probes/training-roundtrip.md`: the stage table from plan 15.3 (environment ready,
   training attempted/finished, exported, locally served, evaluated, selected/integrated) with
   every row `not_run`, the exact commands to fill it, and the rule that an incomplete stage does
   not satisfy the submitted fine-tuning commitment.

**Acceptance (each maps to a test):** (1) deterministic build (same seed → same bytes);
(2) 20/8 counts and family/identity disjointness; (3) TriageExtraction parity and verbatim
quotes; (4) label permutation leaves requests identical; (5) duplicate window across splits
rejected; (6) `train.py`/`export.py`/`evaluate.py` compile and import without heavy packages
(`py_compile` in CI via a root test that compiles them), and `evaluate.py` refuses a
non-loopback URL (pure function test).

**Out of scope:** running anything on a GPU, X1 (200/40/60 study), choosing the final base model.

## Implementer report

**Branch** `slice/d10-finetune-route`, base `1ec9515`. Nothing was trained, exported or evaluated;
no package was installed; `finetune/uv.lock` does not exist. Hosted CI is the gate for the root
suite.

**Files.** `finetune/dataset.py` (stdlib only), `train.py`, `export.py`, `evaluate.py`,
`Modelfile.template`, `pyproject.toml` (own uv project, training stack only in the `train` extra,
bounds unverified), `README.md`, `.gitignore` (`runs/`, `.venv/`);
`docs/probes/training-roundtrip.md` (six stage rows from plan 15.3, all `not_run`, commands, result
and environment templates); `tests/unit/test_finetune_dataset.py` (19 tests),
`test_finetune_scripts.py` (59), `test_finetune_parity.py` (8; needs `pa`, written but not
runnable here).

**Dataset.** Seed 20261025: 20 train windows from 8 template families, 8 checks from 6 other
families; name, place, vendor, airport, date and time-slot pools are disjoint and re-checked
against the window text. Two runs of `python3.12 finetune/dataset.py --out <dir>` gave identical
bytes (`diff -r` clean): `train.jsonl` e17f8158be20...f9b5, `checks.inputs.jsonl` 2a2e96cb3a98...9f66,
`checks.labels.jsonl` a970e9c6243f...4d94d9 (full values pinned in
`test_default_seed_output_is_pinned`).

**Acceptance to tests**

1. Deterministic build: `test_same_seed_gives_identical_bytes_and_other_seed_differs`,
   `test_default_seed_output_is_pinned`, `test_command_line_writes_the_files_and_prints_the_hashes`.
2. 20/8 and disjointness: `test_twenty_train_and_eight_check_windows`,
   `test_splits_share_no_template_family`,
   `test_splits_share_no_synthetic_identity_in_metadata_or_text`,
   `test_validation_rejects_an_identity_leaking_across_splits`,
   `test_validation_rejects_a_shared_family`.
3. Parity and verbatim quotes (parity file, CI only):
   `test_label_fields_are_exactly_the_triage_extraction_fields_in_order`,
   `test_every_label_and_every_training_answer_validates_as_triage_extraction`,
   `test_every_non_null_quote_occurs_verbatim_in_its_rendered_window`,
   `test_prompt_and_version_are_the_applications_triage_prompt`,
   `test_every_user_turn_is_what_the_application_would_render`; stdlib-side quote and label
   validators: `test_every_non_null_quote_occurs_verbatim_and_validators_bite`.
4. Permutation: `test_permuting_the_labels_leaves_the_requests_byte_identical` (0 and 3 shots),
   `test_building_requests_never_opens_the_labels_file`,
   `test_no_label_string_occurs_in_the_request_bytes_beyond_the_window_text`,
   `test_request_builder_refuses_rows_that_carry_anything_but_the_source_window`,
   `test_requests_are_the_same_whatever_the_labels_say` (through `evaluate.main`).
5. Duplicates: `test_a_duplicate_window_across_splits_is_rejected_ignoring_case_and_spacing`,
   `test_a_check_window_copied_from_training_fails_validation`.
6. Compile, import, loopback: `test_script_compiles`,
   `test_module_level_imports_are_standard_library_only`,
   `test_dataset_module_uses_the_standard_library_everywhere`,
   `test_importing_the_scripts_does_not_pull_in_the_training_stack`,
   `test_loopback_urls_are_accepted`, `test_other_urls_are_refused`,
   `test_a_non_loopback_url_exits_before_any_file_or_socket`.

**Checks run here.** `ruff check .`: All checks passed (ruff 0.16.9; CI uses 0.17.1).
`ruff format --check .`: 214 files already formatted. `py_compile` on the four scripts and three
test files: ok. The preinstalled pytest 9.1.1 (`--noconftest -o addopts=""`, no `pa`/pydantic)
on the dataset and scripts test files: 78 passed; eight mutations (accept extra request keys, read
the labels file, ignore the seed, leak a name across splits, accept any URL, ignore `done_reason`,
change a count, create the output directory before the CUDA check) were each caught by a failing
test. Prompt equality with `src/pa/ingest/triage_prompt.py` and byte-for-byte rendering of all 28
windows through its `message_line`/`render_user_prompt` were verified by loading that stdlib-only
file by path. `evaluate.py` was run end to end against a throwaway loopback fake server (not
committed). Not verified: `test_finetune_parity.py` (needs pydantic), pyright beyond import errors,
the full pytest run, pre-commit hooks, and everything in `train.py`/`export.py` that touches torch,
transformers, peft, bitsandbytes, llama.cpp or Ollama.

**Assumptions and open points**

- Two label judgement calls for Andrei: an unanswered reminder is `commitment none` with
  `owner_must_act true`; an agreed meeting is `confirmed` with `owner_must_act false`.
- The application calls `NativeOutput(TriageExtraction)`, so `evaluate.py --format schema`
  (default) sends a hand-written equivalent JSON schema, compared with `model_json_schema()` in the
  parity test (CI only). Training does not include that schema text.
- `train.py` is a plain loop (transformers, peft, bitsandbytes), not a trainer library;
  `from_pretrained(dtype=...)` needs transformers 4.56 or newer. Default base is
  Qwen3-4B-Instruct-2507; the qwen3.5 Hugging Face counterpart may need a newer transformers and
  another Auto class. All package bounds are unverified. The comparison base must be the same
  checkpoint the tuned model came from.
- Agreement between the training chat template (tokenizer, thinking off) and the served one
  (copied verbatim from `ollama show --modelfile`) is not proven; the run logs the template hash and
  `first_prompt_sha256` so a mismatch is visible.
- `export.py` assumes llama.cpp converts the architecture and Ollama loads the GGUF; those are the
  stage tests, not assumptions to rely on.
- `noqa` use: `S311` (seeded generator for reproducibility) in `dataset.py` and `train.py`, `S603`
  (fixed argv list, no shell) in `export.py`, `E501` on the copied prompt. If CI's ruff 0.17.1
  disagrees, RUF100 or an S-rule error names the line.
- No shared contract changes requested.

**Review round 1 fixes**

1. The three pinned SHA-256 strings in `test_default_seed_output_is_pinned` each have
   `# pragma: allowlist nextline secret` on the line above (`.secrets.baseline` untouched). A grep of
   `finetune/`, the three test files and both docs found no other 32+ hex literal.
2. `evaluate.py`: `query_model` catches `OSError`, `RuntimeError`, `ValueError` and
   `http.client.HTTPException`; `read_reply` rejects a non-object reply, a non-object `message`,
   non-text content or `done_reason`, and ignores non-integer token counts; each is an `error` case
   inside the 8. `captured.json` (outputs and metadata, no labels) is rewritten after every answer, so
   a late crash keeps them. Tests: `test_a_malformed_reply_is_rejected_by_read_reply`,
   `test_read_reply_keeps_only_well_typed_fields`,
   `test_transport_and_shape_failures_are_failed_checks_not_crashes`,
   `test_a_late_crash_keeps_the_outputs_captured_so_far`.
3. `evaluate.py` refuses to send a request whose conservative estimate (UTF-8 bytes plus 256) exceeds
   6,144, and scores it `oversized`. The post-send `prompt_eval_count` check stays, with a comment that
   it is advisory (after silent truncation the server reports the kept tokens). Test:
   `test_the_prompt_bound_is_checked_before_sending` (20 shots, nothing sent, 8 oversized).
4. `--shots` above the training rows raises `ShotCountError`; `evaluate.py` prints it and exits 2
   before contacting the server. Test: `test_more_shots_than_training_rows_is_refused_not_clipped`.
5. README and stage report commands use one `$Base` / `$OllamaBase` pair for train, export and the
   base conditions; `export.py --ollama-base` is now required (no default that could pair the wrong
   checkpoint; `test_export_needs_the_ollama_counterpart_of_the_trained_checkpoint`). The open
   decision about which checkpoint stays.
6. README and stage report carry the note for Andrei about renamed scenario types (I describe
   `conference_trip` as a close variant of `flight_search`).
7. Result files are written with `newline="\n"` (`test_result_files_use_lf_line_endings`).

Local run after the fixes: ruff check and format clean; the preinstalled pytest on the dataset and
scripts files gave 93 passed (five new mutations each caught). Parity file still CI only.

## Review

## Integration (orchestrator)

- Review: independent `slice-reviewer` **changes required** (likely detect-secrets hit on pinned
  hashes; evaluate.py transport/oversize/shots robustness; base-checkpoint docs; family-overlap
  note for Andrei). Fixed in `cea7689`; the orchestrator read the pragma fix. CI then flagged a
  second detect-secrets hit (a synthetic `user:pw@` URL in the loopback test), allowlisted with a
  reason by the orchestrator in `8097b66`.
- Merged as `f483046` (`--no-ff`).
- Checks on the integrated commit `b06d257`, hosted CI run 40232829217 (no local test run is
  possible in this session): ruff, format, pyright and pytest **success on Windows and Ubuntu**;
  Ubuntu `1590 passed, 25 skipped, 6 deselected in 38.67s` (skips are Windows-only Edge/ACL
  tests); hygiene (pre-commit incl. detect-secrets) success. No model call, no `-m local_model`
  run due (all model use is `FunctionModel`/`TestModel`).
- Not done here (no GPU, no PyPI): `finetune/uv.lock`, training, export, Ollama import, the
  post-restart check run. Every stage in `docs/probes/training-roundtrip.md` is `not_run`.
- Human minutes: not reported; AI elapsed ≈ 18 + 3 min implementation, 4 min review; GPU 0.
