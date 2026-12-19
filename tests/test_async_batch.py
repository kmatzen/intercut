"""Independent, bounded rendering without an asyncio pytest plugin."""

import asyncio
import subprocess
from pathlib import Path

import pytest

import intercut as ff


@pytest.mark.parametrize("limit", [0, -1, 1.5, True])
def test_batch_limit(limit):
    with pytest.raises(ValueError, match="positive integer"):
        asyncio.run(ff.run_batch([], max_concurrency=limit))


def test_batch_lazy_input_and_ordered_results():
    async def scenario():
        assert await ff.run_batch([], max_concurrency=2) == []
        started, finished = [], []
        release = asyncio.Event()

        class Job:
            def __init__(self, index):
                self.index = index

            async def run_async(self, **options):
                started.append(self.index)
                if self.index == 0:
                    await release.wait()
                elif self.index == 2:
                    release.set()
                finished.append(self.index)
                return self.index

        def source():
            for i in range(4):
                assert i - len(finished) < 2
                yield Job(i)

        results = await ff.run_batch(source(), max_concurrency=2)
        assert started == results == [0, 1, 2, 3]
        assert finished[:2] == [1, 2]

    asyncio.run(asyncio.wait_for(scenario(), timeout=5))


@pytest.mark.parametrize("caller_cancel", [True, False])
def test_batch_cleans_up_running_jobs_and_skips_queued_jobs(caller_cancel):
    async def scenario():
        started, cleaned = [], []
        ready = asyncio.Event()

        class Job:
            async def run_async(self, **options):
                index = len(started)
                started.append(index)
                try:
                    if index == 1:
                        ready.set()
                        if not caller_cancel:
                            raise RuntimeError("bad job")
                    await asyncio.Future()
                finally:
                    await asyncio.sleep(0)
                    cleaned.append(index)

        batch = asyncio.create_task(ff.run_batch([Job(), Job(), Job()], max_concurrency=2))
        await ready.wait()
        if caller_cancel:
            batch.cancel()
            with pytest.raises(asyncio.CancelledError):
                await batch
        else:
            with pytest.raises(ff.BatchError) as raised:
                await batch
            assert raised.value.index == 1
            assert isinstance(raised.value.__cause__, RuntimeError)
        assert started == [0, 1]
        assert sorted(cleaned) == [0, 1]

    asyncio.run(asyncio.wait_for(scenario(), timeout=5))


def test_batch_generator_failure(tmp_path):
    def jobs():
        yield ff.transcode(tmp_path / "source.mkv", tmp_path / "unused.mp4")
        raise ValueError("Unable to build next pipeline")

    with pytest.raises(ff.BatchError) as raised:
        asyncio.run(ff.run_batch(jobs(), max_concurrency=2))
    assert raised.value.index == 1
    assert isinstance(raised.value.__cause__, ValueError)


def test_batch_real_two_pass_renders(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:rate=24:duration=1",
            "-c:v",
            "ffv1",
            "source.mkv",
        ],
        check=True,
    )
    jobs = [
        ff.transcode(
            "source.mkv",
            f"{index}.mp4",
            video_bitrate=bitrate,
            crf=None,
            two_pass=True,
            audio_codec=None,
            preset="ultrafast",
        )
        for index, bitrate in enumerate(["160k", "280k"])
    ]
    finished = []

    async def progress(index, event):
        await asyncio.sleep(0)
        if event.done:
            finished.append(index)

    receipts = asyncio.run(
        ff.run_batch(jobs, max_concurrency=2, overwrite=True, on_progress=progress)
    )
    assert sorted(finished) == [0, 0, 1, 1]
    for index, receipt in enumerate(receipts):
        assert receipt.exit_codes == [0, 0]
        assert [Path(name).name for name in receipt.files] == [f"{index}.mp4"]
        assert ff.probe_media(receipt.files[0])["streams"][0]["codec_name"] == "h264"
    assert not list(tmp_path.glob("*2pass*"))


def test_batch_reports_real_encoder_failure(tmp_path):
    job = ff.transcode(tmp_path / "missing.mkv", tmp_path / "out.mp4")
    with pytest.raises(ff.BatchError) as raised:
        asyncio.run(ff.run_batch([job], max_concurrency=1, check=False))
    assert raised.value.index == 0
    assert isinstance(raised.value.__cause__, ff.RunError)
    assert not raised.value.__cause__.receipt.ok
