"""Compare native video packet clocks with the same filters run by FFmpeg."""

import json
import subprocess

import pytest

import intercut as ff
from ffmpeg_sdk._engine import ensure_ffir


def capture(*args):
    return subprocess.check_output(args, timeout=20)


def packets(path):
    fields = "stream=time_base,avg_frame_rate:packet=pts,dts,duration"
    return json.loads(
        capture("ffprobe", "-v", "error", "-show_entries", fields, "-of", "json", path)
    )


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    root = tmp_path_factory.mktemp("video-clocks")
    for container in ("mkv", "nut"):
        capture(
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=96x64:rate=24:duration=2",
            "-c:v",
            "ffv1",
            root / f"in.{container}",
        )
    return root


def compare(src, tmp_path, spec, timing=(), extension="mkv"):
    expected = tmp_path / f"reference.{extension}"
    actual = tmp_path / f"native.{extension}"
    args = [
        "-i",
        str(src),
        "-filter_complex",
        f"[0:v]{spec}[out]",
        "-map",
        "[out]",
        *timing,
        "-c:v",
        "ffv1",
    ]
    capture("ffmpeg", "-v", "error", *args, expected)
    job = ff.from_cli(["ffmpeg", *args, str(actual)])
    job.run(backend="libav", raise_on_error=True)
    info = packets(expected)
    assert info["packets"] and packets(actual) == info
    return job


@pytest.mark.parametrize("container", ["mkv", "nut"])
@pytest.mark.parametrize(
    "spec",
    [
        "setpts=PTS-STARTPTS",
        "tile=2x2",
        "framerate=fps=30",
        "tpad=stop_mode=clone:stop_duration=0.25",
    ],
)
def test_default_encoder_clock(source, tmp_path, container, spec):
    # Matroska rounds 24 fps starts to milliseconds. NUT represents them exactly.
    compare(source / f"in.{container}", tmp_path, spec)


@pytest.mark.parametrize("clock", ["filter", "demux", "1:90000"])
def test_explicit_encoder_clock(source, tmp_path, clock):
    # The demuxer, last filter and encoder each have a different time base.
    timing = ["-enc_time_base", clock, "-fps_mode", "passthrough"]
    job = compare(
        source / "in.mkv", tmp_path, "settb=1/12000,tpad=stop_mode=clone:stop=4", timing, "nut"
    )
    assert all(flag in job.to_argv() for flag in timing)
    ir = tmp_path / "job.json"
    ir.write_text(job.to_json())
    argv = capture(ensure_ffir(), "argv", ir).decode().split()
    assert argv[argv.index("-enc_time_base:v") + 1] == clock
    assert argv[argv.index("-fps_mode:v") + 1] == "passthrough"


def test_close_presentations_use_the_selected_clock(tmp_path):
    src = tmp_path / "irregular.mkv"
    pattern = ["-f", "lavfi", "-i", "testsrc2=size=96x64:rate=24:duration=2"]
    shift = ["-vf", r"settb=1/1000,setpts=PTS-30*eq(N\,6)"]
    timing = ["-enc_time_base", "filter", "-fps_mode", "passthrough"]
    capture("ffmpeg", "-v", "error", *pattern, *shift, *timing, "-c:v", "ffv1", src)
    # With a 1/24 encoder clock the sixth and seventh PTS round to the same
    # tick. Match FFmpeg's placement and keep the two pictures distinct.
    compare(src, tmp_path, "hflip")
    times = [p["pts"] for p in packets(tmp_path / "native.mkv")["packets"]]
    assert len(times) == 48 and len(set(times)) == 48

    out = tmp_path / "preserved.mkv"
    graph = ff.Graph()
    video = graph.input(src).video.filter("hflip")
    options = {"enc_time_base": "filter", "fps_mode": "passthrough"}
    graph.output(out, video=video, video_codec="ffv1", video_options=options)
    graph.run(backend="libav", raise_on_error=True)
    original = [p["pts"] for p in packets(src)["packets"]]
    assert original[5:7] == [208, 220]
    assert [p["pts"] for p in packets(out)["packets"]] == original


@pytest.mark.parametrize("key,value", [("enc_time_base", "1:0"), ("fps_mode", "cfr")])
def test_invalid_or_unsupported_clock_rejected_before_output(source, tmp_path, key, value):
    out = tmp_path / "untouched.mkv"
    graph = ff.Graph()
    video = graph.input(source / "in.mkv").video.filter("hflip")
    graph.output(out, video=video, video_codec="ffv1", video_options={key: value})
    job = graph.to_pipeline()
    check = subprocess.run(
        [ensure_ffir(), "check", "-"],
        check=False,
        input=job.to_json(),
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert check.returncode != 0 and key in check.stderr
    result = job.run(backend="libav", check=False)
    assert not result.ok and key in result.report
    assert not out.exists()
