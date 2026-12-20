# Intercut

Intercut is a Python library and command-line tool for writing FFmpeg
filter graphs. You can describe an edit in a small language called
[`.ff`](docs/dsl.md) or build the graph in [Python](docs/python.md).

FFmpeg can process several inputs and produce multiple outputs in a
single pass. As the graph grows, it gets harder to trace the connections
between filters in a long `-filter_complex` string. With Intercut you can
name intermediate streams, reuse them across outputs and group related
steps into functions.

Here’s the same edit in FFmpeg and Intercut. Both versions trim and
resize a [clip of the Sun](docs/space.md#sources) once, then put a
grayscale copy beside the original.

![FFmpeg uses split to feed hue and hstack. In Intercut, both filters use the same variable, color. The resulting frame shows the Sun in color on the left and grayscale on the right.](docs/images/filter-comparison.png)

The slice `sun.v[1s..3s]` runs `trim` and then `setpts=PTS-STARTPTS`
before resizing. That gives the first retained frame a timestamp of zero.
The output setting `h264(crf: 18)` selects the `libx264` encoder.

<details>
<summary>Copy the code and see how to control timestamps and encoding</summary>

Start with a video at least three seconds long named `sun.mp4`. Both versions
write `pair.mp4`, so run them in separate directories to keep both files.

**FFmpeg** (handwritten)

```sh
ffmpeg -i sun.mp4 -filter_complex '
  [0:v]trim=1:3,setpts=PTS-STARTPTS,
       scale=480:-2,split[color][copy];
  [copy]hue=s=0[mono];
  [color][mono]hstack[out]
' -map '[out]' -c:v libx264 -crf 18 \
  pair.mp4
```

**Intercut** (save as `compare.ff`)

```ff
sun = open("sun.mp4")

color = sun.v[1s..3s]
        |> scale(480, -2)
mono = color |> hue(s: 0)
pair = hstack([color, mono])

pair -> "pair.mp4" { h264(crf: 18) }
```

Run `intercut compile compare.ff` to inspect the generated command or
`intercut run compare.ff --no-overwrite` to render it. Intercut adds
`split` because both `hue` and `hstack` read `color`.

To keep the original frame timestamps through the [trim](docs/dsl.md#select-tracks-and-control-timing),
replace the `color` assignment with these lines. Setting `reset_pts: false`
omits `setpts` from the graph.

```ff
color = sun.v |> trim(start: 1s, end: 3s, reset_pts: false)
              |> scale(480, -2)
```

To name the encoder directly, replace the output line with the
equivalent `codec` call. You can also choose another encoder available
in your FFmpeg build and supply its options.

```ff
pair -> "pair.mp4" { codec("libx264", crf: 18) }
```

</details>

[Installation](#install--quick-start) · [Graph walkthrough](#picture-in-picture) · [Coding agent results](#how-coding-agents-performed) · [Examples](examples/README.md)

## How it works

![Python, .ff and FFmpeg commands produce one JSON pipeline. Validate it locally, then run it with the FFmpeg CLI or native C backend.](docs/images/pipeline.svg)

Intercut translates a `.ff` program or a Python graph into the same kind
of [plan](ir/README.md). The plan records the inputs, the connections
between filters and the streams that go to each output. You can inspect
it, save it as JSON or [import an existing FFmpeg command](docs/cli.md#from-a-command-to-a-verified-video).

FFmpeg builds differ in which codecs, filters and options they support.
Intercut reads those definitions from the libraries on your machine so it
can flag problems before you start a render. You can see the command it
will run with `intercut compile` or `job.to_shell()` in Python. By default
Intercut runs the FFmpeg CLI. The [native C backend](ir/README.md#native-execution)
can also run a subset of graphs.

### How coding agents performed

We asked GPT-6.3 Astra and GPT-6 Luna to write the same six edits in
`.ff` and as FFmpeg commands. Each model tried each task five times per
tool, with and without a short syntax reference. We checked the decoded
frames, timestamps and audio on two sets of clips.

| What the models saw | First attempts that passed with `.ff` | With the FFmpeg CLI |
| --- | ---: | ---: |
| Task and a short syntax reference for the assigned tool | 59/60 | 45/60 |
| Task alone | 0/60 | 42/60 |

On these tasks, the models did better with `.ff` when they had a syntax
reference. Without it, neither model produced a passing `.ff` program.
If you're using a coding agent, include a [short example](docs/dsl.md).
The [study notes](https://github.com/kmatzen/intercut/blob/main/benchmarks/agents/first-attempts.md)
describe the development build, the six tasks and what happened when
the models got a chance to fix their mistakes.

### Frame access

You can also read individual frames and their presentation timestamps.
In Python, [`AsyncVideoReader`](docs/async-video.md) decodes ahead on a
separate thread while your code processes the current frame. You can
work with NumPy views on the CPU or pass CUDA frames to CuPy or PyTorch
using [DLPack](docs/video.md#cuda-dlpack). The CUDA path keeps the pixels
on the GPU.

In Node and browsers, the [WebAssembly reader](wasm/README.md#asynchronous-frame-inspection)
can decode in a worker and return RGB bytes and a timestamp for each frame.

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

### Python and Node

For Python, install the [FFmpeg prerequisites](#source-checkout) first.
Then install the CLI in a Python virtual environment or the WebAssembly
package in an npm project.

```sh
python -m pip install intercut
intercut doctor --json
npm install @kmatzen/intercut
```

The [Python package](https://pypi.org/project/intercut/) includes the CLI.
The [npm package](https://www.npmjs.com/package/@kmatzen/intercut) provides
[WebAssembly video sessions for Node, browsers and workers](wasm/README.md).

### Source checkout

Use the checkout for the examples. You can also install the tested
artifacts directly from [GitHub Releases](docs/releases.md#install-from-github-releases).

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

Open `build/multitrack/review.html` to scrub the edit. The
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

### Find an example

In a source checkout, run `intercut reference` for a compact, runnable
language guide. Search the [offline catalog](docs/catalog.md) for programs,
templates and importable functions. Contributions are welcome.

```sh
intercut catalog --search overlay
intercut catalog montage --json
intercut catalog helpers
```

## Picture in picture

Suppose you have a screen recording (`clip.mp4`, 24 fps) and a webcam
recording (`camera.mp4`, 30 fps). You want the webcam view in the lower
right corner, with one output frame for each frame of the screen recording.

Save the following as `inset.ff` alongside the two videos. The first input
to `overlay` is `screen.v`, so `sync: "primary"` uses the screen recording's
timestamps.

```ff
screen = open("clip.mp4")
camera = open("camera.mp4")
inset = camera.v |> scale(96, -2)
picture = overlay(screen.v, inset, x: "W-w-8", y: "H-h-8", sync: "primary")
picture -> "mix.mkv" { codec("ffv1", media: "video") }
```

If you're choosing the clips or calculating the layout in Python, you
can build the same graph directly.

```python
import intercut as ff

graph = ff.Graph()
screen = graph.input("clip.mp4")
camera = graph.input("camera.mp4")
inset = camera.video.scale(96, -2)
picture = screen.video.overlay(inset, x="W-w-8", y="H-h-8", sync="primary")
graph.output("mix.mkv", video=picture, video_codec="ffv1")
job = graph.to_pipeline()
print(job.to_shell())
```

<details>
<summary>FFmpeg command generated by both examples</summary>

```sh
ffmpeg -i clip.mp4 -i camera.mp4 \
  -filter_complex '[1:v:0]scale=96:-2[p0];[0:v:0][p0]overlay=x=W-w-8:y=H-h-8:ts_sync_mode=default[p1];[0:v:0][p1]blend=all_opacity=0:repeatlast=0:eof_action=pass[vout0]' \
  -map '[vout0]' -c:v ffv1 -enc_time_base:v filter -fps_mode:v passthrough mix.mkv
```

The final `blend` filter keeps the [screen recording's timestamps](docs/sync.md)
even if the camera supplies an extra frame at the end. The output contains
one lossless FFV1 video track and no audio.

</details>

Run these commands from the directory containing the two videos.
`--probe-inputs` checks that the selected streams exist.

```sh
intercut check inset.ff --probe-inputs
intercut compile inset.ff
intercut run inset.ff --no-overwrite
```

This Matroska file stores timestamps in milliseconds. At 24 fps the
second frame falls at 1/24 of a second, which rounds to 42 ms. Allow
for that rounding when you [compare timestamps](docs/sync.md#check-a-saved-video)
with the screen recording.

```sh
intercut verify mix.mkv --reference clip.mp4 --timestamps --tolerance 1/1000
```

## Choose a guide

| Goal | Start here |
| --- | --- |
| Build a graph, encode multiple outputs and handle failures | [Python pipelines](docs/python.md) |
| Write parameterized edits with reusable functions | [The .ff language](docs/dsl.md) |
| Import FFmpeg arguments, check a file, run a saved plan or set up editor support | [CLI and language server](docs/cli.md) |
| Composite different frame rates and assert output PTS | [Overlay clocks and verification](docs/sync.md) |
| Catch a missing overlay, frozen picture or wrong audio track | [Check decoded pictures and sound](docs/sync.md#check-pictures-and-sound) |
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
builds the Python packages, installs the source archive with Homebrew,
tests native code and Python on Linux and macOS and checks WebAssembly
in Node and Chrome. The [verification guide](docs/verification.md)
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
