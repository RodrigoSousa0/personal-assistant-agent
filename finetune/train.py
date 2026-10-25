"""QLoRA smoke training for the D10 route probe: about 20 optimiser steps on 20 synthetic windows.

Run from this directory on the GPU machine after `uv sync --extra train`:

    uv run python dataset.py --out runs/data
    uv run python train.py --data runs/data --out runs/train-01

Plain transformers + peft + bitsandbytes with a small explicit loop, so there is no trainer
library whose arguments change between releases. Heavy packages are imported inside functions
only: this file compiles, imports and passes the root test suite without any of them installed.

The run refuses to start without CUDA (no CPU fallback: a CPU run proves nothing about the 8 GB
route). It logs configuration, dataset hashes, per-step loss, peak GPU memory, library versions and
any error to `<out>/run.json`. Nothing is uploaded; the only network use is the base model
download from the Hugging Face hub that `from_pretrained` performs, and `--local-files-only`
turns even that off.

A declining loss is not an improvement claim (plan 15.3): only `evaluate.py` on the held-out
checks, after export and a serving restart, can support one.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import logging
import os
import random
import sys
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

LOG = logging.getLogger("pa.finetune.train")

# Unverified candidates: neither has been loaded on the 8 GB card yet. The operational model is the
# Ollama `qwen3.5:4b` family; its Hugging Face counterpart (for example `Qwen/Qwen3.5-4B`) may
# need a newer transformers and a different Auto class than the text-only default below. The
# earlier text-only option is Qwen3-4B-Instruct-2507, which is the default here.
DEFAULT_BASE = "Qwen/Qwen3-4B-Instruct-2507"
MAX_PROMPT_TOKENS = 6144  # AGENTS.md budget for the 8k profile; a longer window is an error
IGNORE_INDEX = -100


def load_dataset_module() -> ModuleType:
    """`dataset.py` next to this file, loaded by path so the script works from any directory."""
    name = "pa_finetune_dataset"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name("dataset.py"))
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load dataset.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look the module up while it executes
    spec.loader.exec_module(module)
    return module


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="QLoRA smoke training on the synthetic windows.")
    parser.add_argument("--data", type=Path, required=True, help="dataset.py output directory")
    parser.add_argument("--out", type=Path, required=True, help="run directory (created)")
    parser.add_argument("--base", default=DEFAULT_BASE, help="Hugging Face id or local path")
    parser.add_argument("--max-steps", type=int, default=20, help="optimiser steps")
    parser.add_argument("--grad-accum", type=int, default=2, help="micro-batches (size 1) per step")
    parser.add_argument("--lr", type=float, default=2e-4)
    parser.add_argument("--rank", type=int, default=16)
    parser.add_argument("--alpha", type=int, default=32)
    parser.add_argument("--dropout", type=float, default=0.05)
    parser.add_argument("--max-seq-len", type=int, default=2048)
    parser.add_argument("--seed", type=int, default=20261025)
    parser.add_argument("--local-files-only", action="store_true", help="never touch the network")
    return parser.parse_args(argv)


def require_cuda() -> Any:
    """Return the imported torch module, or exit with a reason. Runs before any data is read."""
    try:
        import torch
    except ImportError as exc:
        raise SystemExit(
            "the training stack is not installed: run `uv sync --extra train` in finetune/"
        ) from exc
    if not torch.cuda.is_available():
        raise SystemExit("CUDA is not available; refusing to train (there is no CPU fallback)")
    return torch


# --- Pure helpers (unit-tested in the root suite) -----------------------------------------------


def plan_steps(n_examples: int, max_steps: int, grad_accum: int, seed: int) -> list[list[int]]:
    """Which example indices feed each optimiser step: seeded epoch shuffles, no example twice in
    an epoch, so 20 steps x 2 micro-batches over 20 windows is exactly two epochs."""
    if min(n_examples, max_steps, grad_accum) < 1:
        raise ValueError("examples, steps and grad_accum must be positive")
    rng = random.Random(f"{seed}:order")  # noqa: S311 - reproducible shuffling, not a secret
    queue: list[int] = []
    steps: list[list[int]] = []
    for _ in range(max_steps):
        micro: list[int] = []
        while len(micro) < grad_accum:
            if not queue:
                queue = list(range(n_examples))
                rng.shuffle(queue)
            micro.append(queue.pop())
        steps.append(micro)
    return steps


def mask_prompt_labels(prompt_ids: Sequence[int], full_ids: Sequence[int]) -> list[int]:
    """Loss on the answer only: prompt positions get the ignore index.

    The prompt must be an exact prefix of the full sequence; otherwise tokenising the two strings
    separately merged tokens across the boundary and the mask would be off by some tokens.
    """
    n = len(prompt_ids)
    if list(full_ids[:n]) != list(prompt_ids) or len(full_ids) <= n:
        raise ValueError("prompt tokens are not a strict prefix of the full sequence")
    return [IGNORE_INDEX] * n + list(full_ids[n:])


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def library_versions(names: Sequence[str]) -> dict[str, str]:
    from importlib import metadata

    versions: dict[str, str] = {}
    for name in names:
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[name] = "not installed"
    return versions


def _write_run(path: Path, record: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(record, indent=2, ensure_ascii=False, sort_keys=True) + "\n", "utf-8"
    )


# --- Training -----------------------------------------------------------------------------------


def encode_example(
    tokenizer: Any, messages: Sequence[dict[str, str]]
) -> tuple[list[int], list[int]]:
    """Token ids and labels for one system/user/assistant row.

    The prompt is rendered exactly as inference renders it (generation prompt, thinking off) and
    the answer plus the end-of-sequence token follows, so training and serving see one format.
    """
    prompt = tokenizer.apply_chat_template(
        list(messages[:-1]), tokenize=False, add_generation_prompt=True, enable_thinking=False
    )
    answer = messages[-1]["content"] + tokenizer.eos_token
    prompt_ids = tokenizer(prompt, add_special_tokens=False)["input_ids"]
    full_ids = tokenizer(prompt + answer, add_special_tokens=False)["input_ids"]
    if len(prompt_ids) > MAX_PROMPT_TOKENS:
        raise ValueError(
            f"prompt has {len(prompt_ids)} tokens, over the {MAX_PROMPT_TOKENS} budget"
        )
    return full_ids, mask_prompt_labels(prompt_ids, full_ids)


def train(args: argparse.Namespace, torch: Any, record: dict[str, Any]) -> None:
    from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig

    ds = load_dataset_module()
    manifest = ds.verify_manifest(args.data, (ds.TRAIN_FILE,))  # never opens a check file
    rows = ds.read_jsonl(args.data / ds.TRAIN_FILE)
    record["dataset"] = {
        "files": manifest["files"],
        "seed": manifest["seed"],
        "prompt_version": manifest["prompt_version"],
        "system_prompt_sha256": manifest["system_prompt_sha256"],
        "n_train": len(rows),
    }
    random.seed(args.seed)
    torch.manual_seed(args.seed)
    use_bf16 = torch.cuda.is_bf16_supported()
    compute_dtype = torch.bfloat16 if use_bf16 else torch.float16
    record["environment"] = {
        "gpu": torch.cuda.get_device_name(0),
        "gpu_total_mib": torch.cuda.get_device_properties(0).total_memory // 2**20,
        "compute_dtype": str(compute_dtype),
        "torch": torch.__version__,
        "libraries": library_versions(
            ["transformers", "peft", "bitsandbytes", "accelerate", "safetensors"]
        ),
    }

    tokenizer = AutoTokenizer.from_pretrained(args.base, local_files_only=args.local_files_only)
    template = tokenizer.chat_template or ""
    record["tokenizer"] = {
        "chat_template_sha256": hashlib.sha256(template.encode("utf-8")).hexdigest(),
        "eos_token": tokenizer.eos_token,
    }
    examples = [encode_example(tokenizer, row["messages"]) for row in rows]
    longest = max(len(ids) for ids, _ in examples)
    if longest > args.max_seq_len:
        raise ValueError(f"longest example has {longest} tokens, over --max-seq-len")
    record["tokens"] = {"longest": longest, "total": sum(len(ids) for ids, _ in examples)}
    first_prompt = tokenizer.apply_chat_template(
        list(rows[0]["messages"][:-1]),
        tokenize=False,
        add_generation_prompt=True,
        enable_thinking=False,
    )
    # Export compares the served template's rendering with this hash (same-template requirement).
    record["tokenizer"]["first_prompt_sha256"] = hashlib.sha256(
        first_prompt.encode("utf-8")
    ).hexdigest()

    quant = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_use_double_quant=True,
        bnb_4bit_compute_dtype=compute_dtype,
    )
    model = AutoModelForCausalLM.from_pretrained(
        args.base,
        quantization_config=quant,
        device_map={"": 0},
        dtype=compute_dtype,
        local_files_only=args.local_files_only,
    )
    record["base"] = {
        "id": args.base,
        "commit": getattr(model.config, "_commit_hash", None),
        "architecture": model.config.architectures,
    }
    model = prepare_model_for_kbit_training(model)  # also turns on gradient checkpointing
    lora = LoraConfig(
        r=args.rank,
        lora_alpha=args.alpha,
        lora_dropout=args.dropout,
        target_modules="all-linear",
        task_type="CAUSAL_LM",
    )
    model = get_peft_model(model, lora)
    trainable = sum(p.numel() for p in model.parameters() if p.requires_grad)
    record["trainable_parameters"] = trainable
    LOG.info("trainable parameters: %d", trainable)

    optimiser = torch.optim.AdamW(
        [p for p in model.parameters() if p.requires_grad], lr=args.lr, weight_decay=0.0
    )
    scaler = torch.amp.GradScaler("cuda", enabled=not use_bf16)
    device = torch.device("cuda", 0)
    model.train()
    torch.cuda.reset_peak_memory_stats()
    record["steps"] = []
    plan = plan_steps(len(examples), args.max_steps, args.grad_accum, args.seed)
    for step, indices in enumerate(plan, start=1):
        started = time.monotonic()
        total = 0.0
        for index in indices:
            ids, labels = examples[index]
            input_ids = torch.tensor([ids], device=device)
            with torch.autocast(device_type="cuda", dtype=compute_dtype):
                out = model(
                    input_ids=input_ids,
                    attention_mask=torch.ones_like(input_ids),
                    labels=torch.tensor([labels], device=device),
                )
            loss = out.loss / len(indices)
            if not torch.isfinite(loss):
                raise FloatingPointError(f"non-finite loss at step {step}")
            scaler.scale(loss).backward()
            total += float(loss.detach())
        scaler.unscale_(optimiser)
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        scaler.step(optimiser)
        scaler.update()
        optimiser.zero_grad(set_to_none=True)
        entry = {
            "step": step,
            "examples": indices,
            "loss": round(total, 6),
            "peak_memory_mib": torch.cuda.max_memory_allocated() // 2**20,
            "seconds": round(time.monotonic() - started, 2),
        }
        record["steps"].append(entry)
        LOG.info("step %d loss %.4f peak %d MiB", step, total, entry["peak_memory_mib"])

    adapter_dir = args.out / "adapter"
    model.save_pretrained(str(adapter_dir))
    tokenizer.save_pretrained(str(adapter_dir))
    record["adapter_dir"] = str(adapter_dir)
    record["adapter_files"] = {
        p.name: sha256_file(p) for p in sorted(adapter_dir.iterdir()) if p.is_file()
    }


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    torch = require_cuda()  # before any file is read or created
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    args.out.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(args.out / "train.log")],
    )
    record: dict[str, Any] = {
        "stage": "training",
        "status": "started",
        "started_at": datetime.now(UTC).isoformat(),
        "config": {k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items()},
    }
    run_path = args.out / "run.json"
    _write_run(run_path, record)
    try:
        train(args, torch, record)
        record["status"] = "finished"
    except Exception as exc:
        # Type and message only: never a prompt, a window or a label.
        record["status"] = "failed"
        record["error"] = {"type": type(exc).__name__, "message": str(exc)[:500]}
        LOG.exception("training failed")
        raise
    finally:
        record["finished_at"] = datetime.now(UTC).isoformat()
        _write_run(run_path, record)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
