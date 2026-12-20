"""Frame controls follow presented pictures, including delayed and reordered ones."""

import asyncio
import json
import subprocess
from fractions import Fraction as F
from itertools import pairwise
from pathlib import Path

import pytest

import intercut as ff
from ffmpeg_sdk import _tui, _tui_frames

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


async def _key(ui, key):
    await ui.key(key, 86, 22)
    if ui.still:
        return await asyncio.wait_for(ui.still, 15)


def test_vfr_with_b_frames_both_directions(tmp_path):
    src = tmp_path / "vfr.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=96x64:r=24:d=0.5",
            "-vf",
            r"settb=1/120,setpts=PTS+mod(N\,3)*lt(N\,11)",
            "-fps_mode",
            "passthrough",
            "-enc_time_base",
            "filter",
            "-c:v",
            "libx264",
            "-x264-params",
            "bframes=3:b-adapt=0:keyint=12:scenecut=0",
            src,
        ],
        check=True,
        timeout=15,
    )
    decoded = json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=time_base:frame=pts,pict_type",
                "-of",
                "json",
                src,
            ],
            timeout=10,
        )
    )
    tb = F(decoded["streams"][0]["time_base"])
    frames = decoded["frames"]
    assert any(f["pict_type"] == "B" for f in frames)
    expected = tuple(f["pts"] * tb for f in frames)
    assert len({b - a for a, b in pairwise(expected)}) > 1

    out = tmp_path / "never-written.nut"
    g = ff.Graph()
    g.output(out, video=g.input(src).video.filter("hflip"), video_codec="ffv1")
    path = tmp_path / "plan.json"
    path.write_text(g.to_pipeline().to_json())
    ui = _tui.Studio(ir=path, step="1/1001")

    async def scenario():
        await _key(ui, ",")
        assert ui.at == expected[0] and ui.times == expected
        for stamp in expected[1:]:
            await _key(ui, ".")
            assert ui.at == stamp
        await _key(ui, ".")
        assert ui.at == expected[-1]
        for stamp in reversed(expected[:-1]):
            await _key(ui, ",")
            assert ui.at == stamp

        ui.at = (expected[1] + expected[2]) / 2
        title, rows = await _key(ui, "P")
        assert f"#1  {expected[1]}s" in title and len(rows) == 21
        title, _ = await _key(ui, ".")
        assert ui.at == expected[2] and "#2 " in title
        await _key(ui, "ESC")
        assert any("#2 " in row for row, _ in ui.lines(86, 22))
        await _key(ui, "LEFT")
        assert ui.at == expected[2] - F(1, 1001)
        await _key(ui, ",")
        assert ui.at == expected[1]
        await _key(ui, "l")
        assert ui.times == ()
        await ui.close()

    asyncio.run(scenario())
    assert not out.exists()


def test_pending_keys_cancellation_and_replanning(monkeypatch):
    ui = _tui.Studio(EXAMPLES / "montage.ff")
    times = (F(-1, 8), F(0), F(1, 7), F(1, 3))
    calls = []

    async def index(_pipe, track):
        calls.append(track.index)
        await asyncio.sleep(0)
        return times

    async def one(_pipe, _track, i, width, height):
        return [str(i) * width] * height

    monkeypatch.setattr(_tui, "index_frames", index)
    monkeypatch.setattr(_tui, "composite", one)

    async def scenario():
        for key in "P..,":
            await ui.key(key, 80, 12)
        title, rows = await ui.still
        assert calls == [0] and ui.at == times[2] and "#2 " in title
        assert rows == ["2" * 80] * 11
        await _key(ui, "ESC")
        await _key(ui, "3")
        ui.edit("changed.mkv")
        assert ui.times == ()
        await _key(ui, "1")
        await _key(ui, ",")
        assert calls == [0, 0] and ui.at == 0
        await _key(ui, ",")
        assert ui.at == times[0]
        await _key(ui, "DOWN")
        assert ui.times == ()
        await _key(ui, "UP")

        started = asyncio.Event()

        async def blocked(*args):
            started.set()
            await asyncio.Future()

        monkeypatch.setattr(_tui, "index_frames", blocked)
        await ui.key(".", 80, 12)
        old = ui.still
        await asyncio.wait_for(started.wait(), 2)
        await _key(ui, "ESC")
        assert old.cancelled() and not ui.steps and not ui.times
        assert ui.at == times[0]

        monkeypatch.setattr(_tui, "index_frames", index)
        monkeypatch.setattr(_tui, "composite", blocked)
        started.clear()
        await ui.key("P", 80, 12)
        old = ui.still
        await asyncio.wait_for(started.wait(), 2)
        monkeypatch.setattr(_tui, "composite", one)
        title, rows = await _key(ui, ".")
        assert old.cancelled() and "#1 " in title and rows[0].startswith("1")
        await ui.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"0 N/A 1/24",
        b"0 -9223372036854775808 1/24",
        b"1 0 1/24",
        b"0 1 0/1",
        b"0 1 1/24\n1 1 1/24",
        b"0 1 1/24\n1 0 1/24",
    ],
)
def test_no_synthetic_clock_for_ambiguous_timestamps(monkeypatch, raw):
    async def data(*args, **kwargs):
        return raw

    monkeypatch.setattr(_tui_frames, "_decode", data)
    monkeypatch.setattr(_tui_frames, "video_args", lambda *args: [])
    with pytest.raises(ValueError, match="time|frame"):
        asyncio.run(_tui_frames.index_frames(None, None))


def test_oversized_index_fails_instead_of_showing_false_end(monkeypatch):
    async def data(*args, **kwargs):
        return b"0 0 1/24\n1 1 1/24"

    monkeypatch.setattr(_tui_frames, "_MAX_FRAMES", 1)
    monkeypatch.setattr(_tui_frames, "_decode", data)
    monkeypatch.setattr(_tui_frames, "video_args", lambda *args: [])
    with pytest.raises(ValueError, match="Trim"):
        asyncio.run(_tui_frames.index_frames(None, None))
