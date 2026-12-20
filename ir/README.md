# The Pipeline IR

The [JSON schema](ir.schema.json) describes two kinds of pipeline.
Save a Python pipeline with `job.to_json()` and restore one with `ff.from_json(path)`.
The CLI uses `intercut parse` and accepts the result with `--ir`. Plans reference
external files. They can also include raw FFmpeg options. Review paths, flags
and parser gaps on the [original command](../docs/cli.md) before saving it.

## Inspect a plan

Start with the [quick start](../README.md#install--quick-start) to create
`build/multitrack/plan.json`. Run from the repository root because the media
paths in this plan are relative.

```sh
intercut check --ir build/multitrack/plan.json --probe-inputs
intercut compile --ir build/multitrack/plan.json --json
intercut timeline --ir build/multitrack/plan.json --probe-inputs --at 0.5 --format json
```

The maps select video 0, audio 1 and audio 0 in that order. The second
input audio track becomes the first audio track in the output. The graph
compiler scopes the codecs to their **output** ordinals with
`-c:a:0 pcm_s16le -c:a:1 flac`. The [timeline](../docs/timeline.md)
reads the delayed track's first timestamp from the media when probing.

## Pipeline forms

The 1.1.0 application form has an ordered `application` array and no file inputs or outputs.
The first entry is a named `source`. Each subsequent `transform` or `sink` references an earlier
producer by name in `from`. Names are unique and every producer must lead to a sink.
Only the host supplies executable bindings. See [application pipelines](../docs/video.md#application-pipelines).

The 1.0.0 FFmpeg form has three top-level stages **inputs → graphs → outputs**, plus global and progress settings.

```
global     threads · log_level · timestamps · hw_devices · auto_conversion_filters · options
inputs[]   id · url · format · seek · ts_offset · loops · hwaccel · read_rate · decoders · options · written
graphs[]   id · nodes[] (decode | filter | convert | label | raw_filter) · links[] · resources · spelling
outputs[]  id · url · format · seek · on_exists · mappings[] · streams[] · metadata · attachments · options · written
             streams[]: media · source · codec · codec_spelling · rc · bitstream_filters ·
                        disposition · display_matrix · timestamps · frames · options · written
progress   enabled · url · fields · period · cancel · receipt
raw_argv   pre[] · post[]
```

---

## Fields to review

| IR concept | Why it is modeled this way |
| --- | --- |
| `seek` | The owner determines flag placement. Input-side `-ss` seeks in the demuxer. Output-side `-ss` discards decoded material before the cut. Stream copy can constrain the first usable keyframe. |
| `convert` nodes | Explicit pixel and sample format conversions make quality and performance choices visible in a plan. |
| `options` maps | Every codec, filter, muxer, demuxer, and bitstream filter exposes its own `AVOption` table. Keeping them in `options` dictionaries keyed by `ffmpeg`'s own option names lets the generated build surface type-check them without hand-coding thousands of schema fields that break across releases. |
| `written` option lists | Semantic maps (`rc`, `options`, `force_key_frames`) exist for validation. To prevent the compiler from silently renaming or dropping flags the caller supplied (for example, turning bare `-crf 23` into `-crf:v 23`), `input`, `output`, and `outputStream` also record `written` `{token, value}` pairs so the CLI compiler prints what the caller actually wrote. |
| Typed `mappings` | Structured selectors (such as `{kind: "media", file: "in0", media: "audio", index: 3}`) can be checked against probed input streams, avoiding brittle regexes over `-map` strings. |
| `rc` | Rate control groups quality, bitrate and pass settings. `rc.spelling` preserves codec-specific names such as `-cq`. |
| `on_exists` | The compiler emits `-y` for `overwrite`. FFmpeg treats it as a global flag. The managed CLI runner also adds `-y` by default. Use fresh destinations and review explicit flags even with `--no-overwrite` or `run(overwrite=False)`. |
| Typed escape hatches (`raw_filter`, `raw_argv`) | Unmodeled filter fragments and raw CLI tokens remain typed IR nodes instead of opaque strings, so they still serialize, participate in schema validation, and appear in run receipts. |

---

## Animation data

For [keyframed layers](../docs/timeline.md#query-and-edit-by-id),
`graphs[].nodes[].keyframes` records points, easing and control values by
property. The filter options contain the executable expressions. Use
`job.with_keyframe("n8.x", "3/2", 240)` on the [animated example](../examples/animated.ff)
or `intercut timeline --key` with `--save-ir` to update both together.
Node IDs belong to the compiled plan and can change after a graph edit.

## Compile to FFmpeg arguments

File options attach to the *next* input or output. The CLI compiler (`tools/ir_roundtrip.py:emit`) emits global flags first, then each input's options followed by `-i <url>`, then filter graphs, then each output's options followed by `<url>`.

| IR field | Emitted `ffmpeg` argv |
| --- | --- |
| `global.threads` | `-threads N` (global, at the front of argv) |
| `inputs[i].seek` | `-ss`, `-to` and `-t` before this input’s `-i` |
| `inputs[i].ts_offset` | `-itsoffset` before `-i`, shifting the input streams together |
| `outputs[o].seek` | `-ss`, `-to` and `-t` in the output block |
| `inputs[i].format`, `.decoders`, `.options` | `-f <fmt>`, `-c:<media> <decoder>`, and input options before `-i` |
| `inputs[i].hwaccel` | `-hwaccel`, `-hwaccel_device`, `-hwaccel_output_format` |
| `graphs[g]` (per-stream linear or labelled chain) | `-vf <chain>` or `-af <chain>` on the owning output stream, preserving argument order and aliases via `spelling` |
| `graphs[g]` (multi-input / complex graph) | `-filter_complex <graph>` in topological order, preserving written chain layout and pad labels via `spelling` |
| `graphs[g].raw` | `-filter_complex <raw>` verbatim, with `raw_exports` declaring exported pad names |
| `graphs[g].nodes[kind=convert]` | The corresponding `format`, `scale`, `aformat`, or `aresample` filter |
| `outputs[o].mappings[]` & pad-bound `streams[]` | `-map <selector>` and `-map [<pad>]`, emitted in written order using `map_index` |
| `outputs[o].streams[].codec` | `-c:<media> <codec>` (or `codec_spelling`, e.g. `-vcodec`), `copy` verbatim |
| `outputs[o].streams[].written` | Exact `{token, value}` pairs as written (used instead of re-deriving `rc`, `options`, `frames`, `force_key_frames`, `disposition`, and two-pass flags) |
| `outputs[o].streams[].rc` / `.options` (when `written` is absent) | Canonical `-crf` / `-qp` / `-b:` / `-maxrate:` / `-bufsize:` and sorted `-<name>:<media> <value>` |
| `outputs[o].streams[].bitstream_filters` | `-bsf:<media> f1,f2=k=v` |
| `outputs[o].media_policies` | `-vn`, `-an`, `-sn`, `-dn` |
| `outputs[o].on_exists` | `-y` for `overwrite`, omitted for `fail` |
| `progress` | `-nostats -progress <url>` when enabled. The default is `pipe:2`. The managed CLI runner routes progress to `pipe:1`. |

The compiler sorts options in newly constructed option maps. When a parsed
command contains `written` entries, the compiler can reuse the original tokens.
Review the compiled arguments after changing the JSON. Prefer changing the
original graph or command and rebuilding the plan.

## Native execution

The [C library](../c/ffir.h) parses JSON, validates a pipeline, constructs
arguments or executes supported graphs directly through FFmpeg libraries.
The Python API runs `job.run(backend="libav")` in an isolated `ffir` subprocess.
Use the CLI backend for raw options, the managed two-pass runner and typed
Python progress callbacks. The native executor rejects escape hatches with
`EscapeHatchUnsupported`.

See [native pipeline coverage](../docs/native-pipelines.md) for output
routing rules, a comparison with the FFmpeg executable and the timing
differences observed with two input containers.

To run the quick start plan a second time with the native worker, first
give the copy a new destination. Run this Python block from the repository
root with unused filenames.

```python
from pathlib import Path
import intercut as ff

root = Path("build/multitrack")
ir = ff.from_json(root / "plan.json").to_ir()
ir["outputs"][0]["url"] = str(root / "native.mkv")
job = ff.from_ir(ir)
job.check(probe_inputs=True)
with (root / "native.json").open("x", encoding="utf-8") as plan:
    plan.write(job.to_json())
```

After generating the plan, the standalone worker needs no Python runtime.

```sh
c/build.sh
build/ffir check build/multitrack/native.json
build/ffir argv build/multitrack/native.json
build/ffir run build/multitrack/native.json --json
ffprobe -v error -show_entries stream=codec_name,start_time build/multitrack/native.mkv
```

Expect FFV1 at zero, PCM at 0.375 s and FLAC at zero. Use
`build/ffir frames PLAN.json --max 10` for binary RGB frame output or
`job.iter_frames(max_frames=10)` for Python tuples of width, height and
RGB bytes. See the [two-pass GIF consumer](../examples/README.md#native-c)
for a C application that loads and runs two plans.

## Validation

[Structural validation](../tools/validate_ir.py) checks identifiers, links
and exported pads in addition to JSON Schema. [Preflight](../runtime/preflight.py)
checks container, encoder, pixel format and filter compatibility. Probe inputs
to check actual stream selectors and durations. A successful check still
depends on the media and available resources at execution time.

## Option types from the local build

In `ir.schema.json`, `options` maps accept arbitrary JSON scalars because valid option keys and types depend on the installed `ffmpeg` build. `tools/make_surface.py` probes `libav*` directly (`tools/av_probe.c`) to generate per-object option tables under `build/surface-index/`, and `tools/validate_surface.py` uses those tables for validation.

- `libx264` option names are checked against the encoder's own table and child classes (with close-match suggestions for typos like `aqmode` → `aq-mode`).
- Enum values are checked against attached `AV_OPT_TYPE_CONST` members (for int and flags options).
- Numeric values are checked against the `min` and `max` bounds stored in `AVOption` structs.
- Every generated surface carries the build's `config_hash` and `census_fingerprint` so build mismatches are detectable.
