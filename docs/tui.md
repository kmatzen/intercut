# Explore a timeline in the terminal

Run `intercut tui` to browse bundled programs and templates. Select
**Three-shot montage** with the arrow keys and press **Enter**. Press
**g**, type `1.75` and press **Enter** to land in the first crossfade.
You can explore the plan before gathering the source media.

![Intercut at 1.75 seconds with two active video clips and one continuous audio track](images/tui.svg)

At this instant the first shot has reached 2 seconds in its source. The
second has reached 3/4 of a second. Press **2** to follow each input
through its filters, then **Down** to inspect the audio instead. The music
is at 7/4 seconds. Press **1** and **x** to see the branches feeding each
transition. Use **PgDn** and **PgUp** to read a tall graph.

## Open a project

Use a development install with Python's standard `curses` module and an
interactive terminal at least 42 columns by 9 rows. From a checkout, try
these commands one at a time. Press **q** to leave each session.

```sh
intercut tui examples/montage.ff --at 1.75 --step 1/24
intercut tui examples/animated.ff --at 1.5 --set out=slide.mp4
intercut tui --ir build/multitrack/plan.json --probe-inputs
```

The last command uses the [multitrack quick start](../README.md#install--quick-start).
Use `--probe-inputs` when the local files are available to resolve
unknown durations. A question mark marks an unknown boundary or warning.
Use trusted programs and media. Loading a program evaluates imports and
can probe local inputs. Media and output paths are relative to the working
directory, and imports resolve relative to the program.

## Inspect the finished composition

To try the montage with real inputs, generate the [offline example](../examples/README.md#cut-a-highlight-montage)
in a fresh directory from the checkout. The example uses the optional
NumPy dependency to draw the clips. The TUI itself needs no NumPy.

```sh
python -m examples.montage --output build/tui-montage
(cd build/tui-montage && intercut tui ../../examples/montage.ff --at 3.25 --probe-inputs)
```

Press **Shift+P** to see the composite. Frame **78** is halfway through the
wipe from the second shot into the third. Press **,** and **.** to move
the edge one frame at a time. Switch to **p** for the first contributing
source, then **Shift+P** to compare it with the blend. Press **Esc** to
return to the timeline. Jump to `1.75` using **g** and open the composite
again to see the dissolve at frame **42**.

![Terminal composite at frame 78. A vertical edge separates the daylight and night shots.](images/tui-composite.svg)

### How frame stepping works

- The first frame command runs the selected video branch through FFmpeg
  and collects each frame's integer presentation timestamp and time base.
  The index uses presentation order even when the decoder reorders B-frames.
  It includes filter changes such as `fps`, trimming and timestamp resets.
- Frame numbers start at zero. Between timestamps, **,** moves to the earlier
  picture and **.** to the later one. Stepping stops at the first or last
  frame. The composite shows the last picture at or before the playhead
  within the known range. Its caption shows the picture's exact timestamp.
  Unknown final duration can limit preview to the last observed timestamp.
- The index stays in memory for the selected track. Switching tracks,
  reloading or applying a successful edit clears it. Press **l** after
  replacing media on disk. Each picture request evaluates the filters
  from the beginning so stateful effects see preceding frames.
- **Esc** cancels inspection. Each scan or picture request has a 60-second
  timeout. Scans over 250,000 frames, ambiguous maps, and repeated, missing
  or decreasing timestamps produce an error. Try a shorter trim or explicit
  stream selection.

This is the filtered video before encoding. Previewing never opens the
production destinations. Select a video track with local file inputs
and supported filters. Raw filters, loops, forced input formats, output
seeks, `shortest` and explicit output rate changes can prevent inspection.
Use a graph trim or `fps` filter to express timing in the graph. Use
[`intercut verify`](sync.md) to check the actual encoded file.

## Keys

| Keys | Action |
| --- | --- |
| **1** through **4**, **Tab** | Switch between Timeline, Streams, Parameters and Render. |
| **Up**, **Down** | Select an output track, catalog item or parameter. |
| **Left**, **Right** | Scrub by `--step` seconds. The default is 1/4 second. |
| **[**, **]** | Jump between clip and effect boundaries across the timeline. |
| **g** | Enter a time such as `7/4`, `1750ms` or `00:00:01.75`. |
| **x** | Toggle nested filter branches and inspect animated values. |
| **Shift+P** | Preview the selected video composition, including transitions and animated properties. |
| **,** and **.** | Step backward or forward by one video picture in the timeline, inspector or composite view. |
| **p**, **Esc** | Preview the first active unfiltered source or leave a preview. |
| **Enter**, **Ctrl-U**, **Enter** | Edit a parameter, clear its old value and apply the new one. Use **Esc** to discard. |
| **d** | Restore the selected parameter's default. |
| **k** | Insert or replace a key on an animated property at an explicit local time. |
| **u**, **Ctrl-R** | Undo or redo the last change. |
| **s** | Save a new `.args` file of overrides or a validated `.json` plan. |
| **l** | Reload the source, reapply current overrides and clear history. |
| **r**, **y** | Review output paths and confirm a render. Any other key dismisses the prompt. |
| **c** | Cancel the active render and wait for its worker to stop. |
| **?**, **q** | Toggle help or quit. Quitting during a render asks for confirmation. |

The playhead uses rational seconds. For example, `--step 1001/30000`
advances by a constant time interval. Variable-rate inputs may present
different frames at irregular times. The [timeline](timeline.md) describes
planned contributions. Use [output verification](sync.md) to check the
actual timestamps in a render.

## Save and replay changes

Use your text editor to change the structure of a `.ff` program. The TUI
lets you try the same `--set` and `--key` overrides as the command line.
It never rewrites the source. Try this example without media.

```sh
intercut tui examples/animated.ff --at 1.5
```

1. Press **2** to find the `n8` overlay. Its local clock reads `3/2s`
   and its animated x position is 432. Press **k**, type
   `n8.x=3/2:240` and press **Enter**. The inset moves to x = 240.
   Use the filter's local clock for a key. Trims and speed changes can
   make that time different from the playhead.
2. Press **3**, select `$out` and press **Enter**. Use **Ctrl-U**, type
   `take 2.mp4` without shell quotes and press **Enter**. Try **u** to
   undo the output change and **Ctrl-R** to redo it.
3. Press **s**, type `take.args` and press **Enter**. Repeat with
   `take.json` to save the bound plan as well. Use new paths for each
   save. Neither action renders media.

The short file contains one literal argument per line. Spaces and equals
signs in values are preserved. Only `--set=` and `--key=` are accepted.
The CLI reads these as data and never invokes a shell.

```text
--set=out=take 2.mp4
--key=n8.x=3/2:240.0
```

Reopen the named overrides with the **same source and imports** or pass
them to a script. For a catalog entry, use `intercut catalog ID > copy.ff`
with a fresh filename to get its source. Review node IDs after changing
the graph. A different graph can assign the same ID to another layer.

```sh
intercut tui examples/animated.ff --edits take.args --at 1.5
intercut timeline examples/animated.ff --edits take.args --at 1.5 --format json
intercut timeline --ir take.json --at 1.5 --format json
intercut check --ir take.json
```

The last two commands use the frozen plan. A JSON save runs the pipeline
checks and binds parameter values. You can still adjust animated keys
with `intercut tui --ir take.json`. [Decompiling the plan](cli.md)
produces a readable approximation and can lose names, comments, imports,
functions and keyframe structure. Keep the original program for authoring.

An asterisk in the header means there are changes since opening or saving.
The Parameters view marks each explicit override with its own asterisk.
History holds the last 50 successful changes in this session. A failed
change leaves the current plan and redo history intact. **q** warns about
unsaved edits. **l** asks before clearing history and reapplying edits to
the source. Failed reloads and saves keep your changes.

## Preview and render a GIF

In a fresh directory, generate a four-second source with FFmpeg.

```sh
ffmpeg -v error -n -f lavfi -i testsrc2=size=320x180:rate=24:duration=4 -c:v mpeg4 in.mp4
intercut tui --probe-inputs
```

Choose **Palette-optimized GIF**. Press **Enter**, then **p** to
decode a source frame. The preview uses the mapped source time and stream
index. It shows unfiltered luminance as text. Some filters such as
`tile` have no known source clock in the planner. The TUI skips the
source preview in that case. Try **Shift+P** for the filtered output
or the [intermediate frame command](timeline.md) for a specific node.

Press **Esc**, then **4** to review the planned command. Press **r**,
check the destination and press **y**. The TUI runs one render through
[`Pipeline.run_async`](async.md). You can switch views while it runs.
Return to **4** for frame count, output time, speed and any errors.
On success, open `out.gif`. If you cancel or the render fails,
check the listed paths for partial files before trying again.

The TUI requires new, distinct local destinations in existing directories
and refuses overwrites. Use [`intercut run`](cli.md) for explicit two-pass
jobs, numbered sequences, streaming outputs or raw options. The TUI
provides no sandbox for filters or input formats.

For scripts, redirected output or terminals without curses, use
`intercut timeline FILE.ff --at 1.75 --format json` and the
[asynchronous CLI](async-cli.md). Set `NO_COLOR=1` for a monochrome TUI.
