# Render video with FastAPI and asyncio

Run the following from the repository root with Python 3.10+ and FFmpeg 7+
with libx264. FastAPI and Uvicorn are dependencies of this example only.

```sh
python -m pip install -e .
python -m pip install -r examples/render_api/requirements.txt
python -m uvicorn examples.render_api.app:app --host 127.0.0.1 --port 8000
```

Open [the demo](http://127.0.0.1:8000/) and start three renders. Two run
concurrently and one queues. Cancel a running job to free a slot. You can
play a finished video in its card. See [the API](http://127.0.0.1:8000/docs)
for the request schema.

![A finished NASA video and a second render in progress](../../docs/images/render-api.png)

The default input is a generated 24 fps test pattern. To use the
[public-domain NASA montage](../../docs/space.md) shown above, set
`INTERCUT_SOURCE=build/space/montage.mp4` in the server environment.
The server reads the first video stream at playback speed (`-re`) so you
can see progress. The video ends at the requested limit or the end of the
input, whichever comes first. Audio is omitted.

## Try it from a terminal

```sh
base=http://127.0.0.1:8000
id=$(curl -fsS "$base/renders" -H 'Content-Type: application/json' \
  -d '{"seconds":30,"width":320}' | python -c 'import json,sys; print(json.load(sys.stdin)["id"])')
job="$base/renders/$id"
curl -N "$job/events"
```

Press Ctrl+C to disconnect. The server owns the asyncio task, so it keeps
rendering. In the same shell, request cancellation and reconnect.

```sh
curl "$job"
curl -X DELETE "$job"
curl -N "$job/events"
```

Each Server-Sent Event carries the latest JSON snapshot. `seconds` measures
media time. Slow clients can skip intermediate updates. Wait for
`cancelled`, `failed` or `succeeded` before treating the job as finished.
If it already succeeded, download it with `curl -f "$job/video" -o clip.mp4`.
Only successful jobs expose a video. Check the server log for failures.

## Scope and verification

[The server](app.py) uses [run_async](../../docs/async.md) and one semaphore.
Use a single worker on loopback. The demo has no authentication, keeps up
to 32 jobs in memory and clears its temporary files on shutdown. A shared
deployment would need access controls, persistent job storage and resource
limits.

Run `python -m examples.render_api.check` to test streaming, queued and
active cancellation, reconnects, output decoding and shutdown on loopback.
