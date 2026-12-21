"""Runtime checks for wheels with dynamically linked native helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from functools import lru_cache
from pathlib import Path

BIN = Path(__file__).resolve().parent / "_bin"
BUNDLED = BIN.is_dir()
_HINT = (
    "Install the matching FFmpeg shared libraries and executables, or install "
    "Intercut from source with the headers for your FFmpeg build."
)


def helper(name: str) -> Path:
    path = BIN / name
    if not path.is_file() or (name != "video.so" and not os.access(path, os.X_OK)):
        raise RuntimeError(f"Missing or unusable native helper {path}. Reinstall Intercut.")
    return path


def _version(command: str | Path, flag: str) -> str:
    try:
        result = subprocess.run(
            [command, flag], capture_output=True, text=True, timeout=15, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Cannot start {command}: {exc}. {_HINT}") from exc
    if result.returncode or not result.stdout.strip():
        raise RuntimeError(f"Cannot load {command}: {result.stderr.strip()}. {_HINT}")
    return result.stdout


def _check_versions(expected: dict[str, str], probe: str, cli: str) -> dict[str, str]:
    # FFmpeg prints compile-time and loaded library versions on either side of '/'.
    loaded = {
        name: f"{a}.{b}.{c}"
        for name, a, b, c in re.findall(
            r"^(lib\w+)\s+[^/\n]+/\s*(\d+)\.\s*(\d+)\.\s*(\d+)", cli, re.MULTILINE
        )
    }
    parts = probe.strip().split("\t")
    if (
        len(parts) < 3
        or parts[0] != "# av_probe"
        or cli.split()[:3] != ["ffmpeg", "version", parts[1]]
    ):
        raise RuntimeError(f"FFmpeg and the native probe report different builds. {_HINT}")
    for name, version in expected.items():
        if loaded.get(name, "").split(".")[0] != version.split(".")[0]:
            raise RuntimeError(
                f"Expected {name} ABI {version.split('.')[0]}, found "
                f"{loaded.get(name, 'no library')}. {_HINT}"
            )
    for field in parts[2:]:
        name, encoded = field.split()
        number = int(encoded)
        if loaded.get(name) != f"{number >> 16}.{(number >> 8) & 255}.{number & 255}":
            raise RuntimeError(f"FFmpeg and the probe load different versions of {name}. {_HINT}")
    return loaded


@lru_cache(maxsize=1)
def runtime() -> tuple[str, dict[str, str]]:
    try:
        metadata = (BIN / "build.json").read_bytes()
        expected = json.loads(metadata)["libraries"]
    except (OSError, ValueError, KeyError) as exc:
        raise RuntimeError("Invalid native build metadata. Reinstall Intercut.") from exc
    probe = _version(helper("av_probe"), "--version")
    cli = _version("ffmpeg", "-version")
    loaded = _check_versions(expected, probe, cli)
    key = hashlib.sha256(metadata + probe.encode() + cli.encode()).hexdigest()[:24]
    return key, loaded


def cache_path() -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base.resolve() / "intercut" / runtime()[0]


def diagnose() -> dict[str, str]:
    from ._video import library

    _, loaded = runtime()
    version = _version("ffmpeg", "-version").split()[2]
    if _version("ffprobe", "-version").split()[:3] != ["ffprobe", "version", version]:
        raise RuntimeError(f"ffprobe and ffmpeg report different builds. {_HINT}")
    if _version(helper("ffir"), "--version").strip() != version:
        raise RuntimeError(f"The native worker and ffmpeg report different builds. {_HINT}")
    try:
        library()
    except (OSError, AttributeError) as exc:
        raise RuntimeError(f"Cannot load the native frame reader: {exc}. {_HINT}") from exc
    return loaded
