# Intercut CLI

Use the [checkout installation](../README.md#install--quick-start) for the
commands in this guide. `python -m intercut` works anywhere you would use
`intercut`. Run `intercut COMMAND --help` for the flags on your installed version.

## Get the .ff syntax reference

Run `intercut reference` to print a short [`.ff` program](dsl.md) with notes on
filters, cuts, track selection, overlays and multiple outputs. It works offline
without FFmpeg or input media. For agent prompts, `intercut reference --json`
returns the SDK `version` and the same source in `reference`.

The example flips the video from `input.mkv` vertically and writes a silent
`flipped.nut`. Use a fresh directory with your own video or the test clip
generated below. Review the program before rendering.

```sh
intercut reference > edit.ff
intercut check edit.ff --probe-inputs --json
intercut run edit.ff --no-overwrite
```

The optional audio lines require a second audio track. Leave them commented
for the silent test clip.

Use `intercut catalog --search overlay` to find a starting point or
`intercut catalog primary --json` for metadata and complete source. See
the [catalog guide](catalog.md) for template parameters, function imports
and community contributions.

## Explore a program interactively

Run [`intercut tui`](tui.md) to browse the catalog or
`intercut tui examples/montage.ff --at 1.75` to open an edit. Scrub with
the arrow keys, inspect source clocks and adjust parameters in memory.
With local media, press **Shift+P** for the composited picture and use
**,** and **.** to step through video frames in presentation order.
Press **s** to [save a plan or its overrides](tui.md#save-and-replay-changes),
**?** for help and **q** to quit. Rendering requires confirmation.

For a saved pipeline, use `intercut tui --ir preview.json`. For automated
checks and pipes, use `intercut timeline --ir preview.json --format json`.

You can pass the same overrides from a script. This example moves an inset
to x = 240 at local time 1.5 seconds and prints the resulting timeline
state as JSON. It needs no terminal, media or temporary file.

```sh
printf '%s\n' '--set=out=take 2.mp4' '--key=n8.x=3/2:240' |
  intercut timeline examples/animated.ff --edits - --at 1.5 --format json
```

## From a command to a verified video

This example makes two seconds of silent test video, validates an H.264
encode, saves a reusable [pipeline plan](../ir/README.md) and runs it. It
works outside the checkout with no downloads or NumPy.

```mermaid
flowchart LR
    A["FFmpeg arguments"] --> B["check + parse"]
    B --> C["preview.json"]
    C --> D["compile"]
    D --> E["Argument list"]
    C --> F["run"]
    F --> G["preview.mp4"]
    F --> H["receipt.json"]
```

Start in a fresh directory. Confirm `doctor` reports `ok` and the encoder
list includes `libx264`. The first command that needs FFmpeg option tables
can take longer while Intercut builds its probe.

```sh
intercut --version
intercut doctor --json
intercut caps --kind encoder
ffmpeg -v error -n -f lavfi -i testsrc2=size=640x360:rate=24:duration=2 -c:v ffv1 input.mkv
```

Put Intercut options **before** `--` and the complete FFmpeg command after
it. Check the original arguments first. Stop on a nonzero exit status or
an unexpected entry in `gaps`. The parser prints gaps to stderr and the
saved plan omits those diagnostics.

```sh
intercut check --probe-inputs --json -- ffmpeg -i input.mkv -map 0:v:0 -c:v libx264 -crf 24 preview.mp4
intercut parse -o preview.json -- ffmpeg -i input.mkv -map 0:v:0 -c:v libx264 -crf 24 preview.mp4
intercut compile --ir preview.json --json
```

Review the argument list, including the input, stream selection and output
path. `0:v:0` selects the first video track of the first input. When ready,
run the saved plan and verify the result.

```sh
intercut run --ir preview.json --probe-inputs --no-overwrite --quiet --json > receipt.json
ffprobe -v error -show_entries stream=codec_name,width,height,duration -of json preview.mp4
ffmpeg -v error -xerror -i preview.mp4 -map 0:v:0 -f null -
```

Expect one 640×360 H.264 stream lasting two seconds. The final command
decodes it and discards the pixels. Check its exit status even if it
prints nothing.

## Inspect and reuse the plan

| Command | Result |
| --- | --- |
| `intercut check --ir preview.json --probe-inputs` | Revalidates the plan against the files available now. |
| `intercut graph --ir preview.json --format mermaid` | Prints a flowchart. Use `ascii` for a text overview or `dot` for Graphviz. |
| `intercut timeline --ir preview.json --probe-inputs --at 1 --format json` | Reports the active source at one second. See [timelines and keyframes](timeline.md). |
| `intercut decompile --ir preview.json -o preview.ff` | Writes editable DSL. Review the generated source and run `intercut check preview.ff` after edits. |
| `intercut run --ir preview.json --backend libav --workdir native --no-overwrite` | Encodes this example with the C worker into `native/preview.mp4`. |

The decompiler writes this [`.ff` program](dsl.md) for the preview.

```ff
src = open("input.mkv")

src.v -> "preview.mp4" { h264(crf: 24) }
```

Compare `intercut compile preview.ff --json` with the earlier argument array.
The DSL makes the video-only selection explicit with `-an` and defaults to
`yuv420p`. Check those defaults before reusing a decompiled command.

For a parameterized `.ff` file, bind each value with `--set` when loading
the source. From the repository root, try
`intercut check examples/palette_gif.ff --set width=320`. Saving a plan
with `parse` records the bound values. To change them, parse the source again.

Relative media paths resolve from your current directory. With `run --workdir`,
relative outputs go into the chosen directory and inputs still resolve
from the invocation directory. Use fresh paths for plans, reports and media.
`run` enables overwriting by default. `--no-overwrite` stops the CLI backend
from adding `-y`, so also check imported arguments for explicit overwrite flags.

## Troubleshoot a script

Check the process status first. Capture stdout and stderr separately.

| Command | Success on stdout | What to inspect on failure |
| --- | --- | --- |
| `doctor --json` | Tool paths and development library versions | Missing entries are `null`. |
| `caps --json` | Installed components grouped by kind | Run `intercut caps` for valid `--kind` names. |
| `check --json` | Validation report | `schema_errors` for plan structure, `surface_errors` for options, `preflight_errors` for FFmpeg compatibility and `input_errors` for probed files. |
| [`verify --json`](sync.md) | Frame count and timing measurements | Inspect `errors` for a failed assertion and its location. |
| `compile --json` | Argument array beginning with `ffmpeg` | A validation failure returns an error object. Pass successful arrays directly to a subprocess API. |
| `run --quiet --json` | Receipt with `ok`, `exit_codes`, `files`, `seconds` and `argvs` | Inspect `error` and `partial` when present. Leave existing files intact. |

See [structured diagnostics](diagnostics.md) for machine-readable repair hints.

For example, this check intentionally requests audio from the silent test
clip. It exits with status 1 and lists the missing track in `input_errors`.

```sh
intercut check --probe-inputs --json -- ffmpeg -i input.mkv -map 0:a:0 -c:a aac missing.m4a
```

An error before execution can yield a shorter object with `ok: false`,
`stage` and `error`. Argument errors can produce only stderr. With the
default CLI backend, progress goes to stderr unless suppressed with `--quiet`.

## Editor integration

Configure your language server client to launch `intercut lsp` over stdio
and associate it with `*.ff` files. If the client expects an argument array,
use `["intercut", "lsp"]`.
Use the absolute executable path if the editor cannot see your virtual
environment. The server provides diagnostics, hover help and completion.
It waits for the editor's initialization message when launched in a terminal.
