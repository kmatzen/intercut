"""Async decode, backpressure and single-owner shutdown."""

import asyncio
import gc
import threading
import weakref

import pytest

import intercut as ff
from ffmpeg_sdk import async_video


@pytest.fixture
def clip(tmp_path):
    path = tmp_path / "input.mkv"
    with ff.VideoWriter(path, width=32, height=24, fps=25) as writer:
        for i in range(12):
            writer.write(bytes([i, 10, 255 - i]) * (32 * 24))
    return path


def test_order_timing_and_retention(clip):
    def signature(frame):
        return frame.index, frame.pts, frame.time_base, frame.timestamp, frame.to_bytes()

    with ff.VideoReader(clip, color=ff.color.SRGB) as sync:
        expected = [signature(frame) for frame in sync]

    async def run():
        async with ff.AsyncVideoReader(clip, prefetch=1, color=ff.color.SRGB) as reader:
            assert (reader.width, reader.height, reader.fps) == (32, 24, 25)
            assert reader.device == "cpu"
            first = await reader.read()
            assert first.color == ff.color.SRGB
            frames = [first]
            async for frame in reader:
                frames.append(frame)
            assert reader.position == len(expected)
            assert await reader.read() is None
            assert await anext(reader, None) is None
        await reader.aclose()
        return frames

    assert [signature(frame) for frame in asyncio.run(run())] == expected


def test_slow_consumer_bounds_decodes_and_releases_prefetch_on_break(clip, monkeypatch):
    calls, refs = [], []
    full, refilled = threading.Event(), threading.Event()

    class TrackedReader(ff.VideoReader):
        def __init__(self, *args, **kwargs):
            calls.append(threading.current_thread())
            super().__init__(*args, **kwargs)

        def read(self):
            calls.append(threading.current_thread())
            frame = super().read()
            refs.append(weakref.ref(frame))
            if len(refs) == 2:
                full.set()
            if len(refs) == 3:
                refilled.set()
            return frame

        def close(self):
            calls.append(threading.current_thread())
            super().close()

    monkeypatch.setattr(async_video, "VideoReader", TrackedReader)

    async def run():
        async with ff.AsyncVideoReader(clip, prefetch=2) as reader:
            assert await asyncio.to_thread(full.wait, 5)
            await asyncio.sleep(0.05)
            assert len(refs) == 2
            async for retained in reader:
                assert await asyncio.to_thread(refilled.wait, 5)
                await asyncio.sleep(0.05)
                assert len(refs) == 3
                break
        gc.collect()
        assert refs[0]() is retained and retained.to_bytes()[:3] == bytes([0, 10, 255])
        assert all(ref() is None for ref in refs[1:])
        assert calls == [calls[0]] * 5  # open, three reads, close
        assert calls[0] is not threading.current_thread()
        assert not calls[0].is_alive()
        with pytest.raises(ValueError):
            await reader.read()
        with pytest.raises(ValueError):
            async with reader:
                pass

    asyncio.run(run())


@pytest.mark.parametrize("stage", ["open", "read", "transform", "close"])
def test_cancel_waits_for_owner_cleanup(clip, monkeypatch, stage):
    entered, release = threading.Event(), threading.Event()
    closed, retained = [], []

    def pause(at):
        if stage == at:
            entered.set()
            assert release.wait(5)

    class PausedReader(ff.VideoReader):
        def __enter__(self):
            pause("open")
            return super().__enter__()

        def read(self):
            pause("read")
            return super().read()

        def close(self):
            pause("close")
            super().close()
            closed.append(threading.current_thread())

    monkeypatch.setattr(async_video, "VideoReader", PausedReader)

    async def run():
        reader = ff.AsyncVideoReader(clip, prefetch=1)
        waiting = asyncio.Event()

        async def consume():
            async with reader:
                waiting.set()
                frame = await anext(reader)
                if stage == "transform":
                    retained.append(frame)
                    entered.set()
                    await asyncio.Event().wait()

        task = asyncio.create_task(consume())
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            if stage == "read":
                await asyncio.wait_for(waiting.wait(), 5)
                with pytest.raises(RuntimeError, match="Concurrent"):
                    await reader.read()
            task.cancel()
            await asyncio.sleep(0)
            if stage != "transform":
                assert not task.done()
                assert not closed
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)
        assert len(closed) == 1 and not closed[0].is_alive()
        if stage == "transform":
            assert retained[0].to_bytes()[:3] == bytes([0, 10, 255])

    asyncio.run(run())


def test_explicit_close_during_read(clip, monkeypatch):
    started, release = threading.Event(), threading.Event()

    class PausedReader(ff.VideoReader):
        def read(self):
            started.set()
            assert release.wait(5)
            return super().read()

    monkeypatch.setattr(async_video, "VideoReader", PausedReader)

    async def run():
        async with ff.AsyncVideoReader(clip) as reader:
            task = asyncio.create_task(reader.read())
            try:
                assert await asyncio.to_thread(started.wait, 5)
                closing = asyncio.create_task(reader.aclose())
                await asyncio.sleep(0)
            finally:
                release.set()
            await asyncio.wait_for(closing, 5)
            with pytest.raises(ValueError, match="closed"):
                await asyncio.wait_for(task, 5)

    asyncio.run(run())


def test_open_and_decode_errors(clip, monkeypatch):
    closed = []

    class FailingReader(ff.VideoReader):
        def read(self):
            if self.position == 2:
                raise OSError("decode failed")
            return super().read()

        def close(self):
            super().close()
            closed.append(threading.current_thread())

    monkeypatch.setattr(async_video, "VideoReader", FailingReader)

    async def run():
        with pytest.raises(OSError):
            async with ff.AsyncVideoReader(clip.with_name("missing.mkv")):
                pytest.fail("entered after open failed")
        async with ff.AsyncVideoReader(clip, prefetch=4) as reader:
            first = await anext(reader)
            assert (await anext(reader)).index == 1
            with pytest.raises(OSError, match="decode failed"):
                await anext(reader)
            assert len(closed) == 1 and not closed[0].is_alive()
        assert first.to_bytes()[:3] == bytes([0, 10, 255])

    asyncio.run(run())


def test_reader_options():
    for invalid in (0, -1, 2.5, True):
        with pytest.raises(ValueError, match="prefetch"):
            ff.AsyncVideoReader("input.mkv", prefetch=invalid)
    with pytest.raises(TypeError, match="device name"):
        ff.AsyncVideoReader("input.mkv", device=object())
