"""Opt-in post-render checks on decoded frames and demuxed packets."""

from __future__ import annotations

import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass, field
from fractions import Fraction
from itertools import zip_longest
from pathlib import Path
from typing import Any

from ffmpeg_sdk.probe import probe_info


class VerificationError(AssertionError):
    """The output did not meet its media assertions."""

    def __init__(self, report: VerifyReport):
        self.report = report
        super().__init__(str(report))


@dataclass
class VerifyReport:
    """JSON-safe measurements and failures. All time values are rational seconds."""

    path: str
    actual: dict[str, Any] = field(default_factory=dict)
    errors: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "path": self.path, "actual": self.actual, "errors": self.errors}

    def raise_for_error(self) -> None:
        if not self.ok:
            raise VerificationError(self)

    def __str__(self) -> str:
        if self.ok:
            return f"ok: {self.path} ({self.actual.get('frames')} frames)"
        return "\n".join(
            f"{e['location']} [{e['code']}] {e['message']} {e['hint']}" for e in self.errors
        )

    def _fail(self, code, location, actual, expected, hint):
        self.errors.append(
            {
                "code": code,
                "stage": "probe" if code == "probe_failed" else "verify",
                "location": location,
                "actual": actual,
                "expected": expected,
                "hint": hint,
                "message": f"Expected {expected}, got {actual}.",
            }
        )


def _records(path: Path, selector: str | None, timestamps: bool) -> Iterator[tuple[str, dict]]:
    # Read row by row. A long render should never require a second copy of its
    # frame table in RAM. Keep stderr separate so malformed media cannot block a pipe.
    fields = "frame=stream_index,pts,duration"
    if timestamps:
        fields += ":packet=stream_index,dts"
    args = ["ffprobe", "-v", "error", "-of", "compact", "-show_entries", fields]
    if selector:
        args.extend(["-select_streams", selector])
    with (
        tempfile.TemporaryFile() as errors,
        subprocess.Popen(
            [*args, str(path)], stdout=subprocess.PIPE, stderr=errors, text=True, errors="replace"
        ) as proc,
    ):
        try:
            for line in proc.stdout:
                kind, *parts = line.rstrip().split("|")
                if kind in ("frame", "packet"):
                    yield kind, dict(p.split("=", 1) for p in parts if "=" in p)
            # ffprobe can exit successfully even after reporting a decode error.
            status = proc.wait()
            errors.seek(0)
            detail = errors.read(1024).decode(errors="replace").strip()
            if status or detail:
                raise RuntimeError(detail or f"ffprobe exited with status {status}")
        finally:
            if proc.poll() is None:
                proc.kill()


@dataclass
class _Track:
    name: str
    scale: Fraction
    frames: int = 0
    packets: int = 0
    first: Fraction | None = None
    last: Fraction | None = None
    duration: Fraction | None = None
    dts: Fraction | None = None
    failed: set[str] = field(default_factory=set)

    def observe(self, kind, row, timestamps, report):
        frame = kind == "frame"
        key = "pts" if frame else "dts"
        index = self.frames if frame else self.packets
        previous = self.last if frame else self.dts
        raw = row.get(key, "N/A")
        time = None if raw == "N/A" else int(raw) * self.scale
        if timestamps and key not in self.failed:
            location = f"{self.name}.{kind}[{index}].{key}"
            if time is None:
                report._fail(
                    f"missing_{key}",
                    location,
                    None,
                    "timestamp",
                    "Use a timestamped container and check the input clock.",
                )
                self.failed.add(key)
            elif previous is not None and time <= previous:
                report._fail(
                    f"{key}_order",
                    location,
                    str(time),
                    f"> {previous}",
                    "Check the stream time base for rounding or duplicate timestamps.",
                )
                self.failed.add(key)
        if frame:
            if not self.frames:
                self.first = time
            self.frames += 1
            self.last = time
            length = row.get("duration", "N/A")
            self.duration = None
            if self.first is not None and time is not None and length != "N/A" and int(length) > 0:
                self.duration = time + int(length) * self.scale - self.first
        else:
            self.packets += 1
            self.dts = time


def _scan(path, role, report, video, audio=None, timestamps=False):
    """Yield selected video frames, recording measurements as the stream drains."""
    try:
        path = Path(path).absolute()
        tracks = {}
        counts = {"video": 0, "audio": 0}
        for stream in probe_info(path).raw["streams"]:
            kind = stream.get("codec_type")
            if kind in counts:
                name = f"{role}.{kind[0]}:{counts[kind]}"
                tracks[stream["index"]] = _Track(name, Fraction(stream["time_base"]))
                counts[kind] += 1
        for kind, ordinal in (("video", video), ("audio", audio)):
            if ordinal is not None and counts[kind] <= ordinal:
                report._fail(
                    "missing_stream",
                    f"{role}.{kind[0]}:{ordinal}",
                    counts[kind],
                    f">= {ordinal + 1} {kind} streams",
                    "Check stream mapping and ordinals.",
                )
                return
        by_name = {track.name: track for track in tracks.values()}
        primary = by_name[f"{role}.v:{video}"]
        selector = None if audio is not None or timestamps else f"v:{video}"
        with closing(_records(path, selector, timestamps)) as rows:
            for kind, row in rows:
                track = tracks.get(int(row["stream_index"]))
                if track is None:
                    continue
                track.observe(kind, row, timestamps, report)
                if kind == "frame" and track is primary:
                    yield track.last
        for track in tracks.values():
            if (timestamps or track is primary) and not track.frames:
                report._fail(
                    "empty_stream",
                    track.name,
                    0,
                    "decoded frames",
                    "Check trim bounds and input duration.",
                )
            if timestamps and not track.packets:
                report._fail(
                    "empty_packets", track.name, 0, "packets", "Check the muxer and stream mapping."
                )
        if role == "output":
            report.actual["frames"] = primary.frames
            report.actual["duration"] = None if primary.duration is None else str(primary.duration)
            if audio is not None:
                start = by_name[f"{role}.a:{audio}"].first
                offset = (
                    None if start is None or primary.first is None else str(start - primary.first)
                )
                report.actual["av_offset"] = offset
    except (OSError, RuntimeError, ValueError, KeyError, ZeroDivisionError) as exc:
        report._fail(
            "probe_failed",
            role,
            str(exc),
            "readable media",
            "Check the file and run ffprobe -v error -show_streams on it.",
        )


Seconds = int | float | str | Fraction


def _seconds(name, value):
    try:
        return Fraction(str(value))
    except (ValueError, ZeroDivisionError) as exc:
        raise ValueError(f"{name} must be a finite number of seconds") from exc


def verify_output(
    path: str | Path,
    *,
    frames: int | None = None,
    duration: Seconds | None = None,
    av_offset: Seconds | None = None,
    tolerance: Seconds = 0,
    reference: str | Path | None = None,
    timestamps: bool = False,
    video_stream: int = 0,
    audio_stream: int = 0,
) -> VerifyReport:
    """Verify a local render with ffprobe. By default require decodable video.

    Stream ordinals are zero-based within each media type. Duration spans first
    video PTS through last PTS plus its decoded duration. A/V offset is first
    audio PTS minus first video PTS. Reference compares absolute decoded PTS for
    the same video ordinal. Inclusive tolerance in seconds applies to all three.
    Timestamp checks require strictly increasing decoded PTS and packet DTS
    independently on each audio/video stream, with no missing timestamps.
    """
    if not isinstance(timestamps, bool):
        raise TypeError("timestamps must be a boolean")
    for name, value in (("video_stream", video_stream), ("audio_stream", audio_stream)):
        if type(value) is not int or value < 0:
            raise ValueError(f"{name} must be a nonnegative integer")
    if frames is not None and (type(frames) is not int or frames < 1):
        raise ValueError("frames must be a positive integer")
    tol = _seconds("tolerance", tolerance)
    times = {
        name: _seconds(name, value)
        for name, value in (("duration", duration), ("av_offset", av_offset))
        if value is not None
    }
    if tol < 0 or times.get("duration", 0) < 0:
        raise ValueError("duration and tolerance must be nonnegative")

    report = VerifyReport(str(path))
    audio = audio_stream if av_offset is not None else None
    output = _scan(path, "output", report, video_stream, audio, timestamps)
    video = f"output.v:{video_stream}"
    if reference is None:
        for _ in output:
            pass
    else:
        # Compare in lockstep, draining both probes even after the first mismatch.
        ref = _scan(reference, "reference", report, video_stream)
        mismatch = None
        with closing(output), closing(ref):
            for i, (actual, wanted) in enumerate(zip_longest(output, ref)):
                if mismatch is None and (
                    actual is None or wanted is None or abs(actual - wanted) > tol
                ):
                    mismatch = (i, actual, wanted)
        if mismatch is not None and not any(
            e["code"] in {"missing_stream", "probe_failed"} for e in report.errors
        ):
            index, actual, wanted = mismatch
            report._fail(
                "video_pts",
                f"{video}.frame[{index}].pts",
                None if actual is None else str(actual),
                None if wanted is None else str(wanted),
                "Compare frame counts, start offsets and frame-rate conversion against the reference.",
            )

    measured = report.actual
    if frames is not None and "frames" in measured and frames != measured["frames"]:
        report._fail(
            "frame_count",
            video,
            measured["frames"],
            frames,
            "Check overlay EOF behavior, trim bounds and frame-rate conversion.",
        )
    for name, expected in times.items():
        if name not in measured:
            continue
        actual = measured[name]
        if actual is None or abs(Fraction(actual) - expected) > tol:
            if name == "duration":
                location = video
                hint = "Check the first and last frame timestamps and the final frame duration."
            else:
                location = f"output.a:{audio_stream}"
                hint = "Check audio mapping and the first decoded timestamps of both tracks."
            report._fail(name, location, actual, str(expected), hint)
    return report


def assert_output(path: str | Path, **kwargs: Any) -> VerifyReport:
    """Return the passing report or raise VerificationError carrying the report."""
    report = verify_output(path, **kwargs)
    report.raise_for_error()
    return report
