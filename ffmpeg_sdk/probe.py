"""Input-aware media probing and pre-flight validation against real input files.

Complements static surface validation (`tools/validate_surface.py`) and live `libav*`
pipeline shape checks (`runtime/preflight.py`) by probing actual input media files with
`ffprobe -of json`:

- Missing local files are caught before encoding starts.
- Out-of-range stream selectors (`-map 0:a:3` on a 1-audio file) are caught with the real
  track count.
- Silent inputs (video-only MP4s) referenced by audio graph nodes or audio output streams
  are rejected up front instead of failing mid-run.
- Input seeks past the file's real duration are caught before producing empty outputs.
- Exposes normalized `MediaInfo` for live metadata properties on `.ff` `Clip` values
  (`main.duration`, `main.size`, `main.width`, `main.height`, `main.fps`, `main.has_audio`,
  `main.has_video`, `main.audio_tracks`, `main.video_tracks`).
"""

from __future__ import annotations

import dataclasses
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from ffmpeg_sdk._diagnostics import diagnostic


@dataclasses.dataclass(frozen=True)
class MediaInfo:
    path: str
    duration: float | None
    width: int | None
    height: int | None
    fps: float | None
    video_tracks: int
    audio_tracks: int
    subtitle_tracks: int
    data_tracks: int
    total_streams: int
    raw: dict[str, Any]

    @property
    def has_video(self) -> bool:
        return self.video_tracks > 0

    @property
    def has_audio(self) -> bool:
        return self.audio_tracks > 0

    def count_for(self, media: str) -> int:
        return {
            "video": self.video_tracks,
            "audio": self.audio_tracks,
            "subtitle": self.subtitle_tracks,
            "data": self.data_tracks,
        }.get(media, 0)


_TIME_UNIT_RE = re.compile(r"^(\d+(?:\.\d+)?)(ms|s|m|h)$")
_TIMECODE_RE = re.compile(r"^(\d+):(\d{2}):(\d{2}(?:\.\d+)?)$")


def parse_seconds(val: Any) -> float | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    if not isinstance(val, str):
        return None
    s = val.strip()
    m = _TIMECODE_RE.match(s)
    if m:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    m = _TIME_UNIT_RE.match(s)
    if m:
        mult = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}[m.group(2)]
        return float(m.group(1)) * mult
    try:
        return float(s)
    except ValueError:
        return None


def _parse_rate(rate_str: str | None) -> float | None:
    if not rate_str or rate_str == "0/0":
        return None
    if "/" in rate_str:
        num, den = rate_str.split("/", 1)
        try:
            n, d = float(num), float(den)
            return round(n / d, 4) if d > 0 else None
        except ValueError:
            return None
    try:
        return float(rate_str)
    except ValueError:
        return None


def is_local_file_url(url: str) -> bool:
    return bool(
        url and url != "-" and "://" not in url and not url.startswith("pipe:") and "%" not in url
    )


def probe_info(path: str | Path, *, ffprobe: str = "ffprobe") -> MediaInfo:
    """Probe one media file with `ffprobe` and return a structured `MediaInfo`."""
    p = Path(path)
    res = subprocess.run(_probe_args(p, ffprobe), capture_output=True, text=True, check=False)
    return _probe_result(p, res)


def _probe_args(p: Path, ffprobe: str = "ffprobe") -> list[str]:
    return [ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(p)]


def _probe_result(p: Path, res: subprocess.CompletedProcess) -> MediaInfo:
    if res.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {p}: {res.stderr.strip()}")
    data = json.loads(res.stdout)
    streams = data.get("streams") or []
    fmt = data.get("format") or {}

    v_streams = [s for s in streams if s.get("codec_type") == "video"]
    a_streams = [s for s in streams if s.get("codec_type") == "audio"]
    s_streams = [s for s in streams if s.get("codec_type") == "subtitle"]
    d_streams = [s for s in streams if s.get("codec_type") == "data"]

    dur_raw = fmt.get("duration")
    if dur_raw is None and v_streams:
        dur_raw = v_streams[0].get("duration")
    if dur_raw is None and a_streams:
        dur_raw = a_streams[0].get("duration")
    duration = float(dur_raw) if dur_raw not in (None, "N/A") else None

    width = int(v_streams[0]["width"]) if v_streams and v_streams[0].get("width") else None
    height = int(v_streams[0]["height"]) if v_streams and v_streams[0].get("height") else None
    fps = None
    if v_streams:
        fps = _parse_rate(v_streams[0].get("avg_frame_rate")) or _parse_rate(
            v_streams[0].get("r_frame_rate")
        )

    return MediaInfo(
        path=str(p),
        duration=duration,
        width=width,
        height=height,
        fps=fps,
        video_tracks=len(v_streams),
        audio_tracks=len(a_streams),
        subtitle_tracks=len(s_streams),
        data_tracks=len(d_streams),
        total_streams=len(streams),
        raw=data,
    )


def _input_error(errors, diagnostics, code, where, reason, hint, actual, expected):
    message = f"{where}: {reason}"
    errors.append(message)
    if diagnostics is not None:
        diagnostics.append(diagnostic(code, "input", where, message, hint, actual, expected))


def _probe_error(errors, diagnostics, fid, path, exc):
    _input_error(
        errors,
        diagnostics,
        "probe_failed",
        f"inputs[{fid}]",
        str(exc),
        "Check the file with ffprobe and replace unreadable media before retrying.",
        str(path),
        "readable media",
    )


def _check_selector(
    where: str,
    sel: dict[str, Any],
    probed: dict[str, MediaInfo],
    errors: list[str],
    diagnostics: list[dict] | None,
) -> None:
    fid = sel.get("file", "in0")
    info = probed.get(fid)
    if info is None:
        return
    kind = sel.get("kind", "all")
    if kind == "media":
        media = sel.get("media", "video")
        idx = int(sel.get("index", 0))
        have = info.count_for(media)
        label = f"{media} track"
    elif kind in ("index", "stream_index"):
        idx = int(sel.get("index", 0))
        have = info.total_streams
        label = "stream"
    else:
        return
    if idx >= have:
        hint = (
            f"Select index 0 through {have - 1} for {label}s on {fid}."
            if have
            else f"Use an input that has {label}s or omit this mapping if optional."
        )
        _input_error(
            errors,
            diagnostics,
            "stream_unavailable",
            where,
            f"selects {label} #{idx} from {fid} ({info.path}), which has {have} {label}(s)",
            hint,
            idx,
            {"index_min": 0, "index_exclusive_max": have},
        )


def check_inputs(
    ir: dict[str, Any],
    *,
    ffprobe: str = "ffprobe",
    require_exists: bool = True,
    diagnostics: list[dict] | None = None,
) -> tuple[list[str], dict[str, MediaInfo]]:
    """Validate an IR pipeline against the real input files on disk.

    Returns `(errors, probed_by_input_id)`. Non-local URLs (e.g. `udp://`, `http://`,
    `pipe:`, `lavfi`, `%04d`) are skipped cleanly. If supplied, `diagnostics` receives structured
    errors in the same order as the messages.
    """
    errors: list[str] = []
    probed: dict[str, MediaInfo] = {}

    for fid, p in _local_inputs(ir, errors, require_exists, diagnostics):
        try:
            info = probe_info(p, ffprobe=ffprobe)
        except RuntimeError as exc:
            _probe_error(errors, diagnostics, fid, p, exc)
            continue
        probed[fid] = info

    _check_streams(ir, probed, errors, diagnostics)
    return errors, probed


def _local_inputs(ir, errors, require_exists=True, diagnostics=None):
    for inp in ir.get("inputs", []):
        fid = inp.get("id", "in0")
        url = inp.get("url", "")
        fmt = inp.get("format", "")
        if fmt in ("lavfi", "avfoundation", "concat") or not is_local_file_url(url):
            continue
        p = Path(url)
        if not p.exists():
            if require_exists:
                _input_error(
                    errors,
                    diagnostics,
                    "input_missing",
                    f"inputs[{fid}]",
                    f"file not found: {url}",
                    "Check the input path relative to the calling directory.",
                    url,
                    "existing file",
                )
            continue
        yield fid, p


def _check_streams(ir, probed, errors, diagnostics=None):
    for inp in ir.get("inputs", []):
        fid = inp.get("id", "in0")
        info = probed.get(fid)
        if info is None:
            continue
        sk = inp.get("seek") or {}
        if "at" in sk and info.duration is not None:
            seek_s = parse_seconds(sk["at"])
            if seek_s is not None and seek_s >= info.duration:
                _input_error(
                    errors,
                    diagnostics,
                    "seek_out_of_range",
                    f"inputs[{fid}].seek.at",
                    f"seeks to {seek_s:g}s, past input duration ({info.duration:.2f}s) of {info.path}",
                    "Move the input seek before the end of the file.",
                    seek_s,
                    {"seconds_exclusive_max": info.duration},
                )

    for g in ir.get("graphs", []):
        gid = g.get("id", "g0")
        for node in g.get("nodes", []):
            if node.get("kind") == "decode" and node.get("select"):
                _check_selector(
                    f"graph {gid}/{node.get('id', '?')}",
                    node["select"],
                    probed,
                    errors,
                    diagnostics,
                )

    for oi, out in enumerate(ir.get("outputs", [])):
        pol = out.get("media_policies") or {}
        for mi, m in enumerate(out.get("mappings", [])):
            if m.get("negate"):
                continue
            if m.get("select"):
                _check_selector(
                    f"outputs[{oi}].mappings[{mi}]", m["select"], probed, errors, diagnostics
                )
        for si, st in enumerate(out.get("streams", [])):
            src = st.get("source") or {}
            sel = src.get("select")
            if not sel:
                continue
            media = sel.get("media") if sel.get("kind") == "media" else st.get("media")
            if media and pol.get(media) == "disable":
                continue
            _check_selector(f"outputs[{oi}].streams[{si}]", sel, probed, errors, diagnostics)
