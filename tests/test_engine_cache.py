"""First use of the runtime cache from independent CLI processes."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from ffmpeg_sdk import _engine as engine


def test_parallel_cold_compile(tmp_path):
    job = tmp_path / "flip.ff"
    job.write_text(
        'src = open("clip.mp4")\n'
        "picture = src.v |> hflip()\n"
        'picture -> "out.nut" { codec("ffv1", media: "video") }\n'
    )
    cache = tmp_path / "fresh cache"
    # Exercise the real CLI and compiler with an empty cache, even if CI has
    # already generated an index in the repository. Count writers, not timing.
    script = """
import sys
from pathlib import Path
from ffmpeg_sdk import _engine as engine
from ffmpeg_sdk.cli import main

cache = Path(sys.argv[1])
engine._state_root = lambda: cache
run = engine.subprocess.run
def tracked(cmd, *args, **kwargs):
    for arg in cmd:
        if Path(arg).name in ("av_probe.c", "make_surface.py"):
            with (cache / "writers").open("a") as f:
                print(Path(arg).name, file=f)
    return run(cmd, *args, **kwargs)
engine.subprocess.run = tracked
raise SystemExit(main(["compile", sys.argv[2]]))
"""

    def compile_job(_):
        result = subprocess.run(
            [sys.executable, "-c", script, str(cache), str(job)],
            cwd=engine.ROOT,
            check=False,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout

    with ThreadPoolExecutor(max_workers=5) as pool:
        outputs = list(pool.map(compile_job, range(5)))
    assert "hflip" in outputs[0]
    assert len(set(outputs)) == 1
    assert (cache / "writers").read_text().splitlines() == ["av_probe.c", "make_surface.py"]
    assert "hflip" in json.loads((cache / "surface-index/_names.json").read_text())["filter"]
    assert json.loads((cache / "surface-index/_io.json").read_text())


def test_incomplete_cache_and_failed_build(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "_state_root", lambda: tmp_path)
    probe = engine.probe_path()
    probe.touch()
    probe.with_suffix(".tsv").touch()
    index = engine.surface_index_path()
    index.mkdir()
    (index / "_names.json").write_text("{}")
    (index / "_io.json").touch()

    def fail(stage):
        (stage / "av_probe").write_bytes(b"partial binary")
        raise RuntimeError("probe failed")

    with monkeypatch.context() as patch:
        patch.setattr(engine, "_compile_probe", fail)
        with pytest.raises(RuntimeError, match="probe failed"):
            engine.ensure_surface()
    assert probe.read_bytes() == b""

    assert engine.ensure_surface() == index
    assert probe.with_suffix(".tsv").read_bytes().startswith(b"# av_probe")
    assert (index / "_io.json").is_file()
    assert "hflip" in json.loads((index / "_names.json").read_text())["filter"]

    def no_build(*args):
        pytest.fail("warm cache should not need a compiler or lock")

    monkeypatch.setattr(engine, "_build_lock", no_build)
    assert engine.ensure_probe() == probe
    assert engine.ensure_surface() == index


def test_failed_worker_build_keeps_previous_binary(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "_state_root", lambda: tmp_path)
    target = engine.ffir_bin_path()
    target.write_bytes(b"last working binary")
    os.utime(target, (1, 1))

    def fail(output):
        output.write_bytes(b"incomplete")
        raise RuntimeError("link failed")

    monkeypatch.setattr(engine, "_compile_ffir", fail)
    with pytest.raises(RuntimeError, match="link failed"):
        engine.ensure_ffir()
    assert target.read_bytes() == b"last working binary"
