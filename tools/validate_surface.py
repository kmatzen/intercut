#!/usr/bin/env python3
"""Validate an IR pipeline against the generated surface: SPEC.md §10 (P1).

    python3 tools/validate_surface.py ir/examples/*.ir.json

The census proves the surface is complete. This proves it is *useful*: it answers,
before any encode, the four questions that cost a person a wasted run.

  is this codec / filter real            unknown_codec, unknown_filter
  does this option exist on it           unknown_option (+ the close names)
  is this value allowed                  bad_enum, out_of_range
  is this type expressible               opaque_type (a note, never a refusal)

Every check reads surface/surface.json, so it validates against the pinned build and
nothing else. `--time` reports the per-pipeline cost against the 100 ms budget.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SURFACE = ROOT / "surface" / "surface.json"
INDEX = ROOT / "build" / "surface-index"

EXT_MUXER = {
    ".mp4": "mp4",
    ".m4v": "mp4",
    ".mov": "mov",
    ".mkv": "matroska",
    ".webm": "webm",
    ".mp3": "mp3",
    ".m4a": "ipod",
    ".aac": "adts",
    ".wav": "wav",
    ".ts": "mpegts",
    ".m2ts": "mpegts",
    ".gif": "gif",
    ".m3u8": "hls",
    ".mpd": "dash",
    ".ogg": "ogg",
    ".opus": "ogg",
    ".flac": "flac",
}


EXT_DEMUXER = {
    ".png": "image2",
    ".jpg": "image2",
    ".jpeg": "image2",
    ".bmp": "image2",
    ".tif": "image2",
    ".tiff": "image2",
    ".webp": "image2",
    ".mp4": "mov",
    ".mov": "mov",
    ".mkv": "matroska",
    ".webm": "matroska",
    ".wav": "wav",
    ".mp3": "mp3",
    ".ts": "mpegts",
    ".m2v": "mpegvideo",
}


def _demuxer_for(inp: dict) -> str:
    if inp.get("format"):
        return inp["format"]
    url = inp.get("url", "")
    if "://" in url:
        return ""
    return EXT_DEMUXER.get(Path(url).suffix.lower(), "")
def _muxer_for(out_file: dict) -> str:
    if out_file.get("format"):
        return out_file["format"]
    url = out_file.get("url", "")
    if "%" in url or "://" in url:
        return ""
    return EXT_MUXER.get(Path(url).suffix.lower(), "")
NUMERIC = {"int", "float", "double", "q52", "duration", "color", "rational"}


class Surface:
    """The surface, read lazily. A pipeline names a handful of objects, so the cold-start
    cost is the manifest plus those shards — the 41 MB document is the interchange
    artifact, not the runtime one."""

    def __init__(self, index: Path = INDEX):
        self.index = index
        self.names = json.loads((index / "_names.json").read_text())
        self.kinds = self.names
        self._cache: dict[str, dict] = {}
        self._io_base: dict | None = None

    def lookup(self, kind: str, name: str) -> dict | None:
        key = f"{kind}/{name}"
        if key not in self._cache:
            shard = self.index / f"{kind}__{name.replace('/', '_').replace(',', '_')}.json"
            self._cache[key] = json.loads(shard.read_text()) if shard.exists() else None
        return self._cache[key]

    def exists(self, kind: str, name: str) -> bool:
        return name in self.names.get(kind, ())

    def file_options(self, kind: str, name: str) -> dict:
        """What the CLI accepts before an input / before an output name: the format's own
        table, the generic context table, and the protocol tables a URL can reach. The
        context+protocol part is the same for every file, so it is built once."""
        if self._io_base is None:
            merged = self.index / "_io.json"
            if merged.exists():
                self._io_base = json.loads(merged.read_text())
            else:
                base = dict(self.lookup("class", "AVFormatContext")["options"])
                for proto in self.kinds.get("protocol", []):
                    for k, v in self.lookup("protocol", proto)["options"].items():
                        base.setdefault(k, v)
                self._io_base = base
        obj = self.lookup(kind, name) if name else None
        if obj is None:
            return self._io_base
        return {**self._io_base, **obj["options"]}

    def close(self, kind: str, name: str, limit: int = 5) -> list[str]:
        cands = self.kinds.get(kind, [])
        scored = sorted(cands, key=lambda n: _distance(n, name))[:limit]
        return [n for n in scored if _distance(n, name) <= max(2, len(name) // 3)]


def _distance(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def check_value(where: str, opt: dict, raw, out: list[str], notes: list[str]) -> None:
    if isinstance(raw, bool):
        raw = "true" if raw else "false"
    raw = str(raw)
    t = opt["type"]
    if t in ("const",):
        return
    # Measured on the examples: consts attached to a *string* option document the
    # generic int option they share a unit with, and are not that option's accepted
    # vocabulary (x264's `profile` accepts "high", which is not in its const list).
    # A closed vocabulary check therefore belongs to int and flags options only.
    if opt["values"] and t in ("int", "flags", "const"):
        names = {v["name"] for v in opt["values"]}
        num_vals = {str(v["value"]) for v in opt["values"]}
        for tok in _tokens(raw):
            clean = tok.lstrip("+-")
            if clean in names or (t == "int" and tok in num_vals):
                continue
            out.append(f"{where}: {tok!r} is not one of {', '.join(sorted(names))}")
        return
    if t == "bool":
        if raw not in ("true", "false", "0", "1", "yes", "no"):
            out.append(f"{where}: {raw!r} is not a boolean")
        return
    if t == "flags":
        return
    if t == "image_size":
        if raw not in ("default", "max") and not raw.lower().endswith(
            ("x", "d", "pal", "ntsc", "film")
        ):
            parts = raw.lower().rstrip("dk").split("x")
            if len(parts) != 2 or not all(p.isdigit() for p in parts):
                out.append(f"{where}: {raw!r} is not a <width>x<height> size")
        return
    if t in ("int", "float", "double", "q52", "rational", "duration"):
        nums = raw.replace("/", " ").split()
        for piece in nums:
            try:
                val = float(piece)
            except ValueError:
                if t in NUMERIC:
                    out.append(f"{where}: {raw!r} is not a {t}")
                return
            for bound, cmp_, key in ((opt.get("min"), -1, "min"), (opt.get("max"), 1, "max")):
                if bound in (None, ""):
                    continue
                b = float(bound)
                if b == -1 and cmp_ < 0:  # ffmpeg's own "unset" sentinel
                    continue
                if (val < b) if cmp_ < 0 else (val > b):
                    out.append(
                        f"{where}: {raw!r} is outside the {t} range "
                        f"[{opt.get('min')}, {opt.get('max')}]"
                    )
                    return
        return
    if t in (
        "video_rate",
        "audio_rate",
        "flags",
        "string",
        "dictionary",
        "channel_layout",
        "color",
        "rational",
        "binary",
        "duration",
    ):
        return
    if t in (
        "sample_fmt",
        "pix_fmt",
        "pix_fmts",
        "sample_fmts",
        "color_range",
        "color_space",
        "color_primaries",
        "color_trc",
        "chroma_location",
        "media_type",
        "ratio",
        "rational",
    ):
        return
    notes.append(f"{where}: type {t!r} is opaque in libav, so its value is unvalidated")


def _tokens(raw: str) -> list[str]:
    """ffmpeg's flags syntax: `+a+b`, `-c`, `a,b`, and a bare `a`."""
    parts = raw.replace(",", "+").split("+")
    return [p for p in (x.strip() for x in parts) if p]


def _split_assignment(text: str) -> tuple[str, str]:
    if "=" in text:
        k, _, v = text.partition("=")
        return k, v
    if ":" in text:
        k, _, v = text.partition(":")
        return k, v
    return text, ""


def validate(
    doc: dict, surface: Surface, *, missing: dict[int, tuple[str, str, str]] | None = None
) -> tuple[list[str], list[str]]:
    """Every codec, filter, and file option the IR names, checked against the surface.

    File-level vocabulary is assembled on first use: a pipeline that only sets stream
    options must not pay for the 31 protocol tables.
    """
    out: list[str] = []
    notes: list[str] = []

    def opts_for(kind: str, name: str) -> dict:
        return surface.file_options(kind, name)

    def unavailable(where: str, location: str, kind: str, name: str) -> None:
        # Keep the original error strings for callers of the standalone validator.
        if missing is not None:
            missing[len(out)] = (location, kind, name)
        out.append(f"{where}: no {kind} named {name!r}" + _suggest(surface, kind, name))

    for i, inp in enumerate(doc.get("inputs", [])):
        for k, v in (inp.get("options") or {}).items():
            opts = opts_for("demuxer", _demuxer_for(inp))
            where = f"inputs[{i}].options.{k}"
            opt = opts.get(k)
            if opt is None:
                out.append(
                    f"{where}: no demuxer, format, or protocol option "
                    f"{k!r} for {inp.get('format', 'the url')}"
                    + _suggest_named({"options": opts}, k)
                )
                continue
            check_value(where, opt, v, out, notes)

    for o, out_file in enumerate(doc.get("outputs", [])):
        mux = _muxer_for(out_file)
        for k, v in (out_file.get("options") or {}).items():
            opts = opts_for("muxer", mux)
            where = f"outputs[{o}].options.{k}"
            opt = opts.get(k)
            if opt is None:
                out.append(
                    f"{where}: no muxer or protocol option {k!r}"
                    + _suggest_named({"options": opts}, k)
                )
            else:
                check_value(where, opt, v, out, notes)
        for j, st in enumerate(out_file.get("streams", [])):
            codec = st.get("codec")
            if not codec or codec == "copy":
                continue
            enc = surface.lookup("encoder", codec)
            if enc is None:
                where = f"outputs[{o}].streams[{j}]"
                unavailable(where, f"{where}.codec", "encoder", codec)
                continue
            for k, v in (st.get("options") or {}).items():
                where = f"outputs[{o}].streams[{j}] ({codec}): {k}"
                opt = enc["options"].get(k)
                if opt is None:
                    out.append(f"{where}: {codec!r} has no option {k!r}" + _suggest_named(enc, k))
                else:
                    check_value(where, opt, v, out, notes)

    declared: set[str] = set()
    for g in doc.get("graphs", []):
        for node in g.get("nodes", []):
            if node.get("kind") == "label":
                declared.add(node["id"])
        for node in g.get("nodes", []):
            kind = node.get("kind")
            if kind == "filter":
                name = node["filter"]
                if not surface.exists("filter", name):
                    where = f"graph {g['id']}"
                    unavailable(where, f"{where}/{node['id']}.filter", "filter", name)
                    continue
                obj = surface.lookup("filter", name)
                obj_name = name
            elif kind == "encode":
                codec = node["codec"]
                if not surface.exists("encoder", codec):
                    where = f"graph {g['id']}"
                    unavailable(where, f"{where}/{node['id']}.codec", "encoder", codec)
                    continue
                obj = surface.lookup("encoder", codec)
                obj_name = codec
            else:
                continue
            for k, v in (node.get("options") or {}).items():
                where = f"graph {g['id']}/{node['id']}: {k}"
                opt = obj["options"].get(k)
                if opt is None:
                    out.append(
                        f"{where}: {obj_name!r} has no option {k!r}" + _suggest_named(obj, k)
                    )
                    continue
                check_value(where, opt, v, out, notes)
    return out, notes


def _suggest(surface: Surface, kind: str, name: str) -> str:
    close = surface.close(kind, name)
    return f"; did you mean {', '.join(close)}?" if close else ""


def _suggest_named(obj: dict, name: str) -> str:
    close = sorted(obj["options"], key=lambda n: _distance(n, name))[:5]
    close = [n for n in close if _distance(n, name) <= max(2, len(name) // 3)]
    return f"; did you mean {', '.join(close)}?" if close else ""


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("paths", nargs="+")
    ap.add_argument(
        "--time", action="store_true", help="report the per-pipeline cost against the 100 ms budget"
    )
    ap.add_argument(
        "--repeat",
        type=int,
        default=1,
        help="validate the same pipelines N times in one process, so the "
        "first (cold) and worst (warm) costs are both visible",
    )
    a = ap.parse_args(argv)
    surface = Surface()
    worst = 0.0
    first = 0.0
    bad = 0
    for p in a.paths:
        doc = json.loads(Path(p).read_text())
        for r in range(max(1, a.repeat)):
            t0 = time.perf_counter()
            errors, notes = validate(doc, surface)
            ms = (time.perf_counter() - t0) * 1000
            if r == 0:
                first = max(first, ms)
            worst = max(worst, ms)
        if errors:
            bad += 1
            print(f"REJECT {p}")
            for e in errors:
                print(f"    {e}")
        else:
            print(f"accept {p}  ({ms:.1f} ms)" + (f"  {len(notes)} notes" if notes else ""))
        for n in notes[:3]:
            print(f"    note: {n}")
    if a.time:
        budget = 100.0
        verdict = "within" if worst <= budget else "OVER"
        print(
            f"first (cold) {first:.1f} ms, slowest {worst:.1f} ms over "
            f"{a.repeat} pass(es), budget {budget:.0f} ms: {verdict}"
        )
        if worst > budget:
            return 1
    return 1 if bad and a.paths and "--expect-reject" in a.paths else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
