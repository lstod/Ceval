#!/usr/bin/env python3
"""Measure the judge on a held-out labelled set, one step per subcommand.

    scripts/heldout.py freeze [--ruling REF]     freeze the judge before any held-out run exists
    scripts/heldout.py freeze --second           freeze the parse-fixed judge before its one re-score
    scripts/heldout.py mark --seeds 9016 9017    fence the new deep runs off from score.py
    scripts/heldout.py dryrun                    the pool, the floors, and whether seed 9018 is needed
    scripts/heldout.py build                     select the set and write it with its sha, once
    scripts/heldout.py kit --chunk N --dest DIR  one chunk's kit for one labeller session
    scripts/heldout.py audit --transcript P --allowed-dir D --labeller a --chunk N --subagent-model NAME
                                                 audit one labeller attempt and keep it
    scripts/heldout.py score [--freeze {1,2}] [--provider anthropic]
                                                 paid: the frozen judge on the set, resumable;
                                                 exit 3 when a crashed call waits for its re-sample
    scripts/heldout.py agree [--freeze {1,2}]    labeller and judge agreement, costs and caveats
    scripts/heldout.py report                    print both results; warn if the judge has moved
    scripts/heldout.py verify                    every integrity and ordering check

Each step prints JSON on success and exits 2 with a one-line reason when it refuses; verify
exits 1 naming the first violation. The
logic, and the reasons for each refusal, are in rubric/validation/heldout.py.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rubric.validation import heldout  # noqa: E402


def _freeze(args: argparse.Namespace) -> int:
    if args.second:
        if args.ruling is not None:
            raise heldout.Refused("--ruling is for the first freeze; the second freeze records its own ruling")
        print(json.dumps(heldout.freeze_second()))
        return 0
    print(json.dumps(heldout.freeze(args.ruling)))
    return 0


def _mark(args: argparse.Namespace) -> int:
    print(json.dumps(heldout.mark(args.seeds)))
    return 0


def _dryrun(_args: argparse.Namespace) -> int:
    print(json.dumps(heldout.dryrun()))
    return 0


def _build(_args: argparse.Namespace) -> int:
    print(json.dumps(heldout.build()))
    return 0


def _kit(args: argparse.Namespace) -> int:
    print(json.dumps(heldout.kit(args.chunk, args.dest)))
    return 0


def _audit(args: argparse.Namespace) -> int:
    print(json.dumps(heldout.audit(args.transcript, args.allowed_dir, args.labeller, args.chunk, args.subagent_model)))
    return 0


def _which(args: argparse.Namespace) -> heldout.Freeze:
    return heldout.SECOND if args.freeze == 2 else heldout.FIRST


def _score(args: argparse.Namespace) -> int:
    which = _which(args)
    try:
        result = heldout.score(args.provider, which)
    except (heldout.Refused, heldout.CheckFailed):
        raise
    except Exception as exc:
        # A provider error: say how many judge() calls this run made before the traceback, so the
        # spend can be reconciled with the rows written.
        if which is heldout.SECOND and hasattr(exc, "provider_calls"):
            print(json.dumps({"provider_calls": exc.provider_calls, "provider_errors": 1}), flush=True)
        raise
    print(json.dumps(result))
    if result["pending"]:
        print(f"pending: {len(result['pending'])} call(s) crashed once and wait for their one re-sample; "
              f"run score again", file=sys.stderr)
        return 3
    return 0


def _agree(args: argparse.Namespace) -> int:
    print(json.dumps(heldout.agree(_which(args))))
    return 0


def _verify(_args: argparse.Namespace) -> int:
    try:
        print(json.dumps(heldout.verify()))
    except heldout.CheckFailed as exc:
        print(f"verify failed: {exc}", file=sys.stderr)
        return 1
    return 0


def _report(_args: argparse.Namespace) -> int:
    text, warning = heldout.report()
    print(text)
    if warning:
        print(warning, file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("freeze", help="write heldout-freeze.json")
    p.add_argument("--ruling", default=None, help="run-log reference of a gate ruling on missing verdicts")
    p.add_argument("--second", action="store_true",
                   help="write heldout-freeze-2.json for the parse-fixed judge, before its one re-score")
    p.set_defaults(handler=_freeze)

    p = sub.add_parser("mark", help="write the HELDOUT marker into each new source run")
    p.add_argument("--seeds", type=int, nargs="+", required=True)
    p.set_defaults(handler=_mark)

    p = sub.add_parser("dryrun", help="compute the pool and the floors from the marked runs")
    p.set_defaults(handler=_dryrun)

    p = sub.add_parser("build", help="select the set and write it, its sha and the mutated copies")
    p.set_defaults(handler=_build)

    p = sub.add_parser("kit", help="copy one chunk's labelling kit to an empty directory outside the repo")
    p.add_argument("--chunk", type=int, required=True)
    p.add_argument("--dest", required=True)
    p.set_defaults(handler=_kit)

    p = sub.add_parser("audit", help="audit one labeller attempt and keep its labels")
    p.add_argument("--transcript", required=True, help="the labeller subagent's ended transcript (.jsonl)")
    p.add_argument("--allowed-dir", required=True, help="the directory the kit was copied to")
    p.add_argument("--labeller", required=True, help="a or b")
    p.add_argument("--chunk", type=int, required=True)
    # Not required=True: a missing model must exit 2 through the same refusal as an empty one.
    p.add_argument("--subagent-model", default=None, help="the orchestrator's own model name")
    p.set_defaults(handler=_audit)

    p = sub.add_parser("score", help="paid: judge each (run, batch) the set needs, once")
    p.add_argument("--freeze", type=int, choices=[1, 2], default=1, help="which freeze's judge scores (default 1)")
    p.add_argument("--provider", choices=["anthropic", "bedrock"], default=None)
    p.set_defaults(handler=_score)

    p = sub.add_parser("agree", help="write heldout-agreement.json, or with --freeze 2 heldout-agreement-2.json")
    p.add_argument("--freeze", type=int, choices=[1, 2], default=1, help="which freeze's scoring (default 1)")
    p.set_defaults(handler=_agree)

    p = sub.add_parser("verify", help="the integrity and ordering checks; exit 0, or 1 naming the first violation")
    p.set_defaults(handler=_verify)

    p = sub.add_parser("report", help="print the summary")
    p.set_defaults(handler=_report)

    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except heldout.Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    except heldout.CheckFailed as exc:
        print(f"check failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
