"""Smoke test the installed wheel without extras or the source tree."""

import asyncio
import importlib.util
import json
import subprocess
import sys
import tempfile
from fractions import Fraction
from importlib.metadata import distribution
from pathlib import Path

import ffmpeg_sdk
import intercut
from ffmpeg_sdk import AsyncVideoReader, VideoReader, VideoWriter, device_types

assert intercut.__version__ == ffmpeg_sdk.__version__
package = distribution("intercut")
assert package.metadata["License-Expression"] == "Apache-2.0"
assert package.metadata["License-File"] == "LICENSE"
assert package.read_text("licenses/LICENSE") == (Path(__file__).parents[1] / "LICENSE").read_text()
files = {p.as_posix() for p in package.files}
assert {"tools/av_probe.c", "tools/make_surface.py", "tools/ir_roundtrip.py"} <= files
assert not any(p.startswith(("runtime/fixtures/", "tools/check", "tools/write_")) for p in files)
assert files.isdisjoint(
    {
        "tools/byte_identity.py",
        "tools/capture_runtime.py",
        "tools/fmt_schema.py",
        "tools/make_ledger.py",
    }
)
assert intercut.__all__ == ffmpeg_sdk.__all__
for name in ffmpeg_sdk.__all__:
    assert getattr(intercut, name) is getattr(ffmpeg_sdk, name), name
assert importlib.util.find_spec("numpy") is None
assert isinstance(device_types(), tuple)
assert "cupy" not in sys.modules
assert "ffmpeg_sdk._cuda" not in sys.modules


# Exercise package data from the wheel, outside the source checkout.
def cli(*args):
    return subprocess.check_output([sys.executable, "-m", "intercut", *args], text=True)


assert cli("reference") in (Path(intercut.__file__).parent / "SKILL.md").read_text()
catalog = json.loads(cli("catalog", "--json"))
assert {entry["kind"] for entry in catalog["entries"]} == {"program", "template", "macro"}
assert "sync:" in cli("catalog", "primary")

with tempfile.TemporaryDirectory() as tmp:
    source = Path(tmp) / "rgb.mkv"
    target = Path(tmp) / "copy.mkv"
    # Exercise padded rows and embedded zero bytes.
    pixels = bytes(i % 251 for i in range(35 * 24 * 3))
    with VideoWriter(source, width=35, height=24, fps=25) as writer:
        writer.write(pixels)
        writer.write(memoryview(bytearray(pixels)))
    with VideoReader(source) as reader, VideoWriter(target, width=35, height=24, fps=25) as writer:
        writer.consume(reader)
    with VideoReader(target) as reader:
        assert reader.device == "cpu"
        assert [frame.download().to_bytes() for frame in reader] == [pixels, pixels]

    async def read_frames():
        async with AsyncVideoReader(target, prefetch=1) as reader:
            return [(frame.timestamp, frame.to_bytes()) async for frame in reader]

    assert asyncio.run(read_frames()) == [(0, pixels), (Fraction(1, 25), pixels)]
