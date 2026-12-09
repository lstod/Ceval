# Ceval

An evaluation harness for a Cowork workflow. The workflow under test is
BizData — a monthly delivery review that reads a consultancy's engagement data
through six MCP tools, decides which engagements deserve a closer look, and produces an
`.xlsx` workbook and a `.pptx` deck.

The harness answers one question: **when the workflow changes, does the output get worse, and
where?**

```bash
scripts/sweep.py --mode triage --variants baseline regression   # the headline, 30 runs, $2.94
scripts/score.py --report                                       # table + chart
scripts/sweep.py --mode deep --shape serial --seeds 9001        # Cowork's actual shape
```

**Model change, 2026-12-08.** The runner and the judge moved from Sonnet 4.5 to
`claude-sonnet-5-5`, because the Anthropic API now returns 404 for Sonnet 4.5. The judge's
tool choice changed with it, a call change, not prompt retuning: Sonnet 5.5 refuses forced
tool choice. The fan-out legs stay on Haiku 4.5. Everything under "What it found" was
measured on Sonnet 4.5 and is kept as recorded.
Details: [`docs/evidence/step-q4-model-swap.md`](docs/evidence/step-q4-model-swap.md).

---

## Why this is not a straightforward eval

Most evals score an answer. This one scores a *process* whose output is two binary files, and
the interesting failures do not show up in either of them.

If the workflow examines nine engagements instead of twelve, the workbook is still valid —
five tabs, every engagement present, totals reconciling. It is a perfectly well-formed
document about the wrong set of engagements. Nothing downstream errors. The reviewer reading
it has no way to know that three engagements were never looked at, because *not looking at
something leaves no trace in the artifact.*

So the harness cannot only inspect outputs. It has to watch the run: which tools were called,
in what order, with what arguments, and what the model said it was doing before it did it.
Almost every design decision below follows from that.

---

## The two traps

Both were called out in the brief before any code existed, and both are subtle enough to be
worth restating, because a harness can fall into either while looking entirely healthy.

### The fixture trap

*Writing your own test fixtures, then evaluating against them.*

The tempting move is to hand-write a `pack.json` that looks like what the workflow should
produce, and diff against it. That eval passes forever and measures nothing. The fixture
encodes the author's belief about the output, so the harness only ever confirms that belief —
including the parts of it that are wrong. When the real workflow drifts in a direction the
author did not anticipate, the fixture drifts with it, because the author updates the fixture.

**What this harness does instead.** Ground truth comes from BizData's own generator, not from
this repo. `anchors_for(seed)` returns the engagements a seed was *constructed* to contain —
the concentrated one, the fixed-fee one under water, the one that ended mid-period. The seed
generator plants them; the harness asks the generator what it planted. Nobody writes down an
expected answer.

The union check is the clearest case:

```python
expected = set(check_pack.examine(rows, period))   # BizData's own function
declared = set(run.declared_union)                  # what the run actually asked for
```

`examine()` is the function BizData ships and BizData's own tests use. If it is wrong, the
harness is wrong in the same direction as the thing it is testing — which is a real
limitation, and stated here rather than hidden. But it cannot be wrong in a direction that
*this repo's author* invented, which is the specific failure the trap names.

The trap has a second costume, and it caught a real problem. The triage sweep and the deep
sweep must be identical for their first four turns, or comparing them is meaningless — a
difference in the union would be attributable to the prompt rather than to the run.
`scripts/check_sweeps.py` asserts that the system prompt, the tool surface and the user
prompt are byte-identical between the two modes. Nine assertions, run before every sweep.

There is one deliberate exception to the no-fixtures rule, in
`rubric/validation/mutations.py`, and it runs the other way round: real runs are copied and
broken in one specific way to test *the judge*. The label is a record of what was done to the
file, not an opinion about it. Faking an input to test a scorer that sits downstream of it is
sound; faking an input to test the agent that produces it is the trap.

### The reseed trap

*Running fixtures without reseeding, so runs contaminate each other.*

BizData's seeds are reproducible only from a clean database. Run seed 9002 into a database
that still holds 9001's rows and you get a portfolio that no seed describes — and it will look
completely plausible. Every run in this harness calls `check_tools.reseed(seed)` first, and
`scripts/check_sweeps.py` refuses to start a sweep if the row count after reseeding does not
match what the generator says it should be.

**This trap is wider than the database, and that is the part worth having learned.** It is not
really about seeds; it is about *any* state that outlives a run. Two instances of it bit this
harness, and neither one was the database:

1. **An archive singleton.** BizData's `get_archive()` memoises its backend at module level.
   The harness sets `BIZDATA_ARCHIVE_DIR` to a fresh temp directory per run, but the singleton
   was constructed on the first run and every subsequent run in the same process wrote into
   the first run's directory. Runs in a sweep were reading each other's artifacts. The fix is
   one line in `eval/runner.py` — `server.archive._archive = None` — and finding it took
   noticing that a ledger said `changed` on a seed that had never been run.

2. **A run directory that omitted the model.** Runs were stored at
   `runs/<variant>/<mode>/<seed>`, so a Sonnet sweep silently overwrote a Haiku one. Nothing
   errored. The runs were simply gone, and the only reason it surfaced was that the costs on
   the scorecard had tripled. The model is now part of the path, because two runs that differ
   only in which model produced them are two results, not one result written twice.

The general form: **if two runs can reach the same mutable thing, they are the same run.** A
harness that reseeds diligently and then shares a singleton has not escaped the trap, it has
just moved it somewhere harder to see.

---

## Architecture

### Running the workflow without Cowork

Cowork is not scriptable, so the harness reconstructs what Cowork gives the agent:

| Cowork provides | Ceval provides | Where |
|---|---|---|
| Skills as system prompt | The three `SKILL.md` files, concatenated verbatim | `eval/skills.py` |
| MCP tools over HTTP | The same six tools, in-process | `eval/bridge.py` |
| Code execution | Subprocess calls to BizData's own bundled scripts | `eval/sandbox.py` |
| Subagents | `--shape fanout`: one isolated conversation per engagement | `eval/runner.py` |
| …or the absence of them | `--shape serial`: all six tools flat, no fan-out | `eval/runner.py` |

**The reconstruction is a claim, so it was checked against a real Cowork run — and it was
wrong.** BizData logged actual Cowork against this same plugin and connector: the Skill
instructs one subagent per engagement, and Cowork made every detail call itself, serially,
organised tool-major. "The instruction did not take." Ceval had *enforced* the fan-out by
withholding the detail tools, and its rubric scored the absence of legs as a failure — so a
faithful Cowork run fed through this harness would have failed twice.

Both shapes now run. The interesting part is that `serial` reproduced Cowork exactly: twelve
burns, then twelve financials, one tool switch, same axis, different model and runtime. Which
means the fan-out instruction does not survive a flat tool surface, and Ceval's earlier fan-out
was an artifact of withholding tools rather than evidence the instruction worked.
Full account: [`docs/evidence/cowork-fidelity.md`](docs/evidence/cowork-fidelity.md).

Two more choices matter more than the rest.

**BizData is imported, never copied.** `eval/bizdata.py` puts `BIZDATA_ROOT` on `sys.path` and
imports the real server package, the real `check_pack`, the real `anchors_for`. The tool
schemas the model sees are the deployed `inputSchema.json` files, read at runtime. Nothing is
transcribed. A transcribed schema is a fixture with extra steps: it agrees with the server on
the day it is written and drifts silently afterwards, and the harness would score a server
that behaves differently from the deployed one — which is exactly the failure this project
exists to catch. `requirements.txt` pins BizData's versions for the same reason.

**The sandbox runs BizData's actual scripts.** `run_classify` shells out to the real
`classify.py`; `run_build_workbook` to the real `build_workbook.py`. The harness does not
reimplement classification, so it cannot accidentally test its own reimplementation.

One necessary divergence, stated plainly: the model does not retype `pack.json`. It would cost
a fortune in output tokens and would test transcription rather than judgment. Instead
`assemble_pack` splices the data out of the recorded tool responses, and the model supplies
only the fields it is actually responsible for — the union, the causes, the recommended
actions. This is a real difference from Cowork, where the agent writes the file itself, and
it means the harness does not test the agent's ability to copy numbers accurately. It tests
everything else.

### The two-tier rubric

Thirty-seven deterministic criteria and twelve judged ones. Full mapping onto BizData's
24-question `self-check.md` is in [`rubric/rubric.md`](rubric/rubric.md).

**Tier one is deterministic** and covers everything with a checkable answer: was the union
right, did the tools go in the required order, are the banned words absent, does every
engagement have a workbook row, are the unexamined detail cells blank, was the ceiling
re-baselined. No model is involved and it costs nothing, so it runs on every run.

The distinction that makes tier one honest is between *failed* and *not applicable*. A run
that correctly halts because the ledger reports the period already published has not failed to
produce a deck — it was right not to produce one. Those criteria return `None`, not `False`.
Conflating the two would punish the workflow for obeying its own stop condition, and the first
version did exactly that.

**Tier two is Claude-as-judge**, for the twelve criteria that need reading: is the cause
grounded in something a tool returned, or is it a story? Is a low-confidence projection
carrying its reason? Are there adjectives on the numbers? Twelve criteria in three batched
calls, structured output forced through a tool schema (on Sonnet 5.5, auto tool choice plus
an instruction to call the tool; see step-q4-model-swap), roughly $0.19 per run on Sonnet 4.5.

Judge calls run through the same provider seam as everything else. **In practice they ran on
the Anthropic API, not Bedrock** — the AWS account is under an account-level hold, so
`BedrockProvider` is written and wired but has never completed a successful call. Anything
claiming this harness judges "via Bedrock" would be overstating it; what is true is that the
provider is a flag, and the judge is provider-agnostic.

### Validating the judge

An unvalidated judge is a number with no error bar, so `scripts/validate_judge.py` produces
the error bar and the score is reported next to it.

The validation set is built two ways. Hand labels on real runs, each with the evidence written
down — "the transcript announces the six trigger lists and then never writes them" is a fact
about a file, not an opinion. And injected defects: a run that passes, copied and broken in one
specific way, where the label records what was done to the file.

Two numbers come out, and reporting only the first would be dishonest:

| judge | agreement | sensitivity | specificity | status |
|---|---|---|---|---|
| Sonnet 4.5 | 93% (14/15) | 11/11 defects caught | 3/4 correct behaviours left alone | in-sample; not reproducible: model retired (404) |
| Sonnet 5.5 | 93% (14/15) | 10/11 defects caught | 4/4 correct behaviours left alone | in-sample; no missing verdicts, $0.67 |
| Sonnet 5.5 | 91% (29/32; Wilson 95% 76-97%) | 19/21 fails caught (Wilson 95% 71-97%) | 10/11 passes left alone (Wilson 95% 62-98%) | out-of-sample: n=32 held-out pairs against labeller consensus, judge sha b0ad73508a41 |
| Sonnet 5.5 | 91% (29/32; Wilson 95% 76-97%) | 20/21 fails caught (Wilson 95% 77-99%) | 9/11 passes left alone (Wilson 95% 52-95%) | out-of-sample: re-scored once on the same 32 held-out pairs after a parse fix, n=32 against labeller consensus, judge sha d6b09687c298 |

judge crashed on 2 of 27 calls (pairs h-025): a crashed call is re-sampled once, and a second crash counts its pairs as judge errors; 1 crash record(s) have no measured cost; read as judge errors, the affected pairs give agreement 29/32, sensitivity 19/21 and specificity 10/11

judge crashed on 2 of 27 calls (pairs h-014): a crashed call is re-sampled once, and a second crash counts its pairs as judge errors; 0 crash record(s) have no measured cost; read as judge errors, the affected pairs give agreement 29/32, sensitivity 20/21 and specificity 9/11

The in-sample rows and the first out-of-sample row ran on `rubric/judge.py` before the parse fix.

A judge that fails everything has perfect sensitivity and is worthless, which is what the
specificity column is for. The first two rows are **in-sample**: the prompts were revised four
times against these same pairs on Sonnet 4.5. The two models miss different pairs, in opposite
directions ([`step-q4-model-swap`](docs/evidence/step-q4-model-swap.md)).

The third row is **out-of-sample**: 32 pairs cut from four new deep runs (seeds 9016 and 9017,
baseline and regression), labelled blind by two labellers working apart, and judged once by the
judge as frozen at sha b0ad73508a41. The labellers agreed on all 32 (kappa 1.0, no ties). Every
figure carries its Wilson 95% interval, and the intervals are wide: 32 pairs cannot tell 91%
from 80%. Three things limit what the row says:

- The labellers (Opus 5.5) and the judge (Sonnet 5.5) are the same model family, Claude, so a
  blind spot they share inflates agreement.
- The figure is one-off, tied to judge sha b0ad73508a41. Any change to the judge's files, the
  `Run` class or the judge model makes it stale.
- With 16 of the 21 consensus fails injected, the fail class leans on injected defects. On the
  16 natural pairs alone the judge caught 4/5 fails and left 10/11 passes alone.

The pass class is short of the floor of 12 pairs: class floor not met after consensus, with 11
passes, and nothing was topped up. One call crashed twice inside the frozen judge: both times
the model sent the `score` tool's `verdicts` as a JSON string rather than a list, which the
judge cannot read, so the call's one pair counts as a judge error.
(The judge as frozen at b0ad73508a41; see the fourth row.)
Full account: [`docs/evidence/step-6-judge-heldout.md`](docs/evidence/step-6-judge-heldout.md).

The fourth row is the same 32 pairs, re-scored once by the judge as frozen at sha d6b09687c298,
after a parse fix to `rubric/judge.py`: a `verdicts` string that decodes to a list of verdicts is
now read, and one that does not still raises. It gives 29/32 again, with sensitivity 20/21 and
specificity 9/11, and the second `judge crashed on` line above is its own: h-014's call sent a
`verdicts` string that is not valid JSON twice, so h-014 counts as a judge error. Neither
out-of-sample row is the headline alone. Its caveats, as `heldout-agreement-2.json` states them
([`docs/evidence/step-6-judge-heldout.md`](docs/evidence/step-6-judge-heldout.md)):
- re-scored once on the same 32 held-out pairs after a parse fix, judge sha d6b09687c298: the set
  and its labels were seen before this scoring, so this is the same set seen twice, weaker than a
  fresh set;
- 4 pair(s) differ from the first scoring (h-007, h-014, h-024, h-025); every call in this scoring
  was a new sample, so each difference is attributed to resampling; 0 of them (none) were read
  only because of the parse fix, their new reply having sent verdicts as a string that decoded,
  which the judge before the fix would have crashed on;
- the parse fix decoded 0 of 26 calls, so it touched no verdict.

Validating it found four bugs, and **two were in the validation harness rather than the
judge**. The worst: mutated runs were being stored with `variant` set to the name of their own
mutation, and the evidence header prints the variant, so the judge was reading the answer off
the label. It scored as a catch and inflated the result. Harness bugs fail in the flattering
direction — a leaky validation set reports an accurate judge, and nothing errors.
Full account: [`docs/evidence/step-6-judge-validation.md`](docs/evidence/step-6-judge-validation.md).

### The control run

`scripts/reference_run.py` drives the whole process deterministically with no model in it. It
should score perfectly, and when it does not, the rubric is wrong rather than the workflow.

This earned its place immediately. The control failed `words.ceiling_never_rebaselined` on the
first attempt — not because anything re-baselined a ceiling, but because the deck's boilerplate
*states the rule*, "Ceilings are never re-baselined", and the regex matched the sentence
forbidding the thing. Without a control that failure would have been attributed to the model.

---

## What it found

### One trigger removed, measured

15 seeds, both variants, 30 runs, $2.94.
Full write-up: [`docs/evidence/step-8-the-ab.md`](docs/evidence/step-8-the-ab.md).

| | baseline | regression |
|---|---|---|
| concentrated engagement examined | **15 / 15** | **2 / 15** |
| union matched the triggers exactly | 14 / 15 | 0 / 15 |
| every other criterion | 15 / 15 | 15 / 15 |

![scorecard](scorecard/scorecard.png)

The effect is localised, which is the claim the harness exists to support: eleven criteria are
pinned at 15/15 across both arms, and exactly the two that depend on the removed trigger moved.
The two seeds where the regression examined the engagement anyway had it tripping a *different*
trigger — a harness reporting 0/15 would be reporting a bug in itself.

Following it through to artifacts on three seeds gives the part that matters:

| | baseline | regression |
|---|---|---|
| in the examine union | yes | **no** |
| `examined` column | `yes` | **`no`** |
| detail cells populated | 21 / 21 | **2 / 21** |
| exception row present | yes | yes |
| flag | `NEEDS REVIEW` | `NEEDS REVIEW` |

The exception row was predicted to disappear. It does not — `classify.py` raises it on other
grounds — and that is worse than the prediction. The engagement is still on the exception list,
still flagged, still reading "not determinable from available data". Every sentence in that row
is true. It is just that nobody looked, and the only place the workbook says so is a column
called `examined` reading `no`, next to nineteen cells that are empty rather than wrong.

### Haiku 4.5 cannot do the triage

The full gate is in [`docs/evidence/step-3-haiku-gate.md`](docs/evidence/step-3-haiku-gate.md).
Three seeds, both models, ground truth from the reference run:

| seed | truth | Haiku 4.5 | Sonnet 4.5 |
|---|---|---|---|
| 9001 | 12 | 7 — missed 17, 21, 26, 28, 29 | 12 |
| 9002 | 14 | 14 | 14 |
| 9003 | 12 | 6 — missed 5, 8, 9, 11, 17, 20 | 12 |

It is not a capability ceiling. Haiku executes every step of the order of operations
correctly. It skips one instruction — *write out all six trigger lists before calling
anything* — filters silently instead, and gets it wrong. Sonnet writes them out and matches
ground truth exactly.

Which is a fairly direct demonstration of why the Skill is phrased that way. **Writing the
list out is not documentation, it is the mechanism.** An enumerated filter can be checked; an
unenumerated one is a guess.

This decided the sweep. On seed 9001 Haiku failed to examine the concentrated engagement,
which *is* the A/B's headline metric — so a Haiku baseline would have a noise floor the size
of the effect, and the chart would measure the runner rather than the Skill edit. Both sweeps
ran on Sonnet 4.5.

The useful corollary: Haiku's fan-out legs were clean on all three seeds. Triage needs the
larger model; the legs, which are where the token volume is and which are specified to compute
nothing, do not. `RUNNER` and `LEG_MODEL` are separate settings in `eval/config.py` so that
split is measurable rather than assumed.

### Both models leave real defects

Sonnet left `cause` blank on two exception rows on seed 9003, where the Skill requires the
literal text "not determinable from available data". Haiku wrote "stalled" into an artifact —
one of the 21 banned words. Neither model is clean; the difference is that Sonnet's failures
are in the annotation and Haiku's are in the triage, and only one of those changes which
engagements get looked at.

---

## What to do next

Four threads, in the order I would pick them up.

### A `validate_pack` tool, measured as a third variant

BizData ships six MCP tools and no validator. What it does ship is
`house-format/assets/self-check.md` — 24 questions in prose, applied by the agent to its own
work. The deterministic checker, `scripts/check_pack.py`, was deliberately kept out of the
plugin, and the reason is visible in its signature: `check_workbook(path, pack, anchors,
checks)` takes **anchors**. It needs to know the right answer in advance, and production does
not have one.

That line is worth stating precisely, because it decides what can and cannot move in-product:

> Ceval's strongest criteria compare the run against `anchors_for(seed)` — what the seed
> generator planted. In production those do not exist. Not knowing which engagement is the
> concentrated one is the entire point of running the review. The headline metric and the A/B
> are possible *because* of fixtures, and cannot move into the workflow at any price.

But a real subset can, and the test for membership is clean: **can the server answer it from
data it already holds, without knowing the right answer in advance?** Six criteria qualify:

| criterion | how the server answers it without ground truth |
|---|---|
| order of operations | every call is logged against a `run_id`; ordering is a fact about the log |
| exception-row integrity | hash the rows `classify.py` wrote, compare at publish |
| run-id discipline | one id per run, never left to the server to invent |
| banned vocabulary | 21 words, a regex over the artifact |
| no computed percentage | any percentage no tool returned |
| structural completeness | five tabs in order, every engagement has a row, unexamined cells blank |

The case for making these a tool rather than leaving them in `self-check.md` is not that the
checks are better — the rubric already runs all six. It is **who answers them**. Prose
self-check is applied by the same model, in the same context, holding the beliefs that
produced the output. Haiku is the demonstration: it wrote "Now I'll identify engagements to
examine using the six triggers" and then never wrote them. Asked whether it had, it would say
yes. A checker that shares the agent's context inherits the agent's blind spots; a tool that
reads the server's own log does not.

Two things keep this honest:

- **It is a product improvement to BizData, not an eval improvement to Ceval.** It makes the
  workflow more robust. It does not make the measurement better, and it removes nothing from
  the harness.
- **The evaluator still has to sit outside it.** Adding a validator creates a *new* workflow —
  one where the agent can call a checker — and that raises new questions: does it call it, does
  it act on what comes back, does it start leaning on the validator instead of doing the triage
  properly? Embedding the evaluator only moves the boundary.

Which is why this belongs here rather than in a design document: it is a variant. Build
`validate_pack`, run it as a third arm across the same 15 seeds, and see whether the
examine-union numbers move. Roughly $1.50 and an afternoon. A Skill edit that makes things
worse is a good control; a tool addition that measurably makes things *better* is the thing a
client actually wants to buy.

### Sonnet triage with Haiku legs

The Haiku gate found the failure is entirely in triage; its fan-out legs were clean on all
three seeds. `RUNNER` and `LEG_MODEL` are already separate settings, so the cheapest correct
configuration is measurable rather than assumed.

### One same-seed Cowork run

BizData's two real Cowork runs were on seed 42, not on any fixture seed, so the fidelity claim
currently rests on matching *call ordering* rather than a same-seed artifact diff. One manual
run on seed 9001, diffed against the stored serial run, would close that. However, it
needs the AWS-hosted server up and the plugin reinstalled.

---

## The skill gate

A pull request to BizData that changes a Skill is checked by the triage A/B above, and the
check is decided by a rule written down before any Sonnet 5.5 triage run existed. The rule is
[`eval/prereg.yaml`](eval/prereg.yaml), fixed by the annotated tag `ceval-prereg` (tag commit
`a47ed50`), and [`scripts/decide.py`](scripts/decide.py) applies it. The rule is never edited
after results are seen; a change is a new version under a new tag.

### The rule

Both arms run in one sweep on `claude-sonnet-5-5`, triage mode, fan-out shape, seeds 9001-9015.
The baseline is the PR base's Skills; the variant is the PR head's four prompt files as a Ceval
overlay on the same base tree. Per seed: one reseed, the baseline run, then the variant run.

- **Deciding criterion.** `examine.concentrated_engagement_examined`, one-sided Fisher exact
  (`alternative="greater"`), fires when p < 0.05.
- **12 guards,** the same test each, corrected with Holm step-down at family alpha 0.05:
  `examine.union_matches_triggers`, `examine.silent_examined`,
  `examine.fixed-fee_under_water_examined`, `examine.ended_mid-period_examined`,
  `order.ledger_first`, `order.portfolio_before_time_summary`,
  `order.time_summary_is_portfolio_wide`, `order.time_summary_grouped_by_engagement_week`,
  `run_id.one_per_run`, `run_id.never_left_to_the_server`, `health.no_failed_tool_calls` and
  `health.finished_rather_than_ran_out_of_turns`.
- **The check fails** if the deciding criterion fires or Holm rejects any guard. Otherwise it
  passes.

`decide.py` exits 0 for pass or not covered, 1 when the rule fires, 2 on an integrity failure
and 3 on a setup error. Every non-zero exit is red. The scorecard is descriptive and
`decision.json` is the rule: `scorecard/scores.jsonl` and `report.py`'s wording describe runs,
and only `decision.json` says whether a change passed.

### Integrity must-holds

These are not results. Any one failing is exit 2, with the check, arm and seed named.

- `prereg_from_tag`: the rule is read from the running ref, is the same blob as in the annotated
  tag, the tag commit is an ancestor of the ref, and the tag resolves to the same commit locally
  and on `origin`. In CI it must also match the tag commit and blob BizData pins.
- `runs_after_prereg`: every run's `started_at` is later than the tagger date.
- `seeds_persisted`, `sweep_exited_zero`, `runs_scored`: every run is stored, the sweep exited
  0, and every run scored.
- `model_matches`, `mode_shape_match`: each run's model, mode and shape match the rule.
- `one_prompt_per_arm`, `arm_prompt_matches`: one system prompt per arm, equal byte for byte to
  the one recomputed from that arm's Skills.
- `arm_files_match_expected` (CI only): the baseline has no overlay and the variant's overlay
  is exactly the PR head's four files.
- `headline_scorable`: the headline counts all 15 seeds.

### Tag, ruleset and order

`ceval-prereg` is annotated, and the tag ruleset on `refs/tags/ceval-prereg*` (id 29066294)
blocks updating or deleting it, with no bypass actors
([read-back](docs/evidence/skill-gate/ceval-tag-ruleset.json)). The tagger date and `started_at`
come from local clocks, so the order is anchored server-side: the repository activity record of
the push that made the tag commit public (`skill-gate` created at `a47ed50`, 00:51:34Z on
2026-12-09) and the ruleset's `created_at` (00:51:40Z) both precede the first calibration sweep
line (02:03:24Z). The tag's own `CreateEvent` was not found: GitHub's events feed was over an
hour stale that evening and had not shown it when the evidence was committed. The trees at the
tag hold no Sonnet 5.5 triage run or score, with positive controls
([`prereg-tag.txt`](docs/evidence/skill-gate/prereg-tag.txt)).

### Power

Exact one-sided Fisher, 15 runs per arm. Against a 15/15 baseline the headline fires at 11/15
or lower:

| variant passes | 15 | 14 | 13 | 12 | **11** | 10 | 9 | 8 | 2 |
|---|---|---|---|---|---|---|---|---|---|
| p | 1 | 0.5 | 0.2414 | 0.1121 | **0.04981** | 0.02107 | 0.008429 | 0.003161 | 8.768e-7 |

Against a 14/15 baseline it fires at 9/15 or lower:

| variant passes | 14 | 13 | 12 | 11 | 10 | **9** | 8 | 7 |
|---|---|---|---|---|---|---|---|---|
| p | 0.7586 | 0.5 | 0.2989 | 0.1648 | 0.08429 | **0.04004** | 0.01759 | 0.007096 |

Holm sorts the 12 guard p-values ascending and rejects while the k-th smallest is below
0.05/(12 - k + 1), stopping at the first that is not:

| Holm rank | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| threshold | 0.004167 | 0.004545 | 0.005 | 0.005556 | 0.00625 | 0.007143 | 0.008333 | 0.01 | 0.0125 | 0.01667 | 0.025 | 0.05 |

A guard that moves alone faces 0.004167: from 15/15 it fires at 8/15 (p 0.003161) but not 9/15 (p 0.008429); from 14/15 at
6/15 but not 7/15; from 13/15 at 5/15 but not 6/15. With matched arms the headline fires by
chance at most about 2.2% of the time, and a lone guard at most 0.16%. Against a fixed 15/15
baseline, a variant whose true rate is 0.8 is caught 35% of the time, 0.7 70%, 0.6 91%.

### What it covers

The gate measures one thing: which engagements a triage run declares it will examine, read
through those 13 criteria. It compares the bytes of four prompt files:
`plugin/skills/{assemble-delivery-pack,house-format,scope-escalation}/SKILL.md` and
`plugin/skills/house-format/assets/self-check.md`, both arms against the base commit's server,
fixture and seed. It does not measure artifacts (a triage run stops before the workbook and
deck), bundled scripts, other assets, Skills outside Ceval's list, or server, database and
fixture changes.

- If the four files are byte-identical between base and head, the check passes as
  "not covered by the triage gate", at no spend.
- If any of the four is missing in either commit, the check is red.
- A PR that touches `plugin/skills/**` and anything outside the plugin manifests, `docs/`,
  `tests/` and top-level `*.md` is refused. Runtime changes land first in their own PR.

### Re-runs

Every decision carries a content key (the Ceval pin, the rule's blob, the base runtime trees and
both arms' file hashes) and is uploaded as the artifact `skill-gate-<key>`. If an earlier
decision for the same key failed, the check is red without a sweep: re-running cannot clear it.
A re-run attempt of a workflow run is red as well; a new push samples again and pays again. A
green decision is never reused. This keeps the power figures above to one sample per content.

Re-running a workflow run deletes the earlier attempt's artifacts, so the record is also read
from job logs. BizData's `.github/skill-gate-prior.sh` lists the skill-gate runs of the last 89
days, and for every job whose `decide` step failed it fetches the log. If that log holds
`covered true, key <key>` and `skill-gate: fail (exit 1)`, the check is red and names the run.
Job logs are kept for 90 days, and the maintainer can delete them with the run or its logs.

This sticky red failed as first built. On the red proof, the re-run deleted the decision
artifact, so an empty push found nothing, re-sampled the red content for $1.5175, and was
cancelled before `decide`. The first fix read job logs, but went red on the runner for the wrong
reason: the runner's gh refused to write a log holding terminal escape sequences. After a second
fix downloaded the logs with `curl`, a third empty push was red at `prior`, naming the red run,
at no spend ([`proof-prs.md`](docs/evidence/skill-gate/proof-prs.md)).

### Retiring the model

A retired model or a missing secret fails red, never green. To move to a new model:

1. In Ceval, commit `eval/prereg.yaml` with `version: 2`, the new model and
   `tag: ceval-prereg-v2`; make that tag annotated and push it before any sweep on the new model.
   The existing ruleset already covers it.
2. Point `RUNNER` at the new model.
3. Run fresh local baseline and regression triage sweeps; score, decide and record them.
4. In BizData, bump `.github/ceval-pin` by PR. `check-pin` verifies the version rose, the new
   tag matches it, and the old tag still names its recorded commit.
5. Older tags are never moved or deleted.

### Calibration

The rule was run once, locally, against the known regression before any CI spend
([`local-sonnet-5-5`](docs/evidence/skill-gate/local-sonnet-5-5/summary.md)):

| | baseline | regression | p |
|---|---|---|---|
| Sonnet 4.5, the stored sweep above | 15 / 15 | 2 / 15 | 8.768e-7 |
| Sonnet 5.5, local calibration | 15 / 15 | 2 / 15 | 8.768e-7 |

On Sonnet 5.5 the headline fired, and one guard with it: `examine.union_matches_triggers`, 15/15
against 0/15 (p 6.447e-9, Holm rank 1). The other 11 guards were 15/15 on both arms. `decide.py`
exited 1, as it should on a regression. The 30 runs cost $1.61 and took 287 s.

### In CI

Every path was proved on BizData pull requests with the check required
([`proof-prs.md`](docs/evidence/skill-gate/proof-prs.md), with each run's steps and
`decision.json` in [`proof-runs/`](docs/evidence/skill-gate/proof-runs)):

| | PR | baseline | variant | p | USD | minutes |
|---|---|---|---|---|---|---|
| red: the regression variant | [#6](https://github.com/lstod/BizData/pull/6) | 15 / 15 | 3 / 15 | 5.261e-6 | 1.60014 | 5.8 |
| green: one prose line changed | [#9](https://github.com/lstod/BizData/pull/9) | 15 / 15 | 15 / 15 | 1.0 | 1.600446 | 5.9 |

So a covered Skill PR costs about $1.60 and about 6 Actions minutes. The red run also fired
`examine.union_matches_triggers` (15/15 against 1/15), as the calibration did. A PR decided
without a sweep, whether refused ([#4](https://github.com/lstod/BizData/pull/4)), not covered
([#5](https://github.com/lstod/BizData/pull/5)), a re-run, a sticky red, or a `.github/`-only
change, costs nothing and takes 0.4-1.1 minutes. The whole gate, calibration and proofs, cost
$6.33, including the $1.5175 re-sample above.

### Residual risks

- **Self-edit and record deletion.** BizData has a single maintainer, who can edit the gate's
  workflow in a `.github/` PR or delete a red artifact, the run or its logs. One maintainer
  cannot require an approving review of their own PR, so nothing in the gate stops this; the
  record is public.
- **Retention.** Decision artifacts and job logs are kept for 90 days, after which a red key can
  be sampled again. A run cancelled before `decide` leaves no artifact and no failed `decide`.
- **Large minimum detectable effect.** 15/15 against 12/15 does not fire.
- **The ruleset can be deleted** by the maintainer. The tag then rests on the commit and blob
  BizData pins and on `check-pin`.

---

## Cost

The sweep rows are measured: they come from `scorecard/scorecard.md`, which totals the usage
recorded on each run rather than an estimate written by hand. Rows marked `~` are approximate,
and the held-out labellers row is an estimate, not a bill (see below the table).

| | runs | USD |
|---|---|---|
| triage sweep — 15 seeds x 2 variants | 30 | $2.94 |
| deep sweep — 3 seeds x 2 variants | 6 | $5.83 |
| the Haiku gate | 3 | $0.99 |
| reference runs — no model | 15 | $0.00 |
| tier one — every run, all 555 scores | — | $0.00 |
| serial shape, one run | 1 | $1.12 |
| **sweeps total** | **55** | **$10.88** |
| judge validation, three rounds, Sonnet 4.5 | — | ~$2.34 |
| judge validation, Sonnet 5.5, one round | — | $0.67 |
| held-out set: deep runs, seeds 9016–9017 x 2 variants | 4 | $2.70 |
| held-out judge: Sonnet 5.5, 27 calls on 32 pairs | — | $1.06 |
| held-out labellers: two Opus 5.5 subagents (estimate) | — | ~$1.35 |
| held-out judge, re-score (judge sha d6b09687c298): Sonnet 5.5, 27 calls on 32 pairs | — | $1.08 |

Everything above the Sonnet 5.5 row was spent before the model change, on Sonnet 4.5 and
Haiku 4.5. That project, including the
discarded runs from before the model was added to the run path, came in under $15; the move
to Sonnet 5.5 added $0.68, itemised in
[`docs/evidence/step-q4-model-swap.md`](docs/evidence/step-q4-model-swap.md).

The three held-out rows come from `rubric/validation/heldout-agreement.json`. The deep runs and
the judge are measured usage. The judge row leaves out one billed call that crashed before
crashes were recorded, about $0.04. The labellers ran as subagents with no API bill, so their
row is a lower-bound estimate at Sonnet 5.5 rates.

The re-score row comes from `rubric/validation/heldout-agreement-2.json`, measured usage on all
27 calls, including both of h-014's crashed calls.

Two things keep this down. Prompt caching was wired in from the first run rather than added
later — the system prompt is Skills and tool schemas, static across every turn, and on
Sonnet 4.5 cache reads bill at roughly a tenth of input. Across both arms of the triage sweep
1.67M of the 2.32M input tokens were cache reads, which is 72%.

And the triage sweep stops once the union is declared, at turn four of thirteen. That is why
the headline metric across 30 runs costs $2.94 while the six deep runs that verify the chain
behind it cost $5.83. The metric that gets measured fifteen times a side is the cheap one, by
construction.

---

## Layout

```
eval/        config, BizData bridge, provider seam, tool bridge, sandbox, runner
rubric/      deterministic.py (tier one), judge.py (tier two), rubric.md, validation/
scorecard/   append-only JSONL store, markdown + PNG report
scripts/     check_*.py (the gates), run_once, sweep, score, reference_run, validate_judge
variants/    regression/ — one Skill edit, trigger C removed
runs/        <variant>/<mode>/<model>/<seed>/ — transcript, pack, artifacts, tool log
docs/        evidence/, in-a-client-environment.md, recording-script.md
```

Three scripts are gates rather than features, and they run before anything that costs money:
`check_bridge.py` (33 assertions — BizData imports, tool schemas, provider reachability),
`check_sandbox.py` (26 — drives the entire process with no model), and `check_sweeps.py`
(13 — the two sweeps cannot drift, the two shapes differ in exactly the ways claimed, the
regression variant differs in exactly one file).

### The provider seam

`eval/provider.py` exists because Bedrock access on this account was blocked at the account
level mid-build — `list-foundation-models` reported every model `AUTHORIZED` and every
`Converse` call returned `Error 002: Access to Bedrock models is not allowed for this
account`, which is an anti-fraud hold only AWS support can lift
([`docs/evidence/step-0-bedrock-blocked.txt`](docs/evidence/step-0-bedrock-blocked.txt)).

Rather than stall, the harness grew a provider interface with two implementations. The rest of
the code writes Anthropic-style messages and knows nothing about either API. Switching is one
flag. This was a workaround for a blocked account and turned out to be the right shape
anyway — a client's harness should not be welded to one vendor's inference endpoint.

**Every number in this README was produced through the Anthropic provider.** `BedrockProvider`
translates to and from the Converse API and is exercised by `check_bridge.py` up to the point
the account rejects it, but no run in `runs/` came through it. It is untested code, and the
first thing to verify if the hold is ever lifted. One known divergence is already recorded: the
Anthropic SDK does not accept `temperature`, so the two providers do not run at identical
settings even when pointed at the same model.

## Setup

```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
export BIZDATA_ROOT=../BizData
export ANTHROPIC_API_KEY=...        # or configure AWS credentials for Bedrock
scripts/check_bridge.py             # verifies BizData imports and provider reachability
scripts/check_sandbox.py            # drives the whole process with no model
```
