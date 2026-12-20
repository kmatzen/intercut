"""Read FFmpeg and ffprobe output incrementally, with bounded diagnostics."""

from __future__ import annotations

import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def _pipe(command, *, text=False):
    # Drain on success, stop on the first mismatch. Keep stderr separate to
    # avoid a full stderr pipe blocking a frame or sample read.
    with (
        tempfile.TemporaryFile() as errors,
        subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=errors,
            text=text,
            errors="replace" if text else None,
        ) as proc,
    ):
        try:
            yield proc.stdout
            if not proc.stdout.read(1):
                status = proc.wait()
                errors.seek(0)
                detail = errors.read(1024).decode(errors="replace").strip()
                if status or detail:
                    raise RuntimeError(detail or f"{command[0]} exited with status {status}")
        finally:
            if proc.poll() is None:
                proc.kill()


def _records(
    path: Path, selector: str | None, timestamps: bool, extra=""
) -> Iterator[tuple[str, dict]]:
    # Read row by row. A long render should never require a second copy of its
    # frame table in RAM. Keep stderr separate so malformed media cannot block a pipe.
    fields = "frame=stream_index,pts,duration" + extra
    if timestamps:
        fields += ":packet=stream_index,dts"
    args = ["ffprobe", "-v", "error", "-of", "compact", "-show_entries", fields]
    if selector:
        args.extend(["-select_streams", selector])
    with _pipe([*args, str(path)], text=True) as output:
        for line in output:
            kind, *parts = line.rstrip().split("|")
            if kind in ("frame", "packet"):
                yield kind, dict(p.split("=", 1) for p in parts if "=" in p)


def decode(path, selector, args):
    """Read one stream without a shell. Stop decoding on an early mismatch."""
    command = [
        "ffmpeg",
        "-v",
        "error",
        "-xerror",
        "-nostdin",
        "-noautorotate",
        "-i",
        str(Path(path).absolute()),
        "-map",
        f"0:{selector}",
        *args,
        "pipe:1",
    ]
    return _pipe(command)
