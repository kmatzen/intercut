"""Decoded audio checks use the selected track, channel and sample clock."""

import subprocess

import pytest

from intercut import assert_output, verify_output


def render(path, *args):
    subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", *args, "-c:a", "pcm_s16le", path],
        check=True,
        timeout=15,
    )
    return path


@pytest.fixture(scope="module")
def tracks(tmp_path_factory):
    root = tmp_path_factory.mktemp("audio")
    # Both stereo tracks start at 1/8 s. Only the second contains a pulse,
    # in the right channel at sample 2000 (1/4 s after the track starts).
    inputs = ["-f", "lavfi", "-i", "testsrc2=r=10:s=64x48:d=0.5"]
    for right in ("0", r"eq(n\,2000)*0.25"):
        source = f"aevalsrc=0|{right}:s=8000:d=0.5"
        inputs.extend(["-itsoffset", "0.125", "-f", "lavfi", "-i", source])
    common = [*inputs, "-map", "1:a", "-map", "0:v", "-c:v", "ffv1"]
    correct = render(root / "correct.nut", *common, "-map", "2:a")
    wrong = render(root / "wrong.nut", *common, "-map", "1:a")
    return correct, wrong


def test_wrong_audio_track_with_matching_video_and_timing(tracks):
    correct, wrong = tracks
    options = {"reference": correct, "audio_stream": 1, "frames": 5, "av_offset": "1/8"}
    assert_output(wrong, **options)
    assert_output(wrong, **options, samples=True, audio_channel=0)
    assert_output(wrong, **options, samples=True, audio_interval=(0, "1/4"))
    assert_output(wrong, **options, samples=True, sample_tolerance=0.25)
    result = verify_output(wrong, **options, samples=True)
    (issue,) = result.errors
    assert issue["code"] == "samples" and "a:1" in issue["location"]
    assert issue["time"] == "3/8"
    assert (issue["actual"], issue["expected"]) == (0, 0.25)


def test_silence_in_half_open_sample_windows(tracks):
    correct, _ = tracks
    options = {"silence": True, "audio_stream": 1, "audio_channel": 1}
    assert_output(correct, silence=True, audio_stream=0)
    assert_output(correct, **options, audio_interval=(0, "1/4"))
    assert_output(correct, **options, audio_interval=("2001/8000", "1/2"))
    assert_output(correct, **options, sample_tolerance=0.25)
    result = verify_output(
        correct, **options, audio_interval=("1/4", "2001/8000"), sample_tolerance=0.249
    )
    (issue,) = result.errors
    assert issue["code"] == "silence" and "a:1" in issue["location"]
    assert issue["time"] == "3/8" and issue["actual"] == 0.25


def test_audio_only_missing_tail_or_uncovered_window(tmp_path):
    full = render(tmp_path / "full.nut", "-f", "lavfi", "-i", "sine=r=8000:d=0.5")
    short = render(tmp_path / "short.nut", "-f", "lavfi", "-i", "sine=r=8000:d=0.25")
    for output, reference in ((full, short), (short, full)):
        options = {"samples": True, "reference": reference}
        assert_output(output, **options, audio_interval=(0, "1/4"))
        (issue,) = verify_output(output, **options).errors
        assert issue["code"] == "sample_count" and issue["time"] == "1/4"
        assert 2000 in (issue["actual"], issue["expected"])
    assert not verify_output(short, samples=True, reference=short, audio_interval=(0, "1/2")).ok
    assert not verify_output(short, silence=True, audio_interval=("1/4", "1/2")).ok
    assert not verify_output(short, samples=True, reference=short, audio_channel=1).ok


def test_first_sample_mismatch_precedes_short_reference_tail(tmp_path):
    output = render(tmp_path / "full.nut", "-f", "lavfi", "-i", "sine=f=440:r=8000:d=0.5")
    reference = render(tmp_path / "short.nut", "-f", "lavfi", "-i", "sine=f=220:r=8000:d=0.125")
    (issue,) = verify_output(output, reference=reference, samples=True).errors
    assert issue["code"] == "samples" and issue["time"] == "1/8000"


def test_audio_drift_uses_first_pts_and_overlapping_frames(tmp_path):
    # An eight-sample gap starts at sample 2000, after a constant 1/8 s delay.
    source = r"aevalsrc=0:s=8000:d=0.5:n=1000,asetpts=PTS+gte(N\,2000)*8"
    path = render(tmp_path / "gap.nut", "-itsoffset", "0.125", "-f", "lavfi", "-i", source)
    assert_output(path, max_audio_drift="1/1000", silence=True)
    assert_output(path, max_audio_drift=0, audio_interval=(0, "1/4"))
    result = verify_output(path, max_audio_drift="7/8000")
    (issue,) = result.errors
    assert issue["code"] == "audio_drift" and issue["time"] == "47/125"
    assert (issue["actual"], issue["expected"]) == ("1/1000", "7/8000")
    assert not verify_output(path, max_audio_drift=0, audio_interval=("3/8", "1/2")).ok
