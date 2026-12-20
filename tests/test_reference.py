"""Keep the agent skill and offline CLI syntax example runnable and in sync."""

import json
from pathlib import Path

import intercut as ff
from ffmpeg_sdk.cli import main

ROOT = Path(__file__).resolve().parents[1]


def test_reference_matches_skill_without_external_tools(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", "")
    assert main(["reference"]) == 0
    source = capsys.readouterr().out
    skill = (ROOT / "skills/intercut/SKILL.md").read_text(encoding="utf-8")
    assert f"```ff\n{source}```" in skill

    assert main(["reference", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "version": ff.__version__,
        "reference": source,
    }
    assert not list(tmp_path.iterdir())


def test_reference_compiles_video_and_optional_audio(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["reference"]) == 0
    source = capsys.readouterr().out
    video = ff.from_dsl(source)
    assert video.check().ok
    assert "vflip" in video.to_shell()
    assert video.to_argv()[-1] == "flipped.nut"

    both = ff.from_dsl(source.replace("# mix", "mix"))
    assert both.check().ok
    argv = both.to_argv()
    assert "flipped.nut" in argv and argv[-1] == "mix.nut"
    assert "0:a:1" in argv and "pcm_s16le" in argv
