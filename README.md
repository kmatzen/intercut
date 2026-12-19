# Intercut

Intercut builds, validates and runs FFmpeg pipelines. Write a media graph in Python or the `.ff` language, check it against your local FFmpeg build, then run it from the command line or embed it in a C application.

[![The Sun, TESS and Earth at one, two and a half and four seconds in the edit](docs/images/shots.webp)](examples/README.md#one-edit-three-outputs)

[Watch the five-second montage](examples/README.md#one-edit-three-outputs) made with public-domain footage from NASA’s Scientific Visualization Studio. Compare the [C, Python, .ff and CLI versions](examples/README.md#choose-an-interface) of the two-pass GIF encoder.

[Render the offline demo](examples/README.md#cut-a-highlight-montage) with `python -m examples.montage`. It generates three animated landscapes and a soundtrack, then edits them with the same [montage.ff](examples/montage.ff) graph.

Browse the [visual guide to all nine media recipes](examples/README.md), including [cut detection](examples/README.md#compare-cpu-and-gpu-detection) and [pixel comparisons](examples/README.md#compare-pixels). Run `python -m examples.use_cases` from the checkout with the `frames` extra installed to generate a sample clip, a review proxy, a two-pass GIF, a storyboard, transcription audio and more.

See the [frame runtime roadmap](ROADMAP.md) and [video session guide](docs/video.md) for persistent frame access, NumPy, [C++](docs/video.md#native-consumers), [Node and browser bindings](wasm/README.md), and HDR workflows.

---

## Why use this instead of just calling the `ffmpeg` CLI?

If you run a one-off `ffmpeg` command in your terminal, **just use the `ffmpeg` CLI**. You do not need an SDK for that.

Use Intercut when **application code, batch pipelines, or CI jobs** invoke `ffmpeg` programmatically. In real codebases, raw `subprocess.run(["ffmpeg", ...])` runs into six recurring headaches:

| Pain point with raw `ffmpeg` CLI in code | What Intercut gives you instead |
| --- | --- |
| **Nested filtergraphs are write-only strings** — multi-branch `-filter_complex` graphs require global `[pad]` label bookkeeping, manual `split`/`asplit` whenever a stream is reused, and fragile quoting. | **Dedicated `.ff` pipe DSL + composable `Graph` builder** — write clean `.ff` files (`|>` pipes, reusable `fn` subgraphs, `import`, `$params`) or Python functions, reuse streams freely across branches or outputs (`split`/`asplit` inserted automatically), and validate the whole DAG in `libavfilter` before running. |
| **Late, cryptic failures** — a typo (`-aqmode`), bad enum (`-movflags +foo`), unsupported pixel format (`rgb24` on `libx264`), or missing filter fails mid-job with an unstructured stderr dump. | **`job.check()` validates in ~25 ms before encoding starts** against option tables probed directly from your installed `libav*` libraries — naming the bad option, suggesting fixes (`did you mean aq-mode?`), and refusing container/codec/pixel-format/graph mismatches up front. |
| **Hand-curated wrappers cap you** — libraries like `ffmpeg-python` or `fluent-ffmpeg` wrap a fixed subset of options and break when you need a rare encoder flag or filter. | **Zero curation.** `av_probe` extracts all 1,800 objects and 11,412 option/enum rows directly from your installed `ffmpeg`. Every high-level helper emits the same Pipeline IR JSON, and any existing `ffmpeg` command parses straight into it via `from_cli()`. |
| **Scraping `stderr` for progress & errors** — every script writes its own brittle regexes for `frame=`, `speed=`, and failure reasons. | **Typed `Progress` events & classified `Error` reports** (`unknown_encoder`, `codec_incompatible`, `missing_input`, etc.) pointing to the offending IR path. |
| **Multi-pass & temp-file messes** — `-pass 2` isn't a standalone command; callers forget pass 1 or leave `ffmpeg2pass-0.log` files scattered across working directories. | **Managed `run()` plans** automatically split two-pass IR into pass 1 → pass 2 inside an isolated scratch directory while keeping outputs where you asked — and separately listing `receipt.partial` if a failed run left half-written files. |
| **Silent option/order traps** — `-ss` means keyframe seek before `-i` and decode-and-discard after `-i`; `-map` order silently swaps streams. | **Explicit, diffable Pipeline IR (JSON)** where seek mode, stream order, and filter graphs are structured data you can review, store next to rendered media, and replay. |
| **Build portability surprises** — a command that worked on Linux fails on macOS Homebrew because FreeType (`drawtext`) or NVENC wasn't compiled in. | **Live build introspection (`capabilities()` / `intercut caps`)** tells you what *this machine's* `ffmpeg` binary actually supports. |

---

## Install & quick start

### Requirements

- Python 3.10+
- `ffmpeg` and `ffprobe` on `PATH`
- A C compiler + `pkg-config` with `libav*` development headers (used once on first run to build the small `av_probe` helper against your installed `ffmpeg`)

### Install

Use the [tested release files](docs/releases.md#install-from-github-releases)
or install from a checkout. The package names are `intercut` for Python
and `@kmatzen/intercut` for Node and browsers.

```bash
pip install -e .
# or with uv:
uv pip install -e .
```

Run `intercut --help` or `python -m intercut --help`. In Python, use `import intercut`.
The wheel includes the legacy `ffmpeg-sdk` command and `ffmpeg_sdk` import.
The PyPI project named `ffmpeg-sdk` is unrelated. Start with a fresh virtual
environment if you installed a pre-rename wheel.

### Coding agents

Read [AGENTS.md](AGENTS.md) for repository checks or use the
[Intercut skill](skills/intercut/SKILL.md) to process media. The wheel
also includes `intercut/SKILL.md`. Start with `intercut doctor --json`
to check local tools and development libraries. For automation use
`check --probe-inputs --json`, inspect `compile --json` and execute with
`run --quiet --no-overwrite --json`. Check the process exit status before
reading the result. Use trusted input paths and inspect any raw FFmpeg options.

### The `.ff` media-native language (no Python needed)

Write deeply nested, reusable media pipelines in standalone `.ff` files using:

- **Media literals & unquoted expressions:** `1920x1080`, `2x2`, `0.5s`, `250ms`, `00:01:12.5`, `12fps`, `192k`, `-6dB`, `white`, `iw + 2*border`, `W - w - margin`.
- **Paired `Clip` values (A/V in sync by default):** `main[0s..5s]` trims video and audio together, `fade_in(0.25s)` fades both, `intro ++ master` concatenates both in sync, and `.v`/`.a` drop to raw Video/Audio streams anytime.
- **Media operators & typed functions:** `|>` pipe, `//` overlay (`bg // fg @ (x, y)`), `&` audio mix, `* -6dB` audio gain, `->` output routing, `fn name(x: Video) -> Video`, `import`, and automatic `split`/`asplit` insertion on reuse.
- **Live input metadata & input-aware checks:** when an input file exists on disk, `.ff` exposes `main.duration`, `main.size`, `main.width`, `main.height`, `main.fps`, `main.has_audio`, and `main.has_video` (e.g. `fade_out(1s, at: main.duration - 1s)` or `if main.has_audio { ... }`), and `check --probe-inputs` catches missing files, silent MP4s, out-of-range stream maps, and seeks past EOF.
- **Static typing & build-surface checks (`file:line:col`):** catches `Video`-vs-`Audio` mismatches, unknown filters/codecs, bad enum values, and out-of-range options against your installed `ffmpeg` before touching `libavfilter`.

```
# examples/pip_grid.ff
import "./helpers.ff"

param in   : Path = "in.mp4"
param cam  : Path = "cam.mp4"
param cell : Size = 640x360

main = open($in)
cam  = open($cam)

fn pip(bg: Video, fg: Video, width: Int = 240, border: Int = 4, margin: Int = 16) -> Video {
  inset = fg |> scale(width, -2)
             |> pad(iw + 2*border, ih + 2*border, border, border, color: white)
  bg // inset @ (W - w - margin, margin)
}

intro = main[0s..0.5s] |> scale($cell.w * 2, $cell.h * 2) |> fade_in(0.25s)
body  = main[0.5s..1.5s]
cam_b = cam[0s..1s]

mosaic = grid(2x2, [body.v, cam_b.v, body.v |> hflip, cam_b.v |> vflip], cell: $cell)
master = clip(video: pip(mosaic, body.v), audio: body.a * -2dB & cam_b.a * -6dB)
final  = intro ++ master

final -> "hd.mp4"      { h264(crf: 20, faststart), aac(192k) }
final -> "preview.mp4" { scale(640x360), h264(crf: 24), aac(128k) }
```

Validate, compile, decompile, or run directly from the shell:

```bash
# Validate syntax, static types, option tables, and full libavfilter DAG in ~25 ms
intercut check examples/pip_grid.ff --set in=a.mp4 --set cam=b.mp4

# Also probe real input files on disk via ffprobe (missing files, silent MP4s, bad tracks, seek bounds)
intercut check --probe-inputs examples/pip_grid.ff --set in=a.mp4 --set cam=b.mp4

# Visualize the compiled pipeline DAG (ascii, mermaid, or Graphviz dot)
intercut graph examples/pip_grid.ff --format ascii
intercut graph examples/pip_grid.ff --format mermaid

# Print the compiled ffmpeg command (with auto-inserted split/asplit and pad labels)
intercut compile examples/pip_grid.ff --set in=a.mp4 --set cam=b.mp4

# Start the .ff Language Server (stdio JSON-RPC: hover docs, autocomplete for 483 filters, live diagnostics)
intercut lsp

# Decompile any existing ffmpeg command into readable .ff source
intercut decompile -- ffmpeg -i in.mp4 -i logo.png \
  -filter_complex '[0:v]scale=1280:-2[bg];[bg][1:v]overlay=10:10,format=yuv420p[v]' \
  -map '[v]' -map 0:a -c:v libx264 -crf 21 out.mp4

# Run with real-time typed progress and structured receipt
intercut run examples/pip_grid.ff --set in=a.mp4 --set cam=b.mp4
```

You can also load or decompile `.ff` from Python via `intercut.from_file("examples/pip_grid.ff", params={...})` and `intercut.decompile("ffmpeg -i ...")`.

### Python API

```python
import intercut

# 1. Build a pipeline with a clean verb (transcode, clip, remux, extract_frames, thumbnail)
job = intercut.transcode(
    "in.mp4",
    "out.mp4",
    scale=(1280, 720),
    video_codec="libx264",
    crf=24,
    preset="veryfast",
    faststart=True,
)

# Or adopt an existing ffmpeg command without rewriting it:
job = intercut.from_cli(
    "ffmpeg -i in.mp4 -vf scale=1280:720 -c:v libx264 -crf 24 -preset veryfast -c:a copy out.mp4"
)

# 2. Validate in ~25 ms before encoding starts (raises ValidationError on bad options/codecs/formats)
job.check()

# 3. Inspect the exact command or JSON IR anytime
print(job.to_shell())
print(job.to_json())

# 4. Run with real-time typed progress and a structured Receipt
receipt = job.run(
    on_progress=lambda p: print(f"frame={p.frame} time={p.seconds:.1f}s speed={p.speed}x")
)
print(receipt.ok, receipt.files, receipt.report)
```

#### Catching mistakes before encoding

```python
import intercut

# Typo in an encoder option -> caught in <2 ms with a suggestion:
intercut.transcode("in.mp4", "out.mp4", video_options={"aqmode": 1}).check()
# ValidationError: [surface] outputs[0].streams[0] (libx264): aqmode: 'libx264' has no option 'aqmode'; did you mean aq-mode?

# Container/codec mismatch -> caught by libav* in ~25 ms:
intercut.transcode("in.mp4", "out.mp4", video_codec="rawvideo").check()
# ValidationError: [preflight] container: codec rawvideo cannot be written in mp4

# Unsupported pixel format -> caught by libav* in ~25 ms:
intercut.transcode("in.mp4", "out.mp4", video_codec="libx264", pix_fmt="rgb24").check()
# ValidationError: [preflight] pix_fmt: libx264 cannot encode rgb24
```

#### Composing deeply nested filtergraphs (`Graph` & `Stream`)

Build arbitrarily nested multi-input, multi-branch, multi-output graphs as regular Python functions — with zero manual `[pad]` strings and automatic `split`/`asplit` insertion whenever a stream is reused:

```python
import intercut

def bordered_inset(stream, width, border=4, color="white"):
    return stream.scale(width, -2).pad(f"iw+{border*2}", f"ih+{border*2}", border, border, color=color)

def pip(bg, fg, *, width=320, margin=16):
    return bg.overlay(bordered_inset(fg, width), x=f"W-w-{margin}", y=margin)

g = intercut.Graph(title="2x2-grid-with-pip")
a, b = g.input("cam_a.mp4"), g.input("cam_b.mp4")

# Reuse streams across branches freely; compose any filter from your build via .filter(...)
mosaic = g.xstack([a.video.scale(640, 360), b.video.scale(640, 360),
                   a.video.filter("hflip").scale(640, 360), b.video.filter("vflip").scale(640, 360)],
                  grid="2x2")
master_v = pip(mosaic, a.video, width=240)
master_a = g.amix([a.audio.volume(0.8), b.audio.volume(0.5)], duration="shortest")

# Multi-output in one pass: reusing master_v and master_a automatically inserts split/asplit
g.output("hd.mp4", video=master_v, audio=master_a, faststart=True)
g.output("preview.mp4", video=master_v.scale(640, 360), audio=master_a)

pipe = g.to_pipeline()
pipe.check()   # validates every filter/option AND wires the full DAG through libavfilter (~25 ms)
receipt = pipe.run()
```

#### Common helpers (every helper compiles to the same IR)

```python
# Frame-accurate clip vs fast keyframe stream-copy clip
intercut.clip("in.mp4", "cut.mp4", start="00:00:10", duration=5, exact=True).run()
intercut.clip("in.mp4", "fast.mp4", start="00:00:10", duration=5, exact=False).run()

# Lossless container remux with faststart
intercut.remux("in.mkv", "out.mp4", faststart=True).run()

# Extract frames or a single thumbnail
intercut.extract_frames("in.mp4", "frames/f_%04d.png", fps=2, scale=(640, 360)).run()
intercut.thumbnail("in.mp4", "thumb.jpg", at="00:00:05", width=640).run()

# Two-pass encode (automatically runs pass 1 -> pass 2 and cleans up pass logs)
intercut.transcode("in.mp4", "out.mp4", video_bitrate="2M", crf=None, two_pass=True).run()

# Inspect media files or installed ffmpeg capabilities
info = intercut.probe_media("in.mp4")
encoders = intercut.capabilities()["encoder"]
```

### Command-line interface (`intercut`)

```bash
# Check a .ff pipeline or an existing ffmpeg command in ~25 ms before encoding
intercut check examples/pip_grid.ff --set in=a.mp4 --set cam=b.mp4
intercut check -- ffmpeg -i in.mp4 -vf scale=1280:720 -c:v libx264 -crf 24 out.mp4
intercut check --json -- ffmpeg -i in.mp4 -c:v rawvideo out.mp4

# Compile a .ff pipeline to a shell-ready ffmpeg command
intercut compile examples/palette_gif.ff --set width=320

# Decompile an existing ffmpeg command into readable .ff source
intercut decompile -- ffmpeg -i in.mp4 -vf scale=1280:720 -c:v libx264 -crf 24 -c:a copy out.mp4

# Emit Pipeline IR JSON from a .ff file or an existing ffmpeg command
intercut parse examples/pip_grid.ff
intercut parse -- ffmpeg -i in.mp4 -vf scale=1280:720 -c:v libx264 out.mp4

# Validate and execute with typed progress and JSON receipt (CLI or C libav* backend)
intercut run --json examples/palette_gif.ff --set in=in.mp4 --set out=out.gif
intercut run --backend libav --json examples/pip_grid.ff --set in=a.mp4 --set cam=b.mp4
intercut run --json -- ffmpeg -i in.mp4 -c:v libx264 -crf 24 out.mp4

# Visualize a pipeline DAG (ascii, mermaid, or Graphviz dot)
intercut graph examples/pip_grid.ff --format mermaid

# Start the .ff Language Server (JSON-RPC over stdio for VS Code / Neovim / Helix)
intercut lsp

# List what this machine's ffmpeg binary supports
intercut caps
intercut caps --kind encoder
```

### C11 library & native `libav*` backend (`c/ffir.h`, `build/libffir.a`, `build/ffir`)

The same IR JSON runs natively in C with zero Python dependency:

```bash
c/build.sh                           # compiles build/libffir.a, build/ffir, build/test_ffir
./build/ffir check  pipeline.ir.json # structural + live libav* pre-flight check
./build/ffir argv   pipeline.ir.json # compile IR -> ffmpeg argv directly in C
./build/ffir run    pipeline.ir.json --overwrite --json   # execute via libav* directly
./build/ffir frames pipeline.ir.json --max 10             # stream raw RGB24 video frames
```

From Python, pass `backend="libav"` to run any pipeline (including `.ff` scripts) through the isolated C `libav*` worker, or call `iter_frames()` to stream decoded/filtered RGB24 frames without muxing:

```python
import intercut

job = intercut.from_file("examples/pip_grid.ff", params={"in": "a.mp4", "cam": "b.mp4"})
receipt = job.run(backend="libav")

for w, h, rgb in job.iter_frames(max_frames=10):
    # numpy: arr = np.frombuffer(rgb, dtype=np.uint8).reshape(h, w, 3)
    ...
```

---

## Preview an edit

```sh
intercut timeline examples/montage.ff -o timeline.svg
intercut timeline examples/pip_grid.ff --expand --at 1
intercut timeline examples/animated.ff --at 1.5
```

[Run an asynchronous edit](docs/async.md), stream CLI progress, or try
the [browser scrubber](wasm/README.md#try-the-interactive-scrubber).
Run `python -m examples.async_render` from a checkout to generate the input
and preview video locally.

[![Video clips, soundtrack and transition timing in the NASA montage](docs/images/timeline.svg)](docs/timeline.md)

The [timeline guide](docs/timeline.md) explains stream selection, timestamp
offsets and how to embed thumbnails and waveforms from local media.
The preview above uses the [NASA source clips](docs/space.md).

## How it works

![Python, .ff and FFmpeg commands produce one JSON pipeline. Validate it locally, then run it with the FFmpeg CLI or native C backend.](docs/images/pipeline.svg)

1. **Introspection (`tools/av_probe.c` + `tools/make_surface.py`)**: A small C probe linked against your installed `libav*` reads `AVOption` structs directly — capturing **11,412 rows across 1,793 objects** (including all 483 filters, which `ffmpeg -h full` omits), plus native types, defaults, numeric ranges, struct offsets, and enum constants.
2. **Pipeline IR (`ir/ir.schema.json`)**: A serializable JSON contract modeling inputs, filter graphs, outputs, streams, mappings, and typed escape hatches (`raw_filter`, `raw_argv`).
3. **Lossless CLI parser/compiler & decompiler (`tools/ir_roundtrip.py`, `ffmpeg_sdk/decompile.py`)**: Parses real `ffmpeg` commands into IR, compiles them back without dropping or renaming options, and decompiles them into readable `.ff` source (58/58 runnable corpus commands).
4. **Two backends over one IR (`runtime/` + `c/`)**: The CLI backend runs `ffmpeg` with managed multi-pass plans and typed progress/error parsing; the C11 `libffir` backend (`c/ffir.h`) executes the same IR directly via `libavformat`/`libavcodec`/`libavfilter` with bit-exact decoded video + audio parity on lossless pipelines (verified by gate G12).

---

## Verification suite (17 gates)

Run the entire verification suite (which builds the C probe and `libffir`, regenerates and checks the option surface, runs round-trip, C differential parity, and byte-identity across 63 real-world commands, and runs all `pytest` tests):

```bash
tools/check.sh       # all 17 gates
tools/check.sh -v    # verbose output
```

Current status against `ffmpeg 9.1` (config `sha256:c42b8134be6f1057`, GPL build):

- **Introspected surface:** 1,800 objects, 4,805 distinct AVOptions, 4,558 enum constants (0 orphaned), 19 opaque option types.
- **CLI completeness ledger:** all 194 unique CLI switches classified ([`LEDGER.md`](LEDGER.md)), including the 12 CLI-only features `libav*` does not provide.
- **Command round-trip:** 58 of 58 runnable corpus commands parse to schema-valid IR and compile back with every written option token preserved and 0 gaps (5 of 63 skipped because this Homebrew build lacks `drawtext`, `subtitles`, `zscale`, or NVENC).
- **Output parity:** 49 byte-identical, 9 media-identical (differing only in non-deterministic container headers such as Matroska SegmentUIDs), 5 skipped, 0 unexplained (456 output files verified by decoded audio/video frames, 68 by exact bytes).
- **Differential backend parity (G12):** C `libav*` backend produces bit-exact decoded video and audio MD5 matches against the `ffmpeg` CLI backend on lossless remux, filtered transcode, and complex multi-input `.ff` DAG pipelines.
- **Tests:** all 17 gates pass (`rc=0`), including 68 `pytest` checks (`tests/test_gates.py`, `tests/test_sdk.py`, `tests/test_graph.py`, `tests/test_dsl.py`, `tests/test_c_backend.py`, `tests/test_probe_viz_lsp.py`) and 13 pure C unit tests (`build/test_ffir`).

| Gate | Command | What it verifies |
| --- | --- | --- |
| Probe build | `tools/build_probe.sh` | `tools/av_probe.c` compiles and links against installed `libav*` headers. |
| Census + ledger (G1–G7) | `python3 tools/census.py gate` | Every CLI option classified, no stale rows, probe covers all 483 filters and sampled CLI AVOptions, opaque types under cap. |
| Ledger freshness | `python3 tools/make_ledger.py --check` | Committed `ledger/ledger.json` and `LEDGER.md` match the live `ffmpeg` build. |
| Schema format | `python3 tools/fmt_schema.py --check` | `ir/ir.schema.json` uses canonical formatting. |
| Surface checks | `python3 tools/make_surface.py --check` | 0 orphaned enum constants, valid ranges, matches `surface/manifest.json`. |
| Reproducibility (G11) | `python3 tools/check_reproducible.py` | Surface regeneration is byte-identical across differing `PYTHONHASHSEED` values. |
| IR schema | `uv run --with jsonschema python tools/validate_ir.py` | 8 valid examples pass schema + cross-reference checks; 10 invalid examples fail for their named reasons. |
| Positional filter binding (G8) | `python3 tools/check_positional.py` | Positional filter arguments bind to the exact `AVOption` slots `libavfilter` binds (50 args / 22 chains, 0 disagreements). |
| Static surface validation | `python3 tools/validate_surface.py ir/examples/*.ir.json --time --repeat 3` | Example pipelines validate in <2 ms (budget: 100 ms). |
| Run plan (G9) | `python3 tools/check_run.py` | Two-pass IR matches manual two-pass output bytes; pass logs stay isolated; partial files reported on failure. |
| Typed runtime | `python3 tools/check_runtime.py` | `-progress` parses into typed events; all 10 failure fixtures classify to the expected class and IR path. |
| Pre-flight (G10) | `python3 tools/check_preflight.py` | 8 valid examples pass; 5 invalid pipelines fail naming `codec`, `format`, `container`, `pix_fmt`, or `filter`. |
| C `libav*` backend (G12) | `python3 tools/check_c_backend.py` | Builds `libffir.a`/`ffir`, passes 13 C unit tests, and proves bit-exact decoded video + audio parity between CLI and C `libav*` backends on remux, filtered transcode, and complex `.ff` DAGs plus RGB24 frame extraction. |
| Byte identity | `python3 tools/byte_identity.py --check` | Compiled IR commands match hand-written corpus commands on output bytes or decoded media. |
| Runtime fixtures fresh | `python3 tools/capture_runtime.py --check` | Installed `ffmpeg` emits the same error wording and progress fields as committed fixtures. |
| Argv round-trip | `uv run --with jsonschema python tools/ir_roundtrip.py` | Every runnable corpus command round-trips stably, validates against the schema, and preserves every written option token. |
| Pytest suite | `uv run --with jsonschema --with pytest python -m pytest -q tests/` | Runs gate wrappers and end-to-end `.ff` DSL, decompiler, C backend, input probing, DAG visualizer, LSP, graph, SDK, and CLI tests (68 tests). |

---

## Documentation & layout

- **[`SPEC.md`](SPEC.md)** — Architecture, design rationale, phasing roadmap, and empirical findings.
- **[`ir/README.md`](ir/README.md)** — Pipeline IR data model, compile rules (`IR -> argv` and `IR -> libav*`), and invariants.
- **[`LEDGER.md`](LEDGER.md)** — Generated classification of all 194 CLI switches in `ffmpeg 9.1`.
- **[`surface/SURFACE.md`](surface/SURFACE.md)** — Summary of the probed `libav*` option surface.
- **[`GAPS.md`](GAPS.md)** — History of closed round-trip gaps and gate defects.

```
pyproject.toml             Installable package metadata and `intercut` CLI entry point
intercut/                Python entry points
ffmpeg_sdk/                SDK implementation, .ff language (dsl.py), decompiler, input probe, DAG visualizer (viz.py), LSP (lsp.py), Graph/Stream, CLI
c/                         C11 library (ffir.h, libffir.a), JSON IR parser, argv compiler, libav* executor, standalone `ffir` CLI, and C tests
examples/                  Example .ff pipelines (pip_grid.ff, palette_gif.ff, helpers.ff)
runtime/                   Execution engine: preflight.py, run.py, progress.py, errors.py, fixtures/
ir/                        Pipeline IR schema (ir.schema.json), examples, and invalid test cases
tools/                     Introspection probe (av_probe.c), surface/ledger generators, parser/compiler, gates
corpus/commands.txtl       63 real-world ffmpeg commands for round-trip and media parity verification
ledger/                    Machine-readable CLI completeness ledger (rendered in LEDGER.md)
surface/                   Summary manifest of probed libav* options (rendered in surface/SURFACE.md)
tests/                     Pytest suite: gates (test_gates.py), SDK (test_sdk.py), graphs (test_graph.py), DSL (test_dsl.py)
```

## CI and releases

GitHub Actions runs on pull requests, pushes to `main`, version tags and manual
dispatches. The package job builds the wheel from the source distribution,
checks metadata and uploads both files with SHA-256 checksums. The Linux job
tests the C library and selected Python suites on Debian 13. The macOS jobs
run all 17 gates on Python 3.10 and 3.14 with Homebrew FFmpeg, including
the VideoToolbox corpus case. Both platforms test the wheel outside the checkout.

For a local macOS run, install Homebrew FFmpeg and pkgconf, then install
`uv`, `pytest` and `jsonschema` in your Python environment. Run
`bash .github/verify.sh` **in a disposable checkout**. When FFmpeg differs
from the recorded build, the script regenerates the ledger, surface and runtime
fixtures before verification. The byte-identity baseline stays fixed.
New unclassified FFmpeg options require review in `tools/make_ledger.py`.

Stable tags publish tested packages and checksum manifests to GitHub
Releases. The separate [registry workflow](docs/releases.md) publishes
those same files to PyPI, npm and GitHub Packages.
