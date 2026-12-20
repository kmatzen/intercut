"""Post-render verification uses actual decoded PTS, even with reordered packets."""

import itertools
import json
import shlex
import subprocess
from fractions import Fraction

import pytest

from ffmpeg_sdk import verify
from intercut import VerificationError, assert_output, verify_output


def render(path, args):
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", *shlex.split(args), str(path)], check=True)
    return path


@pytest.fixture(scope="module")
def tracks(tmp_path_factory):
    # Interleave stream types so media ordinals differ from container indices.
    return render(
        tmp_path_factory.mktemp("tracks") / "tracks.nut",
        "-f lavfi -i testsrc2=s=64x48:r=10:d=1 -f lavfi -i sine=d=1:r=8000 "
        "-itsoffset 0.375 -f lavfi -i sine=d=0.5:r=8000 "
        "-f lavfi -i testsrc2=s=32x24:r=5:d=1 "
        "-map 1:a -map 0:v -map 2:a -map 3:v -c:v ffv1 -c:a pcm_s16le",
    )


@pytest.fixture(scope="module")
def bframes(tmp_path_factory):
    return render(
        tmp_path_factory.mktemp("decode") / "bframes.mp4",
        "-f lavfi -i testsrc2=s=64x48:r=10:d=1 -c:v mpeg4 -bf 2 -movflags +faststart",
    )


def test_media_ordinals_and_offset(tracks):
    report = assert_output(
        tracks,
        frames=5,
        duration=1,
        av_offset="3/8",
        video_stream=1,
        audio_stream=1,
        timestamps=True,
    )
    assert report.ok
    assert report.actual == {"frames": 5, "duration": "1", "av_offset": "3/8"}
    assert json.loads(json.dumps(report.to_dict()))["errors"] == []
    assert_output(tracks, frames=10, av_offset=0)
    assert_output(tracks, av_offset=0.37, audio_stream=1, tolerance="1/200")
    with pytest.raises(VerificationError, match="av_offset") as failed:
        assert_output(tracks, av_offset=0.37, audio_stream=1, tolerance="1/201")
    assert failed.value.report.errors[0]["actual"] == "3/8"


def test_bframes_do_not_compare_packet_pts_in_decode_order(bframes, tracks):
    packets = json.loads(
        subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "packet=pts,dts", "-of", "json", bframes]
        )
    )["packets"]
    assert packets[0]["dts"] < 0
    assert any(a["pts"] > b["pts"] for a, b in itertools.pairwise(packets))
    # The same presentation clock in different time bases and codecs.
    assert_output(bframes, reference=tracks, timestamps=True, frames=10, duration=1)


def test_irregular_absolute_times_and_inclusive_tolerance(tmp_path):
    def clip(name, expression):
        return render(
            tmp_path / name,
            "-f lavfi -i testsrc2=s=64x48:r=10:d=0.6 "
            f"-vf setpts=PTS+{expression} -fps_mode passthrough -c:v ffv1",
        )

    var = clip("variable.nut", "floor(N/3)+2")
    shifted = clip("shifted.nut", "floor(N/3)+3")
    other = clip("other.nut", "floor(N/4)+2")
    assert_output(var, frames=6, timestamps=True, reference=shifted, tolerance=Fraction(1, 10))
    mismatch = verify_output(var, reference=shifted)
    assert mismatch.errors[0]["location"] == "output.v:0.frame[0].pts"
    # Equal frame counts and matching endpoints can hide a shifted interior frame.
    (issue,) = verify_output(var, reference=other).errors
    assert issue["code"] == "video_pts"
    assert issue["location"] == "output.v:0.frame[3].pts"
    assert (issue["actual"], issue["expected"]) == ("3/5", "1/2")


def test_lossy_frame_uses_inclusive_per_channel_limit(bframes, tracks):
    # Independent raw decodes of the MPEG-4 and FFV1 versions of testsrc2.
    def rgb(path):
        return subprocess.check_output(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                path,
                "-map",
                "0:v:0",
                "-pix_fmt",
                "rgb24",
                "-frames:v",
                "1",
                "-f",
                "rawvideo",
                "-",
            ],
            timeout=15,
        )

    limit = max(abs(a - b) for a, b in zip(rgb(bframes), rgb(tracks), strict=True))
    assert limit > 0
    opts = {"reference": tracks, "pixel_frames": [0]}
    assert_output(bframes, **opts, pixel_tolerance=limit)
    (mismatch,) = verify_output(bframes, **opts, pixel_tolerance=limit - 1).errors
    assert mismatch["code"] == "pixels" and mismatch["time"] == "0"


def test_failed_assertions_and_missing_reference_stream(tracks, bframes):
    report = verify_output(tracks, frames=9, duration=2, av_offset=-1)
    assert not report.ok
    errors = report.to_dict()["errors"]
    assert {e["code"] for e in errors} == {"frame_count", "duration", "av_offset"}
    for error in errors:
        assert error["hint"] and error["location"] and error["stage"] == "verify"
        assert error["actual"] != error["expected"]
    with pytest.raises(VerificationError) as failure:
        report.raise_for_error()
    assert failure.value.report is report
    assert (
        verify_output(tracks, video_stream=1, reference=bframes).errors[0]["code"]
        == "missing_stream"
    )


def test_reference_with_extra_tail(tmp_path, bframes):
    short = render(tmp_path / "short.nut", "-f lavfi -i testsrc2=s=64x48:r=10:d=0.9 -c:v ffv1")
    for output, reference in ((short, bframes), (bframes, short)):
        (issue,) = verify_output(output, reference=reference, tolerance=10).errors
        assert issue["location"] == "output.v:0.frame[9].pts"
        assert issue["code"] == "video_pts"


def test_empty_invalid_truncated_and_missing_files(tmp_path, bframes):
    absent = tmp_path / "no-media.mkv"
    truncated = tmp_path / "truncated.mp4"
    data = bframes.read_bytes()
    truncated.write_bytes(data[: len(data) // 2])
    empty = tmp_path / "empty.mp4"
    empty.touch()
    for source in (absent, empty, truncated):
        result = verify_output(source, frames=10)
        assert not result.ok
        assert result.errors[0]["code"] in {"probe_failed", "empty_stream", "frame_count"}
    assert verify_output(bframes, reference=absent).errors[0]["location"] == "reference"
    assert verify_output(bframes, av_offset=0).errors[0]["location"] == "output.a:0"


@pytest.mark.parametrize(
    "options",
    [
        {"frames": 1.5},
        {"frames": 0},
        {"frames": True},
        {"video_stream": -1},
        {"audio_stream": "0"},
        {"av_offset": "inf"},
        {"duration": -1},
        {"tolerance": "-1/3"},
        {"tolerance": "1/0"},
        {"layout": "video,audio"},
        {"layout": ["unknown type"]},
        {"reference": "ref", "pixel_frames": []},
        {"reference": "ref", "pixel_frames": [True]},
        {"reference": "ref", "pixel_frames": [-1]},
        {"reference": "ref", "pixel_frames": [0], "region": (1, 1, 0, 2)},
        {"region": (0, 0, 3, 3)},
        {"pixel_tolerance": 256},
        {"audio_channel": 0},
        {"silence": True, "audio_channel": -1},
        {"samples": True, "silence": True, "reference": "ref"},
        {"sample_tolerance": float("nan"), "silence": True},
        {"audio_interval": (0, 1)},
        {"audio_interval": (-1, 1), "max_audio_drift": 0},
        {"max_audio_drift": "-1/500"},
    ],
)
def test_invalid_options_rejected_before_decode(options):
    with pytest.raises(ValueError):
        verify_output("unused", **options)


def test_layout_only_reads_metadata(tracks, monkeypatch):
    def unexpected(*args):
        pytest.fail("layout should not decode frames")

    monkeypatch.setattr(verify, "_records", unexpected)
    kinds = ["audio", "video", "audio", "video"]
    assert assert_output(tracks, layout=kinds).actual == {"layout": kinds}
    (error,) = verify_output(tracks, layout=kinds[::-1]).errors
    assert error["code"] == "layout"
    assert (error["actual"], error["expected"]) == (kinds, kinds[::-1])


def test_timing_only_never_calls_ffmpeg(tracks, monkeypatch):
    run = subprocess.Popen

    def check_command(command, *args, **kwargs):
        assert command[0] == "ffprobe"
        return run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", check_command)
    report = assert_output(tracks, frames=10, timestamps=True, reference=tracks)
    assert report.actual == {"frames": 10, "duration": "1"}


def test_missing_timestamps_and_duration_are_not_estimated(monkeypatch, bframes):
    def unknown(*args):
        yield "packet", {"stream_index": "0", "dts": "N/A"}
        yield "frame", {"stream_index": "0", "pts": "N/A", "duration": "N/A"}

    monkeypatch.setattr(verify, "_records", unknown)
    report = verify_output(bframes, timestamps=True, duration=1)
    assert {e["code"] for e in report.errors} == {"missing_pts", "missing_dts", "duration"}
    assert report.actual["duration"] is None


def test_first_duplicate_per_stream_only(monkeypatch, bframes):
    def duplicate(*args):
        for _ in range(100):
            yield "packet", {"stream_index": "0", "dts": "0"}
            yield "frame", {"stream_index": "0", "pts": "0", "duration": "1"}

    monkeypatch.setattr(verify, "_records", duplicate)
    report = verify_output(bframes, frames=100, timestamps=True)
    assert [e["code"] for e in report.errors] == ["dts_order", "pts_order"]
    assert report.errors[1]["location"] == "output.v:0.frame[1].pts"


def test_verify_cli(tracks, capsys):
    from ffmpeg_sdk.cli import main

    args = [
        "verify",
        str(tracks),
        "--json",
        "--timestamps",
        "--reference",
        str(tracks),
        "--duration",
        "1",
        "--audio-stream",
        "1",
        "--av-offset",
        "3/8",
    ]
    assert main([*args, "--frames", "10"]) == 0
    assert json.loads(capsys.readouterr().out)["actual"]["av_offset"] == "3/8"
    assert main([*args, "--frames", "9"]) == 1
    (error,) = json.loads(capsys.readouterr().out)["errors"]
    assert error["code"] == "frame_count" and error["actual"] == 10 and error["expected"] == 9
    assert main([*args, "--tolerance", "-1"]) == 2
    assert json.loads(capsys.readouterr().out)["stage"] == "verify"
    assert main(["verify", str(tracks), "--frames", "1"]) == 1
    assert "frame_count" in capsys.readouterr().err


def test_verify_content_cli(tracks, capsys):
    from ffmpeg_sdk.cli import main

    args = ["verify", str(tracks), "--json", "--audio-stream", "1"]
    audio = shlex.split("--audio-channel 0 --audio-interval 0 1/4 --max-audio-drift 0")
    picture = shlex.split(
        "--layout audio,video,audio,video --video-stream 1 "
        "--pixel-frame 0 --pixel-frame 4 --region 2 2 8 8 --pixel-tolerance 1"
    )
    assert main([*args, "--reference", str(tracks), *picture, "--samples", *audio]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["actual"]["pixel_frames"] == [0, 4]
    assert result["actual"]["layout"] == ["audio", "video", "audio", "video"]

    assert main([*args, "--silence", *audio]) == 1
    (error,) = json.loads(capsys.readouterr().out)["errors"]
    assert error["code"] == "silence" and "a:1" in error["location"]
    assert Fraction(error["time"]) == Fraction(3, 8) + Fraction(1, 8000)
    assert error["actual"] != error["expected"]
    assert main([*args, "--silence", *audio, "--sample-tolerance", "0.125"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"]


@pytest.mark.parametrize(
    "options", ["--pixel-frame 0", "--samples", "--audio-interval 2 1 --silence"]
)
def test_verify_cli_invalid_content_options(options, capsys):
    from ffmpeg_sdk.cli import main

    assert main(["verify", "unused", "--json", *shlex.split(options)]) == 2
    error = json.loads(capsys.readouterr().out)
    assert error["stage"] == "verify" and not error["ok"] and error["error"]
