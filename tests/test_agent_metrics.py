"""Usage, failures and paired repairs from coding-agent trial records."""

import json
import sys

import pytest

from benchmarks.agents.__main__ import main
from benchmarks.agents.metrics import summarize


def record(**fields):
    row = {
        "model": "model-1",
        "arm": "intercut",
        "pair": "session-1",
        "task": "overlay",
        "stage": "first",
        "passed": False,
        "silent_failure": False,
    }
    return json.dumps({**row, **fields})


def test_summarize_charges_all_tasks_and_keeps_stages_separate():
    (result,) = summarize(
        [
            record(
                stage="final",
                passed=True,
                attempts=3,
                elapsed_seconds=6,
                tokens=40,
                cost_usd=0.25,
                tool_calls=4,
            ),
            record(silent_failure=True, elapsed_seconds=2, tokens=10, cost_usd=0.125),
            record(task="trim", passed=True),
            record(
                task="trim",
                stage="final",
                attempts=2,
                elapsed_seconds=4,
                tokens=30,
                cost_usd=0.5,
                tool_calls=3,
            ),
        ]
    )
    assert (result["matched"], result["recovered"], result["regressed"]) == (2, 1, 1)
    first = result["first"]
    assert first["attempted"] == first["attempts"] == 2
    assert first["repairs"] == 0
    assert first["silent_failures"] == 1
    assert first["pass_rate"] == 0.5
    assert first["totals"]["cost_usd"] is None
    assert first["per_solved"]["tokens"] is None
    final = result["final"]
    assert (final["attempted"], final["passed"], final["silent_failures"]) == (2, 1, 0)
    assert (final["attempts"], final["repairs"]) == (5, 3)
    assert (
        final["totals"]
        == final["per_solved"]
        == {"elapsed_seconds": 10, "tokens": 70, "cost_usd": 0.75, "tool_calls": 7}
    )


def test_different_models_arms_and_unmatched_rows(tmp_path, monkeypatch, capsys):
    file = tmp_path / "scores.jsonl"
    file.write_text(
        "\n".join(
            [
                record(arm="ffmpeg", tokens=16),
                record(stage="final", passed=True, cost_usd=0),
                record(model="model-2", passed=True, elapsed_seconds=6),
                record(model="model-2", pair="session-2", passed=True, elapsed_seconds=4),
            ]
        )
    )
    monkeypatch.setattr(sys, "argv", ["agents", "summarize", str(file)])
    main()
    raw, sdk, other = json.loads(capsys.readouterr().out)
    assert raw["arm"] == "ffmpeg"
    assert raw["first"]["totals"]["tokens"] == 16
    assert raw["first"]["per_solved"]["tokens"] is None
    assert raw["final"]["pass_rate"] is None
    assert sdk["matched"] == sdk["recovered"] == 0
    assert sdk["final"]["per_solved"]["cost_usd"] == 0
    assert sdk["final"]["attempts"] is sdk["final"]["repairs"] is None
    assert other["model"] == "model-2"
    assert other["first"]["per_solved"]["elapsed_seconds"] == 5


@pytest.mark.parametrize(
    "line",
    [
        "{",
        record(),
        record(stage="partial"),
        record(passed="false"),
        record(passed=True, silent_failure=True),
        record(cost_usd=-1),
        record(elapsed_seconds=float("nan")),
        record(tokens=True),
        record(attempts=2),
    ],
)
def test_bad_records_report_line(line):
    with pytest.raises(ValueError, match="line 2"):
        summarize([record(), line])


def test_score_timeout_is_charged(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "agents",
            "score",
            str(tmp_path),
            "--model",
            "model-1",
            "--arm",
            "intercut",
            "--pair",
            "session-1",
            "--stage",
            "final",
            "--status",
            "timeout",
            "--attempts",
            "2",
            "--elapsed-seconds",
            "30",
        ],
    )
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 1
    (result,) = summarize(capsys.readouterr().out.splitlines())
    final = result["final"]
    assert final["attempted"] == 1
    assert final["passed"] == final["silent_failures"] == 0
    assert final["totals"]["elapsed_seconds"] == 30
    assert final["repairs"] == 1
