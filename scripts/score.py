#!/usr/bin/env python3
"""Score stored runs. Never runs the agent.

    scripts/score.py                          every run under runs/
    scripts/score.py --variant baseline --mode triage
    scripts/score.py --run runs/baseline/deep/9001
    scripts/score.py --judge                  also run tier two (costs judge tokens)
    scripts/score.py --report                 render the markdown and the PNG

This is the half of the project that gets iterated on. The runs are bought once and stored
whole -- transcript, every tool call and response, both artifacts, the server log -- so
changing a threshold here and re-scoring costs nothing, and changing a judge prompt costs
judge tokens only. Getting that boundary wrong is what turns an eight dollar project into a
two hundred dollar one.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval import config  # noqa: E402
from rubric import deterministic  # noqa: E402
from scorecard import report as report_mod, store  # noqa: E402


def find_runs(args: argparse.Namespace) -> list[Path]:
    if args.run:
        # A held-out source run is judged once, by scripts/heldout.py, after its labels are in.
        # Scoring it here would put a judge verdict on a held-out seed before that, and its rows
        # on the scorecard.
        if (Path(args.run) / "HELDOUT").exists():
            print(
                f"refused: {args.run} is a held-out run (rubric/validation/heldout.jsonl); "
                f"score it with scripts/heldout.py",
                file=sys.stderr,
            )
            raise SystemExit(2)
        return [Path(args.run)]
    # runs/<variant>/<mode>/<shape>/<model>/<seed>/
    out = []
    for path in sorted(config.RUNS_DIR.glob("*/*/*/*/*")):
        if not (path / "run.json").exists():
            continue
        if (path / "HELDOUT").exists():
            continue
        # `runs/_validation/` holds deliberately corrupted copies for judging the judge. They
        # sat at a shallower depth than real runs until shape was added to the path, and were
        # excluded by accident rather than on purpose -- which would have put eight broken runs
        # onto the scorecard the moment the glob got one level deeper.
        if path.parts[-5].startswith("_"):
            continue
        variant, mode, shape, model = path.parts[-5], path.parts[-4], path.parts[-3], path.parts[-2]
        if args.variant and variant != args.variant:
            continue
        if args.mode and mode != args.mode:
            continue
        if args.model and model != args.model:
            continue
        if args.shape and shape != args.shape:
            continue
        out.append(path)
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run", help="one run directory")
    parser.add_argument("--variant")
    parser.add_argument("--mode", choices=("triage", "deep"))
    parser.add_argument("--model", help="model slug, e.g. haiku-4-5")
    parser.add_argument("--shape", choices=("fanout", "serial"))
    parser.add_argument("--judge", action="store_true", help="also run tier two")
    parser.add_argument("--provider", choices=("anthropic", "bedrock"), default=None)
    parser.add_argument("--report", action="store_true", help="render the scorecard")
    parser.add_argument("--quiet", "-q", action="store_true")
    args = parser.parse_args()

    runs = find_runs(args)
    if not runs and not args.report:
        print("no stored runs found under runs/", file=sys.stderr)
        return 1

    judge_mod = None
    if args.judge:
        from rubric import judge as judge_mod  # noqa: PLC0415

    total_rows = 0
    for path in runs:
        run, scores = deterministic.score(path)
        rows = [
            store.Row(
                variant=run.variant,
                seed=run.seed,
                mode=run.mode,
                shape=run.meta.get("shape", "fanout"),
                criterion=s.criterion,
                tier=s.tier,
                passed=s.passed,
                detail=s.detail,
                model=run.meta["model"],
                provider=run.meta["provider"],
                cost_usd=run.meta["cost_usd"],
                input_tokens=run.meta["usage"]["input_tokens"],
                output_tokens=run.meta["usage"]["output_tokens"],
                cache_read_tokens=run.meta["usage"]["cache_read_tokens"],
            )
            for s in scores
        ]

        if args.judge and run.deep:
            verdicts, usage, model = judge_mod.judge(run, provider_name=args.provider)
            for verdict in verdicts:
                rows.append(
                    store.Row(
                        variant=run.variant,
                        seed=run.seed,
                        mode=run.mode,
                        shape=run.meta.get("shape", "fanout"),
                        criterion=verdict.criterion,
                        tier="judge",
                        passed=verdict.passed,
                        detail=verdict.evidence,
                        judge_reason=verdict.reason,
                        model=model,
                        provider=args.provider or "anthropic",
                        cost_usd=usage.cost(model),
                    )
                )

        total_rows += store.append(rows)

        if not args.quiet:
            applicable = [s for s in scores if s.passed is not None]
            failed = [s for s in applicable if not s.passed]
            print(f"\n{run.variant}/{run.mode}/{run.seed}  {run.meta['model']}")
            print(
                f"  tier one: {len(applicable) - len(failed)}/{len(applicable)} passed, "
                f"{len(scores) - len(applicable)} not applicable"
            )
            for s in failed:
                print(f"    FAIL  {s.criterion}: {s.detail}")

    if args.report:
        text = report_mod.markdown()
        out = config.CEVAL_ROOT / "scorecard" / "scorecard.md"
        out.write_text(text)
        png = report_mod.chart()
        print(f"\nwrote {out}")
        if png:
            print(f"wrote {png}")
        print()
        print(text)

    if not args.quiet:
        print(f"\n{total_rows} score(s) recorded in {store.DEFAULT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
