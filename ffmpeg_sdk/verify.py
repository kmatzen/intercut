"""Opt-in post-render checks on decoded frames and demuxed packets."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass, field
from fractions import Fraction
from itertools import zip_longest
from pathlib import Path
from typing import Any

from ffmpeg_sdk._verify_decode import _records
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
            detail = f" ({self.actual['frames']} frames)" if "frames" in self.actual else ""
            return f"ok: {self.path}{detail}"
        return "\n".join(
            f"{e['location']} [{e['code']}] {e['message']} {e['hint']}" for e in self.errors
        )

    def _fail(self, code, location, actual, expected, hint, *, time=None):
        when = f" at {time}s" if time is not None else ""
        self.errors.append(
            {
                "code": code,
                "stage": "probe" if code == "probe_failed" else "verify",
                "location": location,
                "actual": actual,
                "expected": expected,
                "hint": hint,
                "message": f"Expected {expected}, got {actual}{when}.",
                **({"time": str(time)} if time is not None else {}),
            }
        )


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


def _scan(path, streams, role, report, video, audio=None, timestamps=False, pictures=None):
    """Yield selected video frames, recording measurements as the stream drains."""
    try:
        path = Path(path).absolute()
        tracks = {}
        counts = {"video": 0, "audio": 0}
        for stream in streams:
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
        primary = by_name[f"{role}.v:{video}"] if video is not None else None
        selector = None if audio is not None or timestamps else f"v:{video}"
        extra = ""
        if pictures is not None:
            fields = ("width", "height", "pix_fmt")
            source = _stream(streams, "video", video)
            extra = "," + ",".join(fields)
        with closing(_records(path, selector, timestamps, extra)) as rows:
            for kind, row in rows:
                track = tracks.get(int(row["stream_index"]))
                if track is None:
                    continue
                track.observe(kind, row, timestamps, report)
                if kind == "frame" and track is primary:
                    if pictures is not None:
                        # FFmpeg can restart the select filter's frame counter on a format change.
                        if any(row.get(k) != str(source.get(k)) for k in fields):
                            report._fail(
                                "pixel_format",
                                track.name,
                                [row.get(k) for k in fields],
                                [source.get(k) for k in fields],
                                "Compare streams with a constant size and pixel format.",
                                time=track.last,
                            )
                            pictures = None
                        elif track.frames - 1 in pictures:
                            pictures[track.frames - 1] = track.last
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
        if role == "output" and primary is not None:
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


def _stream(streams, kind, index):
    return [s for s in streams if s.get("codec_type") == kind][index]


def _seconds(name, value):
    try:
        return Fraction(str(value))
    except (ValueError, ZeroDivisionError) as exc:
        raise ValueError(f"{name} must be a finite number of seconds") from exc


def _sequence(items):
    return isinstance(items, Sequence) and not isinstance(items, (str, bytes)) and len(items) > 0


def _picture_options(pixel_frames, region, tolerance, reference):
    if type(tolerance) is not int or not 0 <= tolerance <= 255:
        raise ValueError("pixel_tolerance must be an integer from 0 to 255")
    if pixel_frames is None:
        if region is not None or tolerance:
            raise ValueError("region and pixel_tolerance require pixel_frames")
        return ()
    if reference is None:
        raise ValueError("pixel_frames requires a reference")
    if not _sequence(pixel_frames) or any(type(n) is not int or n < 0 for n in pixel_frames):
        raise ValueError("pixel_frames must contain nonnegative integer indices")
    if region is not None and (
        not _sequence(region)
        or len(region) != 4
        or any(type(n) is not int or n < 0 for n in region)
        or min(region[2:]) == 0
    ):
        raise ValueError("region requires nonnegative x, y and positive width, height")
    return tuple(sorted(set(pixel_frames)))


def _audio_options(
    samples, silence, reference, audio_channel, audio_interval, sample_tolerance, max_audio_drift
):
    if type(samples) is not bool or type(silence) is not bool or (samples and silence):
        raise ValueError("samples and silence must be mutually exclusive booleans")
    if samples and reference is None:
        raise ValueError("samples requires a reference")
    if audio_channel is not None and (type(audio_channel) is not int or audio_channel < 0):
        raise ValueError("audio_channel must be a nonnegative integer")
    if type(sample_tolerance) not in (float, int) or not 0 <= sample_tolerance <= 1:
        raise ValueError("sample_tolerance must be between 0 and 1")
    if (sample_tolerance or audio_channel is not None) and not (samples or silence):
        raise ValueError("audio_channel and sample_tolerance require samples or silence")
    drift = None if max_audio_drift is None else _seconds("max_audio_drift", max_audio_drift)
    if drift is not None and drift < 0:
        raise ValueError("max_audio_drift must be nonnegative")
    interval = None
    if audio_interval is not None:
        if (
            not (samples or silence or drift is not None)
            or not _sequence(audio_interval)
            or len(audio_interval) != 2
        ):
            raise ValueError("audio_interval requires an audio check and start and end times")
        interval = tuple(_seconds("audio_interval", t) for t in audio_interval)
        if not 0 <= interval[0] < interval[1]:
            raise ValueError("audio_interval requires 0 <= start < end")
    return interval, drift


def _timing(
    report,
    path,
    streams,
    reference,
    frames,
    times,
    tol,
    timestamps,
    video_stream,
    audio_stream,
    pictures,
):
    if video_stream is None and not timestamps:
        return
    audio = audio_stream if "av_offset" in times else None
    output = _scan(
        path,
        streams["output"],
        "output",
        report,
        video_stream,
        audio,
        timestamps,
        pictures,
    )
    video = f"output.v:{video_stream}"
    if reference is None or video_stream is None:
        for _ in output:
            pass
    else:
        # Compare in lockstep, draining both probes even after the first mismatch.
        ref = _scan(
            reference,
            streams["reference"],
            "reference",
            report,
            video_stream,
            pictures={} if pictures is not None else None,
        )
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
    layout: Sequence[str] | None = None,
    pixel_frames: Sequence[int] | None = None,
    region: tuple[int, int, int, int] | None = None,
    pixel_tolerance: int = 0,
    samples: bool = False,
    silence: bool = False,
    audio_channel: int | None = None,
    audio_interval: tuple[Seconds, Seconds] | None = None,
    sample_tolerance: float = 0,
    max_audio_drift: Seconds | None = None,
) -> VerifyReport:
    """Verify a local render. By default require decodable video.

    Stream ordinals are zero-based within each media type. Duration spans first
    video PTS through last PTS plus its decoded duration. A/V offset is first
    audio PTS minus first video PTS. Reference compares absolute decoded PTS for
    the same video ordinal. Inclusive tolerance in seconds applies to all three.
    Timestamp checks require strictly increasing decoded PTS and packet DTS
    independently on each audio/video stream, with no missing timestamps.

    Layout lists stream types in file order. Pixel checks compare selected
    zero-based presentation indices with the reference in RGB24, optionally
    inside (x, y, width, height). Audio checks compare normalized PCM to the
    reference or to zero, for one channel or all. Both tolerances are inclusive
    absolute per-component errors. Audio intervals are half-open seconds from
    sample zero. Drift bounds each audio frame PTS relative to the first PTS
    plus elapsed samples at the declared rate.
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

    kinds = ("video", "audio", "subtitle", "attachment", "data", "unknown")
    if layout is not None and (not _sequence(layout) or any(k not in kinds for k in layout)):
        raise ValueError("layout must list stream types in file order, e.g. video,audio")
    indices = _picture_options(pixel_frames, region, pixel_tolerance, reference)
    interval, drift = _audio_options(
        samples,
        silence,
        reference,
        audio_channel,
        audio_interval,
        sample_tolerance,
        max_audio_drift,
    )
    check_audio = samples or silence or drift is not None

    report = VerifyReport(str(path))
    streams = {}
    for role, file in (("output", path), ("reference", reference)):
        if file is None:
            continue
        try:
            streams[role] = probe_info(Path(file).absolute()).raw["streams"]
        except (OSError, RuntimeError, ValueError, KeyError, ZeroDivisionError) as exc:
            report._fail(
                "probe_failed", role, str(exc), "readable media", "Check the file with ffprobe."
            )
            if role == "output":
                return report
            reference = None
    output_types = [s.get("codec_type", "unknown") for s in streams["output"]]
    if layout is not None:
        report.actual["layout"] = output_types
        if output_types != list(layout):
            report._fail(
                "layout",
                "output.streams",
                output_types,
                list(layout),
                "Check stream mapping and order.",
            )

    # Allow audio-only renders and a metadata-only layout assertion. A bare
    # verify or a video expectation still requires the selected video stream.
    audio_only_pair = samples and not any(
        s.get("codec_type") == "video" for tracks in streams.values() for s in tracks
    )
    needs_video = (
        (layout is None and not check_audio)
        or frames is not None
        or bool(times)
        or bool(indices)
        or (reference is not None and not audio_only_pair)
    )
    pictures = dict.fromkeys(indices) if indices else None
    _timing(
        report,
        path,
        streams,
        reference,
        frames,
        times,
        tol,
        timestamps,
        video_stream if needs_video else None,
        audio_stream,
        pictures,
    )

    if pictures is not None and not any(
        e["code"] in {"missing_stream", "probe_failed", "pixel_format", "empty_stream"}
        for e in report.errors
    ):
        from ffmpeg_sdk._verify_pixels import check_pixels

        try:
            check_pixels(
                report,
                path,
                reference,
                video_stream,
                indices,
                region,
                pixel_tolerance,
                _stream(streams["output"], "video", video_stream),
                _stream(streams["reference"], "video", video_stream),
                {i: pts for i, pts in pictures.items() if i < report.actual["frames"]},
            )
        except (OSError, RuntimeError, ValueError, KeyError) as exc:
            report._fail(
                "decode_failed",
                f"output.v:{video_stream}",
                str(exc),
                "RGB24 frames",
                "Check FFmpeg video decoding.",
            )
    if check_audio and (not samples or reference is not None):
        from ffmpeg_sdk._verify_audio import verify_audio

        try:
            verify_audio(
                report,
                path,
                reference if samples else None,
                streams,
                audio_stream,
                audio_channel,
                interval,
                sample_tolerance,
                silence,
                drift,
            )
        except (OSError, RuntimeError, ValueError, KeyError, ZeroDivisionError) as exc:
            report._fail(
                "decode_failed",
                f"output.a:{audio_stream}",
                str(exc),
                "decoded audio",
                "Check FFmpeg audio decoding.",
            )
    return report


def assert_output(path: str | Path, **kwargs: Any) -> VerifyReport:
    """Return the passing report or raise VerificationError carrying the report."""
    report = verify_output(path, **kwargs)
    report.raise_for_error()
    return report
