"""Visual DAG inspector for Pipeline IR: renders ASCII, Mermaid, and Graphviz DOT diagrams.

Turns any `.ff` script, IR JSON document, or parsed `ffmpeg` CLI command into a readable
diagram showing every input, decode stream, filter node + options, auto-split fan-out,
media type (`video` / `audio`), and output stream + encoder.
"""

from __future__ import annotations

from typing import Any


def _esc_dot(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _esc_mermaid(s: str) -> str:
    return s.replace('"', "'").replace("[", "(").replace("]", ")")


def _fmt_opts(opts: dict[str, Any] | None, *, limit: int = 4) -> str:
    if not opts:
        return ""
    items = [f"{k}={v}" for k, v in list(opts.items())[:limit]]
    if len(opts) > limit:
        items.append("…")
    return ", ".join(items)


def _node_label(node: dict[str, Any]) -> str:
    kind = node.get("kind", "")
    if kind.startswith("external_"):
        return f"{kind.removeprefix('external_')}: {node['name']}"
    if kind == "decode":
        sel = node.get("select") or {}
        media = sel.get("media", "video")
        idx = sel.get("index", 0)
        return f"decode {node.get('input', 'in0')}:{media[0]}:{idx}"
    if kind == "filter":
        name = node.get("filter", "?")
        opts = _fmt_opts(node.get("options"))
        return f"{name}({opts})" if opts else name
    if kind == "convert":
        parts = [
            f"{k}={node[k]}"
            for k in (
                "pix_fmt",
                "size",
                "color_space",
                "sample_fmt",
                "sample_rate",
                "channel_layout",
            )
            if k in node
        ]
        return f"convert({', '.join(parts)})" if parts else "convert"
    if kind == "raw_filter":
        src = node.get("source", "")
        if len(src) > 36:
            src = src[:33] + "..."
        return f"raw: {src}"
    if kind == "label":
        return f"[{node.get('as', '?')}]"
    return kind or "?"


def _stream_summary(st: dict[str, Any]) -> str:
    parts: list[str] = []
    if st.get("codec"):
        parts.append(st["codec"])
    rc = st.get("rc") or {}
    if rc.get("crf") is not None:
        parts.append(f"crf={rc['crf']}")
    if rc.get("bitrate") is not None:
        parts.append(f"b={rc['bitrate']}")
    if rc.get("qscale") is not None:
        parts.append(f"q={rc['qscale']}")
    if st.get("pix_fmt"):
        parts.append(st["pix_fmt"])
    return " ".join(parts)


def render_ascii(ir: dict[str, Any]) -> str:
    """Render a Pipeline IR as a clean, terminal-friendly ASCII overview and DAG listing."""
    lines: list[str] = []
    title = ir.get("title")
    header = f"Pipeline: {title}" if title else "Pipeline DAG"
    lines.append(header)
    lines.append("=" * len(header))

    if "application" in ir:
        for node in ir["application"]:
            edge = f"{node['from']} -> " if "from" in node else ""
            lines.append(f"{edge}{node['name']} ({node['kind']})")
        return "\n".join(lines) + "\n"

    if ir.get("inputs"):
        lines.append("Inputs:")
    for inp in ir.get("inputs", []):
        extras: list[str] = []
        if inp.get("format"):
            extras.append(f"format={inp['format']}")
        sk = inp.get("seek") or {}
        if "at" in sk:
            extras.append(f"start={sk['at']}")
        if "duration" in sk:
            extras.append(f"dur={sk['duration']}")
        extra_s = f"  ({', '.join(extras)})" if extras else ""
        lines.append(f"  [{inp['id']}] {inp['url']}{extra_s}")

    graphs = ir.get("graphs") or []
    if graphs:
        lines.append("")
        for g in graphs:
            gid = g.get("id", "g0")
            if "raw" in g:
                lines.append(f"Graph {gid} (raw): {g['raw']}")
                continue
            nodes = g.get("nodes", [])
            links = g.get("links", [])
            lines.append(f"Graph {gid} ({len(nodes)} nodes, {len(links)} links):")
            by_id = {n["id"]: n for n in nodes}
            in_map: dict[str, list[dict]] = {n["id"]: [] for n in nodes}
            out_map: dict[str, list[dict]] = {n["id"]: [] for n in nodes}
            for lk in links:
                fn, tn = lk["from"]["node"], lk["to"]["node"]
                if fn in out_map and tn in in_map:
                    out_map[fn].append(lk)
                    in_map[tn].append(lk)
            for n in nodes:
                nid = n["id"]
                kind = n.get("kind")
                if kind in ("decode", "label"):
                    continue
                ins = [
                    f"{lk['from']['node']}:{lk['from'].get('pad', 0)}"
                    for lk in sorted(in_map[nid], key=lambda x: x["to"].get("pad", 0))
                ]
                outs = [
                    f"{by_id[lk['to']['node']].get('as', lk['to']['node'])}"
                    if by_id[lk["to"]["node"]].get("kind") == "label"
                    else f"{lk['to']['node']}:{lk['to'].get('pad', 0)}"
                    for lk in sorted(out_map[nid], key=lambda x: x["from"].get("pad", 0))
                ]
                tag = "SPLIT" if n.get("filter") in ("split", "asplit") else kind.upper()
                media = (
                    out_map[nid][0]["from"].get("media", "?")
                    if out_map[nid]
                    else (in_map[nid][0]["to"].get("media", "?") if in_map[nid] else "?")
                )
                if kind.startswith("external_"):
                    tag = "HOST"
                    if not ir.get("inputs"):
                        media = "sample"
                lines.append(
                    f"  {nid:<9s} [{tag:<6s}|{media:<5s}]  {', '.join(ins) or '(source)':<18s} "
                    f"--> {_node_label(n)} --> {', '.join(outs) or '(sink)'}"
                )

    if ir.get("outputs"):
        lines.extend(["", "Outputs:"])
    for o in ir.get("outputs", []):
        o_extras: list[str] = []
        if o.get("format"):
            o_extras.append(f"format={o['format']}")
        if o.get("codec_default"):
            o_extras.append(f"c={o['codec_default']}")
        if (o.get("options") or {}).get("movflags"):
            o_extras.append(f"movflags={o['options']['movflags']}")
        ex_s = f"  ({', '.join(o_extras)})" if o_extras else ""
        lines.append(f"  [{o['id']}] {o['url']}{ex_s}")
        for st in o.get("streams", []):
            src = st.get("source") or {}
            if "graph" in src:
                from_s = f"{src['graph']}.[{src['pad']}]"
            elif "select" in src:
                sel = src["select"]
                from_s = f"{sel.get('file', 'in0')}:{sel.get('media', 'all')}:{sel.get('index', 0)}"
            else:
                from_s = "?"
            media = st.get("media") or "stream"
            enc = _stream_summary(st)
            enc_s = f"  [{enc}]" if enc else ""
            lines.append(f"      <- {from_s:<18s} ({media}){enc_s}")

    return "\n".join(lines) + "\n"


def render_mermaid(ir: dict[str, Any]) -> str:
    """Render a Pipeline IR as a Mermaid `flowchart LR` diagram (for GitHub/Markdown docs)."""
    lines = ["flowchart LR"]
    lines.append("  classDef input fill:#e8f1ff,stroke:#2b6cb0,color:#1a365d;")
    lines.append("  classDef filter fill:#f7fafc,stroke:#4a5568,color:#1a202c;")
    lines.append("  classDef split fill:#fefcbf,stroke:#b7791f,color:#744210;")
    lines.append("  classDef output fill:#e6fffa,stroke:#2c7a7b,color:#1d4044;")

    for node in ir.get("application", []):
        name = _esc_mermaid(node["name"])
        lines.append(f'  app_{name}["{node["kind"]}: {name}"]')
        if "from" in node:
            lines.append(f'  app_{_esc_mermaid(node["from"])} --> app_{name}')
    for inp in ir.get("inputs", []):
        nid = f"inp_{inp['id']}"
        lbl = _esc_mermaid(f"{inp['id']}: {inp['url']}")
        lines.append(f'  {nid}[("{lbl}")]:::input')

    pad_to_node: dict[tuple[str, str], str] = {}
    for g in ir.get("graphs") or []:
        gid = g.get("id", "g0")
        if "raw" in g:
            nid = f"{gid}_raw"
            lines.append(f'  {nid}["{_esc_mermaid(g["raw"])}"]:::filter')
            for lab in (g.get("raw_exports") or {}).values():
                pad_to_node[(gid, lab)] = nid
            continue
        lines.append(f"  subgraph {gid}")
        nodes = g.get("nodes", [])
        links = g.get("links", [])
        by_id = {n["id"]: n for n in nodes}
        for n in nodes:
            kind = n.get("kind")
            if kind in ("decode", "label"):
                continue
            full_id = f"{gid}_{n['id']}"
            cls = "split" if n.get("filter") in ("split", "asplit") else "filter"
            lbl = _esc_mermaid(_node_label(n))
            lines.append(f'    {full_id}["{lbl}"]:::{cls}')
        lines.append("  end")

        for lk in links:
            fn, tn = lk["from"]["node"], lk["to"]["node"]
            src_n, dst_n = by_id.get(fn), by_id.get(tn)
            if not src_n or not dst_n:
                continue
            media = lk["from"].get("media") or lk["to"].get("media") or ""
            edge_lbl = f"|{media}|" if media else ""
            if src_n.get("kind") == "decode":
                src_ref = f"inp_{src_n['input']}"
            else:
                src_ref = f"{gid}_{fn}"
            if dst_n.get("kind") == "label":
                pad_to_node[(gid, dst_n["as"])] = src_ref
            else:
                dst_ref = f"{gid}_{tn}"
                lines.append(f"  {src_ref} -->{edge_lbl} {dst_ref}")

    for o in ir.get("outputs", []):
        oid = f"out_{o['id']}"
        lbl = _esc_mermaid(f"{o['id']}: {o['url']}")
        lines.append(f'  {oid}[["{lbl}"]]:::output')
        for st in o.get("streams", []):
            src = st.get("source") or {}
            enc = _esc_mermaid(_stream_summary(st) or st.get("media", ""))
            edge_lbl = f"|{enc}|" if enc else ""
            if "graph" in src:
                ref = pad_to_node.get((src["graph"], src["pad"]))
                if ref:
                    lines.append(f"  {ref} -->{edge_lbl} {oid}")
            elif "select" in src:
                fid = src["select"].get("file", "in0")
                lines.append(f"  inp_{fid} -->{edge_lbl} {oid}")

    return "\n".join(lines) + "\n"


def render_dot(ir: dict[str, Any]) -> str:
    """Render a Pipeline IR as a Graphviz DOT digraph."""
    lines = [
        "digraph ffmpeg_pipeline {",
        "  rankdir=LR;",
        '  node [fontname="Helvetica", fontsize=10];',
        '  edge [fontname="Helvetica", fontsize=9];',
    ]
    for node in ir.get("application", []):
        name = _esc_dot(node["name"])
        lines.append(f'  "app_{name}" [label="{node["kind"]}: {name}"];')
        if "from" in node:
            lines.append(f'  "app_{_esc_dot(node["from"])}" -> "app_{name}";')
    for inp in ir.get("inputs", []):
        lbl = _esc_dot(f"{inp['id']}\n{inp['url']}")
        lines.append(
            f'  "inp_{inp["id"]}" [shape=cylinder, style=filled, fillcolor="#e8f1ff", label="{lbl}"];'
        )

    pad_to_node: dict[tuple[str, str], str] = {}
    for g in ir.get("graphs") or []:
        gid = g.get("id", "g0")
        lines.append(f'  subgraph "cluster_{gid}" {{')
        lines.append(f'    label="{_esc_dot(gid)}"; style=dashed; color="#a0aec0";')
        if "raw" in g:
            nid = f"{gid}_raw"
            lines.append(
                f'    "{nid}" [shape=box, style=filled, fillcolor="#f7fafc", label="{_esc_dot(g["raw"])}"];'
            )
            for lab in (g.get("raw_exports") or {}).values():
                pad_to_node[(gid, lab)] = nid
            lines.append("  }")
            continue
        nodes = g.get("nodes", [])
        links = g.get("links", [])
        by_id = {n["id"]: n for n in nodes}
        for n in nodes:
            if n.get("kind") in ("decode", "label"):
                continue
            full_id = f"{gid}_{n['id']}"
            is_split = n.get("filter") in ("split", "asplit")
            fill = "#fefcbf" if is_split else "#f7fafc"
            shape = "diamond" if is_split else "box"
            lines.append(
                f'    "{full_id}" [shape={shape}, style="rounded,filled", fillcolor="{fill}", '
                f'label="{_esc_dot(_node_label(n))}"];'
            )
        lines.append("  }")

        for lk in links:
            fn, tn = lk["from"]["node"], lk["to"]["node"]
            src_n, dst_n = by_id.get(fn), by_id.get(tn)
            if not src_n or not dst_n:
                continue
            media = lk["from"].get("media") or lk["to"].get("media") or ""
            color = (
                "#2b6cb0" if media == "video" else ("#2f855a" if media == "audio" else "#4a5568")
            )
            src_ref = f"inp_{src_n['input']}" if src_n.get("kind") == "decode" else f"{gid}_{fn}"
            if dst_n.get("kind") == "label":
                pad_to_node[(gid, dst_n["as"])] = src_ref
            else:
                lines.append(
                    f'  "{src_ref}" -> "{gid}_{tn}" [label="{_esc_dot(media)}", color="{color}"];'
                )

    for o in ir.get("outputs", []):
        oid = f"out_{o['id']}"
        lbl = _esc_dot(f"{o['id']}\n{o['url']}")
        lines.append(f'  "{oid}" [shape=box3d, style=filled, fillcolor="#e6fffa", label="{lbl}"];')
        for st in o.get("streams", []):
            src = st.get("source") or {}
            enc = _esc_dot(_stream_summary(st) or st.get("media", ""))
            if "graph" in src:
                ref = pad_to_node.get((src["graph"], src["pad"]))
                if ref:
                    lines.append(f'  "{ref}" -> "{oid}" [label="{enc}"];')
            elif "select" in src:
                fid = src["select"].get("file", "in0")
                lines.append(f'  "inp_{fid}" -> "{oid}" [label="{enc}"];')

    lines.append("}")
    return "\n".join(lines) + "\n"
