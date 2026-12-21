"""Composable DAG builder for deeply nested ffmpeg filtergraphs and multi-output pipelines.

Author complex pipelines as ordinary Python functions (`Stream -> Stream`) with zero manual
`[pad]` label management and automatic `split`/`asplit` insertion whenever a stream is
consumed more than once:

    def pip_with_border(bg, fg, *, width=320):
        inset = fg.scale(width, -2).filter("pad", "iw+4", "ih+4", 2, 2, color="white")
        return bg.overlay(inset, x="W-w-16", y=16)

    g = ffmpeg_sdk.Graph()
    main = g.input("main.mp4")
    cam = g.input("cam.mp4")
    comp = pip_with_border(main.video, cam.video)
    g.output("hd.mp4", video=comp, audio=main.audio)
    g.output("preview.mp4", video=comp.scale(640, 360), audio=main.audio)  # auto-splits!
    pipe = g.to_pipeline()
    pipe.check()
    receipt = pipe.run()
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ffmpeg_sdk._engine import bind_engine_paths, ensure_surface
from ffmpeg_sdk.pipeline import Pipeline


def _bind_filter_args(
    name: str, args: tuple[Any, ...], kwargs: dict[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    """Bind positional args via the probed build surface's AVOption offset order.

    Falls back cleanly when `name` is unknown so `Pipeline.check()` reports the unknown
    filter with close-match suggestions instead of failing during graph construction.
    """
    ensure_surface()
    bind_engine_paths()
    import filters  # type: ignore[import-not-found]

    options: dict[str, Any] = {}
    positional: list[str] = []
    if args:
        try:
            sh = filters.shard(name)
            slot_names = [k for k, _ in filters.slots(sh["options"])]
        except filters.FilterGap:
            slot_names = []
        for idx, val in enumerate(args):
            if idx < len(slot_names):
                key = slot_names[idx]
                options[key] = _scalar(val)
                positional.append(key)
            else:
                options[f"arg{idx}"] = _scalar(val)
    for k, v in kwargs.items():
        if v is None:
            continue
        options[k] = _scalar(v)
    return options, positional


def _scalar(v: Any) -> str | int | float | bool:
    if isinstance(v, (bool, int, float, str)):
        return v
    return str(v)


def _media_letter(media: str) -> str:
    return {"video": "v", "audio": "a", "subtitle": "s", "data": "d"}[media]


@dataclasses.dataclass
class _NodeSpec:
    kind: str  # decode | filter | convert | raw_filter | external_*
    id: str
    media: str  # default output media type
    inputs: list[Stream] = dataclasses.field(default_factory=list)
    output_media: list[str] = dataclasses.field(default_factory=list)
    payload: dict[str, Any] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class _OutputSpec:
    url: str
    streams: list[dict[str, Any]]
    format: str | None = None
    options: dict[str, Any] = dataclasses.field(default_factory=dict)
    metadata: list[dict[str, str]] = dataclasses.field(default_factory=list)
    metadata_strip: bool = False
    shortest: bool = False
    overwrite: bool = False
    seek: dict[str, Any] | None = None
    raw: list[str] = dataclasses.field(default_factory=list)


def _has_output_timing(output: _OutputSpec, entry: dict[str, Any]) -> bool:
    """Avoid conflicting with a caller-selected output clock or frame rate."""
    timing = {"r", "fpsmax", "fps_mode", "vsync", "enc_time_base", "time_base"}
    keys = [*output.options, *(entry.get("options") or {})]
    keys.extend(token[1:] for token in output.raw if token.startswith("-"))
    return any(key.partition(":")[0] in timing for key in keys)


class Stream:
    """A typed handle to one video or audio pad inside a `Graph`.

    A `Stream` can be passed to helper functions, chained with `.filter(...)`, combined
    with other `Stream`s via multi-input filters (`overlay`, `hstack`, `xstack`, `amix`,
    `concat`), and reused freely across multiple branches or outputs — `Graph.to_pipeline()`
    inserts `split` / `asplit` automatically whenever a pad has fan-out > 1.
    """

    def __init__(self, graph: Graph, node_id: str, pad_index: int, media: str):
        self.graph = graph
        self.node_id = node_id
        self.pad_index = pad_index
        self.media = media

    def _check_graph(self, *others: Stream) -> None:
        for s in others:
            if s.graph is not self.graph:
                raise ValueError("All streams combined in a filter must belong to the same Graph.")

    def filter(
        self,
        name: str,
        *args: Any,
        output_media: str | None = None,
        **kwargs: Any,
    ) -> Stream:
        """Apply any ffmpeg filter from the installed build to this stream."""
        return self.graph.apply(
            name,
            [self],
            *args,
            output_media=output_media or self.media,
            **kwargs,
        )

    def external_transform(self, name: str) -> Stream:
        """Pass each video sample through a named Python callback before encoding."""
        return self.graph._external("external_transform", name, self)

    def external_sink(self, name: str) -> None:
        """Observe samples in a Python callback without consuming a filter pad."""
        self.graph._external("external_sink", name, self)

    def opacity(self, curve):
        """Multiply the alpha channel by a Keyframes curve in local PTS seconds."""
        if self.media != "video":
            raise ValueError("Opacity requires video")
        return self.filter("format", pix_fmts="yuva444p").filter(
            "geq", lum="lum(X,Y)", cb="cb(X,Y)", cr="cr(X,Y)", a=curve
        )

    def raw_filter(
        self,
        source: str,
        *,
        extra_inputs: Sequence[Stream] = (),
        output_media: str | None = None,
    ) -> Stream:
        """Attach a verbatim ffmpeg filter fragment as a typed `raw_filter` escape-hatch node."""
        self._check_graph(*extra_inputs)
        return self.graph._add_raw_filter(
            source,
            [self, *extra_inputs],
            output_media=output_media or self.media,
        )

    def convert(
        self,
        *,
        pix_fmt: str | None = None,
        color_space: str | None = None,
        color_range: str | None = None,
        algorithm: str | None = None,
        frame_rate: str | float | None = None,
        size: tuple[int, int] | None = None,
        sample_fmt: str | None = None,
        sample_rate: int | None = None,
        channel_layout: str | None = None,
    ) -> Stream:
        """Insert an explicit `convert` IR node (pixel/sample format, color space, rate)."""
        payload: dict[str, Any] = {"media": self.media}
        if pix_fmt is not None:
            payload["pix_fmt"] = pix_fmt
        if color_space is not None:
            payload["color_space"] = color_space
        if color_range is not None:
            payload["color_range"] = color_range
        if algorithm is not None:
            payload["algorithm"] = algorithm
        if frame_rate is not None:
            payload["frame_rate"] = frame_rate
        if size is not None:
            payload["size"] = {"w": size[0], "h": size[1]}
        if sample_fmt is not None:
            payload["sample_fmt"] = sample_fmt
        if sample_rate is not None:
            payload["sample_rate"] = sample_rate
        if channel_layout is not None:
            payload["channel_layout"] = channel_layout
        return self.graph._add_convert(self, payload)

    def scale(self, w: int | str, h: int | str, **kwargs: Any) -> Stream:
        """Resize video via `scale` (`h=-2` preserves aspect ratio at even height)."""
        return self.filter("scale", w, h, **kwargs)

    def crop(
        self, w: int | str, h: int | str, x: int | str = 0, y: int | str = 0, **kwargs: Any
    ) -> Stream:
        return self.filter("crop", w, h, x, y, **kwargs)

    def pad(
        self,
        w: int | str,
        h: int | str,
        x: int | str = 0,
        y: int | str = 0,
        *,
        color: str | None = None,
        **kwargs: Any,
    ) -> Stream:
        kw = {**kwargs}
        if color is not None:
            kw["color"] = color
        return self.filter("pad", w, h, x, y, **kw)

    def fps(self, rate: float | str, **kwargs: Any) -> Stream:
        return self.filter("fps", rate, **kwargs)

    def trim(
        self,
        *,
        start: float | str | None = None,
        end: float | str | None = None,
        duration: float | str | None = None,
        reset_pts: bool = True,
    ) -> Stream:
        """Trim video or audio and (by default) reset presentation timestamps to zero."""
        kw: dict[str, Any] = {}
        if start is not None:
            kw["start"] = start
        if end is not None:
            kw["end"] = end
        if duration is not None:
            kw["duration"] = duration
        if self.media == "audio":
            s = self.filter("atrim", **kw)
            return s.filter("asetpts", "PTS-STARTPTS") if reset_pts else s
        s = self.filter("trim", **kw)
        return s.filter("setpts", "PTS-STARTPTS") if reset_pts else s

    def setpts(self, expr: str = "PTS-STARTPTS") -> Stream:
        return self.filter("asetpts" if self.media == "audio" else "setpts", expr)

    def volume(self, level: float | str, **kwargs: Any) -> Stream:
        return self.filter("volume", level, **kwargs)

    def overlay(
        self,
        top: Stream,
        *,
        x: int | str = 0,
        y: int | str = 0,
        sync: str | None = None,
        **kwargs: Any,
    ) -> Stream:
        """Overlay on this stream. See Graph.overlay for the optional sync policies."""
        self._check_graph(top)
        return self.graph.overlay(self, top, x=x, y=y, sync=sync, **kwargs)

    def __repr__(self) -> str:
        return f"Stream({self.node_id}:{self.pad_index}, media={self.media!r})"


class InputHandle:
    """Handle returned by `Graph.input(...)`; exposes `.video`, `.audio`, and `.stream(...)`."""

    def __init__(self, graph: Graph, input_id: str):
        self.graph = graph
        self.input_id = input_id

    @property
    def video(self) -> Stream:
        return self.stream("video", 0)

    @property
    def audio(self) -> Stream:
        return self.stream("audio", 0)

    def stream(self, media: str, index: int = 0) -> Stream:
        return self.graph._decode_stream(self.input_id, media, index)

    def __repr__(self) -> str:
        return f"InputHandle({self.input_id!r})"


class Graph:
    """Composable DAG builder for multi-input, multi-branch, multi-output ffmpeg pipelines.

    Every stream is a Python value (`Stream`), so deeply nested pipelines decompose into
    regular Python functions. `to_pipeline()` compiles the DAG into a schema-valid IR
    document (auto-inserting `split`/`asplit` for any stream used more than once) that can
    be validated via `.check()` and executed via `.run()`.
    """

    def __init__(self, *, title: str | None = None, auto_conversion_filters: bool | None = None):
        self.title = title
        self.auto_conversion_filters = auto_conversion_filters
        self._inputs: list[dict[str, Any]] = []
        self._decode_cache: dict[tuple[str, str, int], Stream] = {}
        self._nodes: list[_NodeSpec] = []
        self._outputs: list[_OutputSpec] = []
        self._counters = {"in": 0, "d": 0, "n": 0, "c": 0, "x": 0, "l": 0, "out": 0}

    def _next_id(self, prefix: str) -> str:
        idx = self._counters[prefix]
        self._counters[prefix] = idx + 1
        return f"{prefix}{idx}"

    def input(
        self,
        url: str | Path,
        *,
        format: str | None = None,
        start: str | float | None = None,
        duration: str | float | None = None,
        to: str | float | None = None,
        loops: int | None = None,
        ts_offset: str | float | None = None,
        read_rate_native: bool = False,
        hwaccel: dict[str, Any] | None = None,
        decoders: Sequence[dict[str, Any]] = (),
        options: dict[str, Any] | None = None,
        raw: Sequence[str] = (),
    ) -> InputHandle:
        """Register an input media file or URL and return an `InputHandle`."""
        inp_id = self._next_id("in")
        spec: dict[str, Any] = {"id": inp_id, "url": str(url)}
        if format is not None:
            spec["format"] = format
        if start is not None or duration is not None or to is not None:
            seek: dict[str, Any] = {}
            if start is not None:
                seek["at"] = str(start)
                seek["mode"] = "input"
            if duration is not None:
                seek["duration"] = str(duration)
            if to is not None:
                seek["to"] = str(to)
            spec["seek"] = seek
        if loops is not None:
            spec["loops"] = loops
        if ts_offset is not None:
            spec["ts_offset"] = str(ts_offset)
        if read_rate_native:
            spec["read_rate"] = {"native": True}
        if hwaccel:
            spec["hwaccel"] = dict(hwaccel)
        if decoders:
            spec["decoders"] = [dict(d) for d in decoders]
        if options:
            spec["options"] = dict(options)
        if raw:
            spec["raw"] = list(raw)
        self._inputs.append(spec)
        return InputHandle(self, inp_id)

    def _decode_stream(self, input_id: str, media: str, index: int = 0) -> Stream:
        if type(index) is not int or index < 0:
            raise ValueError("Stream index must be a nonnegative integer")
        key = (input_id, media, index)
        if key in self._decode_cache:
            return self._decode_cache[key]
        nid = self._next_id("d")
        node = _NodeSpec(
            kind="decode",
            id=nid,
            media=media,
            output_media=[media],
            payload={
                "kind": "decode",
                "id": nid,
                "input": input_id,
                "select": {"kind": "media", "file": input_id, "media": media, "index": index},
            },
        )
        self._nodes.append(node)
        st = Stream(self, nid, 0, media)
        self._decode_cache[key] = st
        return st

    def external_source(self, name: str) -> Stream:
        """Use an iterable supplied by the host when the pipeline runs."""
        return self._external("external_source", name, None)

    def _external(self, kind: str, name: str, stream: Stream | None) -> Stream:
        if stream is not None and stream.media != "video":
            raise ValueError("External callbacks require a video stream")
        nid = self._next_id("x")
        self._nodes.append(
            _NodeSpec(
                kind=kind,
                id=nid,
                media="video",
                inputs=[] if stream is None else [stream],
                output_media=[] if kind == "external_sink" else ["video"],
                payload={"kind": kind, "id": nid, "name": name},
            )
        )
        return Stream(self, nid, 0, "video")

    def source(self, filter_name: str, *args: Any, media: str = "video", **kwargs: Any) -> Stream:
        """Create a synthetic source filter node (e.g. `color`, `testsrc2`, `anullsrc`, `sine`)."""
        return self.apply(filter_name, [], *args, output_media=media, **kwargs)

    def apply(
        self,
        filter_name: str,
        streams: Sequence[Stream],
        *args: Any,
        output_media: str | Sequence[str] | None = None,
        **kwargs: Any,
    ) -> Any:
        """Apply any ffmpeg filter to 0, 1, or N input streams.

        Returns a single `Stream` for 1-output filters, or a `tuple[Stream, ...]` when
        `output_media` specifies multiple output pads (e.g. `concat(..., output_media=("video", "audio"))`).
        """
        in_list = list(streams)
        for s in in_list:
            if s.graph is not self:
                raise ValueError("All input streams must belong to this Graph.")
        from ffmpeg_sdk.keyframes import Keyframes, bind

        curves = {k: v for k, v in kwargs.items() if isinstance(v, Keyframes)}
        options, positional = _bind_filter_args(
            filter_name, args, {k: v for k, v in kwargs.items() if k not in curves}
        )

        if output_media is None:
            out_medias = [in_list[0].media if in_list else "video"]
            multi = False
        elif isinstance(output_media, str):
            out_medias = [output_media]
            multi = False
        else:
            out_medias = list(output_media)
            multi = True

        nid = self._next_id("n")
        payload: dict[str, Any] = {"kind": "filter", "id": nid, "filter": filter_name}
        if options:
            payload["options"] = options
        for key, curve in curves.items():
            bind(payload, "opacity" if filter_name == "geq" and key == "a" else key, curve)
        if positional:
            payload["spelling"] = {"positional": positional}
        if len(in_list) > 1:
            payload["input_pads"] = len(in_list)
        if len(out_medias) > 1:
            payload["output_pads"] = len(out_medias)

        node = _NodeSpec(
            kind="filter",
            id=nid,
            media=out_medias[0],
            inputs=in_list,
            output_media=out_medias,
            payload=payload,
        )
        self._nodes.append(node)
        out_streams = tuple(Stream(self, nid, i, m) for i, m in enumerate(out_medias))
        return out_streams if multi else out_streams[0]

    def _add_convert(self, src: Stream, payload: dict[str, Any]) -> Stream:
        nid = self._next_id("c")
        node = _NodeSpec(
            kind="convert",
            id=nid,
            media=src.media,
            inputs=[src],
            output_media=[src.media],
            payload={"kind": "convert", "id": nid, **payload},
        )
        self._nodes.append(node)
        return Stream(self, nid, 0, src.media)

    def _add_raw_filter(
        self, source: str, inputs: Sequence[Stream], *, output_media: str
    ) -> Stream:
        nid = self._next_id("x")
        payload: dict[str, Any] = {
            "kind": "raw_filter",
            "id": nid,
            "source": source,
            "input_pads": len(inputs),
            "output_pads": 1,
        }
        node = _NodeSpec(
            kind="raw_filter",
            id=nid,
            media=output_media,
            inputs=list(inputs),
            output_media=[output_media],
            payload=payload,
        )
        self._nodes.append(node)
        return Stream(self, nid, 0, output_media)

    def overlay(
        self,
        base: Stream,
        top: Stream,
        *,
        x: int | str = 0,
        y: int | str = 0,
        sync: str | None = None,
        **kwargs: Any,
    ) -> Stream:
        """Composite `top` onto `base` at `(x, y)`.

        With sync="primary", use the latest top frame at or before each base
        timestamp, showing the base alone before the first and holding the last.
        "pass" shows the base alone after secondary EOF. "shortest" stops at
        the first EOF. Omit sync for FFmpeg defaults and raw framesync options.
        """
        if sync is None:
            return self.apply("overlay", [base, top], output_media="video", x=x, y=y, **kwargs)
        if sync not in ("primary", "pass", "shortest"):
            raise ValueError("overlay sync must be 'primary', 'pass' or 'shortest'")
        conflicts = {"eof_action", "repeatlast", "shortest", "ts_sync_mode"} & kwargs.keys()
        if conflicts:
            raise ValueError(f"overlay sync conflicts with {', '.join(sorted(conflicts))}")

        kwargs["ts_sync_mode"] = "default"
        if sync == "pass":
            kwargs.update(eof_action="pass", repeatlast=0)
        elif sync == "shortest":
            kwargs["shortest"] = 1
        video = self.apply("overlay", [base, top], output_media="video", x=x, y=y, **kwargs)
        if sync == "primary":
            # Holding an inset can also extend overlay past the final base PTS.
            # Sample the composite on a split of the original base clock. Zero
            # opacity selects the composite, and pass ends with the first input.
            video = self.apply(
                "blend", [base, video], output_media="video",
                all_opacity=0, repeatlast=0, eof_action="pass",
            )
        return video

    def hstack(self, streams: Sequence[Stream], **kwargs: Any) -> Stream:
        """Stack 2+ video streams horizontally."""
        items = list(streams)
        if len(items) < 2:
            raise ValueError("hstack requires at least 2 video streams.")
        return self.apply("hstack", items, output_media="video", inputs=len(items), **kwargs)

    def vstack(self, streams: Sequence[Stream], **kwargs: Any) -> Stream:
        """Stack 2+ video streams vertically."""
        items = list(streams)
        if len(items) < 2:
            raise ValueError("vstack requires at least 2 video streams.")
        return self.apply("vstack", items, output_media="video", inputs=len(items), **kwargs)

    def xstack(
        self,
        streams: Sequence[Stream],
        *,
        layout: str | None = None,
        grid: str | None = None,
        fill: str | None = None,
        **kwargs: Any,
    ) -> Stream:
        """Arrange N video streams into an arbitrary 2D mosaic (`layout` or `grid`, e.g. `'2x2'`)."""
        items = list(streams)
        if len(items) < 2:
            raise ValueError("xstack requires at least 2 video streams.")
        kw: dict[str, Any] = {"inputs": len(items), **kwargs}
        if grid is not None:
            kw["grid"] = grid
        elif layout is not None:
            kw["layout"] = layout
        else:
            raise ValueError("xstack requires either `grid` (e.g. '2x2') or `layout`.")
        if fill is not None:
            kw["fill"] = fill
        return self.apply("xstack", items, output_media="video", **kw)

    def amix(
        self,
        streams: Sequence[Stream],
        *,
        duration: str = "longest",
        **kwargs: Any,
    ) -> Stream:
        """Mix 2+ audio streams together."""
        items = list(streams)
        if len(items) < 2:
            raise ValueError("amix requires at least 2 audio streams.")
        return self.apply(
            "amix",
            items,
            output_media="audio",
            inputs=len(items),
            duration=duration,
            **kwargs,
        )

    def concat(
        self,
        segments: Sequence[Stream] | Sequence[tuple[Stream, Stream]],
        *,
        video: bool = True,
        audio: bool = False,
        **kwargs: Any,
    ) -> Stream | tuple[Stream, Stream]:
        """Concatenate segments sequentially.

        - Video-only or audio-only: pass `[s1, s2, ...]`, returns one `Stream`.
        - Interleaved video+audio: pass `[(v1, a1), (v2, a2), ...]` with `video=True, audio=True`,
          returns `(video_stream, audio_stream)`.
        """
        segs = list(segments)
        if not segs:
            raise ValueError("concat requires at least 1 segment.")
        first = segs[0]
        if isinstance(first, tuple):
            flat: list[Stream] = []
            for pair in segs:
                if not isinstance(pair, tuple) or len(pair) != 2:
                    raise ValueError("Audio+video concat expects (video, audio) tuples.")
                flat.extend(pair)
            return self.apply(
                "concat",
                flat,
                output_media=("video", "audio"),
                n=len(segs),
                v=1,
                a=1,
                **kwargs,
            )
        if video and audio:
            raise ValueError("Pass (video, audio) tuples when both video=True and audio=True.")
        media = first.media
        v_flag = 1 if media == "video" else 0
        a_flag = 1 if media == "audio" else 0
        return self.apply(
            "concat",
            segs,  # type: ignore[arg-type]
            output_media=media,
            n=len(segs),
            v=v_flag,
            a=a_flag,
            **kwargs,
        )

    def output(
        self,
        url: str | Path,
        *,
        video: Stream | None = None,
        audio: Stream | None = None,
        streams: Sequence[tuple[Stream, dict[str, Any]]] = (),
        video_codec: str | None = None,
        audio_codec: str | None = None,
        crf: float | None = None,
        video_bitrate: str | None = None,
        video_qscale: float | None = None,
        video_frames: int | None = None,
        audio_bitrate: str | None = None,
        audio_qscale: float | None = None,
        preset: str | None = None,
        pix_fmt: str | None = None,
        video_options: dict[str, Any] | None = None,
        audio_options: dict[str, Any] | None = None,
        format: str | None = None,
        faststart: bool = False,
        shortest: bool = False,
        start: str | float | None = None,
        duration: str | float | None = None,
        to: str | float | None = None,
        metadata: Sequence[dict[str, str]] = (),
        metadata_strip: bool = False,
        options: dict[str, Any] | None = None,
        overwrite: bool = False,
        raw: Sequence[str] = (),
    ) -> Graph:
        """Attach an output file consuming one or more streams from this graph.

        Call `.output(...)` multiple times on the same `Graph` to render multiple outputs
        in a single ffmpeg pass (any shared stream is automatically split).
        """
        url_str = str(url)
        suffix = Path(url_str).suffix.lower() if "://" not in url_str else ""
        is_image_or_gif = suffix in (".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tiff")
        is_null = format == "null" or url_str in ("-", "/dev/null")

        out_streams: list[dict[str, Any]] = []
        if video is not None:
            if video.graph is not self:
                raise ValueError("video stream does not belong to this Graph.")
            v_codec = video_codec
            if v_codec is None and not is_image_or_gif and not is_null:
                v_codec = "libvpx-vp9" if suffix == ".webm" else "libx264"
            v_cfg: dict[str, Any] = {"stream": video}
            if v_codec is not None:
                v_cfg["codec"] = v_codec
            eff_pix = (
                pix_fmt
                if pix_fmt is not None
                else (
                    "yuv420p"
                    if v_codec in ("libx264", "libx265", "libvpx-vp9", "libsvtav1")
                    else None
                )
            )
            if eff_pix and v_codec != "copy":
                v_cfg["pix_fmt"] = eff_pix
            if video_frames is not None:
                v_cfg["frames"] = video_frames
            if v_codec and v_codec != "copy":
                if video_qscale is not None:
                    v_cfg["rc"] = {"mode": "qscale", "qscale": video_qscale}
                elif video_bitrate is not None:
                    v_cfg["rc"] = {"mode": "abr", "bitrate": video_bitrate}
                elif crf is not None:
                    v_cfg["rc"] = {"mode": "crf", "crf": crf}
                elif v_codec in ("libx264", "libx265") and video_codec is None:
                    v_cfg["rc"] = {"mode": "crf", "crf": 23}
            v_opts = dict(video_options or {})
            if preset is not None and v_codec != "copy":
                v_opts.setdefault("preset", preset)
            if v_opts:
                v_cfg["options"] = v_opts
            out_streams.append(v_cfg)

        if audio is not None:
            if audio.graph is not self:
                raise ValueError("audio stream does not belong to this Graph.")
            a_codec = audio_codec
            if a_codec is None and not is_null:
                a_codec = (
                    "libopus" if suffix == ".webm" else ("pcm_s16le" if suffix == ".wav" else "aac")
                )
            a_cfg: dict[str, Any] = {"stream": audio}
            if a_codec is not None:
                a_cfg["codec"] = a_codec
            if a_codec and a_codec != "copy":
                if audio_qscale is not None:
                    a_cfg["rc"] = {"mode": "qscale", "qscale": audio_qscale}
                elif audio_bitrate is not None:
                    a_cfg["rc"] = {"mode": "abr", "bitrate": audio_bitrate}
                elif a_codec == "aac" and audio_codec is None:
                    a_cfg["rc"] = {"mode": "abr", "bitrate": "192k"}
            if audio_options:
                a_cfg["options"] = dict(audio_options)
            out_streams.append(a_cfg)

        for st, cfg in streams:
            if st.graph is not self:
                raise ValueError("stream does not belong to this Graph.")
            out_streams.append({"stream": st, **cfg})

        if not out_streams:
            raise ValueError("output() requires at least one stream (video=, audio=, or streams=).")

        mux_opts = dict(options or {})
        if faststart:
            mux_opts["movflags"] = "+faststart"

        seek_out: dict[str, Any] | None = None
        if start is not None or duration is not None or to is not None:
            seek_out = {}
            if start is not None:
                seek_out["at"] = str(start)
                seek_out["mode"] = "output"
            if duration is not None:
                seek_out["duration"] = str(duration)
            if to is not None:
                seek_out["to"] = str(to)

        self._outputs.append(
            _OutputSpec(
                url=str(url),
                streams=out_streams,
                format=format,
                options=mux_opts,
                metadata=[dict(m) for m in metadata],
                metadata_strip=metadata_strip,
                shortest=shortest,
                overwrite=overwrite,
                seek=seek_out,
                raw=list(raw),
            )
        )
        return self

    def _reachable_nodes(self) -> list[_NodeSpec]:
        """Return only nodes needed to produce the declared outputs (dead-branch elimination)."""
        by_id = {n.id: n for n in self._nodes}
        needed: set[str] = set()
        stack: list[str] = [
            entry["stream"].node_id for out in self._outputs for entry in out.streams
        ]
        # Sinks have side effects. Retain every callback so validation also
        # catches dangling transforms instead of silently dropping them.
        stack.extend(n.id for n in self._nodes if n.kind.startswith("external_"))
        while stack:
            nid = stack.pop()
            if nid in needed:
                continue
            needed.add(nid)
            node = by_id[nid]
            for inp in node.inputs:
                stack.append(inp.node_id)
        return [n for n in self._nodes if n.id in needed]

    def to_pipeline(self) -> Pipeline:
        """Lower the Graph DAG into a schema-valid `Pipeline` (auto-inserting splits on fan-out)."""
        external = any(n.kind.startswith("external_") for n in self._nodes)
        if not self._outputs and not external:
            raise ValueError("Graph has no outputs; call graph.output(...) before to_pipeline().")

        active_nodes = self._reachable_nodes()
        by_id = {n.id: n for n in active_nodes}

        def is_filtered(st: Stream) -> bool:
            # Keep a video label for the host boundary even on a direct decode.
            return by_id[st.node_id].kind != "decode" or (external and st.media == "video")

        consumers: dict[tuple[str, int], int] = {}

        def bump(st: Stream) -> None:
            key = (st.node_id, st.pad_index)
            consumers[key] = consumers.get(key, 0) + 1

        for node in active_nodes:
            # The host dispatches its own branches for one sample at a time.
            if not node.kind.startswith("external_"):
                for inp in node.inputs:
                    bump(inp)
        for out in self._outputs:
            for entry in out.streams:
                st = entry["stream"]
                if is_filtered(st):
                    bump(st)

        # Filter pad labels can only be consumed once in ffmpeg; decode selectors (`[0:v]`) can be reused directly.
        split_nodes: list[dict[str, Any]] = []
        split_links: list[dict[str, Any]] = []
        split_cursors: dict[
            tuple[str, int], tuple[str, str, int]
        ] = {}  # key -> (split_id, media, next_pad)
        extra_idx = 0

        for key, count in consumers.items():
            nid, pad = key
            node = by_id[nid]
            if node.kind == "decode" or count <= 1:
                continue
            media = node.output_media[pad]
            split_filter = "asplit" if media == "audio" else "split"
            sid = f"nsplit_{extra_idx}"
            extra_idx += 1
            split_nodes.append(
                {
                    "kind": "filter",
                    "id": sid,
                    "filter": split_filter,
                    "options": {"outputs": count},
                    "output_pads": count,
                }
            )
            split_links.append(
                {
                    "from": {"node": nid, "pad": pad, "media": media},
                    "to": {"node": sid, "pad": 0, "media": media},
                }
            )
            split_cursors[key] = (sid, media, 0)

        def wire_source(st: Stream) -> tuple[str, int, str]:
            key = (st.node_id, st.pad_index)
            if key not in split_cursors:
                return st.node_id, st.pad_index, st.media
            sid, media, pad_i = split_cursors[key]
            split_cursors[key] = (sid, media, pad_i + 1)
            return sid, pad_i, media

        ir_nodes: list[dict[str, Any]] = []
        ir_links: list[dict[str, Any]] = []
        has_processing = any(n.kind != "decode" for n in active_nodes)

        if has_processing:
            used_decodes = {
                inp.node_id
                for n in active_nodes
                if n.kind != "decode"
                for inp in n.inputs
                if by_id[inp.node_id].kind == "decode"
            }
            for n in active_nodes:
                if n.kind == "decode" and n.id not in used_decodes:
                    continue
                ir_nodes.append(dict(n.payload))
            ir_nodes.extend(split_nodes)
            ir_links.extend(split_links)

            for n in active_nodes:
                if n.kind == "decode":
                    continue
                for in_pad, inp in enumerate(n.inputs):
                    if n.kind.startswith("external_"):
                        src_id, src_pad, media = inp.node_id, inp.pad_index, inp.media
                    else:
                        src_id, src_pad, media = wire_source(inp)
                    # External sources can interleave audio and video.
                    edge_type = {} if external and not self._inputs else {"media": media}
                    ir_links.append(
                        {
                            "from": {"node": src_id, "pad": src_pad, **edge_type},
                            "to": {"node": n.id, "pad": in_pad, **edge_type},
                        }
                    )

        ir_outputs: list[dict[str, Any]] = []
        label_idx = 0
        for o_idx, out_spec in enumerate(self._outputs):
            out_id = f"out{o_idx}"
            mappings: list[dict[str, Any]] = []
            streams_ir: list[dict[str, Any]] = []
            has_media = {entry["stream"].media for entry in out_spec.streams}

            for m_idx, entry in enumerate(out_spec.streams):
                st: Stream = entry["stream"]
                st_ir: dict[str, Any] = {"media": st.media}
                if is_filtered(st):
                    src_id, src_pad, media = wire_source(st)
                    lid = f"l{label_idx}"
                    pad_name = f"{_media_letter(media)}out{label_idx}"
                    label_idx += 1
                    ir_nodes.append({"kind": "label", "id": lid, "media": media, "as": pad_name})
                    ir_links.append(
                        {
                            "from": {"node": src_id, "pad": src_pad, "media": media},
                            "to": {"node": lid, "pad": 0, "media": media},
                        }
                    )
                    st_ir["source"] = {"graph": "g0", "pad": pad_name}
                    st_ir["map_index"] = m_idx
                else:
                    dec_node = by_id[st.node_id].payload
                    sel = dict(dec_node["select"])
                    mappings.append({"select": sel, "map_index": m_idx})
                    st_ir["source"] = {"select": sel}

                for key in ("codec", "pix_fmt", "rc", "options", "bitstream_filters", "frames"):
                    if key in entry and entry[key] is not None:
                        st_ir[key] = entry[key]
                # These control the stream clock, outside the codec's AVOptions.
                if st.media == "video" and st_ir.get("options"):
                    options = dict(st_ir.pop("options"))
                    for key in ("enc_time_base", "fps_mode"):
                        if key in options:
                            st_ir[key] = options.pop(key)
                    if options:
                        st_ir["options"] = options
                # A guessed frame rate can round even a single hflip's last
                # timestamp. Use the actual filter clock, including after fps
                # and setpts. Direct maps and explicit CLI rate options keep
                # their own timing. MPEG-1/2 and Part 2 constrain time bases.
                if (
                    st.media == "video"
                    and is_filtered(st)
                    and entry.get("codec") not in ("copy", "mpeg1video", "mpeg2video", "mpeg4")
                    and not _has_output_timing(out_spec, entry)
                ):
                    st_ir.update(fps_mode="passthrough", enc_time_base="filter")
                streams_ir.append(st_ir)

            out_ir: dict[str, Any] = {
                "id": out_id,
                "url": out_spec.url,
                "on_exists": "overwrite" if out_spec.overwrite else "fail",
                "streams": streams_ir,
            }
            if mappings:
                out_ir["mappings"] = mappings
            if out_spec.format:
                out_ir["format"] = out_spec.format
            if out_spec.options:
                out_ir["options"] = out_spec.options
            if out_spec.metadata:
                out_ir["metadata"] = out_spec.metadata
            if out_spec.metadata_strip:
                out_ir["metadata_strip"] = True
            if out_spec.seek:
                out_ir["seek"] = out_spec.seek
            if out_spec.shortest:
                out_ir["shortest"] = {"enabled": True}
            if out_spec.raw:
                out_ir["raw"] = out_spec.raw
            if not has_processing and len(has_media) == 1:
                only = next(iter(has_media))
                if only == "video":
                    out_ir["media_policies"] = {"audio": "disable"}
                elif only == "audio":
                    out_ir["media_policies"] = {"video": "disable"}
            ir_outputs.append(out_ir)

        ir: dict[str, Any] = {
            "ir_version": "1.0.0",
            "generator": {
                "name": "intercut",
                "version": "0.5.2",
                "source": "Graph",
            },
            "inputs": list(self._inputs),
            "outputs": ir_outputs,
        }
        if self.title:
            ir["title"] = self.title
        if self.auto_conversion_filters is not None:
            ir["global"] = {"auto_conversion_filters": self.auto_conversion_filters}
        if has_processing and ir_nodes:
            ir["graphs"] = [{"id": "g0", "nodes": ir_nodes, "links": ir_links}]
        if external:
            ir["ir_version"] = "1.2.0"
            if not self._inputs and not self._outputs:
                del ir["inputs"], ir["outputs"]
        job = Pipeline(ir)
        if external:
            job._callback_plan()
        return job

    def check(self, **kwargs: Any) -> Any:
        """Compile to a `Pipeline` and run `.check(...)`."""
        return self.to_pipeline().check(**kwargs)

    def run(self, **kwargs: Any) -> Any:
        """Compile to a `Pipeline` and run `.run(...)`."""
        return self.to_pipeline().run(**kwargs)

    def to_shell(self) -> str:
        """Compile to a `Pipeline` and return the shell-quoted ffmpeg command."""
        return self.to_pipeline().to_shell()
