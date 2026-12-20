"""Compare terminal composites against decoded, independently rendered examples."""

import asyncio
import subprocess
from fractions import Fraction
from pathlib import Path

import intercut as ff
from ffmpeg_sdk._tui_frames import composite, index_frames
from ffmpeg_sdk._tui_preview import _RAMP

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
# A 16:9 picture fits exactly in this grid of double-height cells.
WIDTH, HEIGHT = 64, 18


def _generate(path, source, codec):
    subprocess.run(
        ["ffmpeg", "-v", "error", "-n", "-f", "lavfi", "-i", source, "-c", codec, str(path)],
        check=True,
    )
    return str(path)


def _compare(tmp_path, program, params, indices):
    path = EXAMPLES / program
    dest = tmp_path / "production.mp4"
    pipe = ff.from_file(path, params={**params, "out": str(dest)})
    track = pipe.to_timeline().tracks[0]
    original = pipe.to_ir()
    times = asyncio.run(index_frames(pipe, track))
    assert not dest.exists()
    dest.write_bytes(b"keep")
    frames = {}
    for n in indices:
        assert times[n] == Fraction(n, 24)
        frames[n] = asyncio.run(composite(pipe, track, n, WIDTH, HEIGHT))
    assert dest.read_bytes() == b"keep" and pipe.to_ir() == original

    ref = tmp_path / "reference.mp4"
    job = ff.from_file(path, params={**params, "out": str(ref)})
    job.run(overwrite=False, raise_on_error=True)
    data = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(ref),
            "-map",
            "0:v:0",
            "-vf",
            f"scale={WIDTH}:{HEIGHT}:flags=area,format=gray",
            "-fps_mode",
            "passthrough",
            "-f",
            "rawvideo",
            "pipe:1",
        ]
    )
    cells = WIDTH * HEIGHT
    assert len(data) == cells * len(times)
    for n, rows in frames.items():
        expected = data[n * cells : (n + 1) * cells]
        assert len(rows) == HEIGHT and all(len(row) == WIDTH for row in rows)
        # Allow one quantization level for the H.264 round trip.
        for char, value in zip("".join(rows), expected):
            assert abs(_RAMP.index(char) - value * len(_RAMP) // 256) <= 1
    return frames


def test_montage_dissolve_and_wipe(tmp_path):
    params = {
        "first": _generate(tmp_path / "a.nut", "color=black:s=128x72:r=24:d=3", "ffv1"),
        "second": _generate(tmp_path / "b.nut", "color=white:s=128x72:r=30:d=3", "ffv1"),
        "third": _generate(tmp_path / "c.nut", "color=black:s=128x72:r=20:d=3", "ffv1"),
        "music": _generate(tmp_path / "music.wav", "anullsrc=r=48000:cl=mono:d=5", "pcm_s16le"),
    }
    frames = _compare(tmp_path, "montage.ff", params, (42, 78))
    # Mid-dissolve is gray. Mid-wipe contains both black and white.
    assert 4 <= _RAMP.index(frames[42][9][32]) <= 5
    assert {frames[78][9][8], frames[78][9][56]} == {" ", "@"}


def test_animated_position_and_opacity(tmp_path):
    params = {
        "base": _generate(tmp_path / "a.nut", "color=black:s=128x72:r=24:d=3", "ffv1"),
        "inset": _generate(tmp_path / "b.nut", "color=white:s=128x72:r=24:d=3", "ffv1"),
    }
    frames = _compare(tmp_path, "animated.ff", params, (6, 36))
    # The inset fades in on the left and reaches full opacity on the right.
    assert 4 <= _RAMP.index(frames[6][3][12]) <= 5
    assert frames[6][3][52] == frames[36][3][12] == " "
    assert frames[36][3][52] == "@"
