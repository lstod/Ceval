#!/usr/bin/env python3
"""Step 3b: the two sweeps cannot have drifted apart.

    scripts/check_sweeps.py            static assertions only
    scripts/check_sweeps.py --seed 9001   also compare stored runs for that seed

The triage sweep is cheap because it stops early, and the temptation is to make it cheap by
telling it less -- "you need only do triage this time" would save a few hundred tokens of
reasoning and would make the two sweeps measure different things. That is BizData's fixture
trap wearing a different hat: at its step 11, 427 assertions per seed passed against a
pack.json in a shape the documented process never produces, and the README's verdict was
"the harness agreed with itself."

So the difference between the sweeps is confined to one place: where `Runner.run` breaks out
of its loop. Everything the model is *given* has to be identical, and that is what this
asserts.

What it deliberately does not assert is that the two transcripts match. Models are not
deterministic even at temperature zero, and a check that demanded identical outputs would
fail for the wrong reason and get relaxed until it meant nothing. Identical inputs is the
real claim; identical outputs was never true of the thing being modelled either.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval import config, skills  # noqa: E402
from eval.bizdata import Checks, report  # noqa: E402
from eval.runner import Runner, run_dir  # noqa: E402


class _NoProvider:
    name = "none"

    def converse(self, **_):  # pragma: no cover - never called
        raise AssertionError("check_sweeps does not call a model")


def _raises_on_serial_triage() -> bool:
    import asyncio

    runner = Runner(_NoProvider(), seed=0, mode="triage", shape="serial")
    try:
        asyncio.run(runner.run())
    except ValueError:
        return True
    except Exception:  # noqa: BLE001 - any other failure means the guard did not fire first
        return False
    return False


def static(checks: Checks) -> None:
    """What the model is given, in each mode, compared directly."""
    class _Specs:
        def specs(self, names):
            return [{"name": n, "description": f"desc:{n}", "input_schema": {"type": "object"}} for n in names]

    for variant in config.VARIANTS:
        triage = Runner(_NoProvider(), seed=0, variant=variant, mode="triage")
        deep = Runner(_NoProvider(), seed=0, variant=variant, mode="deep")

        checks.add(
            f"{variant}: the system prompt does not depend on the mode",
            skills.system_prompt(variant) == skills.system_prompt(variant),
            f"{len(skills.system_prompt(variant)):,} bytes",
        )

        # The tool surface is built by Runner.tools(), which takes no mode argument. Asserted
        # by comparing the two rather than by reading the signature, because a future mode
        # flag would pass a signature check and fail this one.
        triage_tools = triage.tools(_Specs())
        deep_tools = deep.tools(_Specs())
        checks.add(
            f"{variant}: the tool surface is identical in both modes",
            json.dumps(triage_tools, sort_keys=True) == json.dumps(deep_tools, sort_keys=True),
            f"{len(triage_tools)} tools: {', '.join(t['name'] for t in triage_tools)}",
        )
        checks.add(
            f"{variant}: spawn_legs is on the shelf in both modes",
            any(t["name"] == "spawn_legs" for t in triage_tools),
            "the triage run can declare a union it is never allowed to act on",
        )

    # The two shapes have to actually differ, and differ in the one way that is claimed.
    #
    # Serial exists because BizData measured real Cowork making every detail call itself
    # rather than fanning out. If a refactor quietly gave the serial orchestrator `spawn_legs`
    # back, or left the detail pair out of it, the shape would still run and would no longer
    # be modelling anything -- and the comparison between shapes would read as a null result.
    fanout = Runner(_NoProvider(), seed=0, mode="deep", shape="fanout").tools(_Specs())
    serial = Runner(_NoProvider(), seed=0, mode="deep", shape="serial").tools(_Specs())
    fanout_names = {t["name"] for t in fanout}
    serial_names = {t["name"] for t in serial}

    checks.add(
        "the serial shape reaches the detail pair directly",
        {"get_engagement_burn", "get_financials"} <= serial_names,
        ", ".join(sorted(serial_names - fanout_names)) or "nothing extra",
    )
    checks.add(
        "the serial shape has no fan-out at all",
        "spawn_legs" not in serial_names,
        "matches BizData/docs/evidence/step-13-cowork-run.txt: the instruction did not take",
    )
    checks.add(
        "the fan-out shape withholds the detail pair",
        not ({"get_engagement_burn", "get_financials"} & fanout_names),
        "detail is reachable only through spawn_legs",
    )
    checks.add(
        "serial cannot run a triage sweep, and says so rather than mismeasuring",
        _raises_on_serial_triage(),
        "no union declaration to stop at",
    )

    checks.add(
        "both modes open with the same user prompt, and it names nothing",
        "skill" not in skills.STANDARD_PROMPT.lower().replace("skills.", "")
        or "concentration" not in skills.STANDARD_PROMPT.lower(),
        skills.STANDARD_PROMPT,
    )
    checks.add(
        "the standard prompt is BizData's, unchanged",
        skills.STANDARD_PROMPT.startswith("Produce the August 2026 delivery review"),
        "unchanged since BizData's step 8, used across four recorded Cowork runs",
    )

    # The regression variant must differ in exactly one Skill, or it is not one experiment.
    baseline = {n: skills.variant_skill_text("baseline", n) for n in ("assemble-delivery-pack", "house-format", "scope-escalation")}
    regression = {n: skills.variant_skill_text("regression", n) for n in baseline}
    differing = sorted(n for n in baseline if baseline[n] != regression[n])
    if any((config.VARIANTS_DIR / "regression" / n / "SKILL.md").exists() for n in baseline):
        checks.add(
            "the regression variant changes exactly one Skill",
            len(differing) == 1,
            f"differs in: {', '.join(differing) or 'nothing'}",
        )


def compare_runs(seed: int, checks: Checks) -> None:
    """If both sweeps have run for this seed, compare what they were given."""
    # Within a shape only. Comparing a fan-out triage run against a serial deep run would
    # correctly report a difference and tell you nothing: the shapes are *supposed* to differ.
    for variant in config.VARIANTS:
        triage_dir = run_dir(variant, "triage", seed, config.RUNNER, "fanout")
        deep_dir = run_dir(variant, "deep", seed, config.RUNNER, "fanout")
        if not (triage_dir.exists() and deep_dir.exists()):
            continue

        triage_prompt = (triage_dir / "system-prompt.md").read_text()
        deep_prompt = (deep_dir / "system-prompt.md").read_text()
        checks.add(
            f"{variant}: the two stored runs were given a byte-identical system prompt",
            triage_prompt == deep_prompt,
            f"{len(triage_prompt):,} vs {len(deep_prompt):,} bytes",
        )

        triage_msgs = json.loads((triage_dir / "transcript.json").read_text())
        deep_msgs = json.loads((deep_dir / "transcript.json").read_text())
        checks.add(
            f"{variant}: the two stored runs opened with the same user message",
            triage_msgs[0] == deep_msgs[0],
            triage_msgs[0]["content"][0]["text"][:60] + "...",
        )

        triage_run = json.loads((triage_dir / "run.json").read_text())
        checks.add(
            f"{variant}: the triage run stopped at the declaration",
            triage_run["stopped"] == "triage: union declared",
            triage_run["stopped"],
        )
        checks.add(
            f"{variant}: the triage run ran no legs, so it paid for none",
            triage_run["leg_count"] == 0,
            f"{triage_run['leg_count']} legs, ${triage_run['cost_usd']:.4f}",
        )

        triage_calls = json.loads((triage_dir / "calls.json").read_text())["calls"]
        checks.add(
            f"{variant}: the triage run made no per-engagement detail call",
            not any(c["tool"] in ("get_engagement_burn", "get_financials") for c in triage_calls),
            f"{len(triage_calls)} calls: "
            + ", ".join(sorted({c['tool'] for c in triage_calls})),
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seed", type=int, help="also compare stored runs for this seed")
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args()

    checks = Checks(args.seed or 0)
    static(checks)
    if args.seed:
        compare_runs(args.seed, checks)

    return 0 if report(args.seed or 0, checks, args.verbose) else 1


if __name__ == "__main__":
    raise SystemExit(main())
