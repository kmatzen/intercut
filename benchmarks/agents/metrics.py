"""Summarize cumulative agent measurements without executing submissions."""

import json
import math
from collections import defaultdict

USAGE = ("elapsed_seconds", "tokens", "cost_usd", "tool_calls")


def validate_usage(row):
    for key in (*USAGE, "attempts"):
        value = row.get(key)
        if value is None:
            continue
        if key in ("tokens", "tool_calls", "attempts"):
            if type(value) is not int or value < 0:
                raise ValueError(f"{key} must be a nonnegative integer")
        elif type(value) not in (float, int) or not math.isfinite(value) or value < 0:
            raise ValueError(f"{key} must be a finite nonnegative number")
    attempts = row.get("attempts")
    if attempts == 0 or (row["stage"] == "first" and attempts not in (None, 1)):
        raise ValueError("attempts must be positive and equal to 1 at the first stage")


def _stage(trials, stage):
    rows = [trial[stage] for trial in trials if stage in trial]
    passed = sum(row["passed"] for row in rows)

    def total(key):
        if rows and all(row.get(key) is not None for row in rows):
            return sum(row[key] for row in rows)
        return None

    attempts = len(rows) if stage == "first" and rows else total("attempts")
    totals = {key: total(key) for key in USAGE}
    return {
        "attempted": len(rows),
        "passed": passed,
        "pass_rate": passed / len(rows) if rows else None,
        "silent_failures": sum(row["silent_failure"] for row in rows),
        "attempts": attempts,
        "repairs": attempts - len(rows) if attempts is not None else None,
        "totals": totals,
        "per_solved": {
            key: value / passed if passed and value is not None else None
            for key, value in totals.items()
        },
    }


def summarize(lines):
    groups = defaultdict(dict)
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            if not isinstance(row, dict):
                raise TypeError("expected an object")
            for key in ("model", "arm", "task", "pair"):
                if not isinstance(row.get(key), str) or not row[key].strip():
                    raise ValueError(f"expected a nonempty {key}")
            stage = row.get("stage")
            if stage not in ("first", "final"):
                raise ValueError("expected first or final stage")
            for key in ("passed", "silent_failure"):
                if not isinstance(row.get(key), bool):
                    raise TypeError(f"expected a boolean {key}")
            if row["passed"] and row["silent_failure"]:
                raise ValueError("a silent failure cannot pass")
            validate_usage(row)
            group = groups[row["model"], row["arm"]]
            trial = group.setdefault((row["task"], row["pair"]), {})
            if stage in trial:
                raise ValueError(f"duplicate {stage} score for the same model, arm, task and pair")
            trial[stage] = row
        except (ValueError, TypeError) as exc:
            raise ValueError(f"line {number}: {exc}") from exc

    results = []
    for (model, arm), group in sorted(groups.items()):
        trials = group.values()
        matched = [
            (trial["first"]["passed"], trial["final"]["passed"])
            for trial in trials
            if len(trial) == 2
        ]
        results.append(
            {
                "model": model,
                "arm": arm,
                "first": _stage(trials, "first"),
                "final": _stage(trials, "final"),
                "matched": len(matched),
                "recovered": matched.count((False, True)),
                "regressed": matched.count((True, False)),
            }
        )
    return results
