"""On-demand previews of trusted local video inputs for the terminal."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from fractions import Fraction
from pathlib import Path

from ffmpeg_sdk.pipeline import Pipeline
from ffmpeg_sdk.probe import is_local_file_url
from ffmpeg_sdk.timeline import Track

_RAMP = " .:-=+*#%@"
_TIMEOUT = 8


async def _decode(*args: str, timeout: int | None = None) -> bytes:
    try:
        process = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError as exc:
        raise ValueError("Cannot start FFmpeg for the preview") from exc
    try:
        data, _ = await asyncio.wait_for(
            process.communicate(), timeout if timeout is not None else _TIMEOUT
        )
    except asyncio.TimeoutError as exc:
        raise ValueError("Preview timed out") from exc
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            # A cancelled index scan can leave a full stdout pipe. On asyncio
            # the transport may wait for this pipe before completing wait().
            if process.stdout is not None:
                await process.stdout.read()
            await process.wait()
    if process.returncode:
        raise ValueError("Could not decode preview. Check the inputs and filters")
    return data


def _fit(width: int, height: int) -> tuple[int, int, str]:
    # Terminal cells are about twice as tall as they are wide.
    w, h = min(width, 200), min(height, 100)
    if w < 1 or h < 1:
        raise ValueError("Not enough room for a preview")
    filters = (
        f"scale=w='max(1,min({w},round({h}*dar*2)))':"
        f"h='max(1,min({h},round({w}/dar/2)))':flags=area,"
        f"setsar=1,format=gray,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2"
    )
    return w, h, filters


def _rows(data: bytes, w: int, h: int) -> list[str]:
    if len(data) != w * h:
        raise ValueError("Could not decode a video frame at this time")
    pixels = "".join(_RAMP[value * len(_RAMP) // 256] for value in data)
    return [pixels[i : i + w] for i in range(0, len(pixels), w)]


async def preview(
    pipe: Pipeline, track: Track, at: Fraction, width: int, height: int
) -> tuple[str, list[str]]:
    """Sample the first active source without executing user filters or output options."""
    if track.media != "video":
        raise ValueError("Select a video track to preview")
    clip = next((c for c in track.clips if c.media == "video" and c.active(at)), None)
    if clip is None:
        if track.warning:
            raise ValueError(f"Preview unavailable: {track.warning}")
        raise ValueError("No active video at this time")
    source = next((i for i in pipe.to_ir()["inputs"] if i["id"] == clip.input_id), None)
    if not source or source["url"] != clip.path:
        raise ValueError("Preview input no longer matches this pipeline")
    path = Path(clip.path).absolute()
    try:
        if (
            source.get("format") == "lavfi"
            or not is_local_file_url(clip.path)
            or not path.is_file()
        ):
            raise ValueError("Preview requires an existing local file")
    except OSError as exc:
        raise ValueError("Cannot access preview input") from exc

    w, h, fit = _fit(width, height)
    seek = round(clip.source_time(at) * 1_000_000)
    if not 0 <= seek < 2**63:
        raise ValueError("Source time is outside the preview range")

    # Keep preroll and round PTS upwards so the sample at zero uses the last
    # frame at or before the seek point.
    filters = "fps=1:start_time=0:round=up," + fit
    data = await _decode(
        "-protocol_whitelist",
        "file",
        "-ss",
        f"{seek}us",
        "-noaccurate_seek",
        "-i",
        str(path),
        "-map",
        f"0:v:{clip.index}",
        "-vf",
        filters,
        "-frames:v",
        "1",
        "-threads:v",
        "1",
        "-f",
        "rawvideo",
        "pipe:1",
    )
    name = "".join(c if c.isprintable() else "?" for c in path.name)
    caption = f"Source (unfiltered)  v:{clip.index}  {seek / 1_000_000:.3f}s  {name}"
    return caption, _rows(data, w, h)
