# Intercut for Python

**Build sophisticated FFmpeg graphs without assembling a long filter string.**
FFmpeg can resize a camera feed, overlay it on a screen recording and
preserve the screen's timing in a single render. Tracking which input,
filter label and timestamp flag belong together gets harder as the graph
grows.

With Intercut, write the edit in the **`.ff` language** or build it with
**Python objects**. Both produce a typed plan. Inspect the generated
command, check the options against your installed FFmpeg and run it from
Python. For frame processing, decode asynchronously and work with NumPy
arrays or CUDA tensors.

![Eight frames from a NASA montage showing the Sun, TESS and Earth in presentation order](https://raw.githubusercontent.com/kmatzen/intercut/main/docs/images/storyboard.png)

The [Python storyboard example](https://github.com/kmatzen/intercut/blob/main/examples/use_cases.py)
samples eight frames from a [public-domain NASA montage](https://github.com/kmatzen/intercut/blob/main/docs/space.md).

## Install

Use Python 3.10 or newer and FFmpeg 7 or newer. Intercut needs `ffmpeg`
and `ffprobe` on your path, matching FFmpeg development libraries, a C11
compiler and pkg-config. It builds a small local probe on first use.

- On macOS, install the Xcode command line tools and run `brew install ffmpeg pkgconf`.
- On Debian 13, run `sudo apt install python3-venv build-essential pkg-config ffmpeg libavdevice-dev`.

In a virtual environment, run

```sh
python -m pip install intercut
```

For a single thumbnail, use `import intercut as ff` and call
`ff.thumbnail("clip.mp4", "poster.png", at=1, width=320)`. It returns a
plan with the same checks and execution methods as a larger graph.

## One edit, two ways to build it

Overlay a 30 fps camera feed on a 24 fps screen recording. Name each step
in Intercut's [`.ff` language](https://github.com/kmatzen/intercut/blob/main/docs/dsl.md).
The `primary` setting keeps one output frame per screen timestamp.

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

You can also save the text as `inset.ff` and load it with
`ff.from_file("inset.ff")`. If your application chooses the clips or builds
the layout dynamically, construct the same graph directly in Python.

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

With both files present, run either plan to make a silent, lossless video.
Only `run()` writes media. Use a fresh output path for each render.

```python
job.check(probe_inputs=True)
receipt = job.run(overwrite=False, raise_on_error=True)
print(receipt.files)
```

Save the plan with `job.to_json()`. Load trusted plans with `ff.from_json()`.
In an asyncio service, use `await job.run_async(overwrite=False)` to keep the
event loop responsive. See [progress and cancellation](https://github.com/kmatzen/intercut/blob/main/docs/async.md#run-one-pipeline).

## Writing edits with a coding agent

In a [six-task study of the development build](https://github.com/kmatzen/intercut/blob/main/benchmarks/agents/first-attempts.md),
GPT-6.3 Astra and GPT-6 Luna passed **59/60 first attempts with `.ff`
and 45/60 with raw FFmpeg** when given a short syntax reference for each.
The grader checked decoded media and timing on two sets of clips.
Without a reference, the scores were 0/60 and 42/60 respectively.
These are repeated trials on the same six tasks. Include a
[syntax example](https://github.com/kmatzen/intercut/blob/main/docs/dsl.md)
when asking a model to write an edit.

## Decode frames while you process them

`AsyncVideoReader` uses a decoder thread and a bounded queue. While your
coroutine works on one frame, the reader can prepare the next. This
example prints presentation times and copies pixels into packed RGB bytes.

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
Use `ff.VideoReader` for random access by presentation index.

- **NumPy** users can install `python -m pip install 'intercut[frames]'`
  and call `frame.numpy()` for a read-only CPU array.
- **CUDA** users can decode with `device="cuda"` and pass a frame to
  `cupy.from_dlpack(frame)` or `torch.from_dlpack(frame)`. The copy stays
  on the GPU. [CUDA export](https://github.com/kmatzen/intercut/blob/main/docs/video.md#cuda-dlpack)
  needs compatible hardware, an NVDEC-enabled FFmpeg build and CuPy,
  including when PyTorch consumes the result.

[Python pipelines and multiple outputs](https://github.com/kmatzen/intercut/blob/main/docs/python.md) ·
[Asynchronous decoding](https://github.com/kmatzen/intercut/blob/main/docs/async-video.md) ·
[FastAPI example](https://github.com/kmatzen/intercut/tree/main/examples/render_api) ·
[License and FFmpeg dependencies](https://github.com/kmatzen/intercut/blob/main/docs/licensing.md)
