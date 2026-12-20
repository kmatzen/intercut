# Find and contribute .ff edits

Intercut ships an offline catalog of reviewed programs, templates and reusable
functions. The first six entries come from this project. Community contributions
go through pull requests and ship with the next release. Browsing reads local
source and metadata. It never renders a job or downloads third-party code.

```sh
intercut catalog
intercut catalog --search "timing overlay"
intercut catalog --kind macro --json
intercut catalog montage --json
```

All words in a search must match the entry's metadata, ignoring case. Combine
`--kind` and `--search` to narrow a list. A list in JSON has `version` and
`entries`. Requesting an ID returns just its source, or `version`, `entry`
and `source` with `--json`. An invalid ID exits with status 2.

| ID | Kind | Use |
| --- | --- | --- |
| [contact-sheet](../ffmpeg_sdk/catalog/contact-sheet.ff) | Program | Read four seconds of `input.mkv` and make a 4×2 PNG grid. |
| [palette-gif](../examples/palette_gif.ff) | Template | Generate and apply a GIF palette in one render. |
| [montage](../examples/montage.ff) | Template | Cut three clips, dissolve and wipe between them and add music. |
| [primary](../examples/primary.ff) | Template | Place a second video on the base clock across different frame rates. |
| [animated](../examples/animated.ff) | Template | Animate the position and opacity of an inset. |
| [helpers](../examples/helpers.ff) | Macro | Import `bordered_inset` and `pip` from another edit. |

## Try a template

Use a new directory. This example creates a silent test input, saves a local
copy of the template, and makes a 320-pixel preview. Review its paths and
encoder options before running it. Shell redirection can overwrite files.

```sh
ffmpeg -v error -n -f lavfi -i testsrc2=size=640x360:rate=24:duration=4 -c:v ffv1 input.mkv
intercut catalog palette-gif > preview.ff
intercut check preview.ff --probe-inputs --set in=input.mkv --set width=320 --set out=preview.gif
intercut run preview.ff --no-overwrite --set in=input.mkv --set width=320 --set out=preview.gif
intercut verify preview.gif --frames 48 --timestamps
```

For a program with fixed file names, try `intercut catalog contact-sheet >
sheet.ff` and run it on the same input. For a longer edit, see the
[montage walkthrough](../examples/README.md#cut-a-highlight-montage).

## Import a macro

A macro is a file of ordinary [typed .ff functions](dsl.md). Save
`intercut catalog helpers > helpers.ff` next to the following `inset.ff`.
This example reuses the local test input as both the background and inset.

```ff
import "./helpers.ff"
src = open("input.mkv")
small = bordered_inset(src.v |> hflip(), width: 160)
picture = overlay(src.v, small, x: 12, y: 12, sync: "primary")
picture -> "inset.nut" { codec("ffv1", media: "video") }
```

```sh
intercut check inset.ff --probe-inputs
intercut run inset.ff --no-overwrite
intercut verify inset.nut --reference input.mkv --timestamps
```

## Contribute an entry

1. Add a self-contained UTF-8 source in [ffmpeg_sdk/catalog](../ffmpeg_sdk/catalog/).
   Use a unique lowercase basename ending in `.ff`. Choose a fixed-path program,
   a template with typed `param` declarations and usable defaults, or a macro
   containing only `fn` declarations. Avoid imports, network resources, absolute
   paths and destructive options. Include only code you can contribute under
   the project's [Apache-2.0 license](../LICENSE).
2. Add a record to [index.json](../ffmpeg_sdk/catalog/index.json). Follow
   `contact-sheet` for a program. Use a stable lowercase, hyphenated ID, a
   short title and summary, searchable tags, your author credit, the license,
   source basename and requirements for inputs and encoders. List parameter
   names and exported functions in declaration order. Keep unused lists empty.
   Existing examples are also mapped into the wheel in `pyproject.toml`.
   New files inside the catalog directory are already included.
3. Add a small offline test demonstrating the result with generated media.
   For a macro, add a caller to [test_catalog.py](../tests/test_catalog.py).
   Document the entry in the table above and the expected output in the PR.
   Run these checks from the checkout.

```sh
python -m intercut catalog --json
python -m pytest -q tests/test_catalog.py
```

Reviewers should inspect filenames, URLs, filters, raw options and side effects
before running any new source. Catalog validation checks structure and declarations.
It cannot establish the safety of an arbitrary FFmpeg pipeline.
