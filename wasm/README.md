# Intercut for JavaScript and TypeScript

**Read video frames and their presentation timestamps in Node or a browser.**
Intercut runs FFmpeg locally through WebAssembly. Give it a clip and a
frame number to get the RGB pixels, dimensions and source timing. You can
build a thumbnail picker, scrub through a video or generate a contact sheet
without uploading footage or installing a system copy of FFmpeg.

![The Sun, TESS and Earth at frames 24, 60 and 96 of a five-second NASA montage](https://raw.githubusercontent.com/kmatzen/intercut/main/docs/images/shots.webp)

These are frames 24, 60 and 96 from a [24 fps NASA montage](https://github.com/kmatzen/intercut/blob/main/docs/space.md).
Use the frame's timestamp for timing on variable-rate footage.

## Extract a frame in Node

```sh
npm install @kmatzen/intercut
```

Save this as `frame.mjs`. It decodes in a worker, prints the source time in
seconds and saves a PPM image using just the Node standard library.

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

Run it with a short H.264 video. The first frame is index zero. Use a
fresh output directory or move `frame.ppm` before running again.

```sh
node frame.mjs clip.mp4 0
```

To sample several frames, reuse the reader and await each `readAt` in turn.
See the [contact sheet example](https://github.com/kmatzen/intercut/blob/main/examples/native/strip.mjs).

## What the package supports

- **Read** H.264, HEVC and FFV1 video from MP4 or Matroska. Each frame owns
  a packed RGB24 `Uint8Array` that stays valid after the reader closes.
- **Write** RGB24 frames to a lossless FFV1 video in Matroska at a fixed rate.
- **Run locally** with ES modules and bundled TypeScript declarations. The
  complete clip must fit in memory. This build has no audio, network protocols
  or general FFmpeg filter graph support.

This is the frame API of [Intercut](https://github.com/kmatzen/intercut).
For multi-input edits, audio mixing and full FFmpeg pipelines, see
[Intercut for Python](https://pypi.org/project/intercut/).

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
uses four adjacent runtime files. From the repository root in Bash, run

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
