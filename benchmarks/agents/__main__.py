"""Prepare overlay tasks, score frozen outputs or summarize agent measurements."""

import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from .media import CASES, generate, score
from .metrics import summarize, validate_usage


def prepare(directory, case):
    # Generate once so both arms receive byte-identical containers.
    inputs = directory / case / "intercut"
    generate(inputs, case)
    shutil.copytree(inputs, inputs.with_name("ffmpeg"))


def grade(directory, case, arm):
    output = directory / case / arm / "result.nut"
    if not output.is_file() or output.is_symlink():
        return {"passed": False, "error": "Missing regular result.nut"}
    with tempfile.TemporaryDirectory() as tmp:
        # Never use the candidate's own copy of the inputs as ground truth.
        trusted = Path(tmp) / "trusted"
        generate(trusted, case)
        try:
            checks = score(output.resolve(), trusted, case)
        except (subprocess.SubprocessError, ValueError, KeyError, ZeroDivisionError) as exc:
            return {"passed": False, "error": str(exc)}
        return {"passed": all(checks.values()), "checks": checks}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("check", help="Replay the two trusted implementations in CI")
    make = commands.add_parser("prepare", help="Create a new pair of input directories")
    make.add_argument("directory", type=Path)
    make.add_argument("--case", choices=CASES, default="sample")
    trial = commands.add_parser("score", help="Emit one JSON trial record for all three cases")
    trial.add_argument("directory", type=Path)
    trial.add_argument("--pair", required=True, help="Shared ID for the two sessions")
    trial.add_argument("--model", required=True)
    trial.add_argument("--arm", choices=["intercut", "ffmpeg"], required=True)
    trial.add_argument("--stage", choices=["first", "final"], required=True)
    trial.add_argument("--status", choices=["ok", "error", "timeout"], required=True)
    trial.add_argument("--attempts", type=int, help="Cumulative submissions including the first")
    trial.add_argument("--tool-calls", type=int)
    trial.add_argument("--tokens", type=int)
    trial.add_argument("--elapsed-seconds", type=float)
    trial.add_argument("--cost-usd", type=float)
    report = commands.add_parser("summarize", help="Compare JSONL scores by model and arm")
    report.add_argument("scores", type=Path)
    args = parser.parse_args()
    if args.action == "summarize":
        try:
            with args.scores.open(encoding="utf-8") as lines:
                print(json.dumps(summarize(lines), indent=2, allow_nan=False))
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
        return
    if args.action == "prepare":
        prepare(args.directory, args.case)
        return
    if args.action == "check":
        from .reference import check

        check()
        return

    try:
        validate_usage(vars(args))
    except ValueError as exc:
        parser.error(str(exc))
    cases = {case: grade(args.directory, case, args.arm) for case in CASES}
    passed = args.status == "ok" and all(report["passed"] for report in cases.values())
    record = {
        **vars(args),
        "directory": str(args.directory),
        "task": "overlay",
        "cases": cases,
        "passed": passed,
        "silent_failure": args.status == "ok" and not passed,
    }
    print(json.dumps(record, allow_nan=False))
    if not passed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
