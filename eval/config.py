"""Every id, path and price in one place.

The model ids are here rather than inline because swapping them is an experiment this
project actually runs. Step 3 gates on whether Haiku can hold the workflow, and if it
cannot, the deep sweep moves to Sonnet while the triage sweep stays where it is. That is a
one-line change here and nowhere else.
"""

from __future__ import annotations

import os
from pathlib import Path

CEVAL_ROOT = Path(__file__).resolve().parents[1]

# --- models -----------------------------------------------------------------------------
#
# Inference profile ids, not bare model ids. Every current Claude model publishes
# INFERENCE_PROFILE as its only supported inference type and none support ON_DEMAND, so
#
#     modelId="anthropic.claude-haiku-4-5-20251001-v1:0"
#
# comes back ValidationException: "Invocation of model ID ... with on-demand throughput
# isn't supported." Only the 2024-era anthropic.claude-3-haiku still has ON_DEMAND, which is
# why sample code from that era works and current models do not.
#
# The `us.` prefix keeps inference inside US regions. `global.` profiles are also active on
# this account and are cheaper to schedule, but "where does the data go" is a question a
# client's security team asks, and `us.` is the answer that ends the conversation.

REGION = "us-west-2"

# Sonnet, and the gate that decided it is in docs/evidence/step-3-haiku-gate.md.
#
# Haiku 4.5 was the plan of record here and it does not hold. It executes the order of
# operations correctly on all three gate seeds -- ledger, portfolio, coverage, fan-out,
# classify, build, publish -- and then skips the instruction to write out the six trigger
# lists, filters silently, and misses 5 of 12 engagements on seed 9001 and 6 of 12 on 9003.
# Sonnet wrote the lists out and matched ground truth exactly on all three.
#
# The escalation is the opposite of the shape anticipated below. It is not the deep sweep
# that needs the larger model, it is the *triage* sweep, because triage is the only thing
# the headline metric measures. On seed 9001 Haiku failed to examine the concentrated
# engagement, which is the metric the A/B is built on: a baseline that drops it one seed in
# three has a noise floor the size of the effect, and the chart would be measuring the
# runner instead of the Skill edit.

HAIKU = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
SONNET = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"

RUNNER = SONNET
JUDGE = SONNET

# Kept so the gate is reproducible: `--model haiku` re-runs it.
GATE_RUNNER = HAIKU

# The legs stay on Haiku, and the gate is the argument for it rather than against it. A leg
# is specified to return raw tool responses and compute nothing, and Haiku's failure was
# entirely in triage -- the fan-out legs it ran were clean on all three seeds, 6/6 on both
# leg criteria. Triage is where judgment lives and needs the larger model; the legs are
# where the token volume lives and do not.
#
# That split is the cheapest correct configuration this harness has found, and it is
# measurable here rather than assumed: these are two settings, not one.
LEG_MODEL = HAIKU

# USD per million tokens, from the Bedrock price list. Cache reads bill at roughly a tenth of
# the input rate, cache writes at 1.25x. These drive the scorecard's cost column, so a run
# reports what it cost rather than what it was estimated to cost.
PRICING = {
    "us.anthropic.claude-haiku-4-5-20251001-v1:0": {
        "input": 1.00, "output": 5.00, "cache_read": 0.10, "cache_write": 1.25,
    },
    "us.anthropic.claude-sonnet-4-5-20250929-v1:0": {
        "input": 3.00, "output": 15.00, "cache_read": 0.30, "cache_write": 3.75,
    },
}

# --- BizData ----------------------------------------------------------------------------
#
# Imported, never copied. A vendored SKILL.md drifts from the one under test, and a harness
# scoring a stale copy of the thing it is meant to be scoring is exactly the defect this
# repository exists to find.

BIZDATA_ROOT = Path(
    os.environ.get("BIZDATA_ROOT", CEVAL_ROOT.parent / "BizData")
).resolve()

# --- fixtures ---------------------------------------------------------------------------

PERIOD = "2026-08"
PERIOD_START = f"{PERIOD}-01"
PERIOD_END = "2026-08-31"

# Reserved by BizData for exactly this, and untouched by its own harnesses so that a score
# moving between runs means the Skill moved and not the fixture.
TRIAGE_SEEDS = tuple(range(9001, 9016))

# The deep sweep is narrow on purpose. Its job is to prove the harness drives the documented
# process end to end, not to sample the portfolio space -- that is the triage sweep's job.
DEEP_SEEDS = (9001, 9002, 9003)

DSN = os.environ.get(
    "BIZDATA_DSN", "postgresql://bizdata:bizdata@localhost:5433/bizdata"
)

# --- layout -----------------------------------------------------------------------------

RUNS_DIR = CEVAL_ROOT / "runs"
VARIANTS_DIR = CEVAL_ROOT / "variants"
EVIDENCE_DIR = CEVAL_ROOT / "docs" / "evidence"

VARIANTS = ("baseline", "regression")


def price(model: str) -> dict[str, float]:
    if model not in PRICING:
        raise KeyError(
            f"no price for {model}. Add it to PRICING rather than letting the scorecard "
            f"report a cost of zero for a model that was billed."
        )
    return PRICING[model]
