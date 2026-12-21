#!/usr/bin/env python3
"""argv -> IR -> argv: the migration wedge, and the P0 exit test.

Adoption does not start with a new API, it starts with the command line a person
already has. This parses real ffmpeg command lines into the IR, compiles the IR
back to argv, parses that, and requires the two IRs to be identical.

ffmpeg's grammar is positional in a way that trips every wrapper: options before
an -i belong to that input, and options after the last -i belong to the output
whose *filename comes last*. So both sides are buffered and committed when their
file name arrives, which is also why -ss means two different things.

Every command that cannot round-trip is reported with the option that stopped
it, so the gap is a measured list and not a rumour.

    python3 tools/ir_roundtrip.py              # report
    python3 tools/ir_roundtrip.py --strict     # exit non-zero on any gap
    python3 tools/ir_roundtrip.py --show hls   # dump the IR and the argv
"""

from __future__ import annotations

import argparse
import re
from collections import Counter
import json
import shlex
import sys
from pathlib import Path

import filters

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "corpus" / "commands.txtl"
LEDGER_PATH = ROOT / "ledger" / "ledger.json"
PROBE_TSV = ROOT / "build" / "av_probe.tsv"

_CACHE: dict = {}


def ledger_index() -> dict:
    """The ledger's classification of every CLI option, keyed by option name.

    The parser used to carry a hand-written list of the options it understood, and every
    option that list did not name became an "unparsed option" gap. Byte identity then
    showed what those gaps cost: -q, -pass and -hls_time each quietly left the command,
    and the media changed. The ledger is generated from the pinned build, so the parser
    reads it and does not have to remember ffmpeg's option list.
    """
    if "ledger" not in _CACHE:
        with LEDGER_PATH.open() as fh:
            _CACHE["ledger"] = {o["name"]: o for o in json.load(fh)["cli_options"]}
    return _CACHE["ledger"]


def avoption_names() -> frozenset:
    """Every AVOption name the pinned build exposes, read from the probe.

    Empty when the probe has not been built. That makes the parser stricter, never
    laxer: an unprobed build cannot smuggle an invented option name into the IR.
    """
    if "avopts" not in _CACHE:
        names = set()
        if PROBE_TSV.exists():
            with PROBE_TSV.open() as fh:
                for line in fh:
                    if line.startswith("#"):
                        continue
                    f = line.rstrip("\n").split("\t")
                    if len(f) > 3 and f[3] not in ("-", ""):
                        names.add(f[3])
        _CACHE["avopts"] = frozenset(names)
    return _CACHE["avopts"]


def parse_disposition(pairs: str) -> dict:
    """ffmpeg's disposition value grammar: `+default,-attach_pic`, `default:1`, `default`.

    Bare names mean set; a leading `-` means clear. A parser that reads `-default` as a
    flag named "-default" writes an IR field no encoder can act on.
    """
    d: dict = {}
    for piece in pairs.replace("+", ",").split(","):
        piece = piece.strip()
        if not piece:
            continue
        if piece in ("0", "none"):
            # ffmpeg's flags grammar takes a number: `0` clears every bit at once, and
            # a flag named "0" is a field no muxer can act on.
            d["all"] = False
            d["spelling"] = piece
        elif piece in ("-1", "all"):
            d["all"] = True
            d["spelling"] = piece
        elif piece.startswith("-"):
            d[piece[1:]] = False
        elif piece.startswith("+"):
            d[piece[1:]] = True
        else:
            k, sep, v = piece.partition(":")
            d[k] = (v in ("1", "true", "yes")) if sep else True
    return d


PAD_MEDIA = {"v": "video", "a": "audio", "s": "subtitle", "d": "data"}


def _convert_filter_string(node: dict) -> str:
    """Compile a `convert` IR node into its equivalent ffmpeg filter expression(s)."""
    media = node.get("media", "video")
    if media == "audio":
        parts = []
        if node.get("sample_fmt"):
            parts.append(f"sample_fmts={node['sample_fmt']}")
        if node.get("sample_rate"):
            parts.append(f"sample_rates={node['sample_rate']}")
        if node.get("channel_layout"):
            parts.append(f"channel_layouts={node['channel_layout']}")
        for k, v in sorted((node.get("options") or {}).items()):
            parts.append(f"{k}={filters.quote(v)}")
        return "aformat=" + ":".join(parts) if parts else "anull"

    chain = []
    if node.get("size") or node.get("algorithm") or node.get("color_space") or node.get("color_range"):
        sc_parts = []
        size = node.get("size")
        if isinstance(size, dict):
            sc_parts.append(f"w={size['w']}")
            sc_parts.append(f"h={size['h']}")
        elif isinstance(size, str):
            sc_parts.append(f"size={size}")
        if node.get("algorithm"):
            sc_parts.append(f"flags={node['algorithm']}")
        if node.get("color_space"):
            sc_parts.append(f"out_color_matrix={node['color_space']}")
        if node.get("color_range"):
            sc_parts.append(f"out_range={node['color_range']}")
        chain.append("scale=" + ":".join(sc_parts))
    if node.get("frame_rate"):
        chain.append(f"fps={node['frame_rate']}")
    if node.get("pix_fmt"):
        chain.append(f"format=pix_fmts={node['pix_fmt']}")
    if node.get("options"):
        extra = ":".join(f"{k}={filters.quote(v)}" for k, v in sorted(node["options"].items()))
        if extra:
            chain.append(f"format={extra}")
    return ",".join(chain) if chain else "null"


def _node_filter_string(node: dict) -> str:
    kind = node.get("kind")
    if kind == "filter":
        nsp = node.get("spelling") or {}
        return filters.chain_string(
            [
                (
                    node["filter"],
                    node.get("options") or {},
                    nsp.get("positional", []),
                    nsp.get("aliases", {}),
                )
            ]
        )
    if kind == "convert":
        return _convert_filter_string(node)
    if kind == "raw_filter":
        return node["source"]
    raise ValueError(f"cannot compile graph node of kind {kind!r} as a filter")


def _decode_pad_label(node: dict) -> str:
    sel = node.get("select")
    if sel:
        return render_selector(sel)
    return f"{input_index(node['input'])}:v"


def dag_graph_string(g: dict) -> str | None:
    """Topologically compile any typed IR DAG graph into a `-filter_complex` string.

    Used when `graph.spelling.chains` is absent (for example, graphs constructed in Python
    via `ffmpeg_sdk.Graph` or hand-authored IR examples like `watermark-graph.ir.json`).
    Preserves declared pad ordering, wires decode nodes to input stream selectors, wires
    label nodes to their exported pad names, and generates collision-free internal labels.
    """
    nodes = g.get("nodes", [])
    links = g.get("links", [])
    if not nodes:
        return None
    by_id = {n["id"]: n for n in nodes}
    proc_ids = [n["id"] for n in nodes if n.get("kind") in ("filter", "convert", "raw_filter")]
    if not proc_ids:
        return None

    in_links: dict[str, list[dict]] = {nid: [] for nid in by_id}
    out_links: dict[str, list[dict]] = {nid: [] for nid in by_id}
    for link in links:
        fn = link["from"]["node"]
        tn = link["to"]["node"]
        if fn in out_links and tn in in_links:
            out_links[fn].append(link)
            in_links[tn].append(link)

    active = [nid for nid in proc_ids if in_links[nid] or out_links[nid]] or proc_ids
    active_set = set(active)

    indeg: dict[str, int] = {nid: 0 for nid in active}
    succ: dict[str, list[str]] = {nid: [] for nid in active}
    for nid in active:
        for link in out_links[nid]:
            tn = link["to"]["node"]
            if tn in active_set:
                indeg[tn] += 1
                succ[nid].append(tn)

    order_idx = {nid: i for i, nid in enumerate(active)}
    ready = sorted([nid for nid, d in indeg.items() if d == 0], key=lambda x: order_idx[x])
    topo: list[str] = []
    while ready:
        cur = ready.pop(0)
        topo.append(cur)
        for nxt in succ[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                ready.append(nxt)
                ready.sort(key=lambda x: order_idx[x])
    if len(topo) != len(active):
        raise ValueError(f"graph {g.get('id', '?')} contains a cycle")

    used_labels: set[str] = {n["as"] for n in nodes if n.get("kind") == "label" and "as" in n}
    edge_label: dict[tuple[str, int], str] = {}
    auto_seq = 0

    def label_for(src_node_id: str, src_pad: int) -> str:
        nonlocal auto_seq
        src = by_id[src_node_id]
        if src.get("kind") == "decode":
            return _decode_pad_label(src)
        key = (src_node_id, src_pad)
        if key in edge_label:
            return edge_label[key]
        for link in out_links[src_node_id]:
            if link["from"].get("pad", 0) == src_pad:
                tn = by_id.get(link["to"]["node"])
                if tn and tn.get("kind") == "label":
                    edge_label[key] = tn["as"]
                    return tn["as"]
        while True:
            cand = f"p{auto_seq}"
            auto_seq += 1
            if cand not in used_labels:
                used_labels.add(cand)
                edge_label[key] = cand
                return cand

    segments: list[str] = []
    for nid in topo:
        node = by_id[nid]
        ins = sorted(in_links[nid], key=lambda lk: lk["to"].get("pad", 0))
        in_str = "".join(
            f"[{label_for(lk['from']['node'], lk['from'].get('pad', 0))}]" for lk in ins
        )
        outs_by_pad: dict[int, list[dict]] = {}
        for lk in out_links[nid]:
            outs_by_pad.setdefault(lk["from"].get("pad", 0), []).append(lk)
        out_str = "".join(f"[{label_for(nid, pad)}]" for pad in sorted(outs_by_pad))
        segments.append(f"{in_str}{_node_filter_string(node)}{out_str}")
    return ";".join(segments)


def complex_graph_string(g: dict):
    """The `-filter_complex` string for a typed graph.

    When `graph.spelling.chains` is present (parsed from argv), replays the written chain
    grouping and pad names. Otherwise compiles the DAG topologically from `nodes` and `links`.
    """
    sp = g.get("spelling") or {}
    if "chains" not in sp:
        return dag_graph_string(g)
    by_id = {n["id"]: n for n in g.get("nodes", [])}

    def written(nid: str):
        n = by_id[nid]
        nsp = n.get("spelling") or {}
        return (
            n["filter"],
            n.get("options") or {},
            nsp.get("positional", []),
            nsp.get("aliases", {}),
        )

    out = []
    for ids in sp["chains"]:
        text = "".join(f"[{w}]" for w in sp.get("labels_in", {}).get(ids[0], []))
        text += ",".join(filters.chain_string([written(i)]) for i in ids)
        text += "".join(f"[{lab}]" for lab in sp.get("labels_out", {}).get(ids[-1], []))
        out.append(text)
    return ";".join(out)


def linear_chain(graphs: list, gid):
    """The filter string of a decode -> filter* -> label graph, else None.

    A per-stream `-vf` is exactly that shape in argv form: the IR keeps a graph, and the
    CLI gets its own spelling back. Anything wider (labels, several inputs, a convert)
    is a real graph and compiles to `-filter_complex`.
    """
    if not gid:
        return None
    g = next((x for x in graphs if x.get("id") == gid), None)
    if not g:
        return None
    if not (g.get("spelling") or {}).get("per_stream"):
        return None  # a graph written as -filter_complex compiles back as one
    nodes = {n["id"]: n for n in g.get("nodes", [])}
    links = g.get("links", [])
    dec = [n for n in g.get("nodes", []) if n.get("kind") == "decode"]
    lab = [n for n in g.get("nodes", []) if n.get("kind") == "label"]
    if len(dec) != 1 or len(lab) != 1:
        return None
    order, cur = [], dec[0]["id"]
    while True:
        nxt = [link for link in links if link["from"]["node"] == cur]
        if len(nxt) != 1:
            return None
        to = nodes.get(nxt[0]["to"]["node"])
        if to is None:
            return None
        if to.get("kind") == "label":
            if to["id"] != lab[0]["id"] or not order:
                return None
            return filters.chain_string(
                [
                    (
                        n["filter"],
                        n.get("options") or {},
                        (n.get("spelling") or {}).get("positional", []),
                        (n.get("spelling") or {}).get("aliases", {}),
                    )
                    for n in order
                ]
            )
        if to.get("kind") != "filter":
            return None
        order.append(to)
        cur = to["id"]


def per_stream_string(graphs: list, gid):
    """The `-vf`/`-af` text for a graph that came from a per-stream labelled chain.

    The graph's ends are named in the IR (a graph pad needs a name to be a link); the
    written chain does not name them, so the recorded names come off on the way out.
    """
    if not gid:
        return None
    for g in graphs or []:
        if g.get("id") != gid:
            continue
        sp = g.get("spelling") or {}
        lbl = sp.get("per_stream_labels")
        if not sp.get("per_stream") or not lbl:
            return None
        text = complex_graph_string(g)
        pre, suf = f"[{lbl['input']}]", f"[{lbl['output']}]"
        if text.startswith(pre):
            text = text[len(pre):]
        if text.endswith(suf):
            text = text[: -len(suf)]
        return text
    return None


def split_ts_list(v: str) -> list:
    """Split ffmpeg's -force_key_frames list on commas that are not inside a function.

    `expr:gte(t,n_forced*4)` is ONE entry whose comma belongs to gte(); a plain split
    turns one keyframe expression into two bogus timestamps.
    """
    items, depth, cur = [], 0, ""
    for ch in v:
        if ch == "," and depth == 0:
            items.append(cur)
            cur = ""
        else:
            depth += (ch == "(") - (ch == ")")
            cur += ch
    items.append(cur)
    return [x for x in (i.strip() for i in items) if x]


def scalar(v: str):
    return (
        int(v)
        if v.lstrip("-").isdigit()
        else (float(v) if v.lstrip("-").replace(".", "", 1).isdigit() else v)
    )


FLAGS = {
    "-y",
    "-n",
    "-hide_banner",
    "-nostats",
    "-stats",
    "-shortest",
    "-an",
    "-vn",
    "-sn",
    "-dn",
    "-xerror",
    "-re",
    "-copy_unknown",
    "-ignore_unknown",
    "-recast_media",
    "-bitexact",
    "-autorotate",
    "-copyinkf",
    "-safe",
    "-debug_ts",
    "-benchmark",
    "-find_stream_info",
    "-seek_timestamp",
    "-accurate_seek",
    "-disposition",
    "-attached_pic",
    "-apad",
    "-vsync",
    "-strict",
}

# CLI spellings that are AVOptions in disguise: carried verbatim, never invented into fields
GLOBAL_SPELLINGS = {
    "-loglevel",
    "-v",
    "-report",
    "-max_alloc",
    "-cpuflags",
    "-cpucount",
    "-max_error_rate",
    "-copytb",
    "-start_at_zero",
    "-filter_threads",
    "-filter_complex_threads",
    "-init_hw_device",
    "-filter_hw_device",
    "-auto_conversion_filters",
    "-abort_on",
    "-max_muxing_queue_size",
    "-stats_period",
    "-timelimit",
    "-threads",
}

INPUT_SPELLINGS = {
    "-probesize",
    "-analyzeduration",
    "-framerate",
    "-video_size",
    "-pixel_format",
    "-thread_queue_size",
    "-safe",
    "-reconnect",
    "-channels",
    "-channel_layout",
    "-sample_fmt",
    "-ar",
    "-ac",
    "-c",
    "-codec",
    "-hwaccel",
    "-hwaccel_device",
    "-hwaccel_output_format",
}

RATE_CTRL = {
    "-crf": "crf",
    "-b": "bitrate",
    "-maxrate": "max_rate",
    "-bufsize": "buffer_size",
    "-minrate": "min_rate",
    "-qscale": "qscale",
    "-cq": "crf",
}
CANONICAL_SPELLING = {
    "crf": "-crf",
    "bitrate": "-b",
    "max_rate": "-maxrate",
    "buffer_size": "-bufsize",
    "min_rate": "-minrate",
    "qscale": "-qscale",
}

MEDIA_WORDS = {"v": "video", "a": "audio", "s": "subtitle", "d": "data", "t": "attachment"}
MEDIA_FLAGS = {"v": "-vn", "a": "-an", "s": "-sn", "d": "-dn"}
FLAG_MEDIA = {v: k for k, v in MEDIA_FLAGS.items()}


class Gap(Exception):
    def __init__(self, what: str):
        self.what = what
        super().__init__(what)


def split_spec(name: str) -> tuple[str, str | None]:
    """-c:v -> (-c, v); -map -> (-map, None)."""
    parts = name.split(":")
    return parts[0], (":".join(parts[1:]) if len(parts) > 1 else None)


def media_of(spec: str | None) -> str | None:
    if not spec:
        return None
    return MEDIA_WORDS.get(spec.split(":")[0])


def spec_suffix(media: str | None) -> str:
    if not media:
        return ""
    return ":" + next(k for k, v in MEDIA_WORDS.items() if v == media)


def input_id(index: int) -> str:
    return f"in{index}"


def input_index(fid: str) -> str:
    if not fid.startswith("in") or not fid[2:].isdigit():
        raise Gap(f"input id {fid!r} is not in in0..inN form")
    return fid[2:]


def parse_selector(term: str, n_inputs: int) -> tuple[dict, bool]:
    """The -map operand, and whether it was negated. Negation belongs to the
    mapping, not the selector: `-map -0:a` is an instruction about the output,
    and the same selector form appears on a graph's input side."""
    negate = term.startswith("-")
    term = term.lstrip("-")
    sel: dict
    if "," in term:
        main, sync = term.split(",", 1)
        sel = parse_selector(main, n_inputs)
        sfile, _, sspec = sync.partition(":")
        if not sfile.isdigit():
            raise Gap(f"-map {term}: sync operand is not a file index")
        sel["sync"] = {
            "file": input_id(int(sfile)),
            **({"media": media_of(sspec)} if media_of(sspec) else {}),
        }
        return sel, negate
    parts = term.split(":")
    if not parts[0].isdigit():
        raise Gap(f"-map {term}: index-less selector")
    idx = int(parts[0])
    if idx >= n_inputs:
        raise Gap(f"-map {term}: input {idx} does not exist ({n_inputs} input(s))")
    fid = input_id(idx)
    if len(parts) == 1:
        sel = {"kind": "all", "file": fid}
    elif parts[1] in ("p", "P"):
        sel = {
            "kind": "program" if parts[1] == "p" else "program_id",
            "file": fid,
            "program": int(parts[2]) if len(parts) > 2 else 0,
        }
    elif parts[1] in MEDIA_WORDS:
        sel = {"kind": "media", "file": fid, "media": media_of(parts[1])}
        if len(parts) > 2:
            sel["index"] = int(parts[2])
    elif parts[1].isdigit():
        sel = {"kind": "stream_index", "file": fid, "index": int(parts[1])}
    else:
        raise Gap(f"-map {term}: selector form the parser does not know")
    return sel, negate


def render_selector(sel: dict, negate: bool = False) -> str:
    k = sel["kind"]
    base = input_index(sel["file"])
    if k == "all":
        term = base
    elif k == "media":
        w = next(key for key, v in MEDIA_WORDS.items() if v == sel["media"])
        term = f"{base}:{w}" + (f":{sel['index']}" if "index" in sel else "")
    elif k == "stream_index":
        term = f"{base}:{sel['index']}"
    elif k in ("program", "program_id"):
        term = f"{base}:{'p' if k == 'program' else 'P'}:{sel['program']}"
    else:
        raise Gap(f"selector kind {k} is not renderable")
    sync = sel.get("sync")
    if sync:
        term += "," + input_index(sync["file"])
        if "media" in sync:
            term += ":" + next(key for key, v in MEDIA_WORDS.items() if v == sync["media"])
    return ("-" + term) if negate else term


def record_written(owner: dict, token: str, value: str) -> None:
    """Remember an option exactly as the person wrote it, on the IR node that owns it.

    The IR models options semantically (`rc.crf`, `options.pix_fmt`), and a printer that
    re-derives argv from the model renames and drops. Measured on this corpus: a bare
    `-crf 23` came back as `-crf:v 23`, and `-pix_fmt`, `-ar`, `-ch_layout`, `-r`,
    `-fps_mode`, `-force_key_frames`, `-pass`, `-passlogfile` came back absent. A command
    line the SDK was asked to run is not the SDK's to rewrite, so the written token travels
    with the value and the printer emits that. The semantic maps stay, because validation
    reads them; `written` is the printer's contract, and the round-trip gate's spelling
    check is what proves the contract holds.
    """
    written = owner.setdefault("written", [])
    for w in written:
        if w["token"] == token:
            w["value"] = value
            return
    written.append({"token": token, "value": value})


def parse(argv: list[str]) -> tuple[dict, list[str]]:
    if argv and Path(argv[0]).name.startswith("ffmpeg"):
        argv = argv[1:]
    gaps: list[str] = []
    ir: dict = {
        "ir_version": "1.0.0",
        "generator": {
            "name": "ir_roundtrip",
            "version": "0.0-spec",
            "source": shlex.join(["ffmpeg", *argv]),
        },
        "inputs": [],
        "outputs": [],
    }
    pin: dict = {}  # buffered input options, committed by the next -i
    pout: dict = {}  # buffered output options, committed by the next filename
    pad_streams: list = []  # `-map [pad]` streams: the graph may be written after them
    map_at: list = []  # the output's `-map` arguments in written order
    pfield: list = []  # spec-less per-stream CLI fields: they belong to every stream,
    # and the streams are not all declared yet
    seen_input = False

    def graph_for_chain(spec: str, media: str) -> tuple:
        """A per-stream filter chain becomes a real graph: decode -> filters -> label.

        Names and arguments are typed by the generated surface, so a filter this build
        lacks, or an option it does not declare, raises FilterGap and stays raw instead
        of becoming an IR node that nothing validates.
        """
        pairs = filters.parse_chain(spec)
        graphs = ir.setdefault("graphs", [])
        gi = len(graphs)
        nodes: list = [
            {
                "kind": "decode",
                "id": f"d{gi}",
                "input": "in0",
                "select": {"kind": "media", "file": "in0", "media": media, "index": 0},
            }
        ]
        links: list = []
        prev = f"d{gi}"
        for k, one in enumerate(pairs):
            nid = f"n{gi}_{k}"
            node: dict = {"kind": "filter", "id": nid, "filter": one.name, "options": one.options}
            spelling = {}
            if one.positional:
                spelling["positional"] = one.positional
            if one.aliases:
                spelling["aliases"] = one.aliases
            if spelling:
                node["spelling"] = spelling
            nodes.append(node)
            links.append(
                {
                    "from": {"node": prev, "pad": 0, "media": media},
                    "to": {"node": nid, "pad": 0, "media": media},
                }
            )
            prev = nid
        pad = f"{media[0]}{gi}"
        nodes.append({"kind": "label", "id": f"l{gi}", "media": media, "as": pad})
        links.append(
            {
                "from": {"node": prev, "pad": 0, "media": media},
                "to": {"node": f"l{gi}", "pad": 0, "media": media},
            }
        )
        graphs.append(
            {"id": f"g{gi}", "nodes": nodes, "links": links, "spelling": {"per_stream": True}}
        )
        return f"g{gi}", pad

    PER_STREAM_OUT = "__per_stream_out"

    def graph_for_labelled(spec: str, media: str) -> tuple:
        """A per-stream chain that labels its own pads: `split[s0][s1];...;paletteuse`.

        ffmpeg hands such a chain one implicit input and one implicit output, so it is the
        same graph `-filter_complex` builds with the ends named. The IR names them, records
        the names, and strips them on the way out, so the chain comes back as `-vf` text.
        """
        letter = {"video": "v", "audio": "a", "subtitle": "s", "data": "d"}[media]
        gid = graph_for_complex(f"[0:{letter}]{spec}[{PER_STREAM_OUT}]")
        g = next(x for x in ir["graphs"] if x["id"] == gid)
        g["spelling"]["per_stream"] = True
        g["spelling"]["per_stream_labels"] = {"input": f"0:{letter}", "output": PER_STREAM_OUT}
        return gid, PER_STREAM_OUT

    def graph_for_complex(spec: str) -> str:
        """A `-filter_complex` string becomes a real graph: typed filters, pads as links.

        A pad the graph produced is a link; a pad that consumes a stream is a decode node.
        Both keep the text that was written, because `[0:v]` and a generated label name one
        pad and only one of them is what the person typed.
        """
        chains = filters.parse_graph(spec)
        graphs = ir.setdefault("graphs", [])
        gi = len(graphs)
        nodes: list = []
        links: list = []
        produced: dict = {}  # written label -> (node, pad, media)
        decode_for: dict = {}
        consumed = {w for ch in chains for w in ch.inputs}
        written_chains: list = []
        labels_in: dict = {}
        labels_out: dict = {}

        def pad_src(written: str):
            if written in produced:
                return produced[written]
            parts = written.split(":")
            if not parts[0].isdigit() or len(parts) < 2 or parts[1] not in PAD_MEDIA:
                raise filters.FilterGap(f"pad `[{written}]` is not `<input>:<v|a|s>[:index]`")
            if written in decode_for:
                return decode_for[written]
            fid = input_id(int(parts[0]))
            media = PAD_MEDIA[parts[1]]
            did = f"d{gi}_{len(decode_for)}"
            nodes.append(
                {
                    "kind": "decode",
                    "id": did,
                    "input": fid,
                    "select": {
                        "kind": "media",
                        "file": fid,
                        "media": media,
                        "index": int(parts[2]) if len(parts) > 2 else 0,
                    },
                }
            )
            decode_for[written] = (did, 0, media)
            return decode_for[written]

        seq = 0
        for ch in chains:
            first = ch.inputs[0] if ch.inputs else ""
            letter = first.split(":")[1] if len(first.split(":")) > 1 else ""
            media = (
                PAD_MEDIA[letter]
                if letter in PAD_MEDIA
                else produced[first][2]
                if first in produced
                else "video"
            )
            prev, ids = None, []
            for one in ch.filters:
                seq += 1
                nid = f"n{gi}_{seq}"
                node = {"kind": "filter", "id": nid, "filter": one.name, "options": one.options}
                nsp = {}
                if one.positional:
                    nsp["positional"] = one.positional
                if one.aliases:
                    nsp["aliases"] = one.aliases
                if nsp:
                    node["spelling"] = nsp
                nodes.append(node)
                ids.append(nid)
                if prev is None:
                    labels_in[nid] = list(ch.inputs)
                    for pad_i, w in enumerate(ch.inputs):
                        f_node, f_pad, f_media = pad_src(w)
                        links.append(
                            {
                                "from": {"node": f_node, "pad": f_pad, "media": f_media},
                                "to": {"node": nid, "pad": pad_i, "media": f_media},
                            }
                        )
                else:
                    links.append(
                        {
                            "from": {"node": prev[0], "pad": prev[1], "media": prev[2]},
                            "to": {"node": nid, "pad": 0, "media": prev[2]},
                        }
                    )
                prev = (nid, 0, media)
            labels_out[ids[-1]] = list(ch.outputs)
            for oi, lab in enumerate(ch.outputs):
                produced[lab] = (ids[-1], oi, media)
            written_chains.append(ids)
        for lab, (nid, pad, media) in produced.items():
            if lab in consumed:
                continue
            lid = f"l{gi}_" + re.sub(r"[^A-Za-z0-9_]", "_", lab)
            nodes.append({"kind": "label", "id": lid, "media": media, "as": lab})
            links.append(
                {
                    "from": {"node": nid, "pad": pad, "media": media},
                    "to": {"node": lid, "pad": 0, "media": media},
                }
            )
        graphs.append(
            {
                "id": f"g{gi}",
                "nodes": nodes,
                "links": links,
                "spelling": {
                    "chains": written_chains,
                    "labels_in": labels_in,
                    "labels_out": labels_out,
                },
            }
        )
        return f"g{gi}"

    def set_stream_path(st: dict, path: str, base: str, v: str) -> None:
        """Write a ledger-named IR path (`streams[].rc.two_pass.passes`) onto one stream.

        The ledger names the path; the schema owns it. A path the schema does not have
        is a bug in this function, not a licence to write an off-schema field.
        """
        record_written(st, base, v)
        tail = path.split("streams[].", 1)[1].split(".")
        if tail == ["force_key_frames"]:
            items = split_ts_list(v)
            fkb = {"at": items}
            if "source" in items:
                fkb["source"] = True
            st["force_key_frames"] = fkb
            return
        node = st
        for part in tail[:-1]:
            node = node.setdefault(part, {})
        key = tail[-1]
        node[key] = int(v) if key == "passes" else scalar(v)

    def stream_for(media: str | None) -> dict:
        streams = pout.setdefault("streams", [])
        for s in streams:
            if media is None:
                return s
            if s.get("media") == media:
                return s
            if ((s.get("source") or {}).get("select") or {}).get("media") == media:
                return s
        if not streams and media is None:
            s = {"source": {"select": {"kind": "all", "file": "in0"}}}
            streams.append(s)
            return s
        s = {"media": media, "source": {"select": {"kind": "media", "file": "in0", "media": media}}}
        streams.append(s)
        return s

    i = 0
    while i < len(argv):
        tok = argv[i]

        def val(flag: str = tok) -> str:
            nonlocal i
            if i + 1 >= len(argv):
                raise Gap(f"{flag} has no value")
            i += 1
            return argv[i]

        if not tok.startswith("-") or tok == "-":
            if not seen_input:
                raise Gap(f"{tok!r} appears before any -i")
            out: dict = {"id": f"out{len(ir['outputs'])}", "url": tok}
            for k, (kind, idx) in enumerate(map_at):
                pout[kind + "s"][idx]["map_index"] = k
            map_at = []
            out.update(pout)
            pout = {}
            for path, base, v in pfield:
                streams = out.setdefault("streams", [])
                if not streams:
                    streams.append({"source": {"select": {"kind": "all", "file": "in0"}}})
                for st in streams:
                    set_stream_path(st, path, base, v)
            pfield = []
            ir["outputs"].append(out)
            i += 1
            continue

        base, spec = split_spec(tok)
        media = media_of(spec)
        # A bare encoder flag can precede the first -map. Keep it with its
        # media even when the first row is a different track or a graph pad.
        if seen_input and spec is None:
            if base in {"-ar", "-ac", "-sample_fmt", "-channel_layout", "-ch_layout"}:
                media = "audio"
            elif base in {
                "-pix_fmt", "-g", "-gop", "-keyint_min", "-crf", "-preset", "-tune",
                "-x264-params", "-x265-params", "-svtav1-params", "-sc_threshold", "-fps_mode",
                "-r", "-fpsmax", "-enc_time_base", "-aspect", "-cq", "-row-mt", "-deadline", "-cpu-used",
            }:
                media = "video"

        if tok == "-i":
            url = val()
            inp: dict = {"id": input_id(len(ir["inputs"])), "url": url}
            inp.update(pin)
            pin = {}
            ir["inputs"].append(inp)
            seen_input = True
        elif tok in ("-ss", "-to", "-t"):
            v = val()
            key = {"-ss": "at", "-to": "to", "-t": "duration"}[tok]
            tgt = pin.setdefault("seek", {}) if not seen_input else pout.setdefault("seek", {})
            tgt[key] = v
            if key == "at":
                tgt["mode"] = "input" if not seen_input else "output"
        elif tok == "-f":
            (pin if not seen_input else pout)["format"] = val()
        elif tok == "-map":
            term = val()
            if term.startswith("["):
                pad = term.strip("[]")
                st = {"source": {"graph": "", "pad": pad}}
                pout.setdefault("streams", []).append(st)
                pad_streams.append((st, pad))
                map_at.append(("stream", len(pout["streams"]) - 1))
            else:
                sel, neg = parse_selector(term, len(ir["inputs"]) + 1)
                pout.setdefault("mappings", []).append(
                    {"select": sel, **({"negate": True} if neg else {})}
                )
                map_at.append(("mapping", len(pout["mappings"]) - 1))
        elif base in ("-c", "-codec") and seen_input:
            v = val()
            if (spec and (spec.isdigit() or ":" in spec)) or pout.get("raw"):
                # Keep ordinal overrides and any later codec flags in order.
                # Folding them into a media-wide setting can change every track.
                pout.setdefault("raw", []).extend([tok, v])
            elif media:
                stream_for(media)["codec"] = v
            elif spec is None:
                pout["codec_default"] = v
            else:
                raise Gap(f"{tok}: stream specifier {spec} is not a media type")
        elif base in ("-c", "-codec") and not seen_input:
            v = val()
            if media:
                pin.setdefault("decoders", []).append({"media": media, "codec": v})
            else:
                pin["codec_default"] = v
        elif base in ("-acodec", "-vcodec", "-scodec", "-dcodec"):
            m = {"-acodec": "audio", "-vcodec": "video", "-scodec": "subtitle", "-dcodec": "data"}[
                base
            ]
            if pout.get("raw"):
                pout["raw"].extend([tok, val()])
                i += 1
                continue
            st = stream_for(m)
            st["codec"] = val()
            # The alias is the person's spelling, and `-vcodec` must come back as
            # `-vcodec`: an SDK that renames the options in a command line it was asked to
            # run has changed the command, not just its representation.
            st["codec_spelling"] = tok
        elif tok in MEDIA_FLAGS.values():
            m = MEDIA_WORDS[FLAG_MEDIA[tok]]
            pout.setdefault("media_policies", {})[m] = "disable"
        elif tok in ("-vf", "-af"):
            v = val()
            m = "video" if tok == "-vf" else "audio"
            st = stream_for(m)
            try:
                gid, pad = (graph_for_labelled(v, m) if "[" in v
                            else graph_for_chain(v, m))
                st["source"] = {"graph": gid, "pad": pad}
            except filters.FilterGap as e:
                st["filter_string"] = v
                gaps.append(f"{tok} kept as a raw fragment: {e}")
        elif tok == "-filter_complex":
            v = val()
            try:
                graph_for_complex(v)
            except filters.FilterGap as e:
                ir.setdefault("graphs", []).append(
                    {"id": f"g{len(ir['graphs'])}", "raw": v, "raw_exports": {}}
                )
                gaps.append(f"-filter_complex kept verbatim: {e}")
        elif tok == "-map_metadata":
            v = val()
            if v.startswith("-"):
                pout["metadata_strip"] = True
            else:
                src = v.split(":")[0]
                pout.setdefault("map_metadata", []).append({"from": input_id(int(src))})
        elif tok == "-map_chapters":
            v = val()
            pout["map_chapters"] = None if v.startswith("-") else input_id(int(v))
        elif base == "-metadata":
            kv = val()
            if spec and spec.startswith("s:"):
                media = media_of(spec[2:])
            if spec:
                st = stream_for(media)
                k, _, v = kv.partition("=")
                st.setdefault("metadata", []).append({"key": k, "value": v})
            else:
                k, _, v = kv.partition("=")
                pout.setdefault("metadata", []).append({"key": k, "value": v})
        elif base == "-disposition":
            pairs = val()
            st = stream_for(media)
            st["disposition"] = parse_disposition(pairs)
        elif base == "-bsf":
            st = stream_for(media)
            for b in val().split(","):
                name, _, rest = b.partition("=")
                e: dict = {"filter": name}
                if rest:
                    e["options"] = {
                        p.split("=", 1)[0]: p.split("=", 1)[1] for p in rest.split(":") if "=" in p
                    }
                st.setdefault("bitstream_filters", []).append(e)
        elif base == "-frames":
            v = val()
            stream_for(media)["frames"] = int(v)
            record_written(stream_for(media), tok, v)
        elif base in RATE_CTRL:
            key = RATE_CTRL[base]
            v = val()
            rc = stream_for(media).setdefault("rc", {})
            rc[key] = int(v) if v.lstrip("-").isdigit() else v
            if key == "crf":
                rc["mode"] = "crf"
            elif key == "bitrate":
                rc.setdefault("mode", "abr")
            elif key == "qscale":
                rc["mode"] = "qscale"
            record_written(stream_for(media), tok, v)
            if base != CANONICAL_SPELLING[key]:
                rc["spelling"] = rc.get("spelling", {}) | {key: base}
                gaps.append(
                    f"{base} is the {key} knob spelled by this codec; the IR "
                    "records the spelling so the encoder's own name survives"
                )
        elif seen_input and i + 1 < len(argv) and (
            base == "-pix_fmt"
            or (base == "-enc_time_base" and (
                argv[i + 1] in ("filter", "demux") or re.fullmatch(r"\d+:\d+", argv[i + 1])
            ))
            or (base == "-fps_mode" and argv[i + 1] == "passthrough")
        ):
            # CLI stream properties are not encoder-private AVOptions.
            v = val()
            owner = stream_for(media)
            owner[base[1:]] = v
            record_written(owner, tok, v)
        elif base in (
            "-r",
            "-fpsmax",
            "-fps_mode",
            "-aspect",
            "-pix_fmt",
            "-ar",
            "-ac",
            "-sample_fmt",
            "-channel_layout",
            "-ch_layout",
            "-tag",
            "-profile",
            "-level",
            "-preset",
            "-tune",
            "-crf",
            "-gop",
            "-g",
            "-keyint_min",
            "-x264-params",
            "-x265-params",
            "-svtav1-params",
            "-movflags",
            "-fflags",
            "-flags",
            "-strict",
            "-compression_level",
            "-cpu-used",
            "-deadline",
            "-row-mt",
            "-vsync",
            "-sc_threshold",
            "-analyzeduration",
            "-probesize",
            "-framerate",
            "-safe",
            "-reconnect",
            "-cq",
        ):
            v = val()
            key = base.lstrip("-")
            if not seen_input:
                owner = pin
            elif base in ("-movflags", "-fflags"):
                # Format flags apply to the muxer, including for stream copy.
                owner = pout
            else:
                owner = stream_for(media)
            opts = owner.setdefault("options", {})
            # -ac is a CLI channel count. libavcodec accepts the corresponding
            # default channel layout (1c = mono, 2c = stereo). Keep the original
            # flag and value in written for exact CLI emission.
            if seen_input and media == "audio" and base == "-ac" and v.isdigit():
                opts["ch_layout"] = f"{int(v)}c"
            else:
                if seen_input and media == "audio" and base == "-channel_layout":
                    key = "ch_layout"
                opts[key] = int(v) if v.lstrip("-").isdigit() else v
            record_written(owner, tok, v)
        elif tok == "-shortest":
            pout.setdefault("shortest", {})["enabled"] = True
            if (
                i + 1 < len(argv)
                and not argv[i + 1].startswith("-")
                and not (argv[i + 1].startswith("/") or "." in argv[i + 1])
            ):
                pout["shortest"]["buffer_duration"] = val()
        elif tok in ("-y", "-n"):
            # Global in the CLI, per-output in the IR. ffmpeg accepts -y in an output
            # group, so the compiled argv is legal, and the asymmetry is documented in
            # SPEC.md §5 rather than reported as a gap on every other command.
            pout["on_exists"] = "overwrite" if tok == "-y" else "fail"
        elif tok == "-progress":
            # The URL is caller-side plumbing, and it is still what the person typed: the
            # IR records it in `url`, `run()` may override the sink, and the compiled argv
            # writes the token back. Dropping it is how a command line comes home changed.
            ir.setdefault("progress", {})["enabled"] = True
            ir["progress"]["url"] = val()
        elif tok in ("-stream_loop", "-loop"):
            pin["loops"] = int(val())
        elif tok == "-itsoffset":
            pin["ts_offset"] = val()
        elif tok == "-re":
            pin["read_rate"] = {"native": True}
        elif base == "-hwaccel" or base in ("-hwaccel_device", "-hwaccel_output_format"):
            hw = pin.setdefault("hwaccel", {})
            key = {
                "-hwaccel": "name",
                "-hwaccel_device": "device",
                "-hwaccel_output_format": "output_format",
            }[base]
            hw[key] = val()
        elif tok in (
            "-find_stream_info",
            "-copy_unknown",
            "-ignore_unknown",
            "-recast_media",
            "-thread_queue_size",
            "-seek_timestamp",
            "-accurate_seek",
        ):
            key = base.lstrip("-")
            if tok in FLAGS:
                pin[key] = True
            else:
                pin[key] = val()
        elif base in GLOBAL_SPELLINGS:
            key = base.lstrip("-")
            if tok in FLAGS:
                ir.setdefault("global", {})[key] = True
            else:
                ir.setdefault("global", {})[key] = val()
            gaps.append(
                f"{tok} is a process knob: global in the CLI, and an SDK run() argument in the SDK"
            )
        elif tok in FLAGS:
            pass
        else:
            entry = ledger_index().get(base)
            ir_field = (entry or {}).get("ir_field", "")
            alias = (entry or {}).get("alias_of", "")
            if entry and entry["class"] == "alias" and alias.startswith("-"):
                gaps.append(f"{tok} is the CLI alias of {alias}; parsed as {alias}")
                argv[i] = alias
                continue
            if alias.startswith("streams[].") and "=" in alias:
                # A semantic alias: -q is the encoder's own quality scale, which the IR
                # models as rate control, not as an untyped option bag.
                path, literal = alias.split("=", 1)
                v = val()
                rc = stream_for(media).setdefault("rc", {})
                rc["mode"] = literal
                rc["qscale"] = scalar(v)
                rc.setdefault("spelling", {})["qscale"] = base
                record_written(stream_for(media), tok, v)
            elif ir_field.startswith("streams[]."):
                v = val()
                if spec:
                    set_stream_path(stream_for(media), ir_field, base, v)
                else:
                    pfield.append((ir_field, base, v))
            elif entry and entry["class"] in ("meta", "out-of-scope"):
                if entry.get("help", "").lstrip().startswith("<"):
                    val()
                gaps.append(
                    f"{tok} is {entry['class']} in the ledger: "
                    + entry.get("reason", "the SDK answers it a different way")
                )
            elif (not entry and base.lstrip("-") in avoption_names()) or (
                entry and entry["class"] in ("avoption", "cli-only", "ir-field")
            ):
                # An AVOption this build exposes. Its home in the IR is the options map,
                # verbatim: a spec-less muxer option stays output-scoped, which is how
                # ffmpeg read it.
                v = val()
                key = base.lstrip("-")
                if spec:
                    owner = stream_for(media)
                else:
                    owner = pin if not seen_input else pout
                owner.setdefault("options", {})[key] = scalar(v)
                record_written(owner, tok, v)
            else:
                if i + 1 < len(argv) and not argv[i + 1].startswith("-"):
                    val()
                gaps.append(f"unparsed option {tok}")
        i += 1

    exports = {}
    for g in ir.get("graphs", []):
        for n in g.get("nodes", []):
            if n.get("kind") == "label":
                exports[n.get("as")] = g["id"]
        for lab in g.get("raw_exports", {}):
            exports[lab] = g["id"]
    for st, pad in pad_streams:
        if pad in exports:
            st["source"]["graph"] = exports[pad]
        else:
            st["source"]["graph"] = "g0"
            gaps.append("-map [pad] binds a stream to a graph pad, which needs graph resolution")

    if pout:
        gaps.append("output options with no output file after them: " + ",".join(sorted(pout)))
    if not ir["outputs"]:
        raise Gap("no output file")
    return ir, gaps


def emit_written(written: list[dict]) -> list[str]:
    """The argv form of recorded options: the token the person wrote, then the value."""
    out: list[str] = []
    for w in written:
        out += [w["token"], str(w["value"])]
    return out


def require_ir_version(ir: dict) -> None:
    if ir.get("ir_version") != "1.0.0":
        raise ValueError(f"Unsupported IR version {ir.get('ir_version')!r}. Expected 1.0.0.")


def emit(ir: dict) -> list[str]:
    require_ir_version(ir)
    out: list[str] = []
    raw_argv = ir.get("raw_argv") or {}
    out += list(raw_argv.get("pre") or [])
    for k, v in sorted((ir.get("global") or {}).items()):
        if k == "log_level":
            out += ["-loglevel", str(v)]
        elif k == "hw_devices":
            for dev in v:
                spec = f"{dev['type']}={dev['name']}"
                out += ["-init_hw_device", spec]
        elif k == "options":
            for ok, ov in sorted((v or {}).items()):
                out += [f"-{ok}", str(ov)]
        elif isinstance(v, bool):
            if v:
                out.append(f"-{k}")
        else:
            out += [f"-{k}", str(v)]
    graphs = ir.get("graphs", [])

    for inp in ir.get("inputs", []):
        sk = inp.get("seek") or {}
        for key, flag in (("at", "-ss"), ("to", "-to"), ("duration", "-t")):
            if key in sk:
                out += [flag, sk[key]]
        if "format" in inp:
            out += ["-f", inp["format"]]
        if "loops" in inp:
            out += ["-stream_loop", str(inp["loops"])]
        if "ts_offset" in inp:
            out += ["-itsoffset", inp["ts_offset"]]
        if inp.get("read_rate", {}).get("native"):
            out.append("-re")
        hw = inp.get("hwaccel") or {}
        for key, flag in (
            ("name", "-hwaccel"),
            ("device", "-hwaccel_device"),
            ("output_format", "-hwaccel_output_format"),
        ):
            if key in hw:
                out += [flag, hw[key]]
        if "codec_default" in inp:
            out += ["-c", inp["codec_default"]]
        for dec in inp.get("decoders", []):
            out += [f"-c{spec_suffix(dec.get('media'))}", dec["codec"]]
        for key, v in sorted((inp.get("options") or {}).items()):
            out += [f"-{key}", str(v)]
        for k in ("find_stream_info", "copy_unknown", "ignore_unknown", "recast_media"):
            if inp.get(k) is True:
                out.append(f"-{k}")
        if "thread_queue_size" in inp:
            out += ["-thread_queue_size", str(inp["thread_queue_size"])]
        out += ["-i", inp["url"]]

    for g in graphs:
        if "raw" in g:
            out += ["-filter_complex", g["raw"]]
        elif not linear_chain(graphs, g.get("id")) and not per_stream_string(graphs, g.get("id")):
            # A per-stream chain writes itself back as -vf/-af, where the person put it.
            spec = complex_graph_string(g)
            if spec:
                out += ["-filter_complex", spec]
    prog = ir.get("progress", {})
    if prog.get("enabled"):
        out += ["-nostats", "-progress", prog.get("url") or "pipe:2"]

    for o in ir.get("outputs", []):
        # `-map` order *is* output stream order, so the maps go back in written order.
        maps = [
            (
                m.get("map_index", 10_000 + i),
                ["-map", render_selector(m["select"], m.get("negate", False))],
            )
            for i, m in enumerate(o.get("mappings", []))
        ]
        for i, s in enumerate(o.get("streams", [])):
            src = s.get("source") or {}
            if ("graph" in src and linear_chain(graphs, src["graph"]) is None
                    and not per_stream_string(graphs, src["graph"])):
                maps.append((s.get("map_index", 10_000 + i), ["-map", f"[{src['pad']}]"]))
        for _, toks in sorted(maps, key=lambda t: t[0]):
            out += toks
        if o.get("metadata_strip"):
            out += ["-map_metadata", "-1"]
        for m in o.get("map_metadata", []):
            out += ["-map_metadata", input_index(m["from"])]
        if "map_chapters" in o:
            out += [
                "-map_chapters",
                "-1" if o["map_chapters"] is None else input_index(o["map_chapters"]),
            ]
        for md in o.get("metadata", []):
            out += ["-metadata", f"{md['key']}={md['value']}"]
        pol = o.get("media_policies") or {}
        for word, media in MEDIA_WORDS.items():
            if pol.get(media) == "disable":
                out.append(MEDIA_FLAGS[word])
        if "codec_default" in o:
            out += ["-c", o["codec_default"]]
        if o.get("written"):
            out += emit_written(o["written"])
        else:
            # Spec-less muxer options stay spec-less: `-hls_time 4` scopes to the format.
            for k, v in sorted((o.get("options") or {}).items()):
                out += [f"-{k}", str(v)]
        # Graph outputs list concrete tracks in mapping order. Scope encoder
        # settings per media ordinal, preserving original CLI option spellings.
        counts = Counter(s.get("media") for s in o.get("streams", []))
        ordinals = Counter()
        for s in o.get("streams", []):
            media = s.get("media")
            if not media:
                sel = (s.get("source") or {}).get("select") or {}
                if sel.get("kind") == "media":
                    media = sel.get("media")
            sfx = spec_suffix(media)
            if media and counts[media] > 1 and ir.get("generator", {}).get("source") == "Graph":
                sfx += f":{ordinals[media]}"
                ordinals[media] += 1
            written = s.get("written") or []
            if "codec" in s:
                out += [s.get("codec_spelling") or f"-c{sfx}", s["codec"]]
            if "pix_fmt" in s and not any(w["token"].startswith("-pix_fmt") for w in written):
                out += [f"-pix_fmt{sfx}", s["pix_fmt"]]
            if "filter_string" in s:
                out += ["-af" if media == "audio" else "-vf", s["filter_string"]]
            src = s.get("source") or {}
            chain = linear_chain(graphs, src.get("graph")) or per_stream_string(
                graphs, src.get("graph")
            )
            if chain:
                out += ["-af" if media == "audio" else "-vf", chain]
            if not written:
                for key in ("enc_time_base", "fps_mode"):
                    if key in s:
                        out += [f"-{key}{sfx}", str(s[key])]
            if not written and "frames" in s:
                out += [f"-frames{sfx}", str(s["frames"])]
            if not written and "force_key_frames" in s:
                out += [f"-force_key_frames{sfx}", ",".join(s["force_key_frames"]["at"])]
            rc = s.get("rc") or {}
            spell = rc.get("spelling") or {}
            for key in sorted(rc) if not written else []:
                if key in ("mode", "spelling", "two_pass"):
                    continue
                name = spell.get(key) or CANONICAL_SPELLING[key]
                out += [f"{name}{sfx}", str(rc[key])]
            tp = rc.get("two_pass") or {}
            if not written and "passes" in tp:
                out += [f"-pass{sfx}", str(tp["passes"])]
            if not written and "log_prefix" in tp:
                out += [f"-passlogfile{sfx}", tp["log_prefix"]]
            if written:
                out += emit_written(written)
            else:
                for k, v in sorted((s.get("options") or {}).items()):
                    out += [f"-{k}{sfx}", str(v)]
            for b in s.get("bitstream_filters", []):
                opts = ":".join(f"{k}={v}" for k, v in sorted((b.get("options") or {}).items()))
                out += [f"-bsf{sfx}", b["filter"] + (f"={opts}" if opts else "")]
            if "disposition" in s and not written:
                disp = s["disposition"]
                if "all" in disp:
                    out += [
                        f"-disposition{sfx}",
                        disp.get("spelling") or ("all" if disp["all"] else "none"),
                    ]
                    continue
                flags = sorted(k for k, v in disp.items() if v)
                neg = sorted(f"{k}:{int(v)}" for k, v in disp.items() if not v)
                out += [f"-disposition{sfx}", ",".join(flags + neg)]
            out += list(s.get("raw") or [])
        for s in o.get("streams", []):
            media = s.get("media")
            if not media:
                sel = (s.get("source") or {}).get("select") or {}
                if sel.get("kind") == "media":
                    media = sel.get("media")
            sfx = spec_suffix(media)
            for md in s.get("metadata", []):
                out += [f"-metadata:s{sfx}:0", f"{md['key']}={md['value']}"]
        sk = o.get("seek") or {}
        for key, flag in (("at", "-ss"), ("to", "-to"), ("duration", "-t")):
            if key in sk:
                out += [flag, sk[key]]
        if o.get("shortest", {}).get("enabled"):
            out.append("-shortest")
            if "buffer_duration" in o["shortest"]:
                out += ["-shortest", o["shortest"]["buffer_duration"]]
        if "format" in o:
            out += ["-f", o["format"]]
        if o.get("on_exists") == "overwrite":
            out.append("-y")
        out += list(o.get("raw") or [])
        out.append(o["url"])
    out += list(raw_argv.get("post") or [])
    return out


def canon(ir: dict) -> dict:
    """The comparison form: generator provenance and graph padding are not
    pipeline state, so a re-parse of emitted argv is allowed to differ in them."""

    def walk(o):
        if isinstance(o, dict):
            return {
                k: walk(v)
                for k, v in sorted(o.items())
                if k not in ("generator", "source", "raw_exports")
            }
        if isinstance(o, list):
            return [walk(v) for v in o]
        return o

    return walk(ir)


def schema_validator():
    """The corpus's parsed IR is checked against ir.schema.json when jsonschema is
    importable, so a real command line is evidence about the model and not only
    about the parser."""
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        return None
    schema = json.loads((ROOT / "ir" / "ir.schema.json").read_text())
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def load_corpus(path: str) -> list[dict]:
    rows = []
    for n, line in enumerate(Path(path).read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as e:
            raise SystemExit(f"{path}:{n}: malformed corpus line: {e}")
    return rows


def cli_option_names() -> frozenset:
    """Every token the CLI reads as an option: the ledger's documented switches, plus every
    name this build's AVOption tables expose.

    The spelling check needs both. `-ss` is documented; `-crf` is not — it is an encoder's
    AVOption that ffmpeg's generic option handler accepts, and it is exactly the kind of
    token a printer re-derives into `-crf:v`.
    """
    names = {e["name"] for e in json.loads((ROOT / "ledger" / "ledger.json").read_text())["cli_options"]}
    names |= {f"-{n}" for n in avoption_names()}
    return frozenset(n for n in names if n.startswith("-"))


def spelling_drift(argv: list, emitted: list, known: frozenset) -> tuple[list, list]:
    """Options the compiled argv lost, and options it invented. Order is not drift: ffmpeg
    reads a per-output group as a set of keyed options. A rename or a drop is."""
    a = Counter(t for t in argv if t in known)
    b = Counter(t for t in emitted if t in known)
    return sorted((a - b).elements()), sorted((b - a).elements())


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--strict", action="store_true", help="fail on a gap, not only a break")
    ap.add_argument("--show", metavar="ID", help="dump IR + emitted argv for one command")
    ap.add_argument("--corpus", default=str(CORPUS))
    a = ap.parse_args()

    rows = load_corpus(a.corpus)
    validator = schema_validator()
    ok = gap = fail = bad_ir = skipped = 0
    renamed = 0
    known = cli_option_names()
    gaps_seen: dict[str, int] = {}
    lines: list[str] = []

    for row in rows:
        argv = row["argv"]
        # A command naming a filter this build was compiled without is a portability
        # fact about the box, not a hole in the parser: say which, and skip it.
        missing = [r for r in row.get("build_requires", []) if not filters.surface_has(r)]
        if missing:
            skipped += 1
            lines.append(f"SKIP  {row['id']:<26s} this build has no " + ", ".join(missing))
            continue
        try:
            ir1, g1 = parse(argv)
            argv2 = emit(ir1)
            ir2, g2 = parse(argv2)
            argv3 = emit(ir2)
        except (Gap, ValueError, IndexError, KeyError) as e:
            fail += 1
            lines.append(f"BREAK {row['id']:<26s} {e}")
            continue
        lost, gained = spelling_drift(argv, argv2, known)
        if lost or gained:
            renamed += 1
            fail += 1
            lines.append(
                f"RENAME {row['id']:<25s} wrote {lost}, the compiled argv says {gained}"
            )
        ir_errs = []
        if validator is not None:
            ir_errs = sorted(validator.iter_errors(ir1), key=lambda e: list(e.absolute_path))
            for e in ir_errs[:3]:
                path = "/".join(str(x) for x in e.absolute_path) or "(root)"
                key = f"IR shape: {path.split('/')[0]}:{path.split('/')[1] if '/' in path else ''}"
                gaps_seen[key] = gaps_seen.get(key, 0) + 1
        gaps = sorted(set(g1) | set(g2))
        for g in gaps:
            key = g.split(" ")[2] if g.startswith("unparsed option") else g.split(" ")[0]
            gaps_seen[key] = gaps_seen.get(key, 0) + 1
        if argv2 != argv3 or canon(ir1) != canon(ir2):
            fail += 1
            lines.append(f"BREAK {row['id']:<26s} round-trip is not stable")
            if a.show == row["id"]:
                lines += [
                    "  argv in : " + shlex.join(argv),
                    "  argv out: " + shlex.join(argv2),
                    "  argv 2nd: " + shlex.join(argv3),
                ]
            continue
        if ir_errs:
            bad_ir += 1
            first = ir_errs[0]
            path = "/".join(str(x) for x in first.absolute_path) or "(root)"
            lines.append(
                f"IRBAD {row['id']:<26s} {len(ir_errs)} schema errors, first at "
                f"{path}: {first.message[:110]}"
            )
        elif gaps:
            gap += 1
            lines.append(f"GAP   {row['id']:<26s} " + " | ".join(gaps))
        else:
            ok += 1
            lines.append(f"ok    {row['id']:<26s} {len(argv2)} tokens")
        if a.show == row["id"]:
            lines.append("  argv out: " + shlex.join(argv2))
            lines.append("  IR: " + json.dumps(ir1, sort_keys=True)[:1400])

    print("\n".join(lines))
    total = len(rows)
    print("argv<->IR is half of the P0 gate; byte-identical output media is the other half.")
    if gaps_seen:
        print("\ngap queue, ranked (each is a named parser or IR feature):")
        for k, n in sorted(gaps_seen.items(), key=lambda x: (-x[1], x[0])):
            print(f"  {n:2d}  {k}")
    scored = total - skipped
    print(
        f"argv spelling: {scored - renamed} of {scored} commands return every option token "
        f"they went in with" + (f", {renamed} renamed or dropped one" if renamed else "")
    )
    print(
        f"\nargv round-trip: {ok} clean, {gap} with gaps, {bad_ir} with IR the schema "
        f"rejects, {fail} broken, {skipped} skipped (entity absent from this build), "
        f"of {total}"
        + ("" if validator else "  (jsonschema not importable: IR not schema-checked)")
    )
    if fail:
        return 1
    return 1 if (a.strict and gap) else 0


if __name__ == "__main__":
    sys.exit(main())
