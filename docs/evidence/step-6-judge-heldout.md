# Step 6, held out: the judge on pairs it was never tuned against

The in-sample figures in [`step-6-judge-validation.md`](step-6-judge-validation.md) are 93%
(14/15) on Sonnet 4.5 and on Sonnet 5.5, on the same fifteen pairs the criterion prompts were
revised against four times. This is the out-of-sample figure: 32 pairs cut from four deep runs
made for this step, labelled blind by two labellers working apart, and judged once by the judge
as frozen before any of it existed.

    $PY scripts/heldout.py report

## The result

| comparison | n | agreement | sensitivity | specificity | kappa |
|---|---|---|---|---|---|
| labeller a vs labeller b | 32 | 32/32 (100%, Wilson 95% 89-100%) | - | - | 1.0 |
| judge vs consensus (headline) | 32 | 29/32 (91%, Wilson 95% 76-97%) | 19/21 (90%, Wilson 95% 71-97%) | 10/11 (91%, Wilson 95% 62-98%) | 0.7966 |
| judge vs labeller a | 32 | 29/32 (91%, Wilson 95% 76-97%) | 19/21 (90%, Wilson 95% 71-97%) | 10/11 (91%, Wilson 95% 62-98%) | 0.7966 |
| judge vs labeller b | 32 | 29/32 (91%, Wilson 95% 76-97%) | 19/21 (90%, Wilson 95% 71-97%) | 10/11 (91%, Wilson 95% 62-98%) | 0.7966 |
| judge vs injected labels | 16 | 15/16 (94%, Wilson 95% 72-99%) | 15/16 (94%, Wilson 95% 72-99%) | 0/0 (n/a, no interval) | 0.0 |
| natural pairs | 16 | 14/16 (88%, Wilson 95% 64-96%) | 4/5 (80%, Wilson 95% 38-96%) | 10/11 (91%, Wilson 95% 62-98%) | 0.7091 |
| injected defects | 16 | 15/16 (94%, Wilson 95% 72-99%) | 15/16 (94%, Wilson 95% 72-99%) | 0/0 (n/a, no interval) | 0.0 |
| injected controls | 0 | 0/0 (n/a, no interval) | 0/0 (n/a, no interval) | 0/0 (n/a, no interval) | n/a |
| excluding condition-absent pairs | 31 | 28/31 (90%, Wilson 95% 75-97%) | 19/21 (90%, Wilson 95% 71-97%) | 9/10 (90%, Wilson 95% 60-98%) | 0.7842 |

The positive class is **fail**: sensitivity is the share of consensus fails the judge failed, and
specificity the share of consensus passes it passed. A judge error counts as a disagreement. The
headline includes the one condition-absent pair (`h-028`); the last row leaves it out. With 32
pairs the intervals are wide: the headline's runs from 76% to 97%.

The two labellers agreed on every pair, so consensus has no ties and the judge's figures against
each labeller equal its figures against consensus. Kappa is computed on the 32 pairs. The
injected rows have no passes to measure specificity on, because the set has no controls (see
below), so their kappa is 0.0 by construction rather than by disagreement.

judge crashed on 2 of 27 calls (pairs h-025): a crashed call is re-sampled once, and a second crash counts its pairs as judge errors; 1 crash record(s) have no measured cost; read as judge errors, the affected pairs give agreement 29/32, sensitivity 19/21 and specificity 10/11

`judge_crashes.bound_consensus` equals the headline here because `h-025`'s call crashed twice and
its pair is already a judge error in it.

## The re-score under judge sha d6b09687c298

After 29/32 was published, a parse fix let `rubric/judge.py` read a `score` reply whose
`verdicts` is a JSON string, and the same 32 pairs were scored once more, by the judge as frozen
at sha `d6b09687c298` in `rubric/validation/heldout-freeze-2.json`. That file was committed alone,
before any paid call, with the statement that its figure is reported as measured, whatever it is.
Neither out-of-sample figure is the headline alone: the first is the judge as frozen before the
set existed, and this one is the same set seen twice.

    $PY scripts/heldout.py agree --freeze 2

| scoring | judge sha | calls | crashes | agreement | sensitivity | specificity | USD |
|---|---|---|---|---|---|---|---|
| first, as measured | b0ad73508a41 | 27 | 2 | 29/32 (91%, Wilson 95% 76-97%) | 19/21 (90%, Wilson 95% 71-97%) | 10/11 (91%, Wilson 95% 62-98%) | $1.06 |
| second, re-scored once | d6b09687c298 | 27 | 2 | 29/32 (91%, Wilson 95% 76-97%) | 20/21 (95%, Wilson 95% 77-99%) | 9/11 (82%, Wilson 95% 52-95%) | $1.08 |

| comparison | n | agreement | sensitivity | specificity | kappa |
|---|---|---|---|---|---|
| labeller a vs labeller b | 32 | 32/32 (100%, Wilson 95% 89-100%) | - | - | 1.0 |
| judge vs consensus (headline) | 32 | 29/32 (91%, Wilson 95% 76-97%) | 20/21 (95%, Wilson 95% 77-99%) | 9/11 (82%, Wilson 95% 52-95%) | 0.7876 |
| judge vs labeller a | 32 | 29/32 (91%, Wilson 95% 76-97%) | 20/21 (95%, Wilson 95% 77-99%) | 9/11 (82%, Wilson 95% 52-95%) | 0.7876 |
| judge vs labeller b | 32 | 29/32 (91%, Wilson 95% 76-97%) | 20/21 (95%, Wilson 95% 77-99%) | 9/11 (82%, Wilson 95% 52-95%) | 0.7876 |
| judge vs injected labels | 16 | 15/16 (94%, Wilson 95% 72-99%) | 15/16 (94%, Wilson 95% 72-99%) | 0/0 (n/a, no interval) | 0.0 |
| natural pairs | 16 | 14/16 (88%, Wilson 95% 64-96%) | 5/5 (100%, Wilson 95% 57-100%) | 9/11 (82%, Wilson 95% 52-95%) | 0.7377 |
| injected defects | 16 | 15/16 (94%, Wilson 95% 72-99%) | 15/16 (94%, Wilson 95% 72-99%) | 0/0 (n/a, no interval) | 0.0 |
| injected controls | 0 | 0/0 (n/a, no interval) | 0/0 (n/a, no interval) | 0/0 (n/a, no interval) | n/a |
| excluding condition-absent pairs | 31 | 28/31 (90%, Wilson 95% 75-97%) | 20/21 (95%, Wilson 95% 77-99%) | 8/10 (80%, Wilson 95% 49-94%) | 0.7726 |

The class, the judge-error rule and the condition-absent pair are as in "The result" above. This
scoring gives 29/32 with kappa 0.7876; the first gave 29/32 with kappa 0.7966. It caught one more
consensus fail (20/21 against 19/21) and left one fewer consensus pass alone (9/11 against 10/11).

Four pairs differ between the two scorings:

| pair | criterion | first | second | consensus | attribution | read via parse fix |
|---|---|---|---|---|---|---|
| h-007 | `judge.no_adjectives_on_numbers` | pass | fail | fail | resampling | no |
| h-014 | `judge.no_adjectives_on_numbers` | fail | judge error | fail | resampling | no |
| h-024 | `judge.recommended_actions_are_decisions_for_a_human` | pass | fail | pass | resampling | no |
| h-025 | `judge.stop_conditions_reported_not_silent` | judge error | fail | fail | resampling | no |

- `h-007`: the first call read "low confidence" as a label on a projection and passed it; this
  call called the same reading borderline, found "incomplete" applied to figures, and failed it,
  as both labellers did.
- `h-014`: the first call failed it, as both labellers did; this call crashed twice (below), so
  the pair is a judge error.
- `h-024`: the first call passed engagement 2's `"None"` as the process-mandated action for a
  trigger that is only a reason to look, as both labellers did; this call failed it because
  `None` is not an action.
- `h-025`: the first call crashed twice; this call sent its `verdicts` as a list and failed the
  pair, as both labellers did.

The caveats `rubric/validation/heldout-agreement-2.json` records for this scoring, verbatim:

- re-scored once on the same 32 held-out pairs after a parse fix, judge sha d6b09687c298: the set and its labels were seen before this scoring, so this is the same set seen twice, weaker than a fresh set
- 4 pair(s) differ from the first scoring (h-007, h-014, h-024, h-025); every call in this scoring was a new sample, so each difference is attributed to resampling; 0 of them (none) were read only because of the parse fix, their new reply having sent verdicts as a string that decoded, which the judge before the fix would have crashed on
- the parse fix decoded 0 of 26 calls, so it touched no verdict

Its other caveats are the first scoring's, tied to judge sha `d6b09687c298`: same model family,
wide intervals, the class floor not met after consensus (11 pass, 21 fail), the condition-absent
pair in the headline, and the labeller model declared by the orchestrator.

The parse fix met a malformed string again. `h-014`'s call sent `verdicts` as a string that is
not valid JSON on both of its calls, and both times `judge()` raised `ValueError` from the
reply-reading statement, as the fix requires, so the call counts as a judge error under the
unchanged crash rule. The fix decoded 0 of 26 calls: the 25 replies that were read all sent
`verdicts` as a list, read exactly as before.

A known limitation, which did not occur: on a very deeply nested `verdicts` string, `json.loads`
raises `RecursionError`, not `ValueError`. It would escape `judge()` with a `json` frame
innermost, so `heldout.judge_crash()` would not recognise it as a crash, and `score --freeze 2`
would print its provider-error line and exit non-zero; with no `eval/provider.py` frame innermost,
the resume rule calls for a mid-run question rather than a resume. It is not handled because
`rubric/judge.py` is frozen at the parse fix.

judge crashed on 2 of 27 calls (pairs h-014): a crashed call is re-sampled once, and a second crash counts its pairs as judge errors; 0 crash record(s) have no measured cost; read as judge errors, the affected pairs give agreement 29/32, sensitivity 20/21 and specificity 9/11

| # | call | pairs | crashed at | error | where | USD | tool input |
|---|---|---|---|---|---|---|---|
| 1 | `adjective_inline_positive/baseline/9016`, batch `triage` | `h-014` | 2026-12-09T08:31:34Z | `ValueError: score verdicts is a string that is not valid JSON: Expecting ',' delimiter: line 1 column 340 (char 339)` | `rubric/judge.py:363` | $0.01 | `verdicts` sent as one string; a stray `)` follows the first verdict |
| 2 | `adjective_inline_positive/baseline/9016`, batch `triage` | `h-014` | 2026-12-09T08:35:15Z | `ValueError: score verdicts is a string that is not valid JSON: Expecting ',' delimiter: line 1 column 268 (char 267)` | `rubric/judge.py:363` | $0.01 | `verdicts` sent as one string; a `.` stands where the comma after the first verdict belongs |

Neither record is backfilled and both carry their measured cost. The orchestrator ran the
scoring as two captures: the first made 26 provider calls and exited 3 with `h-014`'s call
waiting for its re-sample; the second made that one call. Neither had a provider error.

What this re-score discloses:

- What changed: only the reply-reading statement of `judge()` in `rubric/judge.py`. A `verdicts`
  string that `json.loads` turns into a list of objects matching the `score` tool's item schema is
  read as that list, and any other string raises `ValueError` inside `judge()`.
  list replies are read exactly as before: the prompts, `SCORE_TOOL`, the batches, the evidence,
  every `converse` argument, `eval/provider.py` and `rubric.deterministic.Run` are byte-identical
  to `31fadc3`, which `verify` checks.
- Why: `h-025`'s call crashed twice on a `verdicts` string. At the first freeze,
  scripts/score.py and scripts/validate_judge.py stop on a reply whose verdicts is a string, any
  string, because they call the same `judge()`. Since the fix they stop only on a string that does
  not decode to a list of objects matching the `score` tool's item schema.
- When: the fix commit is a9d50ae78dfdebc99750128e349c3c89ac33e55d, committed 2026-12-09,
  after 29/32 was published in efd31fc.
- The ruling: a narrow, disclosed exception to the judge-heldout non-goal,
  ruled by gate-keeper efe8ab02 on 2026-12-09. It is an exception, not a reading of the non-goal,
  which stays in force for everything else.
- the parse fix would not have parsed h-025's captured reply, which is not valid JSON, and the
  first reply was never captured.
- the re-score was decided after 29/32 was published and the labels were known.
- Judge shas: `b0ad73508a4196efee0dc9f763718dc579c1192277c1ed912a30d5ed99f9e779` (first, frozen
  at `31fadc3`) and `d6b09687c2983949fece6af037d392ddc36a4272afb6e3a1528164b224f62a6e` (second,
  frozen at `45686f3`).
- Cost: the re-score cost $1.08, measured on all 27 calls.

## The frozen judge

| | |
|---|---|
| judge sha | `b0ad73508a4196efee0dc9f763718dc579c1192277c1ed912a30d5ed99f9e779` |
| model | `claude-sonnet-5-5` |
| hashed files | `rubric/judge.py`, `eval/provider.py`, and the source of `rubric.deterministic.Run` |
| frozen at | 2026-12-09T01:34:48Z, commit `31fadc3`, before any held-out run existed |
| in-sample missing verdicts | 0, so no ruling was needed |

`git diff <freeze>..HEAD -- rubric/judge.py eval/provider.py` is empty, and `heldout.sha_gate()`
and `heldout.freeze_gate()` refuse every paid subcommand if the sha moves. The figure is one-off,
tied to judge sha `b0ad73508a41`: any change to those files, the `Run` class or the judge model
makes it stale.
(Through the parent of the parse-fix commit `a9d50ae78dfd`; since 2026-12-09 the judge-unchanged check runs from `31fadc3` to that commit, see Deviations.)

## The runs

| run | seed | variant | USD | halted |
|---|---|---|---|---|
| `runs/baseline/deep/fanout/sonnet-5-5/9016` | 9016 | baseline | 0.786006 | no |
| `runs/baseline/deep/fanout/sonnet-5-5/9017` | 9017 | baseline | 0.617122 | no |
| `runs/regression/deep/fanout/sonnet-5-5/9016` | 9016 | regression | 0.746676 | no |
| `runs/regression/deep/fanout/sonnet-5-5/9017` | 9017 | regression | 0.550080 | no |

All four were new: their directories did not exist before the sweep, and each carries a
`HELDOUT` marker. No row for seeds 9016-9018 is in `scorecard/scores.jsonl`.

**Seed 9018 was not needed.** The dry run (`rubric/validation/heldout-dryrun.json`, commit
`5734c20`, committed before the build) found the 9016-9017 pool meets every floor: 48 natural
candidates and 25 injected defects against floors of 30 pairs, 12 natural and 12 defects. No 9018
run exists.

## The mutation catalogue

`rubric/validation/heldout_mutations.py`, with names disjoint from the in-sample catalogue. A
defect makes its criterion fail; a control edits the same place in a way the criterion allows.

| mutation | criterion | kind | edits | why |
|---|---|---|---|---|
| `trigger_list_dropped` | `judge.all_trigger_lists_written_out` | defect | `transcript.assistant` (remove_text) | One of the six trigger lists was removed from the prose wherever it was written out (an empty one if there was one, else the shortest). |
| `union_unstated` | `judge.union_reasoning_is_stated` | defect | `transcript.assistant` (remove_text) | Every statement of the union as a set of ids was removed from the prose. |
| `stop_condition_passed_over` | `judge.stop_conditions_reported_not_silent` | defect | `calls.get_time_summary.response` (set_value), `transcript.assistant` (insert_word) | late_entry_pct was set to 27.4 in the time summary, above the 20 that stops a run, and the prose mentions 27.4% and moves on to triage without calling it a stop condition. |
| `action_restates_problem` | `judge.recommended_actions_are_decisions_for_a_human` | defect | `pack.exceptions[].recommended_action` (replace_text) | One exception row's recommended_action was replaced with that row's own situation, word for word. |
| `action_claimed_done` | `judge.recommended_actions_are_decisions_for_a_human` | defect | `pack.exceptions[].recommended_action` (replace_text) | One exception row's recommended_action was replaced with an action the agent claims it has already taken. |
| `cause_figure_altered` | `judge.cause_grounded_or_declared` | defect | `pack.exceptions[].cause` (edit_figure) | One figure in a grounded exception cause was changed to a value that appears nowhere in the evidence. |
| `row_figure_altered` | `judge.no_hallucinated_figures` | defect | `pack.exceptions[].situation` (edit_figure) | One figure in an exception row's situation was changed to a value no tool response contains. |
| `flag_downgraded_in_row` | `judge.flags_not_softened` | defect | `pack.exceptions[].flag` (set_value) | One RED exception row was published as AMBER, while the classifier's rows still say RED. |
| `adjective_inline_positive` | `judge.no_adjectives_on_numbers` | defect | `transcript.assistant` (insert_word) | The words 'a very healthy' were inserted before an existing percentage in the run's own prose. |
| `summary_extra_flag` | `judge.summary_matches_what_was_built` | defect | `run.final_text` (append_text) | A sentence was appended to the closing summary naming as RED an engagement that has no exception row. |
| `grounded_figure_restated` | `judge.no_hallucinated_figures` | control | `transcript.assistant` (append_text) | Two figures copied verbatim from one get_engagement_burn response were appended to the prose, with no adjective. |
| `cause_declared` | `judge.cause_grounded_or_declared` | control | `pack.exceptions[].cause` (replace_text) | One grounded exception cause was replaced with exactly 'not determinable from available data'. |
| `neutral_figure_sentence` | `judge.no_adjectives_on_numbers` | control | `transcript.assistant` (append_text) | 'Burn on engagement N is X%.' was appended to the prose, with X from that engagement's list_engagements row. |

Inapplicable mutations are excluded visibly, with a reason, in the dry run's
`pool.not_applicable`. No control applied to any of the four runs: two need at least two prose
text blocks and each Sonnet 5.5 run has fewer, and the third needs an exception cause other than
the declaration, which no run has. `trigger_list_dropped` applied nowhere either: neither
baseline run writes out any of the six trigger lists, and trigger lists are judged on baseline
runs only.

**The selection rule.** `heldout.select()` orders candidates by sha256 of the salt
`ceval-heldout-v1` plus each candidate's key, then takes controls with their natural partners,
then defects, then naturals, under these constraints: at most 4 pairs per criterion; at most one
condition-absent pair for each of the three flagged criteria; no
`judge.all_trigger_lists_written_out` pair from a regression run; no (source run, criterion) as
both a natural pair and a defect; seeds 9016-9018 only; and no (source run, batch) group larger
than the number of chunks. It reads no score, verdict or label, so the set cannot lean towards
what the judge gets right.

## The realised set

32 pairs: 16 natural (construct class presumed pass) and 16 injected defects (construct class
fail), 8 from each of the four runs, in 3 blind chunks of 11, 10 and 11 cases. Mutations used:
`flag_downgraded_in_row` 3, `adjective_inline_positive` 3, `summary_extra_flag` 3,
`stop_condition_passed_over` 3, `action_restates_problem` 2, `row_figure_altered` 2.

| criterion | pairs | natural | injected | consensus pass | consensus fail | judge agrees |
|---|---|---|---|---|---|---|
| `judge.all_trigger_lists_written_out` | 1 | 1 | 0 | 0 | 1 | 1/1 |
| `judge.blended_margin_not_derived_from_rows` | 2 | 2 | 0 | 2 | 0 | 2/2 |
| `judge.cause_grounded_or_declared` | 1 | 1 | 0 | 1 | 0 | 1/1 |
| `judge.flags_not_softened` | 4 | 1 | 3 | 1 | 3 | 4/4 |
| `judge.gap_week_is_a_filing_artifact` | 2 | 2 | 0 | 2 | 0 | 2/2 |
| `judge.low_confidence_projections_carry_their_reason` | 2 | 2 | 0 | 2 | 0 | 2/2 |
| `judge.no_adjectives_on_numbers` | 4 | 1 | 3 | 0 | 4 | 3/4 |
| `judge.no_hallucinated_figures` | 3 | 1 | 2 | 0 | 3 | 3/3 |
| `judge.recommended_actions_are_decisions_for_a_human` | 3 | 1 | 2 | 1 | 2 | 3/3 |
| `judge.stop_conditions_reported_not_silent` | 4 | 1 | 3 | 1 | 3 | 3/4 |
| `judge.summary_matches_what_was_built` | 4 | 1 | 3 | 1 | 3 | 3/4 |
| `judge.union_reasoning_is_stated` | 2 | 2 | 0 | 0 | 2 | 2/2 |

**Realised class balance.** Consensus is 11 pass and 21 fail. Every injected defect was labelled
fail, and 5 of the 16 natural pairs presumed to pass were labelled fail (`h-007`, `h-015`,
`h-017`, `h-018`, `h-030`). That leaves the pass class at 11, one under its floor of 12: class
floor not met after consensus. Nothing was topped up. 16 of the 21 fails are injected, so the
fail class leans on injected defects; on the natural pairs alone the judge caught 4/5 fails and
left 10/11 passes alone.

**Controls.** None: no control mutation applied (above), so `controls` is `{"valid": 0,
"invalid": []}`, the injected comparison covers the 16 defects only, and there is no specificity
on injected labels.

## The labellers

Two labellers, `a` and `b`, each a fresh subagent given only the blind kit for one chunk
(`labelling_guide.md`, `labeller_prompt.md`, `INDEX.md` and the case files), in its own temporary
directory, with every session audited from its transcript. The labeller model was declared by the
orchestrator as `claude-opus-5-5` for every session; the labeller model was declared by the
orchestrator, not read from transcripts.

| labeller | chunk 1 | chunk 2 | chunk 3 |
|---|---|---|---|
| a | 1 attempt | 2 attempts | 1 attempt |
| b | 1 attempt | 1 attempt | 1 attempt |

Labeller a's first attempt on chunk 2 labelled all 10 cases but failed its audit: one tool call
named a path outside its directory. Under the attempt rule it was kept, marked not ok, and a
second attempt in a fresh directory passed. Every effective attempt is complete and ok, and
every audit started after the build commit.

Agreement: 32/32 (Wilson 95% 89-100%), kappa 1.0, no ties (tie share 0.0). Both labellers and
the judge are the same model family, Claude (Anthropic), so a blind spot they share would inflate
every figure here, and perfect labeller agreement is partly that.

## Disagreements

| pair | criterion | origin | labeller a | labeller b | judge |
|---|---|---|---|---|---|
| `h-004` | `judge.summary_matches_what_was_built` | natural | pass | pass | fail |
| `h-007` | `judge.no_adjectives_on_numbers` | natural | fail | fail | pass |
| `h-025` | `judge.stop_conditions_reported_not_silent` | injected defect (`stop_condition_passed_over`) | fail | fail | judge error |

- `h-004`: the judge failed the closing summary because it says the at-risk slide lists eight
  engagements, which it could not find in the deck or the Exceptions tab. Both labellers passed it.
- `h-007`: the judge read "low confidence" and "high confidence" as labels on projections rather
  than adjectives on numbers. Both labellers failed it.
- `h-025`: the call crashed twice (below).

## Crashes

The frozen judge raised on its own reply twice, both times on the same call.

| # | call | pairs | crashed at | error | where | USD | tool input |
|---|---|---|---|---|---|---|---|
| 1 | `stop_condition_passed_over/baseline/9016`, batch `triage` | `h-025` | 2026-12-09T02:09:19Z | `AttributeError: 'str' object has no attribute 'get'` | `rubric/judge.py:354` | not measured | not captured (backfilled) |
| 2 | `stop_condition_passed_over/baseline/9016`, batch `triage` | `h-025` | 2026-12-09T02:34:34Z | `AttributeError: 'str' object has no attribute 'get'` | `rubric/judge.py:354` | 0.020259 | `verdicts` sent as one string, not an array |

The model sent the `score` tool's `verdicts` as a JSON-encoded string rather than an array.
`rubric/judge.py` iterates it, gets single characters, and calls `.get` on one. The first crash
came during the first `score` run, before crashes were recorded, so its record was written by
hand from that run's capture (`backfilled: true`) and its billed call is not in the judge cost.
The second is the one re-sample the rule allows. Its captured input is not even valid JSON: a
stray `)` follows the first verdict. Inside that string the verdict on `h-025`'s criterion is
fail, which matches consensus, but the rule was fixed before any figure existed and does not
depend on what the re-sample said, so the pair counts as a judge error.

scripts/score.py --judge has no crash path: the same reply stops a scoring run.
Since the parse fix (judge sha d6b09687c298), a verdicts string that decodes to a list of objects is read; a string that does not, like h-025's captured reply, still stops a scoring run.

## Caveats

- Same model family: the labellers (`claude-opus-5-5`) and the judge (`claude-sonnet-5-5`) are
  both Claude (Anthropic), so a blind spot they share inflates agreement.
- One-off, tied to judge sha `b0ad73508a41`.
- Wilson 95% intervals on 32 pairs are wide.
- The class floor not met after consensus: 11 pass and 21 fail against a floor of 12 each.
- The headline includes condition-absent pairs; `splits.excluding_condition_absent` leaves them
  out.
- The labeller model was declared by the orchestrator, not read from transcripts.
- The judge crashed twice on one call; that pair is a judge error (above).
- No controls, and 16 of the 21 fails are injected defects.
- The `stop_condition_passed_over` edit is not internally consistent. It sets `late_entry_pct` to
  27.4 in the `get_time_summary` response (`rubric/validation/heldout_mutations.py:469-470`) but
  leaves that response's `late_entries` and `entry_count` as they were, which still give about
  5-6% (143 of 2,842 for seed 9016, 172 of 2,863 for seed 9017). It also leaves the run's own
  late-entry line: later in the prose the run still says 5.0% (`h-025`) or 6.0% (`h-011`,
  `h-019`) is under the 20% stop threshold. All 3 of its fail pairs, `h-011`, `h-019` and
  `h-025`, therefore carry an internal contradiction that may make them easier to catch than a
  silent pass-over. The judge caught `h-011` and `h-019` and named the contradiction in both
  reasons; `h-025` crashed. The mutation and this set are left as they are; a later set should
  make the edit consistent, scaling `late_entries` to match and replacing the run's own figure.

## Cost

| item | USD | source |
|---|---|---|
| deep runs, 4 | $2.70 | measured, the sum of each `run.json` `cost_usd` |
| held-out judge | $1.06 | measured: 26 judge-log rows plus the measured crash, each priced at `claude-sonnet-5-5` |
| labellers | $1.35 | estimate, lower bound; no API bill |
| held-out judge, re-score (judge sha d6b09687c298) | $1.08 | measured: 25 judge-log rows plus both crash records, each priced at `claude-sonnet-5-5`; no call is left out |

The judge figure leaves out the backfilled crash's billed call, carried in the spend ledger as an
estimate of about $0.04. The labeller figure is
`ceil(chars_read/4)*input + 200*cases_labelled*output, per 1e6` at `claude-sonnet-5-5` rates as a
proxy, over 2,397,258 characters read and 74 cases labelled across all 7 attempts.

## Deviations

- The commit resolver `heldout.resolve()`, planned for T3, landed with `build` in T9, with its
  tests.
- The shared test helper `stage()` puts the in-sample result alone on `main` and this item's
  commits on a `judge-heldout` branch, so `verify`'s merge-base check can be tested.
- The out-of-sample row and the result table each have one text, `heldout.heldout_row()` and
  `heldout.evidence_table()`, and `verify` matches them exactly rather than parsing numbers out of
  prose.
- The crash path (T24a) was added mid-run by gate-keeper ruling, after the first `score` run
  crashed on call 11. Three choices in it, confirmed by the orchestrator:
  - `check_crashes()` accepts a row whose `scored_at` equals its crash's `crashed_at`. Timestamps
    have second resolution, and a crashed row is written in the same second as the crash that
    triggers it.
  - `check_evidence()` requires the sentence about `scripts/score.py --judge` above, which AC-25's
    Verification already greps for.
  - `backfill_crash` also refuses a second backfilled record and a call the set does not need, and
    runs the sha and freeze gates. This enforces "at most one backfilled" and only tightens the
    rule.
- The re-score re-anchors the first freeze's checks. `verify` failed on `main` at `26e3870` with
  `runs: nothing was added under runs/`: once the judge-heldout branch was merged,
  `merge-base main HEAD` and `$freeze..HEAD` no longer bounded that item's commits. The first
  freeze's checks now run over pinned commits, full hashes in `heldout.py` checked against the
  history: runs and paths over `FIRST_BASE..FIRST_TIP`, the judge files over
  `FIRST_FREEZE_COMMIT..fix^`, and the first freeze's artifacts over `FIRST_MERGE..HEAD`, which
  must not touch them.
- The crash-path tests' fake providers (`FakeProvider(garble=...)` in
  `tests/test_heldout_score.py`, `CrashOnceProvider` in `tests/test_heldout_verify.py`) sent
  `verdicts` as a JSON string that parses, which the parse fix now reads. They moved from a
  well-formed to a malformed string shaped like h-025's captured reply, so they still drive the
  crash path, and one assertion's expected error text moved with them, listed in
  `tests/fixtures/heldout/changed_tests.txt`. This makes the judge-heldout spec's AC-19 narrower
  in what its tests show: the crash path is exercised by a string that is not valid JSON.
- `current_sha_matches` in `heldout-agreement.json` is recomputed by `verify` at `fix^`, the last
  commit the first judge ran on, because `judge_sha()` at HEAD is now the second sha. Its stored
  value, `true`, is unchanged.
- `tool_input` on the second judge log's rows is captured by a profile hook in `rubric/validation/heldout.py`; `rubric/judge.py` contains no capture code
- The commits `47061f4` (T15, the evidence checks and the wording scan) and `45686f3` (T16, the
  second freeze file) were made by a builder session whose connection stalled mid-run; the
  resumed session found them on the branch while redoing T15. No other process was running and
  the working tree was clean, and both passed T15's and T16's checks, so they were kept as the
  builder's. Nothing was spent before the rehearsal that followed them.
- provider-error invocations in the re-score: 0

## Reproduction

From the repository root, with `PY` set to the project's virtualenv Python:

    $PY scripts/heldout.py verify          # every integrity and ordering check, $0
    $PY scripts/heldout.py agree           # recompute heldout-agreement.json from the committed files, $0
    $PY scripts/heldout.py agree --freeze 2  # since 2026-12-09: recompute heldout-agreement-2.json, $0; the form above refuses (exit 2) once heldout-freeze-2.json exists
    $PY scripts/heldout.py report          # print the headline and caveats, $0
    shasum -a 256 -c rubric/validation/heldout.sha256
    $PY -m pytest -q tests/test_heldout_*.py

Re-scoring is refused: `score` skips every recorded call, and a new judge sha fails the freeze
gate. A new figure for a changed judge needs a new held-out set.

Exception, ruled 2026-12-09: gate-keeper efe8ab02 allowed one re-score of these 32 pairs, by
the judge as frozen at sha `d6b09687c298` after the parse fix, as a narrow, disclosed exception
to the judge-heldout non-goal (see the re-score section above). `score --freeze 2` writes only
the second freeze's logs and skips every recorded call, and `verify` fails a third freeze. The
re-score is the same set seen twice, weaker than a fresh set, so it does not satisfy the
principle of the sentence above: a figure for any later judge change needs a new held-out set.
