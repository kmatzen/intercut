"""Internal bridge to the repository's engine modules and build cache.

Keeps sys.path setup and lazy build-artifact initialization (av_probe + surface-index)
in one place so callers just do `import ffmpeg_sdk`.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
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


_thread_lock = threading.Lock()


@contextmanager
def _build_lock(directory: Path):
    """Serialize cache writers. Keep the lock file so all waiters lock the same inode."""
    directory.mkdir(parents=True, exist_ok=True)
    with _thread_lock, (directory / ".intercut-build.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX)
        yield  # Closing the descriptor releases the lock, including on failure.


def ensure_ffir() -> Path:
    """Build the standalone native worker once, even across CLI processes."""
    target = ffir_bin_path()
    sources = (
        "ffir.c",
        "ffir_json.c",
        "ffir_cli.c",
        "ffir_exec.c",
        "ffir_internal.h",
        "ffir.h",
        "ffir_json.h",
        "ffir_scale.h",
    )

    def current() -> bool:
        if not target.is_file():
            return False
        built = target.stat().st_mtime_ns
        return all((C_DIR / name).stat().st_mtime_ns <= built for name in sources)

    if not current():
        with _build_lock(target.parent):
            if not current():
                with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
                    binary = Path(tmp) / "ffir"
                    _compile_ffir(binary)
                    binary.replace(target)
    return target


def _compile_ffir(bin_path: Path) -> None:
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


def ensure_probe() -> Path:
    """Build the executable and its option dump together."""
    probe = probe_path()
    if not _probe_ready(probe):
        with _build_lock(probe.parent):
            _ensure_probe(probe)
    return probe


def _probe_ready(probe: Path) -> bool:
    if (
        not probe.is_file()
        or probe.stat().st_mtime_ns < (TOOLS_DIR / "av_probe.c").stat().st_mtime_ns
    ):
        return False
    # Older concurrent builds could leave the executable with an empty dump.
    try:
        with probe.with_suffix(".tsv").open("rb") as dump:
            return dump.readline().startswith(b"# av_probe\t") and bool(dump.read(1))
    except FileNotFoundError:
        return False


def _ensure_probe(probe: Path) -> None:
    """Called under the cache lock. Publish the executable last."""
    if _probe_ready(probe):
        return
    with tempfile.TemporaryDirectory(dir=probe.parent) as tmp:
        stage = Path(tmp)
        _compile_probe(stage)
        for name in ("protocols.txt", "av_probe.tsv", "av_probe"):
            (stage / name).replace(probe.parent / name)


def _compile_probe(build_dir: Path) -> None:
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
    protos_res = subprocess.run(
        ["ffmpeg", "-hide_banner", "-protocols"], capture_output=True, text=True, check=False
    )
    if protos_res.returncode != 0:
        raise RuntimeError(f"Failed to list FFmpeg protocols: {protos_res.stderr}")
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


def _index_ready(index: Path) -> bool:
    try:
        return all((index / name).stat().st_size > 0 for name in ("_names.json", "_io.json"))
    except FileNotFoundError:
        return False


def ensure_surface() -> Path:
    """Publish a complete, validated index in one rename, with a lock-free warm path."""
    index = surface_index_path()
    if _index_ready(index):
        return index
    with _build_lock(index.parent):
        if _index_ready(index):
            return index
        probe = probe_path()
        _ensure_probe(probe)
        with tempfile.TemporaryDirectory(dir=index.parent) as tmp:
            staged = Path(tmp) / "index"
            res = subprocess.run(
                [
                    sys.executable,
                    str(TOOLS_DIR / "make_surface.py"),
                    "--probe",
                    str(probe.with_suffix(".tsv")),
                    "--index-only",
                    str(staged),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode or not _index_ready(staged):
                raise RuntimeError(f"Failed to build option surface:\n{res.stderr or res.stdout}")
            if index.exists():
                # An older build may have stopped between writing _names and _io.
                index.rename(Path(tmp) / "incomplete")
            staged.replace(index)
    return index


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
