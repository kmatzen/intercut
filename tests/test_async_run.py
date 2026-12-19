"""Async execution owns workers, pipes and pass logs through cancellation."""

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

import intercut as ff


@pytest.fixture
def clip(tmp_path):
    path = tmp_path / "source clip.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=96x64:rate=24:duration=2",
            "-c:v",
            "ffv1",
            str(path),
        ],
        check=True,
    )
    return path


def test_async_render_example(tmp_path):
    subprocess.run(
        [sys.executable, "-m", "examples.async_render", "--output", tmp_path / "demo"],
        check=True,
        timeout=60,
    )
    info = ff.probe_info(tmp_path / "demo" / "animated.mp4")
    assert info.width == 640 and info.height == 360
    # Muxers can omit the last frame duration. Inspect actual timestamps.
    with ff.VideoReader(info.path) as reader:
        times = [f.timestamp for f in reader]
    assert len(times) == 72 and times[0] == 0 and times[24] == 1


def test_two_pass_and_awaited_progress(clip, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    job = ff.transcode(
        clip.name, "result.mp4", audio_codec=None, two_pass=True, crf=None, video_bitrate="150k"
    )
    events = []

    async def on_progress(event):
        await asyncio.sleep(0)
        events.append(event)

    receipt = asyncio.run(job.run_async(probe_inputs=True, on_progress=on_progress))
    assert receipt.ok and receipt.exit_codes == [0, 0]
    assert receipt.progress == events
    assert [e.frame for e in events if e.done] == [48, 48]
    assert not receipt.workdir and not list(tmp_path.glob("ffmpeg2pass*"))
    assert receipt.files == [str(tmp_path / "result.mp4")]
    assert ff.probe_info(receipt.files[0]).video_tracks == 1


@pytest.mark.parametrize("backend", ["cli", "libav"])
def test_backend_and_workdir(clip, tmp_path, backend):
    dest = tmp_path / "new dir"
    job = ff.remux(clip, "copy.mkv")
    receipt = asyncio.run(job.run_async(backend=backend, workdir=dest, overwrite=False))
    assert receipt.ok and receipt.files == [str(dest / "copy.mkv")]
    assert receipt.workdir == str(dest)
    before = (dest / "copy.mkv").read_bytes()
    with pytest.raises(FileExistsError):
        asyncio.run(
            job.run_async(backend=backend, workdir=dest, overwrite=False, raise_on_error=True)
        )
    assert (dest / "copy.mkv").read_bytes() == before


def test_validation_and_failure_receipts(clip, tmp_path):
    missing = tmp_path / "missing.mkv"
    job = ff.remux(missing, tmp_path / "result.mkv")
    with pytest.raises(ff.ValidationError) as exc:
        asyncio.run(job.run_async(probe_inputs=True))
    assert str(missing) in exc.value.report.input_errors[0]
    job = ff.transcode(clip, tmp_path / "cut.mp4")
    with pytest.raises(ff.ValidationError) as exc:
        asyncio.run(job.run_async(probe_inputs=True))
    assert (
        exc.value.report.input_errors
        == job.check(probe_inputs=True, raise_on_error=False).input_errors
    )
    job = ff.transcode(missing, tmp_path / "failed.mp4", two_pass=True, video_bitrate="100k")
    receipt = asyncio.run(job.run_async(check=False))
    assert not receipt.ok and len(receipt.argvs) == 1 and receipt.report
    assert receipt.workdir == ""
    with pytest.raises(ff.RunError) as exc:
        asyncio.run(job.run_async(raise_on_error=True))
    assert exc.value.receipt.exit_codes == receipt.exit_codes


@pytest.mark.skipif(os.name != "posix", reason="Uses a local executable and POSIX signals")
@pytest.mark.parametrize("mode", ["callback", "cancel", "timeout", "probe", "wrapper", "sync"])
def test_cancel_reaps_blocked_child(tmp_path, monkeypatch, mode):
    # The child reports its PID and working directory, fills stderr beyond the
    # pipe buffer, then blocks. One case forces escalation to a hard stop.
    marker = tmp_path / "started"
    helper = tmp_path / ("ffprobe" if mode == "probe" else "ffmpeg")
    helper.write_text(
        f"""#!{sys.executable}
import os, signal, subprocess, sys, time
from pathlib import Path
if {mode == "timeout"}:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
Path({str(marker)!r}).write_text(str(os.getpid()) + '\\n' + os.getcwd())
if {mode == "wrapper"}:
    # This descendant inherits both pipes and refuses a graceful stop.
    subprocess.Popen([sys.executable, "-c",
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "print('progress=continue', flush=True); time.sleep(30)"])
    time.sleep(30)
sys.stderr.write("x" * 300000)
print("frame=1\\nprogress=continue", flush=True)
time.sleep(30)
"""
    )
    helper.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    src = tmp_path / "source.mkv"
    src.touch()
    job = ff.remux(src, tmp_path / "dest.mkv")

    async def scenario():
        started = asyncio.Event()

        async def callback(event):
            assert event.frame == 1 or mode == "wrapper"
            if mode == "callback":
                raise RuntimeError("observer failed")
            started.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(
            job.run_async(
                check=mode == "probe",
                probe_inputs=mode == "probe",
                ffmpeg=str(helper),
                on_progress=callback,
            )
        )
        if mode == "callback":
            with pytest.raises(RuntimeError, match="observer failed"):
                await task
            return
        if mode == "probe":
            while not marker.is_file() or not marker.stat().st_size:
                await asyncio.sleep(0.01)
        else:
            await started.wait()
        if mode == "timeout":
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(task, 0.01)
        else:
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    if mode == "sync":

        def fail(event):
            raise RuntimeError("observer failed")

        with pytest.raises(RuntimeError, match="observer failed"):
            job.run(check=False, ffmpeg=str(helper), on_progress=fail)
    else:
        asyncio.run(asyncio.wait_for(scenario(), 15))
    pid, directory = marker.read_text().splitlines()
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid), 0)
    if mode != "probe":
        assert not Path(directory).exists()
    assert src.exists()


def test_cancel_during_spawn(tmp_path, monkeypatch):
    # Force cancellation after the OS has created the child but before
    # create_subprocess_exec returns control of the process to the caller.
    spawn = asyncio.create_subprocess_exec
    created = asyncio.Event()
    release = asyncio.Event()
    children = []

    async def delay(*args, **kwargs):
        child = await spawn(sys.executable, "-c", "import time; time.sleep(30)", **kwargs)
        children.append(child)
        created.set()
        await release.wait()
        return child

    async def scenario():
        monkeypatch.setattr(asyncio, "create_subprocess_exec", delay)
        task = asyncio.create_task(ff.remux("in.mkv", tmp_path / "out.mkv").run_async(check=False))
        await created.wait()
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(asyncio.wait_for(scenario(), 10))
    assert children[0].returncode is not None
