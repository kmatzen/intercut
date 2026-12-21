"""Application graphs bind callbacks at execution, never during parsing."""

import json
import subprocess
from fractions import Fraction
from pathlib import Path
from threading import Event

import pytest

import ffmpeg_sdk as ff

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/application.ff"


def test_roundtrip_and_bindings():
    job = ff.from_file(EXAMPLE)
    restored = ff.from_json(job.to_json())
    assert ff.from_dsl(ff.to_dsl(restored)).to_ir() == job.to_ir()
    for render in (job.to_ascii, job.to_dot, job.to_mermaid):
        assert all(name in render() for name in ("camera", "encode", "grade", "monitor"))
    for method in (job.run, job.plan, job.to_argv, lambda: next(job.iter_frames())):
        with pytest.raises(ValueError, match="run_application"):
            method()
    calls = []
    bindings = {"camera": lambda: calls.append(1), "monitor": print, "encode": print}
    with pytest.raises(ValueError, match="grade"):
        job.run_application(bindings)
    with pytest.raises(TypeError, match="grade"):
        job.run_application(dict(bindings, grade=0))
    assert not calls


@pytest.mark.parametrize(
    "script",
    [
        'external_source("a")',
        'external_source("a") |> external_sink("a")',
        'external_source("bad-name") |> external_sink("b")',
        'external_sink("b")',
        'open("a.mkv") |> external_sink("b")',
        'x = open("a.mkv")\nexternal_source("a") |> external_sink("b")',
        'a = external_source("a")\na |> external_transform("b")\na |> external_sink("c")',
    ],
)
def test_invalid_application(script):
    with pytest.raises(ff.DSLTypeError):
        ff.from_dsl(script)


def test_legacy_ir():
    # Saved 1.1 documents still round-trip and run after the DSL switches to graph nodes.
    ir = {
        "ir_version": "1.1.0",
        "application": [
            {"kind": "source", "name": "camera"},
            {"kind": "transform", "name": "grade", "from": "camera"},
            {"kind": "sink", "name": "encode", "from": "grade"},
        ],
    }
    old = ff.from_json(json.dumps(ir))
    assert old.to_ir() == ir
    for job in (old, ff.from_dsl(ff.to_dsl(old))):
        seen = []
        job.run(
            bindings={
                "camera": lambda: [ff.MediaSample(2, Fraction(7, 13))],
                "grade": lambda sample: sample.data + 1,
                "encode": seen.append,
            }
        )
        assert seen == [ff.MediaSample(3, Fraction(7, 13))]
    for parent in ("missing", "encode", "grade"):
        ir["application"][1]["from"] = parent
        assert not ff.from_ir(ir).check(raise_on_error=False).ok
    ir["application"][1]["from"] = "camera"
    for fields in ({"inputs": []}, {"ir_version": "1.0.0"}, {"application": [None]}):
        with pytest.raises(ff.ValidationError):
            ff.from_ir({**ir, **fields}).check()


def test_video_reader_writer(tmp_path):
    src, dst = tmp_path / "in.mkv", tmp_path / "out.mkv"
    with ff.VideoWriter(src, width=32, height=24, fps=25) as writer:
        for value in (10, 40, 80):
            writer.write(bytes([value]) * (32 * 24 * 3))
    original = []
    with ff.VideoReader(src) as reader, ff.VideoWriter(dst, width=32, height=24, fps=25) as writer:
        result = ff.from_file(EXAMPLE).run_application(
            {
                "camera": lambda: reader,
                "grade": lambda sample: bytes(255 - b for b in sample.data.to_bytes()),
                "monitor": original.append,
                "encode": lambda sample: writer.write(sample.data),
            }
        )
    assert result == ff.ApplicationResult(3, 0, False)
    assert [s.timestamp for s in original] == [Fraction(i, 25) for i in range(3)]
    assert [s.data.to_bytes()[0] for s in original] == [10, 40, 80]
    with ff.VideoReader(dst) as reader:
        assert [f.to_bytes()[0] for f in reader] == [245, 215, 175]


def test_interleaved_backpressure_and_cancellation():
    job = ff.from_dsl("""
        v = external_source("read") |> external_transform("double")
        v |> external_sink("left")
        v |> external_sink("right")
    """)
    stop = Event()
    left, right, transformed, closed = [], [], [], []

    def source():
        try:
            for i in range(100):
                assert len(left) == len(right) == i
                yield ff.MediaSample(i, Fraction(5 + i, 50), "audio" if i % 2 else "video")
        finally:
            closed.append(True)

    def first(sample):
        left.append(sample)
        if len(left) == 5:
            stop.set()

    def double(sample):
        transformed.append(sample.timestamp)
        return sample.data * 2

    bindings = {"read": source, "double": double, "left": first, "right": right.append}
    assert job.run_application(bindings, cancel=stop) == ff.ApplicationResult(3, 2, True)
    assert left == right
    assert [s.timestamp for s in left] == [Fraction(5 + i, 50) for i in range(5)]
    assert [s.data for s in left] == [0, 1, 4, 3, 8]
    assert transformed == [s.timestamp for s in left[::2]]
    assert job.run_application(bindings, cancel=stop) == ff.ApplicationResult(0, 0, True)
    assert closed == [True]


def test_failure_closes_source_and_can_rebind():
    job = ff.from_file(EXAMPLE)
    closed = []

    def source():
        try:
            yield ff.MediaSample(b"data", None)
        finally:
            closed.append(True)

    def fail(_):
        raise RuntimeError("broken sink")

    seen = []
    bindings = {"camera": source, "grade": lambda s: s.data, "encode": fail, "monitor": seen.append}
    with pytest.raises(RuntimeError, match="broken sink"):
        job.run_application(bindings)
    assert closed == [True] and not seen
    job.run_application(dict(bindings, encode=seen.append))
    assert closed == [True, True] and len(seen) == 2


@pytest.fixture
def av_clip(tmp_path):
    src = tmp_path / "input.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=96x64:rate=25:duration=1",
            "-itsoffset",
            "0.12",
            "-f",
            "lavfi",
            "-i",
            "sine=sample_rate=48000:duration=1",
            "-vf",
            "select='not(eq(mod(n,5),2))'",
            "-fps_mode",
            "vfr",
            "-c:v",
            "libx264",
            "-c:a",
            "pcm_s16le",
            str(src),
        ],
        check=True,
    )
    return src


def native_job(src, dst, **kwargs):
    return ff.transcode(
        src,
        dst,
        video_codec="ffv1",
        crf=None,
        audio_codec="pcm_s16le",
        audio_bitrate=None,
        **kwargs,
    )


def decoded(path, media):
    return subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-map",
            f"0:{media}",
            "-f",
            "s16le" if media == "a" else "rawvideo",
            "-",
        ]
    )


def test_filtered_av_sync(av_clip, tmp_path):
    dst = tmp_path / "edited.mkv"
    job = native_job(av_clip, dst, scale=(48, 32))
    seen = []

    def paint(sample):
        assert (sample.width, sample.height) == (48, 32)
        assert len(sample.data) == 48 * 32 * 3
        return bytes([255, 0, 0]) * (48 * 32)

    app = ff.from_file(EXAMPLE)
    result = job.run_filtered(app, {"grade": paint, "monitor": seen.append}, sink="encode")
    assert result == ff.ApplicationResult(20, 0, False)
    assert len({s.data for s in seen}) > 1
    expected = [Fraction(i, 25) for i in range(25) if i % 5 != 2]
    assert [s.timestamp for s in seen] == expected
    with ff.VideoReader(dst) as reader:
        frames = list(reader)
    assert [f.timestamp for f in frames] == expected
    for frame in frames:
        red, green, blue = frame.to_bytes()[:3]
        assert red > 245 and max(green, blue) < 10

    def audio_clock(path):
        data = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "a",
                "-show_entries",
                "frame=pts_time,nb_samples",
                "-of",
                "json",
                str(path),
            ]
        )
        return [(Fraction(f["pts_time"]), f["nb_samples"]) for f in json.loads(data)["frames"]]

    source_clock = audio_clock(av_clip)
    assert source_clock[0][0] == Fraction(3, 25)
    assert audio_clock(dst) == source_clock
    assert decoded(dst, "a") == decoded(av_clip, "a")
    with pytest.raises(FileExistsError):
        job.run_filtered(app, {"grade": paint, "monitor": seen.append}, sink="encode")


def test_filtered_identity(av_clip, tmp_path):
    target = tmp_path / "identity.mkv"
    job = native_job(av_clip, target)
    app = ff.from_dsl('external_source("input") |> external_sink("output")')
    assert job.run_filtered(app, {}, sink="output").video == 20
    assert decoded(av_clip, "v") == decoded(target, "v")


def test_filtered_cleanup(av_clip, tmp_path):
    dst = tmp_path / "existing.mkv"
    dst.write_bytes(b"original")
    job = native_job(av_clip, dst, overwrite=True)
    app = ff.from_file(EXAMPLE)
    stop = Event()
    seen = []

    def run(transform):
        return job.run_filtered(
            app, {"grade": transform, "monitor": seen.append}, sink="encode", cancel=stop
        )

    def fail(_):
        raise RuntimeError("callback failed")

    def cancel(sample):
        stop.set()
        return sample.data

    with pytest.raises(RuntimeError, match="callback failed"):
        run(fail)
    with pytest.raises(ValueError, match="RGB24"):
        run(lambda _: b"short")
    assert run(cancel) == ff.ApplicationResult(1, 0, True)
    assert run(fail) == ff.ApplicationResult(0, 0, True)
    assert dst.read_bytes() == b"original"
    assert not list(tmp_path.glob(".ffir-*"))


def test_cancel_blocked_worker(tmp_path, monkeypatch):
    import os
    from threading import Timer

    from ffmpeg_sdk import _filtered

    src = tmp_path / "blocked.mkv"
    os.mkfifo(src)
    dest = tmp_path / "cancelled.mkv"
    job = native_job(src, dest)
    app = ff.from_dsl('external_source("read") |> external_sink("write")')
    stop = Event()
    original = subprocess.Popen
    workers = []

    def launch(cmd, **kwargs):
        worker = original(cmd, **kwargs)
        if "transform" in cmd:
            workers.append(worker)
            Timer(0.2, stop.set).start()
        return worker

    monkeypatch.setattr(_filtered.subprocess, "Popen", launch)
    assert job.run_filtered(app, {}, sink="write", cancel=stop).cancelled
    assert len(workers) == 1 and workers[0].poll() is not None
    assert not dest.exists()


def test_filtered_mp4_duration_and_large_frames(av_clip, tmp_path):
    # Each RGB payload exceeds a typical local socket buffer. The last frame
    # starts at 960 ms, and must contribute its full duration to the MP4.
    target = tmp_path / "delivery.mp4"
    job = ff.transcode(av_clip, target, scale=(512, 288))
    invert = bytes(reversed(range(256)))
    result = job.run_filtered(
        ff.from_file(EXAMPLE),
        {"grade": lambda s: s.data.translate(invert), "monitor": lambda s: None},
        sink="encode",
    )
    assert result.video == 20
    streams = json.loads(
        subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(target)]
        )
    )["streams"]
    video, audio = streams
    assert video["codec_name"] == "h264" and audio["codec_name"] == "aac"
    assert audio["channels"] == 1
    assert float(video["duration"]) == pytest.approx(1, abs=0.002)
    # AAC priming can shift the first packet. Compare presentation end times.
    assert float(audio["start_time"]) + float(audio["duration"]) == pytest.approx(1.12, abs=0.025)


def test_one_graph_for_python_and_dsl(av_clip, tmp_path):
    dst = tmp_path / "graded.mkv"
    job = ff.from_file(EXAMPLE.with_name("grade.ff"), params={"src": av_clip, "out": dst})
    graph = ff.Graph(title="grade")
    source = graph.input(av_clip)
    small = source.video.scale(320, 180)
    small.external_sink("monitor")
    graph.output(
        dst,
        video=small.external_transform("grade"),
        audio=source.audio,
        video_codec="ffv1",
        audio_codec="pcm_s16le",
    )
    assert graph.to_pipeline().to_ir() == job.to_ir()
    ir = job.to_ir()
    assert ir["ir_version"] == "1.2.0" and "application" not in ir
    assert [n["kind"] for n in ir["graphs"][0]["nodes"]] == [
        "decode",
        "filter",
        "external_sink",
        "external_transform",
        "label",
    ]
    for render in (job.to_ascii, job.to_dot, job.to_mermaid):
        assert all(name in render() for name in ("monitor", "grade", "scale"))
    assert ff.from_dsl(ff.to_dsl(job)).to_ir()["graphs"] == ir["graphs"]
    assert job.check(probe_inputs=True).ok
    timeline = job.to_timeline(probe_inputs=True)
    assert [track.start for track in timeline.tracks] == [0, Fraction(3, 25)]
    original = []

    def paint(sample):
        assert (sample.width, sample.height) == (320, 180)
        return bytes([255, 0, 0]) * (320 * 180)

    restored = ff.from_json(job.to_json())
    bindings = {"monitor": original.append, "grade": paint}
    assert restored.run(bindings=bindings) == ff.ApplicationResult(20, 0, False)
    expected = [Fraction(i, 25) for i in range(25) if i % 5 != 2]
    assert [s.timestamp for s in original] == expected
    assert len({s.data for s in original}) > 1
    with ff.VideoReader(dst) as reader:
        frames = list(reader)
    assert [frame.timestamp for frame in frames] == expected
    for frame in frames:
        red, green, blue = frame.to_bytes()[:3]
        assert red > 245 and max(green, blue) < 10
    assert decoded(dst, "a") == decoded(av_clip, "a")
    assert Fraction(ff.probe_media(dst)["streams"][1]["start_time"]) == Fraction(3, 25)
    assert restored.to_ir() == ir
    with pytest.raises(FileExistsError):
        restored.run(bindings=bindings)


def test_direct_video_callback(av_clip, tmp_path):
    dst = tmp_path / "output.mkv"
    graph = ff.Graph()
    video = graph.input(av_clip).video
    graph.output(dst, video=video.external_transform("edit"), video_codec="ffv1")
    job = graph.to_pipeline()
    with pytest.raises(ValueError, match="edit"):
        job.run(bindings={})
    stop = Event()

    def cancel(sample):
        stop.set()
        return sample.data

    assert job.run(bindings={"edit": cancel}, cancel=stop).cancelled
    assert not dst.exists()
    assert not list(tmp_path.glob(".ffir-*"))
    assert job.run(bindings={"edit": lambda s: s.data}).video == 20
    assert decoded(dst, "v") == decoded(av_clip, "v")
    assert [s["codec_type"] for s in ff.probe_media(dst)["streams"]] == ["video"]


def test_callback_source_in_graph():
    g = ff.Graph()
    source = g.external_source("read")
    source.external_transform("invert").external_sink("display")
    source.external_sink("original")
    seen = []
    samples = [ff.MediaSample(1, Fraction(1, 2)), ff.MediaSample(2, None, "audio")]
    assert g.run(
        bindings={
            "read": lambda: samples,
            "invert": lambda s: -s.data,
            "display": seen.append,
            "original": seen.append,
        }
    ) == ff.ApplicationResult(1, 1, False)
    assert seen == [ff.MediaSample(-1, Fraction(1, 2)), samples[0], samples[1], samples[1]]


@pytest.mark.parametrize(
    "program",
    [
        's.v |> external_transform("paint") |> hflip() -> "o.mkv" {}',
        's.a |> external_transform("paint") -> "o.mkv" {}',
        's.v |> external_sink("observe")\ns.v |> hflip() -> "o.mkv" {}',
        's.v |> external_transform("paint") -> "o.mkv" { copy }',
        's.v |> external_transform("paint") -> "o.mkv" {}\ns.v -> "second.mkv" {}',
        'external_source("camera") |> external_sink("screen")\ns.v -> "o.mkv" {}',
    ],
)
def test_unsupported_callback_placement(program):
    with pytest.raises(ff.DSLTypeError):
        ff.from_dsl('s = open("in.mkv")\n' + program)


def test_no_backend_can_silently_drop_a_callback(tmp_path):
    from ffmpeg_sdk._engine import ensure_ffir

    job = ff.from_dsl('s = open("in.mkv")\ns.v |> external_transform("paint") -> "out.mkv" {}')
    with pytest.raises(ValueError, match="bindings"):
        job.run(check=False)
    with pytest.raises(ValueError, match="libav"):
        job.run(backend="cli", bindings={"paint": lambda s: s.data})
    for method in (job.plan, job.to_shell, job.to_argv):
        with pytest.raises(ValueError, match="bindings"):
            method()
    ir = job.to_ir()
    for version in ("1.2.0", "1.0.0"):
        ir["ir_version"] = version
        result = subprocess.run(
            [ensure_ffir(), "argv", "-"],
            input=json.dumps(ir),
            text=True,
            capture_output=True,
            cwd=tmp_path,
        )
        assert result.returncode and "host bindings" in result.stderr
    with pytest.raises(ff.ValidationError):
        ff.from_ir(ir).check()
    ir = job.to_ir()
    ir["graphs"][0]["links"][0]["from"]["node"] = "x0"
    with pytest.raises(ff.ValidationError):
        ff.from_ir(ir).check()


def test_callback_check_keeps_media_validation_and_cli_fails_closed(tmp_path, capsys):
    from ffmpeg_sdk.cli import main

    job = ff.from_file(EXAMPLE.with_name("grade.ff"))
    ir = job.to_ir()
    next(n for n in ir["graphs"][0]["nodes"] if n["kind"] == "filter")["filter"] = "not_a_filter"
    report = ff.from_ir(ir).check(preflight=False, raise_on_error=False)
    assert not report.ok and "not_a_filter" in str(report)

    plan = tmp_path / "job.json"
    plan.write_text(job.to_json())
    for command in ("compile", "run"):
        assert main([command, "--ir", str(plan), "--json", "--no-check"]) == 2
        result = json.loads(capsys.readouterr().out)
        assert not result["ok"] and "bindings" in result["error"]
