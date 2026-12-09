#!/usr/bin/env python3
"""Step 6: measure how far the judge and a human agree, before trusting a single score.

    scripts/validate_judge.py --model sonnet-5-5 --source runs/baseline/deep/fanout/sonnet-4-5/9001
    scripts/validate_judge.py --report --model sonnet-4-5

An unvalidated judge is a number with no error bar. This produces the error bar.

The set is built two ways, because neither alone is enough:

**Hand labels on real runs.** Written in `labels.jsonl` with the reason each was assigned,
and every one is checkable by reading the stored evidence -- "the transcript announces the
six trigger lists and then never writes them" is a fact about a file, not an opinion.

**Injected defects.** A run that passes, copied and broken in one specific way. The label is
a record of what was done to the file rather than a judgment about it. See
`rubric/validation/mutations.py`. The copies are judged where they are stored under
`runs/_validation/`, and never rebuilt here: rebuilding used to delete them first.

Two numbers come out, and reporting only the first would be misleading:

- **sensitivity** -- of the pairs that should fail, how many did the judge fail?
- **specificity** -- of the pairs that should pass, how many did it pass? A judge that fails
  everything scores 100% sensitivity and is worthless.

A criterion the judge returned no verdict for is a disagreement, whatever it was labelled.
Counted as a fail it would score as a caught defect on an expected-fail pair, which is the
flattering direction; dropped, it would shrink the denominator without saying so.

Each model's result has its own file, `agreement-<slug>.json`, and an existing one is not
replaced without `--overwrite`: the Sonnet 4.5 figure can no longer be re-measured, because
the model is retired, so that file is the only copy there will ever be.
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

VALIDATION = config.CEVAL_ROOT / "rubric" / "validation"
LABELS = VALIDATION / "labels.jsonl"
SOURCE = "runs/baseline/deep/fanout/sonnet-4-5/9001"

# What `judge()` records for a criterion it was asked about and did not answer.
NO_VERDICT = "the judge returned no verdict for this criterion"

BATCH_OF = {
    criterion: name for name, batch in judge_mod.BATCHES for criterion, _ in batch
}


def _absolute(path: str | Path) -> Path:
    """Relative paths are the repository's, whatever directory this was started from."""
    path = Path(path)
    return path if path.is_absolute() else config.CEVAL_ROOT / path


def _relative(path: Path) -> str:
    """The form written to a result file: `runs/...`, never a home directory.

    A path outside the repository has no such form and is returned absolute, which is how the
    missing-run check recognises it: such a run is refused, never judged, so its path never
    reaches a result file that may be committed.
    """
    resolved, root = path.resolve(), config.CEVAL_ROOT.resolve()
    return resolved.relative_to(root).as_posix() if resolved.is_relative_to(root) else str(path)


def load_labels(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model", default=config.JUDGE, help="alias or full id of the judge")
    parser.add_argument("--labels", type=Path, default=LABELS)
    parser.add_argument("--source", default=SOURCE, help="the run the stored mutations were built from")
    parser.add_argument("--out", type=Path, default=None, help="default rubric/validation/agreement-<slug>.json")
    parser.add_argument("--overwrite", action="store_true", help="replace an existing --out")
    parser.add_argument("--provider", choices=("anthropic", "bedrock"), default=None)
    parser.add_argument("--report", action="store_true", help="reprint this model's result")
    args = parser.parse_args()

    model = config.resolve_model(args.model)
    out = _absolute(args.out) if args.out else VALIDATION / f"agreement-{config.model_slug(model)}.json"
    shown = _relative(out)

    logging.getLogger("bizdata.toolcall").handlers.clear()
    for noisy in ("httpx", "httpcore", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    if args.report:
        if not out.exists():
            print(f"no validation recorded for {model} ({shown})", file=sys.stderr)
            return 1
        print(json.dumps(json.loads(out.read_text()), indent=2))
        return 0

    if out.exists() and not args.overwrite:
        print(f"{shown} exists; pass --overwrite to replace it", file=sys.stderr)
        return 1

    source = _absolute(args.source)
    pairs: list[dict] = []

    # 1. Hand labels on real runs.
    for label in load_labels(_absolute(args.labels)):
        pairs.append({**label, "run": _relative(_absolute(label["run"])), "kind": "hand"})

    # 2. Injected defects, one stored run per mutation, read in place. The source's seed
    # names them; without the source they are skipped here and the source reported below.
    if (source / "run.json").exists():
        seed = str(json.loads((source / "run.json").read_text())["seed"])
        for mutation in mut.MUTATIONS:
            pairs.append(
                {
                    "run": _relative(mut.VALIDATION_DIR / mutation.name / "deep" / "mutated" / seed),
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

    # All of them, before a single paid call: a set that silently lost a run would report an
    # agreement figure over fewer pairs than it claims to have. A run outside the repository
    # counts as missing even if it exists, because only `runs/...` paths may be written out.
    runs = set(wanted) | {_relative(source)}
    missing = [
        run for run in sorted(runs)
        if Path(run).is_absolute() or not (_absolute(run) / "run.json").exists()
    ]
    for run in missing:
        where = " (outside the repository)" if Path(run).is_absolute() else ""
        print(f"missing run: {run}{where}", file=sys.stderr)
    if missing:
        return 2

    verdicts: dict[tuple[str, str], bool] = {}
    reasons: dict[tuple[str, str], str] = {}
    cost = 0.0

    for run_path, batches in sorted(wanted.items()):
        got, usage, used = judge_mod.judge(
            Run(_absolute(run_path)),
            provider_name=args.provider,
            model=model,
            batches=sorted(batches),
        )
        cost += usage.cost(used)
        for verdict in got:
            verdicts[(run_path, verdict.criterion)] = verdict.passed
            reasons[(run_path, verdict.criterion)] = verdict.reason
        print(f"  judged {run_path} ({', '.join(sorted(batches))})")

    rows = []
    for pair in pairs:
        key = (pair["run"], pair["criterion"])
        reason = reasons.get(key, NO_VERDICT)
        said = verdicts.get(key, False)
        rows.append(
            {
                **pair,
                "judge_said": said,
                "agreed": reason != NO_VERDICT and said == pair["expected"],
                "judge_reason": reason,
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
        "no_verdict": sum(1 for r in rows if r["judge_reason"] == NO_VERDICT),
        "judge_model": model,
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

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"summary": summary, "rows": rows}, indent=2))

    print(f"\n{'':<3}{'expected':<9}{'judge':<8}{'criterion':<58}kind")
    for row in rows:
        mark = " " if row["agreed"] else "X"
        said = "none" if row["judge_reason"] == NO_VERDICT else ("pass" if row["judge_said"] else "fail")
        print(
            f"{mark:<3}{('fail' if not row['expected'] else 'pass'):<9}"
            f"{said:<8}{row['criterion'][:56]:<58}{row['kind']}"
        )

    print(
        f"\nagreement    {summary['agreement']:.0%} over {summary['pairs']} pairs\n"
        f"sensitivity  {summary['sensitivity']['caught']}/{summary['sensitivity']['of']} "
        f"injected or observed defects caught\n"
        f"specificity  {summary['specificity']['clean']}/{summary['specificity']['of']} "
        f"correct behaviours left alone\n"
        f"no verdict   {summary['no_verdict']}\n"
        f"judge        {model}\n"
        f"cost         ${summary['cost_usd']:.4f}\n"
        f"written      {shown}"
    )

    for d in summary["disagreements"]:
        print(f"\nDISAGREED  {d['criterion']}  ({d['run']})")
        print(f"  labelled {'fail' if not d['expected'] else 'pass'}: {d['why_labelled']}")
        print(f"  judge said {'fail' if not d['judge_said'] else 'pass'}: {d['judge_reason'][:200]}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
