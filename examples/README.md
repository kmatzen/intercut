# Media recipes

[Overlay mixed rates and verify timestamps](../docs/sync.md) ·
[Run renders with FastAPI and asyncio](render_api/README.md) ·
[Run Python callbacks before encoding](../docs/video.md#editing-video-before-native-encoding) ·
[Reorder audio tracks](#reorder-audio-tracks) ·
[Cut a montage](#cut-a-highlight-montage) · [Animate an inset](#animate-a-moving-inset) ·
[Inspect streams and audio](#inspect-streams-and-audio) · [Compare pixels](#compare-pixels) ·
[Preview a GIF](#one-edit-three-outputs) · [Build a mosaic](#build-a-mosaic) ·
[Find cuts](#compare-cpu-and-gpu-detection) · [Native and WebAssembly contact sheets](../docs/native.md)

The gallery uses [public-domain NASA footage](../docs/space.md). The offline
demo generates its own test pattern so you can run it without downloading anything.

Run the [Python examples](use_cases.py) from the repository root. The default
run creates three seconds of motion and audio, then processes the clip eight
ways. It downloads no media. The CUDA example runs only when selected.
For a multi-clip edit with music, run the separate [highlight montage](#cut-a-highlight-montage).

Use Python 3.10+, FFmpeg and ffprobe, a C compiler, pkg-config and FFmpeg
development headers as described in the [installation guide](../README.md#install--quick-start).
The demo uses libx264, AAC, FFV1, PCM, GIF and PNG. Install the SDK's NumPy extra
with NumPy 1.23 or newer for DLPack.

```sh
python -m pip install -e '.[frames]'
python -m examples.use_cases --list
python -m examples.use_cases
```

Open `build/use-cases/storyboard.png` to see the original colors on the top
row and the inverted colors below. Compare the transition with the first
entry in `cuts-cpu.json`. It should point to frame 36 at 3/2 seconds.
`report.json` summarizes each selected recipe.

| Goal | Case | Output and SDK feature |
| --- | --- | --- |
| Inspect incoming media | [`audit`](#inspect-streams-and-audio) | `audit.json` combines stream and container metadata with the first frame's bit depth, color interpretation and dynamic HDR flags. |
| Make a review copy | [`proxy`](#inspect-streams-and-audio) | `proxy.mp4` is a 160-pixel-wide H.264 preview with optional AAC. The validated pipeline in `proxy.json` records the input and output paths. |
| Make a looping preview | [`gif`](#one-edit-three-outputs) | `palette.png` stores the global palette. A second graph uses it to encode `preview.gif` at 10 fps. |
| Prepare speech for transcription | [`speech`](#inspect-streams-and-audio) | `speech.wav` contains mono 16 kHz signed 16-bit PCM. The example imports an FFmpeg command with `from_cli()` and validates it against the input. |
| Browse a long clip | [`storyboard`](#one-edit-three-outputs) | `storyboard.png` tiles eight frames selected by decoded frame number. `index/` holds a reusable presentation timestamp index. |
| Find potential edits | [`cuts`](#compare-cpu-and-gpu-detection) | `cuts-cpu.json` lists zero-based frame numbers, presentation times in seconds and mean absolute RGB changes on a sparse grid. NumPy imports each frame with DLPack. |
| Cover a fixed lower third | [`mask`](#compare-pixels) | `masked.mkv` shows a Python pixel edit in a native pipeline. The worker retains video timing and encodes available audio to PCM. This fixed mask does no object tracking. |
| Check an RGB intermediate | [`lossless`](#compare-pixels) | `rgb.mkv` stores the decoded RGB24 frames in FFV1. A second decode must match the original RGB SHA-256. The video-only writer uses a constant rate, falling back to 24 fps if unavailable. |
| Run cut detection on NVIDIA hardware | [`cuda`](#compare-cpu-and-gpu-detection) | `cuts-cuda.json` uses the same scoring function with NVDEC and CuPy. Only the per-frame score returns to the host. |

## Reorder audio tracks

The [multitrack example](multitrack.py) generates three seconds of video and
two tones. A pulsing 48 kHz track starts with the picture. A fading 32 kHz
tone stands in for commentary that starts 375 ms late. Make the commentary
the first audio track while keeping both tracks in sync.

Use the base install from the [quick start](../README.md#install--quick-start).
The script needs a new directory and works offline without NumPy.

```sh
python -m examples.multitrack
intercut timeline --ir build/multitrack/plan.json --probe-inputs --at 0.5
```

![The video and pulsing audio start at zero. The first output audio track shows the fading cue from 0.375 to 2.375 seconds.](../docs/images/multitrack.svg)

Open `build/multitrack/review.html` to scrub the plan or `timeline.svg` for a
static preview. Compare the plan with the start times printed from the actual
`review.mkv` file. Switch audio tracks in a player to hear each tone separately.

| Source in `tracks.mkv` | Destination in `review.mkv` | Codec | Start | End |
| --- | --- | --- | ---: | ---: |
| Video 0 | Video 0 | FFV1 | 0 s | 3 s |
| Audio 1 | Audio 0 | PCM, 32 kHz | 0.375 s | 2.375 s |
| Audio 0 | Audio 1 | FLAC, 48 kHz | 0 s | 3 s |

The default picture is a test pattern. To reproduce the image above, first
[render the NASA edit](../docs/space.md), then run the following command.
It takes the first three seconds of picture and generates the same two tones.

```sh
python -m examples.multitrack --video build/space/montage.mp4 --output build/space/commentary
```

See [track identity and time](../docs/timeline.md#track-identity-and-time)
for the Python graph and [the Python guide](../docs/python.md) for more
ways to use the generated source.

## Inspect streams and audio

Run the recipes on the [five-second space edit](../docs/space.md) to follow
along with the gallery. This command runs all eight CPU recipes.

```sh
python -m examples.use_cases --input build/space/montage.mp4 --output build/gallery
```

![The audit finds 640×360 H.264 video and mono 48 kHz AAC. The proxy keeps both streams and the WAV contains audio only.](../docs/images/streams.svg)

Read `audit.json` before choosing an output. The `proxy` recipe keeps all
five seconds and reduces each video dimension by a factor of four.
The `speech` recipe takes just the AAC track and resamples it to mono
16 kHz PCM. Here the audio is the demo's plucked melody.

| Review copy at 2.5 s | Extracted audio from 0 to 5 s |
| :---: | :---: |
| ![TESS in the 160×90 proxy](../docs/images/proxy.png) | ![Waveform of evenly spaced notes fading out over the final half second](../docs/images/speech.png) |

## Compare pixels

![TESS before and after the mask callback covers the bottom third in black](../docs/images/mask.webp)

**Mask.** Compare the bottom of the spacecraft in the original frame
(left) and `masked.mkv` (right). The Python callback sets the last 120
rows to black on every frame. The native pipeline handles timing and audio.

![Earth in the source and the FFV1 decode, followed by a black difference image](../docs/images/lossless.webp)

**Lossless.** From left to right, frame 96 shows the decoded source, the
FFV1 round trip and the bitwise XOR of their RGB bytes. Black means every
byte matches. The recipe hashes all 120 decoded frames to catch differences
outside this sample. It checks video pixels only.

For a branched graph, see the [application callback example](../docs/video.md#application-pipelines).
It sends the original timestamps to a monitor and inverted pixels to a writer.

## One edit, three outputs

Here’s what happens when you give [montage.ff](montage.ff) three clips from
[NASA’s Scientific Visualization Studio](../docs/space.md) and run the
`storyboard` and `gif` recipes on the finished edit.

![Eight frames in reading order show three views of the Sun, two of TESS and three of Earth.](../docs/images/storyboard.png)

The storyboard samples eight of the 120 frames in the five-second edit.
The samples skip both half-second transitions. Watch the GIF below or
[seek to the midpoint of each transition](../docs/video.md#seeking-and-timing).

| Pass 1 · Global palette | Pass 2 · Looping preview |
| :---: | :---: |
| ![Enlarged palette of solar pinks, dark space and Earth blues](../docs/images/palette.png) | ![Five-second GIF of solar activity, a TESS flyby and the rotating Earth](../docs/images/preview.gif) |

Both passes [sample the same frames](gif/prepare.ff) at 10 fps and 320 pixels
wide. [Pass one](gif/palette.ff) picks colors across all three shots and
saves a 16×16 PNG, enlarged here. [Pass two](gif/encode.ff) reads that
palette and dithers each frame to produce the 50-frame GIF.

[Recreate this edit and see the source credits](../docs/space.md), or try the
offline version below.

## Cut a highlight montage

Run the [Python demo](montage.py) to generate three animated landscapes,
an original 120 bpm soundtrack and a five-second H.264/AAC edit. The
sources use 24, 30 and 20 fps. No media downloads or GPU are required.

```sh
python -m examples.montage
```

Play `build/montage/montage.mp4`. Use `--output NEW_DIRECTORY` for another
render. The directory also contains all four inputs so you can change the
edit without regenerating them.

The edit lives in [montage.ff](montage.ff). Each slice starts its timeline at
zero. The shared `shot` function converts the video to 24 fps and fits it
inside 640×360 with padding. The source clips can be silent. The separate
music track fades in over 0.2 seconds and out over the last 0.5 seconds.

Run `intercut timeline examples/montage.ff -o timeline.svg` to see the
overlaps before rendering. This [preview with thumbnails](../docs/timeline.md)
uses the same graph with the NASA clips in place of Dawn, Day and Night.

![Three video clips starting at 0, 1.5 and 3 seconds, two transitions and a five-second music track with fades](../docs/images/timeline.svg)

| Shot | Source interval | Position in the edit | Transition into shot |
| --- | --- | --- | --- |
| Dawn | 0.25–2.25 s | 0–2 s | Opening shot |
| Day | 0.50–2.50 s | 1.5–3.5 s | Half-second dissolve |
| Night | 0.75–2.75 s | 3–5 s | Half-second wipe from right to left |

To use your own footage, supply three square-pixel SDR videos of at least
three seconds each and a soundtrack of at least five seconds. The montage
uses only the video from each clip and the audio from the music file.

```sh
intercut run examples/montage.ff --probe-inputs --no-overwrite \
  --set first=arrival.mp4 --set second=action.mp4 --set third=outro.mp4 \
  --set music=score.wav --set out=highlights.mp4
```

To change the timing, set each `xfade` offset to the running length of
the edit minus the new overlap. Three two-second shots with two 0.5-second
overlaps yield five seconds. Adjust the music trim and fade-out position
when the total length changes.

## Build a mosaic

![The Sun and Earth above their flipped copies, with a white-bordered solar inset at upper right](../docs/images/grid.webp)

[pip_grid.ff](pip_grid.ff) fades in the main clip for the opening shot,
then fills a 2×2 grid. The bottom row flips the Sun horizontally and
Earth vertically. The [shared helpers](helpers.ff) scale, border and
place the inset. Both inputs need audio for the mix.

Use the final Earth shot as a second camera. Run this after creating
the [space edit](../docs/space.md). Open either output at one second.

```sh
ffmpeg -ss 3.75 -i build/space/montage.mp4 -t 1.2 -c:v libx264 -c:a aac build/space/camera.mp4
intercut run examples/pip_grid.ff --no-overwrite \
  --set in=build/space/montage.mp4 --set cam=build/space/camera.mp4 \
  --set hd_out=build/space/grid.mp4 --set preview_out=build/space/small.mp4
```

## Animate a moving inset

Try the [async render and interactive browser scrubber](../docs/async.md)
to follow progress, inspect presentation timestamps and drag through this
edit. The [Python example](async_render.py) produces its own test clips.

![TESS moving across Earth with keyframed opacity and position](../docs/images/animated.webp)

[animated.ff](animated.ff) uses three position keys and four opacity keys.
Run `intercut timeline examples/animated.ff --at 1.5` to see the curves
in your terminal. [Inspect the intermediate frames](../docs/timeline.md#scrub-and-compare-intermediate-frames)
or render the full video using the [NASA clips](../docs/space.md).

```sh
intercut run examples/animated.ff --no-overwrite --set base=build/space/globe.mkv \
  --set inset=build/space/pass.mkv --set out=build/space/animated.mp4
```

## Choose an interface

![Four samples from the two-pass GIF show the Sun, a dissolve, TESS and Earth](../docs/images/interfaces.webp)

Each route encoded the whole [space edit](../docs/space.md). The strip
samples a different moment from each output, in order from left to right.
All four runs produced the same 50 decoded RGB frames.

| Python | DSL from Python | CLI | Native C |
| --- | --- | --- | --- |
| Frame 5 · 0.5 s | Frame 17 · 1.7 s | Frame 26 · 2.6 s | Frame 42 · 4.2 s |

The commands below use a three-second offline clip. Run these commands from the repository root after the
installation above. Each encoder writes to its own new directory.

| Interface | Start here | What it demonstrates |
| --- | --- | --- |
| Python | [`gif()` in use_cases.py](use_cases.py) | Build two `Graph` objects, validate inputs and run both passes. |
| DSL | [palette.ff](gif/palette.ff) and [encode.ff](gif/encode.ff) | Import a shared [sampling function](gif/prepare.ff), bind paths and combine the source with an external palette. |
| CLI | [run.sh](gif/run.sh) | Compile each graph to JSON, execute it and retain a machine-readable receipt. |
| C pipeline API | [gif_passes.c](gif/gif_passes.c) | Parse and validate the two JSON jobs, then encode directly through libav. |
| C, C++ and Node | [Contact sheets](../docs/native.md) | Read nonconsecutive frames with installed CMake targets or the WebAssembly package. |
| C frame API | [extract_frame.c](extract_frame.c) | Seek by frame number, retain pixels across reader close and write RGB rows using the actual stride. |

### Python graph

```sh
python -m examples.use_cases --case gif --output build/python-gif
src=build/python-gif/source.mkv
```

Use the generated clip for the following examples or set `src` to your own
short video. The [two-pass walkthrough](#encode-a-gif-in-two-passes)
explains palette generation and dithering.

### DSL from Python

This version keeps the filters in the two `.ff` files. The caller controls
the paths and execution order. Pass two opens the PNG written by pass one.

```python
from pathlib import Path
import intercut as ff

out = Path("build/dsl-gif").resolve()
out.mkdir()
params = {"in": "build/python-gif/source.mkv", "palette": str(out / "palette.png")}
first = ff.from_file("examples/gif/palette.ff", params=params)
first.run(probe_inputs=True, overwrite=False, raise_on_error=True)
params["out"] = str(out / "preview.gif")
second = ff.from_file("examples/gif/encode.ff", params=params)
second.run(probe_inputs=True, overwrite=False, raise_on_error=True)
```

### CLI from a shell

```sh
examples/gif/run.sh "$src" build/cli-gif
intercut check --probe-inputs --json --ir build/cli-gif/encode.json
intercut compile --ir build/cli-gif/encode.json
```

The script runs `intercut parse` twice, then `intercut run` for each
job. Inspect `palette-receipt.json` and `encode-receipt.json` for the
commands, outputs and exit codes. The plans contain absolute file paths.

### Native C

```sh
examples/build_c.sh
examples/gif/run.sh --plan "$src" build/c-gif
build/gif_passes build/c-gif/palette.json build/c-gif/encode.json
build/extract_frame build/c-gif/preview.gif 15 > build/frame-15.ppm
```

![Frame 15 extracted through the C API shows the Sun at the start of the dissolve](../docs/images/frame-15.png)

On the space GIF, frame 15 lands at 1.5 seconds, just as the dissolve
starts. The image above is the C extractor's RGB output saved as a PNG.

The [build script](build_c.sh) compiles both C11 consumers against
`build/libffir.a` and the local FFmpeg development libraries.
`--plan` stops after writing JSON. Once you have the plans, the C runner
needs neither Python nor the FFmpeg executable to encode. Only run plans
from trusted sources. The frame extractor also works directly on a video
without any pipeline JSON.

Run `python -m pytest -q tests/test_interfaces.py` to compare all four
routes on the demo. The test checks the decoded RGB bytes, timestamps,
duration and loop setting. Container bytes can vary across encoders.

For additional bindings see the [C++ consumer](../tests/cpp/main.cpp),
[TypeScript consumer](../wasm/consumer.mts) and
[browser example](../wasm/browser.mjs).

## Encode a GIF in two passes

```sh
python -m examples.use_cases --case gif --output build/gif-demo
python -m examples.use_cases --case gif --input clip.mp4 --output build/clip-gif
```

The [GIF recipe](use_cases.py) runs two independent SDK graphs. Both read
the same source at 10 fps and scale it to 320 pixels wide with Lanczos
resampling. Change the shared `prepare()` function to tune both passes.

1. `palettegen` analyzes all sampled frames and writes a 16×16 PNG with
   256 palette entries.
2. `paletteuse` combines the resampled video and that PNG with Sierra
   dithering. The output loops indefinitely and contains no audio.

Ten fps gives each frame an exact ten-centisecond GIF delay. The generated
three-second clip produces 30 frames. For a single graph that keeps the
palette in memory, see [palette_gif.ff](palette_gif.ff). The SDK's
`two_pass=True` option controls bitrate allocation for video encoders and
is unrelated to GIF palette generation.

### Keep the palette in memory

![Samples at one, two and a half and four seconds from the single-graph GIF](../docs/images/single-graph.webp)

The single graph splits the prepared stream for `palettegen` and
`paletteuse`. With the default 12 fps it produces 60 frames from the
five-second edit, with no separate PNG to manage.

```sh
intercut run examples/palette_gif.ff --no-overwrite --set width=320 \
  --set in=build/space/montage.mp4 --set out=build/space/single.gif
```

## Use your own footage

Choose a new output directory for each run. Repeat `--case` to combine
recipes. The runner refuses an existing directory to protect prior work.

```sh
python -m examples.use_cases --input interview.mp4 --output build/interview \
  --case audit --case speech --case storyboard
```

Start with a short, constant-resolution SDR clip with one video stream and
at most one audio stream. Silent clips skip speech extraction. The two FFV1
outputs can be large. The lossless check covers decoded RGB bytes only.
Use the [HDR guide](../docs/video.md) for high-precision material.

## Compare CPU and GPU detection

![CPU measurements show the gradual transitions peaking at 12.0 and a hard cut peaking at 87.4, above the threshold of 55](../docs/images/cuts.svg)

**What triggers a cut?** Each point is the mean absolute RGB change
between consecutive frames, sampled every eighth row and column.
On CPU, the [space montage](../docs/space.md) stays below the dashed
threshold of 55. Joining the first and last 36 frames directly produces
one candidate at frame 36 (1.5 seconds). The plots use different durations.

```sh
ffmpeg -i build/space/montage.mp4 -vf "select='lt(n,36)+gte(n,84)',setpts=N/(24*TB)" \
  -an -c:v ffv1 build/space/cut.mkv
python -m examples.use_cases --case cuts --input build/space/cut.mkv --output build/hard-cut
```

![CPU decoding feeds NumPy through DLPack. NVDEC feeds CuPy through DLPack and returns a scalar score to the CPU.](../docs/images/devices.svg)

**Where does the work happen?** The diagram shows the two implementations.
The CUDA path keeps sampled pixels on the GPU and copies only the score
back to the CPU. The plots above use NumPy for both edits.

Use an NVIDIA GPU with H.264 decoding, CUDA-enabled FFmpeg and matching
CuPy as described in the [CUDA guide](../docs/video.md#cuda-dlpack).

```sh
python -m examples.use_cases --case cuts --case cuda --output build/compare
```

Compare the candidate frame numbers in the two JSON files. Color conversion
can change scores slightly. Both recipes flag a mean change of at least 55
on an 8-bit scale. Flashes can trigger candidates and gradual fades may be
missed. Adjust the threshold and sampling interval in `detect_cuts()` for
your material.

Run `python -m pytest -q tests/test_use_cases.py` to check the CPU examples
against generated clips with and without audio.
