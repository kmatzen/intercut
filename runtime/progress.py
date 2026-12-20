"""Typed progress from ffmpeg's `-progress` stream: SPEC.md §10 (P1).

ffmpeg prints `key=value` blocks, one per stats period, closed by `progress=end`. The
IR's `progress.fields` names what a caller asked for, and the field list in the IR schema
is the only source of truth here: a key ffmpeg emits that the schema does not admit is an
error, because a silently dropped field is a progress bar that lies.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = ROOT / "ir" / "ir.schema.json"

INT_FIELDS = {"frame", "dup_frames", "drop_frames", "out_time_us", "out_time_ms", "total_size"}
# fps is literally "N/A" in the first stats block of a real run, so a number is not
# guaranteed and the typed field is Optional rather than a parse that fires mid-run.
FLOAT_FIELDS = {"fps", "speed", "stream_q"}
OPTIONAL_FLOAT = {"fps"}
# `bitrate= 251.6kbits/s` carries its unit in the value; out_time is hh:mm:ss.micro.
# Both are typed here once, so a caller never splits a progress string.
BITRATE_RE = re.compile(r"^\s*([\d.]+)\s*(kbits/s|Mbits/s|bits/s)\s*$")
CLOCK_RE = re.compile(r"^(-?)(\d+):(\d\d):(\d\d)(?:\.(\d+))?$")


class ProgressSchemaError(ValueError):
    """ffmpeg emitted a field the IR does not admit, or a field has a bad shape."""


@dataclass
class Progress:
    frame: int | None = None
    fps: float | None = None
    q: float | None = None
    bitrate: str | None = None
    bitrate_kbps: float | None = None
    total_size: int | None = None
    out_time_us: int | None = None
    out_time_ms: int | None = None
    out_time: float | None = None
    dup_frames: int | None = None
    drop_frames: int | None = None
    speed: float | None = None
    done: bool = False
    extra: dict = field(default_factory=dict)

    @property
    def seconds(self) -> float | None:
        """The clock the muxer wrote, in seconds. ffmpeg reports it twice — out_time_us
        and out_time — and a run where those disagree is a build defect worth naming."""
        return self.out_time_us / 1_000_000 if self.out_time_us is not None else None


def field_patterns() -> list[re.Pattern]:
    """The admitted keys, straight from the IR schema."""
    enum = json.loads(SCHEMA.read_text())["$defs"]["progress"]["properties"]["fields"]["items"][
        "enum"
    ]
    return [re.compile(f"^{p}$") for p in enum]


def _admits(patterns: list[re.Pattern], key: str) -> bool:
    return any(p.match(key) for p in patterns)


def _coerce(key: str, raw: str) -> object:
    base = "stream_q" if key.startswith("stream_") else key
    if base in INT_FIELDS:
        try:
            return int(raw)
        except ValueError:
            raise ProgressSchemaError(f"{key}={raw!r} is not an integer") from None
    if base in FLOAT_FIELDS:
        if raw.strip() in ("N/A", "nan", ""):
            return None if base in OPTIONAL_FLOAT else raw
        # `speed=8.18x` carries its unit in the value, like bitrate.
        text = raw.strip().rstrip("x") if base == "speed" else raw.strip()
        try:
            return float(text)
        except ValueError:
            raise ProgressSchemaError(f"{key}={raw!r} is not a number") from None
    if base == "bitrate":
        m = BITRATE_RE.match(raw)
        if not m:
            raise ProgressSchemaError(f"bitrate={raw!r} is not <number> <unit>")
        value = float(m.group(1))
        return value * {"bits/s": 1 / 1000, "kbits/s": 1, "Mbits/s": 1000}[m.group(2)]
    if base == "out_time":
        m = CLOCK_RE.match(raw.strip())
        if not m:
            raise ProgressSchemaError(f"out_time={raw!r} is not [-]hh:mm:ss[.ffffff]")
        # Reordered frames can put the first muxer timestamp just before zero.
        sign, h, mi, sec, frac = m.groups()
        seconds = int(h) * 3600 + int(mi) * 60 + int(sec) + float(f"0.{frac}" if frac else 0)
        return -seconds if sign else seconds
    return raw


def parse_block(lines: list[str], patterns: list[re.Pattern]) -> Progress:
    ev = Progress()
    for line in lines:
        if not line.strip():
            continue
        key, sep, raw = line.partition("=")
        if not sep:
            continue
        key = key.strip()
        if not _admits(patterns, key):
            raise ProgressSchemaError(
                f"ffmpeg emitted progress field {key!r}, which the IR schema does not "
                "admit: the schema's progress.fields list is stale for this build"
            )
        if key == "progress":
            ev.done = raw.strip() == "end"
            continue
        # Before the first packet, FFmpeg can report N/A for clocks, size,
        # bitrate and speed. Keep those optional fields unset for this event.
        if raw.strip() == "N/A" and key in (
            "bitrate", "total_size", "out_time_us", "out_time_ms", "out_time", "speed"
        ):
            continue
        base = "stream_q" if key.startswith("stream_") else key
        value = _coerce(key, raw)
        if base == "bitrate":
            ev.bitrate, ev.bitrate_kbps = raw.strip(), value
            continue
        if hasattr(ev, base):
            setattr(ev, base, value)
        else:
            ev.extra[key] = value
    return ev


def parse(text: str) -> list[Progress]:
    """Every stats block in a captured `-progress` stream."""
    patterns = field_patterns()
    events: list[Progress] = []
    block: list[str] = []
    for line in text.splitlines():
        block.append(line)
        if line.startswith("progress="):
            events.append(parse_block(block, patterns))
            block = []
    if block:
        events.append(parse_block(block, patterns))
    return events


def parse_stream(handle: Iterator[str]) -> Iterator[Progress]:
    """Blocks as they arrive, for a live run: the caller reads stdout line by line."""
    patterns = field_patterns()
    block: list[str] = []
    for line in handle:
        block.append(line.rstrip("\n"))
        if line.startswith("progress="):
            yield parse_block(block, patterns)
            block = []
    if block:
        yield parse_block(block, patterns)
