# Preview a multitrack edit

```sh
intercut timeline examples/montage.ff -o timeline.svg
intercut timeline examples/pip_grid.ff --format json
intercut timeline --ir plan.json --probe-inputs -o review.html
```

The first command works without media files. The second shows both outputs
of the mosaic on separate tracks. The third asks ffprobe for local stream
timestamps and durations. Choose a new output filename for each export.

![The Sun, TESS and Earth overlap above one soundtrack. Pink bars mark two transitions and the audio fades.](images/timeline.svg)

Blue bars show video contributions and green bars show audio. Read the output
time above the bars and the source range under each filename. For example,
the second clip starts at 0.5 seconds in its file and at 1.5 seconds in the edit.

To reproduce this preview, [prepare the NASA clips and music](space.md), then run

```sh
intercut timeline examples/montage.ff --previews -o review.html \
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

This example puts commentary before the original audio. Both keep their
input offsets relative to the video. The codec settings follow the new order.

```python
import intercut as ff

graph = ff.Graph()
src = graph.input("tracks.mkv")
graph.output(
    "review.mkv", video=src.video, video_codec="ffv1",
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

## Limits

This is an edit plan. Frame rounding, encoder delay, repeated frames,
stream-copy keyframes and muxer timestamp shifts can affect the rendered
file. Check actual timestamps with `ffprobe -show_frames` when exact sync
matters. Inspect track warnings for unsupported filters, unresolved maps or
unknown boundaries. A missing duration stays unknown unless a trim or other
explicit bound supplies one. Use explicit stream maps for imported commands.
