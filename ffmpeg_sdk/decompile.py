"""Decompile existing ffmpeg CLI commands or Pipeline IR documents into readable `.ff` source."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ffmpeg_sdk._sync import primary_overlays
from ffmpeg_sdk.dsl import CODEC_ALIASES
from ffmpeg_sdk.pipeline import Pipeline

_CODEC_TO_ALIAS: dict[str, tuple[str, str]] = {}
for _alias, (_media, _enc) in CODEC_ALIASES.items():
    if _enc not in _CODEC_TO_ALIAS:
        _CODEC_TO_ALIAS[_enc] = (_alias, _media)

_BITRATE_RE = re.compile(r"^\d+(?:\.\d+)?[kKMG]$")
_TIMECODE_RE = re.compile(r"^\d{1,2}:\d{2}:\d{2}(?:\.\d+)?$")
_TIME_UNIT_RE = re.compile(r"^\d+(?:\.\d+)?(?:ms|s|m|h)$")
_GAIN_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?(?:dB|db)$")
_NUM_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
_SIZE_RE = re.compile(r"^\d+x\d+$")
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_CLI_STREAM_OPTS = frozenset(
    {
        "r",
        "fpsmax",
        "fps_mode",
        "aspect",
        "pix_fmt",
        "ar",
        "ac",
        "sample_fmt",
        "ch_layout",
        "channel_layout",
    }
)
_AUDIO_ONLY_EXTS = frozenset({".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".mka"})
_VIDEO_ONLY_EXTS = frozenset({".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".mjpeg"})
_EXTERNAL_KINDS = ("external_source", "external_transform", "external_sink")


def _fmt_str(s: str) -> str:
    return json.dumps(s)


def _fmt_val(v: Any, *, key: str = "") -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return "null"
    if isinstance(v, (int, float)):
        return str(v)
    s = str(v)
    if key in ("start", "duration", "to", "at", "st", "d"):
        if _TIMECODE_RE.match(s) or _TIME_UNIT_RE.match(s):
            return s
        if _NUM_RE.match(s) and not s.startswith("-"):
            return f"{s}s"
    if _BITRATE_RE.match(s):
        return s
    if _GAIN_RE.match(s) and key == "volume":
        return s
    if _SIZE_RE.match(s) and key in ("size", "s", "grid", "cell"):
        return s
    if _NUM_RE.match(s) and key not in ("url", "file", "filename", "format", "color"):
        return s
    return _fmt_str(s)


def _fmt_filter_call(node: dict[str, Any]) -> str:
    name = node["filter"]
    opts = dict(node.get("options") or {})
    pos_keys = list((node.get("spelling") or {}).get("positional", []))
    args: list[str] = []

    if name == "scale" and "w" in opts and "h" in opts:
        w_s, h_s = str(opts["w"]), str(opts["h"])
        if w_s.isdigit() and h_s.isdigit():
            args.append(f"{w_s}x{h_s}")
            opts.pop("w", None)
            opts.pop("h", None)
            pos_keys = [k for k in pos_keys if k not in ("w", "h")]
    for k in pos_keys:
        if k in opts:
            args.append(_fmt_val(opts.pop(k), key=k))
    for k, v in opts.items():
        args.append(f"{k}: {_fmt_val(v, key=k)}")
    return name if not args else f"{name}({', '.join(args)})"


def _fmt_convert_call(node: dict[str, Any]) -> str:
    parts: list[str] = []
    for k in (
        "pix_fmt",
        "color_space",
        "color_range",
        "algorithm",
        "frame_rate",
        "sample_fmt",
        "sample_rate",
        "channel_layout",
    ):
        if k in node:
            parts.append(f"{k}: {_fmt_val(node[k], key=k)}")
    if "size" in node:
        sz = node["size"]
        if isinstance(sz, dict):
            parts.append(f"size: {sz['w']}x{sz['h']}")
        else:
            parts.append(f"size: {_fmt_val(sz, key='size')}")
    return f"convert({', '.join(parts)})"


def _input_var_name(idx: int, total: int, url: str) -> str:
    if total == 1:
        return "src"
    stem = Path(url).stem
    clean = re.sub(r"[^A-Za-z0-9_]", "_", stem)
    reserved = {"in", "input", "output", "fn", "param", "clip", "grid", "open", "src"}
    if clean and clean[0].isalpha() and clean not in reserved:
        return f"{clean}_{idx}" if idx > 0 else clean
    return f"in{idx}"


def _stream_ref(inp_vars: dict[str, str], sel: dict[str, Any]) -> str:
    var = inp_vars.get(sel.get("file", "in0"), "src")
    if sel.get("kind", "all") == "media":
        media = sel.get("media", "video")
        idx = sel.get("index", 0)
        if idx == 0 and media == "video":
            return f"{var}.v"
        if idx == 0 and media == "audio":
            return f"{var}.a"
        return f'{var}.stream("{media}", {idx})'
    return var


def _codec_expr(st: dict[str, Any], media: str, *, faststart: bool = False) -> str | None:
    codec = st.get("codec")
    if not codec:
        return None
    if codec == "copy":
        return "copy" if media == "any" else f'codec("copy", media: "{media}")'

    rc = st.get("rc") or {}
    opts = dict(st.get("options") or {})
    preset = opts.pop("preset", None)
    pix_fmt = st.get("pix_fmt") or opts.pop("pix_fmt", None)
    for k in list(opts):
        if k in _CLI_STREAM_OPTS:
            opts.pop(k)

    alias_info = _CODEC_TO_ALIAS.get(codec)
    use_alias = alias_info is not None and alias_info[1] == media

    args: list[str] = []
    if rc.get("bitrate") is not None:
        args.append(_fmt_val(rc["bitrate"], key="bitrate"))
    if rc.get("crf") is not None:
        args.append(f"crf: {rc['crf']}")
    if rc.get("qscale") is not None:
        args.append(f"q: {rc['qscale']}")
    if preset is not None:
        args.append(f"preset: {_fmt_str(str(preset))}")
    if pix_fmt is not None and pix_fmt != "yuv420p":
        args.append(f"pix_fmt: {_fmt_str(str(pix_fmt))}")
    if faststart and media == "video":
        args.append("faststart")
    for k, v in sorted(opts.items()):
        if _IDENT_RE.match(k):
            args.append(f"{k}: {_fmt_val(v, key=k)}")

    if use_alias:
        assert alias_info is not None
        alias = alias_info[0]
        return f"{alias}({', '.join(args)})" if args else alias

    head = [_fmt_str(codec), f'media: "{media}"', *args]
    return f"codec({', '.join(head)})"


def _decompile_graph(
    g: dict[str, Any],
    inp_vars: dict[str, str],
    lines: list[str],
    pad_vars: dict[tuple[str, str], tuple[str, str]],
    seq_counter: list[int],
) -> None:
    """Emit `.ff` statements for one IR graph, storing `(var_name, media)` per exported pad."""
    gid = g["id"]
    nodes = g.get("nodes", [])
    links = g.get("links", [])
    if "raw" in g:
        raw_src = g["raw"]
        var = f"raw_{gid}"
        first_in = next(iter(inp_vars.values()), "src")
        lines.append(f"{var} = {first_in}.v |> raw_filter({_fmt_str(raw_src)})")
        for lab in (g.get("raw_exports") or {}).values():
            pad_vars[(gid, lab)] = (var, "video")
        return

    primary = primary_overlays(g)
    by_id = {n["id"]: n for n in nodes}
    in_links: dict[str, list[dict]] = {n["id"]: [] for n in nodes}
    out_links: dict[str, list[dict]] = {n["id"]: [] for n in nodes}
    for lk in links:
        fn, tn = lk["from"]["node"], lk["to"]["node"]
        if fn in out_links and tn in in_links:
            out_links[fn].append(lk)
            in_links[tn].append(lk)

    operations = ("filter", "convert", "raw_filter", *_EXTERNAL_KINDS)
    proc_ids = [n["id"] for n in nodes if n.get("kind") in operations]
    active = [nid for nid in proc_ids if in_links[nid] or out_links[nid]] or proc_ids
    active_set = set(active)

    indeg = {nid: 0 for nid in active}
    succ: dict[str, list[str]] = {nid: [] for nid in active}
    for nid in active:
        for lk in out_links[nid]:
            tn = lk["to"]["node"]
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

    pad_expr: dict[tuple[str, int], str] = {}
    for n in nodes:
        if n.get("kind") == "decode":
            sel = n.get("select") or {
                "file": n["input"],
                "kind": "media",
                "media": "video",
                "index": 0,
            }
            pad_expr[(n["id"], 0)] = _stream_ref(inp_vars, sel)

    def next_var(prefix: str) -> str:
        seq_counter[0] += 1
        return f"{prefix}{seq_counter[0]}"

    def clean_label(raw_name: str) -> str | None:
        if not raw_name or raw_name.startswith("__") or not _IDENT_RE.match(raw_name):
            return None
        if raw_name in inp_vars.values():
            return None
        return raw_name

    for nid in topo:
        node = by_id[nid]
        ins = sorted(in_links[nid], key=lambda lk: lk["to"].get("pad", 0))
        in_refs = [pad_expr[(lk["from"]["node"], lk["from"].get("pad", 0))] for lk in ins]
        outs_by_pad: dict[int, list[dict]] = {}
        for lk in out_links[nid]:
            outs_by_pad.setdefault(lk["from"].get("pad", 0), []).append(lk)
        out_pads = sorted(outs_by_pad) or [0]

        if (
            node.get("kind") == "filter"
            and node.get("filter") in ("split", "asplit")
            and len(in_refs) == 1
        ):
            for p in out_pads:
                pad_expr[(nid, p)] = in_refs[0]
            continue

        if nid in primary:
            pad_expr[(nid, 0)] = in_refs[1]
            continue
        if node["kind"] in _EXTERNAL_KINDS:
            call = f"{node['kind']}({_fmt_str(node['name'])})"
            expr_str = f"{in_refs[0]} |> {call}" if in_refs else call
            if node["kind"] == "external_sink":
                lines.append(expr_str)
                continue
        elif node.get("kind") == "convert":
            call_str = _fmt_convert_call(node)
            expr_str = f"{in_refs[0]} |> {call_str}" if len(in_refs) == 1 else call_str
        elif node.get("kind") == "raw_filter":
            raw_s = _fmt_str(node["source"])
            expr_str = (
                f"{in_refs[0]} |> raw_filter({raw_s})"
                if len(in_refs) == 1
                else f"raw_filter({raw_s})"
            )
        else:
            fname = node["filter"]
            opts = dict(node.get("options") or {})
            if fname == "overlay" and len(in_refs) == 2 and set(opts) <= {"x", "y"}:
                x_v = _fmt_val(opts.get("x", 0), key="x")
                y_v = _fmt_val(opts.get("y", 0), key="y")
                expr_str = (
                    f"{in_refs[0]} // {in_refs[1]}"
                    if x_v == "0" and y_v == "0"
                    else f"{in_refs[0]} // {in_refs[1]} @ ({x_v}, {y_v})"
                )
            elif fname == "overlay" and len(in_refs) == 2:
                if nid in primary.values():
                    opts.pop("ts_sync_mode")
                    opts["sync"] = "primary"
                elif opts.get("ts_sync_mode") == "default":
                    if opts.get("shortest") == 1:
                        del opts["ts_sync_mode"], opts["shortest"]
                        opts["sync"] = "shortest"
                    elif opts.get("eof_action") == "pass" and opts.get("repeatlast") == 0:
                        del opts["ts_sync_mode"], opts["eof_action"], opts["repeatlast"]
                        opts["sync"] = "pass"
                args = [*in_refs, *(f"{k}: {_fmt_val(v, key=k)}" for k, v in opts.items())]
                expr_str = f"overlay({', '.join(args)})"
            elif (
                fname == "concat"
                and len(out_pads) == 2
                and int(opts.get("v", 1)) == 1
                and int(opts.get("a", 0)) == 1
            ):
                pairs = [f"({in_refs[k]}, {in_refs[k + 1]})" for k in range(0, len(in_refs) - 1, 2)]
                expr_str = f"concat([{', '.join(pairs)}], video: true, audio: true)"
            elif fname in ("xstack", "hstack", "vstack", "amix"):
                extra = {k: v for k, v in opts.items() if k != "inputs"}
                kw_s = ", ".join(f"{k}: {_fmt_val(v, key=k)}" for k, v in extra.items())
                expr_str = (
                    f"{fname}([{', '.join(in_refs)}], {kw_s})"
                    if kw_s
                    else f"{fname}([{', '.join(in_refs)}])"
                )
            elif len(in_refs) == 1:
                expr_str = f"{in_refs[0]} |> {_fmt_filter_call(node)}"
            elif len(in_refs) > 1:
                pos_keys = list((node.get("spelling") or {}).get("positional", []))
                arg_parts = [f"[{', '.join(in_refs)}]"]
                rem = dict(opts)
                for k in pos_keys:
                    if k in rem:
                        arg_parts.append(_fmt_val(rem.pop(k), key=k))
                for k, v in rem.items():
                    arg_parts.append(f"{k}: {_fmt_val(v, key=k)}")
                expr_str = f"{fname}({', '.join(arg_parts)})"
            else:
                expr_str = _fmt_filter_call(node)

        total_out_links = sum(len(v) for v in outs_by_pad.values())
        feeds_only_filter = (
            len(out_pads) == 1
            and total_out_links == 1
            and by_id[outs_by_pad[out_pads[0]][0]["to"]["node"]].get("kind")
            in ("filter", "convert", "raw_filter")
            and len(in_refs) <= 1
            and "//" not in expr_str
        )
        if feeds_only_filter:
            next_node = by_id[outs_by_pad[out_pads[0]][0]["to"]["node"]]
            if next_node.get("kind") == "filter" and next_node.get("filter") in ("split", "asplit"):
                feeds_only_filter = False

        if feeds_only_filter:
            pad_expr[(nid, out_pads[0])] = expr_str
        elif len(out_pads) == 1:
            preferred = None
            for lk in outs_by_pad.get(out_pads[0], []):
                tn = by_id.get(lk["to"]["node"])
                if tn and tn.get("kind") == "label":
                    preferred = clean_label(tn.get("as", ""))
                    if preferred:
                        break
            var = preferred or next_var("s")
            lines.append(f"{var} = {expr_str}")
            pad_expr[(nid, out_pads[0])] = var
        else:
            vars_out = []
            for p in out_pads:
                preferred = None
                for lk in outs_by_pad.get(p, []):
                    tn = by_id.get(lk["to"]["node"])
                    if tn and tn.get("kind") == "label":
                        preferred = clean_label(tn.get("as", ""))
                        if preferred:
                            break
                vars_out.append(preferred or next_var("s"))
            lines.append(f"({', '.join(vars_out)}) = {expr_str}")
            for p, vname in zip(out_pads, vars_out):
                pad_expr[(nid, p)] = vname

    for n in nodes:
        if n.get("kind") == "label":
            inc = in_links[n["id"]]
            if inc:
                lk = inc[0]
                src_node = by_id.get(lk["from"]["node"])
                src_pad = lk["from"].get("pad", 0)
                media = n.get("media") or lk["from"].get("media") or "video"
                if (
                    src_node
                    and src_node.get("kind") == "filter"
                    and src_node.get("filter") == "concat"
                ):
                    v_n = int((src_node.get("options") or {}).get("v", 1))
                    media = "video" if src_pad < v_n else "audio"
                elif (
                    src_node
                    and src_node.get("kind") == "filter"
                    and src_node.get("filter")
                    in (
                        "amix",
                        "apad",
                        "loudnorm",
                        "volume",
                        "afade",
                        "atrim",
                        "asetpts",
                        "volumedetect",
                        "asplit",
                    )
                ):
                    media = "audio"
                pad_vars[(gid, n["as"])] = (
                    pad_expr[(lk["from"]["node"], src_pad)],
                    media,
                )


def decompile_ir(ir: dict[str, Any]) -> str:
    """Decompile a Pipeline IR dictionary into readable `.ff` source code."""
    lines: list[str] = []
    if ir.get("title"):
        lines.append(f"# {ir['title']}")
        lines.append("")

    if "application" in ir:
        Pipeline.from_ir(ir).check()
        for node in ir["application"]:
            name, kind = node["name"], node["kind"]
            prefix = "" if kind == "sink" else f"port_{name} = "
            parent = "" if kind == "source" else f"port_{node['from']} |> "
            lines.append(f'{prefix}{parent}external_{kind}("{name}")')
        return "\n".join(lines) + "\n"

    inputs = ir.get("inputs", [])
    inp_vars: dict[str, str] = {}
    used_names: set[str] = set()
    for idx, inp in enumerate(inputs):
        base = _input_var_name(idx, len(inputs), inp["url"])
        name = base
        k = 1
        while name in used_names:
            name = f"{base}_{k}"
            k += 1
        used_names.add(name)
        inp_vars[inp["id"]] = name

        in_args = [_fmt_str(inp["url"])]
        if inp.get("format"):
            in_args.append(f"format: {_fmt_str(inp['format'])}")
        sk = inp.get("seek") or {}
        if "at" in sk:
            in_args.append(f"start: {_fmt_val(sk['at'], key='start')}")
        if "duration" in sk:
            in_args.append(f"duration: {_fmt_val(sk['duration'], key='duration')}")
        if "to" in sk:
            in_args.append(f"to: {_fmt_val(sk['to'], key='to')}")
        if "loops" in inp:
            in_args.append(f"loops: {inp['loops']}")
        if "ts_offset" in inp:
            in_args.append(f"ts_offset: {_fmt_val(inp['ts_offset'], key='at')}")
        if (inp.get("read_rate") or {}).get("native"):
            in_args.append("read_rate_native: true")
        if inp.get("options"):
            opt_entries = ", ".join(
                f"{_fmt_str(k)}: {_fmt_val(v, key=k)}" for k, v in sorted(inp["options"].items())
            )
            in_args.append(f"options: {{{opt_entries}}}")
        lines.append(f"{name} = open({', '.join(in_args)})")

    if inputs:
        lines.append("")

    pad_vars: dict[tuple[str, str], tuple[str, str]] = {}
    seq_counter = [0]
    for g in ir.get("graphs", []):
        _decompile_graph(g, inp_vars, lines, pad_vars, seq_counter)
    if ir.get("graphs"):
        lines.append("")

    for out in ir.get("outputs", []):
        url = out["url"]
        suffix = Path(url).suffix.lower() if "://" not in url else ""
        fmt = out.get("format") or ""
        pol = out.get("media_policies") or {}
        streams = out.get("streams", [])
        mappings = out.get("mappings", [])
        out_opts = dict(out.get("options") or {})
        faststart = out_opts.get("movflags") == "+faststart"
        if faststart:
            out_opts.pop("movflags", None)

        v_expr: str | None = None
        a_expr: str | None = None
        v_stream_ir: dict[str, Any] | None = None
        a_stream_ir: dict[str, Any] | None = None

        def _merge_stream(dst: dict[str, Any] | None, src_s: dict[str, Any]) -> dict[str, Any]:
            if dst is None:
                return dict(src_s)
            merged = dict(dst)
            for k in ("codec", "pix_fmt", "frames"):
                if src_s.get(k) is not None and merged.get(k) is None:
                    merged[k] = src_s[k]
            if src_s.get("rc"):
                merged["rc"] = {**(merged.get("rc") or {}), **src_s["rc"]}
            if src_s.get("options"):
                merged["options"] = {**(merged.get("options") or {}), **src_s["options"]}
            return merged

        for s in streams:
            src = s.get("source") or {}
            if "graph" in src:
                info = pad_vars.get((src["graph"], src["pad"]))
                if info is not None:
                    var_name, pad_media = info
                    if pad_media == "audio":
                        a_expr = var_name
                        a_stream_ir = _merge_stream(a_stream_ir, s)
                    else:
                        v_expr = var_name
                        v_stream_ir = _merge_stream(v_stream_ir, s)
                continue
            media = s.get("media")
            if media is None and "select" in src and src["select"].get("kind") == "media":
                media = src["select"].get("media")
            if media == "video":
                v_stream_ir = _merge_stream(v_stream_ir, s)
                if v_expr is None and "select" in src:
                    v_expr = _stream_ref(inp_vars, src["select"])
            elif media == "audio":
                a_stream_ir = _merge_stream(a_stream_ir, s)
                if a_expr is None and "select" in src:
                    a_expr = _stream_ref(inp_vars, src["select"])

        for m in mappings:
            if m.get("negate"):
                sel_m = m.get("select", {})
                if sel_m.get("media") == "audio":
                    a_expr = None
                elif sel_m.get("media") == "video":
                    v_expr = None
                continue
            sel = m.get("select") or {}
            if sel.get("kind") == "media":
                if sel.get("media") == "video" and v_expr is None:
                    v_expr = _stream_ref(inp_vars, sel)
                elif sel.get("media") == "audio" and a_expr is None:
                    a_expr = _stream_ref(inp_vars, sel)

        if pol.get("video") == "disable" or suffix in _AUDIO_ONLY_EXTS:
            v_expr = None
        if (
            pol.get("audio") == "disable"
            or suffix in _VIDEO_ONLY_EXTS
            or fmt in ("image2", "image2pipe", "gif")
        ):
            a_expr = None

        default_var = inp_vars.get("in0", "src")
        if v_expr is None and a_expr is None:
            if pol.get("video") != "disable" and suffix not in _AUDIO_ONLY_EXTS:
                v_expr = f"{default_var}.v"
            if (
                pol.get("audio") != "disable"
                and suffix not in _VIDEO_ONLY_EXTS
                and fmt not in ("image2", "image2pipe", "gif")
            ):
                a_expr = f"{default_var}.a"
        elif (
            v_expr is not None
            and a_expr is None
            and pol.get("audio") != "disable"
            and not mappings
            # Callback graphs explicitly select every encoded stream.
            and ir.get("ir_version") != "1.2.0"
            and suffix not in _VIDEO_ONLY_EXTS
            and fmt not in ("image2", "image2pipe", "gif", "null")
            and url not in ("-", "/dev/null")
            and len(inputs) == 1
        ):
            a_expr = f"{default_var}.a"

        if v_expr == f"{default_var}.v" and a_expr == f"{default_var}.a":
            target_expr = default_var
        elif v_expr is not None and a_expr is not None:
            target_expr = f"clip(video: {v_expr}, audio: {a_expr})"
        elif v_expr is not None:
            target_expr = v_expr
        elif a_expr is not None:
            target_expr = a_expr
        else:
            target_expr = default_var

        block_items: list[str] = []
        if out.get("codec_default") == "copy":
            block_items.append("copy")
            if faststart:
                block_items.append("faststart")
        else:
            if v_expr is not None:
                vc = _codec_expr(v_stream_ir or {}, "video", faststart=faststart)
                if vc:
                    block_items.append(vc)
                elif faststart:
                    block_items.append("faststart")
            if a_expr is not None:
                ac = _codec_expr(a_stream_ir or {}, "audio")
                if ac:
                    block_items.append(ac)
            if v_stream_ir and v_stream_ir.get("frames") is not None:
                block_items.append(f"video_frames: {v_stream_ir['frames']}")

        if fmt:
            block_items.append(f"format: {_fmt_str(fmt)}")
        sk_o = out.get("seek") or {}
        if "at" in sk_o:
            block_items.append(f"start: {_fmt_val(sk_o['at'], key='start')}")
        if "duration" in sk_o:
            block_items.append(f"duration: {_fmt_val(sk_o['duration'], key='duration')}")
        if "to" in sk_o:
            block_items.append(f"to: {_fmt_val(sk_o['to'], key='to')}")
        if out.get("metadata_strip"):
            block_items.append("metadata_strip: true")
        if (out.get("shortest") or {}).get("enabled"):
            block_items.append("shortest")
        if out.get("on_exists") == "overwrite":
            block_items.append("overwrite")
        if out_opts:
            opt_entries = ", ".join(
                f"{_fmt_str(k)}: {_fmt_val(v, key=k)}" for k, v in sorted(out_opts.items())
            )
            block_items.append(f"options: {{{opt_entries}}}")

        block_str = f" {{ {', '.join(block_items)} }}" if block_items else " {}"
        lines.append(f"{target_expr} -> {_fmt_str(url)}{block_str}")

    return "\n".join(lines).rstrip() + "\n"


def to_dsl(source: Pipeline | dict[str, Any] | str | list[str]) -> str:
    """Decompile a `Pipeline`, IR dict, or `ffmpeg` CLI command into readable `.ff` source."""
    if isinstance(source, Pipeline):
        return decompile_ir(source.to_ir())
    if isinstance(source, dict):
        return decompile_ir(source)
    return decompile_ir(Pipeline.from_cli(source).to_ir())
