"""Recognize the primary clock branch in an executable filter graph."""

from collections import defaultdict


def primary_overlays(graph):
    """Map each clock-selecting blend to its overlay, including split bases."""
    nodes = {n["id"]: n for n in graph["nodes"]}
    parents = defaultdict(dict)
    for edge in graph.get("links", []):
        src, dst = edge["from"], edge["to"]
        parents[dst["node"]][dst.get("pad", 0)] = (src["node"], src.get("pad", 0))

    pairs = {}
    for node in nodes.values():
        if node.get("filter") != "blend" or node.get("options") != {
            "all_opacity": 0,
            "repeatlast": 0,
            "eof_action": "pass",
        }:
            continue
        sources = parents[node["id"]]
        if 0 not in sources or 1 not in sources:
            continue
        base, (overlay, _) = sources[0], sources[1]
        if nodes[overlay].get("filter") != "overlay":
            continue
        if nodes[overlay].get("options", {}).get("ts_sync_mode") != "default":
            continue
        source = parents[overlay].get(0)
        if source == base or (
            source and source[0] == base[0] and nodes[base[0]].get("filter") == "split"
        ):
            pairs[node["id"]] = overlay
    return pairs
