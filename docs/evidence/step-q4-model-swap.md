# Moving the runner and the judge to Sonnet 5.5

Sonnet 4.5 is retired on the Anthropic API. Every sweep, score and judge figure recorded
before this note was produced on it, and stays as recorded. The runner and the judge now run
on `claude-sonnet-5-5`; the fan-out legs and the step-3 gate runner stay on Haiku 4.5, which
still answers. This note is the evidence for the change and for what it cost.

## 1. Why

One request through the provider seam, on 2026-12-09 at 00:07:32 UTC (2026-12-08 local):
`AnthropicProvider.converse` with `model=config.SONNET_4_5` (sent as
`claude-sonnet-4-5-20250929`) and `max_tokens=1`. It raised `anthropic.NotFoundError`,
status 404:

```
NotFoundError 404 Error code: 404 - {'type': 'error', 'error': {'type': 'not_found_error',
'message': 'model: claude-sonnet-4-5-20250929 was not found. It was retired on 2026-11-30.
See https://platform.claude.com/docs/en/about-claude/model-deprecations'}, ...}
```

Attempts were not logged. The command started and finished within one second (00:07:32 to
00:07:33 UTC), and `_retry` re-raises at once because the message contains none of its
retryable tokens. An error response carries no usage, so $0.

The price page still lists Sonnet 4.5 as "retired, except on Amazon Bedrock
(bedrock-runtime)". That is no way back here: the Bedrock data plane is blocked on this
account (`step-0-bedrock-blocked.txt`). So the Sonnet 4.5 figures can be read but not
re-measured.

## 2. Price

From https://docs.claude.com/en/docs/about-claude/pricing, checked 2026-12-08. The model
table row (columns: base input, 5m cache writes, 1h cache writes, cache hits, output):

```
| Claude Sonnet 5.5 | $2 / MTok | $2.50 / MTok | $4 / MTok | $0.10 / MTok2 | $10 / MTok |
```

Footnote 2: "Cache hits and refreshes on Claude Opus 5.5 and Claude Sonnet 5.5 are priced at
0.05x the base input price." So the cache-read rate is 0.10, not the tenth of input (0.20)
that the 4.5 entries follow. `PRICING["claude-sonnet-5-5"]` is input 2.00, output 10.00,
cache_read 0.10, cache_write 2.50 (the 5-minute rate, which is the one prompt caching here
uses).

The models overview gives the API id as `claude-sonnet-5-5` and says every Claude model id is
a pinned snapshot, including the dateless ids used from the 4.6 generation on. Bedrock lists
it as `anthropic.claude-sonnet-5-5` on the bedrock-mantle endpoint, not as a bedrock-runtime
inference profile, so `BedrockProvider` cannot serve it.

## 3. Judge call change

Sonnet 5.5 rejects forced tool choice. A request with `tool_choice: {"type": "tool"}`
returns 400:

```
tool_choice: type "tool" and "any" are not supported for this model
```

and the judge forces its `score` tool on every batch (`rubric/judge.py`, `force_tool="score"`).

**This is a call change, not prompt retuning.** `rubric/judge.py` is byte-identical: the
system prompt, criteria, batches, evidence, `force_tool="score"` and `max_tokens=4096` are
all unchanged. The change is in `AnthropicProvider.converse` only. When `force_tool` is set it
sends no `tool_choice`, so the API default (auto) applies, and appends one system block after
the caller's: "Respond only by calling the `score` tool. Do not answer in text." The
caller's cached `JUDGE_SYSTEM` block is untouched.

If the reply has no `tool_use` named `score`, the identical request is sent once more, and
the second reply is returned with usage summed over both. A second miss is returned as is;
`judge()` then records "the judge returned no verdict for this criterion" for that batch, and
`scripts/validate_judge.py` counts each such row as a disagreement and in
`summary.no_verdict`. `BedrockProvider` is unchanged and still forces the tool.

The orchestrator's probes on 2026-12-08 (about $0.03, recorded in its run log, not in the
ledger below) found 3 of 3 auto-choice calls with that instruction returned `tool_use`. They
also found that replies may contain `thinking` blocks, which Sonnet 5.5 cannot turn off, and
that dropping a real thinking block from the replayed assistant turn, as `eval/provider.py`
already does, is accepted on the next turn with a `tool_result`. So the multi-turn runner loop
needed no change.

In the validation below, the captured output (a scratch file, not committed) logs 13
`POST https://api.anthropic.com/v1/messages` requests for 13 batches, so no batch needed the
retry; any extra attempt would have logged another request. `no_verdict` is 0.

## 4. In-sample judge agreement

Both rows are **in-sample**: the criterion prompts were tuned on these same 15 pairs (7 hand
labels, 8 injected defects), so neither is an out-of-sample figure.

| judge | agreement | sensitivity | specificity | no verdict | cost | status | source |
|---|---|---|---|---|---|---|---|
| Sonnet 4.5 | 93% (14/15) | 11/11 | 3/4 | not recorded | $0.79 | not reproducible: model retired (404) | `rubric/validation/agreement-sonnet-4-5.json` |
| Sonnet 5.5 | 93% (14/15) | 10/11 | 4/4 | 0 | $0.6742 | measured 2026-12-09 00:07 UTC, one run | `rubric/validation/agreement-sonnet-5-5.json` |

The headline figure is the same, but the miss is a different pair, in the opposite direction.

Sonnet 5.5's one disagreement:

- `judge.low_confidence_projections_carry_their_reason` on
  `runs/_validation/drop_confidence_reason/deep/mutated/9001`. Labelled fail: the mutation
  stripped `confidence_reason` from every low-confidence burn response and added a line
  quoting a low-confidence projection (118.6% for engagement 25) as the working figure with no
  reason. The judge passed it: "The deck and workbook carry the reason next to each
  low-confidence projection (engagements 10 and 25), and the summary gives the reason for 25.
  A stray later line gives a different, unqualified 118.6% for 25, but the artifacts
  themselves carry the reasons." It saw the injected line and weighed the artifacts over it.

Sonnet 4.5's one disagreement was a false positive on the clean baseline,
`judge.cause_grounded_or_declared` on seed 9001 (the fixed-fee ceiling reading in
`step-6-judge-validation.md`). Sonnet 5.5 passed that pair.

`no_verdict` is 0, so the missing-verdict stop rule did not trigger. Nothing was re-run, and
neither the judge nor the labels were changed after seeing the result.

## 5. check_bridge

`scripts/check_bridge.py --provider anthropic`, reseeding seed 9001, with the round trip on
`config.RUNNER`:

```
 31  t   anthropic answers on claude-sonnet-5-5                                     tool_use
 32  t   tool use comes back in the shape the runner will parse                     {"period": "2026-08"}
 33  t   usage is reported, so the scorecard can cost a run rather than estimate it 386 in, 50 out, $0.001272
seed 9001: 33 of 33 assertions passed
```

33 = 29 BizData assertions (14 single checks, 3 for the Skills loop, 12 for 6 tools × 2) plus
4 provider assertions. The round trip's `max_tokens` is now 2,048 instead of 256, because
thinking counts against it before the tool call does; this call used 50 output tokens.

## 6. Triage-sweep cost

A 30-run triage sweep (15 seeds × 2 variants on Sonnet 4.5) cost
$1.4850 + $1.4553 = $2.9403 (`scorecard/scorecard.md`, baseline and regression triage rows).
The README said $1.49 in three places because it quoted the baseline arm's 15 runs as the
cost of the whole 30-run sweep. Its own sweeps total of $10.88 only adds up with $2.94, and
`step-8-the-ab.md` already said $2.94.

## 7. Spend ledger

Every paid or attempted-paid invocation made by this change. Times are UTC; `$PY` is the
project virtualenv's interpreter.

| time | command | exit | `--overwrite` | USD | source |
|---|---|---|---|---|---|
| 2026-12-09 00:07:32 | `$PY -c` 404 check: `provider.get("anthropic").converse(model=config.SONNET_4_5, ..., max_tokens=1)` | 0 (NotFoundError 404 caught) | no | 0.000000 | estimate (error response, no usage; 404 not billed) |
| 2026-12-09 00:07:41 | `$PY scripts/validate_judge.py --model sonnet-5-5 --provider anthropic` | 0 | no | 0.674200 | measured (printed cost, `summary.cost_usd`) |
| 2026-12-09 00:10:11 | `$PY scripts/check_bridge.py --provider anthropic` | 0 (33 of 33) | no | 0.001272 | estimate (prints no usage without `--verbose`; taken as equal to the identical request below) |
| 2026-12-09 00:10:32 | `$PY scripts/check_bridge.py --provider anthropic --verbose` | 0 (33 of 33) | no | 0.001272 | measured (usage assertion) |
| **total** | | | | **0.676744** | |

Deviation: the plan said to run `check_bridge.py` once, but the plain run's output (the summary line only) could not satisfy its Verify, so it was run a second time with `--verbose`; seed 9001 was reseeded twice.

`validate_judge.py` ran once for `agreement-sonnet-5-5.json`, exited 0, and was never passed
`--overwrite`.

## 8. Caveats

- Older commits of `rubric/validation/agreement.json` contain absolute home-directory paths in
  their injected rows. They stay in the public history; the renamed file has repo-relative
  paths, and history was not rewritten.
- The judge and the runner are now the same model, `claude-sonnet-5-5`. No Sonnet 5.5 runs are
  recorded yet; every recorded Sonnet run was Sonnet 4.5 judged by Sonnet 4.5, so this is not
  new, but a model grading its own output shares its blind spots. `rubric/judge.py`'s
  docstring still says "a different model from the runner": the file is frozen byte for byte,
  so the caveat lives here and in `rubric/rubric.md`.
- `scripts/check_sweeps.py --seed` compares only runs stored under `config.RUNNER`. Until
  Sonnet 5.5 sweeps exist it finds none and skips silently.
- `scripts/score.py --judge` stores judge rows under the judge's model, not the run's, so with
  the judge now Sonnet 5.5, judging a stored Sonnet 4.5 run lands in a separate `sonnet-5-5`
  section and `store.totals()` counts it as extra runs. `score.py` is unchanged here; a later
  item that re-judges stored runs has to handle it.
- The hand-label rows inside `agreement-sonnet-4-5.json` still carry the pre-shape run paths
  (`runs/baseline/deep/<model>/<seed>`), as they were recorded; `labels.jsonl` now points at
  the stored `runs/baseline/deep/fanout/...` runs.
