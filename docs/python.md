# Build and run a pipeline in Python

Follow the [checkout instructions](../README.md#install--quick-start).
Use the quick start's `build/multitrack/tracks.mkv`. If you skipped that
step, run `python -m examples.multitrack` once from the repository root.
The file has video, a pulsing tone and a delayed second audio track.
These examples use the base install plus FFmpeg with FFV1, PCM, FLAC,
libx264, AAC and PNG. Run the Python blocks in order in the same session.

## Start with one output

Make a still half a second into the video. Each helper returns a
`Pipeline` that you can inspect before it writes any media.

```python
from pathlib import Path
from tempfile import mkdtemp

import intercut as ff

src = Path("build/multitrack/tracks.mkv")
out = Path(mkdtemp(prefix="python-", dir="build"))
print(out)
for stream in ff.probe_media(src)["streams"]:
    print(stream["index"], stream["codec_type"], stream["start_time"])

poster = ff.thumbnail(src, out / "poster.png", at=0.5, width=160)
poster.check(probe_inputs=True)
print(poster.to_shell())
receipt = poster.run(overwrite=False, raise_on_error=True)
print(receipt.files)
```

Use the printed directory to find the outputs. `ff.probe_media` returns
ffprobe data, including each stream's absolute index. For a typed view
of the input, use `ff.probe_info(src)`.

| Goal | Pipeline to try | What to watch |
| --- | --- | --- |
| Cut precisely | `ff.clip(src, out / "cut.mkv", start=0.5, duration=1)` | The default re-encodes. With `exact=False`, the default switches to stream copy and cuts depend on keyframes. |
| Change containers | `ff.remux(src, out / "copy.mkv")` | Stream copy avoids re-encoding. Check stream selection before relying on it for a multi-audio file. |
| Sample frames | `ff.extract_frames(src, out / "frame-%03d.png", fps=2, max_frames=4)` | The sequence pattern gives each image a separate path. |
| Make a silent proxy | `ff.transcode(src, out / "proxy.mp4", scale=(160, -2), audio_codec=None)` | A height of `-2` preserves the aspect ratio and rounds to an even height. |

## Send one edit to two outputs

Use a `Graph` to choose exactly which tracks to keep. Both files below
use the first audio track. A single encode command reuses the same
filtered video and audio, adding `split` and `asplit` where needed.

```mermaid
flowchart LR
    V["Video 0"] --> F["Flip horizontally"] --> M["mirror.mp4"]
    F --> S["Scale to 160 px"] --> P["small.mp4"]
    A["Audio 0"] --> L["Half volume"] --> M
    L --> P
```

```python
graph = ff.Graph()
source = graph.input(src)
picture = source.video.filter("hflip")
sound = source.audio.volume(0.5)
graph.output(out / "mirror.mp4", video=picture, audio=sound)
graph.output(out / "small.mp4", video=picture.scale(160, -2), audio=sound)
job = graph.to_pipeline()

report = job.check(probe_inputs=True, raise_on_error=False)
if not report.ok:
    raise ValueError(str(report))
print(job.to_ascii())
print(job.to_argv(include_ffmpeg=True))
plan = out / "edit.json"
plan.write_text(job.to_json(), encoding="utf-8")
```

To keep the second audio track too, use `source.stream("audio", 1)`
in the ordered `streams` list shown in the
[multitrack recipe](../examples/README.md#reorder-audio-tracks).
The ordinal counts only audio streams. A selector of 1 here refers to
absolute stream 2 in this file.

## Replay the plan and handle failures

Only load trusted plans. Review paths and arguments, including any raw
options. Run from the original directory when the plan uses relative
paths. Passing a custom `workdir` to `run` changes where relative outputs
are written. Inputs still resolve from the calling directory.

```python
def show_progress(event):
    if event.seconds is not None:
        print(f"{event.seconds:.2f} s", event.frame, event.speed)


restored = ff.from_json(plan)
try:
    receipt = restored.run(
        probe_inputs=True, overwrite=False, on_progress=show_progress, raise_on_error=True
    )
except ff.ValidationError as exc:
    print(exc.report.errors, exc.report.gaps)
    raise
except ff.RunError as exc:
    print(exc.receipt.exit_codes, exc.receipt.report, exc.receipt.partial)
    raise
print(receipt.files, receipt.seconds)
for path in receipt.files:
    print(path, [s["codec_name"] for s in ff.probe_media(path)["streams"]])
```

Expect H.264 and AAC in both files. The default CLI backend can report
progress before the final receipt. Time, bitrate and speed can be `None`
before FFmpeg writes its first packet. By default a validation failure
raises `ValidationError` and an encoder failure returns a receipt with
`ok=False`. The example opts into exceptions for both. Inspect partial
paths before retrying. An existing file may already belong to the user.

`run()` enables overwrite by default. For a single pass, use a fresh
destination and `overwrite=False` to keep the runner from adding `-y`.
Review explicit overwrite flags already in the plan.

## Target a bitrate with two passes

The CLI runner performs both passes in order and keeps their log files in
a temporary directory. Both passes write the same destination, so reserve
a new directory for this job and allow the second pass to replace the first.

```python
delivery = out / "delivery"
delivery.mkdir()
encode = ff.transcode(
    src, delivery / "review.mp4", video_bitrate="400k", crf=None, two_pass=True
)
encode.check(probe_inputs=True)
print(len(encode.plan()))
receipt = encode.run(overwrite=True, raise_on_error=True)
print(receipt.exit_codes)
```

Expect two invocations and `[0, 0]`. For a GIF, the
[two passes](../examples/README.md#encode-a-gif-in-two-passes) compute a
palette and then use it to encode the frames.

## Other entry points

- Import a command with `ff.from_cli(["ffmpeg", "-i", str(src), "-map", "0", "-c", "copy", str(out / "all.mkv")])`.
  Inspect `check(raise_on_error=False).gaps` before saving JSON. The original
  parser diagnostics stay on the Python object. See the [CLI guide](cli.md).
- Load [a parameterized edit](dsl.md) with
  `ff.from_file("examples/animated.ff", params={"base": str(src), "inset": str(src)})`.
  Use `ff.from_dsl(text)` for inline source. Inspect [keyframes and local
  clocks](timeline.md) with `job.to_timeline(probe_inputs=True)`.
- For pixel access, [video sessions](video.md) cover frame lifetimes,
  seeking, [async iteration](async-video.md), color and optional NumPy or CUDA transfers.
- Use `run(backend="libav")` for supported graphs in the isolated C worker.
  See the [IR guide](../ir/README.md) for backend limits.
