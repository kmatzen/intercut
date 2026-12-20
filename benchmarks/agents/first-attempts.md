# First attempts and one repair

For an agent writing a new edit, include the output of `intercut reference`
in its context. A one-line error hint alone rarely teaches an unfamiliar
language. Continue to check the decoded result even when a command succeeds.

This exploratory comparison used the post-0.4.0 development checkout with
the filtered video clock fix, FFmpeg 7.1.5 on Linux and two Codex models.
It is separate from the [three-fixture overlay check](README.md).

| Model | Reference supplied | .ff first | .ff final | FFmpeg first | FFmpeg final |
| --- | --- | ---: | ---: | ---: | ---: |
| GPT-6.3 Astra | None | 0/30 | 0/30 | 25/30 | 28/30 |
| GPT-6 Luna | None | 0/30 | 0/30 | 17/30 | 20/30 |
| GPT-6.3 Astra | Short example and notes | 30/30 | 30/30 | 25/30 | 28/30 |
| GPT-6 Luna | Short example and notes | 29/30 | 30/30 | 20/30 | 20/30 |

## Protocol

Each model, tool and condition had five fresh sessions. Within a session,
the agent wrote six programs in one response. We matched the shuffled
task order across tools and models. Agents received no media or access to
documentation beyond the prompt. The guided condition used the bundled
971-character .ff reference and a 969-character FFmpeg reference. Both
included an example and timing advice. The FFmpeg arm wrote complete
commands, including filtergraphs.

The jobs covered crop and flip, a half-open cut with sound, a mixed-rate
overlay, a mirror with irregular timestamps, two outputs and a two-shot
montage with continuous sound. Each job needed to pass two short synthetic
fixtures, with 24/30 fps and 30/24 fps base/inset rates. The independent
grader checked stream layout, decoded YUV frames, PTS, and requested PCM
samples and timing. Concatenation allowed one microsecond of rounding.
A nonzero exit, malformed answer, omitted job or failed check counted
as a miss. One FFmpeg batch omitted two jobs. One other FFmpeg command
had invalid JSON quoting and was scored as a failure for that job only.

Each session received one repair opportunity for each failed job. It saw
the first failing fixture's error or names of failed checks. Correct
answers were carried forward unchanged. The session could neither run
commands itself nor request a second hint.

## Interpretation

The `.ff` reference showed `sync: "primary"`, which implements the
requested overlay timing. The FFmpeg reference listed options and warned
about trailing frames but left the combination to the model. This
difference makes it hard to separate syntax from the help each model got.

Nine of the fifteen guided FFmpeg misses involved the mixed-rate overlay.
One Luna batch failed all six tasks. The one guided .ff miss was a
track-selection error that the model repaired. Without a reference both
models struggled with the .ff grammar even after one repair.

These are repeated measurements of six hand-picked tasks. Multiple answers
share a session, and both tools ultimately invoke FFmpeg. The comparison
does not establish that one language is easier for all models or workflows.
The runner provided no billed cost or token counts.
