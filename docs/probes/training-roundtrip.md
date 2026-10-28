# D10 training round trip — stage report (template, nothing run)

Status on 25 October 2026: **no stage has been run.** The project in `finetune/` was written and
checked in a container with no package access and no GPU: the dataset builder runs and is tested,
the three scripts only compile. Every row below is `not_run` until Rodrigo runs the commands on the
GPU machine and pastes the evidence. Nobody else may mark a row.

**Rule (plan 15.3, FR-26).** An incomplete stage is reported honestly and does not satisfy the
submitted promise of a finished fine-tuned extractor. A saved adapter is not an exported model, an
exported file is not a served model, declining loss is not an improvement, and a tuned model that
scores worse than its base is a valid research finding, not a failure to hide. Only the last
`evaluated` and `selected / integrated` rows can support a claim about the assistant, and then only
for 8 synthetic checks.

Status values: `not_run`, `attempted`, `passed`, `failed` (with the error), `blocked` (with the
reason). Do not use `done`.

## Stage table

| Stage | Evidence needed before claiming it | Status | Evidence (paste: file, hash, number) |
|---|---|---|---|
| 1. Environment ready | Separate lock `finetune/uv.lock`, actual GPU/driver/CUDA/library versions, one successful base forward pass | `passed` (27 Oct 2026) | `finetune/uv.lock` (67 packages; torch from the PyTorch cu128 index only); RTX 4070 Laptop 8 GB, driver 617.14 (CUDA 13.4 capable); torch 2.11.0+cu128, transformers 5.21.0, peft 0.21.2, bitsandbytes 0.50.2, accelerate 1.15.0, safetensors 0.8.0; base forward and backward passes ran in training (stage 2) |
| 2. Training attempted / finished | `runs/train-01/run.json`: configuration, dataset hashes, steps, losses, peak memory, errors, adapter file hashes, base id and commit, chat-template hash; `status: finished` for "finished"; declining loss alone is insufficient | `passed` (27 Oct 2026) | `run.json` status `finished`; base `Qwen/Qwen3-4B-Instruct-2507` (Qwen3ForCausalLM; commit not recorded by the script); QLoRA NF4, bf16 compute, rank 16, alpha 32, lr 2e-4, 20 steps x grad-accum 2, max_seq_len 2048, seed 20261025; 33,030,144 trainable parameters; 20 training windows, 8,095 tokens (longest 422); dataset hashes train `e17f8158…`, checks.inputs `2a2e96cb…`, checks.labels `a970e9c6…`; chat template sha256 `64f85b19…`, first prompt sha256 `dc4df449…`; loss 2.44 at step 1 to 0.02 at step 20 (declining loss on 20 examples is memorisation, not evidence of improvement); peak GPU memory 5,563 MiB; no errors; about 35 s of training after the base download |
| 2b. Retrained for `triage-v1.3` | The application prompt changed (28 Oct, `triage-v1.3`); the dataset copy moved with it (parity test), so `train-01` no longer matches the app | `passed` (28 Oct 2026) | `runs/data-v13`: train `bcab8583…`, checks.inputs `c9635cab…`, checks.labels `a970e9c6…` (labels unchanged); `runs/train-02/run.json` status `finished`, same configuration and seed as train-01, loss 2.32 at step 1 to 0.015 at step 20, peak GPU memory about 5.7 GB. **Export `train-02`, not `train-01`** (stages 3 to 5 below use `runs/train-02` and `runs/data-v13`). |
| 3. Exported | `runs/export-01/export.json`: GGUF hash, template provenance, Modelfile hash; not merely a saved adapter | `not_run` | |
| 4. Locally served | `ollama create` succeeded, the model loads at `num_ctx 8192` (`ollama ps`: 100% GPU) and returns valid structured output **after an Ollama restart** | `not_run` | |
| 5. Evaluated | `results.md` for base zero-shot, base few-shot and tuned on the same 8 checks, including invalid, truncated and failed outputs | `not_run` | |
| 6. Selected / integrated | Evidence supports choosing tuned or base; runtime version and rollback route recorded | `not_run` | |

## Commands that fill the table

Run in `finetune/` (full instructions and caveats in `finetune/README.md`). Stop the operational
model first; one GPU job at a time.

```powershell
# Same checkpoint on both sides of the comparison (plan 15.3): $Base is fine-tuned, $OllamaBase is
# the Ollama tag of that SAME checkpoint (unverified until pulled and compared).
$Base       = "Qwen/Qwen3-4B-Instruct-2507"
$OllamaBase = "<ollama tag of that checkpoint>"
uv lock; uv sync --extra train                       # stage 1; record `uv pip list` and `nvidia-smi`
uv run python dataset.py --out runs/data             # prints the three file hashes (same on every run)
uv run python train.py  --data runs/data --out runs/train-01 --base $Base          # stage 2
uv run python export.py --run runs/train-02 --out runs/export-02 --llama-cpp <llama.cpp> --ollama-base $OllamaBase --create   # stages 3 and 4
# restart Ollama, then (tuned scored cold; base conditions may use --allow-warm):
uv run python evaluate.py --data runs/data-v13 --model pa-triage-ft:8k --label tuned --out runs/eval-tuned --confirm-restarted
uv run python evaluate.py --data runs/data-v13 --model $OllamaBase --label base-zero-shot --shots 0 --out runs/eval-base0 --confirm-restarted --allow-warm
uv run python evaluate.py --data runs/data-v13 --model $OllamaBase --label base-few-shot --shots 3 --out runs/eval-base3 --confirm-restarted --allow-warm
```

The default `--format schema` mirrors the application's constrained `NativeOutput` call. If time
allows, repeat the tuned and base conditions with `--format none` and report them as separate
rows; the output format is part of each result's metadata.

## Held-out check discipline

- The checks share no template family and no synthetic identity with the training windows; the
  manifest lists both per window and a root test re-checks it against the window text.
- **For Andrei, when reading the 8 scores:** four of the six check families are renamed scenario
  types of training families (`review_meeting`/`meeting_invite`, `utility_bill`/`bill_invoice`,
  `report_deadline`/`deadline_form`, `chitchat`/`small_talk`): new names, places, dates and wording,
  same kind of task. `conference_trip` is a close variant of `flight_search`; only `easter_plan` is a
  held-out shape. A good score therefore shows that the tuned model handles fresh surface details,
  not new task types.
- Requests contain the declared system prompt and source windows (plus training examples for
  few-shot) only. The result JSON stores the SHA-256 of the request bytes, so two runs can be shown
  to have received identical input.
- Expected fields are read after the outputs are captured. Invalid JSON, schema violations,
  `done_reason` other than `stop`, oversized prompts and transport errors count as failures among
  the 8.

## Result table (fill from `results.md`; leave blank until a run exists)

| Condition | Model / tag | Exact (of 8) | Valid | Invalid | Truncated | Unsupported quotes | Abstention kept | Notes |
|---|---|---:|---:|---:|---:|---:|---:|---|
| base zero-shot | | | | | | | | |
| base few-shot | | | | | | | | |
| tuned | | | | | | | | |

## Environment record (fill in)

| Item | Value |
|---|---|
| GPU, VRAM, driver, CUDA | |
| Python / uv | |
| torch, transformers, peft, bitsandbytes, accelerate | |
| llama.cpp commit | |
| Ollama version | |
| Base checkpoint (Hugging Face id and commit) and its Ollama counterpart | |
| Dataset hashes (`train.jsonl`, `checks.inputs.jsonl`, `checks.labels.jsonl`) | |
| Seed, steps, learning rate, LoRA rank | |
| Peak GPU memory during training | |

## Open decisions for Rodrigo and Andrei

- Which base checkpoint is the comparison base (the operational `qwen3.5:4b` family or the earlier
  text-only Qwen3-4B-Instruct-2507); both are unverified for 8 GB. The commands above use one
  `$Base`/`$OllamaBase` pair so the base and tuned conditions share a checkpoint; changing it
  means changing both.
- Andrei's review of the 28 synthetic labels (`finetune/dataset.py`) before any score is quoted.
- Whether a failed or partial attempt is reported as a feasibility finding and the 200/40/60
  study (X1) is rescoped, per plan 15.3.
