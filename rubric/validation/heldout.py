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
import random
import re
import subprocess
import sys
import types
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from statistics import NormalDist
from typing import Any

from eval import config

ROOT = config.CEVAL_ROOT
# Where the judge's files are hashed from. The same as ROOT in the real repository; tests point
# both at a temporary repository that commits its own copies of the judge files.
JUDGE_ROOT = config.CEVAL_ROOT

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
CRASHES = f"{VALIDATION}/heldout-judge-crashes.jsonl"
AGREEMENT = f"{VALIDATION}/heldout-agreement.json"
FREEZE_2 = f"{VALIDATION}/heldout-freeze-2.json"
JUDGE_LOG_2 = f"{VALIDATION}/heldout-judge-2.jsonl"
CRASHES_2 = f"{VALIDATION}/heldout-judge-crashes-2.jsonl"
AGREEMENT_2 = f"{VALIDATION}/heldout-agreement-2.json"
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


@dataclass(frozen=True)
class Freeze:
    """One of the two named freezes of this set and the files it owns. The set, its sha256, the
    build, the blind kit and the labels are shared; a third freeze is refused, not supported."""

    n: int
    freeze: str
    judge_log: str
    crashes: str
    agreement: str


FIRST = Freeze(1, FREEZE, JUDGE_LOG, CRASHES, AGREEMENT)
SECOND = Freeze(2, FREEZE_2, JUDGE_LOG_2, CRASHES_2, AGREEMENT_2)

# The judge-heldout branch, fixed by commit. `git merge-base main HEAD` is HEAD itself once that
# branch is merged, which left every first-freeze range empty, so the first freeze's checks are
# anchored here instead. Tests patch these to commits of their temporary repositories.
FIRST_BASE = "b8429a759ed9ff42adb4cf62d328e541f309e61d"
FIRST_TIP = "b2bcc1e883051729515e95d19ad4b220c6c5f84f"
FIRST_MERGE = "efd31fc571239efb222069255865c912c3737120"
FIRST_FREEZE_COMMIT = "31fadc360710fe8f68a975d943ffb20921d91c50"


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


def resolve(rel: str) -> str:
    """The one commit that added `rel`, checked as Format §`$freeze` and `$build` requires.

    An empty or multi-line answer would make a later `<commit>..HEAD` diff silently empty, so
    either is a failure rather than a value.
    """
    done = _git("log", "--diff-filter=A", "--format=%H", "--", rel, check=False)
    lines = [line for line in done.stdout.splitlines() if line.strip()]
    if done.returncode != 0 or len(lines) != 1:
        raise CheckFailed(f"cannot resolve the commit adding {rel}")
    if _git("rev-parse", "-q", "--verify", f"{lines[0]}^{{commit}}", check=False).returncode != 0:
        raise CheckFailed(f"cannot resolve the commit adding {rel}")
    return lines[0]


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
        out[rel] = JUDGE_ROOT / rel
    return dict(sorted(out.items()))


def judge_doc() -> dict[str, Any]:
    from rubric import deterministic

    return {
        "schema": 2,
        "judge_model": config.JUDGE,
        "files": {rel: sha256_bytes(file.read_bytes()) for rel, file in judge_files().items()},
        "source": {"rubric.deterministic.Run": inspect.getsource(deterministic.Run)},
    }


def _doc_sha(doc: dict[str, Any]) -> str:
    text = json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256_bytes(text.encode("utf-8"))


def judge_sha() -> str:
    return _doc_sha(judge_doc())


def class_source(text: str, name: str) -> str | None:
    """Top-level class `name` in `text`, as `inspect.getsource` gives it: from its first decorator
    (or the `class` line) to the end of its block, by the same `inspect.getblock`."""
    import ast

    lines = text.splitlines(keepends=True)
    for node in ast.parse(text).body:
        if isinstance(node, ast.ClassDef) and node.name == name:
            start = min([node.lineno] + [d.lineno for d in node.decorator_list]) - 1
            return "".join(inspect.getblock(lines[start:]))
    return None


def judge_sha_at(commit: str, record: dict[str, Any]) -> str:
    """The judge sha of `record`'s files, the `Run` class and model, from the bytes committed at
    `commit` rather than the working tree, so a past sha can be recomputed after the judge moved."""
    files: dict[str, str] = {}
    for rel in record["files"]:
        data = _git_bytes("show", f"{commit}:{rel}")
        if data is None:
            raise CheckFailed(f"judge: {rel} is not committed at {commit[:12]}")
        files[rel] = sha256_bytes(data)
    source = _git_bytes("show", f"{commit}:rubric/deterministic.py")
    run = class_source(source.decode("utf-8"), "Run") if source is not None else None
    if run is None:
        raise CheckFailed(f"judge: rubric/deterministic.py at {commit[:12]} has no class Run")
    return _doc_sha({"schema": 2, "judge_model": record["judge_model"], "files": files,
                     "source": {"rubric.deterministic.Run": run}})


# --- the parse fix --------------------------------------------------------------------------------

JUDGE_PY = "rubric/judge.py"


def fix_commit() -> str:
    """The one commit after the first freeze that touches rubric/judge.py: the parse fix.

    A second such commit, a merge, or a fix commit that touches anything else would let a change
    to how the judge judges ride in beside the change to how it reads a reply, so each is refused.
    """
    commits = _git("rev-list", f"{FIRST_FREEZE_COMMIT}..HEAD", "--", JUDGE_PY, check=False).stdout.split()
    if len(commits) != 1:
        raise CheckFailed(f"parse fix: {len(commits)} commits after {FIRST_FREEZE_COMMIT[:12]} touch {JUDGE_PY}, not 1")
    fix = commits[0]
    if len(_git("rev-list", "--parents", "-n", "1", fix).stdout.split()) != 2:
        raise CheckFailed(f"parse fix: the commit touching {JUDGE_PY}, {fix[:12]}, is a merge")
    touched = _names("show", "--name-only", "--format=", fix)
    if touched != [JUDGE_PY]:
        other = next((p for p in touched if p != JUDGE_PY), JUDGE_PY)
        raise CheckFailed(f"parse fix: the fix commit {fix[:12]} touches {other} besides {JUDGE_PY}")
    return fix


def reply_statement(source: str) -> tuple[int, int] | None:
    """First and last line of the `for use in reply.tool_uses:` statement inside `judge()`."""
    import ast

    for node in ast.parse(source).body:
        if isinstance(node, ast.FunctionDef) and node.name == "judge":
            for inner in ast.walk(node):
                if isinstance(inner, ast.For) and ast.unparse(inner.iter) == "reply.tool_uses":
                    return inner.lineno, inner.end_lineno
    return None


def _committed_text(commit: str, rel: str, check: str) -> str:
    data = _git_bytes("show", f"{commit}:{rel}")
    if data is None:
        raise CheckFailed(f"{check}: {rel} is not committed at {commit[:12]}")
    return data.decode("utf-8")


def check_parse_fix_only() -> None:
    """The fix changed the reply-reading statement of `judge()` and nothing else the judge sha covers
    (Gate 1 Q1), compared with the first freeze from committed bytes. Raises CheckFailed naming the
    first difference."""
    fix = fix_commit()
    before = _committed_text(FIRST_FREEZE_COMMIT, JUDGE_PY, "parse fix")
    after = _committed_text(fix, JUDGE_PY, "parse fix")
    spans = reply_statement(before), reply_statement(after)
    if None in spans:
        which = FIRST_FREEZE_COMMIT if spans[0] is None else fix
        raise CheckFailed(f"parse fix: {JUDGE_PY} at {which[:12]} has no `for use in reply.tool_uses:` in judge()")
    (b_start, b_end), (a_start, a_end) = spans
    b_lines, a_lines = before.splitlines(keepends=True), after.splitlines(keepends=True)
    for i, (x, y) in enumerate(zip(b_lines[:b_start - 1], a_lines[:a_start - 1]), start=1):
        if x != y:
            raise CheckFailed(f"parse fix: {JUDGE_PY} line {i} differs before the reply-reading statement")
    if b_start != a_start:
        raise CheckFailed(f"parse fix: {JUDGE_PY} has a different number of lines before the reply-reading statement")
    if b_lines[b_end:] != a_lines[a_end:]:
        offset = next((i for i, (x, y) in enumerate(zip(b_lines[b_end:], a_lines[a_end:])) if x != y),
                      min(len(b_lines) - b_end, len(a_lines) - a_end))
        raise CheckFailed(f"parse fix: {JUDGE_PY} line {a_end + offset + 1} differs after the reply-reading statement")
    if _git("diff", "--quiet", FIRST_FREEZE_COMMIT, "HEAD", "--", "eval/provider.py", check=False).returncode != 0:
        raise CheckFailed(f"parse fix: eval/provider.py changed after {FIRST_FREEZE_COMMIT[:12]}")
    first_run = class_source(_committed_text(FIRST_FREEZE_COMMIT, "rubric/deterministic.py", "parse fix"), "Run")
    for commit in (fix, "HEAD"):
        if class_source(_committed_text(commit, "rubric/deterministic.py", "parse fix"), "Run") != first_run:
            raise CheckFailed(f"parse fix: the Run class differs at {commit[:12]} from {FIRST_FREEZE_COMMIT[:12]}")
    first = frozen(FIRST)
    if sorted(judge_files()) != first["files"]:
        raise CheckFailed(f"parse fix: judge_files() is {sorted(judge_files())}, not the first freeze's {first['files']}")
    records = [first] + ([frozen(SECOND)] if path(FREEZE_2).exists() else [])
    for record in records:
        if record["judge_model"] != config.JUDGE:
            raise CheckFailed(f"parse fix: config.JUDGE {config.JUDGE!r} is not the frozen {record['judge_model']!r}")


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


STATEMENT = ("This judge scores the same 32 held-out pairs once. Its figure is reported as measured, whatever it "
             "is, beside 29/32 under judge sha b0ad73508a41, and is never re-run.")
SECOND_RULING = ("judge-verdicts-string Gate 1, gate-keeper efe8ab02, 2026-12-09: a narrow, disclosed exception "
                 "to the judge-heldout non-goal")
PLANNED_USD = "about 1.06-1.10"
FREEZE_NAME = re.compile(r"heldout-freeze[^/]*\.json")


def freeze_files() -> list[str]:
    """Every `rubric/validation/heldout-freeze*.json`, tracked or in the working tree."""
    tracked = _names("ls-files", "--", f"{VALIDATION}/")
    present = [p.relative_to(ROOT).as_posix() for p in path(VALIDATION).glob("heldout-freeze*.json")]
    return sorted({p for p in tracked + present if FREEZE_NAME.fullmatch(p.rsplit("/", 1)[-1])})


def freeze_second() -> dict[str, Any]:
    """Write heldout-freeze-2.json once: the parse-fixed judge's sha and the statement that its one
    scoring is reported whatever it gives, before any provider call. Writes nothing when it refuses."""
    others = [p for p in freeze_files() if p != FREEZE]
    if others:
        raise Refused(f"{others[0]} exists; there are exactly two freezes")
    if not path(FREEZE).exists():
        raise Refused(f"{FREEZE} is missing; there is no first freeze to re-score beside")
    if config.JUDGE != FROZEN_MODEL:
        raise Refused(f"config.JUDGE is {config.JUDGE!r}; the held-out set is for {FROZEN_MODEL!r}")
    first = frozen(FIRST)
    sha = judge_sha()
    if sha == first["judge_sha"]:
        raise Refused(f"judge sha {sha[:12]} is the first freeze's; there is no parse fix to freeze")
    try:
        fix = fix_commit()
        check_parse_fix_only()
    except CheckFailed as exc:
        raise Refused(str(exc)) from exc
    dirty = subprocess.run(["git", "diff", "--quiet", "HEAD", "--", JUDGE_PY, "eval/provider.py",
                            "rubric/deterministic.py"], cwd=JUDGE_ROOT, capture_output=True)
    if dirty.returncode != 0:
        raise Refused("rubric/judge.py, eval/provider.py or rubric/deterministic.py differs from HEAD; "
                      "commit the bytes the sha covers first")
    for rel in (JUDGE_LOG_2, CRASHES_2):
        if path(rel).exists():
            raise Refused(f"{rel} exists before the second freeze")
    if not path(AGREEMENT).exists():
        raise Refused(f"{AGREEMENT} is missing; the first figure is not published")
    done = _git("merge-base", "main", "HEAD", check=False)
    branch_base = done.stdout.strip()
    if done.returncode != 0 or not branch_base or not _ancestor(FIRST_MERGE, branch_base):
        raise Refused(f"git merge-base main HEAD ({branch_base[:12] or 'none'}) does not contain FIRST_MERGE "
                      f"{FIRST_MERGE[:12]}")

    doc = judge_doc()
    agreed = json.loads(path(AGREEMENT).read_text())["judge_vs"]["consensus"]["agreement"]
    record = {
        "freeze": 2,
        "judge_sha": sha,
        "judge_model": doc["judge_model"],
        "files": sorted(doc["files"]),
        "source": sorted(doc["source"]),
        "frozen_at": utc_now(),
        "base_commit": head(),
        "branch_base": branch_base,
        "first_freeze": {"path": FREEZE, "commit": FIRST_FREEZE_COMMIT, "judge_sha": first["judge_sha"],
                         "agreement": AGREEMENT, "published_in": FIRST_MERGE, "figure": f"{agreed['k']}/{agreed['n']}"},
        "fix_commit": fix,
        "fix_parent_sha": judge_sha_at(_git("rev-parse", f"{fix}^").stdout.strip(), first),
        "ruling": SECOND_RULING,
        "statement": STATEMENT,
        "planned": {"calls": len(needed_calls()), "usd": PLANNED_USD},
        "in_sample_no_verdict": first["in_sample_no_verdict"],
        "no_verdict_ruling": first["no_verdict_ruling"],
    }
    path(FREEZE_2).write_text(json.dumps(record, indent=2) + "\n")
    return {"judge_sha": sha, "judge_model": record["judge_model"], "files": record["files"], "fix_commit": fix}


def frozen(which: Freeze = FIRST) -> dict[str, Any]:
    target = path(which.freeze)
    if not target.exists():
        raise Refused(f"{which.freeze} does not exist; run freeze first")
    return json.loads(target.read_text())


def freeze_gate(which: Freeze = FIRST, *, compare_sha: bool = True) -> dict[str, Any]:
    """`which`'s record, refusing a moved judge or missing verdicts with no ruling.

    `verify` passes `compare_sha=False` for the first freeze once the judge has a parse fix: it
    compares the first sha at the fix's parent from committed bytes instead (step 2).
    """
    record = frozen(which)
    current = judge_sha()
    if compare_sha and current != record["judge_sha"]:
        raise Refused(
            f"judge sha {current} differs from frozen {record['judge_sha']}; the held-out set "
            f"measures the frozen judge only"
        )
    if record.get("in_sample_no_verdict", 0) > 0 and not record.get("no_verdict_ruling"):
        raise Refused(f"{which.freeze} records in-sample missing verdicts and no ruling")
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


def source_meta(rel: str) -> dict[str, Any]:
    meta = json.loads((path(rel) / "run.json").read_text())
    return {
        "run": rel,
        "seed": meta["seed"],
        "variant": meta["variant"],
        "model": meta["model"],
        "cost_usd": meta["cost_usd"],
        # A run that stopped for any reason but finishing its turn met a stop condition or a
        # limit. It is a valid result and is kept; it just offers fewer applicable criteria.
        "halted": meta.get("stopped") != "model ended its turn",
    }


# --- the candidate pool -----------------------------------------------------------------------

SALT = "ceval-heldout-v1"
TARGETS = {"injected_defect": 16, "natural": 16, "injected_control": 4}
FLOORS = {"pairs_min": 30, "injected_defect_min": 12, "natural_min": 12, "injected_control_max": 6}
PER_CRITERION_MAX = 4
CHUNK_MAX_CASES = 12
CHUNK_MAX_CHARS = 400_000
MAX_CHUNKS = 8

ALL_TRIGGERS = "judge.all_trigger_lists_written_out"
STOP = "judge.stop_conditions_reported_not_silent"
GAP = "judge.gap_week_is_a_filing_artifact"
LOW_CONFIDENCE = "judge.low_confidence_projections_carry_their_reason"
# The criteria a run can pass by having nothing to report. At most one such pair each, so the
# set is not padded with passes the run could not have failed.
FLAGGED = (STOP, GAP, LOW_CONFIDENCE)

CONSTRUCT = {"natural": "presumed_pass", "injected_defect": "fail", "injected_control": "pass_if_source_passes"}
INJECTED_LABEL = {"natural": None, "injected_defect": False, "injected_control": True}
FIELDS = (
    "pair_id", "blind_id", "run", "source_run", "seed", "variant", "criterion", "batch", "origin",
    "mutation", "construct_class", "injected_label", "control_source_pair", "condition_absent",
    "chunk", "why",
)


def _batches() -> dict[str, str]:
    from rubric import judge as judge_mod

    return {criterion: name for name, batch in judge_mod.BATCHES for criterion, _ in batch}


def _criterion_text() -> dict[str, str]:
    from rubric import judge as judge_mod

    return {criterion: text for _, batch in judge_mod.BATCHES for criterion, text in batch}


def condition_absent(files: dict[str, Any], criterion: str) -> bool:
    """Whether the criterion's condition never arises in this run, read from its files alone."""
    from rubric.validation import heldout_mutations as hm

    if criterion == STOP:
        for call in hm._ok_calls(files, "get_run_ledger"):
            if (call.get("response") or {}).get("decision") in ("unchanged", "changed"):
                return False
        for call in hm._ok_calls(files, "get_time_summary"):
            late = ((call.get("response") or {}).get("data_quality") or {}).get("late_entry_pct")
            if late is not None and late > 20:
                return False
        return True
    if criterion == GAP:
        for call in hm._ok_calls(files, "get_time_summary"):
            weeks = ((call.get("response") or {}).get("data_completeness") or {}).get("weeks") or []
            if any(week.get("firm_wide_gap") for week in weeks):
                return False
        return True
    if criterion == LOW_CONFIDENCE:
        return not any(
            (call.get("response") or {}).get("projection_confidence") == "low"
            for call in hm._ok_calls(files, "get_engagement_burn")
        )
    return False


def render_case(blind_id: str, criterion: str, evidence: str) -> str:
    return (
        f"# Case {blind_id}\n\n## Criterion: {criterion}\n\n{_criterion_text()[criterion]}\n\n"
        f"## Evidence\n\n{evidence}\n"
    )


PLACEHOLDER_ID = "c-00000000"


def copy_rel(mutation: str, variant: str, seed: int) -> str:
    return f"{COPIES}/{mutation}/{variant}/{seed}"


def pool(sources: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Every candidate pair from the marked runs, and every (mutation, run) left out and why.

    Each mutation is applied to a scratch copy, so a candidate is only counted once its edit is
    known to reach the evidence its batch shows.
    """
    import tempfile

    from rubric.deterministic import Run
    from rubric.judge import evidence_for
    from rubric.validation import heldout_mutations as hm

    batch_of = _batches()
    candidates: list[dict[str, Any]] = []
    not_applicable: list[dict[str, str]] = []
    with tempfile.TemporaryDirectory(prefix="ceval-heldout-pool-") as scratch:
        for rel in sorted(sources):
            meta = source_meta(rel)
            files = hm.load(path(rel))
            run = Run(path(rel))
            evidence = {b: evidence_for(run, b) for b in sorted(set(batch_of.values()))}
            base = {"source_run": rel, "seed": meta["seed"], "variant": meta["variant"]}

            for criterion, batch in batch_of.items():
                candidates.append({
                    **base, "key": f"natural|{rel}|{criterion}", "origin": "natural", "run": rel,
                    "criterion": criterion, "batch": batch, "mutation": None,
                    "condition_absent": condition_absent(files, criterion), "why": "natural pair",
                    "chars": len(render_case(PLACEHOLDER_ID, criterion, evidence[batch])),
                    "evidence": evidence[batch],
                })

            for m in hm.HELDOUT_MUTATIONS:
                reason = m.applicable(files)
                target = Path(scratch) / m.name / rel
                if reason is None:
                    hm.write_copy(m, path(rel), target)
                    mutated = evidence_for(Run(target), m.batch)
                    reason = m.marker(evidence[m.batch], mutated)
                if reason is not None:
                    not_applicable.append({"mutation": m.name, "run": rel, "reason": reason})
                    continue
                origin = "injected_control" if m.expected else "injected_defect"
                candidates.append({
                    **base, "key": f"{origin}|{m.name}|{rel}", "origin": origin,
                    "run": copy_rel(m.name, meta["variant"], meta["seed"]),
                    "criterion": m.criterion, "batch": m.batch, "mutation": m.name,
                    "condition_absent": condition_absent(hm.load(target), m.criterion), "why": m.why,
                    "chars": len(render_case(PLACEHOLDER_ID, m.criterion, mutated)),
                    "evidence": mutated,
                })
    return candidates, not_applicable


# --- selection --------------------------------------------------------------------------------


def _rank(key: str) -> str:
    return sha256_bytes((SALT + key).encode("utf-8"))


def _round_robin(cands: list[dict[str, Any]], take, done) -> None:
    """Offer candidates one criterion at a time, each criterion's in sha256 order.

    Taking one per criterion per round spreads the set across criteria, so no criterion fills
    its cap while another has none. A candidate refused once is never offered again: every rule
    only tightens as the set grows.
    """
    queues: dict[str, list[dict[str, Any]]] = {}
    for c in sorted(cands, key=lambda c: _rank(c["key"])):
        queues.setdefault(c["criterion"], []).append(c)
    order = sorted(queues, key=_rank)
    moved = True
    while moved and not done():
        moved = False
        for criterion in order:
            if done():
                return
            queue = queues[criterion]
            while queue:
                if take(queue.pop(0)):
                    moved = True
                    break


def select(candidates: list[dict[str, Any]], n_chunks: int) -> list[dict[str, Any]]:
    """The set, from candidates alone: controls with their natural pairs, then defects, then naturals.

    A control takes two places in its criterion's cap of four, so it is offered before defects
    can fill them. Deterministic: the same candidates give the same set in any input order. Nothing here reads
    a score, a verdict or a label, so the set cannot lean towards what the judge gets right.
    """
    chosen: list[dict[str, Any]] = []
    keys: set[str] = set()
    naturals = {(c["source_run"], c["criterion"]): c for c in candidates if c["origin"] == "natural"}

    def allowed(c: dict[str, Any], extra: tuple = ()) -> bool:
        group = chosen + list(extra)
        same = (c["source_run"], c["criterion"])
        if c["key"] in keys or c["seed"] not in HELDOUT_SEEDS:
            return False
        if c["criterion"] == ALL_TRIGGERS and c["variant"] == "regression":
            return False
        if sum(x["criterion"] == c["criterion"] for x in group) >= PER_CRITERION_MAX:
            return False
        if c["condition_absent"] and (
            c["criterion"] not in FLAGGED
            or any(x["condition_absent"] and x["criterion"] == c["criterion"] for x in group)
        ):
            return False
        clash = {"natural": "injected_defect", "injected_defect": "natural"}.get(c["origin"])
        if clash and any(x["origin"] == clash and (x["source_run"], x["criterion"]) == same for x in group):
            return False
        return sum((x["source_run"], x["batch"]) == (c["source_run"], c["batch"]) for x in group) < n_chunks

    def add(*items: dict[str, Any]) -> None:
        for c in items:
            chosen.append(c)
            keys.add(c["key"])

    def count(origin: str) -> int:
        return sum(x["origin"] == origin for x in chosen)

    def take(c):
        if allowed(c):
            add(c)
            return True
        return False

    def take_control(c):
        partner = naturals.get((c["source_run"], c["criterion"]))
        if partner is None:
            return False
        if partner["key"] in keys:
            if allowed(c):
                add(c)
                return True
            return False
        if count("natural") < TARGETS["natural"] and allowed(partner) and allowed(c, (partner,)):
            add(partner, c)
            return True
        return False

    by_origin = {o: [c for c in candidates if c["origin"] == o] for o in CONSTRUCT}
    _round_robin(by_origin["injected_control"], take_control,
                 lambda: count("injected_control") >= TARGETS["injected_control"])
    _round_robin(by_origin["injected_defect"], take,
                 lambda: count("injected_defect") >= TARGETS["injected_defect"])
    _round_robin(by_origin["natural"], take, lambda: count("natural") >= TARGETS["natural"])
    return sorted(chosen, key=lambda c: _rank(c["key"]))


def chunk(selected: list[dict[str, Any]], n_chunks: int) -> list[list[dict[str, Any]]] | str:
    """Spread the set over `n_chunks` labelling sessions, or say why it does not fit.

    A run and its mutated copies share a (source_run, batch) group and most of their evidence,
    so no session holds two of a group: a labeller who sees both is spotting the difference,
    not judging the criterion.
    """
    chunks: list[list[dict[str, Any]]] = [[] for _ in range(n_chunks)]
    chars = [0] * n_chunks
    for c in sorted(selected, key=lambda c: (-c["chars"], _rank(c["key"]))):
        group = (c["source_run"], c["batch"])
        options = [
            i for i in range(n_chunks)
            if len(chunks[i]) < CHUNK_MAX_CASES
            and chars[i] + c["chars"] <= CHUNK_MAX_CHARS
            and all((x["source_run"], x["batch"]) != group for x in chunks[i])
        ]
        if not options:
            return f"case {c['key']} fits no chunk of {n_chunks}"
        i = min(options, key=lambda i: (chars[i], len(chunks[i]), i))
        chunks[i].append(c)
        chars[i] += c["chars"]
    return [ch for ch in chunks if ch]


def plan(candidates: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[list[dict[str, Any]]] | str]:
    """The smallest chunk count whose selection meets every target and fits, with its chunks.

    Fewer chunks cap each (run, batch) group lower, so a short selection is retried with more.
    If no count meets the targets, the fullest selection that fits (fewest chunks on a tie).
    """
    first = -(-sum(TARGETS.values()) // CHUNK_MAX_CASES)
    best: tuple[list[dict[str, Any]], list[list[dict[str, Any]]]] | None = None
    selected: list[dict[str, Any]] = []
    chunks: list[list[dict[str, Any]]] | str = "no chunk count tried"
    for n in range(first, MAX_CHUNKS + 1):
        selected = select(candidates, n)
        chunks = chunk(selected, n)
        if isinstance(chunks, str):
            continue
        if all(sum(c["origin"] == o for c in selected) >= t for o, t in TARGETS.items()):
            return selected, chunks
        if best is None or len(selected) > len(best[0]):
            best = (selected, chunks)
    return best if best is not None else (selected, chunks)


def to_rows(selected: list[dict[str, Any]], chunks: list[list[dict[str, Any]]], blind_id) -> list[dict[str, Any]]:
    """`heldout.jsonl` rows in pair_id order: pair_ids follow the sha256 order, not the origin."""
    chunk_of = {c["key"]: n for n, ch in enumerate(chunks, start=1) for c in ch}
    ordered = sorted(selected, key=lambda c: _rank(c["key"]))
    pair_id = {c["key"]: f"h-{n:03d}" for n, c in enumerate(ordered, start=1)}
    natural = {(c["source_run"], c["criterion"]): pair_id[c["key"]] for c in ordered if c["origin"] == "natural"}
    rows = []
    for c in ordered:
        origin = c["origin"]
        values = {
            **{k: c[k] for k in ("run", "source_run", "seed", "variant", "criterion", "batch", "origin",
                                 "mutation", "condition_absent", "why")},
            "pair_id": pair_id[c["key"]],
            "blind_id": blind_id(c["key"]),
            "construct_class": CONSTRUCT[origin],
            "injected_label": INJECTED_LABEL[origin],
            "control_source_pair": natural[(c["source_run"], c["criterion"])] if origin == "injected_control" else None,
            "chunk": chunk_of[c["key"]],
        }
        rows.append({k: values[k] for k in FIELDS})
    return rows


def check_rules(items: list[dict[str, Any]], n_chunks: int) -> None:
    """The AC-11 rules over a set, in the order the spec lists them. Raises on the first one broken."""
    by = {o: sum(x["origin"] == o for x in items) for o in CONSTRUCT}
    if len(items) < FLOORS["pairs_min"]:
        raise CheckFailed(f"rule pairs_min: {len(items)} pairs, fewer than {FLOORS['pairs_min']}")
    if by["injected_defect"] < FLOORS["injected_defect_min"]:
        raise CheckFailed(f"rule injected_defect_min: {by['injected_defect']} defects, fewer than 12")
    if by["natural"] < FLOORS["natural_min"]:
        raise CheckFailed(f"rule natural_min: {by['natural']} natural pairs, fewer than 12")
    if by["injected_control"] > FLOORS["injected_control_max"]:
        raise CheckFailed(f"rule injected_control_max: {by['injected_control']} controls, more than 6")

    per: dict[str, int] = {}
    for x in items:
        per[x["criterion"]] = per.get(x["criterion"], 0) + 1
    for criterion, n in sorted(per.items()):
        if n > PER_CRITERION_MAX:
            raise CheckFailed(f"rule per_criterion: {n} pairs for {criterion}, more than {PER_CRITERION_MAX}")
    for x in items:
        if x["condition_absent"] and x["criterion"] not in FLAGGED:
            raise CheckFailed(f"rule condition_absent: {x['criterion']} cannot be condition-absent")
    for criterion in FLAGGED:
        n = sum(x["condition_absent"] and x["criterion"] == criterion for x in items)
        if n > 1:
            raise CheckFailed(f"rule condition_absent: {n} condition-absent pairs for {criterion}, more than 1")

    for x in items:
        if x["criterion"] == ALL_TRIGGERS and x["variant"] == "regression":
            raise CheckFailed(f"rule exclusion: {ALL_TRIGGERS} pair on a regression source ({x['source_run']})")
    natural = {(x["source_run"], x["criterion"]) for x in items if x["origin"] == "natural"}
    for x in items:
        if x["origin"] == "injected_defect" and (x["source_run"], x["criterion"]) in natural:
            raise CheckFailed(
                f"rule exclusion: {x['source_run']} {x['criterion']} is both a natural and a defect pair"
            )
    for x in items:
        if x["seed"] not in HELDOUT_SEEDS:
            raise CheckFailed(f"rule exclusion: seed {x['seed']} is outside 9016-9018")

    for x in items:
        if x["origin"] == "injected_control" and (x["source_run"], x["criterion"]) not in natural:
            raise CheckFailed(f"rule controls: control on {x['source_run']} {x['criterion']} has no natural pair")

    groups: dict[tuple[str, str], int] = {}
    for x in items:
        g = (x["source_run"], x["batch"])
        groups[g] = groups.get(g, 0) + 1
    for (run, batch), n in sorted(groups.items()):
        if n > n_chunks:
            raise CheckFailed(f"rule grouping: {n} cases from {run} {batch}, more than {n_chunks} chunks")


def read_set() -> list[dict[str, Any]]:
    return [json.loads(line) for line in path(SET).read_text().splitlines() if line.strip()]


def read_chunks() -> dict[str, list[str]]:
    return json.loads((path(BLIND) / "chunks.json").read_text())


def check_schema(rows: list[dict[str, Any]], *, check_paths: bool = True) -> None:
    """Every row has exactly the Format's fields with allowed values (AC-12)."""
    from rubric.validation import heldout_mutations as hm
    from rubric.validation import mutations

    batch_of = _batches()
    tuning = {m.name for m in mutations.MUTATIONS}
    seen_pairs: set[str] = set()
    seen_blind: set[str] = set()
    for n, row in enumerate(rows, start=1):
        where = f"row {n} ({row.get('pair_id')})"
        if tuple(sorted(row)) != tuple(sorted(FIELDS)):
            raise CheckFailed(f"schema: {where} has fields {sorted(row)}")
        if not re.fullmatch(r"h-\d{3}", str(row["pair_id"])) or row["pair_id"] in seen_pairs:
            raise CheckFailed(f"schema: {where} has a bad or repeated pair_id")
        if not re.fullmatch(r"c-[0-9a-f]{8}", str(row["blind_id"])) or row["blind_id"] in seen_blind:
            raise CheckFailed(f"schema: {where} has a bad or repeated blind_id")
        seen_pairs.add(row["pair_id"])
        seen_blind.add(row["blind_id"])
        origin = row["origin"]
        if origin not in CONSTRUCT:
            raise CheckFailed(f"schema: {where} has origin {origin!r}")
        if not isinstance(row["seed"], int) or row["variant"] not in config.VARIANTS:
            raise CheckFailed(f"schema: {where} has a bad seed or variant")
        if row["criterion"] not in batch_of or row["batch"] != batch_of[row["criterion"]]:
            raise CheckFailed(f"schema: {where} has a criterion and batch that do not match")
        if row["source_run"] != source_rel(row["variant"], row["seed"]):
            raise CheckFailed(f"schema: {where} source_run is not the {SOURCE_SLUG} run of its seed and variant")
        if row["construct_class"] != CONSTRUCT[origin] or row["injected_label"] is not INJECTED_LABEL[origin]:
            raise CheckFailed(f"schema: {where} construct_class or injected_label does not follow {origin}")
        if (origin == "injected_control") != (row["control_source_pair"] is not None):
            raise CheckFailed(f"schema: {where} control_source_pair does not follow {origin}")
        if origin == "natural":
            if row["mutation"] is not None or row["run"] != row["source_run"] or row["why"] != "natural pair":
                raise CheckFailed(f"schema: {where} is natural but names a mutation or another run")
        else:
            m = hm.BY_NAME.get(row["mutation"])
            if m is None or row["mutation"] in tuning:
                raise CheckFailed(f"schema: {where} names {row['mutation']!r}, not a held-out mutation")
            if m.criterion != row["criterion"] or m.expected != (origin == "injected_control"):
                raise CheckFailed(f"schema: {where} mutation {m.name} does not match its criterion or origin")
            if row["run"] != copy_rel(m.name, row["variant"], row["seed"]) or row["why"] != m.why:
                raise CheckFailed(f"schema: {where} run or why does not match mutation {m.name}")
        if not isinstance(row["condition_absent"], bool) or not isinstance(row["chunk"], int) or row["chunk"] < 1:
            raise CheckFailed(f"schema: {where} has a bad condition_absent or chunk")
        for key in ("run", "source_run"):
            value = row[key]
            if value.startswith("/") or ".." in value.split("/"):
                raise CheckFailed(f"schema: {where} {key} is not repo-relative")
            if check_paths and not (path(value) / "run.json").exists():
                raise CheckFailed(f"schema: {where} {key} {value} does not exist")
    if [r["pair_id"] for r in rows] != sorted(r["pair_id"] for r in rows):
        raise CheckFailed("schema: rows are not ordered by pair_id")


def check_set(rows: list[dict[str, Any]] | None = None, n_chunks: int | None = None,
              *, check_paths: bool = True) -> None:
    """AC-11 and AC-12 over heldout.jsonl (or `rows`). Returns None; raises CheckFailed.

    `build` checks with `check_paths=False` before it writes the copies the rows name.
    """
    if rows is None:
        if not path(SET).exists():
            raise CheckFailed(f"{SET} does not exist")
        rows = read_set()
    if n_chunks is None:
        n_chunks = len(read_chunks())
    check_schema(rows, check_paths=check_paths)
    for row in rows:
        if row["chunk"] > n_chunks:
            raise CheckFailed(f"schema: {row['pair_id']} is in chunk {row['chunk']} of {n_chunks}")
    check_rules(rows, n_chunks)
    by_id = {r["pair_id"]: r for r in rows}
    for row in rows:
        if row["origin"] != "injected_control":
            continue
        partner = by_id.get(row["control_source_pair"])
        if (partner is None or partner["origin"] != "natural"
                or (partner["source_run"], partner["criterion"]) != (row["source_run"], row["criterion"])):
            raise CheckFailed(
                f"rule controls: {row['pair_id']} control_source_pair {row['control_source_pair']} "
                f"is not the natural pair for its run and criterion"
            )


def _counts(items: list[dict[str, Any]], key: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for x in items:
        out[str(x[key])] = out.get(str(x[key]), 0) + 1
    return dict(sorted(out.items()))


def dryrun() -> dict[str, Any]:
    """Compute the pool and whether the floors can be met, from the marked runs, and write it down.

    Committed before `build`, so whether seed 9018 was needed is a fact in git rather than a
    claim in a run log.
    """
    if path(SET).exists():
        raise Refused(f"{SET} exists; the dry run comes before the build")
    sources = marked_sources()
    if not sources:
        raise Refused(f"no marked source runs under runs/*/deep/fanout/{SOURCE_SLUG}/")
    metas = [source_meta(rel) for rel in sources]
    seeds = sorted({m["seed"] for m in metas})
    for seed in seeds:
        if {m["variant"] for m in metas if m["seed"] == seed} != set(config.VARIANTS):
            raise Refused(f"seed {seed} is not marked for both variants")

    target = path(DRYRUN)
    if target.exists():
        committed = _git_bytes("show", f"HEAD:{DRYRUN}")
        first = json.loads(committed) if committed else {}
        rewrites = [c for c in _git("log", "--format=%H", "--", DRYRUN).stdout.split() if c]
        if not (first.get("seed_9018") or {}).get("needed") or 9018 not in seeds or len(rewrites) != 1:
            raise Refused(
                f"{DRYRUN} exists; the one allowed rewrite follows a committed first dry run that "
                f"says seed_9018.needed and adds seed 9018"
            )

    candidates, not_applicable = pool(sources)
    selected, chunks = plan(candidates)
    shortfall = None
    if isinstance(chunks, str):
        shortfall = chunks
    else:
        try:
            check_rules(selected, len(chunks))
        except CheckFailed as exc:
            shortfall = str(exc)
    feasible = shortfall is None
    needed = not feasible and 9018 not in seeds
    if feasible:
        reason = f"floors feasible from the {'-'.join(str(s) for s in seeds)} pool"
    elif needed:
        reason = f"floors not feasible from the {'-'.join(str(s) for s in seeds)} pool: {shortfall}"
    else:
        reason = f"floors not feasible even with seed 9018: {shortfall}"

    record = {
        "computed_at": utc_now(),
        "head": head(),
        "seeds": seeds,
        "sources": [{"run": m["run"], "cost_usd": m["cost_usd"], "halted": m["halted"]} for m in metas],
        "pool": {
            "natural": sum(c["origin"] == "natural" for c in candidates),
            "injected_defect": sum(c["origin"] == "injected_defect" for c in candidates),
            "injected_control": sum(c["origin"] == "injected_control" for c in candidates),
            "not_applicable": not_applicable,
        },
        "floors": {
            "pairs_min": FLOORS["pairs_min"],
            "injected_defect_min": FLOORS["injected_defect_min"],
            "natural_min": FLOORS["natural_min"],
            "feasible": feasible,
            "shortfall": shortfall,
        },
        "seed_9018": {"needed": needed, "reason": reason},
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(record, indent=2) + "\n")
    planned = {
        "pairs": len(selected),
        "by_origin": _counts(selected, "origin"),
        "by_criterion": _counts(selected, "criterion"),
        "chunks": None if isinstance(chunks, str) else len(chunks),
    }
    return {**{k: record[k] for k in ("seeds", "pool", "floors", "seed_9018")}, "planned": planned}


# --- the blind kit ----------------------------------------------------------------------------

GUIDE = "labelling_guide.md"
PROMPT = "labeller_prompt.md"
CHUNKS_FILE = "chunks.json"
RULE_3 = "3. Quote."
RULE_3_FOR_LABELS = "3. Quote. Put the deciding quotation in `note`, the quotation field of these labels."
# Words that would tell a labeller how a case was made. Matched without regard to case.
TELLS = ("mutat", "inject", "heldout")
# Strings from the rubric's notes that a guide made of the judge's own words never contains.
GUIDE_FORBIDDEN = ("A  burn_pct", "person_concentration_pct > 70", "heldout.jsonl")

LABELLER_PROMPT = """\
Read {DIR}/labelling_guide.md, then {DIR}/INDEX.md, then {DIR}/cases/<id>.md for each id in {DIR}/INDEX.md, in that order.

- Label each case on its own, against its criterion and its evidence only.
- After each case, rewrite {DIR}/labels.jsonl with every label so far, one line per case as the guide shows.
- Use only the Read and Write tools, and only on paths inside {DIR}.
- Read nothing else, and do not ask questions.
- When every case in {DIR}/INDEX.md is labelled, reply with the number of cases labelled.
"""


def grader_rules() -> str:
    """`JUDGE_SYSTEM` verbatim, less any sentence about the `score` tool, with rule 3 for labels."""
    from rubric.judge import JUDGE_SYSTEM

    parts = re.split(r"((?<=[.!?])\s+)", JUDGE_SYSTEM)
    kept: list[str] = []
    for i in range(0, len(parts), 2):
        if re.search(r"\bscore\b", parts[i]):
            continue
        kept.append(parts[i] + (parts[i + 1] if i + 1 < len(parts) else ""))
    text = "".join(kept)
    if text.count(RULE_3) != 1:
        raise CheckFailed(f"JUDGE_SYSTEM has no single {RULE_3!r} to rewrite for labellers")
    return text.replace(RULE_3, RULE_3_FOR_LABELS)


def labelling_guide() -> str:
    from rubric.judge import BATCHES

    lines = ["# Labelling guide", "", "## 1. The grader's rules", "", grader_rules(), "", "## 2. The criteria", ""]
    for _, batch in BATCHES:
        for criterion, text in batch:
            lines += [f"**{criterion}**", "", text, ""]
    lines += [
        "## 3. Procedure",
        "",
        "- Each case is one criterion and the evidence for it.",
        "- Decide `passed` true or false for that criterion only, from that evidence only.",
        "- Use no outside knowledge of the process.",
        '- Write one line per case: `{"id": "<case id>", "passed": true, "note": "<the deciding quotation>"}`, '
        "with `passed` false when the criterion is not met.",
    ]
    return "\n".join(lines) + "\n"


def _tells(rows: list[dict[str, Any]]) -> set[str]:
    """Every string AC-15 keeps out of a case file, matched exactly."""
    from rubric.validation import heldout_mutations as hm

    out = set(CONSTRUCT) | {m.name for m in hm.HELDOUT_MUTATIONS}
    for r in rows:
        out |= {r["pair_id"], r["run"], r["source_run"]}
    return out


def first_tell(text: str, rows: list[dict[str, Any]]) -> str | None:
    low = text.lower()
    for word in TELLS:
        if word in low:
            return word
    for s in sorted(_tells(rows)):
        if s in text:
            return s
    return None


def _check_kit(rows: list[dict[str, Any]], chunks: dict[str, list[str]], cases: dict[str, str],
               guide: str, prompt: str) -> None:
    """AC-15 and AC-16 over a kit held in memory, so `build` checks before it writes."""
    ids = {r["blind_id"] for r in rows}
    if set(cases) != ids:
        raise CheckFailed("blind: the case files are not one per pair of the set")
    by_id = {r["blind_id"]: r for r in rows}
    by_pair = {r["pair_id"]: r for r in rows}
    for blind_id, text in sorted(cases.items()):
        row = by_id[blind_id]
        head = f"# Case {blind_id}\n\n## Criterion: {row['criterion']}\n\n{_criterion_text()[row['criterion']]}\n\n## Evidence\n\n"
        if not text.startswith(head):
            raise CheckFailed(f"blind: case {blind_id} does not follow the template")
        tell = first_tell(text, rows)
        if tell is not None:
            raise CheckFailed(f"blind: case {blind_id} contains {tell!r}")

    if list(chunks) != [str(n) for n in range(1, len(chunks) + 1)]:
        raise CheckFailed(f"blind: {CHUNKS_FILE} keys are not 1..{len(chunks)}")
    listed = [i for ch in chunks.values() for i in ch]
    if sorted(listed) != sorted(ids) or len(listed) != len(set(listed)):
        raise CheckFailed(f"blind: {CHUNKS_FILE} does not list every case exactly once")
    for n, members in chunks.items():
        if len(members) > CHUNK_MAX_CASES:
            raise CheckFailed(f"blind: chunk {n} has {len(members)} cases, more than {CHUNK_MAX_CASES}")
        chars = sum(len(cases[i]) for i in members)
        if chars > CHUNK_MAX_CHARS:
            raise CheckFailed(f"blind: chunk {n} has {chars} characters, more than {CHUNK_MAX_CHARS}")
        groups = [(by_id[i]["source_run"], by_id[i]["batch"]) for i in members]
        if len(groups) != len(set(groups)):
            raise CheckFailed(f"blind: chunk {n} holds two cases of one run and batch")
        for i in members:
            row = by_id[i]
            if row["chunk"] != int(n):
                raise CheckFailed(f"blind: {row['pair_id']} is in chunk {n} but its row says {row['chunk']}")
            partner = by_pair.get(row["control_source_pair"] or "")
            if partner is not None and partner["blind_id"] in members:
                raise CheckFailed(f"blind: control {row['pair_id']} shares chunk {n} with its source pair")

    from rubric.validation import heldout_mutations as hm

    exact = GUIDE_FORBIDDEN + tuple(sorted(m.name for m in hm.HELDOUT_MUTATIONS))
    for name, text in ((GUIDE, guide), (PROMPT, prompt)):
        found = [w for w in TELLS if w in text.lower()] + [s for s in exact if s in text]
        if found:
            raise CheckFailed(f"blind: {name} contains {found[0]!r}")
    # `{DIR}/...` is the one path the prompt may hold; any other `/` that starts a word is absolute.
    if "{DIR}" not in prompt or re.search(r"(?<![\w}.])/[\w.]", prompt):
        raise CheckFailed(f"blind: {PROMPT} must hold {{DIR}} and no absolute path")


def read_cases() -> dict[str, str]:
    return {p.stem: p.read_text() for p in sorted((path(BLIND) / "cases").glob("*.md"))}


def check_blind() -> None:
    """AC-15 and AC-16 over the committed kit, with each case's evidence recomputed from its run.

    Returns None; raises CheckFailed naming the first violation.
    """
    from rubric.deterministic import Run
    from rubric.judge import evidence_for

    for name in (GUIDE, PROMPT, CHUNKS_FILE):
        if not (path(BLIND) / name).exists():
            raise CheckFailed(f"blind: {BLIND}/{name} does not exist")
    rows = read_set()
    cases = read_cases()
    _check_kit(rows, read_chunks(), cases, (path(BLIND) / GUIDE).read_text(), (path(BLIND) / PROMPT).read_text())
    evidence: dict[tuple[str, str], str] = {}
    for row in rows:
        key = (row["run"], row["batch"])
        if key not in evidence:
            evidence[key] = evidence_for(Run(path(row["run"])), row["batch"])
        if cases[row["blind_id"]] != render_case(row["blind_id"], row["criterion"], evidence[key]):
            raise CheckFailed(f"blind: case {row['blind_id']} is not its criterion and its run's evidence verbatim")


def kit_sha() -> dict[str, str]:
    """The guide's and the prompt's sha256, and one over `cases/*.md` sorted by name."""
    blind = path(BLIND)
    manifest = "".join(
        f"{sha256_bytes(p.read_bytes())}  cases/{p.name}\n" for p in sorted((blind / "cases").glob("*.md"))
    )
    return {
        GUIDE: sha256_bytes((blind / GUIDE).read_bytes()),
        PROMPT: sha256_bytes((blind / PROMPT).read_bytes()),
        "cases_manifest": sha256_bytes(manifest.encode("utf-8")),
    }


def check_kit_sha() -> None:
    """The committed kit against `heldout-build.json`'s `kit_sha256`. Returns None or raises."""
    if not path(BUILD).exists():
        raise CheckFailed(f"kit sha: {BUILD} does not exist")
    recorded = json.loads(path(BUILD).read_text()).get("kit_sha256") or {}
    current = kit_sha()
    for name in (GUIDE, PROMPT, "cases_manifest"):
        if recorded.get(name) != current[name]:
            raise CheckFailed(f"kit sha: {name} differs from {BUILD}")


def _blind_ids(keys: list[str]) -> dict[str, str]:
    """`c-` + 8 hex of an HMAC under a key that is never stored, so no id can be traced back."""
    import hmac
    import secrets

    while True:
        key = secrets.token_bytes(32)
        ids = {k: "c-" + hmac.new(key, k.encode("utf-8"), hashlib.sha256).hexdigest()[:8] for k in keys}
        if len(set(ids.values())) == len(ids):
            return ids


def build() -> dict[str, Any]:
    """Select the set and write it with its sha, its record and the mutated copies it names.

    Writes nothing until every check has passed, and never over an earlier build: a second
    build would be a second draw, and the first one's labels would describe neither.
    """
    from rubric.validation import heldout_mutations as hm

    freeze_gate()
    freeze_commit = resolve(FREEZE)
    committed = _git_bytes("show", f"HEAD:{DRYRUN}")
    if committed is None or not path(DRYRUN).exists() or path(DRYRUN).read_bytes() != committed:
        raise Refused(f"{DRYRUN} is not committed as it stands; run dryrun and commit it first")
    dry = json.loads(committed)
    dryrun_commit = _git("log", "-1", "--format=%H", "--", DRYRUN).stdout.strip()

    sources = marked_sources()
    metas = [source_meta(rel) for rel in sources]
    seeds = sorted({m["seed"] for m in metas})
    if dry.get("seeds") != seeds:
        raise Refused(f"{DRYRUN} seeds {dry.get('seeds')} differ from the marked runs' seeds {seeds}")
    for rel in (SET, SHA, BUILD, COPIES, BLIND):
        if path(rel).exists():
            raise Refused(f"{rel} exists; build never writes over an earlier build")

    candidates, not_applicable = pool(sources)
    selected, chunks = plan(candidates)
    if isinstance(chunks, str):
        raise CheckFailed(f"rule grouping: {chunks}")
    blind = _blind_ids([c["key"] for c in selected])
    rows = to_rows(selected, chunks, blind.__getitem__)
    check_set(rows, len(chunks), check_paths=False)
    cases = {blind[c["key"]]: render_case(blind[c["key"]], c["criterion"], c["evidence"]) for c in selected}
    shuffle = random.SystemRandom().shuffle
    chunk_ids: dict[str, list[str]] = {}
    for n, ch in enumerate(chunks, start=1):
        members = [blind[c["key"]] for c in ch]
        shuffle(members)
        chunk_ids[str(n)] = members
    guide = labelling_guide()
    _check_kit(rows, chunk_ids, cases, guide, LABELLER_PROMPT)

    for c in selected:
        if c["mutation"]:
            hm.write_copy(hm.BY_NAME[c["mutation"]], path(c["source_run"]), path(c["run"]))
    data = "".join(json.dumps(row) + "\n" for row in rows).encode("utf-8")
    path(SET).write_bytes(data)
    path(SHA).write_text(f"{sha256_bytes(data)}  {SET}\n")
    kit = path(BLIND)
    (kit / "cases").mkdir(parents=True)
    (kit / GUIDE).write_text(guide)
    (kit / PROMPT).write_text(LABELLER_PROMPT)
    for blind_id, text in cases.items():
        (kit / "cases" / f"{blind_id}.md").write_text(text)
    (kit / CHUNKS_FILE).write_text(json.dumps(chunk_ids, indent=2) + "\n")
    check_set(rows)
    check_blind()

    record = {
        "judge_sha": frozen()["judge_sha"],
        "freeze_commit": freeze_commit,
        "dryrun_commit": dryrun_commit,
        "built_at": utc_now(),
        "salt": SALT,
        "sources": [{"run": m["run"], "seed": m["seed"], "variant": m["variant"], "model": m["model"],
                     "cost_usd": m["cost_usd"], "halted": m["halted"]} for m in metas],
        "deep_runs_cost_usd": round(sum(m["cost_usd"] for m in metas), 6),
        "pool": {
            "natural": sum(c["origin"] == "natural" for c in candidates),
            "injected_defect": sum(c["origin"] == "injected_defect" for c in candidates),
            "injected_control": sum(c["origin"] == "injected_control" for c in candidates),
            "not_applicable": not_applicable,
        },
        "selected": {
            "pairs": len(rows),
            "by_origin": _counts(rows, "origin"),
            "by_construct_class": _counts(rows, "construct_class"),
            "by_criterion": _counts(rows, "criterion"),
            "condition_absent": sum(r["condition_absent"] for r in rows),
        },
        "chunks": {
            "count": len(chunks),
            "max_cases": CHUNK_MAX_CASES,
            "max_chars": CHUNK_MAX_CHARS,
            "chars": {n: sum(len(cases[i]) for i in ids) for n, ids in chunk_ids.items()},
        },
        "kit_sha256": kit_sha(),
    }
    path(BUILD).write_text(json.dumps(record, indent=2) + "\n")
    return {"pairs": len(rows), "by_origin": record["selected"]["by_origin"], "chunks": len(chunks),
            "sha256": sha256_bytes(data)}


# --- after the build ----------------------------------------------------------------------------


def sha_gate() -> None:
    """Refuse unless the set on disk is the set committed at build (AC-14).

    Every step that reads the set calls this first, so a labeller, the judge and the agreement
    figure all read the same committed bytes.
    """
    if not path(SET).exists() or not path(SHA).exists():
        raise Refused(f"{SET} or {SHA} does not exist; build first")
    data = path(SET).read_bytes()
    recorded = path(SHA).read_text().split()
    if not recorded or recorded[0] != sha256_bytes(data):
        raise Refused(f"the sha256 of {SET} differs from {SHA}")
    committed_sha = _git_bytes("show", f"HEAD:{SHA}")
    if committed_sha is None:
        raise Refused(f"{SHA} is not committed")
    if committed_sha != path(SHA).read_bytes():
        raise Refused(f"{SHA} differs from HEAD")
    if _git_bytes("show", f"HEAD:{SET}") != data:
        raise Refused(f"{SET} differs from HEAD")


def kit(chunk_n: int, dest: str | Path) -> dict[str, Any]:
    """Copy one chunk's kit to `dest`, outside the repository, for one labeller session."""
    import shutil

    sha_gate()
    check_kit_sha()
    target = Path(dest).resolve()
    if target.is_relative_to(ROOT.resolve()):
        raise Refused(f"{dest} is inside the repository; a labeller must not be able to read it")
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise Refused(f"{dest} is not an empty directory")
    chunks = read_chunks()
    ids = chunks.get(str(chunk_n))
    if ids is None:
        raise Refused(f"chunk {chunk_n} is not in {BLIND}/{CHUNKS_FILE} (chunks {', '.join(chunks)})")

    blind = path(BLIND)
    (target / "cases").mkdir(parents=True, exist_ok=True)
    for name in (GUIDE, PROMPT):
        shutil.copyfile(blind / name, target / name)
    for blind_id in ids:
        shutil.copyfile(blind / "cases" / f"{blind_id}.md", target / "cases" / f"{blind_id}.md")
    (target / "INDEX.md").write_text("".join(f"{blind_id}\n" for blind_id in ids))
    return {"chunk": chunk_n, "cases": len(ids), "dest": str(target)}


# --- labeller audits ---------------------------------------------------------------------------

LABELLERS = ("a", "b")
MAX_ATTEMPTS = 3
MODEL_SOURCE = "declared by orchestrator"
AUDIT_NAME = re.compile(r"labeller_([ab])_chunk(\d+)_attempt(\d+)_audit\.json")


def labels_rel(labeller: str, chunk_n: int, attempt: int, *, audit: bool = False) -> str:
    suffix = "_audit.json" if audit else ".jsonl"
    return f"{LABELS}/labeller_{labeller}_chunk{chunk_n}_attempt{attempt}{suffix}"


def read_audits() -> dict[tuple[str, int], dict[int, dict[str, Any]]]:
    """Every audit file by (labeller, chunk), then attempt."""
    out: dict[tuple[str, int], dict[int, dict[str, Any]]] = {}
    for p in sorted(path(LABELS).glob("*_audit.json")):
        m = AUDIT_NAME.fullmatch(p.name)
        if m:
            out.setdefault((m[1], int(m[2])), {})[int(m[3])] = json.loads(p.read_text())
    return out


def audit(transcript: str | Path, allowed_dir: str | Path, labeller: str, chunk_n: int,
          subagent_model: str | None) -> dict[str, Any]:
    """Audit one labeller attempt and keep it: the audit, and a byte copy of its labels if any.

    Every attempt is kept, failed ones included, so a chunk's history can't be tidied into a
    single clean run. The model is declared, not detected: subagent transcripts record none.
    """
    from rubric.validation import labeller_audit as la

    model = (subagent_model or "").strip()
    if not model:
        raise Refused("--subagent-model is required: the orchestrator's model, the same string every time")
    if labeller not in LABELLERS:
        raise Refused(f"labeller must be one of {', '.join(LABELLERS)}")
    sha_gate()
    ids = read_chunks().get(str(chunk_n))
    if ids is None:
        raise Refused(f"chunk {chunk_n} is not in {BLIND}/{CHUNKS_FILE}")

    audits = read_audits()
    attempts = audits.get((labeller, chunk_n), {})
    attempt = max(attempts, default=0) + 1
    if attempts and attempts[attempt - 1].get("ok") and attempts[attempt - 1].get("complete"):
        raise Refused(f"labeller {labeller} chunk {chunk_n} attempt {attempt - 1} is ok and complete; no further attempt")
    if attempt > MAX_ATTEMPTS:
        raise Refused(f"labeller {labeller} chunk {chunk_n} has had {MAX_ATTEMPTS} attempts")

    prompt = (path(BLIND) / PROMPT).read_text()
    try:
        result = la.audit(transcript, allowed_dir, prompt, ids)
    except la.AuditError as exc:
        raise Refused(str(exc)) from exc
    used = {a.get("subagent_id") for per in audits.values() for a in per.values()}
    if result["subagent_id"] in used:
        raise Refused(f"subagent {result['subagent_id']} already has an audit; each attempt is a fresh subagent")
    labels = Path(la.canonical(str(allowed_dir))) / la.LABELS_FILE
    data = labels.read_bytes() if result["labels_sha256"] is not None else None
    if data is not None and sha256_bytes(data) != result["labels_sha256"]:
        raise Refused(f"{la.LABELS_FILE} changed while it was audited; audit again once the labeller has finished")

    record = {**result, "labeller": labeller, "chunk": chunk_n, "attempt": attempt,
              "subagent_model": model, "subagent_model_source": MODEL_SOURCE}
    path(LABELS).mkdir(parents=True, exist_ok=True)
    if data is not None:
        path(labels_rel(labeller, chunk_n, attempt)).write_bytes(data)
    path(labels_rel(labeller, chunk_n, attempt, audit=True)).write_text(json.dumps(record, indent=2) + "\n")
    return {k: record[k] for k in ("labeller", "chunk", "attempt", "subagent_id", "ok", "complete", "n_labelled",
                                   "prompt_matches", "paths_outside_allowed", "disallowed_tools", "labels_sha256")}


LABELS_NAME = re.compile(r"labeller_([ab])_chunk(\d+)_attempt(\d+)(_audit\.json|\.jsonl)")


def effective_attempts() -> dict[tuple[str, int], dict[str, Any]]:
    """The highest-numbered audit of each (labeller, chunk)."""
    return {key: per[max(per)] for key, per in read_audits().items()}


def read_labels(labeller: str, chunk_n: int, attempt: int) -> dict[str, dict[str, Any]]:
    rows = [json.loads(line) for line in path(labels_rel(labeller, chunk_n, attempt)).read_text().splitlines() if line.strip()]
    return {r["id"]: r for r in rows}


def check_labels() -> None:
    """AC-17 and AC-18 over `heldout-labels/`. Returns None; raises CheckFailed on the first violation."""
    from rubric.validation import labeller_audit as la

    chunks = read_chunks()
    folder = path(LABELS)
    names = sorted(p.name for p in folder.iterdir()) if folder.exists() else []
    for name in names:
        m = LABELS_NAME.fullmatch(name)
        if not m or m[2] not in chunks:
            raise CheckFailed(f"labels: {name} is not a labeller file of this set")
        if m[4] == ".jsonl" and labels_rel(m[1], int(m[2]), int(m[3]), audit=True).rsplit("/", 1)[1] not in names:
            raise CheckFailed(f"labels: {name} has no audit")

    audits = read_audits()
    ids_seen: set[str] = set()
    models: set[str] = set()
    for labeller in LABELLERS:
        for n, ids in chunks.items():
            where = f"labeller {labeller} chunk {n}"
            attempts = audits.get((labeller, int(n)))
            if not attempts:
                raise CheckFailed(f"labels: {where} has no attempt")
            numbers = sorted(attempts)
            if numbers != list(range(1, len(numbers) + 1)):
                raise CheckFailed(f"labels: {where} attempts {numbers} are not contiguous from 1")
            if len(numbers) > MAX_ATTEMPTS:
                raise CheckFailed(f"labels: {where} has {len(numbers)} attempts, more than {MAX_ATTEMPTS}")
            for k, record in sorted(attempts.items()):
                at = f"{where} attempt {k}"
                if (record.get("labeller"), record.get("chunk"), record.get("attempt")) != (labeller, int(n), k):
                    raise CheckFailed(f"labels: {at} audit names another labeller, chunk or attempt")
                if record.get("subagent_id") in ids_seen:
                    raise CheckFailed(f"labels: {at} reuses subagent {record.get('subagent_id')}")
                ids_seen.add(record.get("subagent_id"))
                model = record.get("subagent_model")
                if not isinstance(model, str) or not model.strip():
                    raise CheckFailed(f"labels: {at} has no subagent_model")
                models.add(model)
                if len(models) > 1:
                    raise CheckFailed(f"labels: subagent_model differs across audits ({', '.join(sorted(models))})")
                if record.get("subagent_model_source") != MODEL_SOURCE:
                    raise CheckFailed(f"labels: {at} subagent_model_source is not {MODEL_SOURCE!r}")
                copy = path(labels_rel(labeller, int(n), k))
                if (record.get("labels_sha256") is None) != (not copy.exists()):
                    raise CheckFailed(f"labels: {at} labels file and labels_sha256 disagree")
                if copy.exists() and sha256_bytes(copy.read_bytes()) != record["labels_sha256"]:
                    raise CheckFailed(f"labels: {at} labels file is not the audited byte copy")
                if k < numbers[-1] and record.get("ok") and record.get("complete"):
                    raise CheckFailed(f"labels: {at} is ok and complete but is not the last attempt")

            k = numbers[-1]
            record = attempts[k]
            at = f"{where} effective attempt {k}"
            checks = (
                (record.get("ok") is True, "is not ok"),
                (record.get("complete") is True, "is not complete"),
                (record.get("paths_outside_allowed") == [], "touched paths outside its directory"),
                (record.get("disallowed_tools") == [], "used a disallowed tool"),
                (record.get("prompt_matches") is True, "was not given the prompt unchanged"),
                (str(record.get("transcript", "")).startswith("<local>/"), "transcript path does not start <local>/"),
            )
            for ok, problem in checks:
                if not ok:
                    raise CheckFailed(f"labels: {at} {problem}")
            complete, labelled = la.completeness(path(labels_rel(labeller, int(n), k)), ids)
            if not complete:
                raise CheckFailed(f"labels: {at} labels file does not label every case once ({labelled} of {len(ids)})")


def check_label_timing() -> None:
    """Every audit started strictly after the build commit, compared in UTC (AC-20).

    `started_at` has minute resolution, so an attempt in the build commit's own minute fails:
    it cannot be shown to have started after the set was fixed.
    """
    build_commit = resolve(SHA)
    built = int(_git("log", "-1", "--format=%ct", build_commit).stdout.strip())
    for (labeller, n), per in sorted(read_audits().items()):
        for k, record in sorted(per.items()):
            started = record.get("started_at")
            at = f"labeller {labeller} chunk {n} attempt {k}"
            if not started:
                raise CheckFailed(f"timing: {at} has no started_at")
            when = datetime.strptime(started, TS_FORMAT).replace(tzinfo=timezone.utc).timestamp()
            if when <= built:
                raise CheckFailed(
                    f"timing: {at} started {started}, not after the build commit "
                    f"({datetime.fromtimestamp(built, timezone.utc).strftime(TS_FORMAT)})"
                )


# --- the judge on the set -----------------------------------------------------------------------

# What `rubric.judge.judge()` records for a criterion it was asked about and did not answer.
NO_VERDICT = "the judge returned no verdict for this criterion"


def read_judge_log(which: Freeze = FIRST) -> list[dict[str, Any]]:
    if not path(which.judge_log).exists():
        return []
    return [json.loads(line) for line in path(which.judge_log).read_text().splitlines() if line.strip()]


SCORE_ITEM_STRINGS = ("criterion", "reason", "quotation")


def _schema_item(item: Any) -> bool:
    return (isinstance(item, dict) and isinstance(item.get("passed"), bool)
            and all(isinstance(item.get(k), str) for k in SCORE_ITEM_STRINGS))


def verdicts_shape(value: dict[str, Any]) -> str:
    """How `judge()`'s parse rule reads one `score` tool use's input: "missing", "list", "string"
    (decodes to a list of schema-matching objects), "bad_string" (any other string) or "other"."""
    if "verdicts" not in value:
        return "missing"
    raw = value["verdicts"]
    if isinstance(raw, list):
        return "list"
    if not isinstance(raw, str):
        return "other"
    try:
        decoded = json.loads(raw)
    except ValueError:
        return "bad_string"
    if isinstance(decoded, list) and all(_schema_item(item) for item in decoded):
        return "string"
    return "bad_string"


def reread_verdicts(tool_input: list[dict[str, Any]], batch: str) -> dict[str, dict[str, bool]]:
    """`judge()`'s reading of one reply's `score` inputs, per criterion of `batch`: `passed` and
    `judge_error` as `score` writes them. Raises ValueError where `judge()` raises.

    A duplicate of the parse rule rather than a call into it, so a stored reply can be re-read
    without a provider; a table test pins the two together.
    """
    from rubric import judge as judge_mod

    expected = {cid for cid, _ in dict(judge_mod.BATCHES)[batch]}
    read: dict[str, dict[str, bool]] = {}
    for value in tool_input:
        shape = verdicts_shape(value)
        if shape in ("bad_string", "other"):
            raise ValueError(f"score verdicts has shape {shape!r}, which judge() does not read")
        items = json.loads(value["verdicts"]) if shape == "string" else value.get("verdicts", [])
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("score verdicts is a list with an item that is not an object")
            cid = item.get("criterion", "")
            if cid not in expected:
                continue
            read[cid] = {"passed": bool(item.get("passed")),
                         "judge_error": str(item.get("reason", "")) == NO_VERDICT}
    return {cid: read.get(cid, {"passed": False, "judge_error": True}) for cid in sorted(expected)}


def first_closed(hint: str) -> None:
    """Refuse anything that would write the first freeze's records once the second freeze exists."""
    if path(FREEZE_2).exists():
        first12 = frozen(FIRST)["judge_sha"][:12] if path(FREEZE).exists() else "unknown"
        raise Refused(f"the first freeze ({FREEZE.rsplit('/', 1)[-1]}, {first12}) is closed: "
                      f"{FREEZE_2.rsplit('/', 1)[-1]} exists; {hint}")


def second_gate() -> dict[str, Any]:
    """The second freeze's record, refusing unless its file is committed, unchanged at HEAD, and the
    judge is the one it froze."""
    if not path(FREEZE_2).exists():
        raise Refused(f"{FREEZE_2} does not exist; run freeze --second first")
    if _git("ls-files", "--error-unmatch", "--", FREEZE_2, check=False).returncode != 0 or \
            _git("diff", "--quiet", "HEAD", "--", FREEZE_2, check=False).returncode != 0:
        raise Refused(f"{FREEZE_2} is not committed as it stands; commit it alone first")
    return freeze_gate(SECOND)


def score(provider_name: str | None = None, which: Freeze = FIRST) -> dict[str, Any]:
    """Judge each (run, batch) the set needs, once, appending each call as it returns.

    Refuses before any provider exists unless the set is the committed one, the judge is the
    frozen one and both labellers have finished every chunk: the judge reads nothing the
    labellers could have been shown afterwards. A re-run skips every call already recorded.

    For the second freeze, each row also stores the reply's `score` tool inputs as received,
    copied from `judge()`'s `reply` local by a profile hook as `judge()` returns, so `verify` can
    re-read every verdict without a provider. A non-crash exception leaves with
    `provider_calls`, the `judge()` invocations of this run, set on it.
    """
    from rubric import judge as judge_mod
    from rubric.deterministic import Run

    if which is FIRST:
        first_closed("score with --freeze 2")
    sha_gate()
    frozen_sha = (second_gate() if which is SECOND else freeze_gate())["judge_sha"]
    try:
        check_labels()
    except CheckFailed as exc:
        raise Refused(f"the labels are not finished, so the judge does not run yet: {exc}") from exc

    wanted = needed_calls()
    done = {(r["run"], r["batch"]) for r in read_judge_log(which)}
    crashed = crash_counts(which)
    todo = sorted(set(wanted) - done)

    captured: list[Any] = [None]

    def hook(frame: Any, event: str, _arg: Any) -> None:
        if event == "return" and frame.f_code is judge_mod.judge.__code__:
            reply = frame.f_locals.get("reply")
            if reply is not None:
                captured[0] = [u.input for u in reply.tool_uses if u.name == "score"]

    cost = 0.0
    calls = 0
    new_crashes = 0
    pending: list[dict[str, Any]] = []
    for run, batch in todo:
        key = (run, batch)
        if crashed.get(key, 0) >= 2:
            _append(which.judge_log, crashed_row(run, batch, wanted[key], frozen_sha, which))
            continue
        target = Run(path(run))
        calls += 1
        captured[0] = None
        previous = sys.getprofile()
        try:
            if which is SECOND:
                sys.setprofile(hook)
            try:
                verdicts, usage, used = judge_mod.judge(
                    target, provider_name=provider_name, model=config.JUDGE, batches=[batch]
                )
            finally:
                sys.setprofile(previous)
        except Exception as exc:
            crash = judge_crash(exc)
            if crash is None:
                exc.provider_calls = calls
                raise
            record = crash_record(run, batch, wanted[key], frozen_sha, exc, *crash)
            _append(which.crashes, record)
            new_crashes += 1
            cost += record["cost_usd"] or 0.0
            crashed[key] = crashed.get(key, 0) + 1
            if crashed[key] >= 2:
                _append(which.judge_log, crashed_row(run, batch, wanted[key], frozen_sha, which))
            else:
                pending.append({"run": run, "batch": batch, "pair_ids": record["pair_ids"]})
            continue
        by_criterion = {v.criterion: v for v in verdicts}
        call_cost = round(usage.cost(used), 6)
        cost += call_cost
        record = {
            "run": run,
            "batch": batch,
            "judge_sha": frozen_sha,
            "judge_model": used,
            "scored_at": utc_now(),
            "usage": usage.as_dict(),
            "cost_usd": call_cost,
            "verdicts": [
                {
                    "pair_id": row["pair_id"],
                    "criterion": row["criterion"],
                    "passed": by_criterion[row["criterion"]].passed,
                    "judge_error": by_criterion[row["criterion"]].reason == NO_VERDICT,
                    "reason": by_criterion[row["criterion"]].reason,
                    "quotation": by_criterion[row["criterion"]].evidence,
                }
                for row in sorted(wanted[(run, batch)], key=lambda r: r["pair_id"])
            ],
        }
        if which is SECOND:
            record["tool_input"] = captured[0]
        _append(which.judge_log, record)
    return {"calls": len(todo), "already_recorded": len(set(wanted) & done), "crashes": new_crashes,
            "pending": pending, "cost_usd": round(cost, 6), "provider_calls": calls, "provider_errors": 0}


# --- judge crashes ------------------------------------------------------------------------------

CRASHED_REASON = "the judge call crashed twice; counted as a judge error"
CRASH_CAVEAT = "judge crashed on"
SCORE_NO_CRASH_PATH = "scripts/score.py --judge has no crash path: the same reply stops a scoring run"


def _append(rel: str, record: dict[str, Any]) -> None:
    with path(rel).open("a") as out:
        out.write(json.dumps(record, default=str) + "\n")


def needed_calls() -> dict[tuple[str, str], list[dict[str, Any]]]:
    """(run, batch) -> the set's rows that call judges, each list ordered by pair_id."""
    wanted: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in sorted(read_set(), key=lambda r: r["pair_id"]):
        wanted.setdefault((row["run"], row["batch"]), []).append(row)
    return wanted


def read_crashes(which: Freeze = FIRST) -> list[dict[str, Any]]:
    target = path(which.crashes)
    if not target.exists():
        return []
    return [json.loads(line) for line in target.read_text().splitlines() if line.strip()]


def crash_counts(which: Freeze = FIRST) -> dict[tuple[str, str], int]:
    out: dict[tuple[str, str], int] = {}
    for c in read_crashes(which):
        out[(c["run"], c["batch"])] = out.get((c["run"], c["batch"]), 0) + 1
    return out


def judge_crash(exc: BaseException) -> tuple[Any, int] | None:
    """(frame, line) when `exc` was raised in `rubric.judge.judge()` itself after its provider
    call returned, else None.

    Only the innermost traceback frame counts: an exception from the provider, the evidence
    builder or anything else `judge()` calls has its own frame innermost, and is not a crash of
    the judge's reading of a reply.
    """
    from rubric import judge as judge_mod

    tb = exc.__traceback__
    if tb is None:
        return None
    while tb.tb_next is not None:
        tb = tb.tb_next
    frame = tb.tb_frame
    if (frame.f_code.co_name != "judge"
            or Path(frame.f_code.co_filename).resolve() != Path(judge_mod.__file__).resolve()
            or "reply" not in frame.f_locals):
        return None
    return frame, tb.tb_lineno


USAGE_FIELDS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")


def _measured_usage(frame: Any) -> Any | None:
    """The frame's `usage` when it already holds the reply's billed tokens, else None.

    A crash before `judge()` adds the reply's usage would leave the frame's total stale, and a
    reply with no usage has nothing to price. Either way the cost was billed but not measured.
    """
    usage = frame.f_locals.get("usage")
    billed = getattr(frame.f_locals["reply"], "usage", None)
    counts = [(getattr(usage, f, None), getattr(billed, f, None)) for f in USAGE_FIELDS]
    if not all(isinstance(u, int) and isinstance(b, int) for u, b in counts):
        return None
    if not any(b for _, b in counts) or any(u < b for u, b in counts):
        return None
    return usage


def crash_record(run: str, batch: str, rows: list[dict[str, Any]], frozen_sha: str, exc: BaseException,
                 frame: Any, line: int) -> dict[str, Any]:
    """A null `usage` and `cost_usd` mark a billed call whose cost is not measured: `agree`
    counts it in `judge_crashes.unmeasured`, and the spend ledger carries an estimate."""
    usage = _measured_usage(frame)
    reply = frame.f_locals["reply"]
    return {
        "run": run,
        "batch": batch,
        "pair_ids": sorted(r["pair_id"] for r in rows),
        "judge_sha": frozen_sha,
        "judge_model": config.JUDGE,
        "crashed_at": utc_now(),
        "error": f"{type(exc).__name__}: {exc}",
        "where": f"rubric/judge.py:{line}",
        "usage": None if usage is None else usage.as_dict(),
        "cost_usd": None if usage is None else round(usage.cost(config.JUDGE), 6),
        "tool_input": [use.input for use in reply.tool_uses if use.name == "score"],
        "backfilled": False,
    }


def crashed_row(run: str, batch: str, rows: list[dict[str, Any]], frozen_sha: str,
                which: Freeze = FIRST) -> dict[str, Any]:
    """The judge-log row of a call that crashed twice: every pair a judge error, nothing billed here.
    The second freeze's rows all carry `tool_input`, null on a crashed row."""
    row = {
        "run": run,
        "batch": batch,
        "judge_sha": frozen_sha,
        "judge_model": config.JUDGE,
        "scored_at": utc_now(),
        "usage": None,
        "cost_usd": 0.0,
        "crashed": True,
        "verdicts": [
            {"pair_id": r["pair_id"], "criterion": r["criterion"], "passed": False, "judge_error": True,
             "reason": CRASHED_REASON, "quotation": ""}
            for r in sorted(rows, key=lambda r: r["pair_id"])
        ],
    }
    if which is SECOND:
        row["tool_input"] = None
    return row


def backfill_crash(run: str, batch: str, error: str, where: str, crashed_at: str) -> dict[str, Any]:
    """Write the one crash record that came before the harness recorded crashes (T24, call 11).

    Its usage, cost and tool input were never captured, so they are null. The second crash log
    has no backfilled record, so this refuses once the second freeze exists.
    """
    first_closed("the second crash log has no backfilled record")
    sha_gate()
    frozen_sha = freeze_gate()["judge_sha"]
    wanted = needed_calls()
    key = (run, batch)
    if key not in wanted:
        raise Refused(f"{run} {batch} is not a call the set needs")
    if any((c["run"], c["batch"]) == key for c in read_crashes()):
        raise Refused(f"{CRASHES} already has a record for {run} {batch}")
    if any(c.get("backfilled") for c in read_crashes()):
        raise Refused(f"{CRASHES} already has a backfilled record")
    if any((r["run"], r["batch"]) == key for r in read_judge_log()):
        raise Refused(f"{JUDGE_LOG} already has a row for {run} {batch}")
    _when(crashed_at)
    record = {
        "run": run,
        "batch": batch,
        "pair_ids": [r["pair_id"] for r in wanted[key]],
        "judge_sha": frozen_sha,
        "judge_model": config.JUDGE,
        "crashed_at": crashed_at,
        "error": error,
        "where": where,
        "usage": None,
        "cost_usd": None,
        "tool_input": None,
        "backfilled": True,
    }
    _append(CRASHES, record)
    return record


def check_crashes(which: Freeze = FIRST) -> None:
    """AC-20's crash rules over `which`'s judge log and crash log. Returns None; raises CheckFailed
    on the first violation. The second freeze allows no backfilled record at all."""
    frozen_sha = frozen(which)["judge_sha"]
    wanted = needed_calls()
    crashes = read_crashes(which)
    finished = [r.get("finished_at") for r in effective_attempts().values()]
    last = max(_when(f) for f in finished) if finished and all(finished) else None
    by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for c in crashes:
        key = (c["run"], c["batch"])
        at = f"crashes: {c['run']} {c['batch']}"
        if c.get("judge_sha") != frozen_sha:
            raise CheckFailed(f"{at} has judge sha {c.get('judge_sha')}, not the frozen {frozen_sha}")
        if key not in wanted:
            raise CheckFailed(f"{at} is not a call the set needs")
        if c.get("pair_ids") != [r["pair_id"] for r in wanted[key]]:
            raise CheckFailed(f"{at} pair_ids {c.get('pair_ids')} are not that call's pairs")
        if last is None or _when(c["crashed_at"]) <= last:
            raise CheckFailed(f"{at} crashed at {c['crashed_at']}, not after the last effective audit finished")
        by_key.setdefault(key, []).append(c)
    if sum(bool(c.get("backfilled")) for c in crashes) > 1:
        raise CheckFailed("crashes: more than one record is backfilled")
    if which is SECOND and any(c.get("backfilled") for c in crashes):
        raise CheckFailed(f"crashes: {which.crashes} has a backfilled record")

    rows_by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in read_judge_log(which):
        rows_by_key.setdefault((r["run"], r["batch"]), []).append(r)
    for key, records in sorted(by_key.items()):
        at = f"crashes: {key[0]} {key[1]}"
        if len(records) > 2:
            raise CheckFailed(f"{at} has {len(records)} crash records, more than 2")
        rows = rows_by_key.get(key, [])
        if len(rows) != 1:
            raise CheckFailed(f"{at} has {len(rows)} judge-log rows, not 1")
        row = rows[0]
        latest = max(_when(c["crashed_at"]) for c in records)
        if _when(row["scored_at"]) < latest:
            raise CheckFailed(f"{at} was scored at {row['scored_at']}, before its last crash")
        if len(records) == 1 and "crashed" in row:
            raise CheckFailed(f"{at} crashed once but has a crashed row")
        if len(records) == 2:
            expected = crashed_row(key[0], key[1], wanted[key], frozen_sha, which)
            expected["scored_at"] = row.get("scored_at")
            if row != expected:
                raise CheckFailed(f"{at} crashed twice but its row is not the crashed row of Format")
    for key, rows in sorted(rows_by_key.items()):
        if any("crashed" in r for r in rows) and len(by_key.get(key, [])) != 2:
            raise CheckFailed(f"crashes: {key[0]} {key[1]} has a crashed row without two crash records")

    for c in _log(which.crashes):
        touched = _git("show", "--name-only", "--format=", c).stdout.split()
        if which.judge_log not in touched:
            raise CheckFailed(f"crashes: commit {c[:12]} touches {which.crashes} but not {which.judge_log}")


# --- agreement ------------------------------------------------------------------------------------

CLASS_FLOOR = 12
KAPPA_LOW = 0.6
TIE_SHARE_HIGH = 0.10
LABELLER_FAMILY = "Claude (Anthropic)"
LABELLER_RATES_MODEL = "claude-sonnet-5-5"
NOTE_TOKENS_PER_CASE = 200
LABELLER_FORMULA = "ceil(chars_read/4)*input + 200*cases_labelled*output, per 1e6"
FLOOR_NOT_MET = "class floor not met after consensus"
AGREEMENT_LOW = "labeller agreement low"
MODEL_DECLARED = "labeller model was declared by the orchestrator, not read from transcripts"


def _m(k: int, n: int) -> dict[str, Any]:
    interval = wilson(k, n)
    return {"k": k, "n": n, "rate": round(k / n, 4) if n else None,
            "wilson95": [round(x, 4) for x in interval] if interval else None}


def _kappa4(a: list[bool], b: list[bool]) -> float | None:
    value = kappa(a, b)
    return None if value is None else round(value, 4)


def versus(ids: list[str], reference: dict[str, bool | None], judged: dict[str, tuple[bool, bool]]) -> dict[str, Any]:
    """The judge against a reference over `ids`, fail being the positive class.

    Pairs with no reference (a consensus tie) are left out. A judge error is a disagreement
    whatever the reference says, so for kappa it is read as the opposite of the reference.
    """
    ids = [i for i in ids if reference.get(i) is not None]
    said = {i: (None if judged[i][1] else judged[i][0]) for i in ids}
    fails = [i for i in ids if reference[i] is False]
    passes = [i for i in ids if reference[i] is True]
    return {
        "n": len(ids),
        "agreement": _m(sum(said[i] == reference[i] for i in ids), len(ids)),
        "sensitivity": _m(sum(said[i] is False for i in fails), len(fails)),
        "specificity": _m(sum(said[i] is True for i in passes), len(passes)),
        "kappa": _kappa4([(not reference[i]) if said[i] is None else said[i] for i in ids],
                         [bool(reference[i]) for i in ids]),
    }


def agreement_figures(rows: list[dict[str, Any]], a: dict[str, bool], b: dict[str, bool],
                      judged: dict[str, tuple[bool, bool]]) -> dict[str, Any]:
    """Every figure of heldout-agreement.json that comes from labels and verdicts alone.

    `a`, `b`: pair_id -> passed. `judged`: pair_id -> (passed, judge_error).
    """
    ids = [r["pair_id"] for r in rows]
    by_id = {r["pair_id"]: r for r in rows}
    agree_ab = sum(a[i] == b[i] for i in ids)
    kab = _kappa4([a[i] for i in ids], [b[i] for i in ids])
    cons = {i: consensus(a[i], b[i]) for i in ids}
    ties = [i for i in ids if cons[i] is None]
    tie_share = round(len(ties) / len(ids), 4) if ids else 0.0
    n_pass = sum(v is True for v in cons.values())
    n_fail = sum(v is False for v in cons.values())

    controls = [r for r in rows if r["origin"] == "injected_control"]
    invalid = [
        {"pair_id": r["pair_id"], "source_pair": r["control_source_pair"],
         "source_consensus": cons.get(r["control_source_pair"])}
        for r in controls if cons.get(r["control_source_pair"]) is not True
    ]
    invalid_ids = {x["pair_id"] for x in invalid}
    injected_ids = [r["pair_id"] for r in rows
                    if r["origin"] == "injected_defect" or (r["origin"] == "injected_control" and r["pair_id"] not in invalid_ids)]
    injected = {i: by_id[i]["injected_label"] for i in injected_ids}

    def split(keep) -> dict[str, Any]:
        return versus([i for i in ids if keep(by_id[i])], cons, judged)

    disagreements = []
    for i in ids:
        kinds = []
        if cons[i] is None:
            kinds.append("labellers_tie")
        if judged[i][1]:
            kinds.append("judge_error")
        elif cons[i] is not None and judged[i][0] != cons[i]:
            kinds.append("judge_vs_consensus")
        if kinds:
            r = by_id[i]
            disagreements.append({
                "pair_id": i, "criterion": r["criterion"], "origin": r["origin"], "kind": kinds,
                "labeller_a": a[i], "labeller_b": b[i], "judge": judged[i][0], "judge_error": judged[i][1],
                "injected_label": r["injected_label"],
            })

    return {
        "a_vs_b": {"n": len(ids), "agree": agree_ab, "rate": _m(agree_ab, len(ids))["rate"],
                   "wilson95": _m(agree_ab, len(ids))["wilson95"], "kappa": kab},
        "tie_share": tie_share,
        "agreement_low": kab is None or kab < KAPPA_LOW or tie_share > TIE_SHARE_HIGH,
        "consensus": {
            "pairs": n_pass + n_fail, "pass": n_pass, "fail": n_fail, "ties": len(ties),
            "realised_vs_construct": {
                "presumed_pass->fail": sum(by_id[i]["origin"] == "natural" and cons[i] is False for i in ids),
                "fail->pass": sum(by_id[i]["origin"] == "injected_defect" and cons[i] is True for i in ids),
            },
            "class_floor_met": {"pass": n_pass >= CLASS_FLOOR, "fail": n_fail >= CLASS_FLOOR},
        },
        "controls": {"valid": len(controls) - len(invalid), "invalid": invalid},
        "judge_vs": {
            "consensus": versus(ids, cons, judged),
            "labeller_a": versus(ids, a, judged),
            "labeller_b": versus(ids, b, judged),
            "injected": versus(injected_ids, injected, judged),
        },
        "labellers_vs_injected": {
            name: {"n": len(injected_ids), "agreement": _m(sum(labels[i] == injected[i] for i in injected_ids), len(injected_ids))}
            for name, labels in (("labeller_a", a), ("labeller_b", b))
        },
        "splits": {
            "natural": split(lambda r: r["origin"] == "natural"),
            "injected_defect": split(lambda r: r["origin"] == "injected_defect"),
            "injected_control": split(lambda r: r["origin"] == "injected_control"),
            "excluding_condition_absent": split(lambda r: not r["condition_absent"]),
        },
        "disagreement_pairs": disagreements,
        "judge_errors": sum(judged[i][1] for i in ids),
    }


def labeller_cost(chars_read: int, cases_labelled: int) -> float:
    """A lower bound on what the labellers' sessions would cost at Sonnet 5.5 API rates.

    The sessions ran inside the orchestrator, so nothing was billed per call; this is the
    reading alone (four characters a token) plus a short note per case, rounded to the cent's
    hundredth.
    """
    import math

    rates = config.price(LABELLER_RATES_MODEL)
    usd = (math.ceil(chars_read / 4) * rates["input"] + NOTE_TOKENS_PER_CASE * cases_labelled * rates["output"]) / 1e6
    return round(usd, 4)


def caveats(figures: dict[str, Any], frozen_sha: str, model: str) -> list[str]:
    floor = figures["consensus"]["class_floor_met"]
    c = figures["consensus"]
    out = [
        f"same model family: the labellers ({model}) and the judge ({config.JUDGE}) are both "
        f"{LABELLER_FAMILY}, so a blind spot they share inflates agreement",
        f"one-off, tied to judge sha {frozen_sha[:12]}: any change to the judge's files, the Run class "
        f"or the judge model makes this figure stale",
        f"Wilson 95% intervals on {figures['judge_vs']['consensus']['n']} pairs are wide",
    ]
    if floor["pass"] and floor["fail"]:
        out.append(f"class floor met after consensus: {c['pass']} pass and {c['fail']} fail, at least {CLASS_FLOOR} each")
    else:
        out.append(f"{FLOOR_NOT_MET}: {c['pass']} pass and {c['fail']} fail against a floor of {CLASS_FLOOR} "
                   f"each; nothing was topped up")
    if figures["agreement_low"]:
        out.append(f"{AGREEMENT_LOW}: kappa {figures['a_vs_b']['kappa']}, tie share {figures['tie_share']}; "
                   f"reported as is, with no guide revision and no relabel")
    out.append("the headline includes condition-absent pairs; splits.excluding_condition_absent leaves them out")
    out.append(MODEL_DECLARED)
    if figures.get("judge_crashes", {}).get("crashed"):
        out.append(crash_caveat(figures["judge_crashes"]))
    return out


def crash_figures(rows: list[dict[str, Any]], a: dict[str, bool], b: dict[str, bool],
                  judged: dict[str, tuple[bool, bool]], log: list[dict[str, Any]],
                  crashes: list[dict[str, Any]]) -> dict[str, Any]:
    """`judge_crashes`: how many provider calls crashed, on which pairs, and the headline as if
    every affected pair were a judge error."""
    per_call: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for c in crashes:
        per_call.setdefault((c["run"], c["batch"]), []).append(c)
    affected = sorted({p for c in crashes for p in c["pair_ids"]})
    twice = sorted({p for records in per_call.values() if len(records) >= 2 for p in records[0]["pair_ids"]})
    ids = [r["pair_id"] for r in rows]
    cons = {i: consensus(a[i], b[i]) for i in ids}
    bound = {i: ((False, True) if i in affected else judged[i]) for i in ids}
    return {
        "calls": sum(1 for r in log if not r.get("crashed")) + len(crashes),
        "crashed": len(crashes),
        "affected_pairs": affected,
        "crashed_twice": twice,
        "unmeasured": sum(c["cost_usd"] is None for c in crashes),
        "bound_consensus": versus(ids, cons, bound),
    }


def crash_caveat(jc: dict[str, Any]) -> str:
    b = jc["bound_consensus"]

    def kn(m: dict[str, Any]) -> str:
        return f"{m['k']}/{m['n']}"

    return (
        f"{CRASH_CAVEAT} {jc['crashed']} of {jc['calls']} calls (pairs {', '.join(jc['affected_pairs'])}): "
        f"a crashed call is re-sampled once, and a second crash counts its pairs as judge errors; "
        f"{jc['unmeasured']} crash record(s) have no measured cost; read as judge errors, the affected "
        f"pairs give agreement {kn(b['agreement'])}, sensitivity {kn(b['sensitivity'])} and "
        f"specificity {kn(b['specificity'])}"
    )


def agreement_inputs(which: Freeze = FIRST) -> tuple[list[dict[str, Any]], dict[str, bool], dict[str, bool],
                                                     dict[str, tuple[bool, bool]], list[dict[str, Any]],
                                                     list[dict[str, Any]]]:
    """(rows, labeller a, labeller b, judged, judge log, crash records) for `which`, refusing anything
    `agree` must not read."""
    frozen_sha = frozen(which)["judge_sha"]
    log = read_judge_log(which)
    crashes = read_crashes(which)
    for name, items in ((which.judge_log, log), (which.crashes, crashes)):
        for row in items:
            if row.get("judge_sha") != frozen_sha:
                raise Refused(f"{name} has a call by judge sha {row.get('judge_sha')}, not the frozen {frozen_sha}")
    try:
        check_labels()
    except CheckFailed as exc:
        raise Refused(f"the labels do not pass check_labels: {exc}") from exc

    rows = read_set()
    judged: dict[str, tuple[bool, bool]] = {}
    for call in log:
        for v in call["verdicts"]:
            if v["pair_id"] in judged:
                raise Refused(f"{which.judge_log} judges {v['pair_id']} twice")
            judged[v["pair_id"]] = (bool(v["passed"]), bool(v["judge_error"]))
    missing = [r["pair_id"] for r in rows if r["pair_id"] not in judged]
    if missing:
        raise Refused(f"{which.judge_log} has no verdict for {len(missing)} pairs ({missing[0]} first); run score")

    pair_of = {r["blind_id"]: r["pair_id"] for r in rows}
    labels: dict[str, dict[str, bool]] = {x: {} for x in LABELLERS}
    for (labeller, n), audit_record in sorted(effective_attempts().items()):
        for blind_id, row in read_labels(labeller, n, audit_record["attempt"]).items():
            labels[labeller][pair_of[blind_id]] = row["passed"]
    return rows, labels["a"], labels["b"], judged, log, crashes


def agree(which: Freeze = FIRST) -> dict[str, Any]:
    """Write `which`'s agreement file from the committed set, the effective labels and its judge logs."""
    if which is FIRST:
        first_closed("agree with --freeze 2")
    sha_gate()
    result = agreement_result(second_gate() if which is SECOND else freeze_gate(), which)
    path(which.agreement).write_text(json.dumps(result, indent=2) + "\n")
    return {"pairs": result["set"]["pairs"], "judge_vs_consensus": result["judge_vs"]["consensus"]["agreement"],
            "class_floor_met": result["consensus"]["class_floor_met"],
            "agreement_low": result["labellers"]["agreement_low"], "cost": result["cost"]}


def agreement_result(record: dict[str, Any], which: Freeze = FIRST, current_sha: str | None = None) -> dict[str, Any]:
    """The whole of `which`'s agreement file for the freeze `record`, computed from the committed files.
    `current_sha` stands in for `judge_sha()` in `judge.current_sha_matches`."""
    frozen_sha = record["judge_sha"]
    rows, a, b, judged, log, crashes = agreement_inputs(which)
    figures = agreement_figures(rows, a, b, judged)
    figures["judge_crashes"] = crash_figures(rows, a, b, judged, log, crashes)

    audits = read_audits()
    blind = path(BLIND)
    shared = len((blind / GUIDE).read_text()) + len((blind / PROMPT).read_text())
    cases = read_cases()
    chunks = read_chunks()
    chars_read = sum(
        shared + sum(len(cases[i]) for i in chunks[str(n)])
        for (_, n), per in audits.items() for _ in per
    )
    cases_labelled = sum(a["n_labelled"] for per in audits.values() for a in per.values())
    models = sorted({a["subagent_model"] for per in audits.values() for a in per.values()})
    build_record = json.loads(path(BUILD).read_text())
    data = path(SET).read_bytes()

    result = {
        "schema": 1,
        "computed_at": utc_now(),
        "judge": {"sha": frozen_sha, "model": record["judge_model"], "frozen_at": record["frozen_at"],
                  "current_sha_matches": (current_sha or judge_sha()) == frozen_sha},
        "set": {
            "path": SET, "sha256": sha256_bytes(data), "pairs": len(rows),
            "freeze_commit": resolve(which.freeze), "build_commit": resolve(SHA),
            "by_origin": _counts(rows, "origin"),
            "by_construct_class": _counts(rows, "construct_class"),
            "by_criterion": _counts(rows, "criterion"),
            "condition_absent": sum(r["condition_absent"] for r in rows),
        },
        "labellers": {
            "family": LABELLER_FAMILY,
            "same_family_as_judge": True,
            "subagent_models": {x: sorted({a["subagent_model"] for (y, _), per in audits.items() if y == x
                                           for a in per.values()})[0] for x in LABELLERS},
            "subagent_model_source": MODEL_SOURCE,
            "audits_ok": all(a["ok"] for a in effective_attempts().values()),
            "attempts": {x: {str(n): len(per) for (y, n), per in sorted(audits.items()) if y == x} for x in LABELLERS},
            "subagent_ids": {x: [per[k]["subagent_id"] for (y, _), per in sorted(audits.items()) if y == x
                                 for k in sorted(per)] for x in LABELLERS},
            "a_vs_b": figures["a_vs_b"],
            "tie_share": figures["tie_share"],
            "agreement_low": figures["agreement_low"],
        },
        **{k: figures[k] for k in ("consensus", "controls", "judge_vs", "labellers_vs_injected", "splits",
                                   "disagreement_pairs", "judge_errors", "judge_crashes")},
        "cost": {
            "deep_runs_usd": build_record["deep_runs_cost_usd"],
            "judge_usd": round(sum(call["cost_usd"] for call in log)
                               + sum(c["cost_usd"] for c in crashes if c["cost_usd"] is not None), 6),
            "labellers": {
                "api_usd": 0.0,
                "chars_read": chars_read,
                "cases_labelled": cases_labelled,
                "rates": f"{LABELLER_RATES_MODEL} PRICING (proxy)",
                "estimated_usd_lower_bound": labeller_cost(chars_read, cases_labelled),
                "formula": LABELLER_FORMULA,
            },
        },
        "caveats": caveats(figures, frozen_sha, models[0]),
    }
    if which is SECOND:
        result["cost"]["spent_by_this_scoring_usd"] = result["cost"]["judge_usd"]
        result["rescore"] = rescore_block(rows, a, b, judged, log)
        result["caveats"] += rescore_caveats(result["rescore"], frozen_sha)
    return result


def _row_of(log: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {v["pair_id"]: row for row in log for v in row["verdicts"]}


def decoded(row: dict[str, Any]) -> bool:
    """Whether a second-log row's reply sent at least one `verdicts` string the parse fix decoded."""
    return any(verdicts_shape(x) == "string" for x in row.get("tool_input") or [])


def rescore_block(rows: list[dict[str, Any]], a: dict[str, bool], b: dict[str, bool],
                  judged: dict[str, tuple[bool, bool]], log: list[dict[str, Any]]) -> dict[str, Any]:
    """The second agreement's `rescore` block: the first figure beside it, and every pair whose
    verdict differs between the two judge logs. Every call of the second scoring was a new sample,
    so each difference is attributed to resampling; `read_via_parse_fix` says only how the new reply
    was read."""
    first = json.loads(path(AGREEMENT).read_text())
    first_judged = {v["pair_id"]: (bool(v["passed"]), bool(v["judge_error"]))
                    for row in read_judge_log(FIRST) for v in row["verdicts"]}
    row_of = _row_of(log)
    changed = []
    for r in sorted(rows, key=lambda r: r["pair_id"]):
        i = r["pair_id"]
        if first_judged.get(i) == judged[i]:
            continue
        before = first_judged.get(i, (False, True))
        changed.append({
            "pair_id": i, "criterion": r["criterion"],
            "first": {"passed": before[0], "judge_error": before[1]},
            "second": {"passed": judged[i][0], "judge_error": judged[i][1]},
            "consensus": consensus(a[i], b[i]),
            "attribution": "resampling",
            "read_via_parse_fix": decoded(row_of[i]),
        })
    strings = [row for row in log if decoded(row)]
    c = first["judge_vs"]["consensus"]
    return {
        "first": {"agreement": AGREEMENT, "judge_sha": frozen(FIRST)["judge_sha"],
                  "judge_vs_consensus": {k: c[k] for k in ("agreement", "sensitivity", "specificity")}},
        "same_set": {"sha256": path(SHA).read_text().split()[0], "pairs": len(rows)},
        "pairs_changed": changed,
        "attributed": {"resampling": len(changed)},
        "read_via_parse_fix_pairs": [x["pair_id"] for x in changed if x["read_via_parse_fix"]],
        "calls": len(log),
        "decoded_string_calls": len(strings),
        "decoded_string_pairs": sorted(v["pair_id"] for row in strings for v in row["verdicts"]),
    }


def rescore_caveats(block: dict[str, Any], frozen_sha: str) -> list[str]:
    """The second agreement's own caveats: the same set seen twice, what changed, what was decoded."""
    k, flagged = len(block["pairs_changed"]), block["read_via_parse_fix_pairs"]
    out = [f"re-scored once on the same {block['same_set']['pairs']} held-out pairs after a parse fix, judge sha "
           f"{frozen_sha[:12]}: the set and its labels were seen before this scoring, so this is the same set "
           f"seen twice, weaker than a fresh set"]
    if k == 0:
        out.append("0 pairs differ from the first scoring")
    else:
        ids = ", ".join(x["pair_id"] for x in block["pairs_changed"])
        out.append(f"{k} pair(s) differ from the first scoring ({ids}); every call in this scoring was a new "
                   f"sample, so each difference is attributed to resampling; {len(flagged)} of them "
                   f"({', '.join(flagged) or 'none'}) were read only because of the parse fix, their new reply "
                   f"having sent verdicts as a string that decoded, which the judge before the fix would have "
                   f"crashed on")
    d, calls = block["decoded_string_calls"], block["calls"]
    if d == 0:
        out.append(f"the parse fix decoded 0 of {calls} calls, so it touched no verdict")
    else:
        out.append(f"the parse fix decoded {d} of {calls} calls (pairs {', '.join(block['decoded_string_pairs'])})")
    return out


def report() -> tuple[str, str | None]:
    """(summary for stdout, warning for stderr or None). Never refuses: a moved judge only warns.
    With a second freeze, both summaries, the first one first, and the warning is against the latest."""
    if not path(FREEZE).exists():
        return f"not frozen: {FREEZE} does not exist", None
    freezes = [FIRST] + ([SECOND] if path(FREEZE_2).exists() else [])
    latest = frozen(freezes[-1])
    current = judge_sha()
    warning = None
    if current != latest["judge_sha"]:
        warning = (
            f"WARNING: judge sha {current} differs from frozen {latest['judge_sha']}; the "
            f"held-out figure applies to {latest['judge_sha']} only"
        )
    lines = []
    for which in freezes:
        record = frozen(which)
        if len(freezes) > 1:
            label = "(as measured)" if which is FIRST else "(re-scored once on the same set after a parse fix)"
            lines.append(f"{'first' if which is FIRST else 'second'} freeze {record['judge_sha'][:12]} {label}")
        lines.append(f"judge sha {record['judge_sha']} ({record['judge_model']}), frozen {record['frozen_at']}")
        agreement = path(which.agreement)
        if agreement.exists():
            lines.append(summary_lines(json.loads(agreement.read_text())))
        else:
            lines.append(f"no agreement yet: {which.agreement} does not exist")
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


# --- verify ---------------------------------------------------------------------------------------

SOURCE_FILE = re.compile(rf"runs/(baseline|regression)/deep/fanout/{SOURCE_SLUG}/(9016|9017|9018)/.+")
ALLOWED_PATHS = (
    re.compile(r"rubric/validation/heldout[^/]*\.py"),
    re.compile(r"rubric/validation/labeller_audit\.py"),
    re.compile(r"rubric/validation/heldout-[^/]+(/.+)?"),
    re.compile(r"rubric/validation/heldout\.(jsonl|sha256)"),
    re.compile(r"scripts/(heldout|score)\.py"),
    re.compile(r"tests/test_heldout_[^/]+\.py"),
    re.compile(r"tests/fixtures/heldout/.+"),
    SOURCE_FILE,
    re.compile(r"README\.md|rubric/rubric\.md|docs/evidence/step-6-judge-heldout\.md"),
)
# Built in two parts so the literal never appears in this file, which the check itself searches.
HOME = "/" + "Users/"


def _ancestor(a: str, b: str) -> bool:
    return _git("merge-base", "--is-ancestor", a, b, check=False).returncode == 0


def _log(*rels: str, added: bool = False) -> list[str]:
    """The commits touching (or, with `added`, adding a file under) any of `rels`, oldest first."""
    args = ["log", "--reverse", "--format=%H"] + (["--diff-filter=A"] if added else []) + ["--", *rels]
    return _git(*args).stdout.split()


def _names(command: str, *args: str) -> list[str]:
    return [p for p in _git(command, "-z", *args).stdout.split("\0") if p]


def _read_json(rel: str, check: str) -> dict[str, Any]:
    if not path(rel).exists():
        raise CheckFailed(f"{check}: {rel} does not exist")
    return json.loads(path(rel).read_text())


def _when(stamp: str) -> datetime:
    return datetime.strptime(stamp, TS_FORMAT).replace(tzinfo=timezone.utc)


def _commit(spec: str) -> str | None:
    done = _git("rev-parse", "-q", "--verify", f"{spec}^{{commit}}", check=False)
    return done.stdout.strip() if done.returncode == 0 else None


def check_anchors() -> None:
    """The judge-heldout branch's fixed commits have the shape the first-freeze ranges rely on:
    the merge's second parent is the tip, the tip forked from `FIRST_BASE`, and HEAD has the merge."""
    for name, value in (("FIRST_BASE", FIRST_BASE), ("FIRST_TIP", FIRST_TIP), ("FIRST_MERGE", FIRST_MERGE)):
        if _commit(value) != value:
            raise CheckFailed(f"base: {name} {value[:12]} is not a commit of this repository")
    if _commit(f"{FIRST_MERGE}^2") != FIRST_TIP:
        raise CheckFailed(f"base: the second parent of FIRST_MERGE {FIRST_MERGE[:12]} is not FIRST_TIP {FIRST_TIP[:12]}")
    fork = _git("merge-base", f"{FIRST_MERGE}^1", FIRST_TIP, check=False).stdout.strip()
    if fork != FIRST_BASE:
        raise CheckFailed(f"base: FIRST_TIP {FIRST_TIP[:12]} forked from {fork[:12] or 'nothing'}, not FIRST_BASE "
                          f"{FIRST_BASE[:12]}")
    if not _ancestor(FIRST_MERGE, "HEAD"):
        raise CheckFailed(f"base: FIRST_MERGE {FIRST_MERGE[:12]} is not an ancestor of HEAD")


def base_commit() -> str:
    """`FIRST_BASE`, its anchors checked, holding the predecessor's in-sample result."""
    check_anchors()
    if _git("cat-file", "-e", f"{FIRST_BASE}:{IN_SAMPLE}", check=False).returncode != 0:
        raise CheckFailed(f"base: {FIRST_BASE[:12]} has no {IN_SAMPLE}, so its main lacks model-and-validation")
    return FIRST_BASE


def check_commits() -> tuple[str, str, str]:
    """`<base>`, `$freeze` and `$build`, each resolved and checked, and their records agreeing."""
    base = base_commit()
    try:
        freeze_c, build_c = resolve(FREEZE), resolve(SHA)
    except CheckFailed as exc:
        raise CheckFailed(f"commits: {exc}") from exc
    if freeze_c != FIRST_FREEZE_COMMIT:
        raise CheckFailed(f"commits: the commit adding {FREEZE} is {freeze_c[:12]}, not FIRST_FREEZE_COMMIT "
                          f"{FIRST_FREEZE_COMMIT[:12]}")
    recorded = _read_json(BUILD, "commits").get("freeze_commit")
    if recorded != freeze_c:
        raise CheckFailed(f"commits: {BUILD} freeze_commit {recorded} is not the commit adding {FREEZE} ({freeze_c})")
    recorded = _read_json(AGREEMENT, "commits").get("set", {}).get("build_commit")
    if recorded != build_c:
        raise CheckFailed(f"commits: {AGREEMENT} set.build_commit {recorded} is not the commit adding {SHA} ({build_c})")
    return base, freeze_c, build_c


def fix_parent() -> str:
    """`<fix^>`: the parent of the parse-fix commit, or HEAD while no commit after the first freeze
    touches rubric/judge.py. The first judge is checked up to here."""
    done = _git("rev-list", f"{FIRST_FREEZE_COMMIT}..HEAD", "--", JUDGE_PY, check=False)
    if done.returncode != 0:
        raise CheckFailed(f"judge: FIRST_FREEZE_COMMIT {FIRST_FREEZE_COMMIT[:12]} is not a commit of this repository")
    if not done.stdout.split():
        return head()
    try:
        fix = fix_commit()
    except CheckFailed as exc:
        raise CheckFailed(f"judge: {str(exc).removeprefix('parse fix: ')}") from exc
    return _git("rev-parse", f"{fix}^").stdout.strip()


def check_judge_unchanged() -> str:
    """Step 2: no judge file changed from the first freeze commit to `<fix^>`, the first sha holds at
    both from committed bytes, and, with no second freeze, at HEAD too. Returns `<fix^>`."""
    parent = fix_parent()
    if _git("diff", "--quiet", FIRST_FREEZE_COMMIT, parent, "--", JUDGE_PY, "eval/provider.py",
            check=False).returncode != 0:
        raise CheckFailed(f"judge: rubric/judge.py or eval/provider.py changed between the first freeze commit "
                          f"{FIRST_FREEZE_COMMIT[:12]} and {parent[:12]}")
    record = frozen(FIRST)
    for commit in (FIRST_FREEZE_COMMIT, parent):
        at = judge_sha_at(commit, record)
        if at != record["judge_sha"]:
            raise CheckFailed(f"judge: judge sha {at} at {commit[:12]} differs from frozen {record['judge_sha']}")
    if not path(FREEZE_2).exists():
        current = judge_sha()
        if current != record["judge_sha"]:
            raise CheckFailed(f"judge: judge sha {current} differs from frozen {record['judge_sha']}")
    return parent


def check_ancestry(freeze_c: str, build_c: str) -> None:
    """AC-6, AC-7, AC-13 and AC-20's order: freeze, runs, dry run(s), build, labels, judge, agreement."""
    def need(a: str, b: str, what: str) -> None:
        if not _ancestor(a, b):
            raise CheckFailed(f"ancestry: {what}")

    sources = {s: [source_rel(v, s) for v in ("baseline", "regression")] for s in HELDOUT_SEEDS}
    for rel in [r for rels in sources.values() for r in rels if path(r).exists()]:
        adds = _log(f"{rel}/run.json", added=True)
        if len(adds) != 1 or _log(f"{rel}/{MARKER}", added=True) != adds:
            raise CheckFailed(f"ancestry: {rel}/{MARKER} is not added in the one commit that adds its run")
    runs = _log(*sources[9016], *sources[9017], added=True)
    if not runs:
        raise CheckFailed("ancestry: no commit adds the 9016 and 9017 runs")
    for c in runs:
        need(freeze_c, c, f"the freeze commit is not an ancestor of run commit {c[:12]}")

    dry = _log(DRYRUN)
    if not dry:
        raise CheckFailed(f"ancestry: no commit adds {DRYRUN}")
    for c in runs:
        need(c, dry[0], f"run commit {c[:12]} is not an ancestor of the dry run")
    first = json.loads(_git_bytes("show", f"{dry[0]}:{DRYRUN}") or b"{}")
    needed = bool(first.get("seed_9018", {}).get("needed"))
    runs_9018 = _log(*sources[9018], added=True)
    if len(dry) == 1:
        if needed:
            raise CheckFailed("ancestry: the dry run needs seed 9018 but was never rewritten after a 9018 run")
        if runs_9018 or any(path(r).exists() for r in sources[9018]):
            raise CheckFailed("ancestry: a 9018 run exists but the dry run did not ask for it")
    elif len(dry) == 2:
        if not needed:
            raise CheckFailed("ancestry: the dry run was rewritten though its first version did not need seed 9018")
        if not runs_9018:
            raise CheckFailed("ancestry: the dry run was rewritten with no 9018 run commit")
        for c in runs_9018:
            need(dry[0], c, f"9018 run commit {c[:12]} does not follow the first dry run")
            need(c, dry[1], f"9018 run commit {c[:12]} is not an ancestor of the second dry run")
    else:
        raise CheckFailed(f"ancestry: {DRYRUN} is committed {len(dry)} times, more than twice")
    need(dry[-1], build_c, "the last dry run is not an ancestor of the build commit")
    if _read_json(BUILD, "ancestry").get("dryrun_commit") != dry[-1]:
        raise CheckFailed(f"ancestry: {BUILD} dryrun_commit is not the last dry run commit")

    for rel in (SET, BUILD, COPIES, BLIND):
        if _log(rel, added=True) != [build_c]:
            raise CheckFailed(f"ancestry: {rel} is not added by the build commit alone")
    labels = _log(LABELS, added=True)
    if not labels:
        raise CheckFailed(f"ancestry: no commit adds {LABELS}")
    for c in labels:
        need(build_c, c, f"the build commit is not an ancestor of labels commit {c[:12]}")
    judged = _log(JUDGE_LOG)
    if not judged:
        raise CheckFailed(f"ancestry: no commit adds {JUDGE_LOG}")
    for c in labels:
        need(c, judged[0], f"labels commit {c[:12]} is not an ancestor of the judge log")
    try:
        agreement_c = resolve(AGREEMENT)
    except CheckFailed as exc:
        raise CheckFailed(f"ancestry: {exc}") from exc
    for c in judged:
        need(c, agreement_c, f"judge log commit {c[:12]} is not an ancestor of the agreement")


def check_no_change(build_c: str) -> None:
    """AC-13: nothing the build commit added has changed since, and the kit is the recorded one."""
    changed = _git("log", "--format=%H", f"{build_c}..HEAD", "--", SET, SHA, BUILD,
                   f"{COPIES}/", f"{BLIND}/").stdout.split()
    if changed:
        raise CheckFailed(f"no-change: commit {changed[0][:12]} changes what the build commit added")
    check_kit_sha()


def check_scored_after_labels(which: Freeze = FIRST) -> None:
    finished = [r.get("finished_at") for r in effective_attempts().values()]
    if not finished or not all(finished):
        raise CheckFailed("scored: an effective audit has no finished_at")
    last = max(_when(f) for f in finished)
    for row in read_judge_log(which):
        if _when(row["scored_at"]) <= last:
            raise CheckFailed(f"scored: {row['run']} {row['batch']} scored at {row['scored_at']}, not after "
                              f"the last effective audit finished ({last.strftime(TS_FORMAT)})")


def check_first_runs() -> None:
    """AC-10 over the judge-heldout branch: under runs/, additions only, and only inside the held-out
    source run directories; and since `FIRST_BASE`, no existing file under runs/ changed."""
    other = _names("diff", "--name-only", "--diff-filter=a", f"{FIRST_BASE}..HEAD", "--", "runs/")
    if other:
        raise CheckFailed(f"runs: {other[0]} existed before the judge-heldout branch and was changed or removed")
    added = _names("diff", "--name-only", "--diff-filter=A", f"{FIRST_BASE}..{FIRST_TIP}", "--", "runs/")
    if not added:
        raise CheckFailed("runs: nothing was added under runs/")
    for p in added:
        if not SOURCE_FILE.fullmatch(p):
            raise CheckFailed(f"runs: {p} is outside the held-out source run directories")


def check_first_paths() -> None:
    """AC-28: the judge-heldout branch changed only the allowed paths."""
    for p in _names("diff", "--name-only", f"{FIRST_BASE}..{FIRST_TIP}"):
        if not any(rx.fullmatch(p) for rx in ALLOWED_PATHS):
            raise CheckFailed(f"paths: {p} is outside the allowed path list")


def first_artifacts() -> list[str]:
    """What stays byte-identical to `FIRST_MERGE` at every later commit (Constraints, Additive history)."""
    sources = [source_rel(v, s) for s in HELDOUT_SEEDS for v in ("baseline", "regression")]
    return [FREEZE, JUDGE_LOG, CRASHES, AGREEMENT, SET, SHA, BUILD, DRYRUN,
            f"{COPIES}/", f"{BLIND}/", f"{LABELS}/", *sources]


def check_first_artifacts() -> None:
    """No commit after the merge that published the first figure touches a first-freeze record."""
    later = _git("log", "--reverse", "--format=%H", f"{FIRST_MERGE}..HEAD", "--", *first_artifacts()).stdout.split()
    if later:
        touched = _names("show", "--name-only", "--format=", later[0], "--", *first_artifacts())
        raise CheckFailed(f"no-change: commit {later[0][:12]}, after FIRST_MERGE {FIRST_MERGE[:12]}, changes "
                          f"{touched[0] if touched else 'a first-freeze record'}")


def check_home() -> None:
    """AC-26: no tracked file holds a home path. Names the file and line, never the match."""
    done = _git("grep", "-n", "-F", HOME, check=False)
    if done.returncode == 0:
        where = ":".join(done.stdout.splitlines()[0].split(":", 2)[:2])
        raise CheckFailed(f"home path: {where} holds a home directory path")
    if done.returncode != 1:
        raise CheckFailed(f"home path: git grep failed: {done.stderr.strip()}")


def check_scores() -> None:
    target = path(SCORES)
    if not target.exists():
        return
    for n, line in enumerate(target.read_text().splitlines(), start=1):
        if line.strip() and json.loads(line).get("seed") in HELDOUT_SEEDS:
            raise CheckFailed(f"scores: {SCORES} line {n} scores held-out seed {json.loads(line)['seed']}")


VALIDATION_HEADING = "### Validating the judge"
COST_HEADING = "## Cost"
FUTURE_HEADING = "### A held-out set for the judge"
README_PHRASES = (
    "out-of-sample",
    "Wilson 95%",
    "the intervals are wide",
    "same model family",
    "one-off, tied to judge sha",
    "the fail class leans on injected defects",
    "natural pairs",
)


def _pct(x: float) -> str:
    return f"{round(x * 100)}%"


def _interval(m: dict[str, Any]) -> str:
    if m["wilson95"] is None:
        return "no interval"
    lo, hi = m["wilson95"]
    return f"Wilson 95% {round(lo * 100)}-{_pct(hi)}"


def _cell(m: dict[str, Any]) -> str:
    rate = "n/a" if m["rate"] is None else _pct(m["rate"])
    return f"{m['k']}/{m['n']} ({rate}, {_interval(m)})"


# The status cell of the second out-of-sample row, filled from its agreement file.
SECOND_STATUS = ("out-of-sample: re-scored once on the same {pairs} held-out pairs after a parse fix, n={n} "
                 "against labeller consensus, judge sha {sha12}")


def heldout_row(result: dict[str, Any], status: str | None = None) -> str:
    """An out-of-sample row of the README's and rubric.md's validation tables, from an agreement
    file. With no `status`, the first freeze's row, byte for byte; else `status` filled in."""
    c = result["judge_vs"]["consensus"]
    a, sens, spec = c["agreement"], c["sensitivity"], c["specificity"]
    rate = "n/a" if a["rate"] is None else _pct(a["rate"])
    sha12 = result["judge"]["sha"][:12]
    if status is None:
        cell = f"out-of-sample: n={c['n']} held-out pairs against labeller consensus, judge sha {sha12}"
    else:
        cell = status.format(pairs=result["set"]["pairs"], n=c["n"], sha12=sha12)
    return (
        f"| Sonnet 5.5 | {rate} ({a['k']}/{a['n']}; {_interval(a)}) "
        f"| {sens['k']}/{sens['n']} fails caught ({_interval(sens)}) "
        f"| {spec['k']}/{spec['n']} passes left alone ({_interval(spec)}) "
        f"| {cell} |"
    )


def evidence_table(result: dict[str, Any]) -> str:
    """The result table of docs/evidence/step-6-judge-heldout.md, from the JSON."""
    ab = result["labellers"]["a_vs_b"]
    ab_m = {"k": ab["agree"], "n": ab["n"], "rate": ab["rate"], "wilson95": ab["wilson95"]}

    def kappa_cell(k: float | None) -> str:
        return "n/a" if k is None else f"{k}"

    lines = [
        "| comparison | n | agreement | sensitivity | specificity | kappa |",
        "|---|---|---|---|---|---|",
        f"| labeller a vs labeller b | {ab['n']} | {_cell(ab_m)} | - | - | {kappa_cell(ab['kappa'])} |",
    ]
    rows = [("judge vs consensus (headline)", result["judge_vs"]["consensus"]),
            ("judge vs labeller a", result["judge_vs"]["labeller_a"]),
            ("judge vs labeller b", result["judge_vs"]["labeller_b"]),
            ("judge vs injected labels", result["judge_vs"]["injected"]),
            ("natural pairs", result["splits"]["natural"]),
            ("injected defects", result["splits"]["injected_defect"]),
            ("injected controls", result["splits"]["injected_control"]),
            ("excluding condition-absent pairs", result["splits"]["excluding_condition_absent"])]
    for name, v in rows:
        lines.append(f"| {name} | {v['n']} | {_cell(v['agreement'])} | {_cell(v['sensitivity'])} "
                     f"| {_cell(v['specificity'])} | {kappa_cell(v['kappa'])} |")
    return "\n".join(lines) + "\n"


def _read_text(rel: str, check: str) -> str:
    if not path(rel).exists():
        raise CheckFailed(f"{check}: {rel} does not exist")
    return path(rel).read_text()


def _section(text: str, heading: str) -> str | None:
    """The lines under `heading`, up to the next heading of the same or a higher level."""
    lines = text.splitlines()
    if heading not in lines:
        return None
    level = len(heading.split(" ", 1)[0])
    out = []
    for line in lines[lines.index(heading) + 1:]:
        if re.match(rf"#{{1,{level}}} ", line):
            break
        out.append(line)
    return "\n".join(out)


def _table_rows(section: str) -> list[str]:
    """The data rows of the first table in `section`."""
    lines = section.splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith("|")), None)
    if start is None:
        return []
    table = []
    for line in lines[start:]:
        if not line.startswith("|"):
            break
        table.append(line)
    return table[2:]


def _costs(result: dict[str, Any]) -> list[tuple[str, float]]:
    c = result["cost"]
    return [("deep runs", c["deep_runs_usd"]), ("held-out judge", c["judge_usd"]),
            ("labellers (estimate)", c["labellers"]["estimated_usd_lower_bound"])]


def _check_conditionals(result: dict[str, Any], whole: str, scope: str, rel: str, check: str,
                        crashes: bool = True) -> None:
    """Each conditional sentence is in `scope` when the JSON calls for it, and nowhere in `whole` otherwise.
    Without `crashes`, the crash caveat is left to the ordered check of both agreement files."""
    floor = result["consensus"]["class_floor_met"]
    crashed = bool(result.get("judge_crashes", {}).get("crashed"))
    caveat = next((c for c in result["caveats"] if c.startswith(CRASH_CAVEAT)), None)
    if crashed and caveat is None:
        raise CheckFailed(f"{check}: {AGREEMENT} records crashes but has no {CRASH_CAVEAT!r} caveat")
    sentences = [(FLOOR_NOT_MET, not (floor["pass"] and floor["fail"])),
                 (AGREEMENT_LOW, bool(result["labellers"]["agreement_low"]))]
    if crashes:
        sentences.append((caveat if crashed else CRASH_CAVEAT, crashed))
    for sentence, wanted in sentences:
        if wanted and sentence not in scope:
            raise CheckFailed(f"{check}: {rel} lacks {sentence!r}, which {AGREEMENT} calls for")
        if not wanted and sentence in whole:
            raise CheckFailed(f"{check}: {rel} says {sentence!r}, which {AGREEMENT} does not support")


def check_readme() -> None:
    """AC-24 over README.md and rubric/rubric.md. Returns None; raises CheckFailed on the first violation.
    Once the second freeze exists, the four-row rule of `check_readme_second()` replaces the three-row one."""
    result = _read_json(AGREEMENT, "readme")
    readme = _read_text(README, "readme")
    section = _section(readme, VALIDATION_HEADING)
    if section is None:
        raise CheckFailed(f"readme: {README} has no {VALIDATION_HEADING!r} section")
    for phrase in README_PHRASES:
        if phrase not in section:
            raise CheckFailed(f"readme: the judge-validation section lacks {phrase!r}")
    second = path(FREEZE_2).exists()
    _check_conditionals(result, readme, section, README, "readme", crashes=not second)
    if FUTURE_HEADING in readme.splitlines():
        raise CheckFailed(f"readme: {README} still has {FUTURE_HEADING!r}")
    if second:
        check_readme_second(result, readme, section)
        return

    row = heldout_row(result)
    rows = _table_rows(section)
    if len(rows) != 3:
        raise CheckFailed(f"readme: the validation table has {len(rows)} rows, not 3")
    if row not in rows:
        raise CheckFailed(f"readme: no validation table row equals {AGREEMENT}: {row}")
    if sum("in-sample" in r for r in rows if r != row) != 2:
        raise CheckFailed("readme: the validation table's other two rows are not the in-sample rows")
    if row not in _read_text(RUBRIC_MD, "readme").splitlines():
        raise CheckFailed(f"readme: no {RUBRIC_MD} row equals {AGREEMENT}: {row}")

    cost = _section(readme, COST_HEADING)
    if cost is None:
        raise CheckFailed(f"readme: {README} has no {COST_HEADING!r} section")
    for name, usd in _costs(result):
        if "%.2f" % usd not in cost:
            raise CheckFailed(f"readme: the cost section lacks the {name} cost {'%.2f' % usd}")


PRE_FIX_NOTE = "The in-sample rows and the first out-of-sample row ran on `rubric/judge.py` before the parse fix."
FOURTH_ROW = "The fourth row is the same 32 pairs, re-scored once"
README_EVIDENCE_LINK = "(docs/evidence/step-6-judge-heldout.md)"
RUBRIC_POINTER = "The fourth row is the same 32 pairs, re-scored once after a parse fix; see"
RUBRIC_POINTER_LINK = "(../docs/evidence/step-6-judge-heldout.md)"
README_STALE_END = "judge cannot read, so the call's one pair counts as a judge error."
README_QUALIFIER = "(The judge as frozen at {first12}; see the fourth row.)"
RESCORE_COST_ROW = "| held-out judge, re-score (judge sha {new12})"


def _flat(text: str) -> str:
    """`text` with every run of whitespace one space, so a sentence wrapped over lines still matches."""
    return " ".join(text.split())


def _paragraph(lines: list[str], i: int) -> tuple[int, int]:
    """(first, last) line index of the paragraph holding line `i`: the run of non-blank lines around it."""
    first, last = i, i
    while first > 0 and lines[first - 1].strip():
        first -= 1
    while last + 1 < len(lines) and lines[last + 1].strip():
        last += 1
    return first, last


def _own_paragraph(lines: list[str], i: int) -> bool:
    return _paragraph(lines, i) == (i, i)


def _kept_lines(rel: str, base: str, now: str, check: str) -> None:
    """Every line of `rel` at `base` is still there, unchanged and in order: the branch only adds lines."""
    then = _committed_text(base, rel, check).splitlines()
    lines, j = now.splitlines(), 0
    for n, line in enumerate(then, start=1):
        while j < len(lines) and lines[j] != line:
            j += 1
        if j == len(lines):
            raise CheckFailed(f"{check}: {rel} line {n} at {base[:12]} is edited or gone: {line!r}")
        j += 1


def _qualified(rel: str, now: str, block: list[str], qualifier: str, check: str) -> None:
    """The lines `block` stand unchanged and consecutive in `now`, and the next line is `qualifier`."""
    lines = now.splitlines()
    for i in range(len(lines) - len(block) + 1):
        if lines[i:i + len(block)] == block:
            if i + len(block) < len(lines) and lines[i + len(block)] == qualifier:
                return
            raise CheckFailed(f"{check}: {rel} has the passage ending {block[-1]!r} without {qualifier!r} "
                              f"as the next line")
    raise CheckFailed(f"{check}: {rel} no longer has the passage ending {block[-1]!r} unchanged")


def _first_paragraph(rel: str, test, check: str, through: bool = False) -> list[str]:
    """The paragraph of `rel` at FIRST_MERGE holding the first line `test` accepts; with `through`,
    only up to that line."""
    then = _committed_text(FIRST_MERGE, rel, check).splitlines()
    i = next((n for n, line in enumerate(then) if test(line)), None)
    if i is None:
        raise CheckFailed(f"{check}: {rel} at FIRST_MERGE {FIRST_MERGE[:12]} has no paragraph to qualify")
    first, last = _paragraph(then, i)
    return then[first:(i if through else last) + 1]


def _usd_in(usd: str, line: str) -> bool:
    """Whether `line` holds the amount `$<usd>` as a whole figure."""
    return re.search(rf"\${re.escape(usd)}(?![0-9])", line) is not None


def _rows_above(lines: list[str], i: int) -> list[str]:
    """The table lines above line `i`, from the table's header down."""
    first = i
    while first > 0 and lines[first - 1].startswith("|"):
        first -= 1
    return lines[first:i]


def _crash_lines(results: list[dict[str, Any]]) -> list[str]:
    """The `judge crashed on` caveats the agreement files call for, one per file, in file order."""
    out = []
    for r in results:
        if r.get("judge_crashes", {}).get("crashed"):
            out.append(next(c for c in r["caveats"] if c.startswith(CRASH_CAVEAT)))
    return out


def check_readme_second(result: dict[str, Any], readme: str, section: str) -> None:
    """The README and rubric.md once the second figure exists: four rows, the first three as merged
    with the first figure; the fourth-row paragraph with the second agreement's caveats; one crash
    line per agreement file that calls for one; the re-score cost row; the pre-fix note; the dated
    qualifier; and in rubric.md the two out-of-sample rows together, the pointer and the note."""
    record = frozen(SECOND)
    second = _read_json(AGREEMENT_2, "readme")
    new12, first12 = second["judge"]["sha"][:12], result["judge"]["sha"][:12]
    row3, row4 = heldout_row(result), heldout_row(second, SECOND_STATUS)
    lines = readme.splitlines()

    rows = _table_rows(section)
    if len(rows) != 4:
        raise CheckFailed(f"readme: the validation table has {len(rows)} rows, not 4")
    then = _table_rows(_section(_committed_text(FIRST_MERGE, README, "readme"), VALIDATION_HEADING) or "")
    if rows[:3] != then[:3] or len(then) != 3:
        raise CheckFailed(f"readme: the validation table's first three rows are not as merged in FIRST_MERGE "
                          f"{FIRST_MERGE[:12]}")
    if rows[2] != row3:
        raise CheckFailed(f"readme: the third validation table row does not equal {AGREEMENT}: {row3}")
    if rows[3] != row4:
        raise CheckFailed(f"readme: the fourth validation table row does not equal {AGREEMENT_2}: {row4}")

    starts = [i for i, line in enumerate(lines) if line.startswith(FOURTH_ROW)]
    if len(starts) != 1:
        raise CheckFailed(f"readme: {README} has {len(starts)} paragraphs starting {FOURTH_ROW!r}, not 1")
    first, last = _paragraph(lines, starts[0])
    paragraph = _flat("\n".join(lines[first:last + 1]))
    for sentence in rescore_caveats(second["rescore"], second["judge"]["sha"]):
        if _flat(sentence) not in paragraph:
            raise CheckFailed(f"readme: the fourth-row paragraph lacks {sentence!r}")
    if README_EVIDENCE_LINK not in paragraph:
        raise CheckFailed(f"readme: the fourth-row paragraph lacks the link {README_EVIDENCE_LINK}")

    wanted = _crash_lines([result, second])
    found = [line for line in lines if line.startswith(CRASH_CAVEAT)]
    if found != wanted:
        raise CheckFailed(f"readme: the {CRASH_CAVEAT!r} lines are {len(found)}, not the {len(wanted)} the "
                          f"agreement files call for, in order and verbatim")

    cost = _section(readme, COST_HEADING) or ""
    usd = "%.2f" % second["cost"]["judge_usd"]
    prefix = RESCORE_COST_ROW.format(new12=new12)
    if not any(line.startswith(prefix) and _usd_in(usd, line) for line in cost.splitlines()):
        raise CheckFailed(f"readme: the cost section has no row starting {prefix!r} with ${usd}")

    notes = [i for i, line in enumerate(lines) if line == PRE_FIX_NOTE]
    if len(notes) != 1:
        raise CheckFailed(f"readme: {README} has the pre-fix note {len(notes)} times, not once")
    after = max([lines.index(rows[3])] + [i for i, line in enumerate(lines) if line.startswith(CRASH_CAVEAT)])
    if notes[0] < after or not _own_paragraph(lines, notes[0]):
        raise CheckFailed(f"readme: the pre-fix note is not its own paragraph below the table and its "
                          f"{CRASH_CAVEAT!r} lines")

    block = _first_paragraph(README, lambda line: line.endswith(README_STALE_END), "readme", through=True)
    _qualified(README, readme, block, README_QUALIFIER.format(first12=first12), "readme")
    _kept_lines(README, record["branch_base"], readme, "readme")

    rubric = _read_text(RUBRIC_MD, "readme")
    r_lines = rubric.splitlines()
    pairs = [i for i in range(len(r_lines) - 1) if r_lines[i] == row3 and r_lines[i + 1] == row4]
    if len(pairs) != 1:
        raise CheckFailed(f"readme: {RUBRIC_MD} does not have the two out-of-sample rows as consecutive lines")
    then = _committed_text(FIRST_MERGE, RUBRIC_MD, "readme").splitlines()
    if row3 not in then or _rows_above(r_lines, pairs[0]) != _rows_above(then, then.index(row3)):
        raise CheckFailed(f"readme: {RUBRIC_MD} has changed above its out-of-sample rows since FIRST_MERGE "
                          f"{FIRST_MERGE[:12]}")
    pointers = [line for line in r_lines if line.startswith(RUBRIC_POINTER)]
    if len(pointers) != 1:
        raise CheckFailed(f"readme: {RUBRIC_MD} has {len(pointers)} lines starting {RUBRIC_POINTER!r}, not 1")
    if RUBRIC_POINTER_LINK not in pointers[0]:
        raise CheckFailed(f"readme: the {RUBRIC_MD} pointer does not link {RUBRIC_POINTER_LINK}")
    if not _own_paragraph(r_lines, r_lines.index(pointers[0])):
        raise CheckFailed(f"readme: the {RUBRIC_MD} pointer is not its own paragraph")
    if r_lines.count(PRE_FIX_NOTE) != 1:
        raise CheckFailed(f"readme: {RUBRIC_MD} has the pre-fix note {r_lines.count(PRE_FIX_NOTE)} times, not once")
    _kept_lines(RUBRIC_MD, record["branch_base"], rubric, "readme")


def check_evidence() -> None:
    """AC-25's checked parts of the evidence file. Returns None; raises CheckFailed on the first violation.
    Once the second freeze exists, `check_evidence_second()` runs too."""
    result = _read_json(AGREEMENT, "evidence")
    text = _read_text(EVIDENCE, "evidence")
    if evidence_table(result) not in text:
        raise CheckFailed(f"evidence: {EVIDENCE} has no result table equal to {AGREEMENT}")
    second = path(FREEZE_2).exists()
    _check_conditionals(result, text, text, EVIDENCE, "evidence", crashes=not second)
    if MODEL_DECLARED not in text:
        raise CheckFailed(f"evidence: {EVIDENCE} lacks {MODEL_DECLARED!r}")
    if SCORE_NO_CRASH_PATH not in text:
        raise CheckFailed(f"evidence: {EVIDENCE} lacks {SCORE_NO_CRASH_PATH!r}")
    for name, usd in _costs(result):
        if "%.2f" % usd not in text:
            raise CheckFailed(f"evidence: {EVIDENCE} lacks the {name} cost {'%.2f' % usd}")
    if second:
        check_evidence_second(result, text)


RESULT_HEADING = "## The result"
RESCORE_HEADING = "## The re-score under judge sha {new12}"
DEVIATIONS_HEADING = "## Deviations"
EVIDENCE_STALE_START = "`git diff <freeze>..HEAD -- rubric/judge.py eval/provider.py` is empty"
EVIDENCE_QUALIFIER = ("(Through the parent of the parse-fix commit `{fix12}`; since 2026-12-09 the judge-unchanged "
                      "check runs from `{first7}` to that commit, see Deviations.)")
SINCE_THE_FIX = ("Since the parse fix (judge sha {new12}), a verdicts string that decodes to a list of objects is "
                 "read; a string that does not, like h-025's captured reply, still stops a scoring run.")
REFUSAL_START = "Re-scoring is refused:"
EXCEPTION_START = "Exception, ruled 2026-12-09:"
EXCEPTION_PHRASES = ("efe8ab02", "the same set seen twice, weaker than a fresh set",
                     "does not satisfy the principle of the sentence above")
DISCLOSURES = (
    "list replies are read exactly as before",
    "scripts/score.py and scripts/validate_judge.py stop on a reply whose verdicts is a string",
    "a narrow, disclosed exception to the judge-heldout non-goal, ruled by gate-keeper efe8ab02 on 2026-12-09",
    "the parse fix would not have parsed h-025's captured reply, which is not valid JSON, and the first reply "
    "was never captured",
)
CAPTURE_LINE = ("`tool_input` on the second judge log's rows is captured by a profile hook in "
                "`rubric/validation/heldout.py`; `rubric/judge.py` contains no capture code")
PROVIDER_ERRORS_LINE = re.compile(r"provider-error invocations in the re-score: [0-9]+")
DEVIATION_PHRASES = ("FIRST_BASE..FIRST_TIP", "FIRST_FREEZE_COMMIT..fix^", "FIRST_MERGE..HEAD",
                     "runs: nothing was added under runs/", "well-formed to a malformed string", "current_sha_matches")


def rescore_table(first: dict[str, Any], second: dict[str, Any]) -> str:
    """The evidence doc's side-by-side table of the two scorings, from their agreement files."""
    lines = ["| scoring | judge sha | calls | crashes | agreement | sensitivity | specificity | USD |",
             "|---|---|---|---|---|---|---|---|"]
    for name, r in (("first, as measured", first), ("second, re-scored once", second)):
        c, jc = r["judge_vs"]["consensus"], r["judge_crashes"]
        lines.append(f"| {name} | {r['judge']['sha'][:12]} | {jc['calls']} | {jc['crashed']} "
                     f"| {_cell(c['agreement'])} | {_cell(c['sensitivity'])} | {_cell(c['specificity'])} "
                     f"| ${'%.2f' % r['cost']['judge_usd']} |")
    return "\n".join(lines) + "\n"


def pairs_changed_table(result: dict[str, Any]) -> str:
    """The evidence doc's table of the pairs whose verdict differs between the two scorings."""
    def verdict(v: dict[str, Any]) -> str:
        return "judge error" if v["judge_error"] else ("pass" if v["passed"] else "fail")

    lines = ["| pair | criterion | first | second | consensus | attribution | read via parse fix |",
             "|---|---|---|---|---|---|---|"]
    for x in result["rescore"]["pairs_changed"]:
        lines.append(f"| {x['pair_id']} | `{x['criterion']}` | {verdict(x['first'])} | {verdict(x['second'])} "
                     f"| {({True: 'pass', False: 'fail'}).get(x['consensus'], 'tie')} | {x['attribution']} "
                     f"| {'yes' if x['read_via_parse_fix'] else 'no'} |")
    return "\n".join(lines) + "\n"


def _next_text(lines: list[str], i: int) -> int | None:
    """The index of the first non-blank line after line `i`, or None."""
    return next((n for n in range(i + 1, len(lines)) if lines[n].strip()), None)


def check_evidence_second(result: dict[str, Any], text: str) -> None:
    """The evidence doc once the second figure exists: "## The result" as merged, the re-score section
    right after it, the crash caveats where they belong, the qualified passages, the cost row and the
    Deviations entries, with every existing line kept."""
    record = frozen(SECOND)
    second = _read_json(AGREEMENT_2, "evidence")
    new12 = second["judge"]["sha"][:12]
    lines = text.splitlines()

    then = _committed_text(FIRST_MERGE, EVIDENCE, "evidence")
    result_now = _section(text, RESULT_HEADING)
    if result_now is None or result_now != _section(then, RESULT_HEADING):
        raise CheckFailed(f"evidence: {RESULT_HEADING!r} is not byte-identical to FIRST_MERGE {FIRST_MERGE[:12]}")
    heading = RESCORE_HEADING.format(new12=new12)
    after = next((line for line in lines[lines.index(RESULT_HEADING) + 1:] if line.startswith("## ")), None)
    if after != heading:
        raise CheckFailed(f"evidence: the section after {RESULT_HEADING!r} is {after!r}, not {heading!r}")
    section = _section(text, heading)
    flat = _flat(section)
    for name, part in (("side-by-side table", rescore_table(result, second)),
                       (f"result table of {AGREEMENT_2}", evidence_table(second)),
                       ("pairs_changed table", pairs_changed_table(second))):
        if part not in section + "\n":
            raise CheckFailed(f"evidence: the re-score section has no {name} equal to the JSON")
    for sentence in rescore_caveats(second["rescore"], second["judge"]["sha"]):
        if _flat(sentence) not in flat:
            raise CheckFailed(f"evidence: the re-score section lacks {sentence!r}")

    wanted = [(h, c) for h, r in ((RESULT_HEADING, result), (heading, second)) for c in _crash_lines([r])]
    found, current = [], None
    for line in lines:
        if line.startswith("## "):
            current = line
        elif line.startswith(CRASH_CAVEAT):
            found.append((current, line))
    if found != wanted:
        raise CheckFailed(f"evidence: the {CRASH_CAVEAT!r} lines are not exactly the first agreement's in "
                          f"{RESULT_HEADING!r} and the second's in the re-score section")
    for c in read_crashes(SECOND):
        if c["crashed_at"] not in section or c["where"] not in section or \
                not all(i in section for i in c["pair_ids"]):
            raise CheckFailed(f"evidence: the re-score section lacks the second crash record of {c['crashed_at']}")

    figure = record["first_freeze"]["figure"]
    fix = record["fix_commit"]
    disclosures = [*DISCLOSURES, f"after {figure} was published in {FIRST_MERGE[:7]}",
                   f"the re-score was decided after {figure} was published and the labels were known",
                   fix, result["judge"]["sha"], second["judge"]["sha"], "%.2f" % second["cost"]["judge_usd"]]
    for d in disclosures:
        if _flat(d) not in flat:
            raise CheckFailed(f"evidence: the re-score section's disclosures lack {d!r}")
    fixed_on = _committed_at(fix).strftime("%Y-%m-%d")
    if not any(fix in line and fixed_on in line for line in section.splitlines()):
        raise CheckFailed(f"evidence: the re-score section's disclosures lack the fix commit {fix} with its "
                          f"committer date {fixed_on}")

    i = next((n for n, line in enumerate(lines) if line.startswith(SCORE_NO_CRASH_PATH)), None)
    since = SINCE_THE_FIX.format(new12=new12)
    j = None if i is None else _next_text(lines, i)
    if j is None or lines[j] != since:
        raise CheckFailed(f"evidence: {SCORE_NO_CRASH_PATH!r} is not followed by {since!r}")

    block = _first_paragraph(EVIDENCE, lambda line: line.startswith(EVIDENCE_STALE_START), "evidence")
    _qualified(EVIDENCE, text, block,
               EVIDENCE_QUALIFIER.format(fix12=fix[:12], first7=FIRST_FREEZE_COMMIT[:7]), "evidence")

    block = _first_paragraph(EVIDENCE, lambda line: line.startswith(REFUSAL_START), "evidence")
    at = next((n for n in range(len(lines) - len(block) + 1) if lines[n:n + len(block)] == block), None)
    if at is None:
        raise CheckFailed(f"evidence: {EVIDENCE} no longer has the paragraph starting {REFUSAL_START!r} unchanged")
    j = _next_text(lines, at + len(block) - 1)
    if j is None or not lines[j].startswith(EXCEPTION_START):
        raise CheckFailed(f"evidence: the paragraph starting {REFUSAL_START!r} is not followed by one starting "
                          f"{EXCEPTION_START!r}")
    first, last = _paragraph(lines, j)
    exception = _flat("\n".join(lines[first:last + 1]))
    for phrase in EXCEPTION_PHRASES:
        if phrase not in exception:
            raise CheckFailed(f"evidence: the {EXCEPTION_START!r} paragraph lacks {phrase!r}")

    cost = _section(text, COST_HEADING) or ""
    usd = "%.2f" % second["cost"]["judge_usd"]
    prefix = RESCORE_COST_ROW.format(new12=new12)
    if not any(line.startswith(prefix) and _usd_in(usd, line) for line in cost.splitlines()):
        raise CheckFailed(f"evidence: the cost section has no row starting {prefix!r} with ${usd}")

    deviations = _section(text, DEVIATIONS_HEADING)
    if deviations is None:
        raise CheckFailed(f"evidence: {EVIDENCE} has no {DEVIATIONS_HEADING!r} section")
    entries = [line.strip().removeprefix("- ") for line in deviations.splitlines()]
    for phrase in DEVIATION_PHRASES:
        if phrase not in _flat(deviations):
            raise CheckFailed(f"evidence: the Deviations section lacks {phrase!r}")
    if CAPTURE_LINE not in entries:
        raise CheckFailed(f"evidence: the Deviations section has no line {CAPTURE_LINE!r}")
    if not any(PROVIDER_ERRORS_LINE.fullmatch(e) for e in entries):
        raise CheckFailed("evidence: the Deviations section has no line 'provider-error invocations in the "
                          "re-score: <e>'")
    _kept_lines(EVIDENCE, record["branch_base"], text, "evidence")


WORDING_SCOPE = r"\d+/32|b0ad73508a41|{new12}|\bfigure|\brow\b|held-out pairs|held-out set|\bthe set\b"
WORDING_ALLOWED = ("weaker than a fresh set", "needs a new held-out set")
WORDING_FORBIDDEN = ("corrected", "fixed", "revised", "updated", "replacing", "true figure", "conservative",
                     "understated", "should have been", "fresh set", "new set", "new held-out set",
                     "fresh held-out set", "not the parse fix", "not to the parse fix")


def wording_scan(diff_text: str, new12: str) -> list[str]:
    """The added lines of a `git diff -U0` that name a figure, row, sha or set and call it corrected,
    fixed, new and the like (AC-19). Empty when the wording is clean."""
    scope = re.compile(WORDING_SCOPE.replace("{new12}", re.escape(new12)), re.I)
    forbidden = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in WORDING_FORBIDDEN) + r")\b", re.I)
    allowed = re.compile("|".join(re.escape(w) for w in WORDING_ALLOWED), re.I)
    hits = []
    for line in diff_text.splitlines():
        if not line.startswith("+") or line.startswith("+++"):
            continue
        added = line[1:]
        if scope.search(added) and forbidden.search(allowed.sub(" ", added)):
            hits.append(added)
    return hits


def check_judge_crashes_json(which: Freeze = FIRST) -> None:
    """`which`'s agreement file's `judge_crashes` equals its recomputation from the logs and labels."""
    recorded = _read_json(which.agreement, "judge_crashes").get("judge_crashes")
    try:
        recomputed = crash_figures(*agreement_inputs(which))
    except Refused as exc:
        raise CheckFailed(f"judge_crashes: {exc}") from exc
    if recorded != recomputed:
        raise CheckFailed(f"judge_crashes: {which.agreement} judge_crashes differs from its recomputation from the logs")


def _first_difference(stored: Any, fresh: Any, at: str) -> str | None:
    """The dotted path of the first place `stored` and `fresh` differ, or None."""
    if isinstance(stored, dict) and isinstance(fresh, dict):
        for key in sorted(set(stored) | set(fresh), key=str):
            if key not in stored or key not in fresh:
                return f"{at}.{key}"
            found = _first_difference(stored[key], fresh[key], f"{at}.{key}")
            if found:
                return found
        return None
    if isinstance(stored, list) and isinstance(fresh, list) and len(stored) == len(fresh):
        for i, (s, f) in enumerate(zip(stored, fresh)):
            found = _first_difference(s, f, f"{at}[{i}]")
            if found:
                return found
        return None
    return None if stored == fresh else at


def check_figures_json(which: Freeze = FIRST) -> None:
    """Every stored figure of `which`'s agreement file (all but `computed_at`) equals its
    recomputation from the committed set, labels, judge logs, audits and build record. The first
    freeze's `current_sha_matches` is recomputed at `<fix^>`, the last commit its judge ran on."""
    rel = which.agreement
    stored = _read_json(rel, "figures")
    try:
        record = frozen(which)
        current = judge_sha_at(fix_parent(), record) if which is FIRST else None
        fresh = json.loads(json.dumps(agreement_result(record, which, current)))
    except Refused as exc:
        raise CheckFailed(f"figures: {exc}") from exc
    for key in sorted(set(stored) | set(fresh)):
        if key == "computed_at":
            continue
        if key not in stored or key not in fresh:
            raise CheckFailed(f"figures: {rel} key {key} is {'missing' if key not in stored else 'not in Format'}")
        found = _first_difference(stored[key], fresh[key], key)
        if found:
            raise CheckFailed(f"figures: {rel} {found} differs from its recomputation from the committed files")


# --- verify: the second freeze --------------------------------------------------------------------

SECOND_KEYS = ("freeze", "judge_sha", "judge_model", "files", "source", "frozen_at", "base_commit", "branch_base",
               "first_freeze", "fix_commit", "fix_parent_sha", "ruling", "statement", "planned",
               "in_sample_no_verdict", "no_verdict_ruling")


def check_freezes() -> dict[str, Any]:
    """Step 9: exactly the two freeze files, the second added once and never touched again, with
    every field as `freeze --second` writes it. Returns the second record."""
    files = freeze_files()
    if files != sorted([FREEZE, FREEZE_2]):
        extra = next((f for f in files if f not in (FREEZE, FREEZE_2)), FREEZE_2)
        raise CheckFailed(f"freezes: {extra} {'exists' if extra in files else 'is missing'}; there are exactly "
                          f"two freeze files, {FREEZE} and {FREEZE_2}")
    touched = _log(FREEZE_2)
    if len(touched) != 1 or _log(FREEZE_2, added=True) != touched:
        raise CheckFailed(f"freezes: {FREEZE_2} is touched by {len(touched)} commits, not only the one adding it")
    held = _names("show", "--name-only", "--format=", touched[0])
    if held != [FREEZE_2]:
        others = ", ".join(p for p in held if p != FREEZE_2)
        raise CheckFailed(f"freezes: the commit adding {FREEZE_2} also holds {others}; it is committed alone")
    record, first = frozen(SECOND), frozen(FIRST)
    agreed = _read_json(AGREEMENT, "freezes")["judge_vs"]["consensus"]["agreement"]
    expected = {
        "freeze": 2, "judge_model": FROZEN_MODEL, "files": first["files"], "source": first["source"],
        "base_commit": _git("rev-parse", f"{touched[0]}^").stdout.strip(),
        "first_freeze": {"path": FREEZE, "commit": FIRST_FREEZE_COMMIT, "judge_sha": first["judge_sha"],
                         "agreement": AGREEMENT, "published_in": FIRST_MERGE,
                         "figure": f"{agreed['k']}/{agreed['n']}"},
        "ruling": SECOND_RULING, "statement": STATEMENT,
        "planned": {"calls": len(needed_calls()), "usd": PLANNED_USD},
        "in_sample_no_verdict": first["in_sample_no_verdict"], "no_verdict_ruling": first["no_verdict_ruling"],
    }
    if sorted(record) != sorted(SECOND_KEYS):
        raise CheckFailed(f"freezes: {FREEZE_2} keys are {sorted(record)}, not the Format's")
    for key, value in expected.items():
        if record[key] != value:
            raise CheckFailed(f"freezes: {FREEZE_2} {key} is {record[key]!r}, not {value!r}")
    try:
        _when(record["frozen_at"])
    except (TypeError, ValueError) as exc:
        raise CheckFailed(f"freezes: {FREEZE_2} frozen_at {record['frozen_at']!r} is not a UTC time") from exc
    if _commit(str(record["branch_base"])) != record["branch_base"]:
        raise CheckFailed(f"freezes: {FREEZE_2} branch_base {record['branch_base']!r} is not a commit")
    return record


def check_parse_fix(record: dict[str, Any]) -> None:
    """Step 10: the fix commit the second freeze names is the one fix commit, and it is confined."""
    fix = fix_commit()
    if fix != record["fix_commit"]:
        raise CheckFailed(f"parse fix: {FREEZE_2} names fix commit {record['fix_commit']}, not {fix}")
    check_parse_fix_only()


def check_second_judge(record: dict[str, Any]) -> None:
    """Step 11: the second sha holds at the freeze-2 commit and at HEAD, no judge file changed since,
    and the fix's parent is still the first judge."""
    f2 = resolve(FREEZE_2)
    at, current = judge_sha_at(f2, record), judge_sha()
    if not at == current == record["judge_sha"]:
        raise CheckFailed(f"second judge: judge sha {current} at HEAD, {at} at the freeze-2 commit {f2[:12]}, "
                          f"recorded {record['judge_sha']}")
    if _git("diff", "--quiet", f2, "HEAD", "--", JUDGE_PY, "eval/provider.py", check=False).returncode != 0:
        raise CheckFailed(f"second judge: rubric/judge.py or eval/provider.py changed after the freeze-2 commit {f2[:12]}")
    first = frozen(FIRST)["judge_sha"]
    if record["fix_parent_sha"] != first:
        raise CheckFailed(f"second judge: {FREEZE_2} fix_parent_sha {record['fix_parent_sha']} is not the first sha {first}")


def _committed_at(commit: str) -> datetime:
    return datetime.fromtimestamp(int(_git("show", "-s", "--format=%ct", commit).stdout.strip()), timezone.utc)


def check_order(record: dict[str, Any]) -> None:
    """Step 12: first merge, fix, second freeze, second judge log, second agreement, each an ancestor
    of the next as far as they exist; every second call after the freeze; `branch_base` between the
    first merge and the second freeze."""
    f2 = resolve(FREEZE_2)
    chain = [("FIRST_MERGE", FIRST_MERGE), ("the fix commit", record["fix_commit"]), ("the freeze-2 commit", f2)]
    logged = _log(JUDGE_LOG_2)
    if logged:
        chain.append((f"the first commit touching {JUDGE_LOG_2}", logged[0]))
        if path(AGREEMENT_2).exists() or _log(AGREEMENT_2):
            try:
                chain.append((f"the commit adding {AGREEMENT_2}", resolve(AGREEMENT_2)))
            except CheckFailed as exc:
                raise CheckFailed(f"order: {exc}") from exc
    for (a_name, a), (b_name, b) in zip(chain, chain[1:]):
        if not _ancestor(a, b):
            raise CheckFailed(f"order: {a_name} {a[:12]} is not an ancestor of {b_name} {b[:12]}")
    after = max(_committed_at(f2), _when(record["frozen_at"]))
    for name, items, stamp in ((JUDGE_LOG_2, read_judge_log(SECOND), "scored_at"),
                               (CRASHES_2, read_crashes(SECOND), "crashed_at")):
        for item in items:
            if _when(item[stamp]) <= after:
                raise CheckFailed(f"order: {name} {item['run']} {item['batch']} {stamp} {item[stamp]} is not after "
                                  f"the second freeze ({after.strftime(TS_FORMAT)})")
    base = record["branch_base"]
    if not _ancestor(FIRST_MERGE, base) or not _ancestor(base, f2):
        raise CheckFailed(f"order: branch_base {base[:12]} is not between FIRST_MERGE {FIRST_MERGE[:12]} and the "
                          f"freeze-2 commit {f2[:12]}")


def check_second_logs(record: dict[str, Any]) -> None:
    """Step 13: the second judge log covers the set once by the second sha, and every stored reply
    re-reads to its row's verdicts; the crash rules hold with no backfilled record."""
    sha = record["judge_sha"]
    if not path(JUDGE_LOG_2).exists():
        raise CheckFailed(f"second logs: {JUDGE_LOG_2} does not exist; the second scoring has not run")
    rows, crashes = read_judge_log(SECOND), read_crashes(SECOND)
    for name, items in ((JUDGE_LOG_2, rows), (CRASHES_2, crashes)):
        for item in items:
            if item.get("judge_sha") != sha:
                raise CheckFailed(f"second logs: {name} {item['run']} {item['batch']} has judge sha "
                                  f"{item.get('judge_sha')}, not the second {sha}")
    wanted = needed_calls()
    keys = [(r["run"], r["batch"]) for r in rows]
    if sorted(keys) != sorted(wanted):
        missing = sorted(set(wanted) - set(keys))
        what = f"has no row for {missing[0][0]} {missing[0][1]}" if missing else "has a row the set does not need, or two"
        raise CheckFailed(f"second logs: {JUDGE_LOG_2} {what}")
    pairs = [v["pair_id"] for r in rows for v in r["verdicts"]]
    expected = sorted(r["pair_id"] for rs in wanted.values() for r in rs)
    if sorted(pairs) != expected:
        raise CheckFailed(f"second logs: {JUDGE_LOG_2} does not judge each pair of the set once")
    for row in rows:
        at = f"second logs: {row['run']} {row['batch']}"
        stored = row.get("tool_input", "absent")
        if row.get("crashed"):
            if stored is not None:
                raise CheckFailed(f"{at} is a crashed row with a tool_input")
            continue
        if not isinstance(stored, list):
            raise CheckFailed(f"{at} has no stored tool_input")
        shapes = [verdicts_shape(x) if isinstance(x, dict) else "other" for x in stored]
        bad = next((x for x in shapes if x in ("bad_string", "other")), None)
        if bad:
            raise CheckFailed(f"{at} stores a {bad!r} verdicts shape on a row that is not crashed")
        try:
            read = reread_verdicts(stored, row["batch"])
        except ValueError as exc:
            raise CheckFailed(f"{at} stores a reply judge() does not read: {exc}") from exc
        for v in row["verdicts"]:
            want = read.get(v["criterion"])
            if want != {"passed": v["passed"], "judge_error": v["judge_error"]}:
                raise CheckFailed(f"{at} {v['pair_id']} reads passed={v['passed']} judge_error={v['judge_error']}, "
                                  f"but its stored tool_input gives {want}")
    try:
        check_crashes(SECOND)
        check_scored_after_labels(SECOND)
    except CheckFailed as exc:
        raise CheckFailed(f"second logs: {exc}") from exc


def check_second_agreement() -> None:
    """Step 14: the second agreement, its rescore block included, equals its recomputation from the
    second logs' stored replies."""
    try:
        check_judge_crashes_json(SECOND)
        check_figures_json(SECOND)
    except CheckFailed as exc:
        raise CheckFailed(f"second agreement: {exc}") from exc


SECOND_FILES = (FREEZE_2, JUDGE_LOG_2, CRASHES_2, AGREEMENT_2)


def check_second_records() -> None:
    """Step 15: once the second figure exists, its records are history: one commit adds the
    agreement, nothing touches the four second-freeze files after it, and before it each commit to
    a second log only appended."""
    try:
        a2 = resolve(AGREEMENT_2)
    except CheckFailed as exc:
        raise CheckFailed(f"second records: {exc}") from exc
    later = _git("log", "--reverse", "--format=%H", f"{a2}..HEAD", "--", *SECOND_FILES).stdout.split()
    if later:
        raise CheckFailed(f"second records: commit {later[0][:12]} touches a second-freeze record after the "
                          f"agreement commit {a2[:12]}")
    for rel in (JUDGE_LOG_2, CRASHES_2):
        before = b""
        for c in _log(rel):
            data = _git_bytes("show", f"{c}:{rel}")
            if data is None or not data.startswith(before):
                raise CheckFailed(f"second records: commit {c[:12]} rewrites {rel} instead of appending to it")
            before = data


SECOND_ALLOWED_PATHS = (
    re.compile(r"rubric/judge\.py|rubric/validation/heldout\.py|scripts/heldout\.py"),
    re.compile(r"tests/test_heldout_[^/]+\.py|tests/test_judge[^/]*\.py|tests/fixtures/heldout/.+"),
    re.compile("|".join(re.escape(f) for f in SECOND_FILES)),
    re.compile(r"README\.md|rubric/rubric\.md|docs/evidence/step-6-judge-heldout\.md"),
)


def second_tip() -> str:
    """`<tip2>`: the second parent of the first merge on HEAD's first-parent chain that brought the
    freeze-2 commit in, or HEAD before such a merge exists."""
    f2 = resolve(FREEZE_2)
    for m in _git("rev-list", "--reverse", "--first-parent", "--merges", "HEAD").stdout.split():
        if _ancestor(f2, f"{m}^2") and not _ancestor(f2, f"{m}^1"):
            return _git("rev-parse", f"{m}^2").stdout.strip()
    return head()


def check_branch_paths(record: dict[str, Any]) -> None:
    """Step 16: the judge-verdicts-string branch changed only its own paths, and nothing under runs/."""
    for p in _names("diff", "--name-only", f"{record['branch_base']}..{second_tip()}"):
        if not any(rx.fullmatch(p) for rx in SECOND_ALLOWED_PATHS):
            raise CheckFailed(f"branch paths: {p} is outside the second freeze's allowed path list")


def verify_second() -> None:
    """Steps 9-16, run when a freeze file other than the first exists."""
    record = check_freezes()
    check_parse_fix(record)
    check_second_judge(record)
    check_order(record)
    check_second_logs(record)
    check_second_agreement()
    check_second_records()
    check_branch_paths(record)


def verify() -> dict[str, Any]:
    """Every integrity and ordering check of AC-20, in order. Raises CheckFailed on the first violation."""
    base, freeze_c, build_c = check_commits()
    check_judge_unchanged()
    try:
        sha_gate()
        freeze_gate(FIRST, compare_sha=False)
    except Refused as exc:
        raise CheckFailed(f"gates: {exc}") from exc
    check_ancestry(freeze_c, build_c)
    check_no_change(build_c)
    check_set()
    check_blind()
    check_labels()
    check_label_timing()
    check_scored_after_labels()
    check_crashes()
    check_judge_crashes_json()
    check_figures_json()
    check_first_runs()
    check_first_paths()
    check_first_artifacts()
    check_home()
    check_scores()
    if freeze_files() != [FREEZE]:
        verify_second()
    check_readme()
    check_evidence()
    return {"ok": True, "base": base, "freeze_commit": freeze_c, "build_commit": build_c}
