"""Rendering a simple edit must preserve the clock chosen by its last filter."""

import subprocess

import pytest

import intercut as ff


@pytest.mark.parametrize("rate", [24, 30])
@pytest.mark.parametrize("interface", ["dsl", "graph"])
def test_filter_preserves_irregular_timestamps(tmp_path, rate, interface):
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
    subprocess.run(["ffmpeg", "-v", "error", *pipe.plan()[0]], check=True, timeout=15)
    ff.assert_output(out, frames=rate * 2, timestamps=True, reference=src)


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
