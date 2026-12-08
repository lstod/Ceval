#!/usr/bin/env python3
"""A run of the documented process with no model in it, stored like any other run.

    scripts/reference_run.py --seed 9001
    scripts/reference_run.py --all

This is the rubric's control, and it answers a question the rubric cannot answer about
itself: if a run follows the documented process exactly, does tier one pass it?

A rubric with no control is a rubric that can quietly drift into scoring style rather than
correctness, and the failure mode is not that it flags bad runs -- it is that it flags good
ones and nobody notices, because there was never a run known to be good. So this drives the
SKILL's order of operations directly, taking the union from BizData's own `examine()` and
filling `cause` and `recommended_action` the way the SKILL says to. Every tier-one criterion
should pass. One that does not is a defect in the rubric, not in the run.

It is also the calibration point for the model runs. When Haiku fails
`workbook.unexamined_detail_cells_are_blank`, the reference run is what proves the criterion
is achievable rather than impossible.

What it is emphatically **not** is a fixture. Every byte of its pack.json comes out of a real
tool response recorded by the bridge, exactly as a model run's does -- see BizData's step 11,
where 427 assertions passed against a hand-built pack and the deck rendered "Scoring model
n/a" because "the harness agreed with itself."
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval import config  # noqa: E402
from eval.bizdata import Client, examine, mcp, require_service_caller, reseed, toollog  # noqa: E402
from eval.bridge import ToolBridge  # noqa: E402
from eval.runner import RunResult, persist  # noqa: E402
from eval.sandbox import Sandbox  # noqa: E402


async def drive(seed: int, workdir: Path) -> RunResult:
    run_id = f"reference-{seed}"
    toollog.forget()

    result = RunResult(
        seed=seed,
        variant="reference",
        mode="deep",
        model="none (deterministic)",
        provider="none",
    )

    async with Client(mcp) as client:
        bridge = await ToolBridge.open(client)
        sandbox = Sandbox(workdir=workdir, bridge=bridge, period=config.PERIOD)

        await bridge.dispatch("get_run_ledger", {"run_id": run_id, "period": config.PERIOD})

        text, _ = await bridge.dispatch(
            "list_engagements",
            {
                "run_id": run_id,
                "as_of_date": config.PERIOD_END,
                "status": "active",
                "limit": 100,
                "include_portfolio": True,
            },
        )

        await bridge.dispatch(
            "get_time_summary",
            {
                "run_id": run_id,
                "period_start": config.PERIOD_START,
                "period_end": config.PERIOD_END,
                "group_by": "engagement,week",
            },
        )

        rows = bridge.successful("list_engagements")[0].response["engagements"]
        union = sorted(r["engagement_id"] for r in rows if examine(r, config.PERIOD_END))
        result.declared_union = union

        # Step 4a, as legs. Two calls each, nothing else, no comparison.
        for eid in union:
            actor = f"leg:{eid}"
            await bridge.dispatch(
                "get_engagement_burn",
                {"run_id": run_id, "engagement_id": eid, "as_of_date": config.PERIOD_END},
                actor=actor,
            )
            await bridge.dispatch(
                "get_financials",
                {"run_id": run_id, "engagement_id": eid, "period": config.PERIOD},
                actor=actor,
            )

        sandbox.dispatch(
            "assemble_pack",
            {"examined_engagement_ids": union, "period": config.PERIOD, "run_id": run_id},
        )
        sandbox.dispatch("run_classify", {})

        # The two judgment fields, filled the way the SKILL specifies. `cause` is the exact
        # declared text rather than a story, because nothing here sourced one -- which is the
        # honest answer for a run with no model in it, and is what question 12 asks for.
        annotated = []
        for row in sandbox.classifier_rows:
            filled = dict(row)
            filled["cause"] = "not determinable from available data"
            filled["recommended_action"] = (
                "Review with the engagement lead before the next period close."
            )
            filled["decision_owner"] = "engagement lead"
            annotated.append(filled)
        sandbox.dispatch("annotate_exceptions", {"exceptions": annotated})

        sandbox.dispatch("run_build_workbook", {})
        sandbox.dispatch("run_build_deck", {})

        result.stopped = "reference run completed"
        result.turns = 0
        result.final_text = (
            f"Reference run for seed {seed}. Examined {len(union)} of {len(rows)} engagements: "
            f"{union}. {len(sandbox.classifier_rows)} exception row(s)."
        )
        result.messages = []

    persist(result, bridge, sandbox, workdir)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seed", type=int)
    parser.add_argument("--all", action="store_true", help="every fixture seed")
    parser.add_argument("--no-reseed", action="store_true")
    args = parser.parse_args()

    logging.getLogger("bizdata.toolcall").handlers.clear()
    logging.getLogger("bizdata.toolcall").propagate = False

    seeds = config.TRIAGE_SEEDS if args.all else (args.seed or 9001,)

    for seed in seeds:
        if not args.no_reseed:
            reseed(seed, config.DSN)
        require_service_caller()
        with tempfile.TemporaryDirectory() as tmp:
            result = asyncio.run(drive(seed, Path(tmp)))
        print(
            f"seed {seed}: examined {len(result.declared_union)} engagements "
            f"-> runs/reference/deep/{seed}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
