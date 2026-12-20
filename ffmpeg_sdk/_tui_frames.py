"""Read the selected video pad in presentation order, before encoding or muxing."""

from __future__ import annotations

import asyncio
from fractions import Fraction

from ffmpeg_sdk._tui_graph import video_args
from ffmpeg_sdk._tui_preview import _decode, _fit, _rows
from ffmpeg_sdk.pipeline import Pipeline
from ffmpeg_sdk.timeline import Track

# Keep even an unbounded graph from filling memory. Refuse a partial index.
_MAX_FRAMES = 250_000
_TIMEOUT = 60
_CLOCK = ("-fps_mode:v", "passthrough", "-enc_time_base:v", "filter")


async def index_frames(pipe: Pipeline, track: Track) -> tuple[Fraction, ...]:
    """Collect the filter's integer PTS and time base without storing any pixels."""
    data = await _decode(
        *video_args(pipe, track),
        *_CLOCK,
        "-stats_enc_pre",
        "pipe:1",
        "-stats_enc_pre_fmt",
        "{n} {pts} {tb}",
        "-frames:v",
        str(_MAX_FRAMES + 1),
        "-c:v",
        "wrapped_avframe",
        "-f",
        "null",
        "-",
        timeout=_TIMEOUT,
    )
    if not data:
        raise ValueError("No video frames available on this track")
    times = []
    for i, row in enumerate(data.splitlines()):
        if i >= _MAX_FRAMES:
            raise ValueError(f"Over {_MAX_FRAMES:,} frames. Trim the edit to inspect it")
        if i % 1024 == 0:
            await asyncio.sleep(0)
        try:
            number, pts, scale = row.split()
            time_base = Fraction(scale.decode("ascii"))
            if int(number) != i or time_base <= 0 or int(pts) == -(1 << 63):
                raise ValueError
            stamp = int(pts) * time_base
        except (ValueError, ZeroDivisionError) as exc:
            raise ValueError(f"Missing or invalid timestamp for frame {i}") from exc
        if times and stamp <= times[-1]:
            raise ValueError(f"Repeated or decreasing presentation time at frame {i}")
        times.append(stamp)
    return tuple(times)


async def composite(pipe: Pipeline, track: Track, index: int, width: int, height: int) -> list[str]:
    """Decode through the same filters and select by ordinal, including preroll."""
    if not 0 <= index < _MAX_FRAMES:
        raise ValueError("Frame number outside preview range")
    w, h, fit = _fit(width, height)
    filters = rf"select=eq(n\,{index}),{fit}"
    data = await _decode(
        *video_args(pipe, track, filters),
        *_CLOCK,
        "-frames:v",
        "1",
        "-threads:v",
        "1",
        "-f",
        "rawvideo",
        "pipe:1",
        timeout=_TIMEOUT,
    )
    return _rows(data, w, h)
