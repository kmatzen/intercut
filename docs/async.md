# Asynchronous rendering and previews

Use a [source checkout](../README.md#install--quick-start) with Python
3.10+ or [build the JavaScript package](../wasm/README.md#asynchronous-frame-inspection).
The v0.3.0 release predates these APIs. The Python snippets here use the standard
library and the base SDK. You can keep using synchronous graphs and `.ff`
programs.

| Goal | Entry point | What runs concurrently |
| --- | --- | --- |
| Render while a service or UI stays responsive | [`await job.run_async()`](#run-one-pipeline) | The subprocess runs while the event loop handles other work. |
| Stream progress and cancel over HTTP | [FastAPI demo](../examples/render_api/README.md) | Two renders share an asyncio loop with HTTP clients. Requires FastAPI and Uvicorn. |
| Make several independent versions | [`await ff.run_batch(...)`](async-batch.md) | Up to the chosen number of jobs run at once. Each job runs its passes in order. |
| Overlap decoding with an awaited transform | [`async with ff.AsyncVideoReader(...)`](async-video.md) | A decoder thread can read ahead up to the prefetch limit. |
| Scrub in a browser or Node | [`await reader.readAt(index)`](../wasm/README.md#asynchronous-frame-inspection) | One worker owns a decoder. Only the latest pending preview matters. |
| Follow a job from a shell or agent | [`intercut run --jsonl`](async-cli.md) | A supervisor can read live updates and the final result from stdout. |
| Stop a native pipeline on a deadline | [`ffir_run_libav_interruptible`](interrupt.md) | A C application supplies a callback that FFmpeg polls during supported input operations. |

## Try the animated inset

From the checkout, run the [async render example](../examples/async_render.py).
FFmpeg with FFV1 and libx264 generates the input patterns and renders
[animated.ff](../examples/animated.ff). The script prints progress and
the path to the output, then uses the async reader to find the first frame
at or after one second. The default inputs run at 24 fps, so expect frame 24.

```sh
python -m examples.async_render
```

Open `build/async-render/animated.mp4` in the
[interactive scrubber](../wasm/README.md#try-the-interactive-scrubber).
For the default example, set the last frame to 71. Move to frame 36 to
see the inset at its rightmost position. The frame number is specific
to this input rate. The keyframe time stays at 1.5 seconds.

![TESS sliding across Earth while fading in and out](images/animated.webp)

To use the [public-domain NASA sources](space.md) shown above, prepare
the two clips and run the command below. Choose a new directory for each run.

```sh
python -m examples.async_render --clips build/space/globe.mkv build/space/pass.mkv \
  --output build/async-space --timeout 60
```

## Run one pipeline

This example uses the default render's video. Run the Python block from
the checkout and use a fresh destination.

```python
import asyncio
from pathlib import Path
import intercut as ff


async def report(event):
    if event.seconds is not None:
        print(event.frame, event.seconds, event.speed)


async def main():
    folder = Path("build/async-render")
    job = ff.transcode(
        folder / "animated.mp4", folder / "small.mp4", scale=(320, -2), audio_codec=None
    )
    receipt = await asyncio.wait_for(
        job.run_async(
            probe_inputs=True, overwrite=False, on_progress=report, raise_on_error=True
        ),
        timeout=30,
    )
    print(receipt.exit_codes, receipt.files)


asyncio.run(main())
```

Inside an existing event loop, call `await main()` directly. Pipeline
construction is synchronous. Loading a `.ff` program can probe files, so
use `await asyncio.to_thread(ff.from_file, path)` in a busy service.

- `run_async` checks the plan off the event loop. Add `probe_inputs=True`
  to check local inputs. Validation raises `ff.ValidationError`.
- For the CLI backend, a progress callback may return an awaitable.
  Intercut waits for each callback before delivering the next event. Keep
  synchronous callbacks short. An early progress event can have missing
  timestamps or bitrate. `event.done` applies to one pass.
- The isolated native worker supports `backend="libav"` and returns a
  final receipt. Omit `on_progress` for this backend.
- On an encoder failure, check `receipt.ok`, `receipt.report` and
  `receipt.partial`. With `raise_on_error=True`, catch `ff.RunError` and
  inspect `exc.receipt`. Callback exceptions propagate after cleanup.
- Like `run`, `run_async` defaults to `overwrite=True`. Use fresh paths
  and `overwrite=False` for a single pass. An existing local file raises
  `FileExistsError` before rendering. Review imported flags, filename
  patterns and network destinations separately. The CLI two-pass runner
  needs a fresh destination and `overwrite=True` because both passes
  write to the same path.

## Stop a job

Cancel the task that owns the render and await it to finish cleanup.
`asyncio.wait_for` does this on timeout. The standalone example's
`--timeout` applies to the render, including validation. It exits with
status 124 on timeout. Input generation and the subsequent frame scan
are separate operations.

```mermaid
sequenceDiagram
    participant A as Application
    participant P as Pipeline
    participant W as Media subprocess
    A->>P: Await run_async
    P->>W: Start pass
    W-->>P: Progress
    P-->>A: Await callback
    A->>P: Cancel task
    P->>W: Terminate, then kill if still running
    W-->>P: Exit and close pipes
    P-->>A: Remove private scratch and raise CancelledError
```

Cancellation stops the active FFmpeg, ffprobe or libav subprocess and
prevents later passes from starting. On POSIX, workers run in a separate
session so cancellation reaches wrappers and their children in the same
process group. Synchronous helper builds and preflight
code already running in a thread may finish in the background. A timeout
can take longer than its requested duration while the process exits.

With no explicit work directory, the CLI runner isolates pass logs and
removes its scratch directory on exit unless `keep_workdir=True`. With
`workdir=...`, relative outputs go there and the directory remains.
Inspect partial outputs before retrying. Other jobs in a batch may already
have finished. File writes are never rolled back automatically.
