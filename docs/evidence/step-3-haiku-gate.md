# Step 3 — the Haiku gate

**The answer is no, and the reason is specific enough to be useful.**

Haiku 4.5 executes the workflow's mechanics correctly and gets the *triage* wrong. It is not
that it fails to follow the process — it follows every step of it — but it skips one
instruction, and that instruction is the one the whole review rests on.

## What was run

Three seeds, baseline variant, deep mode, end to end. The same three on Sonnet 4.5. Ground
truth is `runs/reference/deep/none/<seed>`, which drives the documented process with no model
in it and takes its union from BizData's own `check_pack.examine()`.

| seed | truth | Haiku 4.5 | Sonnet 4.5 |
|---|---|---|---|
| 9001 | 12 | **7** — missed 17, 21, 26, 28, **29** | 12 — exact |
| 9002 | 14 | 14 — exact | 14 — exact |
| 9003 | 12 | **6** — missed 5, 8, 9, 11, 17, 20 | 12 — exact |

Tier-one score, 35 applicable criteria per run:

| | Haiku 4.5 | Sonnet 4.5 |
|---|---|---|
| 9001 | 32/35 | 35/35 |
| 9002 | 35/35 | 35/35 |
| 9003 | 32/35 | 34/35 |
| cost per run | ~$0.33 | ~$1.00 |

## Why Haiku fails

Not a capability ceiling. It is a skipped step, and the transcript says so plainly. From
seed 9001:

> Good. Coverage is 100% or near 100% for most weeks. Week of 2026-08-10 had only 16.7%
> reporting (firm_wide_gap: true), which is a filing artifact. **Now I need to identify the
> six trigger lists from the engagement rows:**
>
> *[calls `spawn_legs` with seven ids]*
>
> Perfect. Now I'll assemble the pack with all the data collected

It announces the six trigger lists and then never writes them. The Skill is explicit:

> **4. Choose what to examine. There are six triggers, and you must write out all six lists
> before calling anything.** … Write each one out, by name, even when it is empty.

Haiku does the filtering silently and gets it wrong. Sonnet writes the six lists out and gets
it right on all three seeds. That is the whole difference, and it is a nice demonstration of
why the instruction is phrased the way it is: **writing the list out is not documentation, it
is the mechanism.** An enumerated filter is a filter you can check; an unenumerated one is a
guess.

Note also which trigger goes missing most. Engagement 17 on 9001 and 9003, engagement 20 on
9003 — all trigger D, `end_date on or before period_end`. The date comparison is the one
Haiku drops first when it stops enumerating.

## Why this decides the sweep, not just the deep runs

On seed 9001 Haiku failed `examine.concentrated_engagement_examined` — it did not examine
engagement 29, sitting at 85.06% concentration.

That criterion **is the A/B's headline metric.** The experiment measures how often removing
trigger C costs the concentrated engagement its place in the union. If the baseline drops it
one seed in three for unrelated reasons, the noise floor is the same size as the effect, and
the chart measures the runner rather than the Skill edit.

So the escalation is not "the deep sweep needs Sonnet while triage stays on Haiku", which was
the shape the plan anticipated. It is the reverse of what makes intuitive sense: **the triage
sweep is precisely the one that cannot run on Haiku**, because triage is the only thing it
measures. Both sweeps run on Sonnet 4.5.

## What it costs

Measured, not estimated:

| | per run | sweep | total |
|---|---|---|---|
| triage, Sonnet | $0.151 | 15 seeds x 2 variants | ~$4.53 |
| deep, Sonnet | ~$1.00 | 3 seeds x 2 variants | ~$6.00 |
| deep, Haiku (gate) | $0.33 | 3 runs, spent | $0.99 |

Higher than the plan's $8, and the reason is worth stating rather than absorbing: the plan
costed the headline sweep on Haiku at $0.10 per run and Haiku cannot produce it. The finding
*is* the overspend.

## The sentence this buys

> Triage on this workflow needs Sonnet-class. Haiku executes the order of operations
> correctly — ledger, portfolio, coverage, fan-out, classify, build, publish — but it skips
> the instruction to write out the six trigger lists, and its silent filter misses roughly
> 40% of the engagements that should have been examined, including the concentrated one.
> Full assembly on Haiku would be fine if triage were handed to it.

That last clause is the actionable part, and it points at a cheaper architecture than either
model alone: **run triage on Sonnet and the twenty-odd detail legs on Haiku.** The legs are
where the token volume is and they are specified to compute nothing, which is exactly the
work a small model is safe doing. This harness can measure that split directly — `LEG_MODEL`
in `eval/config.py` is already a separate setting from `RUNNER` — and it is the first
experiment worth running after the A/B.

## Other defects the gate surfaced

Real failures, both worth keeping in the record:

- **Haiku, seed 9003** — `words.no_banned_vocabulary`: wrote "stalled" into an artifact. One
  of the 21 words, and the failure BizData's banned list exists to catch.
- **Sonnet, seed 9003** — `exceptions.cause_filled_or_declared`: left `cause` blank on rows 4
  and 18 and `recommended_action` blank on row 18. The Skill requires "not determinable from
  available data" where a cause cannot be sourced; a blank is not that.

Neither model is clean. The difference is that Sonnet's failures are in the annotation and
Haiku's are in the triage, and only one of those changes which engagements get looked at.
