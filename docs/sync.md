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
Use [picture and sound checks](#check-pictures-and-sound) when the clocks
can match even though the wrong image or soundtrack made it into the file.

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

## Check pictures and sound

Here is a failure you can reproduce in an empty directory. Both videos
have four frames and the same soundtrack. The expected picture includes
a white square. The candidate is missing it.

```sh
ffmpeg -v error -n -f lavfi -i color=black:s=64x48:r=4:d=1 \
  -f lavfi -i sine=r=8000:d=1 -c:v ffv1 -c:a pcm_s16le base.nut
ffmpeg -v error -n -i base.nut -vf drawbox=x=32:y=16:w=16:h=16:color=white:t=fill \
  -c:v ffv1 -c:a copy marked.nut

intercut verify base.nut --reference marked.nut --timestamps
intercut verify base.nut --reference marked.nut --layout video,audio \
  --pixel-frame 2 --region 32 16 16 16 --samples --audio-channel 0 \
  --audio-interval 0 1/2 --max-audio-drift 0 --json
```

The timing check passes. The second command exits with status 1. In
`errors[0]`, `location` is `output.v:0.frame[2].pixel[32,16].r`. At
`time` **1/2**, the red channel was **0** and the expected value was
**255**. The first 4,000 audio samples matched. Try `--region 0 0 16 16`
to check an unchanged part of the frame.

```python
import intercut as ff

report = ff.verify_output(
    "base.nut", reference="marked.nut", layout=["video", "audio"],
    pixel_frames=[2], region=(32, 16, 16, 16),
    samples=True, audio_channel=0, audio_interval=(0, "1/2"), max_audio_drift=0,
)
print(report.errors[0])
ff.assert_output("base.nut", reference="marked.nut", pixel_frames=[2], region=(0, 0, 16, 16))
```

| CLI option | Python argument | What it checks |
| --- | --- | --- |
| `--layout video,audio` | `layout=["video", "audio"]` | Exact stream types in file order, including any extra streams. Used alone, reads metadata only. |
| `--pixel-frame N` | `pixel_frames=[N]` | Compare the selected zero-based picture against the same index in the reference. Repeat for multiple frames. |
| `--region X Y W H` | `region=(x, y, w, h)` | Limit the comparison to a rectangle measured from the top left. |
| `--pixel-tolerance N` | `pixel_tolerance=N` | Maximum absolute difference in each 8-bit RGB channel, from 0 to 255. |
| `--samples` | `samples=True` | Compare decoded audio with the same stream ordinal in the reference. |
| `--silence` | `silence=True` | Compare audio samples to zero without a reference. |
| `--audio-channel N` | `audio_channel=N` | Check channel N, counting from zero. The default checks all channels. |
| `--audio-interval START END` | `audio_interval=(start, end)` | Select seconds from the first sample, including start and excluding end. The default covers the entire track. |
| `--sample-tolerance LEVEL` | `sample_tolerance=level` | Maximum absolute sample difference, from 0 to 1 in units of full scale. |
| `--max-audio-drift SECONDS` | `max_audio_drift=seconds` | Bound the difference between audio frame PTS and the running sample clock. |

### Choosing comparisons

Use zero tolerance (the default) for exact equality in the decoded formats.
For lossy output, choose limits using a known good encode. For example,
`--pixel-tolerance 3 --sample-tolerance 0.001` permits a difference of
three RGB levels and one thousandth of full scale. Each limit is inclusive.
A single value over the limit fails the check. `--tolerance` still controls
timing independently.

- **Picture** checks use presentation order and require a constant frame
  size and pixel format within each file. Both rasters must have the same
  dimensions. FFmpeg converts to RGB24 before cropping, without automatic
  rotation. This tests 8-bit RGB values and leaves alpha, HDR precision and
  native plane identity outside the comparison. The reference still checks
  the full video PTS sequence even for a single selected picture.
- **Audio** checks use normalized floating-point PCM at the original rate.
  Both files must have the same sample rate and channel count. Sample zero
  aligns with sample zero. Use `--av-offset` separately to assert the start
  delay. Both files must cover the requested interval, or have equal sample
  counts for a whole-track comparison. Audio-only files work with these
  checks. Use `--audio-stream` to select a different track.
- **Drift** uses the absolute difference between each overlapping audio
  frame's PTS and the first PTS plus preceding sample count divided by
  sample rate. This detects gaps and overlaps even when the first PTS
  is correct. Allow for the container time base, for example `1/1000` for
  millisecond rounding. Drift measures the stream clock across all channels.

Pixel and PCM comparisons start additional FFmpeg decoders only when
requested. They stream from the beginning so frame indices and sample
offsets work with irregular timestamps. A late selection can take time.
