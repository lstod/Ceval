#!/usr/bin/env python3
"""One run, recorded under runs/.

    scripts/run_once.py --seed 9001                        deep, baseline
    scripts/run_once.py --seed 9001 --mode triage
    scripts/run_once.py --seed 9001 --variant regression
    scripts/run_once.py --seed 9001 --model haiku          re-run the step-3 gate

Reseeds through check_tools.reseed() unless told not to, which is what keeps this pointed at
local Postgres. seed.py's --backend defaults to BIZDATA_DB_BACKEND, so a shell that has
evaluated `terraform output shell_exports` says "aws" and would rewrite the deployed
database instead. BizData found that at its step 9, after sixteen such rewrites.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval import config, provider as provider_mod  # noqa: E402
from eval.bizdata import require_service_caller, reseed  # noqa: E402
from eval.runner import Runner, persist  # noqa: E402


async def go(args: argparse.Namespace, workdir: Path) -> int:
    provider = provider_mod.get(args.provider)
    runner = Runner(
        provider,
        seed=args.seed,
        variant=args.variant,
        mode=args.mode,
        model=args.model,
        shape=args.shape,
        workdir=workdir,
    )
    result = await runner.run()
    target = persist(result, runner.bridge, runner.sandbox, workdir)

    print(
        f"seed {result.seed}  {result.variant}/{result.mode}  {result.provider}:{result.model}\n"
        f"  turns      {result.turns}, stopped: {result.stopped}\n"
        f"  tool calls {len(runner.bridge.calls)} "
        f"({len([c for c in runner.bridge.calls if not c.ok])} failed)\n"
        f"  legs       {len(result.legs)}\n"
        f"  union      {result.declared_union}\n"
        f"  tokens     {result.usage.input_tokens:,} in / {result.usage.output_tokens:,} out"
        f"  (cache read {result.usage.cache_read_tokens:,})\n"
        f"  cost       ${result.cost:.4f}\n"
        f"  elapsed    {result.elapsed_s:.1f}s\n"
        f"  written    {target}"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--variant", default="baseline", choices=config.VARIANTS)
    parser.add_argument("--mode", default="deep", choices=("triage", "deep"))
    parser.add_argument(
        "--model", default=config.RUNNER, help="haiku, sonnet, or a full model id"
    )
    parser.add_argument(
        "--shape",
        choices=("fanout", "serial"),
        default="fanout",
        help="fanout: the workflow as written. serial: as Cowork actually executes it.",
    )
    parser.add_argument("--provider", choices=("anthropic", "bedrock"), default=None)
    parser.add_argument("--no-reseed", action="store_true")
    parser.add_argument("--keep", type=Path, help="keep the working directory here")
    args = parser.parse_args()
    # Before the reseed: an id with no price or no slug fails here, not in persist() after
    # the run has been paid for.
    args.model = config.resolve_model(args.model)

    logging.getLogger("bizdata.toolcall").handlers.clear()
    logging.getLogger("bizdata.toolcall").propagate = False
    # One line per HTTP request times twenty-six calls times thirty runs buries the output
    # that matters.
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if not args.no_reseed:
        reseed(args.seed, config.DSN)
    require_service_caller()

    if args.keep:
        args.keep.mkdir(parents=True, exist_ok=True)
        return asyncio.run(go(args, args.keep))
    with tempfile.TemporaryDirectory() as tmp:
        return asyncio.run(go(args, Path(tmp)))


if __name__ == "__main__":
    raise SystemExit(main())
