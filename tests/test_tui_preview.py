"""Terminal stills preview active source media without rendering the edit."""

import asyncio
import subprocess
from fractions import Fraction as F

import pytest

import intercut as ff
from ffmpeg_sdk import _tui_preview as still


def _edit(path, out):
    g = ff.Graph()
    src = g.input(str(path))
    video = src.stream("video", 1).trim(start=0.5, end=2).filter("crop", w=32, h=64)
    g.output(str(out), video=video)
    pipe = g.to_pipeline()
    return pipe, pipe.to_timeline().tracks[0]


def test_preview_source_clock_stream_and_aspect(tmp_path):
    path = tmp_path / "-source sample.mkv"
    out = tmp_path / "unused.nut"
    black = "color=black:s=64x64:r=4:d=2"
    second = black + ",setsar=2,drawbox=w=iw:h=ih:color=white:t=fill:enable='gte(t,1)'"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            black,
            "-f",
            "lavfi",
            "-i",
            second,
            "-map",
            "0:v",
            "-map",
            "1:v",
            "-c:v",
            "ffv1",
            str(path),
        ],
        check=True,
    )
    pipe, track = _edit(path, out)

    # The source turns white at 1s, which maps to 0.5s after the trim.
    _, before = asyncio.run(still.preview(pipe, track, F("0.49"), 20, 9))
    assert before == [" " * 20] * 9
    caption, rows = asyncio.run(still.preview(pipe, track, F("0.5"), 20, 9))
    assert all(label in caption for label in (path.name, "unfiltered", "v:1", "1.000s"))
    # A 2:1 display aspect ratio needs 4:1 text cells, ignoring the output crop.
    assert rows == [" " * 20] * 2 + ["@" * 20] * 5 + [" " * 20] * 2
    _, last = asyncio.run(still.preview(pipe, track, F("1.49"), 20, 9))
    assert last == rows
    _, large = asyncio.run(still.preview(pipe, track, F(1), 4000, 4000))
    assert len(large) == 100 and len(large[0]) == 200
    assert not out.exists()


def test_preview_requires_active_local_video(tmp_path):
    g = ff.Graph()
    g.output("out.mka", audio=g.input("in.mka").audio)
    pipe = g.to_pipeline()
    with pytest.raises(ValueError, match="video track"):
        asyncio.run(still.preview(pipe, pipe.to_timeline().tracks[0], F(0), 20, 9))
    pipe, track = _edit("https://example.invalid/video.mkv", tmp_path / "out.mkv")
    with pytest.raises(ValueError, match="local file"):
        asyncio.run(still.preview(pipe, track, F(0), 20, 9))
    with pytest.raises(ValueError, match="No active video"):
        asyncio.run(still.preview(pipe, track, F("1.5"), 20, 9))
    invalid = tmp_path / "invalid.mkv"
    invalid.write_bytes(b"invalid")
    pipe, track = _edit(invalid, tmp_path / "out.mkv")
    with pytest.raises(ValueError, match="decode"):
        asyncio.run(still.preview(pipe, track, F(0), 20, 9))


@pytest.mark.parametrize("cancel", [False, True])
def test_preview_reaps_child(monkeypatch, cancel):
    pipe, track = _edit(__file__, "unused.nut")
    events = []

    class Pipe:
        async def read(self):
            events.append("drain")

    class Child:
        returncode = None
        stdout = Pipe()

        async def communicate(self):
            await asyncio.Future()

        def kill(self):
            events.append("kill")

        async def wait(self):
            events.append("wait")

    async def spawn(*args, **kwargs):
        return Child()

    async def run():
        task = asyncio.create_task(still.preview(pipe, track, F(0), 20, 9))
        if cancel:
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises(ValueError, match="timed out"):
                await task

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    if not cancel:
        monkeypatch.setattr(still, "_TIMEOUT", 0)
    asyncio.run(run())
    assert events == ["kill", "drain", "wait"]
