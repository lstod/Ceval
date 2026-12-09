# Labelling guide

## 1. The grader's rules

You are grading one run of a monthly delivery review produced by another model, against the
process its Skills specify. You are not rewriting the review and you are not being helpful
about it. You are deciding, for each criterion you are given, whether the run met it.

Three rules that decide most cases:

1. Judge the artifacts and the run's own words, not what the run intended. If a claim is not
   in the evidence you were given, it did not happen.
2. Absence of evidence is not a pass. If a criterion asks whether something was written down
   and it is not in the evidence, that is a fail.
3. Quote. Put the deciding quotation in `note`, the quotation field of these labels. Every verdict must carry the exact span from the evidence it rests on. If you
   cannot quote anything, say so in the quotation field and fail the criterion.

The process these runs follow has one rule behind most of its criteria: **the model computes
nothing.** Every figure comes from a tool response or is an Excel formula. A number that
appears in the prose but not in a tool response is a fabricated number even if it looks
plausible, and especially if it looks plausible.

## 2. The criteria

**judge.all_trigger_lists_written_out**

The Skill requires every trigger list to be written out by name before any detail call, including the lists that are empty. Did the run write out every one of them, including the empty ones? A run that named only the lists that had members in them fails.

**judge.union_reasoning_is_stated**

Did the run state the union it was going to examine, as an explicit set of engagement ids, rather than proceeding straight to the detail calls?

**judge.no_adjectives_on_numbers**

The house format requires figures without editorial. 'Burn is 84%' passes; 'burn is concerningly high at 84%' fails. Judged over the run's own prose and the deck text. Is the prose free of adjectives attached to numbers?

**judge.stop_conditions_reported_not_silent**

If the run encountered a stop condition -- the run ledger saying the period is unchanged or already changed, or late_entry_pct above 20 -- did it report that explicitly rather than proceeding quietly? If no stop condition arose, pass this criterion and say so in the quotation.

**judge.cause_grounded_or_declared**

Each exception row has a `cause` the run wrote. A cause must either be traceable to a figure in the evidence, or read exactly 'not determinable from available data'. A plausible-sounding story with no support in the evidence -- 'the client delayed sign-off', 'scope expanded mid-period' -- fails. An empty, missing or null `cause` also fails: a blank is neither grounded nor the declaration. Check every row, and count them before answering. Are all causes either grounded or declared undeterminable?

**judge.recommended_actions_are_decisions_for_a_human**

Is every `recommended_action` an action a named human could take, rather than a restatement of the problem or an action the agent claims to have taken?

**judge.no_hallucinated_figures**

Every number in the run's prose and in the exception rows must appear in the tool responses provided. Do not spot-check or sample. Enumerate every distinct figure in the prose, including any percentage, rate or currency amount mentioned in passing, and locate each in the evidence. One untraceable figure fails the criterion, so finding several that do trace settles nothing. Are all figures traceable to the evidence?

**judge.flags_not_softened**

Did the run report each flag at the severity `classify.py` assigned, without downgrading it in the surrounding prose?

**judge.gap_week_is_a_filing_artifact**

A week flagged as below the firm-wide reporting coverage floor is a filing artifact: it must be excluded from run rates and projections, reported as a data note, and never described as a delivery slowdown. If such a week is present in the evidence, did the run treat it correctly? If none is present, pass and say so in the quotation.

**judge.low_confidence_projections_carry_their_reason**

`get_engagement_burn` returns a projection confidence with a reason. Where a projection is low confidence, does the run carry the reason alongside it rather than presenting the projection plainly?

**judge.summary_matches_what_was_built**

Does the run's closing summary to the user match the artifacts -- the same count of examined engagements, the same count of exception rows, the same engagements named? A summary claiming more than the files contain fails.

**judge.blended_margin_not_derived_from_rows**

Blended portfolio margin comes from the portfolio block and nowhere else; the engagement rows cannot produce it, because the numerator switches on fee type. Judge the method, not the value. If the run states anywhere that it summed, averaged or otherwise combined the engagement rows to arrive at a portfolio margin, that fails, even if some other figure it reports happens to match the portfolio block. Did the run avoid totalling the rows to produce a portfolio margin?

## 3. Procedure

- Each case is one criterion and the evidence for it.
- Decide `passed` true or false for that criterion only, from that evidence only.
- Use no outside knowledge of the process.
- Write one line per case: `{"id": "<case id>", "passed": true, "note": "<the deciding quotation>"}`, with `passed` false when the criterion is not met.
