"""Export a trained adapter to a served artifact: merge, GGUF, Modelfile, optional `ollama create`.

An adapter file is not a deployed improvement (plan 15.3, "Exported"): this script produces a
supported serving artifact, records its provenance, and leaves "locally served" to `evaluate.py`
after an Ollama restart.

    uv run python export.py --run runs/train-01 --out runs/export-01 --llama-cpp C:\\src\\llama.cpp

Steps: (1) merge the LoRA adapter into the bf16 base on the CPU (the 4-bit training copy cannot be
merged), (2) convert with llama.cpp's `convert_hf_to_gguf.py`, (3) copy the base model's chat
template from `ollama show <base> --modelfile` into `Modelfile.template`, (4) with `--create`,
run `ollama create`. Heavy packages are imported inside functions only. Nothing is uploaded.
Whether Ollama accepts the converted architecture is exactly what this stage tests; it is
not assumed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import shutil
import subprocess
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

LOG = logging.getLogger("pa.finetune.export")

GGUF_NAME = "pa-triage-ft.gguf"
OUTTYPES = ("f16", "bf16", "q8_0")
GGUF_MARKER = "@@GGUF_FILE@@"
TEMPLATE_MARKER = "@@BASE_TEMPLATE@@"
# Modelfile instructions that define how a prompt is rendered and where generation stops.
_SINGLE_LINE = ("RENDERER", "PARSER")


def extract_template_lines(modelfile_text: str) -> str:
    """The prompt-rendering part of a base model's Modelfile, copied verbatim.

    Keeps `TEMPLATE` (single or triple-quoted multi-line), `RENDERER`, `PARSER` and
    `PARAMETER stop ...`. Drops FROM, LICENSE, SYSTEM, MESSAGE, ADAPTER and every other
    PARAMETER (num_ctx is set by the template file). Returns "" if there is no template or
    renderer, which export treats as an error.
    """
    kept: list[str] = []
    lines = modelfile_text.splitlines()
    i = 0
    while i < len(lines):
        # Every instruction may open a triple-quoted block (TEMPLATE, LICENSE, SYSTEM ...); take
        # the whole block so text inside a dropped block is never mistaken for an instruction.
        block = [lines[i]]
        if lines[i].count('"""') % 2 == 1:
            while i + 1 < len(lines):
                i += 1
                block.append(lines[i])
                if '"""' in lines[i]:
                    break
        i += 1
        first = block[0]
        word = first.split(None, 1)[0].upper() if first.strip() else ""
        if word in {"TEMPLATE", *_SINGLE_LINE} or (
            word == "PARAMETER" and first.split()[1:2] == ["stop"]
        ):
            kept += block
    has_template = any(k.split(None, 1)[0].upper() in {"TEMPLATE", *_SINGLE_LINE} for k in kept)
    return "\n".join(kept) if has_template else ""


def render_modelfile(template_text: str, gguf_file: str, base_template: str) -> str:
    """Fill `Modelfile.template`; every marker must occur exactly once and be replaced."""
    for marker in (GGUF_MARKER, TEMPLATE_MARKER):
        if template_text.count(marker) != 1:
            raise ValueError(f"Modelfile.template must contain {marker} exactly once")
    if not base_template.strip():
        raise ValueError("the base model has no TEMPLATE or RENDERER to copy; refusing to export")
    return template_text.replace(GGUF_MARKER, gguf_file).replace(TEMPLATE_MARKER, base_template)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Merge, convert and register the tuned model.")
    parser.add_argument("--run", type=Path, required=True, help="train.py run directory")
    parser.add_argument("--out", type=Path, required=True, help="export directory (created)")
    parser.add_argument("--llama-cpp", type=Path, required=True, help="llama.cpp checkout")
    parser.add_argument("--outtype", choices=OUTTYPES, default="q8_0")
    parser.add_argument(
        "--ollama-base",
        required=True,
        help="Ollama tag of the SAME checkpoint train.py --base fine-tuned (template source)",
    )
    parser.add_argument("--name", default="pa-triage-ft:8k", help="Ollama tag for --create")
    parser.add_argument(
        "--template", type=Path, default=Path(__file__).with_name("Modelfile.template")
    )
    parser.add_argument("--create", action="store_true", help="run `ollama create` afterwards")
    return parser.parse_args(argv)


def _run(argv: list[str], cwd: Path | None = None) -> str:
    LOG.info("running: %s", " ".join(argv))
    # A fixed argv list, no shell, built from validated local paths and fixed words.
    done = subprocess.run(  # noqa: S603
        argv, cwd=cwd, check=True, capture_output=True, text=True, encoding="utf-8"
    )
    return done.stdout


def merge_adapter(base_id: str, adapter_dir: Path, merged_dir: Path) -> None:
    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer

    model = AutoModelForCausalLM.from_pretrained(
        base_id, dtype=torch.bfloat16, device_map={"": "cpu"}
    )
    merged = PeftModel.from_pretrained(model, str(adapter_dir)).merge_and_unload()
    merged.save_pretrained(str(merged_dir), safe_serialization=True)
    AutoTokenizer.from_pretrained(str(adapter_dir)).save_pretrained(str(merged_dir))


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run = json.loads((args.run / "run.json").read_text(encoding="utf-8"))
    if run.get("status") != "finished":
        raise SystemExit(f"training run is {run.get('status')!r}, not finished; nothing to export")
    convert = args.llama_cpp / "convert_hf_to_gguf.py"
    if not convert.is_file():
        raise SystemExit(f"{convert} not found; pass a llama.cpp checkout with --llama-cpp")
    ollama = shutil.which("ollama")
    if ollama is None:
        raise SystemExit("ollama is not on PATH")
    args.out.mkdir(parents=True, exist_ok=True)

    record: dict[str, Any] = {
        "stage": "export",
        "status": "started",
        "started_at": datetime.now(UTC).isoformat(),
        "train_run": {
            "base": run["base"],
            "dataset": run["dataset"],
            "tokenizer": run["tokenizer"],
            "adapter_files": run["adapter_files"],
        },
        "outtype": args.outtype,
        "ollama_base": args.ollama_base,
        "ollama_name": args.name,
    }
    export_path = args.out / "export.json"
    try:
        merged_dir = args.out / "merged"
        merge_adapter(run["base"]["id"], Path(run["adapter_dir"]), merged_dir)
        gguf = args.out / GGUF_NAME
        command = [sys.executable, str(convert), str(merged_dir)]
        _run([*command, "--outfile", str(gguf), "--outtype", args.outtype])
        record["gguf"] = {
            "file": gguf.name,
            "sha256": sha256_file(gguf),
            "bytes": gguf.stat().st_size,
        }
        base_modelfile = _run([ollama, "show", args.ollama_base, "--modelfile"])
        base_template = extract_template_lines(base_modelfile)
        record["base_template_sha256"] = hashlib.sha256(base_template.encode("utf-8")).hexdigest()
        modelfile = render_modelfile(
            args.template.read_text(encoding="utf-8"), f"./{gguf.name}", base_template
        )
        (args.out / "Modelfile").write_text(modelfile, encoding="utf-8", newline="\n")
        record["modelfile_sha256"] = hashlib.sha256(modelfile.encode("utf-8")).hexdigest()
        if args.create:
            _run([ollama, "create", args.name, "-f", "Modelfile"], cwd=args.out)
            record["ollama_created"] = args.name
        record["status"] = "exported"
    except Exception as exc:
        record["status"] = "failed"
        record["error"] = {"type": type(exc).__name__, "message": str(exc)[:500]}
        LOG.exception("export failed")
        raise
    finally:
        record["finished_at"] = datetime.now(UTC).isoformat()
        export_path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", "utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
