# Render independent jobs with a concurrency limit

Use `await intercut.run_batch(jobs, max_concurrency=2)` to admit two jobs
at a time. Each job keeps a slot from validation through its final pass.
The next job starts as soon as a slot opens. The returned receipts follow
input order, even when jobs finish in a different order.

## Render three versions of a clip

Start in a fresh directory with the current checkout installed and FFmpeg
with FFV1 and libx264 on your path. Generate a two-second video locally.

```sh
ffmpeg -v error -n -f lavfi -i testsrc2=size=320x180:rate=24:duration=2 -c:v ffv1 source.mkv
```

Each arrow between passes represents a dependency. The two lanes below
show one possible schedule when job 1 finishes first.

```mermaid
flowchart LR
    subgraph A["Slot A"]
        a["Job 0 · pass 1"] --> b["Job 0 · pass 2"]
    end
    subgraph B["Slot B"]
        c["Job 1 · pass 1"] --> d["Job 1 · pass 2"]
        d --> e["Job 2 · pass 1"] --> f["Job 2 · pass 2"]
    end
```

```python
import asyncio
from pathlib import Path
from tempfile import mkdtemp

import intercut as ff

out = Path(mkdtemp(prefix="reviews-", dir="."))
rates = ["500k", "300k", "200k"]
jobs = [
    ff.transcode(
        "source.mkv", out / f"{rate}.mp4",
        video_bitrate=rate, crf=None, two_pass=True, audio_codec=None,
    )
    for rate in rates
]


def progress(index, event):
    if event.done:
        print(rates[index], "finished a pass")


receipts = asyncio.run(ff.run_batch(
    jobs, max_concurrency=2, on_progress=progress, probe_inputs=True, overwrite=True
))
for rate, receipt in zip(rates, receipts, strict=True):
    print(rate, receipt.exit_codes, receipt.files)
```

Expect three H.264 files and `[0, 0]` for each pair of passes. Each CLI job
gets its own temporary directory for the default FFmpeg pass logs. Both
passes write the same output, so the example reserves a new directory and
sets `overwrite=True`. Batches default to `overwrite=False`. Check for
explicit overwrite flags in imported plans.

## Choose a budget

- Set `max_concurrency` to a positive integer. Start with one or two jobs
  and measure throughput. Each encoder can use multiple CPU threads, GPU
  sessions or substantial device memory.
- Use a list or a generator of independent pipelines. The batch only pulls
  new jobs when slots are available. Keep the generator fast because it
  runs on the event loop. Receipts remain in memory until the batch returns.
- Assign distinct destinations, frame patterns and any custom log paths.
  If one job consumes another's output, await the producer first.
- The CLI backend accepts a synchronous or asynchronous
  `on_progress(index, event)` callback. Indices start at zero. Events
  from different jobs may interleave. The native worker returns a final
  receipt without progress callbacks.

## Handle interruption

A validation, progress callback or render failure stops admission of new
jobs and cancels active siblings. Once they finish cleanup, `ff.BatchError`
identifies the failing job through `exc.index`. Inspect `exc.__cause__` for
the original exception. For a failed encoder, `exc.__cause__.receipt`
on the underlying `ff.RunError` includes its exit codes and partial paths.

To cancel the batch, cancel the task awaiting it and await its cleanup.
`asyncio.CancelledError` propagates to the caller. Neither failure nor
cancellation rolls back media already written. Check each destination
before retrying.
