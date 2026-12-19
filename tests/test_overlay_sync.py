"""Check overlay selection against independently constructed frame clocks and YUV planes."""

import json
import subprocess
from bisect import bisect_right
from fractions import Fraction
from math import ceil

import pytest

import intercut as ff
from ffmpeg_sdk._engine import ensure_ffir


def clip(path, size, rate, level, *, duration=2, irregular=False):
    # A distinct level for each frame, plane and input makes selection observable.
    source = (
        f"color=size={size}x{size}:rate={rate}:duration={duration},"
        f"geq=lum={level}+N:cb={level}+N+1:cr={level}+N+2"
    )
    timing = ["-vf", r"settb=1/120,setpts=PTS+mod(N\,3)"] if irregular else []
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            source,
            *timing,
            "-fps_mode",
            "passthrough",
            "-enc_time_base",
            "filter",
            "-c:v",
            "ffv1",
            path,
        ],
        check=True,
        timeout=15,
    )
    return [
        Fraction(i, rate) + (Fraction(i % 3, 120) if irregular else 0)
        for i in range(ceil(duration * rate))
    ]


def render(graph, backend, output):
    pipe = graph.to_pipeline()
    pipe.check(probe_inputs=True)
    # Bound each worker independently so a framesync EOF regression cannot hang CI.
    if backend == "libav":
        subprocess.run(
            [ensure_ffir(), "run", "-", "--json"],
            input=pipe.to_json(),
            text=True,
            check=True,
            timeout=15,
        )
    else:
        subprocess.run(["ffmpeg", "-v", "error", *pipe.plan()[0]], check=True, timeout=15)
    info = json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=time_base:frame=pts",
                "-of",
                "json",
                output,
            ],
            timeout=15,
        )
    )
    tb = Fraction(info["streams"][0]["time_base"])
    pts = [f["pts"] * tb for f in info["frames"]]
    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            output,
            "-fps_mode",
            "passthrough",
            "-pix_fmt",
            "yuv420p",
            "-f",
            "rawvideo",
            "-",
        ],
        timeout=15,
    )
    return pts, raw


def expected_frame(base, inset):
    # A 24x24 inset at (0, 0) on a 48x48 primary. Chroma is half resolution.
    frame = bytearray()
    for plane, width in enumerate((48, 24, 24)):
        base_row = bytes([20 + base + plane]) * width
        row = base_row
        if inset is not None:
            row = bytes([100 + inset + plane]) * (width // 2) + base_row[width // 2 :]
        frame.extend(row * (width // 2))
        frame.extend(base_row * (width // 2))
    return frame


@pytest.mark.parametrize("backend", ["cli", "libav"])
@pytest.mark.parametrize(
    "base_rate,inset_rate,duration,delayed",
    [
        (24, 30, 2, False),
        (30, 24, 2, False),
        (24, 30, 0.5, True),
        (Fraction(24000, 1001), Fraction(30000, 1001), 4, False),
    ],
)
def test_primary_overlay(tmp_path, backend, base_rate, inset_rate, duration, delayed):
    base = tmp_path / "base.nut"
    inset = tmp_path / "inset.nut"
    output = tmp_path / "result.nut"
    clock = clip(base, 48, base_rate, 20, irregular=delayed)
    times = clip(inset, 24, inset_rate, 100, duration=duration, irregular=delayed)
    graph = ff.Graph()
    bg = graph.input(base).video
    fg = graph.input(inset, ts_offset="0.5" if delayed else None).video
    if delayed:
        times = [t + Fraction(1, 2) for t in times]
    video = bg.overlay(fg, sync="primary")
    graph.output(output, video=video, video_codec="ffv1")
    pts, raw = render(graph, backend, output)
    assert pts == clock
    expected = bytearray()
    for i, t in enumerate(clock):
        index = bisect_right(times, t) - 1
        expected.extend(expected_frame(i, index if index >= 0 else None))
    assert raw == expected


@pytest.mark.parametrize("backend", ["cli", "libav"])
@pytest.mark.parametrize("sync", ["pass", "shortest"])
def test_secondary_eof(tmp_path, backend, sync):
    base = tmp_path / "base.nut"
    inset = tmp_path / "inset.nut"
    output = tmp_path / "result.nut"
    clock = clip(base, 48, 12, 20)
    clip(inset, 24, 12, 100, duration=1)
    graph = ff.Graph()
    video = graph.input(base).video.overlay(graph.input(inset).video, sync=sync)
    graph.output(output, video=video, video_codec="ffv1")
    pts, raw = render(graph, backend, output)
    assert pts == (clock if sync == "pass" else clock[:12])
    assert raw == b"".join(expected_frame(i, i if i < 12 else None) for i in range(len(pts)))


def test_dsl_and_raw_overlay_options():
    src = 'a = open("a.mp4")\nb = open("b.mp4")\n(a.v |> overlay(b.v, %s)) -> "o.nut" {}'
    assert "blend=" in ff.from_dsl(src % 'sync: "primary"').to_shell()
    assert "eof_action=pass" in ff.from_dsl(src % 'sync: "pass"').to_shell()
    assert "shortest=1" in ff.from_dsl(src % 'sync: "shortest"').to_shell()
    raw = ff.from_dsl(src % 'ts_sync_mode: "nearest"').to_shell()
    assert "ts_sync_mode=nearest" in raw and "blend=" not in raw
    for bad in ['sync: "other"', 'sync: "pass", shortest: 1']:
        with pytest.raises(ff.DSLTypeError, match="sync.ff:3:.*overlay sync"):
            ff.from_dsl(src % bad, source="sync.ff")


def test_reject_invalid_sync_before_mutating_graph():
    g = ff.Graph()
    bg, fg = g.input("bg").video, g.input("fg").video
    with pytest.raises(ValueError, match="overlay sync must"):
        bg.overlay(fg, sync="unknown")
    for key in ("eof_action", "shortest", "repeatlast", "ts_sync_mode"):
        with pytest.raises(ValueError, match=f"conflicts with {key}"):
            bg.overlay(fg, sync="primary", **{key: 0})
    g.output("out.mkv", video=bg.overlay(fg))
    assert g.to_pipeline().to_shell().count("overlay=") == 1


@pytest.mark.parametrize("policy", ["primary", "pass", "shortest"])
def test_sync_roundtrip_and_timeline(policy):
    g = ff.Graph()
    base = g.input("base.mp4").video.trim(end=2)
    top = g.input("top.mp4").video.trim(end=1)
    video = base.overlay(top, sync=policy)
    g.output("out.mp4", video=video.filter("hflip"))
    job = ff.from_json(g.to_pipeline().to_json())
    (track,) = job.to_timeline().tracks
    assert track.warning is None
    assert len(track.clips) == 2
    assert track.end == (1 if policy == "shortest" else 2)
    assert [(e.name, e.start, e.end) for e in track.effects] == (
        [("hold inset", 1, 2)] if policy == "primary" else []
    )
    rebuilt = ff.from_dsl(ff.decompile(job))
    for p in (job, rebuilt):
        argv = p.to_argv()
        assert argv[argv.index("-fps_mode:v") + 1] == "passthrough"
        assert argv[argv.index("-enc_time_base:v") + 1] == "filter"
        assert ("blend=" in p.to_shell()) == (policy == "primary")
        p.check()


def test_only_timed_output_uses_filter_clock():
    g = ff.Graph()
    base, inset = g.input("a.nut").video, g.input("b.nut").video
    g.output("mixed.nut", video=base.overlay(inset, sync="primary"))
    g.output("original.nut", video=base)
    p = g.to_pipeline()
    mixed, original = p.to_ir()["outputs"]
    assert mixed["streams"][0]["fps_mode"] == "passthrough"
    assert "fps_mode" not in original["streams"][0]
    assert p.to_shell().count("-enc_time_base:v filter") == 1
    imported = ff.from_cli(p.to_argv())
    assert not imported.gaps
    imported.check()
