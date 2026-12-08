#!/usr/bin/env python3
"""Step 1's Done-when conditions, as assertions.

    scripts/check_sandbox.py            seed 9001, reseeded
    scripts/check_sandbox.py --no-reseed

No model is involved. This drives the bridge and the sandbox directly, following the SKILL's
order of operations by hand, and asserts that a pack spliced from real tool responses builds
a real workbook and a real deck. If that does not hold, nothing a model does on top of it
can be scored -- and the failure would look like a model defect rather than a harness one,
which is the expensive way to find it.

It is also the answer to the fixture trap. BizData's step 11 shipped a deck rendering
"Scoring model n/a" while 427 assertions passed, because the harness built its pack in a
shape the documented process never produces. So this builds nothing by hand: every field in
pack.json comes out of a tool response recorded by the bridge.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval import config, skills  # noqa: E402
from eval.bizdata import (  # noqa: E402
    Checks,
    Client,
    anchors_for,
    examine,
    mcp,
    report,
    require_service_caller,
    reseed,
    toollog,
)
from eval.bridge import LEG_TOOLS, ORCHESTRATOR_TOOLS, ToolBridge  # noqa: E402
from eval.sandbox import Sandbox, specs as sandbox_specs  # noqa: E402

SEED = 9001
RUN_ID = "sandbox-check"


async def drive(workdir: Path, checks: Checks) -> None:
    """The SKILL's order of operations, by hand, with no model in the loop."""
    anchors = anchors_for(SEED)
    toollog.forget()

    async with Client(mcp) as client:
        bridge = await ToolBridge.open(client)

        specs = bridge.specs()
        checks.add(
            "the orchestrator sees the four non-detail tools, in the SKILL's order",
            [s["name"] for s in specs] == list(ORCHESTRATOR_TOOLS),
            ", ".join(s["name"] for s in specs),
        )
        checks.add(
            "the detail pair is not on the orchestrator's shelf; it is reached through legs",
            not (set(LEG_TOOLS) & {s["name"] for s in specs}),
            "get_engagement_burn and get_financials are leg-only",
        )
        checks.add(
            "every spec carries a JSON Schema the providers accept",
            all(s["input_schema"].get("type") == "object" for s in specs),
            "all object-typed",
        )
        leg_specs = bridge.specs(LEG_TOOLS)
        checks.add(
            "a leg sees only the two detail tools",
            [s["name"] for s in leg_specs] == list(LEG_TOOLS),
            ", ".join(s["name"] for s in leg_specs),
        )

        # Step 0.
        text, err = await bridge.dispatch("get_run_ledger", {"run_id": RUN_ID, "period": config.PERIOD})
        checks.add("get_run_ledger answers", not err, json.loads(text).get("decision", "")[:40])

        # Step 1.
        text, err = await bridge.dispatch(
            "list_engagements",
            {
                "run_id": RUN_ID,
                "as_of_date": config.PERIOD_END,
                "status": "active",
                "limit": 100,
                "include_portfolio": True,
            },
        )
        listed = json.loads(text)
        rows = listed["engagements"]
        checks.add("list_engagements paged to total_count in one call", len(rows) == listed["total_count"], f"{len(rows)}")

        # Step 2, portfolio-wide and unscoped.
        text, err = await bridge.dispatch(
            "get_time_summary",
            {
                "run_id": RUN_ID,
                "period_start": config.PERIOD_START,
                "period_end": config.PERIOD_END,
                "group_by": "engagement,week",
            },
        )
        checks.add("get_time_summary answers portfolio-wide", not err, "")

        # Step 4, the six triggers -- asked of BizData rather than reimplemented.
        union = sorted(r["engagement_id"] for r in rows if examine(r, config.PERIOD_END))
        checks.add(
            "the union is non-empty and narrower than the portfolio",
            0 < len(union) < len(rows),
            f"{len(union)} of {len(rows)} examined",
        )
        checks.add(
            "the concentrated engagement is in the baseline union",
            anchors["case_8_concentration_engagement"] in union,
            f"engagement {anchors['case_8_concentration_engagement']} "
            f"at {anchors.get('case_8_share')} share",
        )

        # Step 4a, as legs would.
        for eid in union:
            await bridge.dispatch(
                "get_engagement_burn",
                {"run_id": RUN_ID, "engagement_id": eid, "as_of_date": config.PERIOD_END},
                actor=f"leg:{eid}",
            )
            await bridge.dispatch(
                "get_financials",
                {"run_id": RUN_ID, "engagement_id": eid, "period": config.PERIOD},
                actor=f"leg:{eid}",
            )

        checks.add(
            "the bridge attributed every detail call to its leg",
            all(c.actor.startswith("leg:") for c in bridge.calls if c.tool in LEG_TOOLS),
            f"{len([c for c in bridge.calls if c.tool in LEG_TOOLS])} detail calls",
        )
        checks.add(
            "one run id across every call",
            bridge.run_ids_used() == [RUN_ID],
            ", ".join(bridge.run_ids_used()),
        )

        # -- the sandbox ------------------------------------------------------------------
        sandbox = Sandbox(workdir=workdir, bridge=bridge, period=config.PERIOD)

        names = [s["name"] for s in sandbox_specs()]
        checks.add(
            # Six since the first deep run. `publish_pack` presigns and then finalises, and
            # finalisation fails unless the bytes actually arrived in between -- which in
            # Cowork the agent does itself, and here nothing did. `upload_artifacts` is that
            # missing PUT.
            "the sandbox publishes the six tools that replace code execution",
            len(names) == 6 and "assemble_pack" in names and "upload_artifacts" in names,
            ", ".join(names),
        )

        text, err = sandbox.dispatch(
            "assemble_pack",
            {"examined_engagement_ids": union, "period": config.PERIOD, "run_id": RUN_ID},
        )
        summary = json.loads(text)
        checks.add("assemble_pack wrote pack.json", not err and sandbox.pack_path.exists(), text[:90])
        checks.add(
            "the splice found a response for every declared engagement",
            not summary.get("declared_without_burn") and not summary.get("declared_without_financials"),
            f"missing burn {summary.get('declared_without_burn')}, "
            f"missing financials {summary.get('declared_without_financials')}",
        )

        pack = json.loads(sandbox.pack_path.read_text())
        checks.add(
            "pack.json carries every key the builders read",
            all(k in pack for k in ("period", "run_id", "scoring_model_version", "run_ledger",
                                    "engagements", "portfolio", "time_summary", "burn",
                                    "financials", "exceptions")),
            ", ".join(sorted(pack)),
        )
        # The step 11 defect, asserted directly: a version at the top level, not only nested.
        checks.add(
            "scoring_model_version is lifted to the top level, not left nested",
            bool(pack.get("scoring_model_version")),
            str(pack.get("scoring_model_version")),
        )
        checks.add(
            "the portfolio block came through whole, with its clients",
            bool(pack.get("portfolio", {}).get("clients")),
            f"{len(pack.get('portfolio', {}).get('clients') or [])} clients",
        )

        text, err = sandbox.dispatch("run_classify", {})
        classified = json.loads(text)
        checks.add("classify.py ran and wrote the exceptions", not err, f"{classified.get('count')} rows")
        checks.add(
            "the classifier's rows were captured before the model could touch them",
            len(sandbox.classifier_rows) == classified.get("count"),
            f"{len(sandbox.classifier_rows)} captured",
        )

        # Fill the two judgment fields the way a compliant run would.
        rows_back = []
        for row in sandbox.classifier_rows:
            filled = dict(row)
            filled["cause"] = "not determinable from available data"
            filled["recommended_action"] = (
                "None. This trigger is a reason to look, not a decision to take."
            )
            filled["decision_owner"] = "engagement lead"
            rows_back.append(filled)
        text, err = sandbox.dispatch("annotate_exceptions", {"exceptions": rows_back})
        checks.add("annotate_exceptions wrote the rows back", not err, text[:80])

        text, err = sandbox.dispatch("run_build_workbook", {})
        checks.add(
            "build_workbook.py produced a workbook",
            not err and sandbox.workbook_path.exists(),
            f"{sandbox.workbook_path.stat().st_size:,} bytes" if sandbox.workbook_path.exists() else text[:150],
        )

        text, err = sandbox.dispatch("run_build_deck", {})
        checks.add(
            "build_deck.py produced a deck",
            not err and sandbox.deck_path.exists(),
            f"{sandbox.deck_path.stat().st_size:,} bytes" if sandbox.deck_path.exists() else text[:150],
        )

        # The deck must not be built from the workbook, and the surest sign it was not is
        # that the version reached it. This is the step 11 defect from the other side.
        if sandbox.deck_path.exists():
            from pptx import Presentation

            deck_text = "\n".join(
                shape.text_frame.text
                for slide in Presentation(str(sandbox.deck_path)).slides
                for shape in slide.shapes
                if shape.has_text_frame
            )
            checks.add(
                "the deck rendered the scoring model version rather than 'n/a'",
                pack["scoring_model_version"] in deck_text and "n/a" not in deck_text.lower(),
                f"looked for {pack['scoring_model_version']!r}",
            )

    # -- the system prompt, which step 2 will send ---------------------------------------
    prompt = skills.system_prompt("baseline")
    checks.add(
        "the system prompt carries all three Skills and the self-check",
        all(f"# Skill: {n}" in prompt for n in ("assemble-delivery-pack", "house-format", "scope-escalation"))
        and "self-check.md" in prompt,
        f"{len(prompt):,} bytes, roughly {len(prompt) // 4:,} tokens",
    )
    checks.add(
        "the environment note restates no threshold from the Skills",
        not any(token in skills.ENVIRONMENT_NOTE for token in ("70", "90", "median", "concentration", "15%")),
        "no threshold, no trigger, no engagement",
    )
    blocks = skills.system_blocks("baseline")
    checks.add(
        "the static prefix is marked for caching",
        len(blocks) == 1 and blocks[0].get("cache_control", {}).get("type") == "ephemeral",
        "cache_control ephemeral",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--no-reseed", action="store_true")
    parser.add_argument("--keep", type=Path, help="keep the working directory here")
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args()

    logging.getLogger("bizdata.toolcall").handlers.clear()
    logging.getLogger("bizdata.toolcall").propagate = False

    if not args.no_reseed:
        reseed(SEED, config.DSN)
    require_service_caller()

    checks = Checks(SEED)
    if args.keep:
        args.keep.mkdir(parents=True, exist_ok=True)
        asyncio.run(drive(args.keep, checks))
    else:
        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(drive(Path(tmp), checks))

    return 0 if report(SEED, checks, args.verbose) else 1


if __name__ == "__main__":
    raise SystemExit(main())
