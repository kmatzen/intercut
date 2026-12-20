"""High-level helper verbs that emit Pipeline IR.

Every verb is a thin macro over the same Pipeline IR: nothing lives only in a verb,
and every verb returns a `Pipeline` whose `.to_ir()` and `.to_shell()` expose the exact
pipeline that will be validated and run.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ffmpeg_sdk.pipeline import Pipeline


def _base_ir(
    *,
    source: str,
    inputs: list[dict[str, Any]],
    outputs: list[dict[str, Any]],
    graphs: list[dict[str, Any]] | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    ir: dict[str, Any] = {
        "ir_version": "1.0.0",
        "generator": {
            "name": "intercut",
            "version": "0.4.2",
            "source": source,
        },
        "inputs": inputs,
        "outputs": outputs,
    }
    if graphs:
        ir["graphs"] = graphs
    if title:
        ir["title"] = title
    return ir


def _linear_video_graph(
    graph_id: str,
    input_id: str,
    chain: list[tuple[str, dict[str, Any], list[str]]],
    pad_name: str = "v0",
) -> dict[str, Any]:
    nodes: list[dict[str, Any]] = [
        {
            "kind": "decode",
            "id": "d0",
            "input": input_id,
            "select": {"kind": "media", "file": input_id, "media": "video", "index": 0},
        }
    ]
    links: list[dict[str, Any]] = []
    prev = "d0"
    for idx, (filt, opts, positional) in enumerate(chain):
        nid = f"n0_{idx}"
        node: dict[str, Any] = {"kind": "filter", "id": nid, "filter": filt}
        if opts:
            node["options"] = {k: str(v) for k, v in opts.items()}
        if positional:
            node["spelling"] = {"positional": list(positional)}
        nodes.append(node)
        links.append(
            {
                "from": {"node": prev, "pad": 0, "media": "video"},
                "to": {"node": nid, "pad": 0, "media": "video"},
            }
        )
        prev = nid
    nodes.append({"kind": "label", "id": "l0", "media": "video", "as": pad_name})
    links.append(
        {
            "from": {"node": prev, "pad": 0, "media": "video"},
            "to": {"node": "l0", "pad": 0, "media": "video"},
        }
    )
    return {
        "id": graph_id,
        "nodes": nodes,
        "links": links,
        "spelling": {"per_stream": True},
    }


def transcode(
    src: str | Path,
    dst: str | Path,
    *,
    video_codec: str = "libx264",
    audio_codec: str | None = "aac",
    crf: float | None = 23,
    video_bitrate: str | None = None,
    audio_bitrate: str | None = "192k",
    preset: str | None = None,
    pix_fmt: str | None = "yuv420p",
    scale: tuple[int, int] | None = None,
    fps: float | None = None,
    two_pass: bool = False,
    faststart: bool = False,
    video_options: dict[str, Any] | None = None,
    audio_options: dict[str, Any] | None = None,
    muxer_options: dict[str, Any] | None = None,
    format: str | None = None,
    overwrite: bool = False,
) -> Pipeline:
    """Transcode a media file with typed video/audio settings and optional scaling/fps filters."""
    filter_chain: list[tuple[str, dict[str, Any], list[str]]] = []
    if fps is not None:
        filter_chain.append(("fps", {"fps": fps}, ["fps"]))
    if scale is not None:
        w, h = scale
        filter_chain.append(("scale", {"w": w, "h": h}, ["w", "h"]))

    graphs: list[dict[str, Any]] = []
    if filter_chain:
        graphs.append(_linear_video_graph("g0", "in0", filter_chain, "v0"))
        v_source: dict[str, Any] = {"graph": "g0", "pad": "v0"}
    else:
        v_source = {"select": {"kind": "media", "file": "in0", "media": "video"}}

    v_stream: dict[str, Any] = {
        "media": "video",
        "source": v_source,
        "codec": video_codec,
    }
    if pix_fmt and video_codec != "copy":
        v_stream["pix_fmt"] = pix_fmt

    rc: dict[str, Any] = {}
    if video_codec != "copy":
        if video_bitrate is not None:
            rc["mode"] = "abr"
            rc["bitrate"] = video_bitrate
        elif crf is not None:
            rc["mode"] = "crf"
            rc["crf"] = crf
        if two_pass:
            rc["two_pass"] = {"passes": 2}
    if rc:
        v_stream["rc"] = rc

    v_opts: dict[str, Any] = dict(video_options or {})
    if preset is not None and video_codec != "copy":
        v_opts.setdefault("preset", preset)
    if v_opts:
        v_stream["options"] = v_opts

    streams: list[dict[str, Any]] = [v_stream]
    media_policies: dict[str, str] = {}

    if audio_codec is None:
        media_policies["audio"] = "disable"
    else:
        a_stream: dict[str, Any] = {
            "media": "audio",
            "source": {"select": {"kind": "media", "file": "in0", "media": "audio"}},
            "codec": audio_codec,
        }
        if audio_codec != "copy" and audio_bitrate is not None:
            a_stream["rc"] = {"mode": "abr", "bitrate": audio_bitrate}
        if audio_options:
            a_stream["options"] = dict(audio_options)
        streams.append(a_stream)

    output: dict[str, Any] = {
        "id": "out0",
        "url": str(dst),
        "on_exists": "overwrite" if overwrite else "fail",
        "streams": streams,
    }
    if media_policies:
        output["media_policies"] = media_policies
    out_opts: dict[str, Any] = dict(muxer_options or {})
    if faststart:
        out_opts["movflags"] = "+faststart"
    if out_opts:
        output["options"] = out_opts
    if format:
        output["format"] = format

    return Pipeline(
        _base_ir(
            source="verb:transcode",
            inputs=[{"id": "in0", "url": str(src)}],
            outputs=[output],
            graphs=graphs or None,
        )
    )


def clip(
    src: str | Path,
    dst: str | Path,
    *,
    start: str | float | None = None,
    duration: str | float | None = None,
    end: str | float | None = None,
    exact: bool = True,
    video_codec: str | None = None,
    audio_codec: str | None = None,
    crf: float | None = 20,
    overwrite: bool = False,
) -> Pipeline:
    """Cut a segment from a media file.

    With `exact=True` (default), re-encodes so cuts are frame-accurate (defaults to libx264/aac).
    With `exact=False`, uses input-side keyframe seek and stream copy (`-c copy`).
    """
    if duration is not None and end is not None:
        raise ValueError("Specify either `duration` or `end`, not both.")

    inp: dict[str, Any] = {"id": "in0", "url": str(src)}
    out: dict[str, Any] = {
        "id": "out0",
        "url": str(dst),
        "on_exists": "overwrite" if overwrite else "fail",
    }

    seek: dict[str, Any] = {}
    if start is not None:
        seek["at"] = str(start)
        seek["mode"] = "output" if exact else "input"
    if duration is not None:
        seek["duration"] = str(duration)
    if end is not None:
        seek["to"] = str(end)

    if seek:
        if exact:
            out["seek"] = seek
        else:
            inp["seek"] = seek

    if not exact and video_codec is None and audio_codec is None:
        out["codec_default"] = "copy"
    else:
        v_codec = video_codec or "libx264"
        a_codec = audio_codec if audio_codec is not None else "aac"
        v_stream: dict[str, Any] = {
            "media": "video",
            "source": {"select": {"kind": "media", "file": "in0", "media": "video"}},
            "codec": v_codec,
        }
        if v_codec != "copy" and crf is not None:
            v_stream["rc"] = {"mode": "crf", "crf": crf}
        a_stream: dict[str, Any] = {
            "media": "audio",
            "source": {"select": {"kind": "media", "file": "in0", "media": "audio"}},
            "codec": a_codec,
        }
        out["streams"] = [v_stream, a_stream]

    return Pipeline(_base_ir(source="verb:clip", inputs=[inp], outputs=[out]))


def remux(
    src: str | Path,
    dst: str | Path,
    *,
    faststart: bool = False,
    strip_metadata: bool = False,
    format: str | None = None,
    overwrite: bool = False,
) -> Pipeline:
    """Losslessly copy all streams into a new container (`-c copy`)."""
    out: dict[str, Any] = {
        "id": "out0",
        "url": str(dst),
        "on_exists": "overwrite" if overwrite else "fail",
        "codec_default": "copy",
    }
    if faststart:
        out["options"] = {"movflags": "+faststart"}
    if strip_metadata:
        out["metadata_strip"] = True
    if format:
        out["format"] = format
    return Pipeline(
        _base_ir(
            source="verb:remux",
            inputs=[{"id": "in0", "url": str(src)}],
            outputs=[out],
        )
    )


def extract_frames(
    src: str | Path,
    dst_pattern: str | Path,
    *,
    fps: float | None = None,
    scale: tuple[int, int] | None = None,
    start: str | float | None = None,
    duration: str | float | None = None,
    max_frames: int | None = None,
    overwrite: bool = False,
) -> Pipeline:
    """Extract video frames to an image sequence pattern such as `frames/frame_%04d.png`."""
    chain: list[tuple[str, dict[str, Any], list[str]]] = []
    if fps is not None:
        chain.append(("fps", {"fps": fps}, ["fps"]))
    if scale is not None:
        w, h = scale
        chain.append(("scale", {"w": w, "h": h}, ["w", "h"]))

    graphs: list[dict[str, Any]] = []
    if chain:
        graphs.append(_linear_video_graph("g0", "in0", chain, "v0"))
        source: dict[str, Any] = {"graph": "g0", "pad": "v0"}
    else:
        source = {"select": {"kind": "media", "file": "in0", "media": "video"}}

    v_stream: dict[str, Any] = {"media": "video", "source": source}
    if max_frames is not None:
        v_stream["frames"] = max_frames

    inp: dict[str, Any] = {"id": "in0", "url": str(src)}
    if start is not None or duration is not None:
        sk: dict[str, Any] = {}
        if start is not None:
            sk["at"] = str(start)
            sk["mode"] = "input"
        if duration is not None:
            sk["duration"] = str(duration)
        inp["seek"] = sk

    out: dict[str, Any] = {
        "id": "out0",
        "url": str(dst_pattern),
        "on_exists": "overwrite" if overwrite else "fail",
        "media_policies": {"audio": "disable"},
        "streams": [v_stream],
    }
    return Pipeline(
        _base_ir(
            source="verb:extract_frames",
            inputs=[inp],
            outputs=[out],
            graphs=graphs or None,
        )
    )


def thumbnail(
    src: str | Path,
    dst: str | Path,
    *,
    at: str | float = "00:00:01",
    width: int | None = None,
    height: int = -2,
    overwrite: bool = False,
) -> Pipeline:
    """Extract a single thumbnail image at timestamp `at`."""
    scale = (width, height) if width is not None else None
    return extract_frames(
        src,
        dst,
        scale=scale,
        start=at,
        max_frames=1,
        overwrite=overwrite,
    )
