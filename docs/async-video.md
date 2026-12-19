# Process video frames with asyncio

`AsyncVideoReader` decodes a local file on a dedicated thread while one
async consumer works through the frames in presentation order. Use it when
you want decoding to continue while you await a transform or a service.

## Try a slow transform

Follow the [video session setup](video.md), then generate a second of test
video in a fresh directory. The example uses the base install.

```sh
ffmpeg -v error -n -f lavfi -i testsrc2=size=320x180:rate=24:duration=1 -c:v ffv1 input.mkv
```

Run this Python script in the same directory. It inverts RGB bytes, simulates
a 50 ms delay per frame and saves the frame at half a second as a PPM image.

```python
import asyncio

import intercut as ff

negative = bytes(reversed(range(256)))


def invert(frame):
    return frame.to_bytes().translate(negative)


async def transform(frame):
    rgb = await asyncio.to_thread(invert, frame)
    await asyncio.sleep(0.05)
    return rgb


async def main():
    preview = None
    async with ff.AsyncVideoReader("input.mkv", prefetch=2) as reader:
        async for frame in reader:
            rgb = await transform(frame)
            print(frame.index, frame.timestamp)
            if frame.index == 12:
                header = f"P6\n{frame.width} {frame.height}\n255\n".encode()
                preview = header + rgb
    if preview is not None:
        with open("inverted.ppm", "xb") as output:
            output.write(preview)


asyncio.run(main())
```

Expect 24 lines, including `12 1/2`. The delay changes processing time.
Each `Frame` keeps the original `pts`, `time_base`, `timestamp` and `duration`.
Use the timestamp to time your own edits, especially for variable-rate sources.

```mermaid
sequenceDiagram
    participant D as Decoder thread
    participant Q as Prefetch buffer
    participant C as Async consumer
    D->>Q: Frame 0
    Q->>C: Frame 0
    Note over C: Await transform
    D->>Q: Frame 1
    D->>Q: Frame 2
    Note over D: Two slots full. Wait.
    Q->>C: Frame 1
    D->>Q: Frame 3
```

## Buffer and lifetime

- `prefetch` defaults to 2. A positive integer sets the total number of
  frames being read or waiting for delivery. The decoder reserves a slot
  before each read. FFmpeg's internal buffers and frames or tensors you keep
  use additional memory. Await each transform to keep consumer work bounded.
- Each context opens one [VideoReader](video.md#read-process-and-write).
  Use one event loop and one consumer. Concurrent reads raise `RuntimeError`.
  `reader.position` counts delivered frames. For a single frame, use
  `await reader.read()`, which returns `None` at EOF. Use the synchronous
  reader for seeking.
- Opening errors surface on context entry. A decoding error follows any
  earlier frames. EOF, errors and leaving `async with` after a break or
  cancellation close the session and release queued frames. You can also
  `await reader.aclose()` inside the context. Create a new reader to reopen.
- Cancellation waits for the active native call and thread shutdown. A
  slow file read can therefore delay cancellation. Frames you have already
  received remain valid after shutdown.

## Hardware and DLPack

CPU decoding is the default. Pass a backend **name** such as `device="cuda"`
to create the device on the decoder thread. An existing `VideoDevice` cannot
be shared with this reader. Hardware surface pools can be small. Start with
`prefetch=1` and release frames promptly.

CUDA export requires [CuPy and a compatible decoder](video.md#cuda-dlpack).
Select the matching device and stream in the thread that consumes DLPack.
Keep that context local to the export. Avoid holding a stream context across
an `await` or assuming successive `asyncio.to_thread` calls use the same thread.
The export can block for a stream synchronization and allocates independent
pixel storage. The async tests exercise CPU decoding only.
