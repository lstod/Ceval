# Step 8 — one Skill edit, measured

## The edit

One trigger removed from step 4 of `assemble-delivery-pack/SKILL.md`. Nothing else changed;
`scripts/check_sweeps.py` asserts that the regression variant differs from baseline in exactly
one file.

```diff
-  C  person_concentration_pct > 70
-     One person is carrying the engagement. If they stop, it stops.
-
-  D  end_date on or before period_end
+  C  end_date on or before period_end
```

## The headline

15 seeds, both variants, triage sweep, Sonnet 4.5. 30 runs, $2.94, 12 minutes.

| | baseline | regression |
|---|---|---|
| concentrated engagement examined | **15 / 15** | **2 / 15** |
| union matched the triggers exactly | 14 / 15 | 0 / 15 |
| every other criterion | 15 / 15 | 15 / 15 |

Removing one trigger cost the concentrated engagement its place in the union on **13 of 15
seeds**. No model was asked for an opinion about any of that: the union is compared against
`anchors_for(seed)`, which reports what the seed generator planted.

![scorecard](../../scorecard/scorecard.png)

**The two survivors are the interesting part of the control.** On seeds 9009 and 9011 the
regression examined the concentrated engagement anyway, because it also tripped a different
trigger — trigger C is not the only route into the union, and a harness reporting 0/15 would
be reporting a bug in itself. 13 of 15 is what a correct measurement of this edit looks like.

And the effect is *localised*. Eleven criteria are pinned at 15/15 across both arms: the
order of operations, the other three examine triggers, run-id discipline, tool health. One
trigger was removed and exactly the metrics that depend on that trigger moved. That is the
claim the harness exists to be able to make, and the unchanged rows are what support it.

## The chain

Three seeds run end to end in both arms, all the way to artifacts ($2.83).

| | baseline | regression |
|---|---|---|
| in the examine union | yes | **no** |
| `examined` column | `yes` | **`no`** |
| detail cells populated | 21 / 21 | **2 / 21** |
| exception row present | yes | **yes** |
| flag | `NEEDS REVIEW` | `NEEDS REVIEW` |

Identical on 9001, 9002 and 9003.

The first three rows are the predicted chain and they hold exactly. The fourth is not what
was predicted, and it is more damning than the prediction was.

**The exception row does not disappear.** The engagement is still in the Exceptions tab, still
flagged `NEEDS REVIEW`, still carrying "not determinable from available data" in its cause.
The prediction was that the row would go missing — a missing row is conspicuous, and someone
diffing two months of workbooks would spot it.

Instead the row survives, because `classify.py` raises it on grounds unrelated to trigger C.
What changes is only that nineteen detail cells behind it are blank and one column reads `no`.

So the actual failure mode is worse than the one anticipated:

> The engagement is still on the exception list. It still says NEEDS REVIEW. It still says the
> cause is not determinable. Every sentence in that row is true. It is just that nobody looked,
> and the only place the workbook says so is a column called `examined` reading `no`, on a tab
> the reviewer has no reason to open, next to nineteen cells that are empty rather than wrong.

Which is the whole argument for evaluating the process instead of the artifact, arrived at
from the evidence rather than asserted in advance. A diff of the two workbooks shows blank
cells. A reviewer sees a complete-looking exception list. Only the run log shows that the
engagement was never examined — and the run log is the thing this harness scores.

## Cost

| | runs | USD |
|---|---|---|
| triage, 15 seeds x 2 variants | 30 | $2.94 |
| deep, 3 seeds x 2 variants | 6 | $5.83 |
| tier one, every run | 36 | $0 |

$8.77 for the A/B. The triage sweep stops four turns in, once the union is declared, which is
why the headline metric across 30 runs costs less than the six deep runs that verify the chain
behind it.

## The one baseline miss

`examine.union_matches_triggers` is 14/15 on baseline, not 15/15. On that seed Sonnet's union
was not an exact match to `examine()`. It is recorded rather than smoothed over: the baseline
arm of this experiment is 93% accurate at reproducing the documented triage, not 100%, and any
claim built on this chart inherits that.

It does not threaten the comparison. The regression arm is 0/15 on the same criterion, so the
gap is 93 points wide and a single seed of baseline noise does not close it.
