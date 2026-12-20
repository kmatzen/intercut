"""Compare decoded PCM and the presentation clock without resampling."""

from __future__ import annotations

import math
import struct
from contextlib import ExitStack, closing
from fractions import Fraction
from pathlib import Path

from ffmpeg_sdk._verify_decode import _records, decode


def _pcm(stack, path, selector, start, end):
    # Index samples independently of PTS gaps. FFmpeg preserves the input rate
    # and channel count. f64le covers integer PCM up to 32 bits without rounding.
    trim = f"atrim=start_sample={start}"
    if end is not None:
        trim += f":end_sample={end}"
    args = ["-af", trim, "-f", "f64le"]
    return stack.enter_context(decode(path, selector, args))


def _compare(report, output, ref, location, channels, channel, start, count, time, rate, tolerance):
    length = count * channels * 8
    actual = output.read(length)
    expected = ref.read(length) if ref else bytes(length)
    common = min(len(actual), len(expected)) // (channels * 8)
    for i in range(channel or 0, common * channels, channels if channel is not None else 1):
        value = struct.unpack_from("<d", actual, i * 8)[0]
        wanted = struct.unpack_from("<d", expected, i * 8)[0]
        if not abs(value - wanted) <= tolerance:
            sample, ch = divmod(i, channels)
            report._fail(
                "samples" if ref else "silence",
                f"{location}.sample[{start + sample}].channel[{ch}]",
                value if math.isfinite(value) else str(value),
                wanted if math.isfinite(wanted) else str(wanted),
                f"Check the mix and channel mapping. Allowed absolute error is {tolerance}.",
                time=time + Fraction(sample, rate),
            )
            return False
    if common < count:
        # Report the first absent sample, after checking the matching prefix.
        index = start + common
        report._fail(
            "sample_count",
            f"{location}.sample[{index}]",
            index if len(actual) < length else f"> {index}",
            index if len(expected) < length else f"> {index}",
            "Check the reference and output lengths.",
            time=time + Fraction(common, rate),
        )
        return False
    return True


def verify_audio(
    report, path, reference, streams, ordinal, channel, interval, tolerance, silence, drift
):
    selector = f"a:{ordinal}"
    location = f"output.{selector}"
    for role in ("output", "reference") if reference is not None else ("output",):
        tracks = [s for s in streams[role] if s.get("codec_type") == "audio"]
        if ordinal >= len(tracks):
            report._fail(
                "missing_stream",
                f"{role}.{selector}",
                len(tracks),
                f">= {ordinal + 1} audio streams",
                "Check the audio stream ordinal.",
            )
            return
        track = tracks[ordinal]
        spec = (int(track["sample_rate"]), track["channels"])
        if role == "output":
            rate, channels = spec
            scale = Fraction(track["time_base"])
        elif spec != (rate, channels):
            report._fail(
                "audio_format",
                location,
                [rate, channels],
                list(spec),
                "Compare audio with the same sample rate and channel count.",
            )
            return
    if channel is not None and channel >= channels:
        report._fail(
            "missing_channel",
            location,
            channels,
            f">= {channel + 1} channels",
            "Check the zero-based channel index.",
        )
        return

    start, end = (0, None) if interval is None else (math.ceil(t * rate) for t in interval)
    if end == start:
        report._fail("audio_interval", location, 0, "at least one sample", "Widen the interval.")
        return
    with ExitStack() as stack:
        output = (
            _pcm(stack, path, selector, start, end) if silence or reference is not None else None
        )
        ref = _pcm(stack, reference, selector, start, end) if reference is not None else None
        rows = _records(Path(path).absolute(), selector, False, ",nb_samples,channels")
        position = checked = 0
        peak = Fraction(0)
        for _, row in stack.enter_context(closing(rows)):
            count = int(row["nb_samples"])
            if int(row["channels"]) != channels or count <= 0:
                raise RuntimeError("Expected stable channels and positive audio frame sizes")
            raw = row.get("pts", "N/A")
            pts = None if raw == "N/A" else int(raw) * scale
            if not position:
                origin = pts
            first = max(position, start)
            stop = position + count
            last = min(stop, end) if end is not None else stop
            if first < last:
                if pts is None or (drift is not None and origin is None):
                    report._fail(
                        "missing_pts",
                        f"{location}.sample[{first}]",
                        None,
                        "audio PTS",
                        "Use a timestamped audio stream.",
                    )
                    return
                time = pts + Fraction(first - position, rate)
                if drift is not None:
                    error = abs(pts - origin - Fraction(position, rate))
                    if error > drift:
                        report._fail(
                            "audio_drift",
                            f"{location}.sample[{first}].pts",
                            str(error),
                            str(drift),
                            "Check gaps, overlaps and time-base rounding.",
                            time=time,
                        )
                        return
                    peak = max(peak, error)
                if output and not _compare(
                    report,
                    output,
                    ref,
                    location,
                    channels,
                    channel,
                    first,
                    last - first,
                    time,
                    rate,
                    tolerance,
                ):
                    return
                checked += last - first
            position = stop
            if end is not None and stop >= end:
                break

        if not checked or (end is not None and position < end):
            report._fail(
                "audio_interval",
                location,
                checked,
                end - start if end is not None else "at least one sample",
                "Choose an interval inside the decoded audio.",
            )
            return
        if output and output.read(1):
            raise RuntimeError("Decoded PCM exceeds the probed audio frame lengths")
        if ref and ref.read(1):
            report._fail(
                "sample_count",
                f"{location}.sample[{start + checked}]",
                start + checked,
                f"> {start + checked}",
                "Check the reference and output lengths.",
                time=pts + Fraction(count, rate),
            )
            return
    report.actual["samples"] = checked
    if drift is not None:
        report.actual["max_audio_drift"] = str(peak)
