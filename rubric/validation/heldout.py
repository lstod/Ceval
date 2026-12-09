"""The held-out judge set: pairs the judge's prompts were never revised against.

The in-sample figure in `agreement-sonnet-5-5.json` was measured on the fifteen pairs the
prompts were tuned on, so it says how well the judge fits its own tuning set and nothing more.
This module builds and scores a second set -- deep runs on seeds the prompts never saw, and
mutations unlike the eight in `mutations.py` -- labelled by two isolated labellers before the
judge reads any of it.

Every step that could bend the figure towards the judge is fenced by something a command can
check, not by procedure:

- the judge is frozen first (`judge_sha()`), and `build`, `score` and `agree` refuse once it
  has moved;
- the set is committed with its sha256 before any labeller or judge reads it, and every reader
  refuses a set that differs from HEAD;
- selection reads run files only, never a score, a verdict or a label.

`scripts/heldout.py` is the command line. Every path below is relative to `ROOT`, which the
tests point at a temporary repository.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import subprocess
import sys
import types
from datetime import datetime, timezone
from pathlib import Path
from statistics import NormalDist
from typing import Any

from eval import config

ROOT = config.CEVAL_ROOT

VALIDATION = "rubric/validation"
FREEZE = f"{VALIDATION}/heldout-freeze.json"
IN_SAMPLE = f"{VALIDATION}/agreement-sonnet-5-5.json"
DRYRUN = f"{VALIDATION}/heldout-dryrun.json"
SET = f"{VALIDATION}/heldout.jsonl"
SHA = f"{VALIDATION}/heldout.sha256"
BUILD = f"{VALIDATION}/heldout-build.json"
COPIES = f"{VALIDATION}/heldout-runs"
BLIND = f"{VALIDATION}/heldout-blind"
LABELS = f"{VALIDATION}/heldout-labels"
JUDGE_LOG = f"{VALIDATION}/heldout-judge.jsonl"
AGREEMENT = f"{VALIDATION}/heldout-agreement.json"
SCORES = "scorecard/scores.jsonl"
README = "README.md"
RUBRIC_MD = "rubric/rubric.md"
EVIDENCE = "docs/evidence/step-6-judge-heldout.md"

# The model the figure is for. Anything else in config.JUDGE means the freeze would describe a
# judge nobody asked to measure.
FROZEN_MODEL = "claude-sonnet-5-5"

# Outside the 9001-9015 the prompts were tuned on, and outside BizData's own fixture seeds.
HELDOUT_SEEDS = (9016, 9017, 9018)
SOURCE_SLUG = "sonnet-5-5"
MARKER = "HELDOUT"
MARKER_TEXT = (
    "held-out source run (judge-heldout); never score with scripts/score.py; "
    "see rubric/validation/heldout.jsonl\n"
)

TS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class Refused(Exception):
    """A step that must not run in the current state. The CLI prints it and exits 2."""


class CheckFailed(Exception):
    """The first violated rule of a check. Raised, never returned, so `python -c` exits non-zero."""


def path(rel: str) -> Path:
    return ROOT / rel


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime(TS_FORMAT)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=check)


def _git_bytes(*args: str) -> bytes | None:
    done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True)
    return done.stdout if done.returncode == 0 else None


def head() -> str:
    return _git("rev-parse", "HEAD").stdout.strip()


# --- the judge's identity ---------------------------------------------------------------------


def judge_files() -> dict[str, Path]:
    """Every first-party file that decides what the judge is sent and how its reply is read.

    Derived at call time from `rubric.judge`'s globals rather than listed, so judge-call code
    that lands in a new module is covered the day `rubric/judge.py` imports it. `eval/config.py`
    is left out on purpose: its prices and paths change no verdict, and `config.JUDGE` is hashed
    on its own. Anything under a `site-packages` directory is third-party even though the main
    checkout keeps its `.venv` inside the repository, and hashing it would give each checkout a
    different sha.
    """
    from rubric import judge as judge_mod

    root = config.CEVAL_ROOT.resolve()
    found = {Path(judge_mod.__file__).resolve()}
    for value in list(vars(judge_mod).values()):
        if isinstance(value, types.ModuleType):
            module = value
        elif inspect.isclass(value) or inspect.isfunction(value):
            module = sys.modules.get(getattr(value, "__module__", "") or "")
        else:
            continue
        file = getattr(module, "__file__", None)
        if file:
            found.add(Path(file).resolve())

    out: dict[str, Path] = {}
    for file in found:
        if "site-packages" in file.parts or not file.is_relative_to(root):
            continue
        rel = file.relative_to(root).as_posix()
        if rel == "eval/config.py":
            continue
        out[rel] = file
    return dict(sorted(out.items()))


def judge_doc() -> dict[str, Any]:
    from rubric import deterministic

    return {
        "schema": 2,
        "judge_model": config.JUDGE,
        "files": {rel: sha256_bytes(file.read_bytes()) for rel, file in judge_files().items()},
        "source": {"rubric.deterministic.Run": inspect.getsource(deterministic.Run)},
    }


def judge_sha() -> str:
    doc = judge_doc()
    text = json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256_bytes(text.encode("utf-8"))


def freeze(ruling: str | None = None) -> dict[str, Any]:
    """Write heldout-freeze.json once, before any held-out run exists."""
    target = path(FREEZE)
    if target.exists():
        frozen_sha = json.loads(target.read_text())["judge_sha"]
        raise Refused(f"{FREEZE} exists (frozen {frozen_sha[:12]})")
    if config.JUDGE != FROZEN_MODEL:
        raise Refused(f"config.JUDGE is {config.JUDGE!r}; the held-out set is for {FROZEN_MODEL!r}")

    in_sample = path(IN_SAMPLE)
    if not in_sample.exists():
        raise Refused(f"{IN_SAMPLE} is missing; the merged judge call path has no in-sample result")
    no_verdict = json.loads(in_sample.read_text())["summary"].get("no_verdict")
    if not isinstance(no_verdict, int):
        raise Refused(f"{IN_SAMPLE} has no integer summary.no_verdict")
    ruling = (ruling or "").strip() or None
    # A call path that still drops verdicts in-sample is not frozen without a gate ruling that
    # accepts it, so a missing verdict cannot become part of the frozen judge by default.
    if no_verdict > 0 and ruling is None:
        raise Refused(
            f"{IN_SAMPLE} has summary.no_verdict {no_verdict}; pass --ruling with the run-log "
            f"reference of a gate ruling that accepts the call path"
        )

    doc = judge_doc()
    sha = judge_sha()
    record = {
        "judge_sha": sha,
        "judge_model": doc["judge_model"],
        "files": sorted(doc["files"]),
        "source": sorted(doc["source"]),
        "frozen_at": utc_now(),
        "base_commit": head(),
        "in_sample_no_verdict": no_verdict,
        "no_verdict_ruling": ruling,
    }
    target.write_text(json.dumps(record, indent=2) + "\n")
    return {"judge_sha": sha, "judge_model": record["judge_model"], "files": record["files"]}


def frozen() -> dict[str, Any]:
    target = path(FREEZE)
    if not target.exists():
        raise Refused(f"{FREEZE} does not exist; run freeze first")
    return json.loads(target.read_text())


def freeze_gate() -> dict[str, Any]:
    record = frozen()
    current = judge_sha()
    if current != record["judge_sha"]:
        raise Refused(
            f"judge sha {current} differs from frozen {record['judge_sha']}; the held-out set "
            f"measures the frozen judge only"
        )
    if record.get("in_sample_no_verdict", 0) > 0 and not record.get("no_verdict_ruling"):
        raise Refused(f"{FREEZE} records in-sample missing verdicts and no ruling")
    return record


# --- statistics -------------------------------------------------------------------------------

# The two-sided 95% normal quantile, 1.959964 to six places. The exact value rather than the
# rounded one, because the rounding alone moves an interval end by about 2e-9 and scipy's
# Wilson interval, the cross-check, uses the exact quantile.
Z95 = NormalDist().inv_cdf(0.975)


def kappa(a: list[bool], b: list[bool]) -> float | None:
    """Cohen's kappa for two binary raters, with raas's convention for the degenerate case.

    When both raters are constant and equal, expected agreement is 1 and the formula divides by
    zero; kappa is then 1.0 if they agree everywhere, else 0.0.
    """
    if not a:
        return None
    n = len(a)
    po = sum(x == y for x, y in zip(a, b)) / n
    pa, pb = sum(a) / n, sum(b) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    if pe >= 1.0:
        return 1.0 if po == 1.0 else 0.0
    return round((po - pe) / (1 - pe), 6)


def wilson(k: int, n: int, z: float = Z95) -> list[float] | None:
    """The Wilson score interval for k successes in n, unrounded. None when there is no n.

    Wilson rather than the normal approximation because the rates here sit near 1 on n of 30
    or so, where the normal interval runs past 1 and is too narrow on the side that matters.
    """
    if n == 0:
        return None
    p = k / n
    centre = p + z * z / (2 * n)
    spread = z * (p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5
    denom = 1 + z * z / n
    return [max(0.0, (centre - spread) / denom), min(1.0, (centre + spread) / denom)]


def consensus(a: bool, b: bool) -> bool | None:
    """The two labellers' shared label, or None for a tie. Two raters have no majority."""
    return a if a == b else None


# --- the source runs --------------------------------------------------------------------------


def source_rel(variant: str, seed: int) -> str:
    return f"runs/{variant}/deep/fanout/{SOURCE_SLUG}/{seed}"


def mark(seeds: list[int]) -> dict[str, Any]:
    """Fence the new deep runs off from scripts/score.py, both variants per seed.

    Every directory is checked before any marker is written, so a refusal leaves none behind.
    """
    targets = [source_rel(v, s) for s in seeds for v in config.VARIANTS]
    for rel in targets:
        if not (path(rel) / "run.json").exists():
            raise Refused(f"{rel} has no run.json; sweep it before marking it")
        if (path(rel) / MARKER).exists():
            raise Refused(f"{rel} is already marked {MARKER}")
    for rel in targets:
        (path(rel) / MARKER).write_text(MARKER_TEXT)
    return {"marked": targets}


def marked_sources() -> list[str]:
    return sorted(
        p.parent.relative_to(ROOT).as_posix()
        for p in ROOT.glob(f"runs/*/deep/fanout/{SOURCE_SLUG}/*/{MARKER}")
    )


def report() -> tuple[str, str | None]:
    """(summary for stdout, warning for stderr or None). Never refuses: a moved judge only warns."""
    if not path(FREEZE).exists():
        return f"not frozen: {FREEZE} does not exist", None
    record = frozen()
    current = judge_sha()
    warning = None
    if current != record["judge_sha"]:
        warning = (
            f"WARNING: judge sha {current} differs from frozen {record['judge_sha']}; the "
            f"held-out figure applies to {record['judge_sha']} only"
        )
    lines = [f"judge sha {record['judge_sha']} ({record['judge_model']}), frozen {record['frozen_at']}"]
    agreement = path(AGREEMENT)
    if agreement.exists():
        lines.append(summary_lines(json.loads(agreement.read_text())))
    else:
        lines.append(f"no agreement yet: {AGREEMENT} does not exist")
    return "\n".join(lines), warning


def summary_lines(result: dict[str, Any]) -> str:
    return json.dumps(
        {
            "pairs": result["set"]["pairs"],
            "judge_vs_consensus": result["judge_vs"]["consensus"],
            "labellers_a_vs_b": result["labellers"]["a_vs_b"],
            "class_floor_met": result["consensus"]["class_floor_met"],
            "caveats": result["caveats"],
        },
        indent=2,
    )
