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

## Audio timing

The decoder keeps a sample clock for each audio stream. Matroska can use
millisecond ticks, while a 48 kHz audio sample lasts just 1/48000 second.
Rounding each frame independently can shift a trim boundary. Intercut
uses FFmpeg's `av_rescale_delta` to reconcile each timestamp with the
previous frame's sample count before sending it to filters or encoders.
The same calculation applies to delayed frames at decoder flush.

This preserves a delayed start and gaps in the recording. If a frame has
no PTS, the decoder tries its best-effort timestamp, then continues from
the preceding sample or uses the shifted stream start for the first frame.
Stream copy keeps the packet clock and the requested input offset.

For an imported command such as `-map 0:a:0 -ac 1 -ar 16000 -c:a pcm_s16le`,
Intercut translates the channel count into FFmpeg's default layout for
that count (mono here). The native backend resamples the audio and uses
the output sample rate for the encoder clock. This also works when the
map selects a labelled audio pad. Exporting the command keeps `-ac 1`.

## Mapping outputs

Explicit maps run in the order they were written. For example, in a
command imported with `from_cli`, the following maps put a specific
audio track first, followed by a filtered picture and another audio track.

```text
-filter_complex "[0:v]hflip[flip]" -map 1:a:1 -map "[flip]" -map 0:2 -c:v ffv1 -c:a pcm_s16le
```

`1:a:1` selects the second audio track in input 1. `0:2` selects the
third stream of any type in input 0. Both indices start at zero.
The two codec flags configure the selected tracks. In JSON,
`map_index` orders direct selectors and graph pads together.

- `-map 1` selects all streams from the second input. `-map 1:a` selects
  all its audio streams. `-map -1:a` removes matching tracks already
  selected. Later maps can add them back or repeat an earlier selection.
- For different codecs on tracks of the same type, use individual
  [Graph output streams](../examples/multitrack.py). Imported ordinal
  codec overrides such as `-c:a:1` stay in the CLI argument list and
  require the CLI backend.
- Use labelled graph pads when combining filters with explicit maps.
  The native executor rejects separate sync operands, program and
  metadata selectors, and explicit maps combined with `-vf` or `-af`.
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

## Checking FFmpeg options

`ffir check plan.json` checks the map structure, declared format names
and options it can resolve on temporary muxer, encoder and bitstream
filter contexts. It never opens the media. `--no-libav` skips these
FFmpeg checks. In C, the equivalent calls use `ffir_validate` with
`check_libav` set to 1 or 0.

At run time the executor resolves selectors against the actual input.
It checks which demuxer and protocol options FFmpeg consumed, applies
output options to the selected components and rejects encoder options
on a copied stream. Errors identify the scope and option key. For
example, `movflags` belongs in the output's `options`, while `preset`
belongs in a video encoder's `options`. Some settings depend on input
media or can fail only when a codec opens or a muxer writes its header.
Use the [build inventory](../tools/av_probe.c) to inspect the options
available on a particular installation.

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
| Matroska audio | 24 | 24 | 24 |
| NUT video | 40 | 40 | 37 |
| NUT audio | 24 | 24 | 24 |

All 128 comparisons matched decoded bytes. The sample clock resolved
all six previous Matroska audio differences, including the sample
mismatches for `afade` and `atrim`. For video, the Matroska `tpad` case
differed in PTS and DTS. With both inputs, `setpts`, `tile` and
`framerate` differed only in reported packet durations.

The probe prints each discrepancy and exits nonzero if a case fails to
run. A successful exit alone says nothing about timing parity.

These are selected software filters on one build. The FFmpeg libraries
registered 555 filters on that machine. This experiment makes no estimate
for the remaining filters, hardware paths or arbitrary combinations.
The [conformance suite](../tools/check_c_backend.py) separately tests a
multi-input montage, simultaneous outputs and stream copy.
The [audio tests](../tests/test_native_audio_clock.py) exercise AAC
priming, nonzero offsets, gaps and multiple output routes. The
[mapping tests](../tests/test_native_mapping.py) compare ordered codecs
and per-stream hashes. The [option tests](../tests/test_native_options.py)
also check that invalid settings leave existing destinations intact.
