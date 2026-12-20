# Intercut

**Intercut turns FFmpeg pipelines into typed, reusable plans you can
validate before rendering.** It keeps the API small by reading
[option names, types and ranges](ir/README.md#option-types-from-the-local-build)
directly from the codecs and filters in your installed FFmpeg build.

[Install & quick start](#install--quick-start) · [Preview an edit](#preview-an-edit) · [Examples](examples/README.md)

## How it works

![Python, .ff and FFmpeg commands produce one JSON pipeline. Validate it locally, then run it with the FFmpeg CLI or native C backend.](docs/images/pipeline.svg)

1. **Build a plan.** Start with [Python](docs/python.md), a [`.ff` program](docs/dsl.md)
   or an [existing FFmpeg command](docs/cli.md#from-a-command-to-a-verified-video).
   All three produce a [JSON plan](ir/README.md) you can review, diff and replay.
2. **Check before encoding.** Catch unavailable encoders and invalid filter
   options. Add `--probe-inputs` to check stream selections and seek bounds
   against the actual media.
3. **Run the plan.** Intercut uses the FFmpeg CLI by default and manages
   multiple passes, progress and receipts. Supported graphs can also run
   through the [native C backend](ir/README.md#native-execution).
   Use [`intercut verify`](docs/sync.md#check-a-saved-video) to check the saved file.

Try the [five-second montage](examples/montage.ff) from a source checkout
with libx264 and AAC available. These commands check the edit and print the
FFmpeg command without opening the clips or rendering a frame.

```sh
intercut check examples/montage.ff
intercut compile examples/montage.ff
```

## Install & quick start

### Homebrew CLI

On macOS with the Xcode command line tools, tap this repository once.
Homebrew installs FFmpeg, pkgconf and the CLI's Python environment.

```sh
brew tap kmatzen/intercut https://github.com/kmatzen/intercut.git
brew install kmatzen/intercut/intercut
intercut doctor --json
```

For the development CLI from main, use
`brew install --HEAD kmatzen/intercut/intercut` in place of the stable install.
For `import intercut` in your own Python environment, use pip.

### Source checkout

Use the checkout for the examples or install from
[GitHub Releases](docs/releases.md#install-from-github-releases).
Python and the CLI ship as `intercut`.
The [Node and browser package](wasm/README.md) is `@kmatzen/intercut`.

You need Python 3.10+, FFmpeg 7+ with `ffmpeg` and `ffprobe` on your path,
a C11 compiler, pkg-config and the matching FFmpeg development libraries.
Intercut builds a small probe on first use.

- On macOS, install the Xcode command line tools and run `brew install ffmpeg pkgconf`.
- On Debian 13, run `sudo apt install git python3-venv build-essential pkg-config ffmpeg libavdevice-dev`.
  That development package pulls in the codec, format, filter, utility, scaling and resampling headers.

```sh
git clone https://github.com/kmatzen/intercut.git
cd intercut
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
intercut doctor --json
python -m examples.multitrack
intercut timeline --ir build/multitrack/plan.json --probe-inputs --at 0.5
```

Open **`build/multitrack/review.html`** to scrub the edit. The
[multitrack example](examples/README.md#reorder-audio-tracks) generates
three seconds of video and two tones without a download. It moves the
delayed tone to the first audio slot and checks that it still starts
375 ms after the picture in `review.mkv`. Use `--output` with a fresh
directory to run the example again.

To make the [offline montage](examples/README.md#cut-a-highlight-montage)
and run the [visual recipe gallery](examples/README.md), add the optional
NumPy extra. These examples also use H.264 via libx264 and AAC.

```sh
python -m pip install -e '.[frames]'
python -m examples.montage
python -m examples.use_cases
```

Play `build/montage/montage.mp4` and open `build/use-cases/storyboard.png`.
The gallery includes a [two-pass GIF](examples/README.md#choose-an-interface)
implemented in Python, `.ff`, a shell script and C.

### Start with a working edit

In a source checkout, run `intercut reference` for a compact, runnable
language guide. Search the [offline catalog](docs/catalog.md) for programs,
templates and importable functions. Contributions are welcome.

```sh
intercut catalog --search overlay
intercut catalog montage --json
intercut catalog helpers
```

## Choose a guide

| Goal | Start here |
| --- | --- |
| Build a graph, encode multiple outputs and handle failures | [Python pipelines](docs/python.md) |
| Write parameterized edits with reusable functions | [The .ff language](docs/dsl.md) |
| Import FFmpeg arguments, check a file, run a saved plan or set up editor support | [CLI and language server](docs/cli.md) |
| Composite different frame rates and assert output PTS | [Overlay clocks and verification](docs/sync.md) |
| Repair missing stream maps and unavailable encoders | [Structured diagnostics](docs/diagnostics.md) |
| Print an ASCII timeline, follow filter branches or inspect keyframes | [Timelines and composition](docs/timeline.md) |
| Read frames, process pixels or work with HDR and CUDA DLPack | [Video sessions](docs/video.md) |
| Seek and build a contact sheet with an installed library | [C, C++ and Node](docs/native.md) |
| Inspect local video in a browser | [WebAssembly viewer](wasm/README.md#inspect-a-frame-in-a-browser) |

### Python API

Inspect the plan created by the quick start without re-encoding.

```python
import intercut as ff

job = ff.from_json("build/multitrack/plan.json")
job.check(probe_inputs=True)
print(job.to_shell())
timeline = job.to_timeline(probe_inputs=True)
for track in timeline.tracks:
    print(track.media, track.index, track.start, track.end)
```

Build a new plan with `ff.transcode`, `ff.Graph`, `ff.from_file` for a
`.ff` program or `ff.from_cli` for an existing command. Inspect imported
commands for parser gaps before saving a plan. Use fresh output paths
and review overwrite flags before running trusted plans.
[Try the Python walkthrough](docs/python.md).

### Coding agents

Use the [Intercut skill](skills/intercut/SKILL.md) for media tasks and
[AGENTS.md](AGENTS.md) for repository checks. The wheel includes
`intercut/SKILL.md`. For scripts, start with `intercut doctor --json`
and [validate the original input](docs/cli.md) before rendering.

## Preview an edit

[![The Sun, TESS and Earth at one, two and a half and four seconds in the edit](docs/images/shots.webp)](examples/README.md#one-edit-three-outputs)

[Watch the five-second edit](examples/README.md#one-edit-three-outputs) made with
[public-domain NASA footage](docs/space.md). Follow the same shots through a
[dissolve and wipe](examples/montage.ff), a [four-way mosaic](examples/README.md#build-a-mosaic)
or a [moving inset](docs/timeline.md#animate-a-layer).

From the repository root, inspect the first crossfade without any media files.

```sh
intercut timeline examples/montage.ff --format ascii --width 72 --at 7/4
```

```text
@ 1.75s                  0s          1.25s       2.5s       3.75s     5s
V0 montage.mp4           ################|##############################
  in0:v:0 first.mkv      ################|##
    source 2s
  in1:v:0 second.mkv                   ##|################
    source 3/4s
  in2:v:0 third.mkv                      |           ###################
  fade                                 **|**
  wipeleft                               |           *****
A0 montage.mp4           ################|##############################
  in3:a:0 music.wav      ################|##############################
    source 7/4s
  fade in                **              |
  fade out                               |                         *****
```

At `|`, the edit mixes the first shot at 2 seconds with the second at 3/4
of a second. The music is at 7/4 seconds. Each `#` bar shows a track or
clip and `*` marks a transition or fade. Use `--expand` to see filter
branches or `--format json` to query the same instant in a script.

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

Read each bar against the output clock. The second shot starts half a
second into its source and enters the edit at 1.5 seconds. The
[timeline guide](docs/timeline.md) shows how to add the thumbnails and
waveforms above with `--previews` and the [NASA clips](docs/space.md).

## CI and releases

[GitHub Actions](https://github.com/kmatzen/intercut/actions/workflows/ci.yml)
builds the Python packages, tests native code and Python on Linux and macOS
and checks WebAssembly in Node and Chrome. The [verification guide](docs/verification.md)
covers local tests, build-specific snapshots and parity checks. Stable tags
publish tested artifacts to GitHub Releases. Follow the
[release guide](docs/releases.md) for registry publishing and upgrades.

[Replay the agent benchmark](benchmarks/agents/README.md) to compare decoded
media from Intercut and raw FFmpeg against an independent grader.

Intercut's own code is licensed under [Apache-2.0](LICENSE).
See [distribution and third-party licenses](docs/licensing.md).

For design details see the [specification](SPEC.md), [roadmap](ROADMAP.md),
[CLI option ledger](LEDGER.md), [probed option tables](surface/SURFACE.md)
and [round-trip history](GAPS.md).
