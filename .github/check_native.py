"""Exercise installed helpers outside the checkout with only FFmpeg on PATH."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def checked(*args):
    return subprocess.check_output(args, text=True, timeout=120)


def main():
    with tempfile.TemporaryDirectory() as td:
        # macOS exposes /private/var through /var. Compare canonical paths.
        work = Path(td).resolve()
        for name in ("ffmpeg", "ffprobe"):
            (work / name).symlink_to(shutil.which(name))
        os.chdir(work)
        os.environ.update(PATH=td, XDG_CACHE_HOME=str(work / "cache"), CC="no-compiler")
        for name in ("PKG_CONFIG_PATH", "PKG_CONFIG_SYSROOT_DIR", "PYTHONPATH"):
            os.environ.pop(name, None)
        cmd = (sys.executable, "-I", "-m", "intercut")
        report = json.loads(checked(*cmd, "doctor", "--json"))
        assert report["native"] == "prebuilt" and report["ok"], report
        assert report["tools"]["cc"] is None and report["tools"]["pkg-config"] is None
        print(report, flush=True)
        checked(
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=96x64:d=2:r=24",
            "-c:v",
            "ffv1",
            "input.mkv",
        )
        edit = (
            's = open("input.mkv")\n'
            "f = s.v |> hflip()\n"
            'f -> "output.mkv" { codec("ffv1", media: "video") }\n'
        )
        job = Path("flip.ff")
        job.write_text(edit)
        with ThreadPoolExecutor(max_workers=5) as pool:
            commands = list(pool.map(lambda _: checked(*cmd, "compile", job), range(5)))
        assert len(set(commands)) == 1 and "hflip" in commands[0]
        checked(*cmd, "check", job, "--probe-inputs")
        import intercut as ff
        from ffmpeg_sdk import _native

        assert _native.BUNDLED
        cache = _native.cache_path()
        assert cache.is_relative_to(work / "cache"), (cache, work)
        pixels = []
        for backend in ("cli", "libav"):
            checked(*cmd, "run", job, "--backend", backend, "--no-overwrite")
            path = Path("output.mkv").rename(f"{backend}.mkv")
            checked(
                *cmd, "verify", path, "--reference", "input.mkv", "--timestamps", "--frames", "48"
            )
            with ff.VideoReader(path) as reader:
                assert sum(1 for _ in iter(reader.read, None)) == 48
            pixels.append(
                subprocess.check_output(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-i",
                        path,
                        "-pix_fmt",
                        "yuv420p",
                        "-f",
                        "rawvideo",
                        "-",
                    ],
                    timeout=30,
                )
            )
        assert len(pixels[0]) == 96 * 64 * 48 * 3 // 2 and pixels[0] == pixels[1]
        print("Cold startup, CLI, native worker and frame reader passed without build tools.")


if __name__ == "__main__":
    main()
