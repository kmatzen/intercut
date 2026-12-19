# Media recipes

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
| Inspect incoming media | `audit` | `audit.json` combines stream and container metadata with the first frame's bit depth, color interpretation and dynamic HDR flags. |
| Make a review copy | `proxy` | `proxy.mp4` is a 160-pixel-wide H.264 preview with optional AAC. The validated pipeline in `proxy.json` records the input and output paths. |
| Make a looping preview | `gif` | `palette.png` stores the global palette. A second graph uses it to encode `preview.gif` at 10 fps. |
| Prepare speech for transcription | `speech` | `speech.wav` contains mono 16 kHz signed 16-bit PCM. The example imports an FFmpeg command with `from_cli()` and validates it against the input. |
| Browse a long clip | `storyboard` | `storyboard.png` tiles eight frames selected by decoded frame number. `index/` holds a reusable presentation timestamp index. |
| Find potential edits | `cuts` | `cuts-cpu.json` lists zero-based frame numbers, presentation times in seconds and mean absolute RGB changes on a sparse grid. NumPy imports each frame with DLPack. |
| Cover a fixed lower third | `mask` | `masked.mkv` shows a Python pixel edit in a native pipeline. The worker retains video timing and encodes available audio to PCM. This fixed mask does no object tracking. |
| Check an RGB intermediate | `lossless` | `rgb.mkv` stores the decoded RGB24 frames in FFV1. A second decode must match the original RGB SHA-256. The video-only writer uses a constant rate, falling back to 24 fps if unavailable. |
| Run cut detection on NVIDIA hardware | `cuda` | `cuts-cuda.json` uses the same scoring function with NVDEC and CuPy. Only the per-frame score returns to the host. |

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

## Choose an interface

The same three-second clip and two-pass GIF make it easy to compare the
SDK interfaces. Run these commands from the repository root after the
installation above. Each encoder writes to its own new directory.

| Interface | Start here | What it demonstrates |
| --- | --- | --- |
| Python | [`gif()` in use_cases.py](use_cases.py) | Build two `Graph` objects, validate inputs and run both passes. |
| DSL | [palette.ff](gif/palette.ff) and [encode.ff](gif/encode.ff) | Import a shared [sampling function](gif/prepare.ff), bind paths and combine the source with an external palette. |
| CLI | [run.sh](gif/run.sh) | Compile each graph to JSON, execute it and retain a machine-readable receipt. |
| C pipeline API | [gif_passes.c](gif/gif_passes.c) | Parse and validate the two JSON jobs, then encode directly through libav. |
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
