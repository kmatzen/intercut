"""The terminal controller runs on the UI loop with no terminal or key events."""

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

import intercut as ff
from ffmpeg_sdk._tui_render import RenderController, targets


def _source(*outputs):
    return ff.from_cli(
        ["ffmpeg", "-f", "lavfi", "-i", "testsrc2=size=96x64:rate=4:duration=4", *outputs]
    )


async def _wait_until(condition):
    async def poll():
        while not condition():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(poll(), timeout=20)


def test_real_multi_output_then_catalog_sheet(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = Path(__file__).resolve().parents[1] / "ffmpeg_sdk/catalog/contact-sheet.ff"
    sheet = ff.from_dsl(path.read_text())
    job = _source("-c:v", "ffv1", "input.mkv", "-c:v", "ffv1", "also here.mkv")
    render = RenderController()
    assert render.state == "idle" and not render.busy
    assert targets(job) == ["input.mkv", "also here.mkv"]

    async def scenario():
        render.start(job)
        assert render.busy and render.state == "running"
        with pytest.raises(ValueError, match="already"):
            render.start(sheet)
        await _wait_until(lambda: not render.busy)
        assert render.state == "succeeded", render.message
        assert render.progress.done and render.progress.frame == 16
        assert render.files == ["input.mkv", "also here.mkv"]

        render.start(sheet)
        assert render.progress is None
        await _wait_until(lambda: not render.busy)
        assert render.state == "succeeded", render.message
        assert render.files == ["contact-sheet.png"]
        assert render.progress.done and render.progress.frame == 1
        await render.close()

    asyncio.run(scenario())
    assert ff.probe_info("also here.mkv").video_tracks == 1
    assert ff.probe_info("contact-sheet.png").width == 4 * 160


@pytest.mark.parametrize(
    "name",
    [
        "-", "-y", "http://host/out.mp4", "pipe:1", "file:escaped.mp4", "fd:3",
        "frame-%03d.png", "list.m3u8", "a\nb.mp4", "not-here/out.mp4",
    ],
)
def test_unsafe_destinations(tmp_path, monkeypatch, name):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError):
        targets(ff.remux("in.mkv", name))


def test_unsafe_plans(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for job in [
        ff.remux("pipe:0", "copy.mkv"),
        ff.remux("https://host/in.mkv", "copy.mkv"),
        ff.from_cli("ffmpeg -y -i in.mkv copy.mkv"),
        ff.transcode("in.mkv", "out.mp4", two_pass=True),
        _source("-f", "hls", "disguised.mp4"),
        _source("one.mp4", "./one.mp4"),
    ]:
        with pytest.raises(ValueError):
            targets(job)
    for properties in [
        {"raw": ["-y"]},
        {"options": {"y": "1"}},
        {"options": {"stdin": "1"}},
        {"options": {"progress": "not-confirmed.txt"}},
        {"options": {"f": "segment"}},
        {"written": [{"token": "-passlogfile:v", "value": "log"}]},
    ]:
        ir = _source("result.mp4").to_ir()
        ir["outputs"][0].update(properties)
        with pytest.raises(ValueError):
            targets(ff.from_ir(ir))


def test_recheck_after_confirmation_and_refuse_dangling_symlinks(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    job = _source("out.mkv")
    render = RenderController()
    assert targets(job) == ["out.mkv"]
    Path("out.mkv").write_bytes(b"keep me")
    with pytest.raises(ValueError, match="exists"):
        render.start(job)
    assert not render.busy and Path("out.mkv").read_bytes() == b"keep me"
    Path("link.mkv").symlink_to("missing.mkv")
    with pytest.raises(ValueError, match="exists"):
        targets(_source("link.mkv"))
    Path("link").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        targets(_source("link/result.mkv"))


def test_validation_error_and_immediate_close(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    render = RenderController()

    async def scenario():
        render.start(ff.remux("missing.mkv", "copy.mkv"))
        await _wait_until(lambda: not render.busy)
        assert render.state == "failed" and "missing.mkv" in render.message
        assert not render.files
        render.start(_source("race.mkv"))
        Path("race.mkv").write_bytes(b"keep me")
        await _wait_until(lambda: not render.busy)
        assert render.state == "failed" and "exists" in render.message
        assert not render.files and Path("race.mkv").read_bytes() == b"keep me"
        render.start(_source("unused.mkv"))
        await render.close()
        assert render.state == "cancelled" and not render.busy
        await render.close()

    asyncio.run(scenario())
    assert not Path("unused.mkv").exists()


@pytest.mark.parametrize("action", ["cancel", "close", "error"])
def test_worker_cleanup_and_partial_file_feedback(tmp_path, monkeypatch, action):
    monkeypatch.chdir(tmp_path)
    render = RenderController()
    spawn = asyncio.create_subprocess_exec
    children = []

    async def worker(*args, **kwargs):
        assert "-n" in args and "-y" not in args
        assert kwargs["stdin"] == subprocess.DEVNULL
        script = """
import sys, time
from pathlib import Path
Path("out.mkv").write_bytes(b"partial")
print("frame=7\\nprogress=continue", flush=True)
if sys.argv[1] == "error":
    print("Unknown encoder 'broken'", file=sys.stderr)
    sys.exit(1)
time.sleep(30)
"""
        child = await spawn(sys.executable, "-c", script, action, **kwargs)
        children.append(child)
        return child

    async def scenario():
        monkeypatch.setattr(asyncio, "create_subprocess_exec", worker)
        render.start(_source("out.mkv"))
        await _wait_until(lambda: render.progress is not None or not render.busy)
        assert render.progress and render.progress.frame == 7, render.message
        if action == "cancel":
            render.cancel()
            render.cancel()
            assert render.busy and render.state == "cancelling"
            await _wait_until(lambda: not render.busy)
        elif action == "error":
            await _wait_until(lambda: not render.busy)
            assert "broken" in render.message
        await render.close()
        assert not render.busy
        assert children[0].returncode is not None
        assert render.state == ("failed" if action == "error" else "cancelled")
        assert render.files == ["out.mkv"]
        assert "partial" in render.message

    asyncio.run(scenario())
