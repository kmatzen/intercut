"""Timeline planning and actual FFmpeg stream clocks."""

import json
import subprocess
from fractions import Fraction as F
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

import intercut as ff
from examples import multitrack
from ffmpeg_sdk._engine import ensure_ffir
from ffmpeg_sdk.cli import main

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def test_montage(tmp_path):
    path = EXAMPLES / "montage.ff"
    pipeline = ff.from_file(path)
    t = pipeline.to_timeline()
    video, audio = t.tracks
    assert video.end == audio.end == 5
    assert [(c.start, c.end, c.source_start) for c in video.clips] == [
        (0, 2, F(1, 4)),
        (F(3, 2), F(7, 2), F(1, 2)),
        (3, 5, F(3, 4)),
    ]
    assert [(e.name, e.start, e.end) for e in video.effects] == [
        ("fade", F(3, 2), 2),
        ("wipeleft", 3, F(7, 2)),
    ]
    assert [(e.start, e.end) for e in audio.effects] == [(0, F(1, 5)), (F(9, 2), 5)]
    assert ff.from_json(pipeline.to_json()).to_timeline() == t
    for ext in ("svg", "json", "html"):
        dest = tmp_path / ("test." + ext)
        assert main(["timeline", str(path), "-o", str(dest)]) == 0
        assert dest.read_text().strip() == getattr(t, "to_" + ext)()
    assert json.loads(t.to_json())["tracks"][0]["clips"][2]["source_end"] == "11/4"
    svg = ff.from_file(path, params={"first": "<a&b>.mov"}).to_timeline().to_svg()
    ET.fromstring(svg)
    assert "&lt;a&amp;b&gt;" in svg


def test_split_overlay_concat():
    tracks = ff.from_file(EXAMPLES / "pip_grid.ff").to_timeline().tracks
    assert [(t.output, t.media) for t in tracks] == [
        (name, m) for name in ("hd.mp4", "preview.mp4") for m in ("video", "audio")
    ]
    assert all(t.end == F(3, 2) for t in tracks)
    # The preview reuses each timed contribution with one extra scale filter.
    from dataclasses import replace

    assert tracks[0].clips == tuple(replace(c, layers=c.layers[:-1]) for c in tracks[2].clips)
    assert all(c.layers[-1].name == "scale" for c in tracks[2].clips)
    assert tracks[1].clips == tracks[3].clips
    assert len(tracks[0].clips) == 6
    assert [c.start for c in tracks[1].clips] == [0, F(1, 2), F(1, 2)]


def test_unequal_concat_pads_and_independent_final_ends():
    g = ff.Graph()
    a, b = g.input("a.mov"), g.input("b.mov")
    v, s = g.concat(
        [(a.video.trim(end=2), a.audio.trim(end=1)), (b.video.trim(end=1), b.audio.trim(end=3))],
        audio=True,
    )
    g.output("result.mov", video=v, audio=s)
    video, audio = g.to_pipeline().to_timeline().tracks
    assert (video.end, audio.end) == (3, 5)
    assert video.clips[1].start == audio.clips[1].start == 2
    assert audio.clips[0].end == 1  # remaining second is padding, not source audio


def test_exact_clock_trim_speed_and_seek():
    g = ff.Graph()
    a = g.input("a.mov", start="00:01:12.500", duration="4s", ts_offset="125ms")
    video = a.video.trim(start="0.25", end="3.25").filter("setpts", "PTS/2")
    g.output("result.mov", video=video, audio=a.audio, start="0.25", shortest=True)
    video, audio = g.to_pipeline().to_timeline().tracks
    assert video.end == audio.end == F(5, 4)
    assert video.clips[0].rate == 2
    assert video.clips[0].source_start == F("73.125")
    assert audio.clips[0].source_start == F("72.625")
    assert video.clips[0].source_end == F("75.625")


def test_unreset_and_unknown():
    g = ff.Graph()
    inp = g.input("a.mov")
    g.output(
        "result.mov",
        video=inp.video.trim(start=2, end=4, reset_pts=False),
        audio=inp.audio.filter("asetpts", "PTS+sin(T)"),
    )
    v, a = g.to_pipeline().to_timeline().tracks
    assert (v.start, v.end) == (2, 4)
    assert a.warning and a.end is None
    assert ff.from_cli("ffmpeg -i a -map 0:v:0 -c copy o.mkv").to_timeline().tracks[0].end is None


def test_multitrack_recipe(tmp_path):
    out = tmp_path / "review files"
    multitrack.render(out)
    timeline = ff.from_json(out / "plan.json").to_timeline(probe_inputs=True)
    assert [t.start for t in timeline.tracks] == [0, F(3, 8), 0]
    assert [t.end for t in timeline.tracks] == [3, F(19, 8), 3]
    assert timeline.at("1/4")["tracks"][1]["clips"] == []
    cue = timeline.at("1/2")["tracks"][1]["clips"][0]
    assert (cue["index"], cue["source_time"], cue["clip_time"]) == (1, "1/2", "1/8")

    streams = ff.probe_media(out / "review.mkv")["streams"]
    assert [s["codec_name"] for s in streams] == ["ffv1", "pcm_s16le", "flac"]
    assert [int(s["sample_rate"]) for s in streams[1:]] == [32000, 48000]
    assert ET.parse(out / "timeline.svg").find(".//{*}image") is not None
    assert "review.mkv" in (out / "review.html").read_text()
    with pytest.raises(FileExistsError):
        multitrack.render(out)


@pytest.fixture
def media(tmp_path):
    path = tmp_path / "tracks.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=s=96x64:r=24:d=2",
            "-f",
            "lavfi",
            "-i",
            "sine=sample_rate=48000:duration=2",
            "-itsoffset",
            "0.375",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=710:sample_rate=32000:duration=1",
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-map",
            "2:a",
            "-c:v",
            "ffv1",
            "-c:a",
            "pcm_s16le",
            str(path),
        ],
        check=True,
    )
    return path


def test_media_and_absolute_maps(media):
    p = ff.from_cli(
        ["ffmpeg", "-i", str(media), "-map", "0:2", "-map", "0:a", "-c", "copy", "out.mkv"]
    )
    tracks = p.to_timeline(probe_inputs=True).tracks
    assert [t.clips[0].index for t in tracks] == [1, 0, 1]
    assert [t.index for t in tracks] == [0, 1, 2]
    assert [t.start for t in tracks] == [F(3, 8), 0, F(3, 8)]
    assert [t.end for t in tracks] == [F(11, 8), 2, F(11, 8)]
    dsl = ff.from_dsl(f's = open("{media}")\ns.stream("audio", 1) -> "out.mka" {{ aac(128k) }}')
    selected = dsl.to_timeline(probe_inputs=True)
    assert selected.tracks[0].clips == tracks[0].clips
    assert "data:image/png;base64," in selected.to_html(previews=True)


@pytest.mark.parametrize("backend", ["cli", "libav"])
def test_encoder_scoping_and_clock_fanout(media, tmp_path, backend):
    g = ff.Graph()
    a = g.input(media)
    b = g.input(media, ts_offset="0.125")
    dst = tmp_path / "combined.mkv"
    other = tmp_path / "other.mkv"
    g.output(
        dst,
        video=a.video,
        video_codec="ffv1",
        streams=[(b.stream("audio", 1), {"codec": "pcm_s16le"}), (a.audio, {"codec": "flac"})],
    )
    g.output(other, audio=a.audio, audio_codec="pcm_s16le")
    p = g.to_pipeline()
    plan = p.to_timeline(probe_inputs=True)
    assert [t.start for t in plan.tracks] == [0, F(1, 2), 0, 0]
    assert [t.end for t in plan.tracks] == [2, F(3, 2), 2, 2]
    ir = tmp_path / "job.json"
    ir.write_text(p.to_json())
    native = subprocess.check_output([ensure_ffir(), "argv", ir], text=True).strip()
    assert native == " ".join(p.to_argv(include_ffmpeg=True))
    assert p.run(backend=backend, raise_on_error=True).ok
    streams = ff.probe_media(dst)["streams"] + ff.probe_media(other)["streams"]
    assert [s["codec_name"] for s in streams] == ["ffv1", "pcm_s16le", "flac", "pcm_s16le"]
    for stream, track in zip(streams, plan.tracks, strict=True):
        tick = F(stream["time_base"])
        assert F(stream["start_time"]) == track.start
        end = stream["tags"]["DURATION"]
        assert abs(F(end.split(":")[-1]) - track.end) <= tick


def test_distinct_video_clocks_and_trim_reset(monkeypatch):
    def probe(_):
        return {
            "format": {"start_time": "10"},
            "streams": [
                {
                    "index": 0,
                    "codec_type": "video",
                    "start_pts": 900000,
                    "duration_ts": 900900,
                    "time_base": "1/90000",
                },
                {
                    "index": 1,
                    "codec_type": "video",
                    "start_pts": 315,
                    "duration_ts": 150,
                    "time_base": "1/30",
                },
            ],
        }

    monkeypatch.setattr("ffmpeg_sdk.pipeline.probe_media", probe)
    g = ff.Graph()
    a = g.input(__file__)
    other = a.stream("video", 1)
    g.output("two.mkv", streams=[(other, {"codec": "ffv1"}), (a.video, {"codec": "libx264"})])
    g.output("reset.mkv", video=other.trim(start=1, end=3))
    timeline = g.to_pipeline().to_timeline(probe_inputs=True)
    b, a, cut = timeline.tracks
    assert (b.start, b.end) == (F(1, 2), F(11, 2))
    assert (a.start, a.end) == (0, F(1001, 100))
    assert (cut.start, cut.end) == (0, 2)
    assert cut.clips[0].source_start == 1
    assert cut.clips[0].index == 1


def test_gif_tracks_main_video(media):
    job = ff.from_file(EXAMPLES / "palette_gif.ff", params={"in": str(media)})
    t = job.to_timeline(probe_inputs=True)
    assert t.tracks[0].end == 2
    assert len(t.tracks[0].clips) == 1
    assert "data:image/png;base64," in t.to_svg(previews=True)


def test_mix_with_delayed_contribution():
    g = ff.Graph()
    a = g.input("a.wav", duration=2)
    b = g.input("b.wav", duration=1)
    delayed = b.audio.filter("adelay", delays="1500", all=1)
    mix = g.apply("amix", [a.audio, delayed], inputs=2, duration="longest")
    g.output("mix.wav", audio=mix)
    (track,) = g.to_pipeline().to_timeline().tracks
    assert (track.start, track.end) == (0, F(5, 2))
    assert track.clips[1].start == F(3, 2)
    assert track.clips[1].source_start == 0


def test_ascii_montage_to_stdout(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    args = ["timeline", str(EXAMPLES / "montage.ff"), "--format", "ascii", "--width", "72"]
    assert main([*args, "--at", "7/4"]) == 0
    out, err = capsys.readouterr()
    assert not err and not list(tmp_path.iterdir())
    assert out.isascii() and "\x1b" not in out
    lines = out.splitlines()
    assert lines[0].startswith("@ 1.75s") and max(map(len, lines)) == 72
    assert {line.index("|") for line in lines if "|" in line} == {lines[1].index("|")}
    assert [s.strip() for s in lines if "source" in s] == [
        "source 2s",
        "source 3/4s",
        "source 7/4s",
    ]
    assert any("fade" in line and "*|*" in line for line in lines)


def test_text_playhead_is_exact_at_a_cut():
    t = ff.from_file(EXAMPLES / "montage.ff").to_timeline()
    before = t.to_text(at="1.999999", ascii=True)
    assert before.startswith("@ 1.999999s") and before.count("source ") == 3
    assert t.to_text(at=2).count("source ") == 2
    assert t.to_text(at="1001/30000").startswith("@ 1001/30000s")
    unknown = ff.from_cli("ffmpeg -i a -map 0:v:0 -c copy o.mkv").to_timeline()
    assert unknown.to_text(at=0).splitlines()[1].endswith("?")


def test_ascii_cut_shares_one_boundary():
    g = ff.Graph()
    a, b = g.input("a.mov", duration=1), g.input("b.mov", duration=1)
    g.output("out.mov", video=g.concat([a.video, b.video]))
    _, track, left, right = g.to_pipeline().to_timeline().to_text(width=72, ascii=True).splitlines()
    assert left.index("#") == track.index("#")
    assert len(left) == right.index("#")
    assert len(right) == len(track)


def test_invalid_timeline_time_returns_json_error(capsys):
    args = ["timeline", str(EXAMPLES / "montage.ff"), "--format", "json", "--at", "1/0"]
    assert main(args) == 2
    error = json.loads(capsys.readouterr().out)
    assert not error["ok"] and error["stage"] == "timeline"
    assert "zero denominator" in error["error"]


def test_hierarchical_text_and_agent_query(capsys):
    grid = ff.from_file(EXAMPLES / "pip_grid.ff").to_timeline()
    text = grid.to_text(width=96, expanded=True, ascii=True, at=1)
    assert text.isascii() and max(map(len, text.splitlines())) <= 96
    assert "xstack[3]" in text and "hflip" in text and "overlay" in text
    active = grid.at(1)["tracks"][0]["clips"]
    assert len(active) == 5
    assert [c["source_time"] for c in active] == ["1", "1/2", "1", "1/2", "1"]
    assert active[0]["layers"][-2]["time"] == "1/2"
    assert active[0]["layers"][-1]["time"] == "1"
    assert not grid.at("1.5")["tracks"][0]["clips"]
    assert main(["timeline", str(EXAMPLES / "montage.ff"), "--format", "json", "--at", "3.25"]) == 0
    query = json.loads(capsys.readouterr().out)
    assert query["tracks"][0]["effects"] == ["wipeleft"]
    assert [c["source_time"] for c in query["tracks"][0]["clips"]] == ["9/4", "1"]


def test_keyframe_clocks_validation_and_retiming():
    for easing, expected in [
        ("hold", 0),
        ("linear", 0.25),
        ("ease_in", 0.0625),
        ("ease_out", 0.4375),
        ("ease_in_out", 0.15625),
        ("cubic", 0.15625),
    ]:
        curve = ff.Keyframes([(0, 0), (1, 1)], easing=easing)
        assert curve.at(-1) == 0 and curve.at(1) == curve.at(2) == 1
        assert curve.at("1/4") == expected
    for points in [[], [(1, 0), (1, 1)], [(1, 0), (0, 1)], [(0, float("nan"))]]:
        with pytest.raises(ValueError):
            ff.Keyframes(points)
    g = ff.Graph()
    a = g.input("test.mkv", duration=4)
    layer = a.video.opacity(ff.Keyframes([(0, 0), (4, 1)]))
    g.output(
        "out.mkv", video=layer.trim(start=1, end=3).filter("reverse").filter("setpts", "PTS/2")
    )
    t = g.to_pipeline().to_timeline()
    clip = t.at("1/4")["tracks"][0]["clips"][0]
    assert clip["source_time"] == "5/2"
    assert clip["layers"][1]["properties"]["opacity"] == 0.625
    assert "polyline" in t.to_svg()


def test_animated_roundtrip_and_safe_edits(tmp_path, capsys):
    path = EXAMPLES / "animated.ff"
    p = ff.from_file(path)
    t = p.to_timeline()
    assert "n8.x=432" in t.to_text(at="1.5")
    assert "◆" in t.to_text()
    assert ff.from_json(p.to_json()).to_timeline() == t
    dest = tmp_path / "edit.json"
    args = ["timeline", str(path), "--key", "n8.x=1.5:240", "--save-ir", str(dest)]
    assert main(args) == 0
    assert main(args) == 2
    assert "n8.x=240" in ff.from_json(dest).to_timeline().to_text(at="1.5")
    assert "n8.x=432" in p.to_timeline().to_text(at="1.5")
    with pytest.raises(ValueError):
        p.with_keyframe("n7.opacity", 1, 2)
    with pytest.raises(ValueError):
        p.with_keyframe("n0.x", 1, 2)
    html = (
        ff.from_file(path, params={"base": "</script><script>alert(1)</script>.mov"})
        .to_timeline()
        .to_html()
    )
    assert "<script>alert" not in html and 'type="range"' in html
    ET.fromstring(t.to_svg())


@pytest.mark.parametrize("backend", ["cli", "libav"])
def test_rendered_keyframes_and_intermediate(tmp_path, backend):
    g = ff.Graph()
    for name, color, w in [("base", "black", 128), ("inset", "white", 32)]:
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"color=c={color}:s={w}x32:r=4:d=2",
                "-c:v",
                "ffv1",
                str(tmp_path / (name + ".mkv")),
            ],
            check=True,
        )
    base = g.input(tmp_path / "base.mkv").video
    inset = g.input(tmp_path / "inset.mkv").video.opacity(
        ff.Keyframes([(0, 0), (1, 1), (2, 0)], easing="ease_in_out")
    )
    comp = base.overlay(inset, x=ff.Keyframes([(0, 0), (1, 64), (2, 0)]), y=0)
    dst = tmp_path / "out.mkv"
    g.output(dst, video=comp, video_codec="ffv1")
    job = g.to_pipeline()
    png = job.preview_frame(comp.node_id, "1")
    assert not dst.exists()
    assert png.startswith(b"\x89PNG")
    assert job.run(backend=backend, raise_on_error=True).ok
    data = subprocess.check_output(
        ["ffmpeg", "-v", "error", "-i", str(dst), "-pix_fmt", "gray", "-f", "rawvideo", "-"]
    )

    def pixel(n, x):
        return data[(n * 32 + 12) * 128 + x]

    assert pixel(0, 8) < 5 and 115 <= pixel(2, 40) <= 140
    assert pixel(4, 8) < 5 and pixel(4, 72) > 245
