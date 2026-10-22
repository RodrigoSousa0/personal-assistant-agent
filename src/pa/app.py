"""Command-line entry point (`pa`)."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from pa import __version__
from pa.ops.config import Settings
from pa.ops.doctor import format_report, has_failures, run_checks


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
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "doctor":
        checks = run_checks(Settings(), load=args.load)
        print(format_report(checks))
        return 1 if has_failures(checks) else 0
    return 2
