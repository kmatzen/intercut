# Intercut video sessions

Install with `pip install -e .`. Use a C11 compiler, pkg-config and
FFmpeg 7 or newer development libraries (avcodec, avformat, avutil, swscale).
The Python bridge compiles a local shared library on first use. It caches the
result by source, platform architecture, library versions and build flags.
The base install reads and writes frames, bytes and Python buffers. Install
`pip install -e '.[frames]'` for NumPy views, linear-light operations, DLPack
and graph array callbacks. No computer vision framework is required.

Use the [quick start](../README.md#install--quick-start) to generate
`build/multitrack/tracks.mkv` for the CPU examples below. The
[offline montage](../examples/README.md#cut-a-highlight-montage) provides
a short H.264 clip you can use in place of `source.mp4` for device tests.
The HDR examples require your own appropriately tagged HDR source.

```python
import intercut as ff

with ff.VideoReader("build/multitrack/tracks.mkv") as reader:
    frame = reader.read()
    if frame is not None:
        rgb = frame.to_bytes()  # tightly packed RGB24
        with ff.VideoWriter(
            "build/multitrack/copy.mkv", width=frame.width, height=frame.height, fps=reader.fps
        ) as out:
            out.write(rgb)
            out.consume(reader)
```

## Read, process and write

```python
import intercut as ff

with ff.VideoReader("build/multitrack/tracks.mkv") as source:
    first = source[0]
    rgb = first.numpy()                 # uint8 HWC, read-only
    rgb16 = first.numpy("rgb48le")      # encoded values, no tone mapping
    source.seek_frame(0)
    with ff.VideoWriter("build/multitrack/edited.mkv", width=source.width, height=source.height,
                        fps=source.fps or 25) as sink:
        sink.consume(source, lambda frame: 255 - frame.numpy())
```

These are single-threaded local file sessions. The reader selects the best
video stream. The writer emits one video stream at a constant rational rate
and assigns timestamps in write order. Supply the desired rate explicitly
for VFR input. Audio and input timing are not passed through. Use a pipeline
for synchronized audio, stream copy and multiplexing. The Python writer
refuses existing paths by default. Native callers must manage overwrite policy.
Always close writers explicitly to check drain and trailer errors.

A frame holds its own reference to native storage. The default array is a
read-only view of the packed conversion and may have row padding. Conversion
may allocate. Use `copy=True` for independent mutable pixels. Views survive
reader closure. `np.from_dlpack(frame)` exports CPU RGB24 through a private
copy because DLPack consumers can write. Use `frame.numpy("rgb24")` when a
read-only view suffices. Do not call one session concurrently.

## Devices and transfers

Decoding defaults to CPU. `ff.device_types()` lists the backends compiled
into the loaded FFmpeg libraries. Opening a `VideoDevice` checks whether
the backend can create a context. Actual decoding also depends on the
codec, profile, driver and hardware. An explicit request fails at open
or decode if FFmpeg cannot supply frames on the selected backend.

```python
import intercut as ff

# For an H.264 input on macOS.
with ff.VideoDevice("videotoolbox") as device:
    with ff.VideoReader("source.mp4", device=device) as reader:
        frame = reader[0]
        print(frame.device, frame.format, frame.signal.format)

# The frame owns a reference to its storage after both contexts close.
cpu = frame.download()
rgb = cpu.to_bytes("rgb24")
```

For one reader, `device="videotoolbox"` also works. Use
`VideoDevice(name, selector)` for a backend-specific FFmpeg device string.
Seeks reuse the selected context. Building a timestamp index uses an
independent CPU scan. Release device frames promptly because a decoder
may have a limited number of surfaces. Use devices and sessions serially.

`frame.device` reports the storage backend, `frame.format` the FFmpeg
storage format, and `frame.signal.format` the underlying software pixel
layout. Inspecting signal metadata requires no download. The host can
read the result of `download()` immediately. On CPU this returns the
existing Python frame. For explicit uploads, use a supported source
layout such as YUV420P with Vulkan or VideoToolbox.

```python
import intercut as ff

with ff.VideoReader("source.mp4") as source, ff.VideoDevice("vulkan") as device:
    original = source[0]
    resident = original.upload(device)
    restored = resident.download()
    assert restored.timestamp == original.timestamp
```

Uploads preserve the source layout. Unsupported layouts raise an error.
Download before packing pixels, writing through the CPU writer, accessing
NumPy or exporting CPU DLPack. CUDA frames also support
[GPU DLPack](#cuda-dlpack). Other hardware backends require a download.
The equivalent C++ calls are `ffir::VideoDevice`, `VideoReader(path, device)`,
`frame.upload(device)` and `frame.download()`. The C API returns a null
plane for device frames.

Run `FFIR_TEST_DEVICE=vulkan python -m pytest -q tests/test_devices.py`
with a Vulkan driver to test storage and lifetime. Set `FFIR_TEST_DECODER`
to a backend with H.264 decode support for the seek test. Linux CI uses
Mesa software Vulkan for transfers. macOS runs the VideoToolbox tests.

## CUDA DLPack

For NVIDIA decoding, use an FFmpeg build with CUDA and NVDEC support, an
NVIDIA driver and a CuPy installation matching your CUDA runtime. For
example, install `cupy-cuda12x` for CUDA 12. The base SDK has no CuPy or
CUDA build dependency. CuPy is required for CUDA export even when the
consumer is PyTorch.

```python
import cupy as cp
import intercut as ff

with ff.VideoReader("source.mp4", device="cuda") as reader:
    frame = reader[0]
    print(frame.__dlpack_device__())  # (2, CUDA device ordinal)
    rgb = cp.from_dlpack(frame)       # uint8, height × width × 3
    planes = frame.cuda_planes()      # native samples in one transfer batch

# RGB and native planes remain valid independently of the decoder.
print(rgb.shape, planes[0].dtype)
```

A CUDA consumer such as `torch.from_dlpack(frame)` receives an independent,
writable RGB24 allocation on the decoding GPU. The bridge copies between
the FFmpeg and CuPy contexts on that GPU without staging pixels through the
CPU. It records an event on FFmpeg's default stream, waits for it on the
current CuPy stream and queues all plane copies there. The host waits for
that stream once per export so the decoder can safely reuse the surface.
This also waits for earlier work on that stream. Use a separate nonblocking
CuPy stream to isolate unrelated work.
CuPy exports the RGB allocation as a legacy DLPack capsule and handles
the consumer stream handoff. Cross-device requests and `copy=False` raise
`BufferError`. CUDA graph capture is unsupported because replay could
reference a released decoder surface.

Supported layouts are NV12, P010LE, P016LE, YUV420P, YUV444P and YUV444P16LE.
CuPy uses NVRTC to compile a kernel on first use for each sample width.
The kernel reads the copied planes using their row strides and writes
directly to a packed RGB24 allocation (three bytes per pixel). It keeps
intermediate values per thread, avoiding full-frame floating-point arrays.
Allow for compilation during benchmark warmup.

RGB conversion uses the frame's matrix and range interpretation, nearest
chroma expansion and rounding to eight bits. It preserves transfer and
primaries. Results can differ from CPU swscale near chroma edges. For
precision-sensitive work, use `frame.cuda_planes()` to get a tuple of
contiguous CuPy arrays with one stream wait for the batch. Use
`frame.cuda_plane(i)` to copy only one plane. NV12 and P010/P016 have a two-channel UV plane at
index 1. Planar formats have separate U and V planes. P010 samples remain
in the high ten bits of uint16 words. Download explicitly for other layouts.

Each array owns independent storage and exports DLPack individually. For
example, a PyTorch consumer can keep the native NV12 layout without RGB
conversion. Run the export and handoff with the same CuPy stream current.
If you change CuPy streams after export, order the new stream after the
original with an event because packing can still be in flight.

```python
import torch

# For an NV12 CUDA frame
y, uv = (torch.from_dlpack(plane) for plane in frame.cuda_planes())
print(y.shape, uv.shape)  # (H, W), (ceil(H/2), ceil(W/2), 2)
```

### Checking CUDA exports

Linux CI also tests the installed wheel outside the source tree. After
checking the minimal install, it uses NVIDIA NVRTC to compile both sample
widths for Turing (SM 7.5) and Ada (SM 8.9) and checks the PTX entry point
and machine code size. To repeat the compiler check on Linux x86-64 with
the SDK wheel installed, run these commands from the repository.

```sh
python -m pip install nvidia-cuda-nvrtc-cu12==12.9.86
python -I tests/check_cuda_wheel.py
```

This check runs without a GPU. Run the hardware test with a CUDA-capable FFmpeg installation, CuPy,
NumPy and pytest. It checks two non-default streams, decoder teardown,
seeking and mutation isolation. It also compares all six layouts, both
ranges and every supported matrix against a NumPy reference with a
tolerance of one RGB code value. Regular CPU CI runs the pixel code as
C++ and uses a simulated driver for the memory and protocol tests.

```sh
FFIR_TEST_DECODER=cuda python -m pytest -q tests/test_cuda_dlpack.py tests/test_devices.py
```

With a CUDA-enabled PyTorch installation, the optional consumer test
imports both RGB and native NV12 planes on a separate PyTorch stream.
It checks queued reads, mutation isolation and tensor lifetime across a
seek and decoder teardown. PyTorch is only needed for this test.

```sh
FFIR_TEST_CUDA_TORCH=1 python -m pytest -q tests/test_cuda_dlpack.py -k torch
```

For GPUs with HEVC Main10 decode and an FFmpeg build with 10-bit libx265,
run the additional test below. It compares every P010 sample after a
cross-stream DLPack handoff and decoder teardown with a software decode.

```sh
FFIR_TEST_CUDA_MAIN10=1 python -m pytest -q tests/test_cuda_dlpack.py -k main10
```

To compare export latency, run from the repository with a CUDA-decodable
clip containing at least 110 frames.

```sh
python -m benchmarks.cuda_dlpack source.mp4 --device 0 --warmup 10 --frames 100
```

The JSON report gives median and p95 milliseconds for GPU DLPack and for
downloading, converting to RGB24 on CPU and uploading to CuPy. Both paths
use the same frames and alternate which goes first. Timing starts after
`reader.read()` and includes waiting for the output stream to finish.
Outstanding decode work can affect the first export. These measurements
describe single-frame latency, not pipelined throughput.

## Seeking and timing

![The Sun blending with TESS at frame 42 and Earth replacing the right half of the spacecraft at frame 78](images/transitions.webp)

In the [space montage](space.md), the dissolve starts at 1.5 seconds
and the wipe starts at 3 seconds. At 24 fps, each half-second effect
lasts 12 frames. Add six frames to each start to inspect the midpoint.

```python
import intercut as ff

with ff.VideoReader("build/space/montage.mp4") as reader:
    reader.build_index()
    dissolve = reader[42]  # 1.75 s
    wipe = reader[78]      # 3.25 s
```

`read()` returns a frame or None at EOF. `reader[n]` positions and consumes
frame n. Slices yield a lazy sequence and move the same cursor. Without an index, backward
seeks reopen the file and count decoded frames from the start. `build_index()` decodes separately
once, retaining timestamps only. Pass a trusted local directory as
`cache_dir` to reuse the index across opens. File identity, size, modification
time and time base are checked before reuse. For strictly increasing timestamps
the reader seeks to a preceding keyframe and verifies the target PTS before
switching cursors. Failed landings and ambiguous timestamps fall back to
sequential counting, which can take linear time. Negative indices and slices build this index.
`seek_time(0.5, mode="nearest")` positions the next read relative to the first
frame. Ties select the earliest frame. Exact mode requires a matching timestamp.
Missing timestamps prevent time seeking. Frame timestamps are absolute rational
seconds in the stream time base. Use `fractions.Fraction` for exact values.

Index construction decodes timestamps without retaining the pixels. After a
seek, `reader.last_seek_indexed` indicates whether the native reader verified
the indexed timestamp. Short forward jumps can still decode sequentially.

### Reproduce the long-GOP benchmark

From the checkout, run `python -m benchmarks.seek` with libx264 available.
The benchmark creates a 900-frame 320×180 H.264 clip with B-frames and a
120-frame keyframe interval. It requests 24 frames in the same seeded random
order on both paths. Every read must match the timestamp and SHA-256 of the
sequentially decoded RGB pixels. Timing covers positioning and reading, with
hashing, conversion and index preparation outside the timed reads.

| Measurement | Linux x86-64, FFmpeg 7.1.5 |
| --- | ---: |
| Build index and save to disk | 160 ms |
| Load cached index | 2.5 ms |
| Read 24 targets without an index | 1,019 ms |
| Read 24 targets with an index | 243 ms |

These numbers are one local run. Storage, codecs and access patterns change
the result. CI checks correctness and reports timings without a speed cutoff.
Use `--frames`, `--gop` and `--requests` to change the workload.

## Inspect changes during decoding

`reader.signal` snapshots the stream parameters reported by FFmpeg at open.
`frame.signal` captures the decoded picture's tags even after a seek or close.
Stream probing can derive metadata from the bitstream, so stream values are
not guaranteed to come from the container. FFmpeg may propagate tags from
the stream to frames. The SDK cannot distinguish inherited tags from those
that appeared in a specific packet.

```python
import intercut as ff

with ff.VideoReader("build/multitrack/tracks.mkv") as reader:
    previous = None
    for frame in reader:
        current = (frame.width, frame.height, frame.signal)
        if current != previous:
            print(frame.index, frame.timestamp, current, frame.color_provenance)
            previous = current
```

`Signal` preserves FFmpeg names and numeric codes for the matrix, range,
primaries, transfer and chroma location, including values outside the smaller
`ColorSpec` vocabulary. The first component's bit depth and horizontal and
vertical chroma factors describe the decoded format. Factors (2, 2) mean
4:2:0, (2, 1) mean 4:2:2, and (0, 0) indicate no separate chroma planes.
Chroma location is reported for inspection. Conversion uses swscale's
resampling defaults.

`frame.color_provenance` maps each color setting to a value and its origin.
Origins include `frame`, `override`, `pixel_format`, `height`, `default`,
`swscale_default` and `unresolved`. Unsupported matrix coefficients use the
swscale default. Check the original tags before color-critical work.
The native API exposes `ffir_reader_signal` and `ffir_frame_signal`, C++ uses
`signal()`, and JavaScript returns decoded fields in `frame.sourceSignal`.

## Application pipelines

[application.ff](../examples/application.ff) declares a branched pipeline.

```ff
frames = external_source("camera")
processed = frames |> external_transform("grade")
processed |> external_sink("encode")
frames |> external_sink("monitor")
```

Bind a fresh set of Python callbacks each time you run it. This example inverts
RGB bytes in a constant-rate clip and monitors the original timestamps.

```mermaid
flowchart LR
    C["camera · original frames"] --> G["grade · invert RGB"] --> E["encode · inverted.mkv"]
    C --> M["monitor · print timestamps"]
```

```python
from threading import Event
import intercut as ff

job = ff.from_file("examples/application.ff")
job = ff.from_json(job.to_json())
stop = Event()
with ff.VideoReader("build/multitrack/tracks.mkv") as reader, ff.VideoWriter(
    "build/multitrack/inverted.mkv", width=reader.width, height=reader.height, fps=reader.fps
) as writer:
    result = job.run(bindings={
        "camera": lambda: reader,
        "grade": lambda sample: bytes(255 - b for b in sample.data.to_bytes()),
        "encode": lambda sample: writer.write(sample.data),
        "monitor": lambda sample: print(sample.timestamp),
    }, cancel=stop)
print(result.video, result.audio, result.cancelled)
```

![Original Earth frame on the left and the inverted RGB output on the right](images/grade.webp)

With the [space montage](space.md) as input, frame 96 shows Earth against
black. The `grade` callback turns the background white and sends the
inverted frame to `encode`. The separate `monitor` branch receives the
original sample at four seconds.

The source factory returns an iterable of retained frames or
`ff.MediaSample(data, timestamp, media)` objects. Supply timestamps as
`Fraction` seconds on a common clock or `None` when unknown. Video transforms
receive a sample and return a new payload. Treat input payloads as read-only
because branches share them. Audio samples bypass transforms and reach
every sink in source order. Sinks receive the original timestamps even
when the video payload changes. The application supplies interleaved audio
and handles muxing. The video-only writer above uses its own fixed rate.

The runner finishes all branches for one sample before requesting the next.
Calling `stop.set()` during dispatch lets all sinks finish that sample.
Cancellation cannot interrupt a blocked source or callback. Exceptions
propagate immediately and may leave a sample partially delivered. The runner
closes closable source iterators on exit. Keep readers and writers in your
own context managers.

Use `intercut check` or `intercut graph` to inspect a saved job. Only binding
names and edges are serialized. You can also start with
`graph.external_source("camera")` in Python. Existing `run_application(bindings)`
calls and saved 1.1.0 application plans still work. To let FFmpeg handle the
input and output, [place callbacks in a file graph](#editing-video-before-native-encoding).

## Color and HDR

Packed arrays default to rgb24. Other supported formats are bgr24, rgb48le and bgr48le. `frame.source_color`
records detected tags. Pass `color=ff.color.BT709` to the reader to override
their interpretation. For an unspecified matrix the converter defaults to
BT.709 at 720 lines and above, BT.601 below. Unknown transfer functions require
an override for linear conversion. Raw packed arrays retain the source transfer
function and primaries. A writer expects code values in the intended output
transfer and primaries. It does not automatically transform the gamut.

```python
import intercut as ff

with ff.VideoReader("bt2020-pq.mp4") as source:
    with ff.VideoWriter("hdr.mp4", width=source.width, height=source.height,
                        fps=source.fps, codec="libx265", format="rgb48le",
                        hdr10=ff.HDR10Metadata(peak=1000)) as writer:
        for frame in source:
            if frame.color.primaries != "bt2020":
                raise ValueError("Expected BT.2020 primaries")
            writer.write_linear(frame.to_linear())
```

Linear arrays are RGB float32 in source primaries, with 1.0 at 100 nits by
default. HLG assumes a 1000-nit display. `preview()` produces RGB8 sRGB with a
Reinhard luminance curve. HDR10 output requires libx265 and uses BT.2020/D65
mastering primaries, PQ and 10-bit 4:2:0. Set the mastering and content-light
values for your material. Use `frame.hdr_metadata` for decoded frame side data.
Unspecified mastering fields remain None. Set `codec="libx264rgb"` for
lossless 8-bit RGB H.264 with QP 0. Default FFV1 stores 8-bit BGR0 or 16-bit planar GBR
for exact RGB round trips. This does not preserve the original compressed stream.

### HDR previews and precision

```python
import intercut as ff

with ff.VideoReader("input.hevc") as source:
    for frame in source:
        if frame.dynamic_hdr:
            print(frame.timestamp, sorted(frame.dynamic_hdr))
        preview = frame.preview(curve="exponential", dither=True)
```

After BT.2020 to BT.709 conversion when needed, the preview scales linear
RGB by the ratio of output to input luminance. With 100 nits as one unit,
the default `reinhard` maps Y to Y/(1+Y). The `exponential` curve maps Y to
1−exp(−Y). Choose `clip` to skip tone mapping and clamp each channel to
the display range. The result is always an 8-bit sRGB array.

Both `preview()` and `writer.write_linear(rgb)` accept `dither=True`.
This applies a fixed 4×4 Bayer pattern of less than half a code value
before rounding, shared by all channels and frames. The default is off.
For writes this targets the packed 8- or 16-bit input to the encoder.
The encoder controls any later quantization such as Main10 conversion.

`frame.dynamic_hdr` is a frozen set of side data names reported by the decoder.
It can contain `hdr10_plus`, `dovi_rpu`, `dovi_metadata` and `hdr_vivid`.
An empty set says only that the decoder exposed none of these on this frame.
The C function `ffir_frame_dynamic_hdr` and C++ method `Frame::dynamic_hdr()`
return the corresponding flags from `ffir_video.h`. These diagnostics are
separate from static `hdr_metadata`. Previews ignore dynamic instructions
and re-encoding does not preserve them.

## Native consumers

[Extract a frame in C or build a contact sheet in C++ or Node](native.md)
to compare retained frames, row strides, seek order and timestamps. The
[browser viewer](../wasm/README.md#inspect-a-frame-in-a-browser) uses
the same frame numbers.

Build with `cmake -S . -B build/native && cmake --build build/native`.
The default target needs only C11 and four FFmpeg libraries. Add
`-DFFIR_BUILD_TESTS=ON` to enable the C++ consumer tests, then run
`ctest --test-dir build/native`. Add `-DBUILD_SHARED_LIBS=ON` for a shared
library. Use `add_subdirectory` or install with
`cmake --install build/native --prefix /path/to/sdk`. A separate C++14 project
can set `-Dffir_video_ROOT=/path/to/sdk` and link the exported target.

```cmake
find_package(ffir_video CONFIG REQUIRED)
target_link_libraries(my_app PRIVATE ffir::video)
```

Run `bash tests/check_cpp.sh` to install and relocate both variants and
build the [standalone consumer](../tests/cpp/main.cpp) against each. See
[c/test_video.cpp](../c/test_video.cpp) for padded input and retained output,
[c/ffir_video.h](../c/ffir_video.h) for C ownership and error conventions.
Downstream integrations wrap planes using the returned row stride and keep
a frame reference alive until all views have been released.

## Editing video before native encoding

The [grade example](../examples/grade.ff) scales the video once. One branch
observes the original pixels and the other sends inverted pixels to the encoder.
FFmpeg handles audio, timestamps and muxing.

```ff
source = open("build/multitrack/tracks.mkv")
small = source.v |> scale(320, 180)
small |> external_sink("monitor")
graded = small |> external_transform("grade")
clip(video: graded, audio: source.a) -> "build/multitrack/graded.mkv" { codec("ffv1", media: "video"), pcm() }
```

Run `intercut graph examples/grade.ff` to inspect the branches. Bind the
callbacks in Python each time you run the job.

```python
import intercut as ff

job = ff.from_file("examples/grade.ff")
invert = bytes(reversed(range(256)))
result = job.run(bindings={
    "grade": lambda sample: sample.data.translate(invert),
    "monitor": lambda sample: print(sample.timestamp, sample.width, sample.height),
})
print(result.video, result.cancelled)
```

You can build the same graph directly in Python and use the same bindings.

```python
graph = ff.Graph()
source = graph.input("build/multitrack/tracks.mkv")
small = source.video.scale(320, 180)
small.external_sink("monitor")
graph.output(
    "build/multitrack/graded.mkv",
    video=small.external_transform("grade"),
    audio=source.audio,
    video_codec="ffv1",
    audio_codec="pcm_s16le",
)
job = graph.to_pipeline()
```

Place all FFmpeg video filters before the callbacks. The worker hands off
one video stream immediately before encoding. Several callbacks can share
that stream. A filter after a callback, a second handoff point or another
output file fails validation. For a silent input, omit the audio selection
and codec. A callback graph runs synchronously in Python. Standalone
`intercut run` and `compile` cannot supply those functions. Existing
`media.run_filtered(app, bindings, sink="encode")` calls remain supported.

Each post-filter sample contains packed RGB24 bytes, dimensions
and a presentation timestamp in fractional seconds (or `None`). Return the
same bytes object to encode the original native frame without RGB conversion
back to the encoder format. A replacement must be exactly `width * height * 3`
bytes. Editing reduces precision to eight bits per channel. Use the session
API for high-precision HDR edits.

The worker waits for each response before continuing. Audio stays in the
native pipeline and follows its copy or encoding settings. The result counts
samples delivered to Python, so `result.audio` is zero. The encoder keeps
the graph's video timestamps. Encoder delay and container time bases can
affect reported packet times.

This path supports one local MP4, MOV, MKV or WebM file with one single-pass
encoded video stream on POSIX. Output is staged beside the destination and
published after encoder drain and successful muxing. The default fails if the
destination exists. Use `overwrite=True` to replace it. Pass a threading
event as `cancel=` to discard the staged file and terminate the worker,
including during blocked input. An executing Python callback must return
before the runner can react. Side effects of other sinks are not rolled back.

## Application processing after a graph

Use a single video output with `process_frames`. The callback receives a
writable RGB24 or BGR24 array in the writer's channel order. Each call
finishes before the next frame is consumed. The output path in the job is
unused. This bridge does not mux audio or insert Python into a serialized IR.

```python
import intercut as ff

job = ff.transcode("build/multitrack/tracks.mkv", "unused.mp4", audio_codec=None, scale=(640, 360))
with ff.VideoWriter("build/multitrack/result.mkv", width=640, height=360, fps=24) as sink:
    job.process_frames(sink, lambda rgb: rgb[:, ::-1])
```

## WebAssembly

Activate Emscripten 4.0.10, put its upstream/bin directory on PATH and set
`FFMPEG_SRC` to an unpacked FFmpeg 7.1 source directory. Run
`bash wasm/build.sh` and `node wasm/test.mjs`. The build caches static
libraries in build/wasm/deps. Use a fresh build directory if changing FFmpeg
versions. The module has no network protocols. It decodes H.264, HEVC and
FFV1 in MP4 or Matroska and writes FFV1 Matroska. See the
[Node round-trip test](../wasm/test.mjs) for the writer.

```js
import init from "./build/wasm/video.mjs";
const sdk = await init();
sdk.FS.writeFile("/input.mp4", bytes);
const reader = new sdk.VideoReader("/input.mp4");
try {
    const frame = reader.read();  // null at EOF, otherwise an owned RGB Uint8Array in frame.rgb
    reader.seek(0);
} finally {
    reader.delete();
    sdk.FS.unlink("/input.mp4");
}
```

Keep the generated .wasm and .mjs together. The Python wheel does not
distribute FFmpeg binaries.

### Testing and distributing the JavaScript package

The `wasm-distributions` CI artifact contains a single ES module package for
Node and browsers, a corresponding source archive and checksums. Tagged
releases attach these files to GitHub. Install the downloaded tarball with
`npm install ./kmatzen-intercut-VERSION.tgz`. See the
[package guide](../wasm/README.md) for browser setup and relinking.

To build locally, keep the Emscripten environment and `FFMPEG_SRC` from
the build step active. Use a clean FFmpeg source tree matching the static
libraries. With Node 22, npm, TypeScript and Chrome on PATH, run

```sh
bash wasm/package.sh
bash wasm/test-rebuild.sh build/wasm/dist/*.tar.gz
bash wasm/test-package.sh build/wasm/dist/*.tgz
```

The rebuild check compares both runtime files byte for byte.
Set `CHROME_BIN` to a Chromium executable if needed. The package test installs
the tarball offline outside the checkout and checks the same RGB pixels,
timestamps, EOF, retained frame and seek in Node, Chrome and a browser worker.
CI requires the TypeScript consumer check. Locally it runs when `tsc` is on PATH.

## Framewright compatibility example

The [test fixture](../tests/framewright_compat/framewright.py) translates
Framewright-style open/read/write calls, BGR channel order, mutable HDR metadata
and boolean status conventions to the SDK. It is not installed by the wheel.
It currently supports a subset of codec options and video-only local files.
It does not change the upstream library.

Linux CI checks out [Framewright at 2a623f1](https://github.com/kmatzen/framewright/tree/2a623f10ecf72f48f8aee8fde4cd66eb0271f498)
and runs its unmodified Python binding tests against this fixture. To reproduce
with a trusted checkout, install NumPy and pytest and use an FFmpeg build with
libx264, libx265 and zscale.

```sh
bash tests/check_framewright.sh ../framewright
FRAMEWRIGHT_ASSETS=../framewright/test_assets python -m pytest -q tests/test_video.py
```

The second command also checks the five upstream color patches.
