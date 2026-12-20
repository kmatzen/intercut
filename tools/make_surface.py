#!/usr/bin/env python3
"""Generate the typed option surface from the probe: SPEC.md §4, §10 (P1).

    python3 tools/make_surface.py [--check]

Reads build/av_probe.tsv (tools/build_probe.sh) and the live census, writes
surface/surface.json for tools/validate_surface.py, and commits two small
reviewable artifacts: surface/manifest.json (counts, fingerprints, the named
limits) and surface/SURFACE.md (the same, rendered).

The join rules (measured, SPEC.md §4): a const attaches to the options that declare its
`(class, unit)` — by unit, by qualified-unit tail, or by option name; a format's
comma-separated aliases share one table; and a kind's generic table (AVCodecContext,
AVFormatContext, AVFilter) belongs to every object of that kind. An orphan const is a
lost enum, so S2 refuses it.

Gates this tool owns:
  S1 every generated option name is a probe row; nothing is invented.
  S2 every const attaches to a parent option (no lost enums).
  S3 named types stay under the opaque cap; the opaque list is published.
  S4 the probe and the census agree on the build, and the manifest records both.
  S5 every encoder, decoder, filter, muxer and demuxer the census lists has a table.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import census  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SURFACE_DIR = ROOT / "surface"
SURFACE_PATH = SURFACE_DIR / "surface.json"
INDEX_DIR = ROOT / "build" / "surface-index"
MANIFEST_PATH = SURFACE_DIR / "manifest.json"
DOC_PATH = SURFACE_DIR / "SURFACE.md"

OPAQUE_TYPES = {"UNKNOWN", "-"}
OPAQUE_CAP = 80
ORPHAN_CAP = 0

DEVICE = (
    "a libavdevice input device: `ffmpeg -demuxers` lists it (361 names) and "
    "`av_demuxer_iterate()` in the probe yields 359, so its options are absent. Devices "
    "need the device registry walked, not just the demuxer iterator (SPEC.md §10 P1.1)."
)

# Declared, dated gaps: named in the manifest, so a new one still reddens the gate.
EXCEPTIONS = {
    ("muxer", "audiotoolbox"): (
        "`ffmpeg -muxers` lists the AudioToolbox device muxer, `av_muxer_iterate()` does "
        "not yield it on this build (183 vs 184, measured 2026-12-30), so no probe table "
        "exists for it and its options cannot be typed from introspection."
    ),
    ("demuxer", "avfoundation"): DEVICE,
    ("demuxer", "lavfi"): DEVICE,
}

# avio wrapper protocols declare no options: avio_protocol_get_class() answers NULL for
# every one of them (measured 2026-12-30), so a URL using one is typed through the
# protocol it wraps.
WRAPPER = "an avio wrapper protocol: it declares no options of its own."
for _p in (
    "concat",
    "concatf",
    "data",
    "gopher",
    "gophers",
    "hls",  # FFmpeg 7 exposes the wrapper without a private option class.
    "httpproxy",
    "md5",
    "mmsh",
    "mmst",
    "tee",
):
    EXCEPTIONS[("protocol", _p)] = WRAPPER
OBJECT_KINDS = ("encoder", "decoder", "filter", "muxer", "demuxer", "protocol")

# the generic table of a kind is accepted by every object of that kind
BASE_TABLE = {
    "encoder": "AVCodecContext",
    "decoder": "AVCodecContext",
    "muxer": "AVFormatContext",
    "demuxer": "AVFormatContext",
    "filter": "AVFilter",
}


def names_of(object_name: str) -> list[str]:
    """ffmpeg names a format with its aliases in one string (`mov,mp4,m4a,3gp,3g2,mj2`),
    while the census lists each alias as its own format; both must reach one table."""
    return [n for n in object_name.split(",") if n]


def dedupe(items: list) -> list:
    """Order-preserving dedupe: the join's output must not depend on hash seeding."""
    out, seen = [], set()
    for it in items:
        if it and it not in seen:
            seen.add(it)
            out.append(it)
    return out


def tail_of(unit: str) -> str:
    """`avctx.profile` is `profile` as seen through the child that declares it."""
    return unit.split(".", 1)[1] if "." in unit else unit


def attach_key(cls: str, unit: str) -> tuple[str, str]:
    return (cls, unit)


def build(rows: list[dict]) -> tuple[dict, dict]:
    """(kind, object) -> the option map that object accepts, via the three joins that
    this build actually uses: alias-shared format tables, per-kind generic tables, and
    consts attached by `(class, unit)`, which a child may qualify (`avctx.profile`)."""
    objects: dict[tuple[str, str], dict] = {}
    consts: dict[tuple[str, str], list[dict]] = defaultdict(list)
    stats = Counter()

    def target(kind: str, alias: str) -> dict:
        return objects.setdefault((kind, alias), {"class": None, "classes": [], "options": {}})

    for r in rows:
        for alias in names_of(r["object"]):
            obj = target(r["object_kind"], alias)
            if r["class"] != "-" and r["class"] not in obj["classes"]:
                obj["classes"].append(r["class"])
                if obj["class"] is None:
                    obj["class"] = r["class"]
            if r["option"] == "-":
                continue
            if r["type"] == "const":
                continue
            obj["options"].setdefault(
                r["option"],
                {
                    "type": r["type"],
                    "class": r["class"],
                    "unit": r["unit"],
                    "default": r["default"] if r["default_src"] == "value" else None,
                    "default_src": r["default_src"],
                    "min": r["min"] or None,
                    "max": r["max"] or None,
                    # offset: ffmpeg's positional-argument numbering key. Options that
                    # share an offset are aliases and share one positional slot.
                    "flags": r["flags"],
                    "offset": r["offset"],
                    "help": r["help"],
                    "values": [],
                },
            )
        if r["type"] == "const":
            for u in dedupe([r["unit"], tail_of(r["unit"])]):
                consts[attach_key(r["class"], u)].append(r)
            stats["consts"] += 1

    for kind, base in BASE_TABLE.items():
        table = objects.get(("class", base))
        if table is None:
            stats["missing_base_tables"] += 1
            continue
        for (k, name), obj in objects.items():
            if k != kind:
                continue
            for opt_name, o in table["options"].items():
                if opt_name not in obj["options"]:
                    obj["options"][opt_name] = dict(o, values=[])
            for c in table["classes"]:
                if c not in obj["classes"]:
                    obj["classes"].append(c)

    used = set()
    distinct: dict[tuple[str, str], dict] = {}
    for (kind, name), obj in objects.items():
        for opt_name, o in obj["options"].items():
            stats["options"] += 1
            d = distinct.setdefault((o["class"], opt_name), o)
            if d is o:
                if o["type"] in OPAQUE_TYPES:
                    stats["opaque"] += 1
                if o["default"] is not None:
                    stats["defaults"] += 1
                if o["min"] is not None or o["max"] is not None:
                    stats["ranges"] += 1
            # Set iteration over strings is hash-seeded, and the const tables that
            # qualify a unit (`avctx.profile`, the filter's own `profile`) carry the same
            # names with different help text. Iterating a set picked a different one per
            # process, so the surface was not reproducible. Fixed priority: exact unit,
            # qualified tail, option name, name tail — ffmpeg's own table order inside
            # each, first spelling of a (name, value) wins.
            for cls in dedupe([*obj["classes"], o["class"]]):
                for unit in dedupe([o["unit"], tail_of(o["unit"]), opt_name, tail_of(opt_name)]):
                    if not unit:
                        continue
                    key = attach_key(cls, unit)
                    for c in consts.get(key, []):
                        used.add((cls, unit, c["option"]))
                        v = {"name": c["option"], "value": c["default"], "help": c["help"]}
                        if any(x["name"] == v["name"] for x in o["values"]):
                            stats["const_spelling_collisions"] += 1
                            continue
                        o["values"].append(v)
        obj["values_are_merged"] = True

    seen = set()
    for key, crows in consts.items():
        for c in crows:
            if (key[0], key[1], c["option"]) not in used:
                stats["orphan_consts"] += 1
                if key not in seen:
                    seen.add(key)
                    objects.setdefault(
                        ("class", c["object"]),
                        {"class": key[0], "classes": [key[0]], "options": {}, "orphan_consts": []},
                    ).setdefault("orphan_consts", []).append(
                        {
                            "name": c["option"],
                            "unit": key[1],
                            "class": key[0],
                            "value": c["default"],
                        }
                    )
            else:
                stats["attached_consts"] += 1
    stats["objects_without_options"] = sum(1 for o in objects.values() if not o["options"])
    return objects, dict(stats)


def shard_name(kind: str, name: str) -> str:
    return f"{kind}__{name.replace('/', '_').replace(',', '_')}.json"


def write_index(objects: dict, directory: Path) -> int:
    """One small file per object: a pipeline names a handful of objects, and a 41 MB
    document cannot be read inside a 100 ms budget. Generated and gitignored;
    surface.json stays the committed, reviewable artifact."""
    directory.mkdir(parents=True, exist_ok=True)
    for (kind, name), obj in objects.items():
        (directory / shard_name(kind, name)).write_text(json.dumps(obj))
    names: dict[str, list[str]] = {}
    for kind, name in objects:
        names.setdefault(kind, []).append(name)
    (directory / "_names.json").write_text(json.dumps({k: sorted(v) for k, v in names.items()}))
    # The file-level vocabulary is the same for every pipeline: the generic format
    # context plus every protocol table. Cold, 32 shard reads cost more than the whole
    # validation budget, so they ship merged into one read.
    io_opts = dict(objects[("class", "AVFormatContext")]["options"])
    for (kind, name), obj in objects.items():
        if kind == "protocol":
            for k, v in obj["options"].items():
                io_opts.setdefault(k, v)
    (directory / "_io.json").write_text(json.dumps(io_opts))
    return len(objects)


def manifest(
    objects: dict,
    stats: dict,
    probe_meta: dict,
    snap: dict,
    opaque: list[dict],
    orphans: list[dict],
) -> dict:
    per_kind = Counter(k for k, _ in objects)
    types = Counter(o["type"] for obj in objects.values() for o in obj["options"].values())
    enums = sum(1 for obj in objects.values() for o in obj["options"].values() if o["values"])
    ranged = sum(
        1
        for obj in objects.values()
        for o in obj["options"].values()
        if o["min"] is not None or o["max"] is not None
    )
    defaults = sum(
        1 for obj in objects.values() for o in obj["options"].values() if o["default"] is not None
    )
    return {
        "schema_version": 1,
        "build": snap["build"],
        "probe": probe_meta,
        "census_fingerprint": snap["census_fingerprint"],
        "objects": len(objects),
        "objects_per_kind": dict(sorted(per_kind.items())),
        "options": stats.get("options", 0),
        "distinct_class_options": len(
            {(o["class"], n) for obj in objects.values() for n, o in obj["options"].items()}
        ),
        "consts": stats.get("consts", 0),
        "attached_consts": stats.get("attached_consts", 0),
        "orphan_consts": stats.get("orphan_consts", 0),
        "orphan_examples": orphans[:20],
        "objects_without_options": stats.get("objects_without_options", 0),
        "options_with_default": defaults,
        "options_with_range": ranged,
        "options_with_enum": enums,
        "opaque_options": stats.get("opaque", 0),
        "opaque_cap": OPAQUE_CAP,
        "index_shards": len(objects),
        "opaque_examples": opaque[:20],
        "type_histogram": dict(sorted(types.items(), key=lambda kv: (-kv[1], kv[0]))),
    }


def render_doc(m: dict) -> str:
    lines = [
        "# Generated option surface",
        "",
        "Generated by `tools/make_surface.py` from `build/av_probe.tsv`",
        "(tools/av_probe.c, SPEC.md §4). Commit the manifest and this file;",
        "`surface.json` is the machine artifact the gate regenerates.",
        "",
        f"- build: ffmpeg {m['build']['ffmpeg_version']}, `{m['build']['config_hash']}`",
        f"- probe: {m['probe']['ffmpeg']}, libs {', '.join(m['probe']['libs'])}",
        f"- census fingerprint: `{m['census_fingerprint']}`",
        "",
        f"| objects | {m['objects']} | options | {m['options']} |",
        "| --- | --- | --- | --- |",
    ]
    for k, v in m["objects_per_kind"].items():
        lines.append(f"| {k} | {v} | | |")
    lines += [
        "",
        f"- options with a native default: **{m['options_with_default']}**",
        f"- options with a native range: **{m['options_with_range']}**",
        f"- options with an enum (attached consts): **{m['options_with_enum']}**",
        f"- const rows: {m['consts']}, attached {m['attached_consts']}, "
        f"orphaned **{m['orphan_consts']}**",
        f"- objects with no options at all: {m['objects_without_options']}",
        f"- opaque options: {m['opaque_options']} (cap {m['opaque_cap']})",
        "",
        "## Types",
        "",
        "| type | options |",
        "| --- | --- |",
    ]
    for t, n in list(m["type_histogram"].items())[:18]:
        lines.append(f"| `{t}` | {n} |")
    lines += [
        "",
        "Read `surface/manifest.json` for the full histogram, the orphan",
        "examples, and the opaque examples.",
        "",
    ]
    return "\n".join(lines)


def gates(m: dict, objects: dict, cap: dict, *, out=None) -> list[str]:
    fails = []
    if m["orphan_consts"] > ORPHAN_CAP:
        ex = "; ".join(
            f"{o['class']}/{o['name']}(unit {o['unit']})" for o in m["orphan_examples"][:6]
        )
        fails.append(
            f"S2 {m['orphan_consts']} const rows have no parent option "
            f"(cap {ORPHAN_CAP}): each one is an enum value the generated "
            f"surface would silently drop. e.g. {ex}"
        )
    if m["opaque_options"] > m["opaque_cap"]:
        fails.append(
            f"S3 {m['opaque_options']} options have no expressible base type "
            f"(cap {m['opaque_cap']}): the schema would type them as anything"
        )
    if m["probe"]["ffmpeg"] != m["build"]["ffmpeg_version"]:
        fails.append(
            f"S4 probe linked ffmpeg {m['probe']['ffmpeg']}, census read "
            f"{m['build']['ffmpeg_version']}: the surface would mix builds"
        )
    missing = []
    present = {(k, a) for (k, n) in objects for a in names_of(n)}
    declared = sorted(f"{k}={n}" for (k, n) in EXCEPTIONS if (k, n) not in present)
    have = {k: {name for (kind, name) in objects if kind == k} for k in OBJECT_KINDS}
    lists = {
        "encoder": cap["encoders"],
        "decoder": cap["decoders"],
        "filter": cap["filters"],
        "muxer": cap["muxers"],
        "demuxer": cap["demuxers"],
        "protocol": cap["protocols"],
    }
    lists = {k: sorted({a for n in v for a in names_of(n)}) for k, v in lists.items()}
    for kind, names in lists.items():
        missing += [f"{kind}={n}" for n in names if n not in have[kind]]
    for d in declared:
        k, n = d.split("=", 1)
        print(f"note  S5 {d} has no probe table: {EXCEPTIONS[(k, n)]}", file=out)
    missing = [m for m in missing if tuple(m.split("=", 1)) not in EXCEPTIONS]
    if missing:
        fails.append(
            f"S5 {len(missing)} objects the census lists are absent from the "
            f"surface (e.g. {', '.join(missing[:6])}). An object with no "
            "private options is legal and must still appear, with an empty "
            "table: its absence is what a missing codec looks like."
        )
    return fails


def main(argv: list[str], *, out=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument(
        "--check", action="store_true", help="regenerate in memory and fail on drift or a gate"
    )
    mode.add_argument(
        "--index-only", type=Path, help="write just the validated runtime index to this directory"
    )
    ap.add_argument("--probe", default=str(ROOT / "build" / "av_probe.tsv"))
    a = ap.parse_args(argv)

    rows, probe_meta = census.parse_probe(a.probe)
    objects, stats = build(rows)
    snap = census.snapshot(None)
    opaque = [
        {"object": f"{k}/{name}", "option": name, "type": o["type"]}
        for (k, name), obj in sorted(objects.items())
        for o in obj["options"].values()
        if o["type"] in OPAQUE_TYPES
    ]
    orphans = [
        {"object": f"{k}/{name}", **o}
        for (k, name), obj in sorted(objects.items())
        for o in obj.get("orphan_consts", [])
    ]
    m = manifest(objects, stats, probe_meta, snap, opaque, orphans)
    fails = gates(m, objects, snap["capabilities"], out=out)

    if a.index_only:
        if not fails:
            write_index(objects, a.index_only)
    elif a.check:
        if MANIFEST_PATH.exists():
            committed = json.loads(MANIFEST_PATH.read_text())
            for key in (
                "census_fingerprint",
                "options",
                "objects",
                "attached_consts",
                "orphan_consts",
                "options_with_default",
                "options_with_range",
                "options_with_enum",
                "opaque_options",
            ):
                if committed.get(key) != m.get(key):
                    fails.append(
                        f"manifest is stale: {key} says {committed.get(key)!r}, "
                        f"the live build says {m.get(key)!r} (run "
                        "tools/make_surface.py)"
                    )
        if DOC_PATH.exists() and DOC_PATH.read_text() != render_doc(m):
            fails.append("surface/SURFACE.md is stale (run tools/make_surface.py)")
    else:
        body = {
            "meta": m,
            "objects": {f"{k}/{name}": obj for (k, name), obj in sorted(objects.items())},
        }
        SURFACE_DIR.mkdir(exist_ok=True)
        SURFACE_PATH.write_text(json.dumps(body) + "\n")
        write_index(objects, INDEX_DIR)
        MANIFEST_PATH.write_text(json.dumps(m, indent=2) + "\n")
        DOC_PATH.write_text(render_doc(m))

    print(
        f"surface  {m['objects']} objects, {m['options']} options, "
        f"{m['attached_consts']} enum members, "
        f"{m['options_with_range']} ranges, {m['options_with_default']} defaults, "
        f"{m['opaque_options']} opaque", file=out
    )
    for f in fails:
        print(f"FAIL  {f}", file=out)
    if fails:
        print(f"\nsurface: RED ({len(fails)} failures)", file=out)
        return 1
    print("surface: GREEN" + ("  (check: no drift)" if a.check else "  (written)"), file=out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
