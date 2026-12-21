"""Plan edit intervals from Pipeline IR. All times are rational seconds."""

from __future__ import annotations

import base64
import json
import re
import subprocess
from collections import defaultdict
from dataclasses import asdict, dataclass, replace
from fractions import Fraction as F
from functools import lru_cache
from html import escape
from pathlib import Path

from ffmpeg_sdk._engine import require_ir_version
from ffmpeg_sdk._sync import primary_overlays
from ffmpeg_sdk.keyframes import Keyframes, bind


def _time(value):
    text = str(value).strip()
    try:
        return _parse_time(text)
    except ZeroDivisionError as exc:
        raise ValueError(f"Invalid timeline time {text!r} (zero denominator)") from exc


def _parse_time(text):
    if ":" in text:
        parts = text.lstrip("+-").split(":")
        return (-1 if text.startswith("-") else 1) * sum(
            F(x) * 60**i for i, x in enumerate(reversed(parts))
        )
    for suffix, divisor in (("ms", 1000), ("us", 1000000), ("s", 1)):
        if text.endswith(suffix):
            return F(text[: -len(suffix)]) / divisor
    return F(text)


def _min(a, b):
    return b if a is None else a if b is None else min(a, b)


@dataclass(frozen=True)
class Layer:
    """A filter output clock expressed as an affine function of output time."""

    node: str
    name: str
    port: int
    options: dict
    curves: dict[str, Keyframes]
    scale: F = F(1)
    offset: F = F(0)

    def local(self, t):
        return self.scale * t + self.offset

    def retimed(self, shift, scale):
        return replace(
            self, scale=self.scale / scale, offset=self.offset - shift * self.scale / scale
        )


@dataclass(frozen=True)
class ClipInterval:
    input_id: str
    path: str
    media: str
    index: int
    start: F
    end: F | None
    source_start: F
    rate: F = F(1)
    layers: tuple[Layer, ...] = ()

    def source_time(self, t):
        return self.source_start + (t - self.start) * self.rate

    def active(self, t):
        return self.start <= t and (self.end is None or t < self.end)

    @property
    def source_end(self):
        return None if self.end is None else self.source_start + (self.end - self.start) * self.rate


@dataclass(frozen=True)
class Effect:
    name: str
    start: F
    end: F


@dataclass(frozen=True)
class _Span:
    start: F
    end: F | None
    clips: tuple[ClipInterval, ...]
    effects: tuple[Effect, ...] = ()

    def window(self, lo=None, hi=None):
        # Trim keeps timestamps. Only a subsequent reset moves them to zero.
        start = self.start if lo is None else max(self.start, lo)
        end = _min(self.end, hi)
        if end is not None and end <= start:
            return _Span(start, start, ())
        clips = []
        for c in self.clips:
            a, b = max(start, c.start), _min(end, c.end)
            if b is None or a < b:
                clips.append(
                    replace(c, start=a, end=b, source_start=c.source_start + (a - c.start) * c.rate)
                )
        effects = tuple(
            Effect(e.name, max(start, e.start), _min(end, e.end))
            for e in self.effects
            if e.end > start and (end is None or e.start < end)
        )
        return _Span(start, end, tuple(clips), effects)

    def move(self, shift=F(0), scale=F(1)):
        if scale <= 0:
            raise ValueError("nonpositive time scale")

        def t(x):
            return None if x is None else x * scale + shift

        return _Span(
            t(self.start),
            t(self.end),
            tuple(
                replace(
                    c,
                    start=t(c.start),
                    end=t(c.end),
                    rate=c.rate / scale,
                    layers=tuple(layer.retimed(shift, scale) for layer in c.layers),
                )
                for c in self.clips
            ),
            tuple(Effect(e.name, t(e.start), t(e.end)) for e in self.effects),
        )

    def seek(self, seek):
        at = _time(seek.get("at", 0))
        stop = (
            at + _time(seek["duration"])
            if "duration" in seek
            else _time(seek["to"])
            if "to" in seek
            else None
        )
        if not seek:
            return self
        return self.window(at, stop).move(-at)


@dataclass(frozen=True)
class Track:
    output: str
    media: str
    index: int
    start: F | None
    end: F | None
    clips: tuple[ClipInterval, ...]
    effects: tuple[Effect, ...]
    warning: str | None = None


def _longest(spans):
    if any(s.end is None for s in spans):
        return None
    return max(s.end for s in spans)


def _combine(parts, end):
    return _Span(
        min(s.start for s in parts),
        end,
        tuple(c for s in parts for c in s.clips),
        tuple(e for s in parts for e in s.effects),
    ).window(hi=end)


def _concat(inputs, opts, pad):
    # FFmpeg consumes segment-major pads and advances every lane by the
    # longest stream in each non-final segment (short audio is padded).
    width = int(opts.get("v", 1)) + int(opts.get("a", 0))
    if len(inputs) != width * int(opts.get("n", 2)) or pad >= width:
        raise ValueError("invalid concat pads")
    cursor = F(0)
    pieces = []
    for i in range(0, len(inputs), width):
        segment = inputs[i : i + width]
        if any(s.start != 0 for s in segment):
            raise ValueError("concat requires zero-based segments")
        piece = segment[pad].move(cursor)
        pieces.append(piece)
        if i + width < len(inputs):
            duration = _longest(segment)
            if duration is None:
                raise ValueError("unknown concat boundary")
            cursor += duration
    return _combine(pieces, pieces[-1].end)


def _pts(span, expr):
    expr = expr.replace(" ", "").upper()
    if expr == "PTS-STARTPTS":
        return span.move(-span.start)
    if expr == "PTS":
        return span
    m = re.fullmatch(r"(PTS|\(PTS-STARTPTS\))([*/])([\d.]+)", expr)
    if m:
        base = span if m[1] == "PTS" else span.move(-span.start)
        return base.move(scale=F(m[3]) if m[2] == "*" else 1 / F(m[3]))
    m = re.fullmatch(r"([\d.]+)\*(PTS|\(PTS-STARTPTS\))", expr)
    if m:
        return (span if m[2] == "PTS" else span.move(-span.start)).move(scale=F(m[1]))
    m = re.fullmatch(r"(PTS|PTS-STARTPTS)([+-][\d.]+)/TB", expr)
    if m:
        return (span if m[1] == "PTS" else span.move(-span.start)).move(F(m[2]))
    raise ValueError(f"unsupported timestamp expression {expr}")


_PRESERVE = set(
    "scale pad crop setsar setdar format aformat volume hflip vflip transpose split asplit null anull colorspace eq hue drawtext drawbox fps settb asettb".split()
)


def _filter(name, o, parts, pad):
    s = parts[0]
    if name in ("reverse", "areverse"):
        if s.end is None:
            raise ValueError("reverse needs a bounded input")
        total = s.start + s.end
        return replace(
            s,
            clips=tuple(
                replace(
                    c,
                    start=total - c.end,
                    end=total - c.start,
                    source_start=c.source_end,
                    rate=-c.rate,
                    layers=tuple(layer.retimed(total, -1) for layer in c.layers),
                )
                for c in reversed(s.clips)
            ),
            effects=tuple(
                Effect(e.name, total - e.end, total - e.start) for e in reversed(s.effects)
            ),
        )
    if name == "geq" or name in _PRESERVE:
        return s
    if name in ("trim", "atrim"):
        if o.keys() - {"start", "end", "duration"} or ("duration" in o and "end" in o):
            raise ValueError("unsupported trim constraints")
        start = _time(o["start"]) if "start" in o else s.start
        end = _time(o["end"]) if "end" in o else None
        if "duration" in o:
            end = max(start, s.start) + _time(o["duration"])
        return s.window(start, end)
    if name in ("setpts", "asetpts"):
        return _pts(s, str(o.get("expr", "PTS")))
    if name == "adelay":
        # adelay inserts samples, unlike asetpts, which shifts the clock.
        delays = str(o.get("delays", "0")).split("|")
        if len(set(delays)) != 1 or str(o.get("all", 0)).lower() not in ("1", "true"):
            raise ValueError("channel-specific delay")
        delay = _time(delays[0]) if delays[0].endswith("s") else F(delays[0]) / 1000
        if delay < 0:
            raise ValueError("negative delay")
        return replace(s.move(delay), start=s.start)
    if name == "atempo":
        scale = 1 / F(str(o.get("tempo", 1)))
        return s.move(s.start * (1 - scale), scale)
    if name in ("fade", "afade"):
        if not ("duration" in o or "d" in o) or any(
            k in o for k in ("s", "start_sample", "start_frame")
        ):
            raise ValueError("frame/sample fade needs explicit times")
        start = _time(o.get("st", o.get("start_time", 0)))
        length = _time(o.get("d", o.get("duration")))
        effect = Effect("fade " + str(o.get("t", o.get("type", "in"))), start, start + length)
        return replace(s, effects=s.effects + (effect,)).window()
    if name == "concat":
        return _concat(parts, o, pad)
    if name in ("xfade", "acrossfade"):
        if len(parts) != 2:
            raise ValueError("expected two crossfade inputs")
        b = parts[1]
        if s.start or b.start:
            raise ValueError("crossfade requires zero-based inputs")
        if name == "xfade":
            at = _time(o.get("offset", 0))
            d = _time(o.get("duration", 1))
        else:
            if (
                s.end is None
                or not ("d" in o or "duration" in o)
                or str(o.get("o", o.get("overlap", 1))) in ("0", "false")
            ):
                raise ValueError("unknown audio overlap")
            d = _time(o.get("d", o.get("duration")))
            at = s.end - d
        if at < 0 or (s.end is not None and s.end < at + d) or (b.end is not None and b.end < d):
            raise ValueError("transition exceeds available media")
        second = b.move(at)
        mix = _combine([s.window(hi=at + d), second], second.end)
        return replace(
            mix, effects=mix.effects + (Effect(str(o.get("transition", name)), at, at + d),)
        )
    if name in ("overlay", "xstack", "hstack", "vstack", "amix"):
        if name == "amix" and any(part.start != s.start for part in parts):
            raise ValueError("amix needs aligned input clocks, use adelay for silence")
        mode = o.get("duration", "first" if name == "overlay" else "longest")
        if str(o.get("shortest", 0)).lower() in ("true", "1") or o.get("eof_action") == "endall":
            mode = "shortest"
        if mode == "first":
            end = s.end
        elif mode == "shortest":
            end = None if any(p.end is None for p in parts) else min(p.end for p in parts)
        elif mode == "longest":
            end = _longest(parts)
        else:
            raise ValueError("unknown framesync mode")
        mixed = _combine(parts, end)
        return mixed.window(s.start) if name == "overlay" else mixed
    raise ValueError(f"unknown timing for {name}")


def _stream_span(inp, media, index, info):
    start = F(0)
    end = None
    if info is not None:
        streams = [s for s in info["streams"] if s["codec_type"] == media]
        if index < 0 or index >= len(streams):
            raise ValueError(f"missing {media} track {index}")
        stream = streams[index]
        origin = _time(info["format"].get("start_time", 0))
        tb = F(stream.get("time_base", "1"))
        start = (
            int(stream["start_pts"]) * tb
            if "start_pts" in stream
            else _time(stream.get("start_time", origin))
        ) - origin
        if "duration_ts" in stream:
            end = start + int(stream["duration_ts"]) * tb
        elif "duration" in stream:
            end = start + _time(stream["duration"])
        elif "DURATION" in stream.get("tags", {}):
            # Matroska's DURATION is the timestamp of the track's end.
            end = _time(stream["tags"]["DURATION"]) - origin
        elif len(info["streams"]) == 1 and "duration" in info["format"]:
            end = _time(info["format"]["duration"])
    if inp.get("loops"):
        raise ValueError("looped input")
    clip = ClipInterval(inp["id"], inp["url"], media, index, start, end, start)
    return _Span(start, end, (clip,)).seek(inp.get("seek", {})).move(_time(inp.get("ts_offset", 0)))


def _selectors(sel, info):
    # A media-relative ordinal is distinct from the container's stream index.
    if sel.get("sync"):
        raise ValueError("explicit sync selector")
    if sel["kind"] == "media" and "index" in sel:
        return [(sel["media"], sel["index"])]
    if not info:
        raise ValueError("probe inputs to expand stream maps")
    counts = defaultdict(int)
    result = []
    for s in info["streams"]:
        media = s["codec_type"]
        if (
            sel["kind"] == "all"
            or (sel["kind"] == "media" and media == sel["media"])
            or (sel["kind"] == "stream_index" and sel["index"] == s["index"])
        ):
            result.append((media, counts[media]))
        counts[media] += 1
    if not result:
        raise ValueError("unresolved stream selector")
    return result


def _resolve_graph(graph, source):
    primary = primary_overlays(graph)
    nodes = {n["id"]: n for n in graph["nodes"]}
    parents = defaultdict(list)
    for link in graph["links"]:
        parents[link["to"]["node"]].append(
            (link["to"]["pad"], link["from"]["node"], link["from"]["pad"])
        )
    active = set()

    @lru_cache(None)
    def visit(node_id, pad):
        if node_id in active:
            raise ValueError("cycle in filter graph")
        active.add(node_id)
        try:
            node = nodes[node_id]
            if node["kind"] == "decode":
                return source(node["select"])
            # The clock branch samples the composite. It adds no visible layer.
            if node_id in primary:
                return visit(primary[node_id], 0)
            links = sorted(parents[node_id])
            # The palette is a lookup table. Its stream duration does not set GIF time.
            if node.get("filter") == "paletteuse":
                _, parent, p = links[0]
                return visit(parent, p)
            inputs = [visit(parent, p) for _, parent, p in links]
            if node["kind"] in ("label", "convert"):
                return inputs[0]
            if node["kind"] != "filter" or not inputs:
                raise ValueError(f"unknown timing for {node['kind']}")
            name = node["filter"]
            options = node.get("options", {})
            curves = {k: Keyframes(**v) for k, v in node.get("keyframes", {}).items()}
            if curves:
                expected = {"filter": name}
                for prop, curve in curves.items():
                    bind(expected, prop, curve)
                if any(options.get(k) != v for k, v in expected["options"].items()):
                    raise ValueError(f"{node_id} keyframes disagree with executable filter options")
            visible = {
                k: v for k, v in options.items() if k not in curves and not (curves and k == "a")
            }
            # Tag each input before combining. The current filter runs in its
            # own output clock, while earlier filters follow any time remap.
            if len(inputs) > 1:
                for port, part in enumerate(inputs):
                    layer = Layer(node_id, name, port, visible, curves if port == 1 else {})
                    inputs[port] = replace(
                        part,
                        clips=tuple(replace(c, layers=c.layers + (layer,)) for c in part.clips),
                    )
            result = _filter(name, options, inputs, pad)
            if name == "overlay" and node_id in primary.values():
                # The exact last frame PTS requires decoding. Mark the held
                # interval without inventing a later source timestamp.
                stop = inputs[1].end
                if stop is not None and result.end is not None and stop < result.end:
                    hold = Effect("hold inset", max(result.start, stop), result.end)
                    result = replace(result, effects=result.effects + (hold,))
            if len(inputs) > 1:
                # Segment placement shifts upstream clocks, but the combining
                # node itself runs at the assembled output PTS.
                return replace(
                    result,
                    clips=tuple(
                        replace(
                            c,
                            layers=c.layers[:-1]
                            + (replace(c.layers[-1], scale=F(1), offset=F(0)),),
                        )
                        for c in result.clips
                    ),
                )
            if name in ("split", "asplit"):
                return result
            layer = Layer(node_id, name, 0, visible, curves)
            return replace(
                result, clips=tuple(replace(c, layers=c.layers + (layer,)) for c in result.clips)
            )
        finally:
            active.remove(node_id)

    return {
        n["as"]: (lambda key=n["id"]: visit(key, 0)) for n in nodes.values() if n["kind"] == "label"
    }


def _sources(output, graphs, info):
    maps = list(output.get("mappings", []))
    if any(m.get("negate") for m in maps):
        raise ValueError("negative stream maps are unresolved")
    # A stream record can carry encoder settings for an existing map.
    # Only complex graph labels introduce additional mapped tracks.
    for s in output.get("streams", []):
        src = s.get("source", {})
        if s.get("filter_string") or "frames" in s:
            raise ValueError("unresolved frame limit or opaque stream filter")
        if "graph" in src:
            if graphs[src["graph"]].get("spelling", {}).get("per_stream") and output.get(
                "mappings"
            ):
                raise ValueError("per-stream CLI filter with explicit maps")
            maps.append(dict(src, map_index=s.get("map_index", len(maps))))
        elif "select" in src and not output.get("mappings"):
            maps.append(src)
    if not maps:
        raise ValueError("automatic stream selection requires explicit maps")
    for m in sorted(maps, key=lambda item: item.get("map_index", 10000)):
        if "select" in m:
            sel = m["select"]
            try:
                selected = _selectors(sel, info.get(sel["file"]))
            except ValueError as exc:
                yield sel.get("media", "unknown"), {"warning": str(exc)}
                continue
            for media, index in selected:
                yield (
                    media,
                    {"select": dict(kind="media", file=sel["file"], media=media, index=index)},
                )
        else:
            graph = graphs[m["graph"]]
            label = next(n for n in graph["nodes"] if n.get("as") == m["pad"])
            yield label["media"], m


def plan(ir, probe_inputs=False):
    from ffmpeg_sdk.pipeline import probe_media

    require_ir_version(ir)
    inputs = {i["id"]: i for i in ir["inputs"]}
    info = {}
    if probe_inputs:
        for key, inp in inputs.items():
            path = Path(inp["url"])
            if not path.is_file():
                raise ValueError(f"Cannot probe local input {path}")
            info[key] = probe_media(path.resolve())

    def source(sel):
        fid = sel["file"]
        # A decode pad consumes one track, even if the filter selector omits an index.
        if sel["kind"] == "media":
            sel = dict(sel, index=sel.get("index", 0))
        media, index = _selectors(sel, info.get(fid))[0]
        return _stream_span(inputs[fid], media, index, info.get(fid))

    graphs = {g["id"]: g for g in ir.get("graphs", [])}
    labels = {gid: _resolve_graph(g, source) for gid, g in graphs.items()}
    tracks = []
    for output in ir["outputs"]:
        url = output["url"]
        counts = defaultdict(int)
        group = []
        try:
            sources = list(_sources(output, graphs, info))
        except ValueError as exc:
            tracks.append(Track(url, "unknown", 0, None, None, (), (), str(exc)))
            continue
        for media, src in sources:
            index = counts[media]
            counts[media] += 1
            try:
                if "warning" in src:
                    raise ValueError(src["warning"])
                span = (
                    source(src["select"]) if "select" in src else labels[src["graph"]][src["pad"]]()
                )
                span = span.seek(output.get("seek", {}))
                group.append(
                    Track(url, media, index, span.start, span.end, span.clips, span.effects)
                )
            except (ValueError, ZeroDivisionError) as exc:
                group.append(Track(url, media, index, None, None, (), (), str(exc)))
        if output.get("shortest", {}).get("enabled") and group:
            if any(t.end is None for t in group):
                group = [
                    replace(
                        t,
                        warning=t.warning or "unknown shortest boundary",
                        end=None,
                        clips=(),
                        effects=(),
                    )
                    for t in group
                ]
            else:
                stop = min(t.end for t in group)
                for i, t in enumerate(group):
                    span = _Span(t.start, t.end, t.clips, t.effects).window(hi=stop)
                    group[i] = replace(t, end=span.end, clips=span.clips, effects=span.effects)
        tracks.extend(group)
    return Timeline(tuple(tracks))


@dataclass(frozen=True)
class Timeline:
    tracks: tuple[Track, ...]

    def at(self, seconds):
        """Query active contributions in half-open output intervals."""
        t = _time(seconds)
        rows = []
        for track in self.tracks:
            active = []
            for c in track.clips:
                if not c.active(t):
                    continue
                layers = []
                for layer in c.layers:
                    local = layer.local(t)
                    layers.append(
                        {
                            "node": layer.node,
                            "filter": layer.name,
                            "port": layer.port,
                            "time": str(local),
                            "options": layer.options,
                            "properties": {
                                key: curve.at(local) for key, curve in layer.curves.items()
                            },
                        }
                    )
                active.append(
                    {
                        "input": c.input_id,
                        "path": c.path,
                        "media": c.media,
                        "index": c.index,
                        "clip_time": str(t - c.start),
                        "source_time": str(c.source_time(t)),
                        "bounded": c.end is not None,
                        "layers": layers,
                    }
                )
            rows.append(
                {
                    "output": track.output,
                    "media": track.media,
                    "index": track.index,
                    "warning": track.warning,
                    "clips": active,
                    "effects": [e.name for e in track.effects if e.start <= t < e.end],
                }
            )
        return {"time": str(t), "tracks": rows}

    def to_text(self, *, width=96, expanded=False, ascii=False, at=None):
        from ffmpeg_sdk.timeline_views import terminal

        return terminal(self, width, expanded, ascii, None if at is None else _time(at))

    def to_json(self):
        """Exact rational seconds, with null for unknown bounds."""
        data = asdict(self)
        for t, track in zip(data["tracks"], self.tracks):
            for c, clip in zip(t["clips"], track.clips):
                c["source_end"] = clip.source_end
        return json.dumps(data, default=str, indent=2)

    def to_svg(self, *, previews=False, at=None):
        return _svg(self.tracks, previews, None if at is None else _time(at))

    def to_html(self, *, previews=False, at=0, still=None):
        from ffmpeg_sdk.timeline_views import html_view

        return html_view(self, self.to_svg(previews=previews), _time(at), still)


def _preview(c):
    if c.end is None or c.media not in ("audio", "video") or not Path(c.path).is_file():
        return ""
    length = abs(c.source_end - c.source_start)
    video = c.media == "video"
    # Avoid allocating an unbounded showwavespic buffer for long recordings.
    if not video and length > 60:
        return ""
    at = min(c.source_start, c.source_end) + (length / 2 if video else 0)
    selector = f"0:{c.media[0]}:{c.index}"
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-nostdin",
        "-ss",
        str(float(at)),
        "-t",
        str(float(min(length, 60))),
        "-i",
        str(Path(c.path).resolve()),
    ]
    if video:
        cmd += ["-map", selector, "-vf", "scale=112:62:force_original_aspect_ratio=decrease"]
    else:
        cmd += ["-filter_complex", f"[{selector}]showwavespic=s=640x60:colors=0x143344:draw=full"]
    proc = subprocess.run(
        cmd + ["-frames:v", "1", "-c:v", "png", "-f", "image2pipe", "-"],
        capture_output=True,
        timeout=30,
    )
    if proc.returncode or not proc.stdout:
        raise ValueError(
            f"Cannot preview {c.path} {selector}: {proc.stderr.decode(errors='replace')}"
        )
    return base64.b64encode(proc.stdout).decode()


def _seconds(value):
    return "?" if value is None else f"{float(value):.5g}"


def _svg(tracks, previews, at):
    left = 270
    width = 820
    row = 74 if previews else 49
    from ffmpeg_sdk.timeline_views import bounds

    lo, hi = bounds(tracks)

    def x(t):
        return left + float((t - lo) / (hi - lo)) * width

    def label(value):
        return escape(value if len(value) <= 25 else value[:10] + "…" + value[-14:])

    def text(pos, y, content, color="#ebf2ff", size=16):
        svg.append(f'<text x="{pos}" y="{y}" font-size="{size}" fill="{color}">{content}</text>')

    svg = []
    y = 65
    for t in tracks:
        color = "#77dbcc" if t.media == "audio" else "#91c7ff"
        svg.append(f'<rect x="12" y="{y}" width="1106" height="36" rx="6" fill="#23314a"/>')
        text(26, y + 24, f"{escape(t.media.upper())} {t.index}", color)
        text(left, y + 24, label(Path(t.output).name))
        text(866, y + 24, f"{_seconds(t.start)} – {_seconds(t.end)} s")
        y += 42
        if t.warning or not t.clips:
            text(26, y + 24, escape((t.warning or "Empty interval")[:100]), "#ffb494")
            y += 38
        for c in t.clips:
            title = f"{c.input_id} · {c.media[0]}:{c.index} · {c.path}"
            svg.append(
                f"<g><title>{escape(title)} · {_seconds(c.start)} – {_seconds(c.end)} s</title>"
            )
            text(26, y + 18, label(Path(c.path).name))
            speed = "" if c.rate == 1 else f" · {_seconds(c.rate)}×"
            text(
                26,
                y + 37,
                f"{escape(c.input_id)}:{escape(c.media[0])}:{c.index} · {_seconds(c.source_start)} – {_seconds(c.source_end)} s{speed}",
                "#b6c8e4",
                13,
            )
            a = x(c.start)
            if c.end is None:
                text(min(a, 955), y + 26, "? duration", color)
            else:
                w = x(c.end) - a
                svg.append(
                    f'<rect x="{a:.3f}" y="{y + 3}" width="{w:.3f}" height="{row - 7}" rx="5" fill="{color}"/>'
                )
                data = _preview(c) if previews and w >= 24 else ""
                if data:
                    iw = min(w - 6, 112) if c.media == "video" else w - 6
                    svg.append(
                        f'<image x="{a + 3}" y="{y + 6}" width="{iw}" height="60" preserveAspectRatio="none" href="data:image/png;base64,{data}"/>'
                    )
                if w >= 115 and not data:
                    text(
                        round(a + 10, 2),
                        y + row // 2 + 5,
                        f"{_seconds(c.start)} – {_seconds(c.end)} s",
                        "#101726",
                        14,
                    )
            svg.append("</g>")
            y += row
            if c.end is not None:
                for layer in c.layers:
                    for key, curve in layer.curves.items():
                        text(26, y + 24, escape(f"{layer.node}.{key}"), "#ffc382", 15)
                        values = [v for _, v in curve.points]

                        def point(t):
                            ratio = (curve.at(layer.local(t)) - min(values)) / (
                                max(values) - min(values) or 1
                            )
                            return f"{x(t):.2f},{y + 33 - 28 * ratio:.2f}"

                        points = " ".join(
                            point(c.start + (c.end - c.start) * i / 160) for i in range(161)
                        )
                        svg.append(
                            f'<polyline fill="none" stroke="#ffc382" stroke-width="2" points="{points}"/>'
                        )
                        for clock, _ in curve.points:
                            instant = (clock - layer.offset) / layer.scale
                            if c.start <= instant <= c.end:
                                cx, cy = point(instant).split(",")
                                svg.append(f'<circle cx="{cx}" cy="{cy}" r="4" fill="#ffc382"/>')
                        y += 40
        for e in t.effects:
            text(26, y + 19, label(e.name), "#ffacc4", 15)
            svg.append(
                f'<rect x="{x(e.start)}" y="{y + 8}" width="{x(e.end) - x(e.start)}" height="10" rx="3" fill="#ffacc4"/>'
            )
            y += 27
        y += 12
    height = y + 10
    backdrop = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="1130" height="{height}" viewBox="0 0 1130 {height}" font-family="DejaVu Sans,sans-serif">',
        "<title>Intercut · output timeline in seconds</title>",
        '<rect width="100%" height="100%" fill="#101726" rx="12"/>',
    ]
    text(26, 39, "INTERCUT  /  TIMELINE", "#b6c8e4")
    for i in range(11):
        value = lo + (hi - lo) * i / 10
        pos = x(value)
        backdrop.append(f'<path d="M{pos} 49V{y}" stroke="#33445d"/>')
        if not i % 2:
            svg.append(
                f'<text x="{pos}" y="39" text-anchor="middle" font-size="15" fill="#ebf2ff">{_seconds(value)} s</text>'
            )
    if at is not None and lo <= at <= hi:
        svg.append(f'<path d="M{x(at)} 46V{y}" stroke="#ffacc4" stroke-width="2"/>')
    return "\n".join(backdrop + svg + ["</svg>"])
