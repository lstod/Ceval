#!/usr/bin/env python3
"""Apply the pre-registered pass rule to two arms of stored triage runs.

    scripts/decide.py decide --baseline baseline --variant regression --out decision.json
    scripts/decide.py decide --baseline pr-base --variant pr-head --ci --key KEY \\
        --sweep-status 0 --sweep-log sweep.log \\
        --expect-files-sha baseline=SHA --expect-files-sha variant=SHA \\
        --expect-prereg-tag-commit SHA --expect-prereg-blob SHA --out decision.json
    scripts/decide.py not-covered --files-sha SHA --key KEY --out decision.json \\
        --expect-prereg-tag-commit SHA --expect-prereg-blob SHA
    scripts/decide.py check-pin --head-pin .github/ceval-pin [--base-pin base-pin] --out decision.json
    scripts/decide.py prior --key KEY --dir prior/

The scorecard says how much a number moved. This says whether the move is one the rule
registered in eval/prereg.yaml, before any run, counts as a regression -- and its exit code is
the answer: 0 pass or not covered, 1 the rule fired, 2 the measurement cannot be trusted, 3 the
script could not run. Every non-zero code is red.

The rule is read from git, never from the working tree, and only once it is shown to be the
blob the annotated tag holds, the tag to be the same commit here and on origin, and that commit
to be an ancestor of what is running. A rule that a pull request could edit, or that could be
moved after its results were seen, would be a rule chosen by the results.

Runs are scored here, in-process, from their own directories. `scorecard/scores.jsonl` is
append-only and last-write-wins with no run identity in it, so counting from it would count
whatever was scored last under the same key; this never opens it, and writes the arm's scores
beside decision.json instead.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import scipy  # noqa: E402
import yaml  # noqa: E402
from scipy.stats import fisher_exact  # noqa: E402

from eval import config  # noqa: E402

PASS, FIRED, INTEGRITY, SETUP = 0, 1, 2, 3

PREREG_PATH = "eval/prereg.yaml"
RUN_FILES = ("run.json", "calls.json", "transcript.json", "legs.json", "sandbox.json", "system-prompt.md")
PIN_FIELDS = ("ceval_commit", "prereg_version", "prereg_tag", "prereg_tag_commit", "prereg_blob")
SHA1 = re.compile(r"[0-9a-f]{40}")

# The Ceval repository git is asked about. A module attribute so tests can point it at a
# scratch repository with a bare origin.
REPO = config.CEVAL_ROOT


def _files_sha_module():
    # Loaded by path: scripts/ is not a package, and skill_files_sha.py is the one definition of
    # which four files make up a prompt and how they hash.
    path = Path(__file__).resolve().parent / "skill_files_sha.py"
    spec = importlib.util.spec_from_file_location("skill_files_sha", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sfs = _files_sha_module()


class SetupError(Exception):
    pass


# -- git ----------------------------------------------------------------------------------


def git(repo: Path, *args: str) -> tuple[int, str]:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    return done.returncode, done.stdout.strip() if done.returncode == 0 else done.stderr.strip()


def git_bytes(repo: Path, *args: str) -> tuple[int, bytes]:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
    return done.returncode, done.stdout if done.returncode == 0 else done.stderr.strip()


def tag_for(version: Any) -> str:
    """Version 1 is `ceval-prereg`; version N >= 2 is `ceval-prereg-vN`."""
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise ValueError(f"prereg version {version!r} is not a positive integer")
    return "ceval-prereg" if version == 1 else f"ceval-prereg-v{version}"


def origin_tags(repo: Path) -> dict[str, str]:
    code, out = git(repo, "ls-remote", "--tags", "origin")
    if code != 0:
        raise RuntimeError(f"git ls-remote --tags origin failed: {out}")
    refs: dict[str, str] = {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        refs[ref] = sha
    return refs


def check_tag(repo: Path, tag: str, commit: str | None = None, blob: str | None = None) -> tuple[dict[str, Any], list[str]]:
    """An annotated tag, one commit locally and on origin, optionally the expected commit and blob.

    On origin an annotated tag is two lines: `refs/tags/<tag>` carries the tag object's sha and
    `refs/tags/<tag>^{}` the commit it points at. Comparing the unpeeled line with a commit
    would never match; comparing nothing would let a tag that exists only locally pass.
    """
    info: dict[str, Any] = {"tag": tag}
    failures: list[str] = []

    code, kind = git(repo, "cat-file", "-t", f"refs/tags/{tag}")
    if code != 0:
        return info, [f"tag {tag} is missing locally"]
    if kind != "tag":
        failures.append(f"tag {tag} is a lightweight tag ({kind}), not an annotated one")

    code, local = git(repo, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")
    if code != 0:
        return info, failures + [f"tag {tag} does not resolve to a commit locally: {local}"]
    info["tag_commit"] = local

    try:
        refs = origin_tags(repo)
    except RuntimeError as exc:
        return info, failures + [str(exc)]
    peeled_ref = f"refs/tags/{tag}^{{}}"
    info["origin_tag_object"] = refs.get(f"refs/tags/{tag}")
    info["origin_peeled"] = refs.get(peeled_ref)
    if f"refs/tags/{tag}" not in refs:
        failures.append(f"tag {tag} is missing on origin")
    elif peeled_ref not in refs:
        failures.append(f"origin has no {peeled_ref} line, so {tag} is not an annotated tag there")
    elif refs[peeled_ref] != local:
        failures.append(f"tag {tag} is {local} locally but {refs[peeled_ref]} on origin ({peeled_ref})")
    else:
        info["matched_on"] = peeled_ref

    code, tag_blob = git(repo, "rev-parse", "--verify", f"refs/tags/{tag}:{PREREG_PATH}")
    if code != 0:
        failures.append(f"tag {tag} holds no {PREREG_PATH}")
    else:
        info["blob"] = tag_blob

    if commit is not None and commit != local:
        failures.append(f"tag {tag} is commit {local}, but the pin expects {commit}")
    if blob is not None and info.get("blob") != blob:
        failures.append(f"tag {tag} holds prereg blob {info.get('blob')}, but the pin expects {blob}")

    code, date = git(repo, "for-each-ref", "--format=%(taggerdate:iso-strict)", f"refs/tags/{tag}")
    info["tagger_date"] = date if code == 0 and date else None
    return info, failures


@dataclass
class Prereg:
    rule: dict[str, Any] | None = None
    info: dict[str, Any] = field(default_factory=dict)
    failures: list[str] = field(default_factory=list)


def check_prereg(repo: Path, ref: str, expect_commit: str | None, expect_blob: str | None) -> Prereg:
    """`prereg_from_tag`, checks 1-6 of the spec, against `ref` of the Ceval repository."""
    out = Prereg()
    code, raw = git_bytes(repo, "show", f"{ref}:{PREREG_PATH}")
    if code != 0:
        out.failures.append(f"no {PREREG_PATH} at {ref}: {raw.decode(errors='replace')}")
        return out
    try:
        rule = yaml.safe_load(raw.decode("utf-8"))
        tag = tag_for(rule.get("version"))
    except Exception as exc:  # noqa: BLE001 - any unreadable rule is a failed check, not a crash
        out.failures.append(f"{PREREG_PATH} at {ref} is not a readable pre-registration: {exc}")
        return out
    out.rule = rule

    code, ref_commit = git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}")
    code_b, ref_blob = git(repo, "rev-parse", "--verify", f"{ref}:{PREREG_PATH}")
    out.info = {
        "version": rule["version"],
        "tag": tag,
        "tag_commit": None,
        "tagger_date": None,
        "ref_commit": ref_commit if code == 0 else None,
        "blob": ref_blob if code_b == 0 else None,
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    if rule.get("tag") != tag:
        out.failures.append(f"prereg says tag {rule.get('tag')!r} but version {rule['version']} means {tag}")

    info, failures = check_tag(repo, tag, expect_commit, expect_blob)
    out.failures += failures
    out.info["tag_commit"] = info.get("tag_commit")
    out.info["tagger_date"] = info.get("tagger_date")
    out.info["matched_on"] = info.get("matched_on")

    if info.get("blob") and out.info["blob"] and info["blob"] != out.info["blob"]:
        out.failures.append(f"{ref}:{PREREG_PATH} is blob {out.info['blob']}, but tag {tag} holds {info['blob']}")
    if info.get("tag_commit"):
        code, _ = git(repo, "merge-base", "--is-ancestor", info["tag_commit"], f"{ref}^{{commit}}")
        if code != 0:
            out.failures.append(f"tag {tag} commit {info['tag_commit']} is not an ancestor of {ref}")
    return out


# -- runs ---------------------------------------------------------------------------------


@dataclass
class Arm:
    role: str  # "baseline" or "variant"
    label: str
    meta: dict[int, dict[str, Any]] = field(default_factory=dict)
    prompt: dict[int, bytes] = field(default_factory=dict)
    run_sha: dict[int, str] = field(default_factory=dict)
    values: dict[int, dict[str, bool | None]] = field(default_factory=dict)
    rows: list[dict[str, Any]] = field(default_factory=list)
    missing: dict[int, list[str]] = field(default_factory=dict)
    errors: dict[int, str] = field(default_factory=dict)


def score_run(path: Path) -> tuple[dict[str, bool | None], list[dict[str, Any]]]:
    """One stored run through tier one, as {criterion: passed} and as score rows."""
    from rubric import deterministic  # noqa: PLC0415 - imports the BizData tree

    run, scores = deterministic.score(path)
    values = {s.criterion: s.passed for s in scores}
    rows = [
        {
            "variant": run.variant, "seed": run.seed, "mode": run.mode,
            "shape": run.meta.get("shape") or "fanout", "criterion": s.criterion, "tier": s.tier,
            "passed": s.passed, "detail": s.detail, "model": run.meta.get("model"),
            "provider": run.meta.get("provider"), "cost_usd": run.meta.get("cost_usd"),
        }
        for s in scores
    ]
    return values, rows


def load_arm(role: str, label: str, rule: dict[str, Any]) -> Arm:
    from eval.runner import run_dir  # noqa: PLC0415 - imports the BizData tree

    arm = Arm(role=role, label=label)
    for seed in rule["seeds"]:
        path = run_dir(label, rule["mode"], seed, rule["model"], rule["shape"])
        missing = [name for name in RUN_FILES if not (path / name).is_file()]
        if missing:
            arm.missing[seed] = missing
            continue
        raw = (path / "run.json").read_bytes()
        arm.run_sha[seed] = hashlib.sha256(raw).hexdigest()
        arm.meta[seed] = json.loads(raw)
        arm.prompt[seed] = (path / "system-prompt.md").read_bytes()
        try:
            values, rows = score_run(path)
        except Exception as exc:  # noqa: BLE001 - recorded as runs_scored, not raised
            arm.errors[seed] = f"{type(exc).__name__}: {exc}"
            continue
        arm.values[seed] = values
        arm.rows.extend(rows)
    return arm


def seed_list(seeds: list[int]) -> str:
    """9001..9015 for a run, 9001, 9003 for a gap."""
    seeds = sorted(seeds)
    parts: list[str] = []
    start = prev = None
    for s in seeds + [None]:
        if start is None:
            start = prev = s
        elif s is not None and s == prev + 1:
            prev = s
        else:
            parts.append(str(start) if start == prev else f"{start}..{prev}")
            start = prev = s
    return ", ".join(parts)


# -- integrity ----------------------------------------------------------------------------


def _entry(check: str, arm: str | None, failed: dict[int, str] | None = None, problem: str = "") -> dict[str, Any]:
    """One integrity result. `failed` is per seed; `problem` is a failure that belongs to the arm."""
    detail = problem or "; ".join(f"seed {seed}: {why}" for seed, why in sorted((failed or {}).items()))
    return {"check": check, "arm": arm, "ok": not detail, "detail": detail}


def _missing(arm: Arm) -> str:
    groups: dict[tuple[str, ...], list[int]] = {}
    for seed, names in arm.missing.items():
        groups.setdefault(tuple(names), []).append(seed)
    parts = []
    for names, seeds in groups.items():
        files = "" if len(names) == len(RUN_FILES) else f" ({', '.join(names)})"
        parts.append(f"{seed_list(seeds)}{files}")
    return "missing " + "; ".join(parts) if parts else ""


def check_runs_after_prereg(arms: list[Arm], tagger_date: str | None) -> list[dict[str, Any]]:
    out = []
    tagged = datetime.fromisoformat(tagger_date) if tagger_date else None
    for arm in arms:
        failed: dict[int, str] = {}
        for seed, meta in arm.meta.items():
            started = meta.get("started_at")
            if tagged is None:
                failed[seed] = "the pre-registration tag has no readable tagger date"
            elif not started:
                failed[seed] = "run.json has no started_at"
            else:
                try:
                    if not datetime.fromisoformat(started) > tagged:
                        failed[seed] = f"started {started}, not after the tag's {tagger_date}"
                except (ValueError, TypeError) as exc:
                    failed[seed] = f"started_at {started!r} is not a timezone-aware ISO time ({exc})"
        out.append(_entry("runs_after_prereg", arm.role, failed))
    return out


def check_runs(arms: list[Arm], rule: dict[str, Any]) -> list[dict[str, Any]]:
    from eval import skills  # noqa: PLC0415 - imports the BizData tree

    out = []
    for arm in arms:
        out.append(_entry("seeds_persisted", arm.role, problem=_missing(arm)))
        out.append(_entry("runs_scored", arm.role, dict(arm.errors)))
        out.append(_entry("model_matches", arm.role, {
            seed: f"model {meta.get('model')!r}, prereg {rule['model']!r}"
            for seed, meta in arm.meta.items() if meta.get("model") != rule["model"]
        }))
        # Runs stored before shape was recorded have no `shape` key; the runner, score.py and
        # the store all read a missing one as fanout. Any value that is written must match.
        out.append(_entry("mode_shape_match", arm.role, {
            seed: f"mode {meta.get('mode')!r} shape {meta.get('shape')!r}, prereg {rule['mode']!r} {rule['shape']!r}"
            for seed, meta in arm.meta.items()
            if meta.get("mode") != rule["mode"] or (meta.get("shape") or "fanout") != rule["shape"]
        }))
        shas = {hashlib.sha256(p).hexdigest() for p in arm.prompt.values()}
        out.append(_entry(
            "one_prompt_per_arm", arm.role,
            problem="" if len(shas) <= 1 else f"{len(shas)} different system prompts in one arm",
        ))
        expected = skills.system_prompt(arm.label).encode("utf-8")
        out.append(_entry("arm_prompt_matches", arm.role, {
            seed: f"system-prompt.md differs from system_prompt({arm.label!r}) rebuilt now"
            for seed, prompt in arm.prompt.items() if prompt != expected
        }))
    return out


def arm_files(label: str) -> dict[str, bytes]:
    """The four prompt files an arm's prompt is built from: its overlay where it has one, else BizData's."""
    overlay = config.VARIANTS_DIR / label
    files = {}
    for path in sfs.FILES:
        override = overlay / path[len(sfs.PREFIX):]
        files[path] = override.read_bytes() if override.is_file() else (config.BIZDATA_ROOT / path).read_bytes()
    return files


def check_arm_files(arms: list[Arm], expect: dict[str, str]) -> list[dict[str, Any]]:
    """Under --ci: the base arm is BizData's own files, the head arm an overlay of all four."""
    out = []
    for arm in arms:
        problems = []
        overlay = config.VARIANTS_DIR / arm.label
        want = expect.get(arm.role)
        if arm.role == "baseline":
            if overlay.exists():
                problems.append(f"the baseline arm {arm.label} has an overlay directory")
            bad = sorted(s for s, m in arm.meta.items() if m.get("overridden_skills") != [])
            if bad:
                problems.append(f"overridden_skills is not [] on seeds {seed_list(bad)}")
            try:
                got = sfs.files_sha(sfs.from_dir(config.BIZDATA_ROOT))
            except sfs.Missing as exc:
                got = None
                problems.append(str(exc))
        else:
            try:
                got = sfs.files_sha(sfs.from_dir(overlay))
            except sfs.Missing as exc:
                got = None
                problems.append(f"the overlay does not hold all four files: {exc}")
            full = [*[p[len(sfs.PREFIX):].split("/")[0] for p in sfs.FILES[:3]], sfs.FILES[3][len(sfs.PREFIX):]]
            bad = sorted(s for s, m in arm.meta.items() if m.get("overridden_skills") != full)
            if bad:
                problems.append(f"overridden_skills is not all four files on seeds {seed_list(bad)}")
        if got is not None and got != want:
            problems.append(f"files sha {got}, expected {want}")
        out.append(_entry("arm_files_match_expected", arm.role, problem="; ".join(problems)))
    return out


# -- statistics ---------------------------------------------------------------------------


def per_seed(arm: Arm, criteria: list[str], seeds: list[int]) -> dict[str, dict[str, Any]]:
    out = {}
    for seed in seeds:
        values = arm.values.get(seed, {})
        out[str(seed)] = {c: values.get(c, "absent") for c in criteria}
    return out


def count(criterion: str, base: dict[str, dict[str, Any]], var: dict[str, dict[str, Any]]) -> tuple[int, int, int, list[str]]:
    """(baseline passes, variant passes, n, uncounted seeds) under the registered counting rules."""
    b = v = n = 0
    uncounted = []
    for seed in base:
        bv, vv = base[seed][criterion], var[seed][criterion]
        if not (isinstance(bv, bool) or isinstance(vv, bool)):
            uncounted.append(seed)
            continue
        n += 1
        b += bv is True
        v += vv is True
    return b, v, n, uncounted


def fisher_greater(b: int, v: int, n: int) -> float:
    if n == 0:
        return 1.0
    return float(fisher_exact([[b, n - b], [v, n - v]], alternative="greater").pvalue)


def holm(guards: list[dict[str, Any]], family_alpha: float) -> None:
    """Step-down: reject the i-th smallest p while p < alpha / (m - i + 1), then stop."""
    m = len(guards)
    rejecting = True
    for rank, guard in enumerate(sorted(guards, key=lambda g: g["p"]), start=1):
        threshold = family_alpha / (m - rank + 1)
        guard["holm_rank"] = rank
        guard["holm_threshold"] = threshold
        rejecting = rejecting and guard["p"] < threshold
        guard["fired"] = rejecting


def statistics(rule: dict[str, Any], base: dict, var: dict) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    criterion = rule["deciding"]["criterion"]
    alpha = rule["deciding"]["alpha"]
    b, v, n, uncounted = count(criterion, base, var)
    p = fisher_greater(b, v, n)
    headline = {
        "criterion": criterion, "baseline": {"pass": b, "n": n}, "variant": {"pass": v, "n": n},
        "p": p, "alpha": alpha, "fired": p < alpha,
    }
    guards = []
    for name in rule["guards"]["criteria"]:
        gb, gv, gn, _ = count(name, base, var)
        guards.append({
            "criterion": name, "baseline": {"pass": gb, "n": gn}, "variant": {"pass": gv, "n": gn},
            "p": fisher_greater(gb, gv, gn), "holm_rank": None, "holm_threshold": None, "fired": False,
            "status": "tested" if gn else "untested",
        })
    holm(guards, rule["guards"]["family_alpha"])
    return headline, guards, uncounted


def _ratio(side: dict[str, int]) -> str:
    return f"{side['pass']}/{side['n']}"


# -- decision.json ------------------------------------------------------------------------


_HOME_PATH = re.compile(r"(?<![\w.~])/(?:Users|home|private|tmp|var|opt|root|Volumes)(?:/[^\s'\",:;)\]]*)?")


def scrub(text: str) -> str:
    """No absolute path leaves this script: decision.json and the logs are public evidence."""
    for root, name in ((config.CEVAL_ROOT, "ceval"), (config.BIZDATA_ROOT, "bizdata")):
        text = text.replace(str(root), name)
    home = os.path.expanduser("~")
    if home not in ("", "/"):
        text = text.replace(home, "~")
    return _HOME_PATH.sub("<path>", text)


def scrubbed(value: Any) -> Any:
    if isinstance(value, str):
        cleaned = scrub(value)
        return cleaned.lstrip("/") if cleaned.startswith("/") else cleaned
    if isinstance(value, list):
        return [scrubbed(v) for v in value]
    if isinstance(value, dict):
        return {k: scrubbed(v) for k, v in value.items()}
    return value


def empty_decision(key: str | None) -> dict[str, Any]:
    return {
        "schema": 1, "outcome": None, "exit_code": None, "key": key, "reasons": [], "prereg": None,
        "model": None, "seeds": None, "arms": None, "sweep_status": None, "headline": None,
        "guards": None, "integrity": [], "per_seed": None, "cost_usd": None, "bizdata_commit": None,
        "scipy_version": scipy.__version__, "decided_at": None,
    }


def bizdata_commit() -> str | None:
    code, out = git(config.BIZDATA_ROOT, "rev-parse", "HEAD")
    return out if code == 0 and SHA1.fullmatch(out) else None


def prereg_block(pre: Prereg) -> dict[str, Any] | None:
    if not pre.info:
        return None
    keys = ("version", "tag", "tag_commit", "tagger_date", "ref_commit", "blob", "sha256")
    return {k: pre.info.get(k) for k in keys}


def finish(decision: dict[str, Any], outcome: str, code: int, out: Path | None) -> int:
    decision["outcome"] = outcome
    decision["exit_code"] = code
    decision["decided_at"] = datetime.now(timezone.utc).isoformat()
    decision = scrubbed(decision)
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(decision, indent=2) + "\n", encoding="utf-8")
    print(f"skill-gate: {outcome} (exit {code})")
    for reason in decision["reasons"]:
        print(f"  {reason}")
    summary(decision)
    return code


def summary(decision: dict[str, Any]) -> None:
    """A GitHub step summary, when there is one to write to."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    lines = [f"### skill-gate: {decision['outcome']} (exit {decision['exit_code']})", ""]
    lines += [f"- {r}" for r in decision["reasons"]]
    if decision.get("headline"):
        h = decision["headline"]
        lines += ["", "| criterion | baseline | variant | p | threshold | fired |", "|---|---|---|---|---|---|"]
        lines.append(f"| {h['criterion']} (headline) | {_ratio(h['baseline'])} | {_ratio(h['variant'])} | {h['p']:.4g} | {h['alpha']} | {h['fired']} |")
        for g in decision["guards"] or []:
            lines.append(f"| {g['criterion']} | {_ratio(g['baseline'])} | {_ratio(g['variant'])} | {g['p']:.4g} | {g['holm_threshold']:.4g} | {g['fired']} |")
    if decision.get("cost_usd"):
        lines += ["", f"cost_usd.total: {decision['cost_usd']['total']:.4f}"]
    with open(path, "a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


FAILED_LINE = re.compile(r"^\s*(?:\d{4}-\d{2}-\d{2}T\S+\s+)?FAILED\b")


def first_failed_line(log: Path) -> str | None:
    # A stored run's line can end "N FAILED CALLS"; only sweep.py's failure lines start with FAILED.
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        if FAILED_LINE.match(line):
            return line.strip()
    return None


# -- subcommands --------------------------------------------------------------------------


def cmd_decide(args: argparse.Namespace) -> int:
    out = Path(args.out)
    decision = empty_decision(args.key)
    expect_files = parse_expect_files(args.expect_files_sha)
    if args.ci:
        missing = [flag for flag, value in (
            ("--expect-prereg-tag-commit", args.expect_prereg_tag_commit),
            ("--expect-prereg-blob", args.expect_prereg_blob),
            ("--key", args.key),
        ) if not value]
        missing += [f"--expect-files-sha {role}=" for role in ("baseline", "variant") if role not in expect_files]
        if missing:
            raise SetupError(f"--ci needs {', '.join(missing)}")

    pre = check_prereg(REPO, args.ceval_ref, args.expect_prereg_tag_commit, args.expect_prereg_blob)
    decision["prereg"] = prereg_block(pre)
    decision["sweep_status"] = args.sweep_status
    decision["bizdata_commit"] = bizdata_commit()
    decision["integrity"].append({"check": "prereg_from_tag", "arm": None, "ok": not pre.failures, "detail": "; ".join(pre.failures)})
    if pre.rule is None:
        decision["reasons"] = [f"prereg_from_tag: {f}" for f in pre.failures]
        return finish(decision, "integrity_failure", INTEGRITY, out)
    return evaluate(pre, args, decision, out, expect_files)


def evaluate(pre: Prereg, args: argparse.Namespace, decision: dict[str, Any], out: Path, expect_files: dict[str, str]) -> int:
    rule = pre.rule
    seeds = list(rule["seeds"])
    criteria = [rule["deciding"]["criterion"], *rule["guards"]["criteria"]]
    arms = [load_arm("baseline", args.baseline, rule), load_arm("variant", args.variant, rule)]
    decision["model"] = rule["model"]
    decision["seeds"] = seeds

    integrity = decision["integrity"]
    integrity += check_runs_after_prereg(arms, pre.info.get("tagger_date"))
    integrity += check_runs(arms, rule)
    if args.sweep_status is not None:
        integrity.append({
            "check": "sweep_exited_zero", "arm": None, "ok": args.sweep_status == 0,
            "detail": "" if args.sweep_status == 0 else f"sweep exited {args.sweep_status}",
        })
    if args.ci:
        integrity += check_arm_files(arms, expect_files)

    base = per_seed(arms[0], criteria, seeds)
    var = per_seed(arms[1], criteria, seeds)
    headline, guards, uncounted = statistics(rule, base, var)
    scorable = headline["baseline"]["n"] == len(seeds)
    integrity.append({
        "check": "headline_scorable", "arm": None, "ok": scorable,
        "detail": "" if scorable else (
            f"headline n = {headline['baseline']['n']}, not {len(seeds)}: neither arm scored it on "
            f"seed {seed_list([int(s) for s in uncounted])}"
        ),
    })

    files = {}
    for arm in arms:
        try:
            files[arm.role] = sfs.files_sha(arm_files(arm.label))
        except OSError:
            files[arm.role] = None
    decision["arms"] = {arm.role: arm_record(arm, files[arm.role]) for arm in arms}
    decision["headline"] = headline
    decision["guards"] = guards
    decision["per_seed"] = {"baseline": base, "variant": var}
    cost = {arm.role: round(sum(float(m.get("cost_usd") or 0.0) for m in arm.meta.values()), 6) for arm in arms}
    decision["cost_usd"] = {"baseline": cost["baseline"], "variant": cost["variant"], "total": round(cost["baseline"] + cost["variant"], 6)}

    for arm in arms:
        rows = "".join(json.dumps(scrubbed(r), default=str) + "\n" for r in arm.rows)
        out.parent.mkdir(parents=True, exist_ok=True)
        (out.parent / f"scores-{arm.role}.jsonl").write_text(rows, encoding="utf-8")

    failed = [e for e in integrity if not e["ok"]]
    if failed:
        decision["reasons"] = [
            f"{e['check']}: " + (f"{e['arm']} " if e["arm"] else "") + (e["detail"] or "failed") for e in failed
        ]
        if args.sweep_log and args.sweep_status != 0:
            line = first_failed_line(Path(args.sweep_log))
            if line:
                decision["reasons"].append(f"sweep log: {line}")
        return finish(decision, "integrity_failure", INTEGRITY, out)

    reasons = []
    verdict = "fired" if headline["fired"] else "did not fire"
    relation = "<" if headline["fired"] else ">="
    reasons.append(
        f"headline {verdict}: {_ratio(headline['baseline'])} vs {_ratio(headline['variant'])}, "
        f"p={headline['p']:.4g} {relation} {headline['alpha']}"
    )
    fired_guards = [g for g in guards if g["fired"]]
    for g in fired_guards:
        reasons.append(
            f"guard {g['criterion']} fired: {_ratio(g['baseline'])} vs {_ratio(g['variant'])}, "
            f"p={g['p']:.4g} < {g['holm_threshold']:.4g} (Holm rank {g['holm_rank']})"
        )
    if not fired_guards:
        reasons.append("no guard rejected by Holm")
    decision["reasons"] = reasons
    if headline["fired"] or fired_guards:
        return finish(decision, "fail", FIRED, out)
    return finish(decision, "pass", PASS, out)


def arm_record(arm: Arm, files_sha: str | None) -> dict[str, Any]:
    prompts = {hashlib.sha256(p).hexdigest() for p in arm.prompt.values()}
    started = sorted(m["started_at"] for m in arm.meta.values() if m.get("started_at"))
    first = next(iter(arm.meta.values()), {})
    return {
        "label": arm.label,
        "runs": len(arm.meta),
        "files_sha": files_sha,
        "prompt_sha256": next(iter(prompts)) if len(prompts) == 1 else None,
        "overridden_skills": first.get("overridden_skills"),
        "cost_usd": round(sum(float(m.get("cost_usd") or 0.0) for m in arm.meta.values()), 6),
        "first_started_at": started[0] if started else None,
        "run_sha256": {str(seed): sha for seed, sha in sorted(arm.run_sha.items())},
    }


def parse_expect_files(values: list[str] | None) -> dict[str, str]:
    out = {}
    for value in values or []:
        role, sep, sha = value.partition("=")
        if not sep or role not in ("baseline", "variant") or not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise SetupError(f"--expect-files-sha takes baseline=<sha256> or variant=<sha256>, not {value!r}")
        out[role] = sha
    return out


def cmd_not_covered(args: argparse.Namespace) -> int:
    out = Path(args.out)
    decision = empty_decision(args.key)
    pre = check_prereg(REPO, args.ceval_ref, args.expect_prereg_tag_commit, args.expect_prereg_blob)
    decision["prereg"] = prereg_block(pre)
    decision["bizdata_commit"] = bizdata_commit()
    decision["integrity"].append({"check": "prereg_from_tag", "arm": None, "ok": not pre.failures, "detail": "; ".join(pre.failures)})
    if pre.rule is not None:
        decision["model"] = pre.rule.get("model")
        decision["seeds"] = pre.rule.get("seeds")
    if pre.failures:
        decision["reasons"] = [f"prereg_from_tag: {f}" for f in pre.failures]
        return finish(decision, "integrity_failure", INTEGRITY, out)
    decision["reasons"] = [
        f"not covered by the triage gate: the four prompt files are byte-identical ({args.files_sha})"
    ]
    decision["cost_usd"] = {"baseline": 0.0, "variant": 0.0, "total": 0.0}
    return finish(decision, "not_covered", PASS, out)


def cmd_prior(args: argparse.Namespace) -> int:
    root = Path(args.dir)
    if not root.is_dir():
        print(f"skill-gate: prior: {scrub(str(root))} is not a directory", file=sys.stderr)
        return SETUP
    for path in sorted(root.rglob("decision.json")):
        try:
            earlier = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"skill-gate: prior: unreadable {path.relative_to(root)}: {exc}", file=sys.stderr)
            return SETUP
        if not isinstance(earlier, dict):
            print(f"skill-gate: prior: {path.relative_to(root)} is not a decision", file=sys.stderr)
            return SETUP
        if earlier.get("key") == args.key and earlier.get("outcome") == "fail":
            run = path.relative_to(root).parts[0]
            print(f"an earlier run for this exact content fired (run {run}); re-running cannot clear it")
            return FIRED
    print("skill-gate: no earlier failed decision for this content")
    return PASS


def read_pin(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ValueError(f"no pin at {path.name}")
    pin: dict[str, Any] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        name, sep, value = line.partition("=")
        if not sep or name not in PIN_FIELDS or name in pin:
            raise ValueError(f"{path.name}: unexpected line {line!r}")
        pin[name] = value.strip()
    if sorted(pin) != sorted(PIN_FIELDS):
        raise ValueError(f"{path.name}: needs exactly {', '.join(PIN_FIELDS)}")
    for name in ("ceval_commit", "prereg_tag_commit", "prereg_blob"):
        if not SHA1.fullmatch(pin[name]):
            raise ValueError(f"{path.name}: {name} is not a 40-hex sha")
    if not pin["prereg_version"].isdigit():
        raise ValueError(f"{path.name}: prereg_version is not an integer")
    pin["prereg_version"] = int(pin["prereg_version"])
    return pin


def check_pin(repo: Path, head: dict[str, Any], base: dict[str, Any] | None) -> list[str]:
    failures = []
    commit = head["ceval_commit"]
    code, _ = git(repo, "merge-base", "--is-ancestor", commit, "origin/main")
    if code != 0:
        failures.append(f"ceval_commit {commit} is not an ancestor of origin/main")
    code, blob = git(repo, "rev-parse", "--verify", f"{commit}:{PREREG_PATH}")
    if code != 0 or blob != head["prereg_blob"]:
        failures.append(f"{commit}:{PREREG_PATH} is {blob if code == 0 else 'missing'}, the pin says {head['prereg_blob']}")
    try:
        expected_tag = tag_for(head["prereg_version"])
    except ValueError as exc:
        failures.append(str(exc))
        expected_tag = None
    if expected_tag and head["prereg_tag"] != expected_tag:
        failures.append(f"prereg_tag {head['prereg_tag']} does not match version {head['prereg_version']} ({expected_tag})")
    code, text = git(repo, "show", f"{head['prereg_blob']}")
    if code == 0:
        try:
            version = yaml.safe_load(text + "\n").get("version")
        except Exception:  # noqa: BLE001
            version = None
        if version != head["prereg_version"]:
            failures.append(f"the pinned prereg blob says version {version!r}, the pin says {head['prereg_version']}")
    _, tag_failures = check_tag(repo, head["prereg_tag"], head["prereg_tag_commit"], head["prereg_blob"])
    failures += tag_failures

    if base is not None:
        if base["prereg_blob"] == head["prereg_blob"]:
            for name in ("prereg_version", "prereg_tag", "prereg_tag_commit"):
                if base[name] != head[name]:
                    failures.append(f"the prereg blob is unchanged but {name} moved from {base[name]} to {head[name]}")
        else:
            if not head["prereg_version"] > base["prereg_version"]:
                failures.append(
                    f"the prereg blob changed but the version did not rise ({base['prereg_version']} -> {head['prereg_version']})"
                )
            if head["prereg_tag"] == base["prereg_tag"]:
                failures.append(f"the prereg blob changed but the tag is still {base['prereg_tag']}")
            _, base_failures = check_tag(repo, base["prereg_tag"], base["prereg_tag_commit"])
            failures += [f"base tag: {f}" for f in base_failures]
    return failures


def cmd_check_pin(args: argparse.Namespace) -> int:
    out = Path(args.out)
    decision = empty_decision(None)
    try:
        head = read_pin(Path(args.head_pin))
        base = read_pin(Path(args.base_pin)) if args.base_pin else None
    except ValueError as exc:
        decision["reasons"] = [f"no valid Ceval pin: {exc}"]
        decision["integrity"].append({"check": "pin", "arm": None, "ok": False, "detail": str(exc)})
        return finish(decision, "integrity_failure", INTEGRITY, out)
    failures = check_pin(REPO, head, base)
    decision["integrity"].append({"check": "pin", "arm": None, "ok": not failures, "detail": "; ".join(failures)})
    decision["prereg"] = {
        "version": head["prereg_version"], "tag": head["prereg_tag"], "tag_commit": head["prereg_tag_commit"],
        "tagger_date": None, "ref_commit": head["ceval_commit"], "blob": head["prereg_blob"], "sha256": None,
    }
    if failures:
        decision["reasons"] = [f"check-pin: {f}" for f in failures]
        return finish(decision, "integrity_failure", INTEGRITY, out)
    decision["reasons"] = [
        "check-pin: the head pin is valid" + (" against the base pin" if base else " (no base pin)")
    ]
    return finish(decision, "pass", PASS, out)


# -- entry point --------------------------------------------------------------------------


class Parser(argparse.ArgumentParser):
    """argparse exits 2 on a usage error, which here means an integrity failure. Usage is 3."""

    def error(self, message: str):  # type: ignore[override]
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        raise SystemExit(SETUP)


def parser() -> Parser:
    top = Parser(description=__doc__.splitlines()[0])
    sub = top.add_subparsers(dest="command", required=True)

    d = sub.add_parser("decide", help="score both arms and apply the rule")
    d.add_argument("--baseline", required=True, help="the baseline arm's variant label")
    d.add_argument("--variant", required=True, help="the variant arm's variant label")
    d.add_argument("--out", required=True)
    d.add_argument("--ceval-ref", default="HEAD", help="the Ceval ref the prereg is read from")
    d.add_argument("--expect-prereg-tag-commit")
    d.add_argument("--expect-prereg-blob")
    d.add_argument("--sweep-status", type=int)
    d.add_argument("--sweep-log")
    d.add_argument("--expect-files-sha", action="append", metavar="ARM=SHA")
    d.add_argument("--key")
    d.add_argument("--ci", action="store_true")

    n = sub.add_parser("not-covered", help="record that the four prompt files did not change")
    n.add_argument("--files-sha", required=True)
    n.add_argument("--key", required=True)
    n.add_argument("--out", required=True)
    n.add_argument("--expect-prereg-tag-commit", required=True)
    n.add_argument("--expect-prereg-blob", required=True)
    n.add_argument("--ceval-ref", default="HEAD")

    c = sub.add_parser("check-pin", help="check a BizData .github/ceval-pin against Ceval's origin")
    c.add_argument("--head-pin", required=True)
    c.add_argument("--base-pin")
    c.add_argument("--out", required=True)

    p = sub.add_parser("prior", help="exit 1 if an earlier decision for this key failed")
    p.add_argument("--key", required=True)
    p.add_argument("--dir", required=True)
    return top


COMMANDS = {"decide": cmd_decide, "not-covered": cmd_not_covered, "check-pin": cmd_check_pin, "prior": cmd_prior}


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return COMMANDS[args.command](args)
    except Exception as exc:  # noqa: BLE001 - every unexpected failure is a red setup_failure
        traceback.print_exc()
        decision = empty_decision(getattr(args, "key", None))
        decision["reasons"] = [f"setup_failure: {type(exc).__name__}: {exc}"]
        out = getattr(args, "out", None)
        try:
            return finish(decision, "setup_failure", SETUP, Path(out) if out else None)
        except Exception:  # noqa: BLE001
            return SETUP


if __name__ == "__main__":
    raise SystemExit(main())
