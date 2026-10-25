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

## Review

## Integration (orchestrator)
