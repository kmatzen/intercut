"""Rendering a simple edit must preserve the clock chosen by its last filter."""

import json
import subprocess
from itertools import pairwise

import pytest

import intercut as ff


@pytest.mark.parametrize("backend", ["cli", "libav"])
@pytest.mark.parametrize("rate", [24, 30])
@pytest.mark.parametrize("interface", ["dsl", "graph"])
def test_filter_preserves_irregular_timestamps(tmp_path, rate, interface, backend):
    src, out = tmp_path / "irregular.nut", tmp_path / "result.nut"
    # Perturb interior PTS on a 120 Hz grid but leave the final PTS on
    # the source clock. At 24 fps FFmpeg guessed 40 Hz and lost 1/120 s.
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=96x64:rate={rate}:duration=2",
            "-vf",
            rf"settb=1/120,setpts=PTS+mod(N\,3)*lt(N\,{2 * rate - 1})",
            "-fps_mode",
            "passthrough",
            "-enc_time_base",
            "filter",
            "-c:v",
            "ffv1",
            src,
        ],
        check=True,
        timeout=15,
    )
    if interface == "dsl":
        pipe = ff.from_dsl(
            f'src = open("{src}")\nsrc.v |> hflip() -> "{out}" {{ codec("ffv1", media: "video") }}'
        )
    else:
        g = ff.Graph()
        mirrored = g.input(src).video.filter("hflip")
        g.output(out, video=mirrored, video_codec="ffv1")
        pipe = g.to_pipeline()
    pipe.run(backend=backend, raise_on_error=True)
    ff.assert_output(out, frames=rate * 2, timestamps=True, reference=src)


@pytest.mark.parametrize("backend", ["cli", "libav"])
def test_trim_reset_matches_ffmpeg_with_irregular_pts_and_b_frames(tmp_path, backend):
    src, ref, out = (tmp_path / name for name in ("source.mkv", "ffmpeg.mp4", "intercut.mp4"))

    def render(*args):
        subprocess.run(["ffmpeg", "-v", "error", *args], check=True, timeout=15)

    # Drop every fifth picture so cadence varies beyond millisecond rounding.
    pattern = "testsrc2=s=96x64:r=24:d=2,select='not(eq(mod(n,5),3))'"
    render("-f", "lavfi", "-i", pattern, "-fps_mode", "passthrough", "-c:v", "ffv1", src)
    trim = "trim=start=0.25:end=1.75,setpts=PTS-STARTPTS"
    timing = ["-enc_time_base", "filter", "-fps_mode", "passthrough"]
    reorder = "bframes=3:b-adapt=0:scenecut=0"
    render("-i", src, "-vf", trim, *timing, "-c:v", "libx264", "-x264-params", reorder, ref)
    g = ff.Graph()
    clip = g.input(src).video.trim(start=0.25, end=1.75)
    g.output(out, video=clip, video_codec="libx264", video_options={"x264-params": reorder})
    g.run(backend=backend, raise_on_error=True)

    def clock(path):
        fields = "stream=time_base:packet=pts,dts,duration,flags"
        cmd = ["ffprobe", "-v", "error", "-show_entries", fields, "-of", "json", path]
        return json.loads(subprocess.check_output(cmd, timeout=15))

    expected = clock(ref)
    pts = [p["pts"] for p in expected["packets"]]
    assert min(pts) == 0 and pts != sorted(pts)
    steps = [b - a for a, b in pairwise(sorted(pts))]
    assert 2 * max(steps) > 3 * min(steps)
    assert clock(out) == expected
    ff.assert_output(out, reference=ref, timestamps=True)


def test_filter_clock_is_per_track_and_survives_round_trip():
    g = ff.Graph()
    src = g.input("input.nut")
    g.output(
        "out.nut",
        streams=[
            (src.video, {"codec": "copy"}),
            (src.video.filter("vflip"), {"codec": "ffv1"}),
            (src.audio, {"codec": "copy"}),
        ],
    )
    pipe = g.to_pipeline()
    argv = ff.from_json(pipe.to_json()).to_argv()
    assert argv == pipe.to_argv()
    for opt, value in (("enc_time_base", "filter"), ("fps_mode", "passthrough")):
        assert [x for x in argv if x.startswith(f"-{opt}")] == [f"-{opt}:v:1"]
        assert argv[argv.index(f"-{opt}:v:1") + 1] == value


@pytest.mark.parametrize(
    "kwargs,expected",
    [
        ({"video_options": {"r": 30}}, "-r:v"),
        ({"raw": ["-r:v", "30"]}, "-r:v"),
        ({"options": {"fpsmax": 25}}, "-fpsmax"),
        ({"video_options": {"fps_mode": "cfr"}}, "-fps_mode:v"),
        ({"video_options": {"enc_time_base": "1:30"}}, "-enc_time_base:v"),
        ({"video_codec": "mpeg4"}, "-c:v"),
    ],
)
def test_explicit_timing_and_limited_encoders(kwargs, expected):
    g = ff.Graph()
    g.output("out.mp4", video=g.input("in.nut").video.filter("hflip"), **kwargs)
    argv = g.to_pipeline().to_argv()
    assert argv.count(expected) == 1
    assert "passthrough" not in argv and "filter" not in argv
