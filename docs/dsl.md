# Write a `.ff` edit

Make a two-second review clip that keeps the soundtrack when one exists.
Start at the repository root with the [recipe prerequisites](../examples/README.md#media-recipes)
installed. Generate three silent landscape shots and a five-second edit with music
in a fresh directory.

```sh
python -m examples.montage --output build/dsl-input
```

Save this as `review.ff` in the repository root.

```ff
param src   : Path = "build/dsl-input/montage.mp4"
param out   : Path = "build/dsl-input/review.mp4"
param start : Time = 1.5s
param width : Int = 320

fn preview(v: Video, w: Int) -> Video {
  v |> scale(w, -2, flags: "lanczos")
}

source = open($src)
cut = source[$start..+2s]
picture = cut.v |> preview($width)
review = if source.has_audio {
  clip(video: picture, audio: cut.a * -3dB)
} else {
  clip(video: picture)
}
review -> $out { h264(crf: 23, faststart), aac(96k) }
```

Read a parameter with `$` and a local variable by name. The pipe `|>` passes
its left side as the first argument, so `cut.v |> preview($width)` calls
`preview(cut.v, $width)`. A function returns its last expression. Here
`scale` computes an even height from the width and aspect ratio. The
`clip` call pairs the scaled video with audio turned down by 3 dB.
`->` sets the output path and encoding options.

Check the actual media, trace a frame back to its source, inspect the FFmpeg
command, then render.

```sh
intercut check review.ff --probe-inputs
intercut timeline review.ff --at 0.25
intercut compile review.ff
intercut run review.ff --probe-inputs --no-overwrite
```

At 0.25 seconds in `review.mp4`, both tracks read from `7/4s` (1.75 seconds)
in `montage.mp4`. That's halfway through the dissolve. The wipe reaches its
midpoint at 1.75 seconds in the review. Here's how those two frames look
with the [public-domain NASA montage](space.md) as the input.

![The Sun dissolves into TESS, then Earth wipes over TESS from the right.](images/transitions.webp)

## Change the input without editing the file

Override parameters with one `--set name=value` per change. If you've already
rendered the space montage, use `--set src=build/space/montage.mp4` and
`--set out=build/space/review.mp4` to reproduce the cut above.

Try the first silent landscape shot. This run produces a 240-pixel-wide H.264
video with no AAC track, even though the output settings include `aac(96k)`.

```sh
intercut run review.ff --probe-inputs --no-overwrite \
  --set src=build/dsl-input/first.mkv --set start=0s \
  --set width=240 --set out=build/dsl-input/silent.mp4
```

`open` probes existing local files with ffprobe. If metadata is unavailable,
Intercut assumes both video and audio are present so it can compile an edit
before the files arrive. Check again with `--probe-inputs` once you have the
files, especially when branching on `.has_audio` or `.has_video`.

## Select tracks and control timing

- `source.v` and `source.a` select the first video and audio tracks.
  Use `source.stream("audio", 1)` on the original input to select the second
  audio track before cutting it.
- `source[1.5s..3.5s]` includes the start and excludes the end.
  `source[1.5s..+2s]` gives the same range using a duration.
  Slice `source.v` to cut video alone.
- A clip slice trims both tracks and resets each track's first retained
  timestamp to zero. This can remove a delay between tracks. To preserve the
  input timestamps through the trim, use
  `cut = source |> trim(start: 1.5s, end: 3.5s, reset_pts: false)`.
  See [track identity and time](timeline.md#track-identity-and-time) for
  stream ordering, offsets and output timing.

## Extend the edit

| Goal | Example to adapt |
| --- | --- |
| Reuse a filter chain | [Import a function](../examples/pip_grid.ff) with `import "./helpers.ff"`. Imports resolve relative to the importing file. Relative media paths resolve from the working directory. |
| Build a mosaic | [Combine four views](../examples/pip_grid.ff) with `grid`, mix audio with `&`, join clips with `++` and use a separate `->` for each output. |
| Position an inset | [Place a bordered inset](../examples/helpers.ff) with `bg // inset @ (W - w - margin, margin)`. `W` is the background width and `w` is the inset width. |
| Move and fade a layer | [Animate position and opacity](../examples/animated.ff) with `keyframes`, then [inspect the values between keys](timeline.md#animate-a-layer). |
| Crossfade three shots | [Normalize the shots](../examples/montage.ff) before `xfade`. The second transition's offset is measured from the start of the combined edit. |
| Encode a GIF | [Reuse one prepared stream](../examples/palette_gif.ff) for palette generation and encoding, or [share preparation](../examples/gif/prepare.ff) between [two passes](../examples/gif/run.sh). |
| Process frames in Python | [Place callbacks after FFmpeg filters](../examples/grade.ff) and [bind them with `job.run(bindings=...)`](video.md#editing-video-before-native-encoding). |
