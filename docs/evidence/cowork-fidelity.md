# Cowork fidelity — the shape the harness was getting wrong

This harness reconstructs Cowork rather than running inside it, so the reconstruction is a
claim that needs checking. Checking it found one real divergence, and closing it produced a
better result than the original design had.

## The divergence

BizData ran the same plugin and connector inside real Cowork and logged every tool call
through CloudWatch
([`BizData/docs/evidence/step-13-cowork-run.txt`](../../../BizData/docs/evidence/step-13-cowork-run.txt)).
`assemble-delivery-pack/SKILL.md` step 4a instructs one subagent per engagement over the
examined union. Cowork did not do it:

> The run made the right calls, in the right order, and produced a correct pack — and it made
> every one of them serially. […] **It is not even leg-shaped.** […] The run did ten burns and
> then ten financials — tool-major, not engagement-major. So it did not read 4a and decline to
> parallelise; it organised the work along the other axis entirely, on which "one subagent per
> engagement" does not map onto anything. **The instruction did not take.**

Ceval modelled the instruction rather than the observation, and enforced it structurally.
`ORCHESTRATOR_TOOLS` published four tools and withheld `get_engagement_burn` and
`get_financials`, so the orchestrator *could not* make a detail call — every one had to go
through `spawn_legs`. The harness could not have reproduced Cowork's behaviour even if the
model had tried.

**And the rubric punished it.** `leg_discipline` scored a deep run with no leg calls as `False`
on two criteria. Feeding BizData's real Cowork run through this harness would have failed it
twice, for a run whose workbook diffed clean against the reference on every tab. A rubric that
penalises observed behaviour is measuring its author's expectations.

## The fix

Two shapes, selected with `--shape`:

| | `fanout` | `serial` |
|---|---|---|
| orchestrator tools | 4, detail withheld | all 6 on one shelf |
| `spawn_legs` | yes | no |
| models | the workflow as written | Cowork as measured |
| leg criteria | scored | not applicable, by design |
| triage sweep | supported | not supported — see below |

`scripts/check_sweeps.py` now asserts the shapes differ in exactly the ways claimed: serial
reaches the detail pair and has no fan-out, fanout withholds the detail pair, and serial
refuses a triage run rather than mismeasuring one. 13 assertions, up from 9.

## What the serial shape found

One run, seed 9001, Sonnet 4.5, deep. It reproduced Cowork's behaviour precisely:

```
detail call order:
  B10 B11 B12 B17 B20 B21 B25 B26 B27 B28 B29 B30 F10 F11 F12 F17 F20 F21 F25 F26 F27 F28 F29 F30

tool switches: 1   (1 = tool-major like Cowork, 23 = engagement-major paired)
```

Twelve `get_engagement_burn` calls, then twelve `get_financials`. Exactly one switch between
tools. **The same organisational axis Cowork chose, against the same Skill instruction, on a
different model and a different runtime.**

That is worth more than a fidelity checkbox. It says the fan-out failure is not a quirk of
Cowork's scheduler — it reproduces whenever the detail tools are on the same shelf as
everything else. The instruction in step 4a does not survive contact with a flat tool surface,
and Ceval's earlier fan-out was an artifact of *withholding tools*, not evidence that the
instruction works.

Score: **33 of 33 applicable criteria passed, 4 not applicable** — the two leg criteria, now
correctly inapplicable, plus the two stop conditions that seed 9001 does not trigger. The union
was 12 of 12 against `anchors_for(seed)`. Cost $1.12 against $1.00 for the fan-out equivalent,
and 118s against about 60s, because serial detail calls do not overlap.

## What serial cannot do, and why it is stated rather than worked around

**No triage sweep.** Triage's cheapness comes from stopping at the moment the union becomes
knowable, which in the fan-out shape is the single `spawn_legs` call carrying every id at once.
Serial has no such moment. The union is whichever engagements happen to receive a detail call,
and that is only known once every one has been made — by which point nothing has been saved and
it is a deep run.

The union *is* still recovered for serial runs, the same way BizData's evidence recovered "ten
of eighteen examined": the set of engagements that received a detail call. But that is a
post-hoc reconstruction, not a stopping signal.

The alternative would be regex-matching the model's narration for engagement ids, which is
exactly the soft measurement the deterministic tier exists to avoid. So the cheap sweep is
available only in the shape that declares its union, and the headline A/B stays on `fanout`.

That is a real cost of measuring Cowork faithfully. `Runner.run` raises rather than silently
producing a triage run that means something different from every other triage run on the
scorecard.

## What this changes about the A/B

Nothing, and it is worth being precise about why. The headline runs in triage mode, where legs
never execute and both leg criteria are already `n/a`. The trigger-C result — 15/15 baseline
against 2/15 regression — is measured entirely in the first four turns, before the shapes
diverge at all.

What changes is the claim the harness can make about deep runs. Before, it could say *the
workflow fans out correctly*. It can now say *the workflow does not fan out when the tools are
flat, and here is the same finding Cowork produced, reproduced independently.*

## Still not covered

- **The harness has never run inside Cowork.** Serial matches the observed call order and the
  observed absence of fan-out, which is the divergence that was measurable. Cowork's scheduling,
  its context management across a 447-second run, and its file handling are still reconstructed
  rather than tested.
- **The model does not write `pack.json`.** `assemble_pack` splices it from recorded tool
  responses, so transcription accuracy — which the real agent is responsible for — is untested
  in either shape.
- **One serial run, one seed.** Enough to establish the call-order match; not a sweep. The
  cheap comparison is unavailable here for the reason above, so a serial A/B costs deep-run
  money.
