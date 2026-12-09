#!/usr/bin/env python3
"""Run many runs, reseeding between each, storing every one.

    scripts/sweep.py --mode triage --variants baseline regression      15 x 2, the headline
    scripts/sweep.py --mode deep --variants baseline regression --seeds 9001 9002 9003
    scripts/sweep.py --mode deep --seeds 9001 --model haiku            re-run the step-3 gate

Sequential, and deliberately so. Every run reseeds local Postgres, and two runs in flight at
once would have the second reading the first's portfolio -- a race that would not crash, would
not log anything, and would silently score one seed's model against another seed's data.
That failure is unfalsifiable after the fact, which is the worst kind.

Failures are recorded and the sweep continues. One run hitting a rate limit at seed 9011
should not throw away the ten before it.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import tempfile
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval import config, provider as provider_mod  # noqa: E402
from eval.bizdata import require_service_caller, reseed  # noqa: E402
from eval.runner import Runner, persist  # noqa: E402


async def one(args, seed: int, variant: str, workdir: Path):
    provider = provider_mod.get(args.provider)
    runner = Runner(
        provider,
        seed=seed,
        variant=variant,
        mode=args.mode,
        model=args.model,
        shape=args.shape,
        workdir=workdir,
    )
    result = await runner.run()
    persist(result, runner.bridge, runner.sandbox, workdir)
    return result, runner


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", default="triage", choices=("triage", "deep"))
    parser.add_argument("--variants", nargs="+", default=["baseline", "regression"])
    parser.add_argument("--seeds", nargs="+", type=int, default=None)
    parser.add_argument("--model", default=config.RUNNER)
    parser.add_argument(
        "--shape",
        choices=("fanout", "serial"),
        default="fanout",
        help="fanout: the workflow as written. serial: as Cowork actually executes it.",
    )
    parser.add_argument("--provider", choices=("anthropic", "bedrock"), default=None)
    args = parser.parse_args()
    # Before the first reseed: an id with no price or no slug fails here, not in persist()
    # after thirty runs have been paid for.
    args.model = config.resolve_model(args.model)

    logging.getLogger("bizdata.toolcall").handlers.clear()
    logging.getLogger("bizdata.toolcall").propagate = False
    for noisy in ("httpx", "httpcore", "anthropic", "botocore", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    seeds = args.seeds or list(
        config.TRIAGE_SEEDS if args.mode == "triage" else config.DEEP_SEEDS
    )

    total_cost = 0.0
    failures: list[str] = []
    started = time.perf_counter()
    planned = len(seeds) * len(args.variants)
    done = 0

    print(
        f"{planned} run(s): {len(seeds)} seed(s) x {len(args.variants)} variant(s), "
        f"{args.mode}/{args.shape} on {args.model}\n"
    )

    for seed in seeds:
        reseed(seed, config.DSN)
        require_service_caller()
        for variant in args.variants:
            done += 1
            label = f"[{done}/{planned}] {variant}/{args.mode}/{seed}"
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    result, runner = asyncio.run(one(args, seed, variant, Path(tmp)))
                total_cost += result.cost
                failed_calls = len([c for c in runner.bridge.calls if not c.ok])
                print(
                    f"{label:<40} {result.turns:>2} turns  "
                    f"{len(runner.bridge.calls):>3} calls  "
                    f"{len(result.declared_union):>2} examined  "
                    f"${result.cost:.4f}  {result.elapsed_s:>5.1f}s"
                    + (f"  {failed_calls} FAILED CALLS" if failed_calls else "")
                )
            except Exception as exc:  # noqa: BLE001 - the sweep continues
                failures.append(f"{label}: {type(exc).__name__}: {exc}")
                print(f"{label:<40} ERROR {type(exc).__name__}: {str(exc)[:80]}")
                traceback.print_exc(limit=2)

    print(
        f"\n{done - len(failures)} of {planned} run(s) stored, "
        f"${total_cost:.4f}, {time.perf_counter() - started:.0f}s"
    )
    for failure in failures:
        print(f"  FAILED  {failure}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
