"""Command-line entry point (`pa`)."""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Sequence
from pathlib import Path

import httpx

from pa import __version__
from pa.ops.config import Settings
from pa.ops.doctor import (
    REQUEST_TIMEOUT_S,
    Status,
    check_ollama_host,
    format_report,
    has_failures,
    run_checks,
)
from pa.ops.probes import context_probe, runtime_probe, thinking_probe, write_report

PROBES = ("runtime", "context", "thinking")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pa", description="Personal Assistant Agent")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    doctor = commands.add_parser("doctor", help="check the local development environment")
    doctor.add_argument(
        "--load",
        action="store_true",
        help="load the agent model and check its running context and GPU placement",
    )

    probe = commands.add_parser("probe", help="measure the runtime or local model (gate G0)")
    probe.add_argument("name", choices=PROBES)
    probe.add_argument("--out", type=Path, help="write the JSON report into this directory")
    probe.add_argument("--runs", type=int, default=3, help="runs per setting (thinking probe)")
    return parser


def _probe(settings: Settings, name: str, runs: int) -> dict[str, object]:
    with httpx.Client(base_url=settings.ollama_url, timeout=REQUEST_TIMEOUT_S) as client:
        if name == "runtime":
            return runtime_probe(client, settings)
        if name == "context":
            return context_probe(client, settings)
        return thinking_probe(client, settings, runs=runs)


def main(argv: Sequence[str] | None = None) -> int:
    os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
    args = build_parser().parse_args(argv)
    settings = Settings()
    if args.command == "doctor":
        checks = run_checks(settings, load=args.load)
        print(format_report(checks))
        return 1 if has_failures(checks) else 0
    if args.command == "probe":
        host = check_ollama_host(settings)
        if host.status is Status.FAIL:
            print(host.detail)
            return 1
        report = _probe(settings, args.name, args.runs)
        if args.out is not None:
            print(f"wrote {write_report(report, args.out)}")
        else:
            print(json.dumps(report, indent=2, sort_keys=True))
        return 1 if "error" in report else 0
    return 2
