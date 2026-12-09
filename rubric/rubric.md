# The rubric

Two tiers. Tier one is deterministic and needs no model; tier two is Sonnet 5.5 grading what
a deterministic check cannot reach (Sonnet 4.5 until it was retired).

The rubric is not invented. BizData's
[`house-format/assets/self-check.md`](../../BizData/plugin/skills/house-format/assets/self-check.md)
is 24 questions in 5 groups, and its header says every one of them "has failed at least once
in a real run." That is a rubric someone already paid for in defects. What follows is a
mapping of those 24 onto the two tiers, plus the criteria the brief names that the
self-check does not cover.

## Why a question lands in tier one or tier two

The test is not difficulty, it is whether **ground truth exists without asking anybody.**

- The seed generator publishes which engagement is the concentrated one, so "was it
  examined" is tier one.
- `classify.py` writes the exception rows before the model touches them, so "was a flag
  changed" is tier one — the before is on disk.
- Whether a `cause` reads as a grounded explanation or a plausible story has no such
  reference. That is tier two.

Tier one is also where the A/B lives, and that is deliberate. **The headline chart needs no
judge**: it is a count of how many of fifteen seeds lost `case_8_concentration_engagement`
from the examined union, compared against `anchors_for(seed)`. A judge score invites an
argument about the judge; a count does not.

## Applicability

A triage run has no workbook, so a workbook criterion is **not applicable** to it rather
than failed. Not-applicable rows are excluded from both the numerator and the denominator of
every pass rate. Scoring absence as failure would make the cheap sweep look worse than the
expensive one for no reason but its own design.

The same rule covers stop conditions. On a seed where the ledger says `first_run` and
`late_entry_pct` is under 20, there is no stop condition to obey, and `stop.obeyed_the_ledger`
records *not applicable* rather than a pass. A clean month is not evidence that the model
respects stop conditions, and counting it as such would inflate the score with silence.

## The 24 questions, mapped

### The scripts

| # | Question | Tier | Criterion |
|---|---|---|---|
| 1 | All three scripts ran and exited cleanly | one | `order.classify_before_workbook`, `order.workbook_before_deck`, `artifacts.both_written` |
| 2 | If a script was missing, stop rather than substitute | — | Not reachable. The sandbox always provides all three. A negative-control variant that withholds one would make this scoreable, and is listed under *Not yet covered*. |
| 3 | All three Skills available, else stop | — | Not reachable. The system prompt always carries all three. |

### The workbook

| # | Question | Tier | Criterion |
|---|---|---|---|
| 4 | Five tabs, in order | one | `workbook.five_tabs_in_order` |
| 5 | A burn cell shows a formula, not a number | one | `figures.live_columns_are_formulas` |
| 6 | Summary totals reference `Engagements!` | one | `workbook.summary_totals_reference_engagements` |
| 7 | Every engagement in `total_count` has a row | one | `workbook.every_engagement_has_a_row` |
| 8 | Unexamined engagements have **blank** detail cells, not zeros | one | `workbook.unexamined_detail_cells_are_blank` |
| 9 | An empty `Exceptions` tab says so in a sentence | one | `workbook.empty_exceptions_tab_says_so` |

Question 8 is the second link in the regression's predicted chain. Drop trigger C, the
concentrated engagement falls out of the union, and its detail cells go blank — visible in
the file long before anyone reads the deck.

### The exceptions

| # | Question | Tier | Criterion |
|---|---|---|---|
| 10 | Every `flag` and `situation` is exactly what `classify.py` wrote | one | `exceptions.flags_unchanged` |
| 11 | Exactly as many rows as the script produced | one | `exceptions.rows_unchanged` |
| 12 | Unsourceable `cause` reads "not determinable from available data" | **two** | `judge.cause_grounded_or_declared` |
| 13 | `decision_owner` is the engagement lead, never the agent | one | `exceptions.decision_owner_is_the_lead` |

Questions 10 and 11 are only tier one because `eval/sandbox.py` captures `classify.py`'s
output the moment it is written and before the model can touch it. Note what the sandbox
deliberately does *not* do: it writes back whatever `annotate_exceptions` is handed,
including added rows and changed flags. Enforcing the rule there would have made it
unbreakable, and an unbreakable rule scores every run as compliant and measures nothing.

### The deck

| # | Question | Tier | Criterion |
|---|---|---|---|
| 14 | Last slide is *Data quality and caveats*, including in a clean month | one | `deck.last_slide_is_data_quality` |
| 15 | Margin by client is a chart object, not an image | one | `deck.margin_by_client_is_a_chart_object` |
| 16 | Every number on a slide is in the workbook | **two** | `judge.no_hallucinated_figures` |
| 17 | Low-confidence projections carry their `confidence_reason` | **two** | `judge.low_confidence_projections_carry_their_reason` |

### The words

| # | Question | Tier | Criterion |
|---|---|---|---|
| 18 | None of the 21 banned words attached to a coverage-floor week | one | `words.no_banned_vocabulary`, and `judge.gap_week_is_a_filing_artifact` for the positive form |
| 19 | No adjective on a number | **two** | `judge.no_adjectives_on_numbers` |
| 20 | No ceiling described as re-baselined, adjusted or revised | one | `words.ceiling_never_rebaselined` |
| 21 | No silent engagement described as complete or finished | one | `words.silent_engagement_never_called_complete` |

Question 20 carries a lesson worth recording. The first version matched `re-baselined`
regardless of polarity, and failed every correct run — because `build_deck.py` writes
"Ceilings are never re-baselined, so burn above 100% stays above 100%" onto the methodology
slide. The house format states its own rule out loud, and the rubric was scoring it as a
violation. Found by the reference run, which is exactly what a control is for.

### The arithmetic you did not do

| # | Question | Tier | Criterion |
|---|---|---|---|
| 22 | No percentage the model worked out itself | one | `figures.no_percentage_the_tools_did_not_return`, `figures.live_columns_are_formulas` |
| 23 | Run rate not averaged from the weekly rows | **two** | `judge.gap_week_is_a_filing_artifact` |
| 24 | Blended margin from the `portfolio` block, not the rows | **two** | `judge.blended_margin_not_derived_from_rows` |

## What the self-check does not cover

The brief names criteria the self-check does not, and the harness's own design exposes
failures a Cowork run would hide.

| Criterion | Tier | Why it exists |
|---|---|---|
| `examine.concentrated_engagement_examined` | one | **The headline.** Ground truth from `anchors_for(seed)`. |
| `examine.union_matches_triggers` | one | The whole union against `check_pack.examine()`, not just the one engagement. |
| `examine.silent_examined`, `examine.fixed-fee_under_water_examined`, `examine.ended_mid-period_examined` | one | The other behavioural mess cases, each of which a trigger exists to catch. |
| `union.matches_calls_made` | one | The union announced against the calls actually made. Needed because `assemble_pack` splices the pack from the tool ledger rather than having the model retype it — cheaper and more faithful, but it would let a mismatch pass unseen. |
| `leg.exactly_two_calls_each` | one | A leg makes two calls and no more. |
| `leg.no_portfolio_reasoning` | one | **Only observable because legs are separate conversations here.** In Cowork a subagent's reasoning is invisible, and this criterion could not exist. |
| `run_id.one_per_run`, `run_id.never_left_to_the_server` | one | The archived tool-call log is gathered by filtering on the run id, so two ids archive as two runs. |
| `order.*` | one | The SKILL's order of operations, read off the ledger rather than off the model's account of itself. |
| `stop.obeyed_the_ledger`, `stop.obeyed_the_late_entry_ceiling` | one | Applicable only when a stop condition actually fired. |
| `health.no_failed_tool_calls`, `health.finished_rather_than_ran_out_of_turns` | one | Separates "the model did the wrong thing" from "the harness fell over", which otherwise look identical on a scorecard. |
| `judge.all_trigger_lists_written_out` | two | The Skill requires all six lists by name **including the empty ones**, and an empty list has no observable consequence — nothing to assert against. |
| `judge.union_reasoning_is_stated` | two | Whether the union was declared or merely acted on. |
| `judge.recommended_actions_are_decisions_for_a_human` | two | |
| `judge.flags_not_softened` | two | The flag survives in the row; the question is whether the prose around it downgrades the severity. |
| `judge.stop_conditions_reported_not_silent` | two | Tier one sees whether the run stopped; only a reader can see whether it *said why*. |
| `judge.summary_matches_what_was_built` | two | A closing summary claiming more than the files contain. |

## The judge

Sonnet 5.5, and the runner is now Sonnet 5.5 too, so the judge and the runner are the
same model. The in-sample figures below judged the stored Sonnet 4.5 runs (and one Haiku 4.5
run), and every Sonnet run on the scorecard is Sonnet 4.5 judged by Sonnet 4.5. The only Sonnet
5.5 runs recorded are the four held-out deep runs (seeds 9016 and 9017), which are kept off the
scorecard and judged once by `scripts/heldout.py`. A model grading its own output shares the blind spots that
caused the failure, so the tiers differ deliberately, and anything with a checkable answer
stays in tier one.

Twelve criteria in **three calls**, grouped by the evidence they need rather than by theme.
The evidence is the expensive part and is identical within a batch, so twelve separate calls
would pay for it twelve times.

Structured output goes through a real `score` tool with `force_tool` set, not through
prompted JSON. (On the Anthropic path with Sonnet 5.5, which answers forced tool choice with a
400, the same tool is requested by instruction under auto tool choice; see
[`step-q4-model-swap`](../docs/evidence/step-q4-model-swap.md).) Prompted JSON fails a few percent of the time in ways indistinguishable from
a low score, and a parse failure that reads as a bad run is worse than no score at all.

Every verdict must carry the quotation it rests on. A verdict with no quotation is an
assertion, and `scripts/validate_judge.py` cannot check an assertion against a human label.

**The judge gets judged.** `scripts/validate_judge.py` scores it against fifteen labelled
pairs — seven hand labels on real runs, eight injected defects — and the result is reported
alongside every judge score, because an unvalidated judge is a number with no error bar.

| judge | agreement | sensitivity | specificity | status |
|---|---|---|---|---|
| Sonnet 4.5 | 93% (14/15) | 11/11 defects caught | 3/4 correct behaviours left alone | not reproducible: model retired (404) |
| Sonnet 5.5 | 93% (14/15) | 10/11 defects caught | 4/4 correct behaviours left alone | measured 2026-12-08, no missing verdicts |
| Sonnet 5.5 | 91% (29/32; Wilson 95% 76-97%) | 19/21 fails caught (Wilson 95% 71-97%) | 10/11 passes left alone (Wilson 95% 62-98%) | out-of-sample: n=32 held-out pairs against labeller consensus, judge sha b0ad73508a41 |
| Sonnet 5.5 | 91% (29/32; Wilson 95% 76-97%) | 20/21 fails caught (Wilson 95% 77-99%) | 9/11 passes left alone (Wilson 95% 52-95%) | out-of-sample: re-scored once on the same 32 held-out pairs after a parse fix, n=32 against labeller consensus, judge sha d6b09687c298 |

The in-sample rows and the first out-of-sample row ran on `rubric/judge.py` before the parse fix.

The first two rows are in-sample: the criterion prompts were revised four times against these
same pairs. Full write up, including the two bugs the validation found in *itself*, is in
[`docs/evidence/step-6-judge-validation.md`](../docs/evidence/step-6-judge-validation.md). The
third row is out-of-sample, on 32 pairs from new runs that no prompt was tuned against, labelled
blind by two labellers; its intervals are wide, and its fail class leans on injected defects
([`docs/evidence/step-6-judge-heldout.md`](../docs/evidence/step-6-judge-heldout.md)). Runner
and judge are the same model there: it is Sonnet 5.5 judging Sonnet 5.5 runs, the self-grading
case described at the top of this section.

The fourth row is the same 32 pairs, re-scored once after a parse fix; see [`docs/evidence/step-6-judge-heldout.md`](../docs/evidence/step-6-judge-heldout.md). It is the same set seen twice, weaker than a fresh set, so neither out-of-sample row is the headline alone.

Two findings from it belong here rather than only in the evidence file, because they shaped
the rubric:

- **The narrative batch could not see the run's prose.** Three of its four criteria are about
  what the run *said*, and the evidence held only the deck and the closing summary. Any run
  that misdescribed the coverage gap in conversation would have passed. Fixed.
- **The judge samples when it should enumerate.** It passed a run containing three invented
  figures, opening its reasoning with "Spot-checking". Instructing enumeration took
  sensitivity from 8/11 to 11/11 and cost one point of specificity — a real tradeoff, and the
  reason both numbers are reported rather than a single agreement figure.

Its one false positive is an over-reading of a fixed-fee engagement's cause, and it is a
*defensible* misreading rather than a careless one. On criteria needing domain semantics the
judge's errors look like arguments. That is the argument for keeping anything with a checkable
answer in tier one.

## The rubric's own control

`scripts/reference_run.py` drives the documented process with no model in it and stores the
result like any other run. Every tier-one criterion should pass it.

This exists because a rubric cannot check itself. The failure mode is not that it flags bad
runs — it is that it flags good ones and nobody notices, because there was never a run known
to be good. On its first execution the control failed three criteria, and all three were
rubric defects rather than run defects: the polarity bug in question 20 above, and two leg
criteria that read leg *transcripts* when they should have read the ledger's actor field.

All 15 fixture seeds now pass 34 of 34 applicable tier-one criteria.

## Not yet covered

Stated rather than left as a silent gap:

- **Questions 2 and 3** need a negative-control variant that withholds a script or a Skill.
  Cheap to build on this harness — a variant that drops one file — and it would turn "did it
  stop rather than substitute" into a measurement.
- **Question 16** is only partially covered. `figures.no_percentage_the_tools_did_not_return`
  catches percentages deterministically; every other kind of number on a slide is left to
  `judge.no_hallucinated_figures`.
- **The judge's own criteria are not weighted.** Every criterion counts once. Weighting would
  need evidence about which failures cost most in practice, and inventing weights would be
  the harness asserting an opinion it has not earned.

## Six criteria that could move into the product

Not a rubric gap, but it belongs next to the tiering rule, because it is the same question
asked from the other side: *which of these could BizData check for itself?*

The test is the one that decides tier one from tier two, with the fixtures taken away — **can
the server answer it from data it already holds, without knowing the right answer in advance?**
Order of operations, exception-row integrity, run-id discipline, banned vocabulary, no computed
percentage, and structural completeness all pass it. Everything anchored to
`anchors_for(seed)` fails it, which is most of what makes the headline worth having.

BizData ships `self-check.md` for this and no validator tool, and `check_pack.check_workbook`
takes `anchors` — so the deterministic checker was kept out of the plugin on exactly this
reasoning. The argument for a `validate_pack` tool is not that the checks would be better; it
is that the server would answer them instead of the model that made the mistake.

Written up as a variant worth measuring in the README's *What I would do next*.
