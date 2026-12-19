# Stream progress from the CLI

Use `intercut run --jsonl` to follow an encode from a process supervisor
or a terminal. Intercut writes one JSON object per line to stdout and
flushes each line as it arrives. Read stderr separately for diagnostics.
For a single JSON document, keep using `run --json`.
The two flags are mutually exclusive.

## Try it locally

Start in a fresh directory with the [checkout installed](../README.md#install--quick-start)
and FFmpeg with FFV1 and libx264. Generate two seconds of test video and
transcode it to H.264.

```sh
ffmpeg -v error -n -f lavfi -i testsrc2=size=320x180:rate=24:duration=2 -c:v ffv1 input.mkv
intercut run --jsonl --probe-inputs --no-overwrite -- \
  ffmpeg -i input.mkv -map 0:v:0 -c:v libx264 preview.mp4
```

One run produced this progress line at frame 48. Times and rates vary.

```json
{"event":"progress","frame":48,"seconds":1.916667,"fps":0.0,"speed":11.8,"bitrate_kbps":241.7,"total_size":57919,"done":true}
```

Expect a final receipt with `"ok": true` and `"exit_codes": [0]`. You
can also supply a `.ff` file or a saved plan with `--ir`. Use `--quiet`
to suppress progress.
The `libav` backend emits only the final outcome.

## Read the stream

```mermaid
flowchart LR
    A["Load and validate"] --> B["Run worker"]
    B --> C["progress"]
    C --> B
    B --> D["receipt"]
    A --> E["error"]
    B --> E
    B --> F["cancelled"]
```

Branch on the `event` field. Each accepted job emits zero or more
`progress` records followed by one terminal record.

| Terminal event | Exit status | Meaning |
| --- | ---: | --- |
| `receipt` | 0 | The worker succeeded. Inspect `files` and `exit_codes`. |
| `receipt` | 1 | A worker failed. Inspect `error`, `exit_codes` and `partial`. |
| `error` | 2 | The job could not produce a receipt. Check `error` and `stage` (`validation` or `run`). |
| `cancelled` | 130 | Ctrl-C interrupted the job. |

During progress, `seconds` is the media clock. The other measurements
are `frame`, `fps`, `speed` (a multiple of real time), `bitrate_kbps`
and `total_size` in bytes. Values can be `null` before the first packet.
`done` marks the end of one FFmpeg pass. A two-pass job can report
`done: true` twice. Wait for the terminal event and process exit before
using an output.

Receipts use the same fields as `run --json`, plus `event`. Here `seconds`
is elapsed wall time. Only a successful receipt has `ok: true`. Treat a
stream that ends without a terminal record as incomplete. For example,
invalid CLI flags can cause argument parsing to stop before streaming begins.

## Interrupt a blocked input

On POSIX systems, try this in a new directory. The named pipe has no
writer, so the worker waits for media. Press Ctrl-C once to stop it.

```sh
mkfifo blocked.mkv
intercut run --jsonl --no-overwrite -- \
  ffmpeg -i blocked.mkv -map 0:v:0 -c:v ffv1 waiting.mkv
```

Intercut cancels the active run, waits for its child to stop, and reports
`{"event": "cancelled", "ok": false}`. Cancellation covers the FFmpeg
process, the isolated `libav` worker and the ffprobe process launched by
`--probe-inputs`. Adding that flag here would block in ffprobe before
FFmpeg starts. Synchronous setup work such as building helpers can take
time to finish.

The default FFmpeg runner removes its private scratch directory.
It leaves the named pipe, user-supplied `--workdir` and any partial media
in place. Inspect existing files and choose fresh destinations before retrying.
