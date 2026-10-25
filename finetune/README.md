# finetune/ — D10 fine-tuning route probe

A separate, offline project that tests whether one bounded QLoRA run can be trained, exported,
served by the local Ollama and scored on held-out checks, on 8 GB of VRAM (plan 15.3, architecture
AD-14, FR-26). It is **not** part of the runtime lock: the root project does not depend on it and
nothing under `src/` imports it.

State when this was written: the dataset builder, the leakage tests and the three scripts exist
and compile; **nothing has been trained, exported or evaluated**, no package here has been
resolved or installed, and `finetune/uv.lock` does not exist (the planning container had no
package access). Every stage in
[`docs/probes/training-roundtrip.md`](../docs/probes/training-roundtrip.md) is `not_run`.

## What it does and does not claim

- Target: the tool-free triage extractor, prompt `triage-v1.1`, output `TriageExtraction`
  (`kind`, `commitment`, `owner_must_act`, `when_quote`, `destination_quote`,
  `origin_airport_quote`, `title`). Labels use exactly those names; a root test enforces it.
- Data: 20 training windows and 8 checks, fully synthetic (fictional names, places, vendors, no real
  numbers, addresses or chats). The checks share no template family and no synthetic identity with
  the training windows. Andrei reviews the labels before the result is quoted.
- A finished run is evidence about the route, not about the assistant. Declining loss is not
  evidence of improvement. A worse tuned model is a valid finding. An incomplete stage does not
  satisfy the submitted fine-tuning commitment (see the stage report).
- **Read the 8 scores accordingly (for Andrei).** Four of the six check families are renamed scenario
  types of training families (`review_meeting`/`meeting_invite`, `utility_bill`/`bill_invoice`,
  `report_deadline`/`deadline_form`, `chitchat`/`small_talk`): new names, places, dates and wording,
  same kind of task. `conference_trip` is a close variant of `flight_search`; only `easter_plan` is a
  held-out shape. A good score therefore shows that the tuned model handles fresh surface details,
  not new task types.
- 20 examples and 8 checks cannot support a population claim. The 200/40/60 study (X1) is out of
  scope here.

## Held-out discipline

`checks.inputs.jsonl` holds source windows only; `checks.labels.jsonl` is evaluator-only and
`evaluate.py` opens it after every model output has been captured. `build_check_requests`
refuses a row with any key besides `id` and `messages`. The request-file hash is stored in each
result. Permuting the label file leaves the requests byte-identical (root test).

## Run order (on the GPU machine, one GPU job at a time)

Stop the operational Ollama model first so training has the whole card (`ollama stop <model>`; close
anything else on the GPU).

```powershell
cd finetune
# One checkpoint for both sides of the comparison (plan 15.3). $Base is what train.py fine-tunes;
# $OllamaBase is the Ollama tag of that SAME checkpoint (template source for export, and the
# base/few-shot conditions below). Confirm the pairing; do not mix qwen3.5 with Qwen3-Instruct.
$Base       = "Qwen/Qwen3-4B-Instruct-2507"   # train.py default
$OllamaBase = "<ollama tag of that checkpoint>"  # unverified: pull it first, check `ollama show`
uv lock                                   # creates finetune/uv.lock (first time only)
uv sync --extra train                     # see "torch on Windows" below
uv run python dataset.py --out runs/data  # prints the three file hashes; same seed, same bytes
uv run python train.py  --data runs/data --out runs/train-01 --base $Base
uv run python export.py --run runs/train-01 --out runs/export-01 --llama-cpp C:\src\llama.cpp --ollama-base $OllamaBase --create
# restart Ollama now (quit it from the tray, start it again), then:
uv run python evaluate.py --data runs/data --model pa-triage-ft:8k --label tuned  --out runs/eval-tuned --confirm-restarted
uv run python evaluate.py --data runs/data --model $OllamaBase --label base-zero-shot --shots 0 --out runs/eval-base0 --confirm-restarted --allow-warm
uv run python evaluate.py --data runs/data --model $OllamaBase --label base-few-shot  --shots 3 --out runs/eval-base3 --confirm-restarted --allow-warm
```

`evaluate.py --format schema` (the default) sends the JSON schema as constrained decoding, which
is how the application calls the triage model (`NativeOutput(TriageExtraction)`). Repeat the tuned
and base conditions with `--format none` to see what the model learned without the grammar; report
both, and never mix the two in one table row.

`finetune/runs/` and `finetune/.venv/` are git-ignored (`finetune/.gitignore`). Adapters, merged
weights and `.gguf` files must never be committed; the pre-commit hook blocks `.gguf` and
`.safetensors`.

Copy the numbers into `docs/probes/training-roundtrip.md`; that document, not a chat message, is
the record.

## Choices to confirm on the machine (all unverified)

- **Base model.** `train.py --base` defaults to `Qwen/Qwen3-4B-Instruct-2507`, the earlier
  text-only option. The operational model is the Ollama `qwen3.5:4b` family; its Hugging Face
  counterpart (for example `Qwen/Qwen3.5-4B`) may need a newer `transformers` and a different Auto
  class, and neither fits on 8 GB until the first forward pass says so. The tuned model must be
  compared with the **same base checkpoint** it was tuned from, so `export.py
  --ollama-base` (now required) and the `evaluate.py` base conditions must name the Ollama tag of
  the `--base` checkpoint, and the stage report says which pairing was used.
- **Chat template.** Training renders the prompt with the tokenizer's chat template, thinking off,
  then appends the answer and the end token. `export.py` copies the serving template from
  `ollama show <base> --modelfile` instead of writing one. Compare the two renderings (the
  training run stores `first_prompt_sha256`) before trusting any score; a mismatch is a finding.
- **GGUF.** `export.py` merges the adapter into a bf16 copy on the CPU (about 8 GB of RAM) and
  converts with llama.cpp. Whether llama.cpp and Ollama accept the architecture is the "exported"
  and "locally served" test, not an assumption. `--outtype` is `q8_0` by default; check that it
  fits at `num_ctx 8192` with `ollama ps` (100% GPU).
- **torch on Windows.** The default PyPI torch wheel is CPU-only on Windows. Install a CUDA build
  from the PyTorch index that matches the driver (`uv pip install torch --index-url
  https://download.pytorch.org/whl/cu128` after `uv sync`, or a `[[tool.uv.index]]` entry) and
  record the version. `bitsandbytes` needs a Windows wheel for that CUDA version.
- **Package bounds** in `pyproject.toml` are lower bounds nobody has resolved. Record the resolved
  versions in the stage report.

## Guard rails in the scripts

- `train.py` exits before reading data unless CUDA is available; no CPU fallback. It verifies the
  dataset hashes against `manifest.json`, then logs configuration, hashes, token counts, per-step
  loss, peak memory and any error to `<out>/run.json`.
- `export.py` refuses a training run that did not finish, and refuses to write a Modelfile if the
  base model has no template to copy.
- `evaluate.py` accepts only a loopback `http` base URL (checked before any file or socket),
  needs `--confirm-restarted`, refuses a model that is already resident unless `--allow-warm`
  (use it for the base conditions only; the tuned model must be scored cold), runs buffered with
  thinking off at temperature 0 (schema-constrained unless `--format none`), and counts invalid, truncated, oversized and failed requests as
  failures among the 8.
- Nothing uploads data. The only outbound traffic is the base model download by `from_pretrained`
  (`--local-files-only` disables it) and the loopback Ollama calls. No personal data, no WhatsApp
  content and no real account is involved at any step.

## Files

| File | Purpose |
|---|---|
| `dataset.py` | stdlib-only builder, validators, manifest, request builder |
| `train.py` | QLoRA loop (about 20 steps), run log |
| `export.py` | merge, GGUF, Modelfile, optional `ollama create` |
| `evaluate.py` | scores the checks on a loopback Ollama |
| `Modelfile.template` | serving definition filled by `export.py` |
| `pyproject.toml` | own uv project; training stack only in the `train` extra |
