#!/usr/bin/env python3
"""Validate the IR examples, and prove the schema rejects what it must.

A schema that only accepts good files is unproven: every example here is also
checked against a deliberately broken sibling in ir/examples/invalid/, and a
schema edit that stops rejecting one of those fails this run.

    uv run --with jsonschema python tools/validate_ir.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

try:
    from jsonschema import Draft202012Validator
except ImportError:
    print("need jsonschema:  uv run --with jsonschema python tools/validate_ir.py", file=sys.stderr)
    sys.exit(2)

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = ROOT / "ir" / "ir.schema.json"
GOOD = ROOT / "ir" / "examples"
BAD = GOOD / "invalid"

# each negative case must be rejected for the named reason, not merely rejected
MUST_REJECT = {
    "seek-to-and-duration.ir.json": "seek",
    "rc-crf-without-value.ir.json": "crf",
    "rc-cbr-missing-fields.ir.json": "buffer_size",
    "stream-without-source.ir.json": "source",
    "unknown-top-level-field.ir.json": "surround_mode",
    "graph-node-id-reused.ir.json": "id",
    "link-to-unknown-node.ir.json": "node",
    "graph-pad-unexported.ir.json": "pad",
    "bad-ir-version.ir.json": "ir_version",
    "selector-bad-media.ir.json": "media",
}


def validator() -> Draft202012Validator:
    schema = json.loads(SCHEMA_PATH.read_text())
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def errors(v: Draft202012Validator, doc: dict) -> list[str]:
    out = []
    for e in sorted(v.iter_errors(doc), key=lambda e: list(e.absolute_path)):
        path = "/".join(str(p) for p in e.absolute_path) or "(root)"
        out.append(f"{path}: {e.message[:160]}")
    return out


def cross_ref_checks(doc: dict) -> list[str]:
    """The constraints JSON Schema cannot state: id uniqueness, link
    resolution, and that a stream's graph pad is a pad the graph exports."""
    bad: list[str] = []
    input_ids = [i["id"] for i in doc.get("inputs", [])]
    if len(input_ids) != len(set(input_ids)):
        bad.append(f"inputs: id reused among {input_ids}")
    output_ids = [o["id"] for o in doc.get("outputs", [])]
    if len(output_ids) != len(set(output_ids)):
        bad.append(f"outputs: id reused among {output_ids}")

    exports: dict[str, set[str]] = {}
    for g in doc.get("graphs", []):
        nodes = g.get("nodes", [])
        nids = [n["id"] for n in nodes]
        if len(nids) != len(set(nids)):
            dup = sorted({n for n in nids if nids.count(n) > 1})
            bad.append(f"graph {g['id']}: node id reused: {dup}")
        for link in g.get("links", []):
            for side in ("from", "to"):
                if link[side]["node"] not in set(nids):
                    bad.append(
                        f"graph {g['id']}: link {side} points at unknown node "
                        f"{link[side]['node']!r}"
                    )
        for n in nodes:
            if n["kind"] == "decode" and n["input"] not in input_ids:
                bad.append(f"graph {g['id']}: node {n['id']} decodes unknown input {n['input']!r}")
            if n["kind"] == "encode" and n["output"] not in output_ids:
                bad.append(f"graph {g['id']}: node {n['id']} feeds unknown output {n['output']!r}")
        exports[g["id"]] = {n["as"] for n in nodes if n["kind"] == "label"} | set(
            (g.get("raw_exports") or {}).values()
        )

    for o in doc.get("outputs", []):
        for k, s in enumerate(o.get("streams", [])):
            src = s.get("source") or {}
            g = src.get("graph")
            if g is None:
                continue
            if g not in exports:
                bad.append(f"output {o['id']} stream {k}: references unknown graph {g!r}")
            elif src["pad"] not in exports[g]:
                bad.append(
                    f"output {o['id']} stream {k}: asks for pad {src['pad']!r}, "
                    f"graph {g!r} exports {sorted(exports[g]) or 'nothing'}"
                )
    return bad


def main() -> int:
    v = validator()
    fails: list[str] = []
    passed = 0

    for path in sorted(GOOD.glob("*.ir.json")):
        doc = json.loads(path.read_text())
        errs = errors(v, doc) + cross_ref_checks(doc)
        if errs:
            fails.append(f"{path.name}: should validate\n    " + "\n    ".join(errs))
        else:
            passed += 1

    for path in sorted(BAD.glob("*.ir.json")):
        doc = json.loads(path.read_text())
        errs = errors(v, doc) + cross_ref_checks(doc)
        want = MUST_REJECT.get(path.name)
        if not errs:
            fails.append(f"{path.name}: should be REJECTED and validated clean")
            continue
        if want and not any(want.lower() in e.lower() for e in errs):
            fails.append(f"{path.name}: rejected, but not for the named reason {want!r}: {errs[0]}")
            continue
        passed += 1

    missing = {p.name for p in BAD.glob("*.ir.json")} - set(MUST_REJECT)
    for m in sorted(missing):
        fails.append(f"{m}: negative case with no named expected reason")

    for f in fails:
        print(f"FAIL  {f}")
    total = passed + len(fails)
    if fails:
        print(f"\n{len(fails)}/{total} IR checks RED")
        return 1
    print(
        f"IR schema: GREEN  {passed}/{total} checks "
        f"({len(list(GOOD.glob('*.ir.json')))} examples accepted, "
        f"{len(list(BAD.glob('*.ir.json')))} negatives rejected)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
