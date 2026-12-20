# Preview a multitrack edit

```sh
intercut timeline examples/montage.ff -o timeline.svg
intercut timeline examples/pip_grid.ff --format json
intercut timeline examples/animated.ff --at 1.5 -o animated.html
```

The first command works without media files. The second shows both outputs
of the mosaic on separate tracks. The third opens the animated inset at
its midpoint when you view `animated.html` in a browser. Choose a new output
filename for each export.

![The Sun, TESS and Earth overlap above one soundtrack. Pink bars mark two transitions and the audio fades.](images/timeline.svg)

Blue bars show video contributions and green bars show audio. Read the output
time above the bars and the source range under each filename. For example,
the second clip starts at 0.5 seconds in its file and at 1.5 seconds in the edit.

To reproduce this preview, [prepare the NASA clips and music](space.md), then run

```sh
intercut timeline examples/montage.ff --previews -o montage.html \
  --set first=build/space/sun.mkv --set second=build/space/pass.mkv \
  --set third=build/space/globe.mkv --set music=build/space/music.wav \
  --set out=build/space/montage.mp4
```

`--previews` enables probing and uses FFmpeg to embed source thumbnails and
waveforms in SVG or HTML. These show source content before filters. Very narrow
or unbounded intervals omit images. Waveforms cover clips up to 60 seconds.
Use trusted local files and review embedded media before sharing an export.

## Track identity and time

`in0:a:1` means the second audio stream of the first input, even if that file
also contains video. In a .ff program, `src.stream("audio", 1)` selects that
track. Use `src.a` or `src.v` for the first track of each kind. Output
ordinals restart for each file and media type.

Run the [multitrack recipe](../examples/README.md#reorder-audio-tracks) once
from the checkout to generate a source, a plan and a rendered file. Skip the
first line if you already ran the quick start.

```sh
python -m examples.multitrack
intercut timeline --ir build/multitrack/plan.json --probe-inputs --at 0.25 --format json
intercut timeline --ir build/multitrack/plan.json --probe-inputs --at 0.50 --format json
```

At 0.25 s the first output audio track has no active clips. At 0.50 s
it reads input audio 1 at `source_time` **1/2**. Only **1/8** of a second
has elapsed in that clip (`clip_time`) because its first sample arrived at
**3/8**. Omitting `--probe-inputs` would hide that initial gap.

Here is how to build the same mapping in Python. Both tracks keep their
offsets relative to the video. The codec settings follow the new order.

```python
import intercut as ff

graph = ff.Graph()
src = graph.input("build/multitrack/tracks.mkv")
graph.output(
    "build/multitrack/alternate.mkv", video=src.video, video_codec="ffv1",
    streams=[
        (src.stream("audio", 1), {"codec": "pcm_s16le"}),
        (src.audio, {"codec": "flac"}),
    ],
)
job = graph.to_pipeline()
timeline = job.to_timeline(probe_inputs=True)
for track in timeline.tracks:
    print(track.output, track.media, track.index, track.start, track.end, track.warning)
svg = timeline.to_svg(previews=True)
```

Python uses `Fraction` seconds. JSON uses rational strings such as `"3/8"`
for 375 ms and `null` for unknown bounds. Intervals include their start
and exclude their end. Each clip retains its source index, path, source
range, output range and playback rate.

- Probing uses each track's own time base and the shared file origin. A
  delayed track stays delayed. Without probing, inputs start at zero before
  explicit offsets and requested ranges are assumed available.
- `trim` and `atrim` keep timestamps. A .ff slice also resets the selected
  timestamps to zero. To preserve a delayed start use Python
  `stream.trim(start=0, end=2, reset_pts=False)`. Resetting video and audio
  independently removes any initial gap between their first samples.
- Paired concatenation advances all lanes by the longest stream in each
  non-final segment. Silence added to short audio has no source bar.
  The last segment can end at different times on each track.
- `xfade` offsets are relative to the assembled edit. Audio and video
  fades have separate markers. Simple PTS scaling and `atempo` change the
  source range consumed per second. For a delayed contribution to `amix`,
  use `adelay` with `all=1` to insert silence before mixing.

See [overlay policies](sync.md) to choose which input controls the end
of a composition and check the actual presentation clock after rendering.

## Limits

This is an edit plan. Frame rounding, encoder delay, repeated frames,
stream-copy keyframes and muxer timestamp shifts can affect the rendered
file. Check actual timestamps with `ffprobe -show_frames` when exact sync
matters. Inspect track warnings for unsupported filters, unresolved maps or
unknown boundaries. A missing duration stays unknown unless a trim or other
explicit bound supplies one. Use explicit stream maps for imported commands.

## Inspect a composition in the terminal

```sh
intercut timeline examples/montage.ff --format ascii --width 72 --at 7/4
intercut timeline examples/pip_grid.ff --expand --width 100 --at 1
intercut timeline examples/animated.ff --width 80 --at 1.5
```

With no output path the CLI prints text. Use `--format ascii` for logs and
`--width` for a fixed ruler. Each row uses the same output clock. A vertical
line marks the playhead. A question mark indicates an unknown boundary.

In the [montage diagram](../README.md#preview-an-edit), `--at 7/4` and
`--at 1.75` select the same instant. The bars round to whole columns
and very short clips occupy at least one column. Source times use the
exact query time. Clips include their start and exclude their end, so
the opening shot contributes at `1.999999` seconds and drops out at `2`.
Use `--format json --at 2` to check that boundary in a script.

Expand the grid to follow each input through `xstack`, the overlay and
concatenation. Brackets identify a filter's zero-based input port.
For example, `xstack[2]` is the third tile. A reused source appears on
each branch where it contributes. The HD and preview outputs have
separate tracks because their final transforms differ.

## Animate a layer

[animated.ff](../examples/animated.ff) moves an inset horizontally while its
opacity rises and falls. The following preview uses the public-domain
[NASA footage](space.md) from the montage.

![Earth with an inset showing TESS moving across the top and fading out](images/animated.webp)

![The orange opacity and x curves share a playhead at 1.5 seconds](images/animated.svg)

```ff
alpha = keyframes([(0s, 0), (0.5s, 1), (2.5s, 1), (3s, 0)], easing: "ease_in_out")
slide = keyframes([(0s, 16), (1.5s, 432), (3s, 16)], easing: "ease_in_out")
small = b.v[0s..3s] |> scale(192, 108) |> opacity(alpha)
overlay(background, small, x: slide, y: 16) -> $out { h264(crf: 18) }
```

Key times are local presentation seconds at the filter. Times must increase
strictly. The first and last values hold beyond the keys. Opacity multiplies
the existing alpha by a value from zero to one. Overlay positions are
pixels in the composition. FFmpeg can round positions to chroma boundaries.
Use `hold`, `linear`, `ease_in`, `ease_out`, `ease_in_out` or `cubic`.
Cubic Bézier uses control points (1/3, a) and (2/3, b) in normalized
segment coordinates. Set `controls: [0.15, 0.8]` for a and b.

```python
import intercut as ff

g = ff.Graph()
earth = g.input("build/space/globe.mkv").video.scale(640, 360)
satellite = g.input("build/space/pass.mkv").video.scale(192, 108)
slide = ff.Keyframes([(0, 16), (1.5, 432), (3, 16)], easing="ease_in_out")
alpha = ff.Keyframes([(0, 0), (0.5, 1), (2.5, 1), (3, 0)], easing="ease_in_out")
g.output("animated.mp4", video=earth.overlay(satellite.opacity(alpha), x=slide, y=16))
job = g.to_pipeline()
print(job.to_timeline().to_text(expanded=True, at="3/2"))
```

## Scrub and compare intermediate frames

For an offline preview, use the clips generated by the
[offline montage](../examples/README.md#cut-a-highlight-montage).

```sh
intercut timeline examples/animated.ff --set base=build/montage/first.mkv \
  --set inset=build/montage/second.mkv --previews --frame n8 --at 1.5 -o inset.html
```

For the NASA version, [prepare the source clips](space.md), then run
the following commands from the repository root. Use `--expand` to find
current node IDs if the graph changes.

```sh
intercut timeline examples/animated.ff --set base=build/space/globe.mkv \
  --set inset=build/space/pass.mkv --previews --frame n8 --at 1.5 -o review.html
intercut timeline examples/animated.ff --set base=build/space/globe.mkv \
  --set inset=build/space/pass.mkv --frame n5 --at 1.5 -o scaled.png
```

Open the standalone HTML file and click the ruler or drag the slider.
Expand a track to inspect the active filters and their local clocks.
The embedded frame is a fixed reference at the chosen instant. Scrubbing
updates the playhead and values without decoding new frames. Omit
`--frame` for an inspector without a pinned image.

After [making the second camera clip](../examples/README.md#build-a-mosaic),
compare the stacked tiles before the inset with the composite after the inset.

```sh
for node in n21 n24; do
  intercut timeline examples/pip_grid.ff --set in=build/space/montage.mp4 \
    --set cam=build/space/camera.mp4 --frame "$node" --at 1 -o "$node.png"
done
```

Frame inspection evaluates the selected branch of one trusted local
graph. It needs a unique active video time for the node and chooses the
first frame at or after that time. It can decode preceding frames for
stateful filters. It never runs the production output specifications.

## Query and edit by ID

```sh
intercut timeline examples/montage.ff --at 3.25 --format json
intercut timeline examples/animated.ff --key n8.x=1.5:240 --save-ir changed.json
intercut timeline --ir changed.json --at 1.5 --format json
```

At 3.25 seconds, the montage is wiping from the second source at 2.25
seconds to the third at 1 second. Each contribution reports elapsed time
in the visible clip, source time and the local clock at each filter.
A reverse filter maps to descending source boundaries, so its first
instant corresponds to the original exclusive end. Use a frame preview
to check discrete frame selection.

The edit targets an existing animated property and inserts or replaces
a key at a **local** time. Repeat `--key` for additional changes. The CLI
validates the resulting pipeline and requires a new IR path. The source
file stays unchanged. Node IDs belong to one compiled pipeline. Read
them again after structural changes.

```python
import intercut as ff

job = ff.from_file("examples/animated.ff", params={
    "base": "build/space/globe.mkv", "inset": "build/space/pass.mkv"
})
edited = job.with_keyframe("n8.x", "3/2", 240)
print(edited.to_timeline().at("3/2"))
png_bytes = edited.preview_frame("n8", "3/2")
```
