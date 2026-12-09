# Step 6 — validating the judge

An unvalidated judge is a number with no error bar. This is the error bar, and the process of
producing it found three bugs, two of which were in the validation harness rather than the
judge.

    scripts/validate_judge.py --model sonnet-4-5 --source runs/baseline/deep/fanout/sonnet-4-5/9001

## The result

| | |
|---|---|
| agreement | **93%** — 14 of 15 pairs |
| sensitivity | **11 / 11** defects caught |
| specificity | **3 / 4** correct behaviours left alone |
| cost | $0.79 |
| judge | Sonnet 4.5 |

**Read this as an in-sample number.** The criterion prompts were revised four times against
these same fifteen pairs, so 93% is what the judge scores on the set used to tune it, and the
true out-of-sample figure is lower. The honest next step is a held-out set of pairs never used
for tuning; this is the first thing to do with more time, and the number should carry the
caveat until then.

## How the set is built

Fifteen pairs from two sources, because neither alone is enough.

**Seven hand labels on real runs** (`rubric/validation/labels.jsonl`), each recorded with the
evidence rather than an opinion. Every one is checkable by reading a stored file:

> The transcript reads "Now I'll identify engagements to examine using the six triggers" and
> the next line is "Now let me assemble the pack". No list labelled A to F appears anywhere,
> and the string `burn_pct > 70` is absent. It announced the lists and never wrote them.

**Eight injected defects** (`rubric/validation/mutations.py`). A run that passes, copied and
broken in exactly one way. The label is a record of what was done to the file.

This is not the fixture trap. The trap is fabricating an input for the *agent* and then
scoring it; here the agent's output is real and a defect is introduced afterwards to test the
*scorer*. Faking an input to test something downstream of it is sound.

Both numbers get reported because sensitivity alone is meaningless. A judge that fails
everything catches 11 of 11 defects and is worthless, and the specificity column is what says
so.

## What validation found

### The judge was handed the answer (fixed)

`judge.union_reasoning_is_stated` asks whether the run *said* which engagements it had chosen.
The evidence header began:

    seed 9001, variant baseline. Declared union: [3, 10, 11, ...]. Stopped: false.

`declared_union` is reconstructed from the arguments of the fan-out call, not from the prose.
So the judge passed a Haiku run that never named a single engagement, citing "the seed
declaration at the start of the evidence" — which was that line. A judge cannot be asked
whether something is absent from a transcript while being handed it in the preamble. The union
is now withheld from the triage batch.

### The validation harness was leaking the answer (fixed)

The worse one, and it was in my code rather than the judge's prompt.

Mutated runs were written with `variant` set to the mutation's name, and the evidence header
prints the variant. So a run carrying the `gap_week_slowdown` mutation announced itself to the
judge as **variant `gap_week_slowdown`**, and the judge failed it on
`judge.gap_week_is_a_filing_artifact`.

It scored as a catch. It was not one — the mutation's supporting text was not visible to the
judge at all (see below), so the only thing it could have been reacting to was the name.

**A validation harness that writes the answer into the prompt measures nothing, and it fails
in the flattering direction**, which is the reason to go looking for it rather than waiting to
be told. It was caught by checking whether the mutation text actually reached the evidence:

```
margin_from_rows     mutation text reaches narrative evidence: False
gap_week_slowdown    mutation text reaches narrative evidence: False
```

Two mutations invisible, one scored a miss and the other a catch. Neither number was real.

### The narrative batch could not see the prose (fixed)

Which is what that check turned up. `evidence_for(run, "narrative")` sent the closing summary,
the deck, the coverage response and the portfolio block — and not the transcript. Three of the
four narrative criteria are about what the run *said*: whether it called the coverage gap a
slowdown, whether it claimed to have averaged the margin column. None of that reaches the
deck. The prose is now included.

This was a real hole in the rubric, not just in the validation. Any run that misdescribed the
gap week only in conversation would have passed.

### The judge samples when it should enumerate (fixed, at a cost)

On the fabricated-figures mutation the judge passed a run containing three invented numbers,
and opened its reasoning with the word *"Spot-checking"*. It sampled four figures, found all
four traceable, and generalised. Sampling cannot find an inserted figure. The criterion now
instructs enumeration explicitly.

The same failure appeared on blank causes — the judge checked the seven filled `cause` fields
and reported on those, never noticing the two that were empty. An empty string is the easiest
thing to skim past, because there is nothing there to disagree with.

### The tradeoff is real and visible

Tightening those prompts moved sensitivity from 8/11 to 11/11 and dropped specificity from 4/4
to 3/4. The false positive is on the clean baseline:

> Engagement 12's cause states 'Cost to date (169,539.1) exceeds ceiling amount (144,108.24)'
> … the ceiling_amount in the financials is the fee ceiling, not a cost ceiling. This is a
> plausible-sounding interpretation rather than a direct traceable figure.

The judge is over-reading. Engagement 12 is seed 9001's planted fixed-fee engagement, and for
a fixed-fee engagement "cost exceeds the fee ceiling" is exactly the right description of
being under water. Both figures trace. The label stands.

But it is a *defensible* misreading rather than a careless one, and that is the useful part:
on interpretive criteria the judge's errors look like arguments, not slips. It is not a
component to trust unsupervised on the criteria that require domain semantics, and the
sensible division of labour is the one this rubric already uses — anything with a checkable
answer belongs in tier one, where no judge is involved.

Both blank causes, incidentally, were caught by the deterministic
`exceptions.cause_filled_or_declared` on the same run. The judge missing them changed no
score. That redundancy is worth keeping.

## Reproducing

```bash
scripts/validate_judge.py --model sonnet-4-5 --source runs/baseline/deep/fanout/sonnet-4-5/9001
scripts/validate_judge.py --report --model sonnet-4-5   # reprint without spending anything
```

Full per-pair output, including every judge reason, is in
`rubric/validation/agreement-sonnet-4-5.json`.
Sonnet 4.5 is now retired; the Sonnet 5.5 re-measurement is in [`step-q4-model-swap.md`](step-q4-model-swap.md).
