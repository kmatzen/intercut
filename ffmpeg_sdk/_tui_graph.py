"""Compile one trusted local video branch for both terminal preview and indexing."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from ffmpeg_sdk.pipeline import Pipeline
from ffmpeg_sdk.probe import is_local_file_url
from ffmpeg_sdk.timeline import _PRESERVE, Track, _sources

# A terminal inspection must never execute raw filter text, extra source nodes
# or file-writing analysis filters. As with the DSL, only open trusted programs.
_FILTERS = _PRESERVE | {
    "trim",
    "atrim",
    "setpts",
    "asetpts",
    "fade",
    "afade",
    "reverse",
    "areverse",
    "concat",
    "xfade",
    "acrossfade",
    "overlay",
    "blend",
    "geq",
    "hstack",
    "vstack",
    "xstack",
    "amix",
    "atempo",
    "adelay",
    "tile",
    "palettegen",
    "paletteuse",
    "select",
    "tpad",
    "colorchannelmixer",
    "rotate",
    "negate",
}


def _source(doc, graphs, track):
    if track.media != "video":
        raise ValueError("Select a video track")
    outputs = [o for o in doc["outputs"] if o["url"] == track.output]
    if len(outputs) != 1:
        raise ValueError("Choose a unique output for video inspection")
    out = outputs[0]
    flags = doc.get("global", {})
    if (
        doc.get("raw_argv")
        or flags.get("options")
        or flags.get("copyts")
        or flags.get("start_at_zero")
    ):
        raise ValueError("Cannot inspect raw arguments or global timestamp changes")
    if out.get("seek") or out.get("duration_limit") or out.get("shortest", {}).get("enabled"):
        raise ValueError("Use a graph trim instead of output seek, duration or shortest")
    streams = out.get("streams", [])
    for owner in (out, *streams):
        if owner.get("raw"):
            raise ValueError("Cannot inspect raw output arguments")
        opts = dict(owner)
        opts.update((k.partition(":")[0], v) for k, v in owner.get("options", {}).items())
        for item in owner.get("written", []):
            opts[item["token"].lstrip("-").partition(":")[0]] = item.get("value")
        if (
            opts.get("fps_mode", "passthrough") != "passthrough"
            or opts.get("enc_time_base", "filter") != "filter"
            or {
                "r",
                "fpsmax",
                "vsync",
                "frames",
                "vframes",
                "filter_string",
                "filter",
                "vf",
                "ss",
                "to",
                "t",
                "output_ts_offset",
            }
            & opts.keys()
        ):
            raise ValueError(
                "Cannot inspect an output with a rate, clock, frame or filter override"
            )

    # Reuse the timeline's map ordering. A direct map can expand to multiple
    # tracks when the plan was probed. Each such track already has its ordinal.
    mapped = list(_sources(out, graphs, {}))
    if any("warning" in src for media, src in mapped if media in ("video", "unknown")):
        if (
            out.get("mappings")
            and len(track.clips) == 1
            and not any("graph" in s["source"] for s in streams)
        ):
            clip = track.clips[0]
            return {
                "select": {
                    "kind": "media",
                    "file": clip.input_id,
                    "media": "video",
                    "index": clip.index,
                }
            }
        raise ValueError("Use explicit video stream indices or probe direct input maps")
    video = [src for media, src in mapped if media == "video"]
    if not 0 <= track.index < len(video):
        raise ValueError("No such mapped video track")
    return video[track.index]


def _branch(graph, pad):
    """Retain every ancestor of the actual output, including invisible clock inputs."""
    if "raw" in graph:
        raise ValueError("Cannot inspect a raw filter graph")
    nodes = {node["id"]: node for node in graph["nodes"]}
    labels = [n for n in nodes.values() if n.get("as") == pad and n["kind"] == "label"]
    if len(labels) != 1:
        raise ValueError("Expected a unique video output pad")
    labels[0]["as"] = "picture"
    parents = defaultdict(list)
    for edge in graph["links"]:
        parents[edge["to"]["node"]].append(edge["from"]["node"])
    keep = set()
    todo = [labels[0]["id"]]
    while todo:
        key = todo.pop()
        if key not in keep:
            keep.add(key)
            todo.extend(parents[key])
    branch = [n for n in nodes.values() if n["id"] in keep]
    for node in branch:
        if node["kind"] == "decode" and (node.get("raw") or not node.get("select")):
            raise ValueError("Preview requires typed decode selectors")
        if node["kind"] == "filter" and node.get("filter") in _FILTERS:
            continue
        if node["kind"] not in ("decode", "convert", "label"):
            raise ValueError(f"Unsupported preview node: {node.get('filter', node['kind'])}")

    # Omitted consumers of a split or A/V concat still need a sink on each
    # spare pad. A decoder, by contrast, can feed independent input links.
    links = []
    for edge in graph["links"]:
        src = edge["from"]["node"]
        if src not in keep:
            continue
        if edge["to"]["node"] not in keep:
            if nodes[src]["kind"] == "decode":
                continue
            media = edge["from"].get("media") or edge["to"].get("media")
            if media not in ("video", "audio"):
                raise ValueError("Missing media type on unused filter pad")
            sink = "nullsink" if media == "video" else "anullsink"
            key = f"@sink{len(links)}"
            branch.append({"id": key, "kind": "filter", "filter": sink})
            edge["to"] = {"node": key, "pad": 0, "media": media}
        links.append(edge)
    return {"nodes": branch, "links": links}


def _input_args(inp):
    path = Path(inp["url"])
    if not is_local_file_url(inp["url"]) or not path.is_file():
        raise ValueError(f"Video inspection requires a local file: {path}")
    if any(
        inp.get(k)
        for k in (
            "raw",
            "written",
            "options",
            "format",
            "loops",
            "hwaccel",
            "decoders",
            "codec_default",
        )
    ):
        raise ValueError("Cannot inspect forced input options or loops")
    args = ["-protocol_whitelist", "file"]
    seek = inp.get("seek", {})
    for key, flag in (("at", "-ss"), ("to", "-to"), ("duration", "-t")):
        if key in seek:
            args.extend((flag, str(seek[key])))
    if "ts_offset" in inp:
        args.extend(("-itsoffset", str(inp["ts_offset"])))
    return [*args, "-i", str(path.resolve())]


def video_args(pipe: Pipeline, track: Track, filters: str = "null") -> list[str]:
    """Map a selected pre-encoder output through a trusted internal filter chain."""
    import ir_roundtrip

    try:
        return _compile(pipe.to_ir(), track, filters)
    except (
        KeyError,
        TypeError,
        StopIteration,
        ir_roundtrip.Gap,
        ir_roundtrip.filters.FilterGap,
    ) as exc:
        raise ValueError(f"Cannot resolve video preview: {exc}") from exc


def _compile(doc, track, filters):
    import ir_roundtrip

    graphs = {graph["id"]: graph for graph in doc.get("graphs", [])}
    source = _source(doc, graphs, track)
    branch = None
    if "graph" in source:
        branch = _branch(graphs[source["graph"]], source["pad"])
        selects = [node["select"] for node in branch["nodes"] if node["kind"] == "decode"]
    else:
        selects = [source["select"]]

    # Compact the input numbering after pruning so unused inputs are never opened.
    used = {s["file"] for s in selects}
    inputs = [i for i in doc["inputs"] if i["id"] in used]
    ids = {inp["id"]: f"in{i}" for i, inp in enumerate(inputs)}
    if not inputs or len(ids) != len(inputs) or ids.keys() != used:
        raise ValueError("Missing video input")
    for s in selects:
        s["file"] = ids[s["file"]]
    args = [arg for inp in inputs for arg in _input_args(inp)]
    if branch:
        spec = ir_roundtrip.dag_graph_string(branch)
        if not spec:
            raise ValueError("Missing video filter chain")
        prefix = f"{spec};[picture]"
    else:
        prefix = f"[{ir_roundtrip.render_selector(selects[0])}]"
    return [*args, "-filter_complex", f"{prefix}{filters}[preview]", "-map", "[preview]"]
