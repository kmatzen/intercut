# Running FFmpeg pipelines in C

Intercut can run a structured graph inside your process. Load a
[pipeline](../ir/README.md#native-execution) with `ffir_parse_file`, check
it with `ffir_validate`, then call `ffir_run_libav` and inspect the receipt.
The [two-pass GIF program](../examples/gif/gif_passes.c) shows the full
lifecycle. It runs two explicit plans and checks each result.

The [executor](../c/ffir_exec.c) connects decoded streams to libavfilter
and routes the results to encoders and muxers. It resolves filter and codec
names against the linked FFmpeg libraries. This lets a new software filter
work through the existing graph representation when its options, formats
and pads fit the executor.

The FFmpeg executable also selects streams, interprets command-line
options and makes synchronization decisions. Use the CLI backend for raw
arguments, automatic two-pass encoding, or edits that depend on those
defaults. The C library never starts the executable as a fallback.

## Mapping outputs

- Map an input stream to several destinations directly. To send a filtered
  stream to two destinations, use `split` for video or `asplit` for audio
  and map each resulting pad once.
- The native executor allocates input, output and stream state from the
  plan and probed media. File descriptors, memory and codec resources
  still limit how many destinations can run together.
- A run supports up to 32 graphs including implicit format conversions,
  32 external input and 32 external output pads per graph, and eight
  bitstream filters per copied stream. Exceeding these limits fails the
  run. Encoded streams cannot request native bitstream filtering.
- With `on_exists: "fail"` and no overwrite override, a pre-existing
  destination stops the run before any output is opened. Once writing
  begins, an I/O or encoding failure can leave partial files. Always
  check `receipt.ok` and `receipt.error`.

## Comparison with the FFmpeg executable

Run the [filter probe](../tools/probe_native_filters.py) in a development
checkout with matching FFmpeg libraries and command-line tools.

```sh
python tools/probe_native_filters.py
```

The probe generates two seconds of 24 fps test video and 48 kHz sine
audio in both Matroska and NUT. For each input it runs 40 video filters
and 24 audio filters individually, once through the C worker and once
through the FFmpeg executable. Both write Matroska with an explicitly
mapped FFV1 or PCM stream. It compares decoded bytes, codec, pixel or
sample format, dimensions or audio rate and channel count, and packet
PTS, DTS and durations in rational seconds.

On Debian with FFmpeg 7.1.5 the results were as follows.

| Input | Cases run | Identical decoded media | All measured fields matched |
| --- | ---: | ---: | ---: |
| Matroska video | 40 | 40 | 36 |
| Matroska audio | 24 | 22 | 18 |
| NUT video | 40 | 40 | 37 |
| NUT audio | 24 | 24 | 24 |

Only `afade` and `atrim` on Matroska changed decoded samples. The
Matroska cases for `tpad`, `afftdn`, `aresample`, `asetrate` and
`areverse` differed in packet PTS and DTS. With both inputs, `setpts`,
`tile` and `framerate` differed only in reported packet durations.
The probe prints each discrepancy and exits nonzero if a case fails to
run. A successful exit alone says nothing about timing parity.

These are selected software filters on one build. The FFmpeg libraries
registered 555 filters on that machine. This experiment makes no estimate
for the remaining filters, hardware paths or arbitrary combinations.
The [conformance suite](../tools/check_c_backend.py) separately tests a
multi-input montage, simultaneous outputs and stream copy.

## Where to extend the C backend

1. **Preserve time across input clocks.** The Matroska fixture uses
   millisecond ticks for 48 kHz audio. The NUT fixture uses sample ticks.
   Compare filter inputs and outputs on both clocks, including streams
   with gaps and nonzero offsets. Resetting every stream to start at zero
   would hide real timing differences.
2. **Resolve mappings before opening codecs.** Distinguish stream
   selections from per-media encoder settings when importing CLI commands.
   Check stream count, order and codec against the reference render.
3. **Check option consumption.** Use the [build inventory](../tools/av_probe.c)
   to discover available components. Report unconsumed demuxer, encoder
   and muxer options with their scope and name. A component being installed
   only establishes that it can be looked up.

These changes can use the public libav* interfaces and the existing
pipeline format. They need no new core dependencies.
