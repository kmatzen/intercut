"""Compiler invocations shared by the binary wheel builder and source installs.

Keep this module standalone. The isolated Hatch build runs it without SDK dependencies.
"""

import os
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
C_DIR = ROOT / "c"
TOOLS_DIR = ROOT / "tools"
VIDEO_LIBS = ["libavcodec", "libavformat", "libavutil", "libswscale"]


def compile_ffir(bin_path: Path) -> None:
    pkg = subprocess.run(
        [
            "pkg-config",
            "--cflags",
            "--libs",
            "libavfilter",
            "libavformat",
            "libavcodec",
            "libswscale",
            "libswresample",
            "libavutil",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if pkg.returncode != 0:
        raise RuntimeError(f"pkg-config failed for libav* headers:\n{pkg.stderr}")
    cmd = [
        *shlex.split(os.environ.get("CC", "cc")),
        "-std=c11",
        "-O2",
        "-Wall",
        "-Wextra",
        "-Wno-unused-parameter",
        f"-I{C_DIR}",
        str(C_DIR / "ffir_json.c"),
        str(C_DIR / "ffir.c"),
        str(C_DIR / "ffir_exec.c"),
        str(C_DIR / "ffir_cli.c"),
        "-o",
        str(bin_path),
        *shlex.split(pkg.stdout),
        "-lm",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"Failed to compile C libav* worker:\n{res.stderr or res.stdout}")


def compile_probe(build_dir: Path) -> None:
    probe = build_dir / "av_probe"
    pkg = subprocess.run(
        [
            "pkg-config",
            "--cflags",
            "--libs",
            "libavutil",
            "libavcodec",
            "libavformat",
            "libavfilter",
            "libavdevice",
            "libswscale",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if pkg.returncode != 0:
        raise RuntimeError(f"pkg-config failed for libav* headers:\n{pkg.stderr}")
    cmd = [
        *shlex.split(os.environ.get("CC", "cc")),
        "-O1",
        "-Wall",
        "-Wextra",
        "-Wno-unused-parameter",
        "-o",
        str(probe),
        str(TOOLS_DIR / "av_probe.c"),
        *shlex.split(pkg.stdout),
        "-lm",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"Failed to compile av_probe:\n{res.stderr or res.stdout}")


def compile_video(output: Path, flags: str) -> None:
    source = C_DIR / "ffir_video.c"
    link = "-dynamiclib" if sys.platform == "darwin" else "-shared"
    subprocess.run(
        [
            *shlex.split(os.environ.get("CC", "cc")),
            link,
            "-fPIC",
            "-O2",
            "-std=c11",
            str(source),
            "-o",
            str(output),
            *shlex.split(flags),
        ],
        check=True,
    )
