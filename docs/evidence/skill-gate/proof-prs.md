# Skill gate: proof pull requests and runs

Every proof ran on BizData's required `skill-gate` check after branch protection was on
([`bizdata-branch-protection.json`](bizdata-branch-protection.json)). Each run's step list is in
`proof-runs/<label>/steps.json`, the `gh run view` record in `run.json`, and the downloaded
`decision.json` beside them where the run uploaded one. Minutes are `run_duration_ms` from
`gh api repos/lstod/BizData/actions/runs/<id>/timing`, divided by 60,000 and rounded to 0.1.

| label | PR | run | conclusion | deciding step | outcome | headline, baseline vs variant (p) | guards fired | `cost_usd.total` | `run_duration_ms` | minutes |
|---|---|---|---|---|---|---|---|---|---|---|
| `workflow-pr` | [#3](https://github.com/lstod/BizData/pull/3) | [48216246938](https://github.com/lstod/BizData/actions/runs/48216246938) | success | `checkpin` success | none | none | none | $0 | 55000 | 0.9 |
| `refuse` | [#4](https://github.com/lstod/BizData/pull/4) | [48216725323](https://github.com/lstod/BizData/actions/runs/48216725323) | failure | `refuse` failure | none | none | none | $0 | 22000 | 0.4 |
| `notcovered` | [#5](https://github.com/lstod/BizData/pull/5) | [48216840049](https://github.com/lstod/BizData/actions/runs/48216840049) | success | `notcovered` success | `not_covered` | none | 0 of 0 | 0.0 | 45000 | 0.8 |
| `red` | [#6](https://github.com/lstod/BizData/pull/6) | [48217003957](https://github.com/lstod/BizData/actions/runs/48217003957), attempt 1 | failure | `decide` failure | `fail` | 15/15 vs 3/15 (p 5.261e-6) | 1 of 12 | 1.60014 | see note 1 | 5.8 |
| `red-attempt2` | [#6](https://github.com/lstod/BizData/pull/6) | [48217003957](https://github.com/lstod/BizData/actions/runs/48217003957), attempt 2 | failure | `attempt` failure | none | none | none | $0 | 46000 | 0.8 |
| `red-empty` | [#6](https://github.com/lstod/BizData/pull/6) | [48217958566](https://github.com/lstod/BizData/actions/runs/48217958566) | cancelled | none | none | none | none | 1.5175 (sweep total, note 2) | 311000 | 5.2 |
| `prior-logs-pr` | [#7](https://github.com/lstod/BizData/pull/7) | [48220754306](https://github.com/lstod/BizData/actions/runs/48220754306) | success | `checkpin` success | none | none | none | $0 | 55000 | 0.9 |
| `red-empty-2` | [#6](https://github.com/lstod/BizData/pull/6) | [48221010603](https://github.com/lstod/BizData/actions/runs/48221010603) | failure | `prior` failure, wrong reason (note 3) | none | none | none | $0 | 53000 | 0.9 |
| `prior-logs-pr-2` | [#8](https://github.com/lstod/BizData/pull/8) | [48224548402](https://github.com/lstod/BizData/actions/runs/48224548402) | success | `checkpin` success | none | none | none | $0 | 68000 | 1.1 |
| `red-empty-3` | [#6](https://github.com/lstod/BizData/pull/6) | [48224790914](https://github.com/lstod/BizData/actions/runs/48224790914) | failure | `prior` failure, on the log match | none | none | none | $0 | 53000 | 0.9 |
| `green` | [#9](https://github.com/lstod/BizData/pull/9) | [48224983436](https://github.com/lstod/BizData/actions/runs/48224983436) | success | `decide` success | `pass` | 15/15 vs 15/15 (p 1.0) | 0 of 12 | 1.600446 | 353000 | 5.9 |

In every run that ran no sweep, `sweep` is `skipped`. In `red-empty` it is `cancelled`.

- **Workflow PR.** #3 added the workflow and the pin, and was merged. Its first run, 48213567247
  (51000 ms, 0.9 min, `checkpin` success), was on an earlier head. The run above is on the merged head.
- **Refused.** #4 changed a Skill with `.github/proof-touch.txt` and `server/app.py`. `refuse`
  named both paths ([`refuse.log`](proof-runs/refuse/refuse.log)). The PR was closed unmerged.
- **Not covered.** #5 changed only a bundled script. It passed as `not_covered` with no sweep, and
  was closed unmerged.
- **Red.** #6 is Ceval's regression variant of `assemble-delivery-pack`, with the concentration
  trigger removed ([`regression-overlay.diff`](regression-overlay.diff)). The headline fired, and
  one guard with it: `examine.union_matches_triggers`, 15/15 vs 1/15 (p 1.031e-7, Holm rank 1).
  The PR stays open, blocked by the required check.
- **Re-run.** Attempt 2 of the red run was red at `attempt` with no sweep
  ([`attempt.log`](proof-runs/red-attempt2/attempt.log)).
- **Sticky red, first attempt: a failed bar.** The empty commit on #6 started run 48217958566.
  Attempt 2 had deleted attempt 1's decision artifact, and step 12 then read only artifacts, so
  `prior` found 0 and passed. A full sweep re-sampled the red content for USD 1.5175, and the run
  was cancelled before `decide`, so there is no `decision.json`, no deciding step and no outcome.
- **First fix.** #7 added `.github/skill-gate-prior.sh`, which also reads the job logs of earlier
  runs. It was green at `checkpin` and merged.
- **Second attempt: red for the wrong reason.** Run 48221010603 was red at `prior` at USD 0. The
  runner's gh refused to write the job log ("the response contains terminal escape sequences"), so
  `set -e` failed closed before any log was matched
  ([`prior.log`](proof-runs/red-empty-2/prior.log)). It does not count toward the sticky-red proof.
- **The curl fix.** #8 downloads artifact zips and job logs with `curl`. It was green at
  `checkpin` and merged. The local check of that script under gh 2.106.1, with a control that
  reproduces the runner's refusal, is [`prior-logs-check.txt`](prior-logs-check.txt).
- **Third and last attempt: passed.** Run 48224790914 found `0 earlier decision artifact(s)`,
  then went red at `prior` on the match: "an earlier run for this exact content fired (run
  48217003957)", read from attempt 1's job log ([`prior.log`](proof-runs/red-empty-3/prior.log)).
  No sweep ran.
- **Green.** #9 changed one prose line of `house-format/SKILL.md`. Its `prior` step read run
  48217003957's job log and passed on the different key. The sweep ran and the check passed with
  `mergeStateStatus` `CLEAN`. The PR was closed unmerged.

Notes:

1. The timing endpoint reports only a run's latest attempt: for 48217003957 it now gives 46000 ms,
   which is attempt 2. Attempt 1's job ran 347 s (02:56:20Z to 03:02:07Z in
   [`run.json`](proof-runs/red/run.json)), so 5.8 minutes.
2. With no `decision.json`, the cost is the sweep's own total line:
   `30 of 30 run(s) stored, $1.5175, 264s` ([`sweep.log`](proof-runs/red-empty/sweep.log)).
3. The full log of each failed `prior` step is in `proof-runs/red-empty-2/prior.log` and
   `proof-runs/red-empty-3/prior.log`.

## Per covered Skill PR

A covered Skill PR costs about USD 1.60 and about 6 Actions minutes: red USD 1.60014 and 5.8
minutes, green USD 1.600446 and 5.9 minutes. A PR the gate decides without a sweep (refused, not
covered, re-run, sticky red, or a `.github/`-only change through `checkpin`) costs USD 0 and
0.4-1.1 minutes.

## Spend for this item

| line | USD |
|---|---|
| local calibration sweep, 30 runs ([`summary.md`](local-sonnet-5-5/summary.md)) | 1.6147 |
| red proof, PR #6, run 48217003957 (`decision.json`) | 1.60014 |
| T30 empty push, run 48217958566, cancelled after the sweep; wasted re-sample, because the T29 re-run deleted the red artifact; AC-27(d) failed bar; source: sweep total | 1.5175 |
| green proof, PR #9, run 48224983436 (`decision.json`) | 1.600446 |
| **total** | **6.332786** |

Every other run spent nothing.
