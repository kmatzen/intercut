# Keep an overlay on the base clock

In [primary.ff](../examples/primary.ff), a 24 fps video supplies 48 frame
times over two seconds. A 30 fps inset supplies 60. At each base timestamp
Intercut selects the most recent inset frame whose presentation time is
no later than that timestamp. In this example both start at zero.

```text
Base frame       0     1     2     3     4     5    …    47   │ end
Time in 1/120 s  0     5    10    15    20    25    …   235   │ 240
Inset frame      0     1     2     3     5     6    …    58   │
```

Inset frame 59 arrives at tick 236. There is no base frame then, so it
does not create another output frame. Reversing the two rates may require
showing one inset frame more than once.

## Run it

From the checkout, create a fresh pair of clips with the
[agent benchmark generator](../benchmarks/agents/README.md). Only the
video is mapped by this example.

```sh
python -m benchmarks.agents prepare build/primary
dir=build/primary/sample/intercut
intercut run examples/primary.ff --probe-inputs --no-overwrite \
  --set base="$dir/base.nut" --set inset="$dir/inset.nut" --workdir "$dir"
intercut verify "$dir/mix.nut" --frames 48 --duration 2 \
  --reference "$dir/base.nut" --timestamps --json
```

The result should report `ok: true`, 48 frames and a duration of 2 seconds.
Try `--frames 49` to see the `frame_count` diagnostic and exit status 1.

The Python version also copies the second audio track. Run this after
generating the inputs above.

```python
from pathlib import Path
import intercut as ff

folder = Path("build/primary/sample/intercut").resolve()
graph = ff.Graph()
base = graph.input(folder / "base.nut")
inset = graph.input(folder / "inset.nut")
picture = base.video.overlay(inset.video, x="W-w-8", y="H-h-8", sync="primary")
target = folder / "with-audio.nut"
graph.output(target, video=picture, video_codec="ffv1",
             audio=base.stream("audio", 1), audio_codec="copy")
graph.to_pipeline().run(probe_inputs=True, overwrite=False, raise_on_error=True)
ff.assert_output(target, frames=48, duration=2, av_offset=0,
                 reference=folder / "base.nut", timestamps=True)
```

## Choose an overlay policy

Use `sync="primary"` in Python or `sync: "primary"` in the `.ff`
`overlay()` function. The base is visible alone before the inset starts.

| Policy | After the inset ends | Video boundary |
| --- | --- | --- |
| `primary` | Hold the last inset frame | One frame per base PTS |
| `pass` | Pass the base through alone | End with the base |
| `shortest` | Stop compositing | First EOF, which may drop a final base frame even on equal-duration clips |
| Omitted | FFmpeg defaults or explicit raw framesync options | A repeated base frame is possible |

These policies set the overlay's framesync controls. Combining a policy
with `shortest`, `repeatlast`, `ts_sync_mode` or `eof_action` on the same
filter is an error. The `//` operator retains FFmpeg defaults. Audio is
mapped independently. Output-level `shortest` can still truncate a render.

For `primary`, a second branch samples the composite on the original base
clock in a single render. This costs an additional blend but avoids a
preliminary frame-count scan. The [timeline](timeline.md) shows the
composite once and marks the hold interval when its bounds are known.
The CLI requests the filter time base and timestamp passthrough on affected
video outputs. The native encoder uses the filter sink clock. Use finite
inputs. The native worker can continue reading a longer inset to EOF.

These guarantees apply to the overlay's input timestamps. Input origin
normalization can differ between the FFmpeg CLI and libav. Align or offset
the streams explicitly when their start times matter. Subsequent filters
such as `fps`, encoder restrictions and coarse container time bases can
change the saved timestamps. Test the actual output.

## Preserve irregular timestamps through a filter

For a newly built Python graph or `.ff` edit, the CLI backend uses
`-enc_time_base:v filter` and `-fps_mode:v passthrough` on filtered video
tracks. This keeps the filter's own presentation clock, including when
a frame-rate estimate would round the final timestamp. Passthrough alone
can still lose precision. An explicit `fps` filter selects a new clock.

Direct maps, stream copies, audio and imported commands retain their
existing behavior. An explicit output rate or clock takes precedence.
The MPEG-1, MPEG-2 and MPEG-4 Part 2 encoders keep their default clock
because they restrict supported time bases. Existing saved plans keep
their original options. Recompile the source to get the new defaults.
Check the final container's precision with `verify --reference`.

## Check a saved video

`verify_output` returns a report with `.ok`, `.actual`, `.errors` and
`.to_dict()`. `assert_output` raises `VerificationError` on a mismatch,
with the same report available as `.report`. Verification reads through
the media with ffprobe, so budget for decoding. A bare `intercut verify FILE`
requires at least one decoded video frame.

| CLI option | Python argument | Assertion |
| --- | --- | --- |
| `--frames` | `frames` | Exact decoded video frame count |
| `--duration` | `duration` | Last video PTS plus last frame duration minus first video PTS |
| `--av-offset` | `av_offset` | First audio PTS minus first video PTS, positive for delayed audio |
| `--reference FILE` | `reference` | Same number of video frames and same absolute PTS at every position |
| `--timestamps` | `timestamps=True` | Strictly increasing decoded PTS and separately increasing packet DTS for each A/V stream |

Use `--video-stream` and `--audio-stream` (`video_stream` and `audio_stream`)
to select zero-based ordinals within each media type. Reference uses the
same video ordinal in both files. Seconds accept decimals or rational
strings. The inclusive `--tolerance` (`tolerance`) defaults to zero and
applies to duration, offset and reference times. For example, allow
`1/1000` for one millisecond. Use `--av-offset=-1/8` for an audio lead.

Negative initial DTS and reordered packet PTS can be valid with B-frames.
The strict timestamp check fails on missing or repeated timestamps even
when a player can cope. Missing frame duration fails an explicit duration
check. The verifier never estimates duration from average frame rate.
These assertions check clocks, not pixel or audio content. The benchmark
also compares decoded planes and samples.

With `--json`, read `errors` for the location, expected and actual values
and a repair hint. Verification returns 0 on success, 1 for an unreadable
file or failed assertion and 2 for invalid arguments. For problems detected
before rendering, see [pipeline diagnostics](diagnostics.md).

### When the last packet does not decode

On Debian FFmpeg 7.1.5, resetting timestamps with `setpts=PTS-STARTPTS`
on a 24 fps Matroska input with a millisecond clock can produce a
libx264 MP4 with 72 packets and only 71 decoded pictures. The MP4
playback interval ends at the last picture's PTS. The same result occurs
with [direct FFmpeg commands in #72](https://github.com/kmatzen/intercut/issues/72).

Intercut leaves FFmpeg's packet durations and timestamps intact. For a
render expected to keep all 72 pictures, run
`intercut verify onlyset.mp4 --frames 72 --duration 3 --json`.
The check fails if a picture is missing or the duration cannot be verified.
Use `--reference` when both files should have identical absolute video PTS.
