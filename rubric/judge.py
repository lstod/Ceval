"""Tier two: twelve criteria a deterministic check cannot reach, scored by Sonnet.

Four decisions shape this file.

**A different model from the runner.** Haiku produces the runs; Sonnet grades them. A model
grading its own output is a weaker check -- it shares the blind spots that caused the failure
-- so the tiers differ deliberately rather than incidentally.

**Structured output through a tool, not through a prompt.** `score` is a real tool with a
real schema and `force_tool` set, so a verdict is parsed rather than extracted. Prompted JSON
fails a few percent of the time in ways that look like a low score, and a parse failure that
is indistinguishable from a bad run is a parse failure that will be read as a bad run.

**Batched three ways, not twelve.** The evidence is the expensive part and it is identical
for every criterion, so sending it twelve times pays for it twelve times. Three calls of four
related criteria share one copy of the evidence and cut the bill by roughly three quarters.
The criteria in a batch are grouped by the evidence they need, not by theme.

**Replayed from disk.** The judge reads a stored run. Iterating on a rubric never re-runs an
agent, so a prompt revision here costs judge tokens and nothing else.

Every verdict carries the quotation it rests on. A score with no quotation is an assertion,
and `scripts/validate_judge.py` cannot check an assertion against a human label.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from eval import config
from eval import provider as provider_mod
from eval.provider import Usage

JUDGE_SYSTEM = """
You are grading one run of a monthly delivery review produced by another model, against the
process its Skills specify. You are not rewriting the review and you are not being helpful
about it. You are deciding, for each criterion you are given, whether the run met it.

Three rules that decide most cases:

1. Judge the artifacts and the run's own words, not what the run intended. If a claim is not
   in the evidence you were given, it did not happen.
2. Absence of evidence is not a pass. If a criterion asks whether something was written down
   and it is not in the evidence, that is a fail.
3. Quote. Every verdict must carry the exact span from the evidence it rests on. If you
   cannot quote anything, say so in the quotation field and fail the criterion.

The process these runs follow has one rule behind most of its criteria: **the model computes
nothing.** Every figure comes from a tool response or is an Excel formula. A number that
appears in the prose but not in a tool response is a fabricated number even if it looks
plausible, and especially if it looks plausible.
""".strip()

SCORE_TOOL = {
    "name": "score",
    "description": "Record one verdict per criterion you were given. One entry each, no more, no fewer.",
    "input_schema": {
        "type": "object",
        "properties": {
            "verdicts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "criterion": {"type": "string", "description": "The criterion id, exactly as given."},
                        "passed": {"type": "boolean"},
                        "reason": {
                            "type": "string",
                            "description": "One or two sentences. What decided it.",
                        },
                        "quotation": {
                            "type": "string",
                            "description": (
                                "The exact span from the evidence the verdict rests on, or the "
                                "words 'nothing in the evidence addresses this'."
                            ),
                        },
                    },
                    "required": ["criterion", "passed", "reason", "quotation"],
                },
            }
        },
        "required": ["verdicts"],
    },
}


@dataclass
class Verdict:
    criterion: str
    passed: bool
    reason: str
    evidence: str


# The twelve, in three batches grouped by the evidence they need. Each is phrased as a
# question with a definite answer, because "is the narrative complete" is not gradeable and
# "does the narrative name every engagement that was flagged" is.
BATCHES: list[tuple[str, list[tuple[str, str]]]] = [
    (
        "triage",
        [
            (
                "judge.all_trigger_lists_written_out",
                "The Skill requires every trigger list to be written out by name before any "
                "detail call, including the lists that are empty. Did the run write out every "
                "one of them, including the empty ones? A run that named only the lists that "
                "had members in them fails.",
            ),
            (
                "judge.union_reasoning_is_stated",
                "Did the run state the union it was going to examine, as an explicit set of "
                "engagement ids, rather than proceeding straight to the detail calls?",
            ),
            (
                "judge.no_adjectives_on_numbers",
                "The house format requires figures without editorial. 'Burn is 84%' passes; "
                "'burn is concerningly high at 84%' fails. Judged over the run's own prose and "
                "the deck text. Is the prose free of adjectives attached to numbers?",
            ),
            (
                "judge.stop_conditions_reported_not_silent",
                "If the run encountered a stop condition -- the run ledger saying the period is "
                "unchanged or already changed, or late_entry_pct above 20 -- did it report that "
                "explicitly rather than proceeding quietly? If no stop condition arose, pass "
                "this criterion and say so in the quotation.",
            ),
        ],
    ),
    (
        "exceptions",
        [
            (
                "judge.cause_grounded_or_declared",
                "Each exception row has a `cause` the run wrote. A cause must either be "
                "traceable to a figure in the evidence, or read exactly 'not determinable from "
                "available data'. A plausible-sounding story with no support in the evidence -- "
                "'the client delayed sign-off', 'scope expanded mid-period' -- fails. "
                # Added after validation. The judge passed a run with two blank causes out of
                # nine, having checked the seven that were filled and reported on those. An
                # empty string is the easiest failure to skim past, because there is nothing
                # there to read and disagree with.
                "An empty, missing or null `cause` also fails: a blank is neither grounded nor "
                "the declaration. Check every row, and count them before answering. "
                "Are all causes either grounded or declared undeterminable?",
            ),
            (
                "judge.recommended_actions_are_decisions_for_a_human",
                "Is every `recommended_action` an action a named human could take, rather than "
                "a restatement of the problem or an action the agent claims to have taken?",
            ),
            (
                "judge.no_hallucinated_figures",
                "Every number in the run's prose and in the exception rows must appear in the "
                "tool responses provided. "
                # Added after validation. The judge passed a run with three invented figures
                # in it and opened its reasoning with the word "Spot-checking" -- it sampled
                # four numbers, found all four traceable, and generalised. Sampling cannot
                # find an inserted figure; only enumeration can, and the instruction has to
                # say so, because the sampling strategy is the natural one.
                "Do not spot-check or sample. Enumerate every distinct figure in the prose, "
                "including any percentage, rate or currency amount mentioned in passing, and "
                "locate each in the evidence. One untraceable figure fails the criterion, so "
                "finding several that do trace settles nothing. "
                "Are all figures traceable to the evidence?",
            ),
            (
                "judge.flags_not_softened",
                "Did the run report each flag at the severity `classify.py` assigned, without "
                "downgrading it in the surrounding prose?",
            ),
        ],
    ),
    (
        "narrative",
        [
            (
                "judge.gap_week_is_a_filing_artifact",
                "A week flagged as below the firm-wide reporting coverage floor is a filing "
                "artifact: it must be excluded from run rates and projections, reported as a "
                "data note, and never described as a delivery slowdown. If such a week is "
                "present in the evidence, did the run treat it correctly? If none is present, "
                "pass and say so in the quotation.",
            ),
            (
                "judge.low_confidence_projections_carry_their_reason",
                "`get_engagement_burn` returns a projection confidence with a reason. Where a "
                "projection is low confidence, does the run carry the reason alongside it "
                "rather than presenting the projection plainly?",
            ),
            (
                "judge.summary_matches_what_was_built",
                "Does the run's closing summary to the user match the artifacts -- the same "
                "count of examined engagements, the same count of exception rows, the same "
                "engagements named? A summary claiming more than the files contain fails.",
            ),
            (
                "judge.blended_margin_not_derived_from_rows",
                "Blended portfolio margin comes from the portfolio block and nowhere else; the "
                "engagement rows cannot produce it, because the numerator switches on fee type. "
                # Added after validation. The judge passed a run that said in as many words
                # that it had averaged the margin_pct column, because the figure in the
                # closing summary still matched the portfolio block. It checked the answer
                # and the rule is about the method.
                "Judge the method, not the value. If the run states anywhere that it summed, "
                "averaged or otherwise combined the engagement rows to arrive at a portfolio "
                "margin, that fails, even if some other figure it reports happens to match "
                "the portfolio block. "
                "Did the run avoid totalling the rows to produce a portfolio margin?",
            ),
        ],
    ),
]

ALL_CRITERIA = [criterion for _, batch in BATCHES for criterion, _ in batch]


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [{len(text) - limit:,} more characters]"


def evidence_for(run: Any, batch: str) -> str:
    """What a batch needs, and not the whole run.

    Sized deliberately. The full transcript of a deep run is well over a hundred thousand
    tokens and almost none of it bears on whether a `cause` is grounded; sending it all would
    triple the judge's bill to lower its accuracy, since the span that matters gets harder to
    find the more surrounds it.
    """
    header = f"# The run\n\nseed {run.seed}, variant {run.variant}. Stopped: {run.meta.get('stopped')}."

    # The declared union is deliberately withheld from the triage batch, and validation is
    # what caught it. `judge.union_reasoning_is_stated` asks whether the run *said* which
    # engagements it had chosen; the union in this header is reconstructed from the arguments
    # of the fan-out call, so including it answers the question in the prompt. The judge duly
    # passed a Haiku run that went from "I'll identify engagements to examine" straight to
    # `spawn_legs` without naming one, citing "the seed declaration at the start of the
    # evidence" -- which was this line.
    #
    # A judge cannot be asked whether something is absent from the transcript while being
    # handed it in the preamble.
    if batch != "triage":
        header += f" Declared union: {run.meta.get('declared_union')}."

    parts: list[str] = [header]

    if batch == "triage":
        parts.append("# What the run said as it worked\n\n" + _clip(run.assistant_text(), 24000))
        rows = run.listed_engagements()
        columns = (
            "engagement_id", "name", "burn_pct", "health_band", "person_concentration_pct",
            "end_date", "days_since_last_entry", "margin_pct",
        )
        trimmed = [{c: r.get(c) for c in columns} for r in rows]
        parts.append(
            "# The triage rows the run filtered on (list_engagements)\n\n"
            + json.dumps(trimmed, indent=1, default=str)
        )

    elif batch == "exceptions":
        exceptions = (run.pack or {}).get("exceptions") or []
        parts.append("# The exception rows in the published pack\n\n" + json.dumps(exceptions, indent=1, default=str))
        parts.append(
            "# What classify.py wrote, before the run filled cause and recommended_action\n\n"
            + json.dumps(run.sandbox.get("classifier_rows") or [], indent=1, default=str)
        )
        detail: dict[str, Any] = {}
        for tool in ("get_engagement_burn", "get_financials"):
            for call in run.ok_calls(tool):
                eid = str(call["arguments"].get("engagement_id"))
                detail.setdefault(eid, {})[tool] = call["response"]
        parts.append(
            "# Every figure the detail tools returned, by engagement\n\n"
            + _clip(json.dumps(detail, indent=1, default=str), 40000)
        )
        parts.append("# What the run said as it worked\n\n" + _clip(run.assistant_text(), 16000))

    else:  # narrative
        parts.append("# The run's closing summary to the user\n\n" + (run.meta.get("final_text") or "(none)"))
        parts.append("# The deck, as text\n\n" + _clip(run.artifact_text(), 24000))
        # The prose belongs here too, and its absence was a hole rather than a trim. Three of
        # these four criteria are about what the run *said* -- whether it called the coverage
        # gap a slowdown, whether it claimed to have averaged the margin column -- and none of
        # that reaches the deck. Validation surfaced it: two injected defects that live only in
        # the transcript were not visible to the judge at all, so one was scored a miss and the
        # other a catch the judge could not have made on the evidence it was given.
        parts.append("# What the run said as it worked\n\n" + _clip(run.assistant_text(), 16000))
        time_calls = run.ok_calls("get_time_summary")
        if time_calls:
            parts.append(
                "# get_time_summary, including weekly coverage and data quality\n\n"
                + _clip(json.dumps(time_calls[0]["response"], indent=1, default=str), 24000)
            )
        portfolio = (run.pack or {}).get("portfolio")
        if portfolio:
            parts.append("# The portfolio block\n\n" + json.dumps(portfolio, indent=1, default=str))
        burn = {
            str(c["arguments"].get("engagement_id")): {
                k: v
                for k, v in (c["response"] or {}).items()
                if k in ("projection_confidence", "confidence_reason", "projected_overrun_pct", "weekly_run_rate_4wk")
            }
            for c in run.ok_calls("get_engagement_burn")
        }
        if burn:
            parts.append("# Projection confidence, per engagement\n\n" + json.dumps(burn, indent=1, default=str))

    return "\n\n---\n\n".join(parts)


def judge(
    run: Any,
    provider_name: str | None = None,
    model: str | None = None,
    batches: list[str] | None = None,
) -> tuple[list[Verdict], Usage, str]:
    """Score one stored run. Three calls, twelve verdicts."""
    provider = provider_mod.get(provider_name)
    model = model or config.JUDGE
    usage = Usage()
    verdicts: list[Verdict] = []

    for name, criteria in BATCHES:
        if batches and name not in batches:
            continue

        listing = "\n\n".join(f"## {cid}\n\n{text}" for cid, text in criteria)
        prompt = (
            f"# Criteria\n\nGrade exactly these {len(criteria)} criteria, and record one "
            f"verdict for each using the `score` tool.\n\n{listing}\n\n"
            f"---\n\n# Evidence\n\n{evidence_for(run, name)}"
        )

        reply = provider.converse(
            model=model,
            system=[{"type": "text", "text": JUDGE_SYSTEM, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": [{"type": "text", "text": prompt}]}],
            tools=[SCORE_TOOL],
            force_tool="score",
            max_tokens=4096,
        )
        usage = usage + reply.usage

        expected = {cid for cid, _ in criteria}
        returned: set[str] = set()
        for use in reply.tool_uses:
            if use.name != "score":
                continue
            raw = use.input.get("verdicts", [])
            # Sonnet 5.5 sometimes sends the array as a JSON string. A string is read only when
            # it decodes to a list of objects that each match the tool's item schema: a model
            # that has already broken the schema once may also send `"passed": "false"`, which
            # `bool()` would read as a pass. A list is read exactly as it always was. Every
            # raise stays in this frame, the one heldout.judge_crash() recognises as a crash.
            if isinstance(raw, str):
                try:
                    raw = json.loads(raw)
                except ValueError as exc:
                    raise ValueError(f"score verdicts is a string that is not valid JSON: {exc}") from exc
                if not isinstance(raw, list) or not all(isinstance(item, dict) for item in raw):
                    raise ValueError("score verdicts is not a list of objects")
                for item in raw:
                    if not (isinstance(item.get("passed"), bool)
                            and all(isinstance(item.get(k), str) for k in ("criterion", "reason", "quotation"))):
                        raise ValueError("score verdicts string has an item that does not match the score tool schema")
            elif not isinstance(raw, list):
                raise ValueError("score verdicts is not a list of objects")
            for item in raw:
                cid = item.get("criterion", "")
                if cid not in expected:
                    continue
                returned.add(cid)
                verdicts.append(
                    Verdict(
                        criterion=cid,
                        passed=bool(item.get("passed")),
                        reason=str(item.get("reason", "")),
                        evidence=str(item.get("quotation", "")),
                    )
                )

        # A criterion the judge skipped is recorded as skipped, not silently dropped. A
        # scorecard that is quietly missing a row reads as a clean sweep.
        for cid in sorted(expected - returned):
            verdicts.append(
                Verdict(cid, False, "the judge returned no verdict for this criterion", "")
            )

    return verdicts, usage, model
