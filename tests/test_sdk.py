"""End-to-end tests for the installable `ffmpeg_sdk` Python package and `ffmpeg-sdk` CLI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import ffmpeg_sdk


@pytest.fixture(scope="module")
def sample_clip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Generate a tiny 2-second test clip with video + audio."""
    td = tmp_path_factory.mktemp("clip")
    clip = td / "in.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=176x144:rate=25:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-y",
            str(clip),
        ],
        check=True,
    )
    return clip


def test_verbs_emit_valid_ir_and_check_clean(sample_clip: Path, tmp_path: Path) -> None:
    jobs = [
        ffmpeg_sdk.transcode(
            sample_clip, tmp_path / "t.mp4", scale=(160, 120), crf=28, preset="ultrafast"
        ),
        ffmpeg_sdk.clip(sample_clip, tmp_path / "c1.mp4", start=0.2, duration=1.0, exact=True),
        ffmpeg_sdk.clip(sample_clip, tmp_path / "c2.mp4", start=0.0, duration=1.0, exact=False),
        ffmpeg_sdk.remux(sample_clip, tmp_path / "r.mp4", faststart=True),
        ffmpeg_sdk.extract_frames(sample_clip, tmp_path / "frame_%03d.png", fps=2, scale=(80, 60)),
        ffmpeg_sdk.thumbnail(sample_clip, tmp_path / "thumb.jpg", at=0.5, width=120),
    ]
    for job in jobs:
        ir = job.to_ir()
        assert ir["ir_version"] == "1.0.0"
        report = job.check(raise_on_error=False)
        assert report.ok, f"{job.to_shell()} failed check: {report}"


def test_check_catches_errors_before_encoding() -> None:
    cases = [
        (
            "unknown encoder",
            ffmpeg_sdk.transcode("in.mp4", "out.mp4", video_codec="libx2644"),
            "libx264",
        ),
        (
            "encoder option typo",
            ffmpeg_sdk.transcode("in.mp4", "out.mp4", video_options={"aqmode": 1}),
            "aq-mode",
        ),
        (
            "bad movflags enum",
            ffmpeg_sdk.transcode("in.mp4", "out.mp4", muxer_options={"movflags": "+not_a_flag"}),
            "not_a_flag",
        ),
        (
            "container/codec mismatch",
            ffmpeg_sdk.transcode("in.mp4", "out.mp4", video_codec="rawvideo"),
            "container",
        ),
        (
            "unsupported pixel format",
            ffmpeg_sdk.transcode("in.mp4", "out.mp4", video_codec="libx264", pix_fmt="rgb24"),
            "pix_fmt",
        ),
        (
            "unknown filter in CLI string",
            ffmpeg_sdk.from_cli("ffmpeg -i in.mp4 -vf scal=640:-2 -c:v libx264 out.mp4"),
            "filter",
        ),
        (
            "unrecognized CLI option",
            ffmpeg_sdk.from_cli("ffmpeg -i in.mp4 -c:v libx264 -aqmode 1 out.mp4"),
            "-aqmode",
        ),
    ]
    for label, job, expected in cases:
        with pytest.raises(ffmpeg_sdk.ValidationError) as exc:
            job.check()
        assert expected in str(exc.value), f"{label}: expected {expected!r} in {exc.value}"


def test_transcode_runs_end_to_end_and_keeps_relative_output(
    sample_clip: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    events: list = []
    job = ffmpeg_sdk.transcode(
        sample_clip,
        "out.mp4",
        scale=(160, 120),
        crf=28,
        preset="ultrafast",
        faststart=True,
    )
    receipt = job.run(on_progress=events.append)
    assert receipt.ok, f"run failed: {receipt.report}"
    out_file = tmp_path / "out.mp4"
    assert out_file.exists() and out_file.stat().st_size > 0
    assert str(out_file.resolve()) in receipt.files
    assert len(events) >= 1 and events[-1].done

    info = ffmpeg_sdk.probe_media(out_file)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (v["width"], v["height"]) == (160, 120)


def test_two_pass_transcode_isolates_pass_logs(
    sample_clip: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    job = ffmpeg_sdk.transcode(
        sample_clip,
        "twopass.mp4",
        video_bitrate="200k",
        crf=None,
        preset="ultrafast",
        audio_codec=None,
        two_pass=True,
    )
    assert len(job.plan()) == 2
    receipt = job.run()
    assert receipt.ok, f"two-pass failed: {receipt.report}"
    assert (tmp_path / "twopass.mp4").exists()
    assert not list(tmp_path.glob("*2pass*"))


def test_extract_frames_and_thumbnail(sample_clip: Path, tmp_path: Path) -> None:
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    r_frames = ffmpeg_sdk.extract_frames(
        sample_clip, frames_dir / "f_%03d.png", fps=2, scale=(80, 60)
    ).run()
    assert r_frames.ok
    assert len(r_frames.files) >= 3

    thumb = tmp_path / "thumb.jpg"
    r_thumb = ffmpeg_sdk.thumbnail(sample_clip, thumb, at=0.5, width=120).run()
    assert r_thumb.ok
    assert thumb.exists() and thumb.stat().st_size > 0


def test_from_cli_round_trip_and_execution(sample_clip: Path, tmp_path: Path) -> None:
    out_file = tmp_path / "cli_out.mp4"
    cmd = (
        f"ffmpeg -i {sample_clip} -vf scale=128:96 -c:v libx264 -preset ultrafast "
        f"-crf 28 -c:a copy {out_file}"
    )
    job = ffmpeg_sdk.from_cli(cmd)
    assert job.check().ok
    receipt = job.run()
    assert receipt.ok
    info = ffmpeg_sdk.probe_media(out_file)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (v["width"], v["height"]) == (128, 96)


def test_run_error_raises_structured_report(tmp_path: Path) -> None:
    job = ffmpeg_sdk.from_cli(f"ffmpeg -i {tmp_path / 'does_not_exist.mp4'} {tmp_path / 'out.mp4'}")
    with pytest.raises(ffmpeg_sdk.RunError) as exc:
        job.run(check=False, raise_on_error=True)
    assert exc.value.receipt.report is not None
    assert "missing_input" in exc.value.receipt.report.classes()


def test_example_transcode_ir_compiles_and_runs(sample_clip: Path, tmp_path: Path) -> None:
    root = Path(__file__).resolve().parent.parent
    ir = json.loads((root / "ir" / "examples" / "transcode.ir.json").read_text())
    ir["inputs"][0]["url"] = str(sample_clip)
    ir["outputs"][0]["url"] = str(tmp_path / "example_out.mp4")
    job = ffmpeg_sdk.from_ir(ir)
    assert "-loglevel" in job.to_argv()
    assert "-log_level" not in job.to_argv()
    receipt = job.run()
    assert receipt.ok and (tmp_path / "example_out.mp4").exists()


def test_cli_parse_check_run_caps(sample_clip: Path, tmp_path: Path) -> None:
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent.parent)}

    def run_cli(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "ffmpeg_sdk.cli", *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
            check=False,
        )

    r_caps = run_cli("caps", "--kind", "encoder")
    assert r_caps.returncode == 0 and "libx264" in r_caps.stdout.splitlines()

    r_parse = run_cli("parse", "--", "ffmpeg", "-i", str(sample_clip), "-c:v", "libx264", "out.mp4")
    assert r_parse.returncode == 0
    doc = json.loads(r_parse.stdout)
    assert doc["ir_version"] == "1.0.0"

    r_ok = run_cli(
        "check", "--json", "--", "ffmpeg", "-i", str(sample_clip), "-c:v", "libx264", "out.mp4"
    )
    assert r_ok.returncode == 0 and json.loads(r_ok.stdout)["ok"] is True

    r_bad = run_cli(
        "check", "--json", "--", "ffmpeg", "-i", str(sample_clip), "-c:v", "rawvideo", "out.mp4"
    )
    assert r_bad.returncode == 1 and json.loads(r_bad.stdout)["ok"] is False

    out_mp4 = tmp_path / "cli_run.mp4"
    r_run = run_cli(
        "run",
        "--json",
        "-q",
        "--",
        "ffmpeg",
        "-i",
        str(sample_clip),
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-c:a",
        "copy",
        str(out_mp4),
    )
    assert r_run.returncode == 0
    payload = json.loads(r_run.stdout)
    assert payload["ok"] is True and out_mp4.exists()


def test_agent_cli(tmp_path):
    def invoke(*args, expected, path=None):
        env = os.environ.copy()
        if path is not None:
            env["PATH"] = path
        result = subprocess.run(
            [sys.executable, "-m", "intercut", *args, "--json"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert result.returncode == expected, result.stdout + result.stderr
        return json.loads(result.stdout)

    available = invoke("doctor", expected=0)
    assert available["ok"] and available["version"] == ffmpeg_sdk.__version__
    assert available["libraries"]["libavcodec"]
    missing = invoke("doctor", expected=1, path=str(tmp_path))
    assert not missing["ok"] and missing["tools"]["ffmpeg"] is None
    broken = tmp_path / "broken.ff"
    broken.write_text("invalid = (")
    for command in ("check", "compile", "run"):
        error = invoke(command, str(broken), expected=2)
        assert not error["ok"] and error["error"]
    bad_ir = tmp_path / "bad.json"
    bad_ir.write_text("{}")
    error = invoke("run", "--ir", str(bad_ir), expected=2)
    assert not error["ok"] and error["error"]


def test_removed_application_plans_are_rejected(tmp_path):
    with pytest.raises(ffmpeg_sdk.DSLTypeError, match="external_source"):
        ffmpeg_sdk.from_dsl('external_source("read") |> external_sink("write")')

    path = tmp_path / "old.json"
    path.write_text(
        json.dumps(
            {
                "ir_version": "1.1.0",
                "application": [
                    {"kind": "source", "name": "read"},
                    {"kind": "sink", "name": "write", "from": "read"},
                ],
            }
        )
    )
    job = ffmpeg_sdk.from_json(path)
    with pytest.raises(ffmpeg_sdk.ValidationError, match="ir_version"):
        job.check()
    for operation in (
        job.to_argv,
        job.plan,
        job.to_timeline,
        job.to_ascii,
        job.to_mermaid,
        job.to_dot,
        lambda: ffmpeg_sdk.to_dsl(job),
        lambda: job.run(check=False),
    ):
        with pytest.raises(ValueError, match=r"Unsupported IR version '1\.1\.0'"):
            operation()

    for args in (["decompile"], ["graph"], ["timeline"], ["compile", "--no-check"]):
        result = subprocess.run(
            [sys.executable, "-m", "intercut", *args, "--ir", path],
            text=True,
            capture_output=True,
        )
        assert result.returncode and not result.stdout
        assert "Unsupported IR version" in result.stderr and "Traceback" not in result.stderr


def test_plan_resolves_file_inputs_and_preserves_lavfi():
    pattern = "testsrc2=size=64x48:rate=24/1:duration=1"
    job = ffmpeg_sdk.from_cli([
        "ffmpeg", "-f", "lavfi", "-i", pattern, "-i", "relative.mkv",
        "-map", "0:v:0", "-c:v", "ffv1", "output.mkv",
    ])
    args = job.plan()[0]
    sources = [args[i + 1] for i, token in enumerate(args) if token == "-i"]
    assert sources == [pattern, str(Path("relative.mkv").resolve())]
