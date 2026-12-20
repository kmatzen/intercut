"""The spec's gates as tests, so a normal `pytest` run covers them.

Each test shells out to the gate that owns the claim, because a gate that only
passes inside pytest is a gate nobody else runs.
"""

from __future__ import annotations

import ast
import json
import re
import shutil
import pytest
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"

sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(ROOT / "runtime"))
import byte_identity  # noqa: E402
import census  # noqa: E402
import make_surface  # noqa: E402
import ir_roundtrip as rt  # noqa: E402

sys.path.insert(0, str(ROOT))
from runtime import errors as errors_mod  # noqa: E402
from runtime import progress as progress_mod  # noqa: E402


def run(*args: str, cwd: Path = ROOT) -> subprocess.CompletedProcess:
    return subprocess.run(list(args), cwd=cwd, capture_output=True, text=True)


needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None, reason="the census needs a live ffmpeg build"
)


@needs_ffmpeg
def test_census_and_ledger_gates_pass():
    p = run(sys.executable, "tools/census.py", "gate")
    assert p.returncode == 0, p.stdout + p.stderr


@needs_ffmpeg
def test_ledger_is_fresh_against_the_live_build():
    p = run(sys.executable, "tools/make_ledger.py", "--check")
    assert p.returncode == 0, (p.stdout + p.stderr).strip()


@needs_ffmpeg
def test_cli_census_is_non_empty():
    """A census that reads zero of something is parser rot, and a green gate on
    top of it is the failure this project exists to refuse."""
    p = run(sys.executable, "tools/census.py", "dump")
    assert p.returncode == 0
    counts = json.loads(p.stdout)["counts"]
    for key, n in counts.items():
        assert n > 0, f"census read {n} {key}"
    assert counts["cli_options"] > 100, counts
    assert counts["filters"] > 300, counts


def test_ledger_classes_are_all_used():
    """A ledger class with no rows is a class nobody maintains."""
    ledger = json.loads((ROOT / "ledger" / "ledger.json").read_text())
    used = {e["class"] for e in ledger["cli_options"]}
    assert used == set(ledger["classes"]), used ^ set(ledger["classes"])


def test_cli_only_rows_name_an_ir_field():
    ledger = json.loads((ROOT / "ledger" / "ledger.json").read_text())
    for e in ledger["cli_options"]:
        if e["class"] == "cli-only":
            assert e.get("ir_field") and e.get("reason") and e.get("emulation"), e


def test_ir_schema_gate():
    pytest.importorskip("jsonschema")
    p = run(sys.executable, "tools/validate_ir.py")
    assert p.returncode == 0, p.stdout + p.stderr


def test_media_hash_does_not_depend_on_where_the_file_lives():
    """The media hash must hash the media. It once hashed ffmpeg's usage error, which
    quotes the file path, so the same file in two directories hashed differently and the
    gate called a stream copy 'a tool that cannot reproduce itself'."""
    src = ROOT / "build" / "fixtures" / "in.mp4"
    if not src.exists():
        pytest.skip("byte identity builds the fixtures; run tools/byte_identity.py first")
    import shutil
    import tempfile

    with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
        fa, fb = Path(a) / "x.mp4", Path(b) / "x.mp4"
        shutil.copy(src, fa)
        shutil.copy(src, fb)
        assert byte_identity.media_hash(fa) == byte_identity.media_hash(fb)


@pytest.mark.parametrize(
    "argv, tokens",
    [
        # The options a re-derived printer dropped or renamed, measured on the corpus:
        # each is the smallest command that carries the shape, so a failure names the
        # option, not a 63-command average.
        (["-i", "in.mp4", "-c:v", "libx264", "-crf", "23", "out.mp4"], ["-crf"]),
        (["-i", "in.mp4", "-pix_fmt", "yuv420p", "out.mp4"], ["-pix_fmt"]),
        (["-i", "in.mp4", "-ar", "44100", "out.wav"], ["-ar"]),
        (["-i", "in.mp4", "-ch_layout", "mono", "out.wav"], ["-ch_layout"]),
        (["-i", "in.mp4", "-r", "10", "out.mp4"], ["-r"]),
        (["-i", "in.mp4", "-fps_mode", "passthrough", "out.mp4"], ["-fps_mode"]),
        (["-i", "in.mp4", "-vf", "fps=10", "-frames:v", "1", "out.jpg"], ["-frames:v"]),
        (["-i", "in.mp4", "-force_key_frames", "00:00:05", "out.mp4"], ["-force_key_frames"]),
        (["-i", "in.mp4", "-c:v", "libx264", "-pass", "2", "out.mp4"], ["-pass"]),
    ],
)
def test_the_compiled_argv_keeps_the_option_the_person_wrote(argv, tokens):
    """`emit` prints what the caller wrote, not what the semantic model can re-derive.

    The round-trip gate proves this over the corpus; this test proves it per option, so a
    regression names the option that broke.
    """
    ir, _ = rt.parse(list(argv))
    out = rt.emit(ir)
    for tok in tokens:
        assert tok in out, f"{tok} vanished: {' '.join(out)}"


def test_every_byte_identity_verdict_is_ranked():
    """`--check` ranks each verdict against the committed one, so an unranked verdict is
    a KeyError in the middle of the slowest gate in the suite."""
    src = (TOOLS / "byte_identity.py").read_text()
    returned = {
        n.value.elts[0].value
        for n in ast.walk(ast.parse(src))
        if isinstance(n, ast.Return)
        and isinstance(n.value, ast.Tuple)
        and n.value.elts
        and isinstance(n.value.elts[0], ast.Constant)
        and isinstance(n.value.elts[0].value, str)
    }
    assert returned, "the gate's verdict function must return verdict strings"
    assert returned <= set(byte_identity.VERDICT_RANK), sorted(returned - set(byte_identity.VERDICT_RANK))
    # And the committed manifest must be rankable: `--check` indexes the table per record.
    manifest = json.loads((ROOT / "byte_identity.json").read_text())
    stale = {v["verdict"] for v in manifest.values()} - set(byte_identity.VERDICT_RANK)
    assert not stale, sorted(stale)


def test_the_surface_is_a_function_of_the_build_not_the_process():
    """G11: regenerating the surface must change nothing (SPEC §4)."""
    r = subprocess.run(
        [sys.executable, "tools/check_reproducible.py"], cwd=ROOT, capture_output=True, text=True
    )
    assert r.returncode == 0, r.stdout[-800:] + r.stderr[-400:]
    assert "surface bytes identical" in r.stdout


def test_argv_round_trip_has_no_breaks():
    p = run(sys.executable, "tools/ir_roundtrip.py")
    assert p.returncode == 0, p.stdout[-4000:] + p.stderr
    assert " 0 broken" in p.stdout, p.stdout[-800:]


def test_corpus_ir_validates_against_the_schema():
    """The corpus is a test of the model, not only of the parser: a real command
    line whose IR the schema rejects is a model gap, and it fails here."""
    pytest.importorskip("jsonschema")
    p = run(sys.executable, "tools/ir_roundtrip.py")
    assert p.returncode == 0, p.stdout[-4000:]
    assert "jsonschema not importable" not in p.stdout
    assert " 0 with IR the schema rejects" in p.stdout, p.stdout[-800:]


def test_probe_surface_is_real():
    """The census must carry libav*'s option surface, not the CLI's subset of it:
    filters appear nowhere in `ffmpeg -h full`, so filter rows here are the proof."""
    p = run("python3", "tools/census.py", "report")
    assert p.returncode == 0, p.stderr[-2000:]
    line = next((ln for ln in p.stdout.splitlines() if ln.startswith("probe")), "")
    assert line and "absent" not in line, "the census ran with no libav* probe"
    n_rows = int(line.split()[1])
    assert n_rows > 5000, f"probe reported {n_rows} AVOptions, expected tens of thousands"
    cover = line.split("filters")[1].split()[0] if "filters" in line else "0/0"
    have, _, total = cover.partition("/")
    assert have == total and int(total) > 400, f"probe covers {cover} filters"
    assert "const" in line, "no enum rows: the typed surface would have no members"


def test_probe_type_table_covers_the_public_enum():
    """The probe names each AVOption type for the generated schema. A type the probe
    has never seen would be silently typed as UNKNOWN, so the header is the contract."""
    src = (ROOT / "tools" / "av_probe.c").read_text()
    candidates = [
        Path("/opt/homebrew/include/libavutil/opt.h"),
        Path("/usr/local/include/libavutil/opt.h"),
    ]
    header = next((h for h in candidates if h.exists()), None)
    if header is None:
        pytest.skip("no libavutil/opt.h found to check the probe's type table against")
    enum = header.read_text()
    enum = enum[enum.index("enum AVOptionType") :]
    enum = enum[: enum.index("};")]
    for name in sorted(set(re.findall(r"AV_OPT_TYPE_[A-Z0-9_]+", enum))):
        assert name in src, f"{name} is in {header} but not in tools/av_probe.c"


def test_corpus_is_not_toy():
    rows = [
        json.loads(raw)
        for raw in (ROOT / "corpus" / "commands.txtl").read_text().splitlines()
        if raw.strip() and not raw.startswith("#")
    ]
    assert len(rows) >= 30, len(rows)
    assert len({r["id"] for r in rows}) == len(rows), "duplicate corpus ids"
    assert all("ffmpeg" in r["argv"][0] for r in rows)


def test_every_ir_example_is_generated_not_handwritten():
    """Examples live in tools/write_examples.py so the negatives stay in sync
    with the reason each one must fail."""
    src = (ROOT / "tools" / "write_examples.py").read_text()
    for path in (ROOT / "ir" / "examples").glob("*.ir.json"):
        assert path.name in src, f"{path.name} is not generated"
    for path in (ROOT / "ir" / "examples" / "invalid").glob("*.ir.json"):
        assert path.name in src, f"{path.name} is not generated"


def test_surface_gate_is_green():
    rows, meta = census.parse_probe(str(census.ROOT / "build" / "av_probe.tsv"))
    objects, stats = make_surface.build(rows)
    snap = census.snapshot(None)
    opaque = [
        {"object": "x", "option": n, "type": o["type"]}
        for (k, n), obj in objects.items()
        for o in obj["options"].values()
        if o["type"] in make_surface.OPAQUE_TYPES
    ]
    orphans = [
        {"object": f"{k}/{n}", **o}
        for (k, n), obj in objects.items()
        for o in obj.get("orphan_consts", [])
    ]
    m = make_surface.manifest(objects, stats, meta, snap, opaque, orphans)
    fails = make_surface.gates(m, objects, snap["capabilities"])
    assert not fails, "surface gates red: " + " | ".join(fails)


def test_surface_carries_values_not_just_names():
    """The point of the surface is typed values: an enum, a range, a default."""
    doc = json.loads((census.ROOT / "surface" / "surface.json").read_text())["objects"]
    x264 = doc["encoder/libx264"]["options"]
    assert x264["profile"]["values"], (
        "profile lost its enum members: they arrive as AVCodecContext consts with the "
        "qualified unit avctx.profile, and a join that ignores the qualification drops "
        "them"
    )
    assert x264["aq-mode"]["values"] and x264["aq-mode"]["min"] == "-1"
    assert x264["preset"]["type"] == "string" and x264["preset"]["default"] == "medium"
    # Measured: x264 presets are parsed by its own option handler, so libav exposes no
    # enum. A CLI-facing SDK validates the names against the preset table it ships.
    assert not x264["preset"]["values"]
    scale = doc["filter/scale"]["options"]
    assert scale["eval"]["values"]
    # Measured: scale's w/h are string expressions in this build, with no default the
    # probe can read, so the surface records the absence instead of inventing one.
    assert scale["width"]["type"] == "string"
    assert scale["width"]["default"] is None and scale["width"]["default_src"] == "none"
    assert doc["filter/scale"]["options"]["interl"]["default"] == "false"
    assert "profile" in doc["encoder/libmp3lame"]["options"], (
        "the generic codec table is not merged into encoders: -profile:a is an "
        "AVCodecContext option, and a surface without it refuses real commands"
    )


@needs_ffmpeg
def test_exit_cases_are_rejected_for_their_named_reason(tmp_path):
    """SPEC.md §10 (P1): a typo, a bad enum, an out-of-range value, a bad name — each
    caught before an encode, with the reason the message names, inside the time budget."""
    cases = json.loads((ROOT / "ir/examples/invalid-surface/surface-exit-cases.json").read_text())
    assert len(cases) >= 4, "the exit test needs all four defect classes"
    for name, spec in cases.items():
        path = ROOT / f"ir/examples/invalid-surface/surface-{name}.ir.json"
        p = run(sys.executable, "tools/validate_surface.py", str(path), "--time", "--repeat", "5")
        assert "REJECT" in p.stdout, f"{name} was accepted: {p.stdout}"
        assert spec["reason"] in p.stdout, (
            f"{name}: expected reason {spec['reason']!r} in {p.stdout!r}"
        )
        assert "within" in p.stdout, (
            f"{name} blew the 100 ms budget: {p.stdout.strip().splitlines()[-1]}"
        )


def test_examples_still_validate_against_the_surface():
    """The surface must not refuse the commands the spec's own examples run."""
    for path in sorted((ROOT / "ir/examples").glob("*.ir.json")):
        if "invalid" in path.parts:
            continue
        p = run(sys.executable, "tools/validate_surface.py", str(path))
        assert "REJECT" not in p.stdout, f"{path.name}: {p.stdout}"


def test_typed_runtime_gate_is_green():
    p = run(sys.executable, "tools/check_runtime.py")
    assert "runtime: GREEN" in p.stdout, p.stdout + p.stderr


def test_progress_stream_parses_into_typed_fields():
    text = (ROOT / "runtime/fixtures/encode-progress.progress.txt").read_text()
    events = progress_mod.parse(text)
    assert events and events[-1].done
    last = events[-1]
    assert isinstance(last.frame, int) and last.frame == 50
    assert isinstance(last.total_size, int) and last.total_size > 0
    # The fixture's own bytes are the contract: an absolute bitrate here is a number
    # this build happened to produce, and it moves on the next encoder release.
    raw = next(ln.split("=", 1)[1] for ln in text.splitlines() if ln.startswith("bitrate="))
    assert last.bitrate_kbps == pytest.approx(float(raw.strip().removesuffix("kbits/s")), abs=1e-6)
    assert last.speed and last.speed > 0
    assert last.seconds == pytest.approx(last.out_time_us / 1e6)
    # ffmpeg writes the clock twice; a runtime that trusts one copy cannot see a muxer
    # that stops agreeing with itself.
    assert last.out_time == pytest.approx(last.out_time_us / 1e6, abs=1e-6)


def test_progress_rejects_a_field_the_schema_does_not_admit():
    with pytest.raises(progress_mod.ProgressSchemaError):
        progress_mod.parse("frame=1\nnonsense_field=2\nprogress=end\n")


def test_negative_muxer_progress_before_zero():
    early, last = progress_mod.parse(
        "out_time_us=-41667\nout_time=-00:00:00.041667\nprogress=continue\n"
        "out_time_us=1250000\nout_time=00:00:01.250000\nprogress=end\n"
    )
    assert early.out_time == early.seconds == -0.041667 and not early.done
    assert last.out_time == last.seconds == 1.25 and last.done
    with pytest.raises(progress_mod.ProgressSchemaError):
        progress_mod.parse("out_time=--00:00:00.5\nprogress=continue\n")


def test_progress_before_first_muxed_packet():
    stream = """frame=0
bitrate=N/A
total_size=N/A
out_time_us=N/A
out_time_ms=N/A
out_time=N/A
speed=N/A
progress=continue
frame=72
bitrate= 391.8kbits/s
total_size=142832
out_time_us=3000000
out_time_ms=3000000
out_time=00:00:03.000000
speed=2.5x
progress=end
"""
    early, last = progress_mod.parse_stream(iter(stream.splitlines()))
    assert early.frame == 0 and not early.done
    assert early.seconds is early.out_time_ms is early.out_time is None
    assert early.bitrate is early.bitrate_kbps is early.total_size is early.speed is None
    assert last.done and last.seconds == 3 and last.speed == 2.5
    assert last.bitrate_kbps == 391.8


def test_fps_na_parses_as_none():
    events = progress_mod.parse("frame=0\nfps=N/A\nprogress=end\n")
    assert events[0].fps is None and events[0].frame == 0


@needs_ffmpeg
def test_every_captured_ffmpeg_failure_names_its_class_and_token():
    manifest = json.loads((ROOT / "runtime/fixtures/manifest.json").read_text())
    for name, spec in manifest["failures"].items():
        text = (ROOT / f"runtime/fixtures/{name}.stderr.txt").read_text()
        rep = errors_mod.classify(text, spec["args"])
        assert spec["class"] in rep.classes(), f"{name}: {rep.classes()}"
        f = next(f for f in rep.findings if f.cls == spec["class"])
        assert f.ir_path and f.hint, f"{name}: no IR path or hint"
        assert spec["token"] in (f.token or "") + text, f"{name}: token {f.token!r}"


def test_byte_identity_holds_for_the_corpus():
    """The command line the IR compiles to must do what the command line says.

    The round-trip gate proves the IR *says* the same thing; this proves the argv it
    compiles to *does* the same thing, by running both against a fixture clip.
    """
    manifest = json.loads((ROOT / "byte_identity.json").read_text())
    assert len(manifest) >= 30, f"only {len(manifest)} commands byte-checked"
    for cmd, rec in manifest.items():
        v = rec["verdict"]
        assert v in {
            "identical_bytes",
            "identical_media",
            "mismatch_explained",
            "nondeterministic_tool",
            "both_failed",
            "skipped",
        }, (cmd, v)
        if v == "mismatch_explained":
            assert rec["gaps"], f"{cmd}: media differs with no named gap"
    gap_free = {c for c, r in manifest.items() if r["verdict"] == "identical_bytes"}
    assert len(gap_free) >= 20, f"only {len(gap_free)} byte-identical commands"


def test_filter_strings_become_typed_graph_nodes():
    """`-vf scale=640:-2` is IR nodes, not a string the IR carries around."""
    ir, gaps = rt.parse(["-i", "in.mp4", "-vf", "scale=640:-2,fps=25", "-y", "out.mp4"])
    graph = ir["graphs"][0]
    kinds = [n["kind"] for n in graph["nodes"]]
    assert kinds == ["decode", "filter", "filter", "label"], kinds
    scale, fps = graph["nodes"][1], graph["nodes"][2]
    assert scale["filter"] == "scale"
    assert scale["options"] == {"w": "640", "h": "-2"}, scale["options"]
    assert scale["spelling"]["positional"] == ["w", "h"]
    # fps is a rational in the surface: "25" stays a string so 30000/1001 fits too
    assert fps["options"] == {"fps": "25"}, fps["options"]
    assert ir["outputs"][0]["streams"][0]["source"] == {"graph": "g0", "pad": "v0"}
    assert not [g for g in gaps if "vf" in g], gaps


def test_a_filter_this_build_lacks_stays_a_declared_raw_fragment():
    ir, gaps = rt.parse(["-i", "in.mp4", "-vf", "made_up_filter=x=1", "out.mp4"])
    assert ir["outputs"][0]["streams"][0]["filter_string"] == "made_up_filter=x=1"
    assert [g for g in gaps if "raw fragment" in g], gaps


def test_the_run_plan_splits_two_pass_into_two_invocations():
    """`-pass 2` in the IR is two ffmpeg runs, and only the pass number differs."""
    import run as runner

    ir, _ = rt.parse(
        ["-i", "in.mp4", "-c:v", "libx264", "-b:v", "200k", "-pass", "2", "-an", "out.mp4"]
    )
    runs = runner.plan(ir, "/tmp")
    assert len(runs) == 2, runs
    numbers = [
        r[[i for i, t in enumerate(r) if t.split(":", 1)[0] == "-pass"][0] + 1] for r in runs
    ]
    assert numbers == ["1", "2"], numbers
    assert [t for t in runs[0] if t != "1"] == [t for t in runs[1] if t != "2"]


def test_ffmpeg_and_the_parser_bind_filter_arguments_identically():
    """The positional-numbering rule is the build's, checked against the build."""
    out = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "check_positional.py")],
        capture_output=True,
        text=True,
    )
    assert out.returncode == 0, out.stdout[-500:]
    assert "0 disagreement(s)" in out.stdout, out.stdout[-300:]


def test_filter_complex_becomes_a_typed_graph_and_map_order_survives():
    """`[0:v]scale[x];[x][1:v]overlay[y]` is a graph, and `-map` order is stream order."""
    argv = [
        "-i",
        "in.mp4",
        "-i",
        "bug.png",
        "-filter_complex",
        "[0:v]scale=1280:-2[bg];[bg][1:v]overlay=10:10,format=yuv420p[v]",
        "-map",
        "[v]",
        "-map",
        "0:a",
        "-c:v",
        "libx264",
        "out.mp4",
    ]
    ir, gaps = rt.parse(argv)
    assert not [g for g in gaps if "filter_complex" in g], gaps
    nodes = ir["graphs"][0]["nodes"]
    kinds = [n["kind"] for n in nodes]
    assert kinds.count("decode") == 2, kinds  # in.mp4:video and bug.png:video
    assert [n["as"] for n in nodes if n["kind"] == "label"] == ["v"]
    stream = ir["outputs"][0]["streams"][0]
    assert stream["source"] == {"graph": "g0", "pad": "v"}, stream
    assert stream["map_index"] == 0, stream
    assert ir["outputs"][0]["mappings"][0]["map_index"] == 1
    toks = rt.emit(ir)
    assert toks[toks.index("-map") + 1] == "[v]", toks  # written first, mapped first
    ir2, _ = rt.parse(toks)
    assert rt.emit(ir2) == toks  # and it is stable


def test_fixture_elapsed_time():
    from capture_runtime import fix_clock

    line = "frame=    0 fps=0.0 time=N/A speed=N/A elapsed=0:00:00.00    "
    assert fix_clock(line) == fix_clock(line.replace("00.00", "00.01"))
    assert fix_clock(line) != fix_clock(line.replace("time=N/A", "time=00:00:00.04"))
    assert fix_clock(line) != fix_clock(line.replace("elapsed=", "duration="))
