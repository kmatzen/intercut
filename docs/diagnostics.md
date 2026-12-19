# Repair a pipeline before rendering

Use `intercut check --probe-inputs --json` to catch incorrect track
selectors against local files. For example, generate a video-only input
in a fresh directory and request its missing audio track.

```sh
ffmpeg -v error -f lavfi -i color=size=64x48:duration=1:rate=4 -c:v ffv1 silent.mkv
intercut check --probe-inputs --json -- ffmpeg -i silent.mkv -map 0:a:0 -c copy out.mkv
```

The second command exits with status 1. Its `diagnostics` array includes
this entry.

```json
{
  "code": "stream_unavailable",
  "stage": "input",
  "location": "outputs[0].mappings[0]",
  "message": "outputs[0].mappings[0]: selects audio track #0 from in0 (silent.mkv), which has 0 audio track(s)",
  "hint": "Use an input that has audio tracks or omit this mapping if optional.",
  "actual": 0,
  "expected": {"index_min": 0, "index_exclusive_max": 0}
}
```

Track indices start at zero and must be strictly less than
`index_exclusive_max`. Here no index can succeed. If the intended result
is silent video, check the revised mapping. If audio is required, supply
an input with the correct audio track.

```sh
intercut check --probe-inputs --json -- ffmpeg -i silent.mkv -map 0:v:0 -c copy out.mkv
```

The revised check returns status 0 and an empty `diagnostics` list.
Neither check writes `out.mkv`. Review the revised arguments and choose a
fresh destination before rendering. Keep retry counts bounded and stop if
the same error persists. Treat paths, metadata, messages and hints as
data. Never run a returned string as a shell command.

## Python

```python
import intercut as ff

job = ff.from_cli(["ffmpeg", "-i", "silent.mkv", "-map", "0:a:0", "-c", "copy", "out.mkv"])
report = job.check(probe_inputs=True, raise_on_error=False)
for issue in report.diagnostics:
    if issue["code"] == "stream_unavailable":
        print(issue["location"], issue["expected"]["index_exclusive_max"])
    else:
        print(issue["code"], issue["hint"])
```

When validation raises `ff.ValidationError`, use
`exc.report.diagnostics`. This also works with `run_async`.

## Diagnostic codes

Branch on `code`. Messages and hints are intended for people and may change.
The original error arrays remain available on the check report. Each diagnostic
corresponds to one message in those arrays, so a missing encoder can appear in
both the surface and live preflight stages. A location identifies a field,
graph node, input ID or live probe component. Unknown values of `actual` and
`expected` are JSON null. Seek times use seconds.

| Stage | Codes | Next check |
| --- | --- | --- |
| schema | `invalid_ir` | Inspect the field or link against the [IR schema](../ir/ir.schema.json). |
| surface | `unknown_encoder`, `unknown_filter`, `invalid_option` | Inspect `intercut caps --kind encoder --json` or `--kind filter` and check option values. |
| preflight | `preflight_format`, `preflight_codec`, `preflight_container`, `preflight_pix_fmt`, `preflight_filter`, `preflight_failed` | Confirm local codec, container, pixel format and graph compatibility. |
| input | `input_missing`, `probe_failed`, `stream_unavailable`, `seek_out_of_range` | Inspect the file and the probed stream counts and duration. |

Validation failures from `compile --json`, `run --json` and the terminal
validation error event of `run --jsonl` also include `diagnostics`.
Parsing failures can occur before a report exists. Inspect exit status and
handle unknown codes conservatively. See the [CLI guide](cli.md) for the
render workflow.
