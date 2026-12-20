# Intercut for Python

Intercut lets you build and run FFmpeg filter graphs from Python. You can
write a graph as a short `.ff` program or put it together with Python
objects. Either way, you get a `Pipeline` that you can check against your
installed FFmpeg before you run it.

FFmpeg can route several streams through a graph of filters in a single
pass. As the graph grows, it's easy to lose track of the connections in a
`-filter_complex` string. Intercut lets you name the streams as you go
and pass them between functions.

For work that needs the pixels, you can read frames asynchronously and
use them with NumPy, CuPy or PyTorch.

Here’s the [same edit](https://github.com/kmatzen/intercut#intercut) as
an FFmpeg command and a `.ff` program. Both trim and resize the video
once, then put a grayscale copy beside the original.

![FFmpeg splits the scaled stream into two branches. Intercut reuses the variable color. The result shows the Sun in color on the left and grayscale on the right.](https://raw.githubusercontent.com/kmatzen/intercut/main/docs/images/filter-comparison.png)

In Python, as in `.ff`, you can pass `color` to both `hue` and `hstack`.
Intercut adds the `split` filter when it builds the FFmpeg command.
The [solar footage](https://github.com/kmatzen/intercut/blob/main/docs/space.md#sources)
is by Tom Bridgman at NASA’s Scientific Visualization Studio.

## Install

Use Python 3.10 or newer and FFmpeg 7 or newer. The universal PyPI wheel
builds its native helpers on first use. Install `ffmpeg` and `ffprobe` on
your path, matching FFmpeg development libraries, a C11 compiler and
pkg-config. For installations without a compiler, check the
[platform wheel guide](https://github.com/kmatzen/intercut/blob/main/docs/releases.md#prebuilt-native-helpers)
for supported runtimes.

- On macOS, install the Xcode command line tools and run `brew install ffmpeg pkgconf`.
- On Debian 13, run `sudo apt install python3-venv build-essential pkg-config ffmpeg libavdevice-dev`.

Install Intercut in a virtual environment.

```sh
python -m pip install intercut
```

## Try the same edit in Python

Use a video at least three seconds long named `sun.mp4` and an FFmpeg
build with `libx264`. The following script prints the command and writes
a silent video to `pair.mp4`.

```python
import intercut as ff

g = ff.Graph()
sun = g.input("sun.mp4")

cut = sun.video.trim(start=1, end=3, reset_pts=True)
color = cut.scale(480, -2)
mono = color.filter("hue", s=0)
pair = g.hstack([color, mono])

g.output(
    "pair.mp4", video=pair,
    video_codec="libx264", crf=18, pix_fmt="yuv420p",
    video_options={
        "enc_time_base": "filter",
        "fps_mode": "passthrough",
    },
)
job = g.to_pipeline()
print(job.to_shell())
job.run(overwrite=False, raise_on_error=True)
```

`reset_pts=True` inserts `setpts=PTS-STARTPTS` so the first retained frame
starts at zero. The output uses the filter’s time base and passes each
frame through with its adjusted timestamp.

## Picture in picture

Suppose `clip.mp4` is a 24 fps screen recording and `camera.mp4` is a
30 fps webcam recording. We want the camera view in the lower right,
eight pixels from the edges. In this [`.ff` program](https://github.com/kmatzen/intercut/blob/main/docs/dsl.md),
`sync: "primary"` keeps one output frame for each frame of the screen
recording.

```python
import intercut as ff

job = ff.from_dsl("""
screen = open("clip.mp4")
camera = open("camera.mp4")
inset = camera.v |> scale(96, -2)
picture = overlay(screen.v, inset, x: "W-w-8", y: "H-h-8", sync: "primary")
picture -> "mix.mkv" { codec("ffv1", media: "video") }
""")
print(job.to_shell())
```

If you keep the program in a file, you can load it with
`ff.from_file("inset.ff")`. Here's the same example written in Python.
This form is useful when your application decides which clips to include
or where to put them.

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

Both examples print the same FFmpeg command. To render the video, run
the following lines after either example. The check looks at the actual
input streams. The render writes a silent FFV1 video to `mix.mkv` and
fails if that file already exists.

```python
job.check(probe_inputs=True)
receipt = job.run(overwrite=False, raise_on_error=True)
print(receipt.files)
```

You can save the plan with `job.to_json()` and load it later with
`ff.from_json()`. Only load plans you trust. In an asyncio application,
`await job.run_async(overwrite=False)` runs the same job while the event
loop handles other work. See [progress and cancellation](https://github.com/kmatzen/intercut/blob/main/docs/async.md#run-one-pipeline).

## Writing edits with a coding agent

If you ask an agent to write a `.ff` program, give it a short example.
We [tested this](https://github.com/kmatzen/intercut/blob/main/benchmarks/agents/first-attempts.md)
with GPT-6.3 Astra and GPT-6 Luna on six editing tasks. With a short
syntax reference for each tool, 59 of 60 first attempts passed with `.ff`
and 45 of 60 passed with raw FFmpeg. Without a reference, the models
passed none of the 60 attempts with `.ff` and 42 with FFmpeg.

Those counts include five runs per task and model on a development build.
The grader checked the decoded frames, timestamps and audio on two sets
of clips.

## Asynchronous decoding

`AsyncVideoReader` decodes frames on a separate thread. While your code
works on one frame, the reader can prepare the next. This example limits
prefetching to two frames and prints the presentation time and size of
each RGB buffer.

```python
import asyncio
import intercut as ff

async def inspect(path):
    async with ff.AsyncVideoReader(path, prefetch=2) as video:
        async for frame in video:
            rgb = frame.to_bytes("rgb24")
            print(frame.index, frame.timestamp, len(rgb))

asyncio.run(inspect("clip.mp4"))
```

`frame.timestamp` gives seconds as a `Fraction`, or `None` when unknown.

## NumPy and CUDA

For random access, `ff.VideoReader` lets you select frames by their index
in presentation order. To get a NumPy view of a CPU frame, install
`intercut[frames]` and call `frame.numpy()`. The array is read-only by default.

The [storyboard](https://github.com/kmatzen/intercut/blob/main/examples/use_cases.py)
below uses `VideoReader` and NumPy to sample eight frames from a
[NASA montage](https://github.com/kmatzen/intercut/blob/main/docs/space.md).

![Eight frames from a NASA montage showing the Sun, TESS and Earth in presentation order](https://raw.githubusercontent.com/kmatzen/intercut/main/docs/images/storyboard.png)

If you're running a model on an NVIDIA GPU, you can decode with
`device="cuda"` and pass frames to `cupy.from_dlpack(frame)` or
`torch.from_dlpack(frame)`. Intercut copies the pixels on the GPU.
[CUDA export](https://github.com/kmatzen/intercut/blob/main/docs/video.md#cuda-dlpack)
requires an NVDEC-enabled FFmpeg build and CuPy, even when you're
using PyTorch.

[Python pipelines and multiple outputs](https://github.com/kmatzen/intercut/blob/main/docs/python.md) ·
[Asynchronous decoding](https://github.com/kmatzen/intercut/blob/main/docs/async-video.md) ·
[FastAPI example](https://github.com/kmatzen/intercut/tree/main/examples/render_api) ·
[License and FFmpeg dependencies](https://github.com/kmatzen/intercut/blob/main/docs/licensing.md)
