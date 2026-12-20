# Intercut for Python

**Build an FFmpeg pipeline in Python and check it before rendering.**
Intercut reads codec and filter options from your installed FFmpeg build.
You can catch an unavailable encoder or a missing audio track, inspect the
generated command and save the same plan as JSON for another run.

Use a pipeline to render files, or read individual frames with their
presentation timestamps when you need the pixels.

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

## Make a thumbnail

Start with a local video named `clip.mp4` longer than one second and a fresh
output path. This example takes a frame at one second and scales it to 320
pixels wide while preserving the aspect ratio.

```python
import intercut as ff

job = ff.thumbnail("clip.mp4", "poster.png", at=1, width=320)
job.check(probe_inputs=True)
print(job.to_shell())

receipt = job.run(overwrite=False, raise_on_error=True)
print(receipt.files)
```

Only `run()` writes the image. The check inspects your input and validates
the plan against local FFmpeg capabilities. To handle failures in code, use
`job.check(probe_inputs=True, raise_on_error=False)` and inspect the returned
report's `diagnostics`.

## Reuse a plan with asyncio

For a service that needs to stay responsive during an encode, await
`run_async()`. Here the producer saves a smaller, silent H.264 preview job
and the worker loads it. This example requires the libx264 encoder.

```python
import asyncio
from pathlib import Path
import intercut as ff

job = ff.transcode("clip.mp4", "preview.mp4", scale=(640, -2), audio_codec=None)
plan = Path("preview.json")
plan.write_text(job.to_json(), encoding="utf-8")

async def render(path):
    pipeline = ff.from_json(path)
    return await pipeline.run_async(
        probe_inputs=True, overwrite=False, raise_on_error=True
    )

receipt = asyncio.run(render(plan))
print(receipt.files)
```

Load only trusted plans. Relative paths here assume the worker runs in the
same directory. See [progress and cancellation](https://github.com/kmatzen/intercut/blob/main/docs/async.md#run-one-pipeline)
and the [FastAPI example](https://github.com/kmatzen/intercut/tree/main/examples/render_api).

## Read a frame and its timestamp

```python
import intercut as ff

with ff.VideoReader("clip.mp4") as video:
    frame = video[0]
    print(frame.width, frame.height, frame.timestamp)
    rgb = frame.to_bytes("rgb24")
```

Indices start at zero in presentation order. `frame.timestamp` gives the
presentation time in seconds as a `Fraction`, or `None` when unknown.
This works with variable frame rates without guessing a time from the
frame number. For NumPy arrays, install `python -m pip install 'intercut[frames]'`
and use `frame.numpy()`.

[Python pipelines and multiple outputs](https://github.com/kmatzen/intercut/blob/main/docs/python.md) ·
[Reading and writing frames](https://github.com/kmatzen/intercut/blob/main/docs/video.md) ·
[License and FFmpeg dependencies](https://github.com/kmatzen/intercut/blob/main/docs/licensing.md)
