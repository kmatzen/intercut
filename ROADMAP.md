# Intercut roadmap

The acceptance target is a Framewright reader and writer that use the public
SDK for media operations. Framewright owns OpenCV integration, including cv::Mat wrappers,
BGR conventions and view lifetimes. The SDK exposes pixel formats, dimensions,
strides, timestamps and retained storage. It owns decoding, conversion, encoding
and validation. The existing pipeline IR remains the serializable job format.

## Scope

Intercut's job is to turn a media description into a reproducible FFmpeg
pipeline. Each command should do one part well. Keep inspection separate
from execution, make results usable by the next command, and keep
diagnostics off machine-readable output.

The [terminal inspector](docs/tui.md) is an optional client of the same API.
Every change it makes to a plan should be reproducible from a shell without
opening a terminal UI. Keep source authoring in the user's editor. Project
management, playback and job scheduling belong in separate tools that
consume ordinary files or call the SDK.

## v0.5.0 · Inspect, edit and verify

[Track the release and deferred work in #46](https://github.com/kmatzen/intercut/issues/46).
The first three items extend the terminal inspector. Audio visualization
and decoded-content assertions are follow-ups.

| Issue | Acceptance check |
| --- | --- |
| [#47 Composited previews](https://github.com/kmatzen/intercut/issues/47) | Compare a dissolve, wipe and animated overlay with independently rendered frames. |
| [#48 Frame navigation](https://github.com/kmatzen/intercut/issues/48) | Step both directions through variable presentation times and compare with sequential decoding. |
| [#49 Persistent edits](https://github.com/kmatzen/intercut/issues/49) | Undo and redo overrides, then replay them from a shell without changing the source. |
| [#50 Audio visualization](https://github.com/kmatzen/intercut/issues/50) | Align waveforms, levels and playhead for delayed tracks and fades. |
| [#51 Content assertions](https://github.com/kmatzen/intercut/issues/51) | Detect incorrect pictures and audio even when timestamps match. |

## SDK workstreams

The version numbers below are historical planning targets. A working subset does not
mean a milestone has shipped. See [session examples and limitations](docs/video.md).

| Target | Available in this branch | Remaining acceptance criteria |
| --- | --- | --- |
| 0.2 · Sessions | Persistent video reader and constant-rate writer, C ABI, retained frames, borrowed planes, packed bytes and optional NumPy copies, incremental pipeline output | Integrate shared decoder and encoder internals with the graph executor, add cancellation of blocked input, and package native binaries for supported platforms |
| 0.3 · Timing and color | Presentation-order decoding, exact frame access, optional persistent timestamp index, verified keyframe seeks, nearest and exact time selection, packed 8/16-bit output, matrix and range overrides, decoded signal provenance, midstream format tests and a [long-GOP benchmark](docs/video.md#reproduce-the-long-gop-benchmark) | Initial acceptance checks implemented. Track seek performance and real-world color changes across FFmpeg versions |
| 0.4 · HDR and precision | RGB FFV1 and lossless libx264rgb, PQ and HLG decoding to linear light, sRGB preview, HEVC Main10 PQ output with static mastering and content-light metadata readback, [preview curves, ordered dithering and dynamic HDR diagnostics](docs/video.md#hdr-previews-and-precision), PQ and HLG reference charts | Validate dynamic HDR detection on Dolby Vision and HDR Vivid source material |
| 0.5 · Application processing | [Named application nodes](docs/video.md#application-pipelines) in IR and .ff, runtime bindings, synchronous fan-out, [native RGB24 edits before encoding](docs/video.md#editing-video-before-native-encoding), worker cancellation, VFR and delayed audio checks on branched jobs | Extend native edits to higher precision and multiple encoded outputs |
| 0.6 · Bindings | [Relocatable CMake package](docs/video.md#native-consumers), C++ consumer tests, Python conformance tests, [typed Node and browser package](docs/video.md#testing-and-distributing-the-javascript-package), Chrome and module worker tests | Verify additional browser engines and expand codec coverage |
| 0.7 · Devices | [Device selection and transfers](docs/video.md#devices-and-transfers) in C, C++ and Python, retained hardware frames, explicit download, Vulkan and VideoToolbox uploads, isolated CPU and [CUDA DLPack](docs/video.md#cuda-dlpack) exports, fused RGB24 conversion, single-plane and batched native CUDA exports, [offline CUDA compilation and opt-in PyTorch and Main10 tests](docs/video.md#checking-cuda-exports) and a [latency benchmark](benchmarks/cuda_dlpack.py) | Verify CUDA synchronization and ownership on physical GPUs, publish transfer measurements and evaluate other backends |

## Reliable renders and agent evaluation

| Issue | Acceptance check |
| --- | --- |
| [#35 Overlay timing](https://github.com/kmatzen/intercut/issues/35) | [Primary-clock overlays](docs/sync.md) preserve base frames in both rate directions and with a delayed inset. |
| [#36 Output assertions](https://github.com/kmatzen/intercut/issues/36) | The [verifier](docs/sync.md#check-a-saved-video) detects shifted presentation times, missing frames and audio offsets. |
| [#37 Diagnostics](https://github.com/kmatzen/intercut/issues/37) | [JSON reports](docs/diagnostics.md) identify the failing input or option and a possible repair. |
| [#38 Agent trials](https://github.com/kmatzen/intercut/issues/38) | CI replays [trusted solutions](benchmarks/agents/README.md). Keep live agent sessions separate and score unseen inputs. |
| [#39 Release](https://github.com/kmatzen/intercut/issues/39) | Verify the [v0.4.0 distributions](docs/releases.md) and update the Homebrew tap. |
| [#40 Licensing](https://github.com/kmatzen/intercut/issues/40) | Each distribution carries the [project license](docs/licensing.md) and retains applicable third-party notices. |

## Async execution

[Roadmap #31](https://github.com/kmatzen/intercut/issues/31) tracks opt-in
adapters for existing pipelines and video sessions. The edit clock remains
independent of wall time. [Run the async examples](docs/async.md) from a
checkout to try a render, a frame transform or the interactive scrubber.

| Work | API and acceptance check |
| --- | --- |
| [Python jobs #26](https://github.com/kmatzen/intercut/issues/26) | `Pipeline.run_async` keeps validation off the event loop, delivers progress in order and reaps cancelled subprocesses. |
| [Browser and Node workers #27](https://github.com/kmatzen/intercut/issues/27) | A typed `AsyncVideoReader` owns one decoder per worker. Rapid `readAt` requests supersede stale previews. |
| [Interruption #28](https://github.com/kmatzen/intercut/issues/28) | C callers can interrupt supported input operations. The CLI streams progress and reports cancellation with `--jsonl`. |
| [Frame prefetch #29](https://github.com/kmatzen/intercut/issues/29) | An async iterator limits read-ahead, preserves timestamps and releases the decoder on early exit. |
| [Batch scheduling #30](https://github.com/kmatzen/intercut/issues/30) | `run_batch` bounds independent renders, keeps passes sequential and cancels siblings on failure. |

## Release gates

1. Compare random reads with sequential decoding, including B-frames, VFR,
   nonzero timestamps, missing metadata and unknown frame counts. Report
   unavailable precision explicitly. Never infer an exact frame number from average FPS.
2. Keep retained frames readable after seeks and close. Exercise padded rows,
   strided arrays, early termination, repeated close and encoder drain under
   sanitizers. Measure peak memory on long inputs independently of duration.
3. Preserve pixel values for RGB lossless profiles. Check PQ and HLG against
   published transfer curves, inspect encoded tags and side data, and test
   channel order and range with known patterns.
4. Keep OpenCV entirely downstream. Load libav lazily in Python. Test source,
   installed wheel, C and C++ consumers. Run the existing pipeline and byte
   identity gates alongside session tests.
5. In the Framewright repository, port incrementally. Start with FFV1 round trips, then seek,
   HDR and OpenCV reference lifetime tests. Retain the existing backend until
   the same corpus passes both implementations. Track copies and throughput
   as well as correctness.
