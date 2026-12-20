# Intercut for Node and browsers

Install with `npm install @kmatzen/intercut` or use a downloaded GitHub
release with `npm install ./kmatzen-intercut-VERSION.tgz`.
Use the default ES module export in Node or map the package name to
`video.mjs` with a browser import map. Serve `video.wasm` next to the module
with MIME type `application/wasm`. When bundling, copy the exported
`@kmatzen/intercut/video.wasm` asset and pass its URL through
`init({ locateFile: () => wasmURL })`.

```js
import init from "@kmatzen/intercut";

const sdk = await init();
const writer = new sdk.VideoWriter("/clip.mkv", 64, 48, 25, 1);
try {
    writer.write(new Uint8Array(64 * 48 * 3));
    writer.close();
} finally {
    writer.delete();
}
const bytes = sdk.FS.readFile("/clip.mkv");
sdk.FS.unlink("/clip.mkv");
sdk.FS.writeFile("/input.mkv", bytes);
const reader = new sdk.VideoReader("/input.mkv");
try {
    const frame = reader.read();
    if (!frame) throw new Error("Empty clip");
    console.log(frame.width, frame.height, frame.pts, frame.sourceSignal);
} finally {
    reader.delete();
    sdk.FS.unlink("/input.mkv");
}
```

Use one SDK instance per independent in-memory filesystem. Inputs and outputs
must fit in memory. This build reads H.264, HEVC and FFV1 video from MP4
and Matroska and writes RGB24 frames to FFV1 Matroska. No audio or network
protocols are enabled. `read()` returns null at EOF. Each RGB array belongs
to the caller. `seek(index)` uses zero-based presentation order. PTS values
are bigint ticks or null when unknown. Operations after initialization are
synchronous. Use a module worker for large files.

## Inspect a frame in a browser

The [frame inspector](https://github.com/kmatzen/intercut/blob/main/examples/native/frame.html)
opens a local video, seeks by frame number, draws RGB pixels on a canvas
and displays the source timestamp and pixel format. No upload is required.
From a checkout, install the release into an isolated directory and serve
only the three public assets on loopback.

```sh
mkdir -p build/frame-viewer/public
npm install --prefix build/frame-viewer https://github.com/kmatzen/intercut/releases/download/v0.4.0/kmatzen-intercut-0.4.0.tgz
cp build/frame-viewer/node_modules/@kmatzen/intercut/video.mjs build/frame-viewer/public/
cp build/frame-viewer/node_modules/@kmatzen/intercut/video.wasm build/frame-viewer/public/
cp examples/native/frame.html build/frame-viewer/public/index.html
python -m http.server 8000 --bind 127.0.0.1 --directory build/frame-viewer/public
```

Open <http://127.0.0.1:8000/> and select a short clip. Try frame 60 of the
[montage](https://github.com/kmatzen/intercut/tree/main/examples#cut-a-highlight-montage).
It should appear at 2.5 seconds. Stop the server with Ctrl+C.

The viewer imports the adjacent ES module directly. A browser canvas
needs four channels per pixel, so it copies the three RGB bytes and sets
alpha to 255. The frame remains usable after the reader is deleted.
For repeated seeks, keep the reader open until switching files.

## Run the same seek in Node

The [contact sheet guide](https://github.com/kmatzen/intercut/blob/main/docs/native.md#run-the-node-version)
uses `node:fs/promises` to load a clip into `sdk.FS`. It extracts several
frames and writes one PPM image to stdout. To save a video created by the
writer above, import `writeFile` from `node:fs/promises` and run
`await writeFile("clip.mkv", bytes, {flag: "wx"})`. The exclusive flag
protects an existing file.

## Third-party code and rebuilding

The [Intercut license](../docs/licensing.md) covers the project's own code.
The package includes separate notices for FFmpeg and Emscripten.

This WebAssembly module uses FFmpeg under the GNU LGPL version 2.1 or later.
See COPYING.LGPLv2.1 and EMSCRIPTEN-LICENSE in the package. FFmpeg is provided
without warranty. The matching source archive `intercut-wasm-source-VERSION.tar.gz`
is distributed on the [matching GitHub release](https://github.com/kmatzen/intercut/releases). Extract it, activate Emscripten 4.0.10,
put its upstream/bin on PATH, and run the following from the extracted root.

```sh
FFMPEG_SRC="$PWD/ffmpeg" bash wasm/build.sh
```

To relink against a modified FFmpeg, make the changes in `ffmpeg/` before
building in a fresh directory. Replace both `video.mjs` and `video.wasm`
with the generated files from `build/wasm/`.

## Asynchronous frame inspection

Use `@kmatzen/intercut/async` to keep decoding off the UI or Node event loop.
Each reader owns a Web Worker in a browser or a `worker_threads` worker in
Node. The worker loads its own module, filesystem and decoder. Pass the
complete video as a `Uint8Array` or Node `Buffer`. The reader copies the bytes,
so budget memory for both the original clip and the worker's copy, plus the
decoder and any frames you retain.

Use v0.4.0 or newer for the async export. To build from source, run these
commands from the repository root with the Emscripten setup above.

```sh
export FFMPEG_SRC=/path/to/ffmpeg
bash wasm/build.sh
bash wasm/package.sh
```

Install the resulting `build/wasm/dist/kmatzen-intercut-*.tgz` in a Node
project and try this example with a short video.

```js
import {readFile} from 'node:fs/promises';
import {AsyncVideoReader} from '@kmatzen/intercut/async';

const reader = await AsyncVideoReader.open(await readFile('clip.mp4'));
try {
    await reader.seek(0);
    const first = await reader.read();
    if (first) console.log(first.width, first.height, first.sourceSignal.format);
    const preview = await reader.readAt(60);
    if (preview?.pts != null) {
        console.log(preview.pts, preview.timeBaseNum, preview.timeBaseDen);
    }
} finally {
    await reader.close();
}
```

- **Sequential decoding.** `seek(index)` positions the next `read()`. Calls run
  in order and `read()` returns `null` at EOF. Seeking beyond EOF can reject.
  Backward seeks may reopen the input and decode from the beginning.
- **Scrubbing.** `readAt(index)` combines seek and read, advancing the same
  cursor. A newer `readAt` rejects the previous unfinished preview with
  `AbortError`. Only the latest waiting preview goes to the worker. Handle
  that rejection in slider callbacks and display other errors.
- **Time and pixels.** Indices count frames in presentation order starting at
  zero. Calculate seconds as `pts × timeBaseNum / timeBaseDen` when `pts` is
  known. Variable frame rates can give consecutive indices unequal durations.
  Each frame owns its RGB24 bytes, including after `close()`.
- **Cancellation.** Pass `{signal: controller.signal}` as the last argument to
  `open`, `seek`, `read` or `readAt` to cancel that operation. A dispatched
  decode may still advance the cursor. Its result is discarded. Aborting
  `open` tears down the worker. To stop decoding immediately, call `close()`.
  It rejects outstanding commands with `AbortError` and is safe to repeat.

### Try the interactive scrubber

The [scrubber](https://github.com/kmatzen/intercut/blob/main/examples/async-scrub/index.html)
uses the browser entry point directly. Serve the four adjacent runtime
assets from the build above with the example page.

```sh
mkdir -p build/async-scrub
cp build/wasm/package/{async.mjs,reader-worker.mjs,video.mjs,video.wasm} build/async-scrub/
cp examples/async-scrub/index.html build/async-scrub/
python -m http.server 8000 --bind 127.0.0.1 --directory build/async-scrub
```

Open <http://127.0.0.1:8000/> and select a short local video. Drag the slider
or step with the arrow keys. The maximum controls the range of the slider.
It defaults to 119, the final index of the five-second, 24 fps
[NASA montage](https://github.com/kmatzen/intercut/blob/main/docs/space.md).
Try frames 24, 60 and 96 to see the Sun, TESS and Earth.

![Frames at 1, 2.5 and 4 seconds](https://raw.githubusercontent.com/kmatzen/intercut/main/docs/images/shots.webp)
