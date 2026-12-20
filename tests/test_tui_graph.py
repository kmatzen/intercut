"""Inspection isolates the selected filter pad and its actual input streams."""

import asyncio
import subprocess
from fractions import Fraction as F
from pathlib import Path

import pytest

import intercut as ff
from ffmpeg_sdk._tui_frames import index_frames
from ffmpeg_sdk._tui_graph import video_args


@pytest.fixture
def media(tmp_path):
    path = tmp_path / "two views.nut"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=black:s=64x32:r=4:d=1",
            "-f",
            "lavfi",
            "-i",
            "color=white:s=64x32:r=4:d=1",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=8000:cl=mono:d=1",
            "-map",
            "0:v",
            "-map",
            "2:a",
            "-map",
            "1:v",
            "-c:v",
            "ffv1",
            "-c:a",
            "pcm_s16le",
            path,
        ],
        check=True,
        timeout=10,
    )
    return path


def _levels(pipe, track):
    args = video_args(pipe, track, "scale=1:1:flags=area,format=gray")
    return subprocess.check_output(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            *args,
            "-fps_mode",
            "passthrough",
            "-threads:v",
            "1",
            "-f",
            "rawvideo",
            "pipe:1",
        ],
        timeout=10,
    )


def test_direct_maps_and_input_clock(media):
    g = ff.Graph()
    src = g.input(media, start=0.25, duration=0.5)
    g.output("unused.nut", streams=[(src.stream("video", 1), {}), (src.video, {})])
    pipe = g.to_pipeline()
    white, black = pipe.to_timeline().tracks
    assert asyncio.run(index_frames(pipe, white)) == (F(0), F(1, 4))
    delayed = ff.Graph()
    delayed.output("later.nut", video=delayed.input(media, ts_offset=0.5).video)
    later = delayed.to_pipeline()
    assert asyncio.run(index_frames(later, later.to_timeline().tracks[0]))[0] == F(1, 2)
    bright, dark = _levels(pipe, white), _levels(pipe, black)
    assert len(bright) == len(dark) == 2
    assert min(bright) > 225 and max(dark) < 30

    broad = ff.from_cli(["ffmpeg", "-i", str(media), "-map", "0:v", "unused.nut"])
    with pytest.raises(ValueError, match="indices"):
        video_args(broad, broad.to_timeline().tracks[0])
    tracks = broad.to_timeline(probe_inputs=True).tracks
    assert _levels(broad, tracks[1]) == bright * 2


def test_prune_unrelated_input_and_drain_unused_pads(media, tmp_path):
    g = ff.Graph()
    missing = g.input(tmp_path / "not-needed.mkv")
    src = g.input(media)
    v, a = g.concat([(src.video, src.audio), (src.stream("video", 1), src.audio)], audio=True)
    g.output(tmp_path / "unused.nut", video=missing.video.filter("vflip"))
    g.output(tmp_path / "normal.nut", video=v, audio=a)
    g.output(tmp_path / "inverse.nut", video=v.filter("negate"))
    pipe = g.to_pipeline()
    original = pipe.to_ir()
    _, normal, audio, inverse = pipe.to_timeline().tracks
    with pytest.raises(ValueError, match="video track"):
        video_args(pipe, audio)
    args = video_args(pipe, normal)
    assert args.count("-i") == 1 and "negate" not in " ".join(args)
    assert {"-y", "-c:v", str(tmp_path / "normal.nut")}.isdisjoint(args)
    levels = _levels(pipe, normal)
    assert len(levels) == 8 and max(levels[:4]) < 30 and min(levels[4:]) > 225
    inverse_levels = _levels(pipe, inverse)
    assert len(inverse_levels) == 8 and inverse_levels[0] > 225 and inverse_levels[-1] < 30
    assert pipe.to_ir() == original
    assert list(tmp_path.iterdir()) == [media]


def test_primary_uses_hidden_clock_branch(media, tmp_path):
    inset = tmp_path / "inset.nut"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=white:s=16x16:r=7:d=1",
            "-c:v",
            "ffv1",
            inset,
        ],
        check=True,
        timeout=10,
    )
    pipe = ff.from_file(
        Path(__file__).resolve().parents[1] / "examples/primary.ff",
        params={"base": str(media), "inset": str(inset)},
    )
    track = pipe.to_timeline().tracks[0]
    assert asyncio.run(index_frames(pipe, track)) == tuple(F(i, 4) for i in range(4))
    assert all(v > 0 for v in _levels(pipe, track))


def test_reject_ambiguous_clocks_and_unsafe_sources(tmp_path):
    src = tmp_path / "local.nut"
    src.touch()
    g = ff.Graph()
    g.output("unused.nut", video=g.input(src).video.filter("hflip"))
    pipe = g.to_pipeline()
    track = pipe.to_timeline().tracks[0]
    for options in (
        {"raw": ["-y"]},
        {"seek": {"at": "1"}},
        {"shortest": {"enabled": True}},
        {"options": {"r": 12}},
        {"written": [{"token": "-fps_mode:v", "value": "cfr"}]},
    ):
        doc = pipe.to_ir()
        doc["outputs"][0].update(options)
        with pytest.raises(ValueError):
            video_args(ff.from_ir(doc), track)
    for options in (
        {"url": "https://example.invalid/video.mkv"},
        {"format": "lavfi"},
        {"options": {"dump_attachment": "surprise.bin"}},
        {"loops": -1},
    ):
        doc = pipe.to_ir()
        doc["inputs"][0].update(options)
        with pytest.raises(ValueError):
            video_args(ff.from_ir(doc), track)
    doc = pipe.to_ir()
    doc["outputs"].append(doc["outputs"][0])
    with pytest.raises(ValueError, match="unique"):
        video_args(ff.from_ir(doc), track)
    doc = pipe.to_ir()
    filter_node = next(n for n in doc["graphs"][0]["nodes"] if n["kind"] == "filter")
    filter_node.update(kind="raw_filter", source="movie=other.mkv")
    with pytest.raises(ValueError, match="Unsupported"):
        video_args(ff.from_ir(doc), track)
