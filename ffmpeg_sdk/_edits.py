"""Replay the same literal parameter and keyframe arguments in timeline and tui."""

from __future__ import annotations

import math
import os
import tempfile
from fractions import Fraction
from pathlib import Path

from ffmpeg_sdk.pipeline import Pipeline
from ffmpeg_sdk.timeline import _time

Keys = dict[tuple[str, Fraction], float]


def parse_key(item: str) -> tuple[tuple[str, Fraction], float]:
    try:
        target, point = item.split("=", 1)
        instant, value = point.rsplit(":", 1)
        time, number = _time(instant), float(value)
        if "." not in target or time < 0 or not math.isfinite(number):
            raise ValueError
        # The FFmpeg expression compiler converts rational times to doubles.
        float(time)
    except (ValueError, ZeroDivisionError, OverflowError) as exc:
        raise ValueError("Expected NODE.PROPERTY=LOCAL_TIME:VALUE, e.g. n8.x=3/2:240") from exc
    return (target, time), number


def apply_keys(pipe: Pipeline, keys: Keys) -> Pipeline:
    for (target, time), value in keys.items():
        pipe = pipe.with_keyframe(target, time, value)
    return pipe


def arguments(params: dict[str, str], keys: Keys) -> str:
    lines = [f"--set={name}={value}" for name, value in params.items()]
    lines += [f"--key={target}={time}:{value}" for (target, time), value in keys.items()]
    if any("\n" in line or "\r" in line for line in lines):
        raise ValueError("Cannot write multiline arguments. Save a .json plan instead")
    return "".join(line + "\n" for line in lines)


def save(pipe: Pipeline, path: Path, *, flags: str | None = None) -> None:
    """Publish a complete argument list or validated IR without replacing a file."""
    doc = pipe.to_ir()
    media = [*doc.get("inputs", []), *doc.get("outputs", [])]
    dest = path.resolve()
    if any(dest == Path(f["url"]).resolve() for f in media):
        raise ValueError("Choose a path separate from media inputs and outputs")
    if flags is None:
        pipe.check(raise_on_error=True)
        flags = pipe.to_json() + "\n"
    with tempfile.NamedTemporaryFile(dir=path.parent) as staged:
        staged.write(flags.encode("utf-8"))
        staged.flush()
        try:
            os.link(staged.name, path)
        except FileExistsError as exc:
            raise FileExistsError(f"Already exists: {path}") from exc
