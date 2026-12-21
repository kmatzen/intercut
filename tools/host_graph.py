"""Lower a validated callback graph to the existing synchronous sample dispatcher.

A file render has exactly one exchange point between filtering and encoding.
All callback branches observe the same frame, so they do not consume FFmpeg
filter pads. Only the native part of the graph is sent to the worker.
"""

from __future__ import annotations

from copy import deepcopy

# These internal endpoints cannot collide with user binding names.
SOURCE = "$frame"
SINK = "$encoder"


def requires_host(doc: dict) -> bool:
    return (
        "application" in doc
        or doc.get("ir_version") == "1.2.0"
        or any(
            str(node.get("kind", "")).startswith("external_")
            for graph in doc.get("graphs", [])
            for node in graph.get("nodes", [])
            if isinstance(node, dict)
        )
    )


def _video_label(doc: dict, graph: dict) -> str:
    outputs = doc["outputs"]
    if len(outputs) != 1:
        raise ValueError("Callback rendering requires exactly one output file")
    video = [s for s in outputs[0].get("streams", []) if s.get("media") == "video"]
    if len(video) != 1:
        raise ValueError("Callback rendering requires one video stream")
    source = video[0].get("source", {})
    labels = [
        n["id"]
        for n in graph["nodes"]
        if n["kind"] == "label" and n.get("media") == "video" and n["as"] == source.get("pad")
    ]
    if source.get("graph") != graph["id"] or len(labels) != 1:
        raise ValueError("Expected the encoded video to come from a single graph label")
    return labels[0]


def lower(doc: dict) -> tuple[dict | None, list[dict]]:
    """Return a private media plan and ordered callbacks. Call after schema checks."""
    if "application" in doc:
        return None, doc["application"]

    media = deepcopy(doc) if "outputs" in doc else None
    graph = (media or doc)["graphs"][0]
    nodes = {n["id"]: n for n in graph["nodes"]}
    host = {k: n for k, n in nodes.items() if n["kind"].startswith("external_")}
    label = _video_label(doc, graph) if "outputs" in doc else None
    parents = {}
    native_links = []
    for link in graph["links"]:
        start, end = link["from"], link["to"]
        src, dst = start["node"], end["node"]
        if dst not in host and dst != label:
            if src in host:
                raise ValueError("Place FFmpeg filters before external callbacks")
            native_links.append(link)
            continue
        if dst in parents or end.get("pad", 0) or (src in host and start.get("pad", 0)):
            raise ValueError(f"Expected one connection on callback pad zero at {dst!r}")
        if any(p.get("media", "video") != "video" for p in (start, end)):
            raise ValueError("External transforms require video")
        parents[dst] = start

    callbacks = []
    bindings = {}
    used = set()
    names = set()
    frame = None
    if label:
        callbacks.append({"kind": "source", "name": SOURCE})

    def upstream(key):
        nonlocal frame
        if key not in parents:
            raise ValueError(f"Missing input for {key!r}")
        pad = parents[key]
        parent = pad["node"]
        if parent in host:
            if parent not in bindings or host[parent]["kind"] == "external_sink":
                raise ValueError(f"{key!r} requires an earlier source or transform")
            used.add(parent)
            return bindings[parent]
        if label is None:
            raise ValueError("External sources cannot include FFmpeg nodes")
        if frame is None:
            frame = pad
        if (parent, pad.get("pad", 0)) != (frame["node"], frame.get("pad", 0)):
            raise ValueError("All callbacks must share the video pad being encoded")
        if nodes[parent]["kind"] in ("label", "encode") or (
            nodes[parent]["kind"] == "decode"
            and nodes[parent].get("select", {}).get("media") != "video"
        ):
            raise ValueError("Expected a video producer before the callbacks")
        return SOURCE

    for key, node in host.items():
        kind = node["kind"].removeprefix("external_")
        name = node["name"]
        if name in names:
            raise ValueError(f"Duplicate binding {name!r}")
        names.add(name)
        callback = {"kind": kind, "name": name}
        if kind == "source":
            if callbacks or key in parents:
                raise ValueError("Use one external source or a file input")
        else:
            callback["from"] = upstream(key)
        bindings[key] = name
        callbacks.append(callback)
    if label:
        callbacks.append({"kind": "sink", "name": SINK, "from": upstream(label)})
    for key, node in host.items():
        if node["kind"] != "external_sink" and key not in used:
            raise ValueError(f"Unconnected callback {node['name']!r}")
    if media is None:
        return None, callbacks
    if frame is None:
        raise ValueError("Missing native video input to callbacks")

    media["ir_version"] = "1.0.0"
    graph["nodes"] = [n for n in graph["nodes"] if n["id"] not in host]
    graph["links"] = native_links
    # A direct decoder-to-label edge emits an empty libavfilter string.
    # Give the worker a real, timestamp-preserving filter in that case.
    if nodes[frame["node"]]["kind"] == "decode":
        nid = "n_frame"
        while nid in nodes:
            nid += "_"
        graph["nodes"].append({"kind": "filter", "id": nid, "filter": "null"})
        pad = {"node": nid, "pad": 0, "media": "video"}
        graph["links"].append({"from": dict(frame), "to": pad})
        frame = pad
    graph["links"].append({"from": dict(frame), "to": {"node": label, "pad": 0, "media": "video"}})
    return media, callbacks
