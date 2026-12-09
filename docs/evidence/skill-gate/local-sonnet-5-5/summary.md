# Local calibration, Sonnet 5.5 triage

The pre-registered rule, run once against the known regression variant before any CI proof.

| | |
|---|---|
| command | `scripts/decide.py decide --baseline baseline --variant regression --sweep-status 0` |
| decide exit code | **1** (`fail`: the rule fired, as it should on a regression) |
| headline `examine.concentrated_engagement_examined` | baseline 15/15, regression 2/15, one-sided Fisher p = 8.768e-07 < 0.05 |
| guards fired (Holm, family alpha 0.05) | `examine.union_matches_triggers`: 15/15 vs 0/15, p = 6.447e-09 < 0.004167 (Holm rank 1) |
| guards not fired | the other 11, all 15/15 vs 15/15, p = 1.0 |
| integrity must-holds | all pass (`arm_files_match_expected` applies with `--ci` only) |
| prereg | tag `ceval-prereg`, tag commit `a47ed50`, `prereg.yaml` sha256 `4ee08be7…21fd42` |
| model, mode, shape | `claude-sonnet-5-5`, triage, fanout, seeds 9001-9015 |
| BizData commit | `11deef4e1f3fffec46e931d4bf3ff382f8225eac` |
| cost | $1.6147 (baseline $0.8180, regression $0.7967), summed from the 30 `run.json` usages |
| sweep elapsed | 287 s for 30 runs, exit 0 |

Sonnet 4.5 on the same seeds scored 15/2 on the headline; Sonnet 5.5 scores 15/2 as well.

Files:

- [`decision.json`](decision.json): the decision, per-seed booleans, integrity checks and run hashes.
- [`scores-baseline.jsonl`](scores-baseline.jsonl), [`scores-variant.jsonl`](scores-variant.jsonl): the in-process scores `decide.py` counted.
- [`sweep.log`](sweep.log): the sweep's output with UTC lines, home-directory prefix stripped.
- [`../ceval-tag-ruleset.json`](../ceval-tag-ruleset.json): the read-back of the `ceval-prereg*` tag ruleset.
