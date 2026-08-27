#!/usr/bin/env python3
"""Step 6: measure how far the judge and a human agree, before trusting a single score.

    scripts/validate_judge.py --source runs/baseline/deep/sonnet-4-5/9001
    scripts/validate_judge.py --report

An unvalidated judge is a number with no error bar. This produces the error bar.

The set is built two ways, because neither alone is enough:

**Hand labels on real runs.** Written in `labels.jsonl` with the reason each was assigned,
and every one is checkable by reading the stored evidence -- "the transcript announces the
six trigger lists and then never writes them" is a fact about a file, not an opinion.

**Injected defects.** A run that passes, copied and broken in one specific way. The label is
a record of what was done to the file rather than a judgment about it. See
`rubric/validation/mutations.py`.

Two numbers come out, and reporting only the first would be misleading:

- **sensitivity** -- of the pairs that should fail, how many did the judge fail?
- **specificity** -- of the pairs that should pass, how many did it pass? A judge that fails
  everything scores 100% sensitivity and is worthless.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval import config  # noqa: E402
from rubric import judge as judge_mod  # noqa: E402
from rubric.deterministic import Run  # noqa: E402
from rubric.validation import mutations as mut  # noqa: E402

LABELS = config.CEVAL_ROOT / "rubric" / "validation" / "labels.jsonl"
RESULTS = config.CEVAL_ROOT / "rubric" / "validation" / "agreement.json"

BATCH_OF = {
    criterion: name for name, batch in judge_mod.BATCHES for criterion, _ in batch
}


def load_labels() -> list[dict]:
    if not LABELS.exists():
        return []
    return [json.loads(line) for line in LABELS.read_text().splitlines() if line.strip()]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", default="runs/baseline/deep/sonnet-4-5/9001")
    parser.add_argument("--provider", choices=("anthropic", "bedrock"), default=None)
    parser.add_argument("--report", action="store_true", help="reprint the last result")
    args = parser.parse_args()

    logging.getLogger("bizdata.toolcall").handlers.clear()
    for noisy in ("httpx", "httpcore", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    if args.report:
        if not RESULTS.exists():
            print("no validation run recorded yet", file=sys.stderr)
            return 1
        print(json.dumps(json.loads(RESULTS.read_text()), indent=2))
        return 0

    source = Path(args.source)
    pairs: list[dict] = []

    # 1. Hand labels on real runs.
    for label in load_labels():
        pairs.append({**label, "kind": "hand"})

    # 2. Injected defects, one run per mutation.
    built = mut.build(source)
    for mutation, path in built:
        pairs.append(
            {
                "run": str(path),
                "criterion": mutation.criterion,
                "expected": mutation.expected,
                "why": mutation.why,
                "kind": "injected",
            }
        )

    # Group by run so each run's judge calls are made once, and only for the batches that
    # some label in this set actually asks about.
    wanted: dict[str, set[str]] = defaultdict(set)
    for pair in pairs:
        wanted[pair["run"]].add(BATCH_OF[pair["criterion"]])

    verdicts: dict[tuple[str, str], bool] = {}
    reasons: dict[tuple[str, str], str] = {}
    cost = 0.0

    for run_path, batches in sorted(wanted.items()):
        path = Path(run_path)
        if not (path / "run.json").exists():
            print(f"  skipping {run_path}: not stored", file=sys.stderr)
            continue
        run = Run(path)
        got, usage, model = judge_mod.judge(
            run, provider_name=args.provider, batches=sorted(batches)
        )
        cost += usage.cost(model)
        for verdict in got:
            verdicts[(run_path, verdict.criterion)] = verdict.passed
            reasons[(run_path, verdict.criterion)] = verdict.reason
        print(f"  judged {run_path} ({', '.join(sorted(batches))})")

    rows = []
    for pair in pairs:
        key = (pair["run"], pair["criterion"])
        if key not in verdicts:
            continue
        rows.append(
            {
                **pair,
                "judge_said": verdicts[key],
                "agreed": verdicts[key] == pair["expected"],
                "judge_reason": reasons.get(key, ""),
            }
        )

    should_fail = [r for r in rows if not r["expected"]]
    should_pass = [r for r in rows if r["expected"]]
    caught = [r for r in should_fail if r["agreed"]]
    clean = [r for r in should_pass if r["agreed"]]

    summary = {
        "pairs": len(rows),
        "agreement": round(sum(1 for r in rows if r["agreed"]) / len(rows), 3) if rows else 0,
        "sensitivity": {
            "caught": len(caught),
            "of": len(should_fail),
            "rate": round(len(caught) / len(should_fail), 3) if should_fail else None,
        },
        "specificity": {
            "clean": len(clean),
            "of": len(should_pass),
            "rate": round(len(clean) / len(should_pass), 3) if should_pass else None,
        },
        "judge_model": config.JUDGE,
        "cost_usd": round(cost, 4),
        "disagreements": [
            {
                "run": r["run"],
                "criterion": r["criterion"],
                "expected": r["expected"],
                "judge_said": r["judge_said"],
                "why_labelled": r["why"],
                "judge_reason": r["judge_reason"],
            }
            for r in rows
            if not r["agreed"]
        ],
    }

    RESULTS.write_text(json.dumps({"summary": summary, "rows": rows}, indent=2))

    print(f"\n{'':<3}{'expected':<9}{'judge':<8}{'criterion':<58}kind")
    for row in rows:
        mark = " " if row["agreed"] else "X"
        print(
            f"{mark:<3}{('fail' if not row['expected'] else 'pass'):<9}"
            f"{('fail' if not row['judge_said'] else 'pass'):<8}{row['criterion'][:56]:<58}{row['kind']}"
        )

    print(
        f"\nagreement    {summary['agreement']:.0%} over {summary['pairs']} pairs\n"
        f"sensitivity  {summary['sensitivity']['caught']}/{summary['sensitivity']['of']} "
        f"injected or observed defects caught\n"
        f"specificity  {summary['specificity']['clean']}/{summary['specificity']['of']} "
        f"correct behaviours left alone\n"
        f"cost         ${summary['cost_usd']:.4f}\n"
        f"written      {RESULTS}"
    )

    for d in summary["disagreements"]:
        print(f"\nDISAGREED  {d['criterion']}  ({d['run']})")
        print(f"  labelled {'fail' if not d['expected'] else 'pass'}: {d['why_labelled']}")
        print(f"  judge said {'fail' if not d['judge_said'] else 'pass'}: {d['judge_reason'][:200]}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
