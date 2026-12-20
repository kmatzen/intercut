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

## Keys

| Keys | Action |
| --- | --- |
| **1** through **4**, **Tab** | Switch between Timeline, Streams, Parameters and Render. |
| **Up**, **Down** | Select an output track, catalog item or parameter. |
| **Left**, **Right** | Scrub by `--step` seconds. The default is 1/4 second. |
| **[**, **]** | Jump between clip and effect boundaries across the timeline. |
| **g** | Enter a time such as `7/4`, `1750ms` or `00:00:01.75`. |
| **x** | Toggle nested filter branches and inspect animated values. |
| **p**, **Esc** | Show or dismiss a text preview of the first active video source on the selected track. |
| **Enter**, **Ctrl-U**, **Enter** | Edit a parameter, clear its old value and apply the new one. Use **Esc** to discard. |
| **d**, **l** | Restore the selected default or reload the file with current overrides. |
| **r**, **y** | Review output paths and confirm a render. Any other key dismisses the prompt. |
| **c** | Cancel the active render and wait for its worker to stop. |
| **?**, **q** | Toggle help or quit. Quitting during a render asks for confirmation. |

The playhead uses rational seconds. For example, `--step 1001/30000`
advances by a constant time interval. Variable-rate inputs may present
different frames at irregular times. The [timeline](timeline.md) describes
planned contributions. Use [output verification](sync.md) to check the
actual timestamps in a render.

Parameter edits use the same values as `--set`. Enter paths without shell
quotes. A successful edit replans in memory and marks the override with
`*`. A failed edit leaves the previous plan active. The source stays
unchanged. Only top-level parameters in the open program are editable.
Saved IR already has its values bound. Use `intercut timeline --key` to
[save an edited animation](timeline.md#animate-a-layer).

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
preview in that case. To inspect a composited or
filtered frame, use the [intermediate frame command](timeline.md).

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
