"""Internal bridge to the repository's engine modules and build cache.

Keeps sys.path setup and lazy build-artifact initialization (av_probe + surface-index)
in one place so callers just do `import ffmpeg_sdk`.
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = ROOT / "tools"
RUNTIME_DIR = ROOT / "runtime"
C_DIR = ROOT / "c"

for _p in (ROOT, TOOLS_DIR, RUNTIME_DIR):
    _s = str(_p)
    if _s not in sys.path:
        sys.path.insert(0, _s)


def _state_root() -> Path:
    """Writable directory for build artifacts (av_probe binary + surface-index).

    Uses the repo's `build/` directory in editable/source checkouts when writable, and
    falls back to `$XDG_CACHE_HOME/ffmpeg-sdk` (or `~/.cache/ffmpeg-sdk`) for read-only
    wheel installs.
    """
    build_dir = ROOT / "build"
    if build_dir.exists() and os.access(build_dir, os.W_OK):
        return build_dir
    if os.access(ROOT, os.W_OK):
        return build_dir
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg) if xdg else Path.home() / ".cache"
    return base / "ffmpeg-sdk"


def probe_path() -> Path:
    return _state_root() / "av_probe"


def ffir_bin_path() -> Path:
    return _state_root() / "ffir"


def surface_index_path() -> Path:
    return _state_root() / "surface-index"


# Concurrent first-use checks must never read a half-built probe or index.
_build_lock = threading.RLock()


def ensure_ffir() -> Path:
    with _build_lock:
        return _ensure_ffir()


def _ensure_ffir() -> Path:
    """Return path to the standalone C `ffir` libav* worker, compiling it on first use if needed."""
    bin_path = ffir_bin_path()
    sources = (
        "ffir.c", "ffir_json.c", "ffir_cli.c", "ffir_exec.c",
        "ffir_internal.h", "ffir.h", "ffir_json.h", "ffir_scale.h",
    )
    if bin_path.exists() and all(
        (C_DIR / name).stat().st_mtime_ns <= bin_path.stat().st_mtime_ns for name in sources
    ):
        return bin_path
    build_dir = _state_root()
    build_dir.mkdir(parents=True, exist_ok=True)
    if build_dir == ROOT / "build" and (C_DIR / "build.sh").exists():
        res = subprocess.run(
            [str(C_DIR / "build.sh")],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            raise RuntimeError(
                f"Failed to compile C libav* worker ({C_DIR / 'build.sh'}):\n"
                f"{res.stderr or res.stdout}"
            )
        return bin_path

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
    cc = os.environ.get("CC", "cc")
    cmd = [
        cc,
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
        *pkg.stdout.split(),
        "-lm",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"Failed to compile C libav* worker:\n{res.stderr or res.stdout}")
    return bin_path


def ensure_probe() -> Path:
    with _build_lock:
        return _ensure_probe()


def _ensure_probe() -> Path:
    """Return path to `av_probe`, compiling it on first use if needed."""
    probe = probe_path()
    if probe.exists() and probe.stat().st_mtime_ns >= (TOOLS_DIR / "av_probe.c").stat().st_mtime_ns:
        return probe
    build_dir = _state_root()
    build_dir.mkdir(parents=True, exist_ok=True)
    if build_dir == ROOT / "build":
        res = subprocess.run(
            [str(TOOLS_DIR / "build_probe.sh")],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            raise RuntimeError(
                f"Failed to compile libav* probe ({TOOLS_DIR / 'build_probe.sh'}):\n"
                f"{res.stderr or res.stdout}"
            )
        return probe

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
    cc = os.environ.get("CC", "cc")
    cmd = [
        cc,
        "-O1",
        "-Wall",
        "-Wextra",
        "-Wno-unused-parameter",
        "-o",
        str(probe),
        str(TOOLS_DIR / "av_probe.c"),
        *pkg.stdout.split(),
        "-lm",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"Failed to compile av_probe:\n{res.stderr or res.stdout}")
    protos_res = subprocess.run(
        ["ffmpeg", "-hide_banner", "-protocols"], capture_output=True, text=True, check=False
    )
    protos = sorted(
        {
            line.strip().split()[0]
            for line in protos_res.stdout.splitlines()
            if line.strip() and not line.strip().endswith(":")
        }
    )
    protos_file = build_dir / "protocols.txt"
    protos_file.write_text("\n".join(protos) + "\n", encoding="utf-8")
    tsv = build_dir / "av_probe.tsv"
    env = {**os.environ, "AV_PROBE_PROTOCOLS": str(protos_file)}
    dump = subprocess.run([str(probe)], capture_output=True, text=True, env=env, check=False)
    if dump.returncode != 0:
        raise RuntimeError(f"av_probe dump failed:\n{dump.stderr}")
    tsv.write_text(dump.stdout, encoding="utf-8")
    return probe


def ensure_surface() -> Path:
    with _build_lock:
        return _ensure_surface()


def _ensure_surface() -> Path:
    """Return path to the sharded `surface-index/`, generating it on first use if needed."""
    idx = surface_index_path()
    if (idx / "_names.json").exists():
        return idx
    ensure_probe()
    build_dir = _state_root()
    if build_dir == ROOT / "build":
        res = subprocess.run(
            [sys.executable, str(TOOLS_DIR / "make_surface.py")],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            raise RuntimeError(
                f"Failed to build option surface ({TOOLS_DIR / 'make_surface.py'}):\n"
                f"{res.stderr or res.stdout}"
            )
        return idx

    import make_surface  # type: ignore[import-not-found]

    make_surface.PROBE_TSV = build_dir / "av_probe.tsv"
    make_surface.INDEX_DIR = idx
    make_surface.SURFACE_PATH = build_dir / "surface.json"
    make_surface.MANIFEST_PATH = build_dir / "manifest.json"
    make_surface.DOC_PATH = build_dir / "SURFACE.md"
    buf = io.StringIO()
    rc = make_surface.main(["--probe", str(build_dir / "av_probe.tsv")], out=buf)
    if rc != 0:
        raise RuntimeError(f"Failed to build option surface:\n{buf.getvalue()}")
    return idx


def bind_engine_paths() -> None:
    """Ensure engine modules point at the active state directory when installed read-only."""
    build_dir = _state_root()
    if build_dir == ROOT / "build":
        return
    import filters  # type: ignore[import-not-found]
    import preflight  # type: ignore[import-not-found]
    import validate_surface  # type: ignore[import-not-found]

    filters.INDEX = surface_index_path()
    validate_surface.INDEX = surface_index_path()
    preflight.PROBE = probe_path()
