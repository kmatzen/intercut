"""End-to-end tests for the media-native `.ff` language (`ffmpeg_sdk.dsl`), decompiler, and CLI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import ffmpeg_sdk

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def dsl_clips(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    td = tmp_path_factory.mktemp("dsl-clips")
    a = td / "a.mp4"
    b = td / "b.mp4"
    for path, freq, src in (
        (a, 440, "testsrc=size=320x180:rate=25:duration=2"),
        (b, 660, "testsrc2=size=320x180:rate=25:duration=2"),
    ):
        subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                src,
                "-f",
                "lavfi",
                "-i",
                f"sine=frequency={freq}:sample_rate=48000:duration=2",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-y",
                str(path),
            ],
            check=True,
        )
    return a, b


def test_examples_pip_grid_imports_checks_and_runs(
    dsl_clips: tuple[Path, Path], tmp_path: Path
) -> None:
    a, b = dsl_clips
    hd = tmp_path / "hd.mp4"
    prev = tmp_path / "preview.mp4"
    pipe = ffmpeg_sdk.from_file(
        ROOT / "examples" / "pip_grid.ff",
        params={
            "in": str(a),
            "cam": str(b),
            "hd_out": str(hd),
            "preview_out": str(prev),
            "cell": "160x90",
            "pip_width": "80",
        },
    )
    shell = pipe.to_shell()
    assert "split=outputs=2" in shell
    assert "asplit=outputs=2" in shell
    assert "concat=n=2:v=1:a=1" in shell
    assert "volume=-2dB" in shell and "volume=-6dB" in shell
    assert pipe.check().ok
    rec = pipe.run()
    assert rec.ok, f"pip_grid.ff failed: {rec.report}"
    for p, want in ((hd, (320, 180)), (prev, (640, 360))):
        assert p.exists() and p.stat().st_size > 0
        info = ffmpeg_sdk.probe_media(p)
        v = next(s for s in info["streams"] if s["codec_type"] == "video")
        dur = float(info["format"]["duration"])
        assert (v["width"], v["height"]) == want
        assert 1.2 <= dur <= 1.8


def test_examples_palette_gif_runs(dsl_clips: tuple[Path, Path], tmp_path: Path) -> None:
    a, _ = dsl_clips
    gif = tmp_path / "clip.gif"
    pipe = ffmpeg_sdk.from_file(
        ROOT / "examples" / "palette_gif.ff",
        params={"in": str(a), "out": str(gif), "rate": "10fps", "width": 160},
    )
    assert "split=outputs=2" in pipe.to_shell()
    assert pipe.check().ok
    rec = pipe.run()
    assert rec.ok and gif.exists() and gif.stat().st_size > 0


def test_media_literals_clip_operators_and_symbolic_expressions(
    dsl_clips: tuple[Path, Path], tmp_path: Path
) -> None:
    a, b = dsl_clips
    out = tmp_path / "composed.mp4"
    script = """
    param sz : Size = 160x90
    param flip : Bool = true
    a = open($a)
    b = open($b)

    fn frame(v: Video, border: Int = 2) -> Video {
      v |> pad(iw + 2*border, ih + 2*border, border, border, color: white)
    }

    part1 = a[0s..+500ms] |> scale($sz) |> fade_in(200ms)
    part2 = b[0.5s..1s]   |> scale($sz)
    joined = part1 ++ part2

    styled = if $flip {
      clip(video: joined.v |> hflip |> raw_filter("eq=brightness=0.05") |> convert(pix_fmt: "yuv420p"), audio: joined.a * -3dB)
    } else {
      joined
    }

    inset = a[0s..1s].v |> scale(64, -2) |> frame(border: 2)
    final_v = styled.v // inset @ (W - w - 4, 4)

    clip(video: final_v, audio: styled.a) -> $out { h264(crf: 26, preset: "ultrafast", faststart), aac(128k) }
    """
    pipe = ffmpeg_sdk.from_dsl(script, params={"a": str(a), "b": str(b), "out": str(out)})
    assert pipe.check().ok
    rec = pipe.run()
    assert rec.ok and out.exists()
    info = ffmpeg_sdk.probe_media(out)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (v["width"], v["height"]) == (160, 90)


def test_static_type_and_build_surface_errors_report_locations() -> None:
    with pytest.raises(ffmpeg_sdk.DSLSyntaxError) as syn:
        ffmpeg_sdk.from_dsl('a = open("a.mp4")\n(a.v |>) -> "o.mp4" {}\n', source="bad.ff")
    assert "bad.ff:2:" in str(syn.value)

    with pytest.raises(ffmpeg_sdk.DSLEvalError) as missing:
        ffmpeg_sdk.from_dsl('a = open($missing)\na -> "o.mp4" {}\n', source="job.ff")
    assert "job.ff:1:10" in str(missing.value)

    with pytest.raises(ffmpeg_sdk.DSLEvalError, match="division by zero") as arithmetic:
        ffmpeg_sdk.from_dsl(
            "param divisor: Int = 2\n"
            'src = open("input.mkv")\n'
            'src.v |> scale(640/$divisor, 180) -> "result.mp4" { h264(crf: 18) }\n',
            params={"divisor": "0"},
            source="scale.ff",
        )
    assert "scale.ff:3:" in str(arithmetic.value)

    with pytest.raises(ffmpeg_sdk.DSLTypeError) as t_err:
        ffmpeg_sdk.from_dsl(
            'a = open("a.mp4")\nfn f(x: Video) -> Video { x }\nf(a.a) -> "o.mp4" {}\n',
            source="types.ff",
        )
    assert "types.ff:3:" in str(t_err.value) and "expected Video, got Audio" in str(t_err.value)

    with pytest.raises(ffmpeg_sdk.DSLTypeError) as mix_err:
        ffmpeg_sdk.from_dsl('a = open("a.mp4")\n(a.v & a.v) -> "o.mp4" {}\n', source="mix.ff")
    assert "mix.ff:2:" in str(mix_err.value) and "Audio" in str(mix_err.value)

    with pytest.raises(ffmpeg_sdk.DSLTypeError) as f_err:
        ffmpeg_sdk.from_dsl('a = open("a.mp4")\n(a.v |> hflipp) -> "o.mp4" {}\n', source="flt.ff")
    assert "flt.ff:2:" in str(f_err.value) and "hflip" in str(f_err.value)

    with pytest.raises(ffmpeg_sdk.DSLTypeError) as opt_err:
        ffmpeg_sdk.from_dsl(
            'a = open("a.mp4")\n(a.v |> overlay(a.v, eof_action: "repeatd")) -> "o.mp4" {}\n',
            source="opt.ff",
        )
    assert "opt.ff:2:" in str(opt_err.value) and "repeatd" in str(opt_err.value)

    with pytest.raises(ffmpeg_sdk.DSLTypeError) as enc_err:
        ffmpeg_sdk.from_dsl(
            'a = open("a.mp4")\na -> "o.mp4" { codec("libx2644") }\n', source="enc.ff"
        )
    assert "enc.ff:2:" in str(enc_err.value) and "libx264" in str(enc_err.value)

    with pytest.raises(ffmpeg_sdk.DSLEvalError) as rec_err:
        ffmpeg_sdk.from_dsl(
            'a = open("a.mp4")\nfn loop(x) { loop(x) }\nloop(a.v) -> "o.mp4" {}\n',
            source="rec.ff",
        )
    assert "recursion depth" in str(rec_err.value)


def test_decompile_all_58_runnable_corpus_commands_round_trip() -> None:
    sys.path.insert(0, str(ROOT / "tools"))
    import ir_roundtrip as rt  # type: ignore[import-not-found]

    rows = [
        r
        for r in rt.load_corpus(str(ROOT / "corpus" / "commands.txtl"))
        if not r.get("build_requires")
    ]
    assert len(rows) == 58
    encoders = ffmpeg_sdk.capabilities()["encoder"]
    failures: list[str] = []
    for r in rows:
        ir, _ = rt.parse(r["argv"])
        code = ffmpeg_sdk.decompile_ir(ir)
        if "h264_videotoolbox" in r["argv"] and "h264_videotoolbox" not in encoders:
            with pytest.raises(ffmpeg_sdk.DSLTypeError, match="unknown encoder 'h264_videotoolbox'"):
                ffmpeg_sdk.from_dsl(code, source=f"{r['id']}.ff")
            continue
        pipe = ffmpeg_sdk.from_dsl(code, source=f"{r['id']}.ff")
        rep = pipe.check(raise_on_error=False)
        if not rep.ok:
            failures.append(f"{r['id']}: {rep}\n{code}")
    assert not failures, "\n\n".join(failures[:5])


def test_cli_check_compile_decompile_parse_run(
    dsl_clips: tuple[Path, Path], tmp_path: Path
) -> None:
    a, b = dsl_clips
    env = {**os.environ, "PYTHONPATH": str(ROOT)}

    def run_cli(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "ffmpeg_sdk.cli", *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
            check=False,
        )

    pip_grid = str(ROOT / "examples" / "pip_grid.ff")
    r_check = run_cli("check", pip_grid, "--json", "--set", f"in={a}", "--set", f"cam={b}")
    assert r_check.returncode == 0
    assert json.loads(r_check.stdout)["ok"] is True

    r_compile = run_cli("compile", pip_grid, "--set", f"in={a}", "--set", f"cam={b}")
    assert r_compile.returncode == 0
    assert "-filter_complex" in r_compile.stdout
    assert "split=outputs=2" in r_compile.stdout

    r_dec = run_cli(
        "decompile",
        "--",
        "ffmpeg",
        "-i",
        str(a),
        "-vf",
        "scale=1280:720",
        "-c:v",
        "libx264",
        "-crf",
        "24",
        "-c:a",
        "copy",
        "out.mp4",
    )
    assert r_dec.returncode == 0
    assert "scale(1280x720)" in r_dec.stdout
    assert "h264(crf: 24)" in r_dec.stdout
    assert ffmpeg_sdk.from_dsl(r_dec.stdout).check().ok

    gif_out = tmp_path / "cli.gif"
    r_run = run_cli(
        "run",
        str(ROOT / "examples" / "palette_gif.ff"),
        "--json",
        "-q",
        "--set",
        f"in={a}",
        "--set",
        f"out={gif_out}",
        "--set",
        "width=160",
    )
    assert r_run.returncode == 0
    payload = json.loads(r_run.stdout)
    assert payload["ok"] is True and gif_out.exists() and gif_out.stat().st_size > 0
