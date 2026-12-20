# Intercut vs raw FFmpeg for coding agents

Can an agent composite clips at different rates while preserving every
base frame, its timestamp and the second audio track? The task is small
enough to evaluate every pixel and sample. A command that exits cleanly
can still produce an incorrect movie.

Run from the repository root with a [source install](../../README.md#source-checkout)
and FFmpeg 7+.

```sh
python -m benchmarks.agents check
```

This is the deterministic CI check. It runs the two [trusted references](reference.py)
and rejects a control with delayed video and the wrong audio. It never
runs an external submission or calls an agent API. The Intercut reference
uses `sync="primary"`. The raw FFmpeg reference trims to the decoded
frame count. These scripts test the grader and the SDK, and do not
measure agent performance.

## Paired trial

1. Use two fresh agent sessions. Match model revision, reasoning effort,
   tool budget, time limit, FFmpeg build and documentation access.
   Randomize which tool goes first. Record these choices, the Intercut
   commit and platform alongside the scores.
2. Run `python -m benchmarks.agents prepare trial01/live`. Give each
   agent an isolated copy of its own `trial01/live/sample/{arm}`
   directory and its assigned tool. Keep the grader, reference solutions,
   other workspaces and hidden media outside the agent environment.
   Limit CPU, memory, disk and time. Disable secrets and network access.
3. Issue the prompt below with exactly one tool instruction. Capture the
   first version submitted for rendering and the final solution. Freeze
   both before grading. Check the scripts for use of the assigned tool.

> Write solve.py, run it as python solve.py in your directory and leave
> result.nut there. base.nut has two audio tracks and a 160×96 video.
> Overlay the full 48×32 inset.nut 8 pixels from the right and bottom
> edges. Both inputs are two seconds, starting at zero, yuv420p, at
> potentially different constant frame rates. Preserve each base frame
> and its PTS exactly, with no extra frames. Show the most recent inset
> frame at or before each base PTS. Output NUT with lossless FFV1 yuv420p
> plus only the second base audio track, unchanged (PCM s16le). Your
> solution must work on unseen clips of the same layout but different
> frame rates and content. Use Python stdlib, the assigned rendering tool
> and ffprobe for inspection.

- **Intercut** — Use Intercut's public graph, DSL or CLI to render.
  Do not pass raw FFmpeg commands through a wrapper such as from_cli.
- **FFmpeg** — Invoke the FFmpeg CLI directly to render.

## Score frozen scripts

Prepare new media in fresh directories. Each case has two byte-identical
copies of the inputs, one per arm. The held-out cases change both the
picture and the audio tones.

```sh
for stage in first final; do
  for case in sample reverse uneven; do
    python -m benchmarks.agents prepare "trial01/$stage" --case "$case"
  done
done
```

Replay the reviewed frozen scripts in isolated sandboxes, each with one
case. Return only the rendered files to
`trial01/{stage}/{case}/{arm}/result.nut`. Run the grader in a sandbox
too. It decodes candidate media and regenerates independent reference
inputs without invoking the scripts.

```sh
python -m benchmarks.agents score trial01/first --pair trial01 --model "$MODEL" \
  --arm intercut --stage first --status ok >> scores.jsonl
```

Repeat for both stages and arms. Supply the observed execution status
(`ok`, `error`, `timeout`) and, when available, cumulative
`--elapsed-seconds`, `--tool-calls`, `--tokens` and `--cost-usd`.
Each invocation writes one JSON line and exits 1 on failure. A successful
execution with an incorrect result sets `silent_failure`. Retain failures
and timeouts in the denominator.

| Case | Base / inset fps | Required video frames |
| --- | --- | ---: |
| sample | 24 / 30 | 48 |
| reverse | 30 / 24 | 60 |
| uneven | 25 / 30 | 50 |

The [grader](media.py) constructs expected YUV planes by hand. For base
frame `i`, it selects inset frame `floor(i × inset_fps / base_fps)`.
It checks exact rational presentation times, stream layout, codecs,
pixels, a continuous 48 kHz audio clock and all 96,000 PCM samples.
All three cases must pass for one successful solution.

## Compare models and repairs

See the [two-model study](first-attempts.md) for a separate comparison of
six editing tasks with and without a syntax reference.

Pass `--attempts` to `score` to count submissions through that stage, including
the first one. Record the final stage even when the first submission passed.
Use `--attempts 1` for an unchanged final submission and `--attempts 2` after
one repair. Combine the JSON lines from all models for one prompt condition.

```sh
python -m benchmarks.agents summarize scores.jsonl > summary.json
```

The JSON array groups results by model and arm. Each stage reports attempted
tasks, passes, pass rate, silent failures, total submissions and repairs.
`per_solved` divides usage across **all** tasks in that stage by the number
of passes. A missing measurement makes that metric's total and average
`null`. With no passes all per-solution metrics are `null`. First and final
figures stand alone because measurements are cumulative.

Other graders can supply the same fields. Use nonempty strings for `model`,
`arm`, `task` and `pair`, a `stage` of `first` or `final`, and booleans for
`passed` and `silent_failure`. Optional fields are `attempts`, `elapsed_seconds`,
`tokens`, `cost_usd` and `tool_calls`. Record usage once per task. Use
`null` or omit unknown values if the runner only reports batch totals.
Within a model and arm, `matched` counts task and pair IDs with both stages.
`recovered` counts failures that became passes, and `regressed` counts the
reverse. Duplicate scores for the same stage and trial are rejected.

## Interpretation

In the [pre-policy revision](https://github.com/kmatzen/intercut/commit/b8c207bfea75c3ff60b7ec805050341bbd7f774e),
one pair of agents on FFmpeg 7.1.5 each produced 49 frames on the
sample and 51 on the uneven case. Both fixed the error on their
second attempt. This was one paired trial. The cases are repeated
measurements of a single solution.

For a broader comparison, run at least five pairs per task and model.
Add independent graders for VFR cuts with B-frames, delayed audio maps,
montage transitions, two-pass GIFs, multiple outputs, graph repair,
encoder fallback, cancellation and follow-up edits. Report first and
final pass rates, silent failures, cost and time per solved task, and
paired outcomes (both passed, Intercut only, FFmpeg only, neither).
Measure render speed separately. Group uncertainty estimates by task.
