# Intercut for JavaScript and TypeScript

`@kmatzen/intercut` reads and writes video frames in Node and browsers.
It includes a WebAssembly build of FFmpeg. You can decode a local video
in a worker and get the pixels and presentation time of each frame.

You can use the reader on its own or as part of an
[Intercut](https://github.com/kmatzen/intercut) pipeline. FFmpeg can run
complex filter graphs, but the connections between streams can be hard
to follow in a single `-filter_complex` string. Intercut lets you write
the graph in a `.ff` file or build it in Python. The npm package handles
frame access in JavaScript once the graph has rendered.

## Extract a frame in Node

```sh
npm install @kmatzen/intercut
```

Save the following as `frame.mjs`. It uses a worker to decode one frame,
prints the dimensions and timestamp, and saves the pixels as a PPM image.

```js
import { readFile, writeFile } from "node:fs/promises";
import { AsyncVideoReader } from "@kmatzen/intercut/async";

const [path, index = "0"] = process.argv.slice(2);
const reader = await AsyncVideoReader.open(await readFile(path));
try {
    const frame = await reader.readAt(Number(index));
    if (!frame) throw new Error("No frame at that position");
    const { width, height, rgb, pts, timeBaseNum, timeBaseDen } = frame;
    const seconds = pts === null ? null : Number(pts) * timeBaseNum / timeBaseDen;
    console.log({ width, height, seconds });
    const header = Buffer.from(`P6\n${width} ${height}\n255\n`);
    await writeFile("frame.ppm", Buffer.concat([header, rgb]), { flag: "wx" });
} finally {
    await reader.close();
}
```

Try it with a short H.264 video. Frame numbers start at zero. The script
won't overwrite `frame.ppm`, so move the file before running it again.

```sh
node frame.mjs clip.mp4 0
```

To sample several frames, reuse the reader and await each `readAt` in turn.
See the [contact sheet example](https://github.com/kmatzen/intercut/blob/main/examples/native/strip.mjs).

![The Sun, TESS and Earth at frames 24, 60 and 96 of a five-second NASA montage](https://raw.githubusercontent.com/kmatzen/intercut/main/docs/images/shots.webp)

Here are frames 24, 60 and 96 of a [NASA montage](https://github.com/kmatzen/intercut/blob/main/docs/space.md).
At 24 fps, they fall at 1, 2.5 and 4 seconds. If the frame rate varies,
use the timestamp returned with each frame.

## Formats and memory use

The reader decodes H.264, HEVC and FFV1 video in MP4 or Matroska. Each
frame has its own `Uint8Array` of RGB24 pixels. You can keep using the
array after closing the reader. The writer takes RGB24 frames and saves
a lossless FFV1 video in Matroska at a fixed frame rate.

The entire clip has to fit in memory. The WebAssembly build doesn't
include audio, network protocols or FFmpeg's filter graph engine.

## Previewing a picture-in-picture edit

Suppose you want to preview a screen recording with a webcam feed in
the lower right corner. You can render the two videos together on the
server using [Intercut's `.ff` language](https://github.com/kmatzen/intercut/blob/main/docs/dsl.md),
then read the result in JavaScript.

```ff
screen = open("clip.mp4")
camera = open("camera.mp4")
inset = camera.v |> scale(96, -2)
picture = overlay(screen.v, inset, x: "W-w-8", y: "H-h-8", sync: "primary")
picture -> "mix.mkv" { codec("ffv1", media: "video") }
```

The camera might record at 30 fps while the screen runs at 24 fps.
`sync: "primary"` uses the screen recording's timestamps. The
[Python package](https://pypi.org/project/intercut/) can run this program
or build the same graph with Python objects. Once you have `mix.mkv`,
`node frame.mjs mix.mkv 0` extracts the first frame.

If you're using a coding agent to write the edit, include a short example.
In [our tests](https://github.com/kmatzen/intercut/blob/main/benchmarks/agents/first-attempts.md)
with GPT-6.3 Astra and GPT-6 Luna, 59 of 60 first attempts passed with
`.ff` and 45 of 60 with raw FFmpeg when both tools had a short syntax
reference. Without one, the models passed none of the 60 attempts with
`.ff` and 42 with FFmpeg. We repeated six tasks on a development build
and checked the decoded video, audio and timing.

The JavaScript reader returns RGB bytes in CPU memory. For server-side
frame processing, Python also supports [asynchronous decoding](https://github.com/kmatzen/intercut/blob/main/docs/async-video.md),
NumPy views and [CUDA DLPack](https://github.com/kmatzen/intercut/blob/main/docs/video.md#cuda-dlpack)
for CuPy and PyTorch.

## Inspect a frame in a browser

The [frame inspector](https://github.com/kmatzen/intercut/blob/main/examples/native/frame.html)
opens a local video, seeks by frame number and draws the result on a canvas.
From a [source checkout](https://github.com/kmatzen/intercut), serve just the
example and runtime files on loopback.

```sh
mkdir -p build/frame-viewer/public
npm install --prefix build/frame-viewer @kmatzen/intercut
cp build/frame-viewer/node_modules/@kmatzen/intercut/video.mjs build/frame-viewer/public/
cp build/frame-viewer/node_modules/@kmatzen/intercut/video.wasm build/frame-viewer/public/
cp examples/native/frame.html build/frame-viewer/public/index.html
python -m http.server 8000 --bind 127.0.0.1 --directory build/frame-viewer/public
```

Open <http://127.0.0.1:8000/> and choose a clip. The inspector copies each
RGB triplet into the canvas image and sets alpha to 255. Stop the server
with Ctrl+C.

Serve `video.wasm` beside `video.mjs` with MIME type `application/wasm`.
For the default export in a bundler, copy the exported
`@kmatzen/intercut/video.wasm` asset and pass its URL to
`init({ locateFile: () => wasmURL })`.

## Asynchronous frame inspection

`AsyncVideoReader.open(bytes)` copies a complete `Uint8Array` or Node
`Buffer` into a dedicated Web Worker or Node worker thread. Budget memory
for the original, the worker's copy, the decoder and frames you keep.

- `seek(index)` moves the cursor. `read()` returns the next frame in
  presentation order or `null` at the end. A seek past the end can reject.
  Backward seeks may reopen the input and decode from the beginning.
- `readAt(index)` seeks and reads in one call. A newer request rejects
  unfinished previews with `AbortError`. This lets a slider skip stale
  positions while you drag it.
- `pts` is a `bigint` count of ticks or `null` if unknown. Keep the ticks and
  time base for exact timing. The Node example converts to a number for display.
- Pass `{ signal: controller.signal }` as the last argument to `open`,
  `read`, `seek` or `readAt` to cancel. A dispatched read can still move
  the cursor. Call `close()` to stop the worker and reject pending calls.

### Try the interactive scrubber

The [scrubber](https://github.com/kmatzen/intercut/blob/main/examples/async-scrub/index.html)
uses four adjacent runtime files. You can try it from a Bash shell in the repository root.

```sh
mkdir -p build/async-scrub/public
npm install --prefix build/async-scrub @kmatzen/intercut
cp build/async-scrub/node_modules/@kmatzen/intercut/{async.mjs,reader-worker.mjs,video.mjs,video.wasm} build/async-scrub/public/
cp examples/async-scrub/index.html build/async-scrub/public/
python -m http.server 8000 --bind 127.0.0.1 --directory build/async-scrub/public
```

Open <http://127.0.0.1:8000/> and select a short local video. Set the
maximum to the last frame index and drag the slider or use the arrow keys.

## Write a lossless clip

The default export gives you a synchronous reader and writer after
initialization. Each SDK instance has its own in-memory filesystem.
This Node example writes one second of red video at 25 fps.

```js
import { writeFile } from "node:fs/promises";
import init from "@kmatzen/intercut";

const sdk = await init();
const rgb = new Uint8Array(64 * 48 * 3);
for (let i = 0; i < rgb.length; i += 3) rgb[i] = 255;

const writer = new sdk.VideoWriter("/red.mkv", 64, 48, 25, 1);
try {
    for (let i = 0; i < 25; i++) writer.write(rgb);
    writer.close();
    await writeFile("red.mkv", sdk.FS.readFile("/red.mkv"), { flag: "wx" });
} finally {
    writer.delete();
    sdk.FS.unlink("/red.mkv");
}
```

## Third-party code and rebuilding

[Apache-2.0](https://github.com/kmatzen/intercut/blob/main/docs/licensing.md)
covers Intercut's own code. The WebAssembly module uses FFmpeg under the
GNU LGPL version 2.1 or later. FFmpeg is provided without warranty. See
`COPYING.LGPLv2.1` and `EMSCRIPTEN-LICENSE` in the package.

Download `intercut-wasm-source-VERSION.tar.gz` from the
[matching GitHub release](https://github.com/kmatzen/intercut/releases).
Extract it, activate Emscripten 4.0.10 and put its `upstream/bin` on your
path. To relink with a modified FFmpeg, edit `ffmpeg/` before building in a
fresh directory. From the extracted root, run

```sh
FFMPEG_SRC="$PWD/ffmpeg" bash wasm/build.sh
```

Replace both `video.mjs` and `video.wasm` with the files in `build/wasm/`.
