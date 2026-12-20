"""Replay terminal edits from the CLI without opening a terminal or rendering."""

import io
import json
import sys
from pathlib import Path

import pytest

import intercut as ff
from ffmpeg_sdk.cli import main

SOURCE = Path(__file__).resolve().parents[1] / "examples" / "animated.ff"
QUERY = ["timeline", str(SOURCE), "--at", "1.5", "--format", "json"]


def test_inspect_edits_from_stdin(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    name = "café = $(touch surprise) $HOME.mp4"
    edits = f"--set=out={name}\n--key=n8.x=3/2:240\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO(edits))
    assert main([*QUERY, "--edits", "-"]) == 0
    expected = ff.from_file(SOURCE, params={"out": name}).with_keyframe("n8.x", "3/2", 240)
    assert json.loads(capsys.readouterr().out) == expected.to_timeline().at("3/2")
    assert not list(tmp_path.iterdir())


def test_explicit_arguments_override_saved_edits(tmp_path, capsys):
    edits = tmp_path / "take.args"
    edits.write_text("--set=out=old.mp4\n--key=n8.x=3/2:240\n--key=n7.opacity=1:0.5\n")
    dest = tmp_path / "plan.json"
    args = ["--set", "out=new.mp4", "--key", "n8.x=00:00:01.5:200"]
    assert main([*QUERY, *args, "--edits", str(edits), "--save-ir", str(dest)]) == 0
    expected = ff.from_file(SOURCE, params={"out": "new.mp4"})
    expected = expected.with_keyframe("n7.opacity", 1, 0.5).with_keyframe("n8.x", "3/2", 200)
    assert json.loads(capsys.readouterr().out) == expected.to_timeline().at("3/2")
    assert ff.from_json(dest).to_ir() == expected.to_ir()


@pytest.mark.parametrize(
    "line", ["--output=other.json", "--key=n7.opacity=1:2", "--key=n8.x=1/0:1"]
)
def test_invalid_edits_leave_no_plan(tmp_path, monkeypatch, capsys, line):
    monkeypatch.chdir(tmp_path)
    edits = tmp_path / "bad.args"
    edits.write_text(f"--set=out=take.mp4\n{line}\n")
    assert main([*QUERY, "--edits", str(edits), "--save-ir", "plan.json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert list(tmp_path.iterdir()) == [edits]


def test_ir_accepts_key_edits_but_has_no_unbound_parameters(tmp_path, capsys):
    plan = tmp_path / "plan.json"
    original = ff.from_file(SOURCE)
    plan.write_text(original.to_json())
    edits = tmp_path / "take.args"
    edits.write_text("--set=out=ignored.mp4\n")
    args = ["timeline", "--ir", str(plan), "--edits", str(edits), "--format", "json", "--at", "1"]
    assert main(args) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False
    edits.write_text("--key=n7.opacity=1:0.25\n")
    assert main(args) == 0
    expected = original.with_keyframe("n7.opacity", 1, 0.25)
    assert json.loads(capsys.readouterr().out) == expected.to_timeline().at(1)
    assert plan.read_text() == original.to_json()


def test_edits_do_not_overwrite_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    files = {"take.args": "--key=n8.x=3/2:240\n", "plan.json": "original", "view.txt": "keep"}
    for name, text in files.items():
        Path(name).write_text(text)
    args = ["timeline", str(SOURCE), "--edits", "take.args"]
    assert main([*args, "-o", "take.args"]) == 2
    assert main([*args, "-o", "view.txt"]) == 2
    assert main([*args, "--save-ir", "plan.json"]) == 2
    assert main([*args, "--save-ir", "new.json", "-o", "./new.json"]) == 2
    assert main([*args, "--save-ir", "new.json", "-o", "view.txt"]) == 2
    assert main([*args, "--save-ir", "new.json", "--at", "invalid", "--format", "json"]) == 2
    assert main([*args, "--save-ir", "new.json", "--set", "out=new.json"]) == 2
    assert {p.name: p.read_text() for p in tmp_path.iterdir()} == files
