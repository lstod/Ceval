"""scripts/decide.py: the pre-registered rule applied to two arms of stored triage runs (AC-10 to AC-17).

Every test name carries the AC it covers, so `pytest -k ac<n>` collects that AC's tests and
exits 5 if there are none.

Most tests build synthetic run directories under a temporary RUNS_DIR and stub `score_run`,
which reads each run's criterion values from its run.json. The prereg checks that need git run
against a scratch repository with a bare origin; everything else stubs `check_prereg`.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml

from eval import config, skills
from eval.runner import run_dir

ROOT = Path(__file__).resolve().parents[1]
RULE = yaml.safe_load((ROOT / "eval" / "prereg.yaml").read_text())
HEADLINE = RULE["deciding"]["criterion"]
GUARDS = RULE["guards"]["criteria"]
SEEDS = RULE["seeds"]
TAGGED = "2026-12-08T12:00:00+00:00"
AFTER = "2026-12-08T13:00:00+00:00"


@pytest.fixture
def decide(monkeypatch):
    spec = importlib.util.spec_from_file_location("_decide", ROOT / "scripts" / "decide.py")
    module = importlib.util.module_from_spec(spec)
    # dataclasses look their module up in sys.modules while the class is being built.
    monkeypatch.setitem(sys.modules, "_decide", module)
    spec.loader.exec_module(module)
    return module


def prereg_ok(decide, rule=None, tagger_date=TAGGED):
    """A stand-in for check_prereg that passes, for tests about everything after it."""
    def check(repo, ref, commit, blob):
        info = {
            "version": 1, "tag": "ceval-prereg", "tag_commit": "a" * 40, "tagger_date": tagger_date,
            "ref_commit": "b" * 40, "blob": "c" * 40, "sha256": "d" * 64,
        }
        return decide.Prereg(rule=rule or RULE, info=info, failures=[])
    return check


def values(b: int, v: int, n: int = 15) -> tuple[list, list]:
    """Per-seed values for one criterion: b of n baseline passes, v of n variant passes."""
    return [True] * b + [False] * (n - b), [True] * v + [False] * (n - v)


class Runs:
    """Synthetic run directories for both arms, under a temporary RUNS_DIR."""

    def __init__(self, tmp_path: Path, monkeypatch, decide, rule=None):
        self.rule = rule or RULE
        self.root = tmp_path
        monkeypatch.setattr(config, "RUNS_DIR", tmp_path / "runs")
        monkeypatch.setattr(config, "VARIANTS_DIR", tmp_path / "variants")
        monkeypatch.setattr(decide, "score_run", self.score)
        monkeypatch.setattr(decide, "check_prereg", prereg_ok(decide, self.rule))
        self.decide = decide

    @staticmethod
    def score(path: Path):
        meta = json.loads((path / "run.json").read_text())
        if "_raise" in meta:
            raise RuntimeError(meta["_raise"])
        rows = [{"criterion": c, "passed": p, "seed": meta["seed"]} for c, p in meta["_values"].items()]
        return dict(meta["_values"]), rows

    def path(self, label: str, seed: int) -> Path:
        return run_dir(label, self.rule["mode"], seed, self.rule["model"], self.rule["shape"])

    def arm(self, label: str, columns: dict[str, list], **meta) -> None:
        """columns: criterion -> one value per seed (True, False, None, or "absent")."""
        prompt = skills.system_prompt(label).encode("utf-8")
        for i, seed in enumerate(self.rule["seeds"]):
            path = self.path(label, seed)
            path.mkdir(parents=True, exist_ok=True)
            run = {
                "seed": seed, "variant": label, "mode": self.rule["mode"], "model": self.rule["model"],
                "provider": "anthropic", "shape": self.rule["shape"], "started_at": AFTER,
                "overridden_skills": skills.overridden(label), "cost_usd": 0.1,
                "_values": {c: col[i] for c, col in columns.items() if col[i] != "absent"},
            }
            run.update(meta)
            (path / "run.json").write_text(json.dumps(run))
            (path / "system-prompt.md").write_bytes(prompt)
            for name in ("calls.json", "transcript.json", "legs.json", "sandbox.json"):
                (path / name).write_text("{}")

    def both(self, headline=(15, 15), guards: dict | None = None, label_b="pr-base", label_v="pr-head", **meta) -> None:
        base, var = {}, {}
        base[HEADLINE], var[HEADLINE] = values(*headline)
        for g in GUARDS:
            base[g], var[g] = values(*(guards or {}).get(g, (15, 15)))
        self.arm(label_b, base, **meta)
        self.arm(label_v, var, **meta)

    def edit(self, label: str, seed: int, drop: tuple[str, ...] = (), **changes) -> None:
        path = self.path(label, seed) / "run.json"
        run = json.loads(path.read_text())
        run.update(changes)
        for key in drop:
            run.pop(key, None)
        path.write_text(json.dumps(run))

    def run(self, *extra: str, label_b="pr-base", label_v="pr-head") -> tuple[int, dict]:
        out = self.root / "out" / "decision.json"
        code = self.decide.main(["decide", "--baseline", label_b, "--variant", label_v, "--out", str(out), *extra])
        return code, json.loads(out.read_text())


@pytest.fixture
def runs(tmp_path, monkeypatch, decide):
    return Runs(tmp_path, monkeypatch, decide)


def guard(decision: dict, name: str) -> dict:
    (g,) = [g for g in decision["guards"] if g["criterion"] == name]
    return g


# -- AC-10 --------------------------------------------------------------------------------


def test_ac10_scores_jsonl_untouched(runs, decide, monkeypatch):
    """AC-10: decide scores run directories in-process; scorecard/scores.jsonl is byte-identical after."""
    from scorecard import store

    def refuse(*_a, **_k):
        raise AssertionError("decide.py must not append to scores.jsonl")

    monkeypatch.setattr(store, "append", refuse)
    before = hashlib.sha256(store.DEFAULT_PATH.read_bytes()).hexdigest()
    runs.both(headline=(15, 2))
    code, decision = runs.run()
    assert code == 1
    assert hashlib.sha256(store.DEFAULT_PATH.read_bytes()).hexdigest() == before


def test_ac10_scores_written_beside_out(runs):
    """AC-10: scores-baseline.jsonl and scores-variant.jsonl are written next to --out, one row per score."""
    runs.both()
    code, _ = runs.run()
    assert code == 0
    out = runs.root / "out"
    for arm in ("baseline", "variant"):
        rows = [json.loads(line) for line in (out / f"scores-{arm}.jsonl").read_text().splitlines()]
        assert len(rows) == 15 * 13
        assert {r["seed"] for r in rows} == set(SEEDS)


def test_ac10_runs_resolve_through_run_dir(runs, decide, monkeypatch):
    """AC-10: run directories come from eval.runner.run_dir with the prereg's mode, model and shape."""
    import eval.runner

    runs.both()
    asked = []
    real = eval.runner.run_dir

    def spy(variant, mode, seed, model="", shape="fanout"):
        asked.append((variant, mode, seed, model, shape))
        return real(variant, mode, seed, model, shape)

    monkeypatch.setattr(eval.runner, "run_dir", spy)
    runs.run()
    assert ("pr-base", "triage", 9001, "claude-sonnet-5-5", "fanout") in asked
    assert len(asked) == 30


# -- AC-12 --------------------------------------------------------------------------------


def test_ac12_absent_in_variant_counts_as_fail(runs):
    """AC-12: a criterion absent from the variant on a seed the baseline passed counts as a variant fail."""
    name = "order.time_summary_is_portfolio_wide"
    base, var = values(15, 15)
    var[0] = "absent"
    cols_b = {HEADLINE: [True] * 15, **{g: [True] * 15 for g in GUARDS}}
    cols_v = {HEADLINE: [True] * 15, **{g: [True] * 15 for g in GUARDS}}
    cols_v[name] = var
    runs.arm("pr-base", cols_b)
    runs.arm("pr-head", cols_v)
    code, d = runs.run()
    g = guard(d, name)
    assert g["baseline"] == {"pass": 15, "n": 15} and g["variant"] == {"pass": 14, "n": 15}
    assert d["per_seed"]["variant"]["9001"][name] == "absent"
    assert code == 0


def test_ac12_none_in_both_arms_leaves_the_seed_out(runs):
    """AC-12: None in both arms on a seed removes that seed from n."""
    name = "examine.silent_examined"
    col = [None] + [True] * 14
    cols = {HEADLINE: [True] * 15, **{g: [True] * 15 for g in GUARDS}, name: col}
    runs.arm("pr-base", cols)
    runs.arm("pr-head", cols)
    code, d = runs.run()
    assert guard(d, name)["baseline"] == {"pass": 14, "n": 14}
    assert d["per_seed"]["baseline"]["9001"][name] is None
    assert code == 0


def test_ac12_none_in_one_arm_counts_as_fail(runs):
    """AC-12: None in one arm while the other has a value keeps the seed, as a fail for the None arm."""
    name = "examine.silent_examined"
    cols_b = {HEADLINE: [True] * 15, **{g: [True] * 15 for g in GUARDS}}
    cols_v = {**cols_b, name: [None] + [True] * 14}
    runs.arm("pr-base", cols_b)
    runs.arm("pr-head", cols_v)
    _, d = runs.run()
    assert guard(d, name)["variant"] == {"pass": 14, "n": 15}


def test_ac12_guard_with_n_zero_is_untested(runs):
    """AC-12: a guard neither arm scores on any seed is untested, p = 1, and stays in the Holm family."""
    name = "examine.ended_mid-period_examined"
    cols = {HEADLINE: [True] * 15, **{g: [True] * 15 for g in GUARDS if g != name}}
    runs.arm("pr-base", cols)
    runs.arm("pr-head", cols)
    code, d = runs.run()
    g = guard(d, name)
    assert g["status"] == "untested" and g["p"] == 1.0 and g["baseline"]["n"] == 0
    assert len(d["guards"]) == 12 and g["holm_rank"] is not None
    assert code == 0


def test_ac12_headline_unscorable_on_a_seed_is_integrity(runs):
    """AC-12: a headline neither arm scores on a seed gives exit 2 (headline_scorable)."""
    base = {HEADLINE: [None] + [True] * 14, **{g: [True] * 15 for g in GUARDS}}
    var = {HEADLINE: ["absent"] + [True] * 14, **{g: [True] * 15 for g in GUARDS}}
    runs.arm("pr-base", base)
    runs.arm("pr-head", var)
    code, d = runs.run()
    assert code == 2 and d["outcome"] == "integrity_failure"
    assert d["headline"]["baseline"]["n"] == 14
    assert any(r.startswith("headline_scorable:") and "9001" in r for r in d["reasons"])


# -- AC-13 --------------------------------------------------------------------------------


def test_ac13_15_vs_2_fails(runs):
    """AC-13: 15/15 against 2/15 fails with p = 8.7675e-7."""
    runs.both(headline=(15, 2))
    code, d = runs.run()
    assert code == 1 and d["outcome"] == "fail"
    assert d["headline"]["p"] == pytest.approx(8.7675e-7, rel=1e-4) and d["headline"]["fired"]
    assert d["reasons"][0] == "headline fired: 15/15 vs 2/15, p=8.768e-07 < 0.05"


def test_ac13_boundary_11_of_15(runs):
    """AC-13: 15/15 against 11/15 fails at p = 13/261."""
    runs.both(headline=(15, 11))
    code, d = runs.run()
    assert code == 1 and d["outcome"] == "fail"
    assert d["headline"]["p"] == pytest.approx(13 / 261, rel=1e-9)


def test_ac13_boundary_12_of_15(runs):
    """AC-13: 15/15 against 12/15 passes at p = 0.112069."""
    runs.both(headline=(15, 12))
    code, d = runs.run()
    assert code == 0 and d["outcome"] == "pass"
    assert d["headline"]["p"] == pytest.approx(0.112069, abs=1e-6) and not d["headline"]["fired"]


@pytest.mark.parametrize("headline", [(15, 15), (13, 13)])
def test_ac13_identical_arms_pass(runs, headline):
    """AC-13: identical arms pass with exit 0, at 15/15 and with the headline at 13/15 in both."""
    runs.both(headline=headline)
    code, d = runs.run()
    assert code == 0 and d["outcome"] == "pass" and d["exit_code"] == 0
    assert not any(g["fired"] for g in d["guards"])


def test_ac13_guard_9_of_15_not_fired(runs):
    """AC-13: one guard at 15/15 against 9/15 (p 0.008429) is not fired."""
    name = "order.ledger_first"
    runs.both(guards={name: (15, 9)})
    code, d = runs.run()
    g = guard(d, name)
    assert g["p"] == pytest.approx(0.008429, abs=1e-6) and g["holm_rank"] == 1 and not g["fired"]
    assert code == 0


def test_ac13_guard_8_of_15_fired(runs):
    """AC-13: one guard at 15/15 against 8/15 (p 0.003161) fires, and the outcome is fail."""
    name = "order.ledger_first"
    runs.both(guards={name: (15, 8)})
    code, d = runs.run()
    g = guard(d, name)
    assert g["p"] == pytest.approx(0.003161, abs=1e-6) and g["fired"]
    assert g["holm_threshold"] == pytest.approx(0.05 / 12)
    assert code == 1 and d["outcome"] == "fail" and not d["headline"]["fired"]
    assert any(r.startswith(f"guard {name} fired: 15/15 vs 8/15") for r in d["reasons"])


def _holm(decide, ps):
    guards = [{"p": p} for p in ps] + [{"p": 1.0} for _ in range(12 - len(ps))]
    decide.holm(guards, 0.05)
    return guards


def test_ac13_holm_two_guards_both_fire(decide):
    """AC-13: two guards at p 0.004 and 0.0045 both fire (0.004 < 0.004167, 0.0045 < 0.004545)."""
    g = _holm(decide, [0.0045, 0.004])
    assert g[1]["holm_rank"] == 1 and g[0]["holm_rank"] == 2
    assert g[0]["fired"] and g[1]["fired"]
    assert not any(x["fired"] for x in g[2:])


def test_ac13_holm_stops_at_first_non_rejection(decide):
    """AC-13: two guards at p 0.003 and 0.0084: the first fires, the second does not."""
    g = _holm(decide, [0.003, 0.0084])
    assert g[0]["fired"] and not g[1]["fired"]
    assert g[1]["holm_threshold"] == pytest.approx(0.05 / 11)


def test_ac13_holm_step_down_stops(decide):
    """AC-13: after the first non-rejection no later guard fires, even below its own threshold."""
    g = _holm(decide, [0.001, 0.0047, 0.0049])
    assert [x["fired"] for x in g[:3]] == [True, False, False]


# -- AC-15 --------------------------------------------------------------------------------


DECISION_KEYS = {
    "schema", "outcome", "exit_code", "key", "reasons", "prereg", "model", "seeds", "arms",
    "sweep_status", "headline", "guards", "integrity", "per_seed", "cost_usd", "bizdata_commit",
    "scipy_version", "decided_at",
}


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield k
            yield from strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)


# Spelled in two parts so this file passes the same scan for home paths it is testing for.
USERS, HOME = "/" + "Users/", "/" + "home/"


def no_absolute_paths(decision: dict) -> None:
    for s in strings(decision):
        assert not s.startswith("/"), s
        assert USERS not in s and HOME not in s, s


def test_ac15_keys_and_types(runs):
    """AC-15: decision.json has every key of spec 4.7, with the types it gives."""
    runs.both(headline=(15, 2))
    code, d = runs.run("--key", "k" * 64, "--sweep-status", "0")
    assert set(d) == DECISION_KEYS
    assert d["schema"] == 1 and d["exit_code"] == code == 1 and d["key"] == "k" * 64
    assert d["outcome"] == "fail" and isinstance(d["reasons"], list) and d["reasons"]
    assert set(d["prereg"]) == {"version", "tag", "tag_commit", "tagger_date", "ref_commit", "blob", "sha256"}
    assert d["model"] == "claude-sonnet-5-5" and d["seeds"] == SEEDS and d["sweep_status"] == 0
    for role, label in (("baseline", "pr-base"), ("variant", "pr-head")):
        arm = d["arms"][role]
        assert set(arm) == {"label", "runs", "files_sha", "prompt_sha256", "overridden_skills", "cost_usd",
                            "first_started_at", "run_sha256"}
        assert arm["label"] == label and arm["runs"] == 15 and len(arm["files_sha"]) == 64
        assert len(arm["prompt_sha256"]) == 64 and arm["first_started_at"] == AFTER
        assert sorted(arm["run_sha256"]) == [str(s) for s in SEEDS]
        assert arm["cost_usd"] == pytest.approx(1.5)
    assert set(d["headline"]) == {"criterion", "baseline", "variant", "p", "alpha", "fired"}
    assert isinstance(d["headline"]["p"], float) and d["headline"]["fired"] is True
    for g in d["guards"]:
        assert set(g) == {"criterion", "baseline", "variant", "p", "holm_rank", "holm_threshold", "fired", "status"}
        assert isinstance(g["holm_rank"], int) and isinstance(g["fired"], bool)
    assert [g["criterion"] for g in d["guards"]] == GUARDS
    for e in d["integrity"]:
        assert set(e) == {"check", "arm", "ok", "detail"} and isinstance(e["ok"], bool)
    assert set(d["per_seed"]) == {"baseline", "variant"}
    assert all(v in (True, False, None, "absent") for arm in d["per_seed"].values() for s in arm.values() for v in s.values())
    assert d["cost_usd"] == {"baseline": pytest.approx(1.5), "variant": pytest.approx(1.5), "total": pytest.approx(3.0)}
    assert d["scipy_version"] == "1.18.1"
    assert datetime.fromisoformat(d["decided_at"]).utcoffset() == timedelta(0)
    no_absolute_paths(d)


@pytest.mark.parametrize(("headline", "code", "outcome"), [((15, 15), 0, "pass"), ((15, 2), 1, "fail")])
def test_ac15_exit_code_is_the_outcome(runs, headline, code, outcome):
    """AC-15: exit 0 for pass and 1 for fail, and decision.json records the same code."""
    runs.both(headline=headline)
    got, d = runs.run()
    assert got == d["exit_code"] == code and d["outcome"] == outcome


def test_ac15_injected_exception_is_setup_failure(runs, decide, monkeypatch):
    """AC-15: an unexpected exception exits 3 and writes outcome setup_failure."""
    runs.both()

    def boom(*_a, **_k):
        raise KeyError(f"injected under {ROOT}")

    monkeypatch.setattr(decide, "load_arm", boom)
    code, d = runs.run()
    assert code == 3 and d["outcome"] == "setup_failure" and d["exit_code"] == 3
    assert "KeyError" in d["reasons"][0]
    no_absolute_paths(d)


def test_ac15_usage_error_is_3(decide, capsys):
    """AC-15: a usage error exits 3, not argparse's 2, which here would read as an integrity failure."""
    with pytest.raises(SystemExit) as exc:
        decide.main(["decide", "--baseline", "b"])
    assert exc.value.code == 3


def test_ac15_no_absolute_paths_from_exceptions(runs):
    """AC-15: a scoring exception that names an absolute path reaches decision.json without it."""
    cols = {HEADLINE: [True] * 15, **{g: [True] * 15 for g in GUARDS}}
    runs.arm("pr-base", cols)
    runs.arm("pr-head", cols, _raise=f"no such file {ROOT}/runs/x and {HOME}runner/work/y and {USERS}z/q")
    code, d = runs.run()
    assert code == 2
    assert any(r.startswith("runs_scored: variant seed 9001:") for r in d["reasons"])
    no_absolute_paths(d)


# -- a Ceval repository with a bare origin ------------------------------------------------

GIT_ENV = {
    "GIT_AUTHOR_NAME": "test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
}
LATER = "2999-01-01T00:00:00+00:00"


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), "-c", "commit.gpgSign=false", "-c", "tag.gpgSign=false", *args],
        capture_output=True, text=True, env={**os.environ, **GIT_ENV}, check=True,
    )
    return done.stdout.strip()


class Repo:
    """A Ceval-shaped repository holding eval/prereg.yaml, pushed to a bare origin."""

    def __init__(self, root: Path, prereg: str | None = None):
        self.origin = root / "origin.git"
        self.path = root / "ceval"
        root.mkdir(parents=True, exist_ok=True)
        git(root, "init", "-q", "--bare", str(self.origin))
        git(root, "init", "-q", "-b", "main", str(self.path))
        git(self.path, "remote", "add", "origin", str(self.origin))
        self.rule_commit = self.commit("register the rule", {"eval/prereg.yaml": prereg or PREREG_TEXT})
        self.push("main")

    def commit(self, message: str, files: dict[str, str]) -> str:
        for name, text in files.items():
            path = self.path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            git(self.path, "add", name)
        git(self.path, "commit", "-q", "-m", message)
        return git(self.path, "rev-parse", "HEAD")

    def tag(self, name: str = "ceval-prereg", ref: str = "HEAD", annotated: bool = True, push: bool = True,
            force: bool = False) -> None:
        args = ["tag", *(["-a", "-m", f"rule {name}"] if annotated else []), *(["-f"] if force else []), name, ref]
        git(self.path, *args)
        if push:
            git(self.path, "push", "-q", *(["-f"] if force else []), "origin", f"refs/tags/{name}")

    def push(self, branch: str = "main") -> None:
        git(self.path, "push", "-q", "origin", branch)
        git(self.path, "fetch", "-q", "origin")

    def rev(self, ref: str) -> str:
        return git(self.path, "rev-parse", ref)


PREREG_TEXT = (ROOT / "eval" / "prereg.yaml").read_text()


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path / "git")


@pytest.fixture
def real_runs(tmp_path, monkeypatch, decide, repo):
    """Synthetic runs, with the real prereg checks pointed at the scratch repository."""
    real = decide.check_prereg
    r = Runs(tmp_path, monkeypatch, decide)
    monkeypatch.setattr(decide, "check_prereg", real)
    monkeypatch.setattr(decide, "REPO", repo.path)
    return r


def prereg_reasons(d: dict) -> list[str]:
    return [r for r in d["reasons"] if r.startswith("prereg_from_tag:")]


# -- AC-11 --------------------------------------------------------------------------------


def test_ac11_annotated_tag_on_origin_passes(real_runs, repo, decide):
    """AC-11: an annotated tag pushed to a bare origin passes, matched on the peeled ^{} line."""
    repo.tag()
    listed = git(repo.path, "ls-remote", "--tags", "origin")
    refs = {line.split("\t")[1]: line.split("\t")[0] for line in listed.splitlines()}
    assert refs["refs/tags/ceval-prereg"] == repo.rev("ceval-prereg")
    assert refs["refs/tags/ceval-prereg^{}"] == repo.rev("ceval-prereg^{commit}")
    assert refs["refs/tags/ceval-prereg"] != refs["refs/tags/ceval-prereg^{}"]

    pre = decide.check_prereg(repo.path, "HEAD", None, None)
    assert pre.failures == []
    assert pre.info["matched_on"] == "refs/tags/ceval-prereg^{}"
    assert pre.info["tag_commit"] == repo.rule_commit

    real_runs.both(started_at=LATER)
    code, d = real_runs.run(
        "--expect-prereg-tag-commit", repo.rule_commit,
        "--expect-prereg-blob", repo.rev("ceval-prereg:eval/prereg.yaml"),
    )
    assert code == 0, d["reasons"]
    assert d["prereg"]["tag_commit"] == repo.rule_commit and d["prereg"]["blob"] == repo.rev("HEAD:eval/prereg.yaml")
    assert d["prereg"]["sha256"] == hashlib.sha256(PREREG_TEXT.encode()).hexdigest()
    assert d["prereg"]["tagger_date"]


def test_ac11_lightweight_tag_fails(real_runs, repo):
    """AC-11: a lightweight tag fails prereg_from_tag with exit 2."""
    repo.tag(annotated=False)
    real_runs.both(started_at=LATER)
    code, d = real_runs.run()
    assert code == 2 and any("lightweight" in r for r in prereg_reasons(d))


def test_ac11_tag_missing_locally_fails(real_runs, repo):
    """AC-11: a tag on origin but missing locally fails with exit 2."""
    repo.tag()
    git(repo.path, "tag", "-d", "ceval-prereg")
    real_runs.both(started_at=LATER)
    code, d = real_runs.run()
    assert code == 2 and any("missing locally" in r for r in prereg_reasons(d))


def test_ac11_tag_missing_on_origin_fails(real_runs, repo):
    """AC-11: a local annotated tag never pushed fails with exit 2."""
    repo.tag(push=False)
    real_runs.both(started_at=LATER)
    code, d = real_runs.run()
    assert code == 2 and any("missing on origin" in r for r in prereg_reasons(d))


def test_ac11_local_and_origin_differ_fails(real_runs, repo):
    """AC-11: local and origin annotated tags peeling to different commits fail with exit 2."""
    repo.tag()
    repo.commit("unrelated", {"README.md": "x\n"})
    repo.tag(force=True, push=False)
    real_runs.both(started_at=LATER)
    code, d = real_runs.run()
    assert code == 2 and any("on origin (refs/tags/ceval-prereg^{})" in r for r in prereg_reasons(d))


def test_ac11_blob_differs_fails(real_runs, repo):
    """AC-11: a ref whose prereg.yaml is not the tag's blob fails with exit 2."""
    repo.tag()
    repo.commit("loosen the rule", {"eval/prereg.yaml": PREREG_TEXT + "# edited after the tag\n"})
    real_runs.both(started_at=LATER)
    code, d = real_runs.run()
    assert code == 2 and any("but tag ceval-prereg holds" in r for r in prereg_reasons(d))


def test_ac11_tag_not_ancestor_fails(real_runs, repo):
    """AC-11: a tag commit that is not an ancestor of the ref fails with exit 2, with the same blob."""
    repo.commit("after the rule", {"README.md": "x\n"})
    repo.tag()
    real_runs.both(started_at=LATER)
    code, d = real_runs.run("--ceval-ref", repo.rule_commit)
    assert code == 2 and any("is not an ancestor of" in r for r in prereg_reasons(d))


@pytest.mark.parametrize("which", ["commit", "blob"])
def test_ac11_expected_pin_mismatch_fails(real_runs, repo, which):
    """AC-11: an --expect-prereg-tag-commit or --expect-prereg-blob that differs fails with exit 2."""
    repo.tag()
    real_runs.both(started_at=LATER)
    commit = "0" * 40 if which == "commit" else repo.rule_commit
    blob = "0" * 40 if which == "blob" else repo.rev("ceval-prereg:eval/prereg.yaml")
    code, d = real_runs.run("--expect-prereg-tag-commit", commit, "--expect-prereg-blob", blob)
    assert code == 2 and any("but the pin expects" in r for r in prereg_reasons(d))


def test_ac11_run_before_tag_fails_runs_after_prereg(real_runs, repo):
    """AC-11: a run whose started_at precedes the tagger date fails runs_after_prereg with exit 2."""
    repo.tag()
    real_runs.both(started_at=LATER)
    real_runs.edit("pr-head", 9004, started_at="2000-01-01T00:00:00+00:00")
    code, d = real_runs.run()
    assert code == 2 and not prereg_reasons(d)
    assert [r for r in d["reasons"] if r.startswith("runs_after_prereg: variant seed 9004: started 2000-01-01")]


def test_ac11_version_two_needs_its_own_tag(real_runs, repo, tmp_path):
    """AC-11: version 2 is read as tag ceval-prereg-v2; the version-1 tag does not stand in for it."""
    v2 = PREREG_TEXT.replace("version: 1\n", "version: 2\n").replace("tag: ceval-prereg ", "tag: ceval-prereg-v2 ")
    repo.commit("version 2", {"eval/prereg.yaml": v2})
    repo.tag("ceval-prereg")
    real_runs.both(started_at=LATER)
    code, d = real_runs.run()
    assert code == 2 and any("tag ceval-prereg-v2 is missing locally" in r for r in prereg_reasons(d))


# -- AC-14 --------------------------------------------------------------------------------


def integrity(d: dict, check: str) -> list[dict]:
    return [e for e in d["integrity"] if e["check"] == check and not e["ok"]]


def test_ac14_prereg_from_tag(runs, decide, monkeypatch):
    """AC-14: a failed prereg check is exit 2 with prereg_from_tag named."""
    def failing(repo, ref, commit, blob):
        return decide.Prereg(rule=RULE, info={"tagger_date": TAGGED}, failures=["tag ceval-prereg is missing on origin"])

    monkeypatch.setattr(decide, "check_prereg", failing)
    runs.both()
    code, d = runs.run()
    assert code == 2 and "prereg_from_tag: tag ceval-prereg is missing on origin" in d["reasons"]


def test_ac14_prereg_unreadable(runs, decide, monkeypatch):
    """AC-14: no readable prereg at the ref is exit 2 with prereg_from_tag, and nothing is scored."""
    monkeypatch.setattr(decide, "check_prereg", lambda *a: decide.Prereg(failures=["no eval/prereg.yaml at HEAD"]))
    code, d = runs.run()
    assert code == 2 and d["reasons"] == ["prereg_from_tag: no eval/prereg.yaml at HEAD"] and d["arms"] is None


def test_ac14_runs_after_prereg(runs, decide, monkeypatch):
    """AC-14: a run that started before the tag names the check, the arm and the seed."""
    runs.both()
    runs.edit("pr-base", 9007, started_at="2026-12-08T11:59:59+00:00")
    runs.edit("pr-head", 9008, drop=("started_at",))
    code, d = runs.run()
    assert code == 2
    assert any(r.startswith("runs_after_prereg: baseline seed 9007: started 2026-12-08T11:59:59") for r in d["reasons"])
    assert "runs_after_prereg: variant seed 9008: run.json has no started_at" in d["reasons"]


def test_ac14_runs_after_prereg_unreadable_started_at(runs):
    """AC-14: a malformed or naive started_at is exit 2 at runs_after_prereg naming arm and seed, not exit 3."""
    runs.both()
    runs.edit("pr-base", 9003, started_at="yesterday")
    runs.edit("pr-head", 9006, started_at="2026-12-09T02:03:26")
    code, d = runs.run()
    assert code == 2 and d["outcome"] == "integrity_failure"
    assert any(r.startswith("runs_after_prereg: baseline seed 9003: started_at 'yesterday' is not") for r in d["reasons"])
    assert any(r.startswith("runs_after_prereg: variant seed 9006: started_at '2026-12-09T02:03:26' is not") for r in d["reasons"])


def test_ac14_seeds_persisted(runs):
    """AC-14: a missing run file names the arm, the seed and the file."""
    runs.both()
    (runs.path("pr-head", 9005) / "legs.json").unlink()
    code, d = runs.run()
    assert code == 2 and "seeds_persisted: variant missing 9005 (legs.json)" in d["reasons"]


def test_ac14_seeds_persisted_whole_arm(runs):
    """AC-14: an arm with no runs at all reads as the spec's retired-model example."""
    cols = {HEADLINE: [True] * 15, **{g: [True] * 15 for g in GUARDS}}
    runs.arm("pr-head", cols)
    code, d = runs.run("--sweep-status", "1")
    assert code == 2
    assert "seeds_persisted: baseline missing 9001..9015" in d["reasons"]
    assert "sweep_exited_zero: sweep exited 1" in d["reasons"]


def test_ac14_sweep_exited_zero_with_log(runs, tmp_path):
    """AC-14: a non-zero sweep status fails, and --sweep-log adds the log's first FAILED line."""
    runs.both()
    log = tmp_path / "sweep.log"
    log.write_text(
        "bizdata: reading as service principal ceval-reviewer\nsweep started 2026-12-08T13:00:00+00:00\n"
        "  FAILED  [1/30] pr-base/triage/9001: NotFoundError: model: claude-sonnet-5-5\n"
        "  FAILED  [2/30] pr-head/triage/9001: NotFoundError: model: claude-sonnet-5-5\n"
    )
    code, d = runs.run("--sweep-status", "1", "--sweep-log", str(log))
    assert code == 2
    assert "sweep_exited_zero: sweep exited 1" in d["reasons"]
    assert d["reasons"][-1] == "sweep log: FAILED  [1/30] pr-base/triage/9001: NotFoundError: model: claude-sonnet-5-5"


def test_ac14_sweep_log_skips_stored_run_with_failed_calls(runs, tmp_path):
    """AC-14: a stored run's "N FAILED CALLS" line is not quoted; the first real FAILED line is."""
    runs.both()
    log = tmp_path / "sweep.log"
    log.write_text(
        "sweep started 2026-12-08T13:00:00+00:00\n"
        "2026-12-08T13:00:12.5+00:00 [1/30] pr-base/triage/9001          3 turns    4 calls  12 examined  $0.0500   10.0s  1 FAILED CALLS\n"
        "2026-12-08T13:00:20.1+00:00 [2/30] pr-head/triage/9001          ERROR NotFoundError: model\n"
        "\n2026-12-08T13:00:20.2+00:00 1 of 30 run(s) stored, $0.0500, 20s\n"
        "  FAILED  [2/30] pr-head/triage/9001: NotFoundError: model: claude-sonnet-5-5\n"
    )
    code, d = runs.run("--sweep-status", "1", "--sweep-log", str(log))
    assert code == 2
    assert [r for r in d["reasons"] if r.startswith("sweep log:")] == [
        "sweep log: FAILED  [2/30] pr-head/triage/9001: NotFoundError: model: claude-sonnet-5-5"
    ]


def test_ac14_runs_scored(runs):
    """AC-14: a run the rubric cannot score names the arm and the seed."""
    runs.both()
    runs.edit("pr-base", 9003, _raise="calls.json is not a ledger")
    code, d = runs.run()
    assert code == 2
    assert "runs_scored: baseline seed 9003: RuntimeError: calls.json is not a ledger" in d["reasons"]


def test_ac14_model_matches(runs):
    """AC-14: a run on another model names the arm, the seed and both ids."""
    runs.both()
    runs.edit("pr-head", 9002, model="claude-haiku-4-5-20251001")
    code, d = runs.run()
    assert code == 2
    assert any(r.startswith("model_matches: variant seed 9002: model 'claude-haiku-4-5-20251001'") for r in d["reasons"])


def test_ac14_mode_shape_match_serial(runs):
    """AC-14: a run with shape serial fails mode_shape_match, naming the arm and seed."""
    runs.both()
    runs.edit("pr-head", 9006, shape="serial")
    code, d = runs.run()
    assert code == 2 and any(r.startswith("mode_shape_match: variant seed 9006:") for r in d["reasons"])


def test_ac14_mode_shape_match_mode(runs):
    """AC-14: a deep run where triage is registered fails mode_shape_match."""
    runs.both()
    runs.edit("pr-base", 9010, mode="deep")
    code, d = runs.run()
    assert code == 2 and any(r.startswith("mode_shape_match: baseline seed 9010:") for r in d["reasons"])


def test_ac14_missing_shape_reads_as_fanout(runs):
    """AC-14: a run.json with no shape key, as the stored Sonnet 4.5 runs have, passes mode_shape_match."""
    runs.both()
    for seed in SEEDS:
        runs.edit("pr-base", seed, drop=("shape",))
    runs.edit("pr-head", 9001, shape=None)
    code, d = runs.run()
    assert code == 0 and not integrity(d, "mode_shape_match")


def test_ac14_one_prompt_per_arm(runs):
    """AC-14: two different system prompts in one arm fail one_prompt_per_arm, and the odd one arm_prompt_matches."""
    runs.both()
    (runs.path("pr-head", 9011) / "system-prompt.md").write_text("another prompt")
    code, d = runs.run()
    assert code == 2
    assert "one_prompt_per_arm: variant 2 different system prompts in one arm" in d["reasons"]
    assert any(r.startswith("arm_prompt_matches: variant seed 9011:") for r in d["reasons"])
    assert d["arms"]["variant"]["prompt_sha256"] is None


def test_ac14_arm_prompt_matches(runs):
    """AC-14: one prompt per arm that is not the prompt rebuilt now fails arm_prompt_matches for every seed."""
    runs.both()
    for seed in SEEDS:
        (runs.path("pr-base", seed) / "system-prompt.md").write_text("a stale prompt")
    code, d = runs.run()
    assert code == 2 and not integrity(d, "one_prompt_per_arm")
    (entry,) = integrity(d, "arm_prompt_matches")
    assert entry["arm"] == "baseline" and "seed 9001:" in entry["detail"] and "seed 9015:" in entry["detail"]


def test_ac14_headline_scorable(runs):
    """AC-14: a headline n below 15 names headline_scorable and the uncounted seeds."""
    base = {HEADLINE: [None, None] + [True] * 13, **{g: [True] * 15 for g in GUARDS}}
    runs.arm("pr-base", base)
    runs.arm("pr-head", base)
    code, d = runs.run()
    assert code == 2
    assert "headline_scorable: headline n = 13, not 15: neither arm scored it on seed 9001..9002" in d["reasons"]


class CI:
    """--ci inputs: an overlay of all four files for the head arm, and the expected shas."""

    def __init__(self, runs: Runs, decide):
        self.runs = runs
        files = decide.arm_files("pr-base")
        files = {p: b + f"\nhead edit to {p}\n".encode() for p, b in files.items()}
        decide.sfs.write_overlay(files, config.VARIANTS_DIR / "pr-head")
        self.base_sha = decide.sfs.files_sha(decide.sfs.from_dir(config.BIZDATA_ROOT))
        self.head_sha = decide.sfs.files_sha(files)

    def args(self, base=None, head=None) -> list[str]:
        return [
            "--ci", "--key", "e" * 64, "--expect-prereg-tag-commit", "a" * 40, "--expect-prereg-blob", "c" * 40,
            "--expect-files-sha", f"baseline={base or self.base_sha}",
            "--expect-files-sha", f"variant={head or self.head_sha}",
        ]


def test_ac14_arm_files_match_expected_passes(runs, decide):
    """AC-14: under --ci, the base arm on BizData's files and the head arm on an overlay of all four pass."""
    ci = CI(runs, decide)
    runs.both()
    code, d = runs.run(*ci.args())
    assert code == 0, d["reasons"]
    assert d["arms"]["baseline"]["files_sha"] == ci.base_sha and d["arms"]["variant"]["files_sha"] == ci.head_sha
    assert d["arms"]["variant"]["overridden_skills"] == [
        "assemble-delivery-pack", "house-format", "scope-escalation", "house-format/assets/self-check.md",
    ]
    assert [e["ok"] for e in d["integrity"] if e["check"] == "arm_files_match_expected"] == [True, True]


@pytest.mark.parametrize("arm", ["baseline", "variant"])
def test_ac14_arm_files_match_expected_wrong_sha(runs, decide, arm):
    """AC-14: under --ci, a files sha other than the expected one names the check and the arm."""
    ci = CI(runs, decide)
    runs.both()
    code, d = runs.run(*ci.args(**{"base" if arm == "baseline" else "head": "f" * 64}))
    assert code == 2
    assert any(r.startswith(f"arm_files_match_expected: {arm} ") and "f" * 64 in r for r in d["reasons"])


def test_ac14_arm_files_match_expected_partial_overlay(runs, decide):
    """AC-14: under --ci, a head overlay that lacks one of the four files fails."""
    ci = CI(runs, decide)
    (config.VARIANTS_DIR / "pr-head" / "house-format" / "assets" / "self-check.md").unlink()
    runs.both()
    code, d = runs.run(*ci.args())
    assert code == 2
    assert any(r.startswith("arm_files_match_expected: variant the overlay does not hold all four files") for r in d["reasons"])


def test_ac14_arm_files_match_expected_baseline_overridden(runs, decide):
    """AC-14: under --ci, a baseline run that recorded an overridden Skill fails, naming the seed."""
    ci = CI(runs, decide)
    runs.both()
    runs.edit("pr-base", 9012, overridden_skills=["house-format"])
    code, d = runs.run(*ci.args())
    assert code == 2
    assert "arm_files_match_expected: baseline overridden_skills is not [] on seeds 9012" in d["reasons"]


def test_ac14_ci_requires_its_inputs(runs):
    """AC-14: --ci without the expected shas is a setup failure (exit 3), not a quiet pass."""
    runs.both()
    code, d = runs.run("--ci")
    assert code == 3 and d["outcome"] == "setup_failure" and "--ci needs" in d["reasons"][0]


# -- AC-16 --------------------------------------------------------------------------------


def not_covered(decide, repo, tmp_path, commit=None, blob=None) -> tuple[int, dict]:
    out = tmp_path / "nc" / "decision.json"
    code = decide.main([
        "not-covered", "--files-sha", "9" * 64, "--key", "e" * 64, "--out", str(out),
        "--expect-prereg-tag-commit", commit or repo.rule_commit,
        "--expect-prereg-blob", blob or repo.rev("ceval-prereg:eval/prereg.yaml"),
    ])
    return code, json.loads(out.read_text())


def test_ac16_not_covered(decide, repo, tmp_path, monkeypatch):
    """AC-16: not-covered writes outcome not_covered with the spec's reason and exits 0, at no cost."""
    monkeypatch.setattr(decide, "REPO", repo.path)
    repo.tag()
    code, d = not_covered(decide, repo, tmp_path)
    assert code == 0 and d["outcome"] == "not_covered" and d["exit_code"] == 0
    assert d["reasons"] == [
        "not covered by the triage gate: the four prompt files are byte-identical (" + "9" * 64 + ")"
    ]
    assert d["arms"] is None and d["headline"] is None and d["guards"] is None and d["per_seed"] is None
    assert d["key"] == "e" * 64 and d["cost_usd"]["total"] == 0.0
    assert d["prereg"]["tag_commit"] == repo.rule_commit
    assert set(d) == DECISION_KEYS
    no_absolute_paths(d)


@pytest.mark.parametrize("which", ["commit", "blob"])
def test_ac16_not_covered_prereg_mismatch(decide, repo, tmp_path, monkeypatch, which):
    """AC-16: not-covered exits 2 when the tag is not the commit or blob the base pin expects."""
    monkeypatch.setattr(decide, "REPO", repo.path)
    repo.tag()
    code, d = not_covered(decide, repo, tmp_path, **{which: "0" * 40})
    assert code == 2 and d["outcome"] == "integrity_failure" and prereg_reasons(d)


def test_ac16_not_covered_requires_expectations(decide, tmp_path):
    """AC-16: not-covered refuses to run without the base pin's tag commit and blob."""
    with pytest.raises(SystemExit) as exc:
        decide.main(["not-covered", "--files-sha", "9" * 64, "--key", "k", "--out", str(tmp_path / "d.json")])
    assert exc.value.code == 3


def write_decision(root: Path, run: str, key: str, outcome: str, nested: str = "_temp/skill-gate") -> Path:
    path = root / run / nested / "decision.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": 1, "key": key, "outcome": outcome}))
    return path


def test_ac16_prior_same_key_fail(decide, tmp_path, capsys):
    """AC-16: prior exits 1 for an earlier same-key fail, naming the run from the artifact's nesting."""
    write_decision(tmp_path / "prior", "12344", "k1", "pass")
    write_decision(tmp_path / "prior", "12345", "k1", "fail")
    assert decide.main(["prior", "--key", "k1", "--dir", str(tmp_path / "prior")]) == 1
    out = capsys.readouterr().out
    assert "an earlier run for this exact content fired (run 12345); re-running cannot clear it" in out


@pytest.mark.parametrize(("key", "outcome"), [("k2", "fail"), ("k1", "pass"), ("k1", "integrity_failure"), ("k1", "setup_failure")])
def test_ac16_prior_passes(decide, tmp_path, key, outcome):
    """AC-16: prior exits 0 for a different key, or the same key with only non-fail outcomes."""
    write_decision(tmp_path / "prior", "777", key, outcome)
    assert decide.main(["prior", "--key", "k1", "--dir", str(tmp_path / "prior")]) == 0


def test_ac16_prior_empty_dir_passes(decide, tmp_path):
    """AC-16: no earlier decisions at all (a first run) exits 0."""
    (tmp_path / "prior").mkdir()
    assert decide.main(["prior", "--key", "k1", "--dir", str(tmp_path / "prior")]) == 0


@pytest.mark.parametrize("content", ["{not json", "[1, 2]", None])
def test_ac16_prior_unreadable(decide, tmp_path, content):
    """AC-16: prior exits 3 on unreadable input: a broken decision.json, or no directory at all."""
    root = tmp_path / "prior"
    if content is not None:
        path = root / "1" / "decision.json"
        path.parent.mkdir(parents=True)
        path.write_text(content)
    assert decide.main(["prior", "--key", "k1", "--dir", str(root)]) == 3


PIN_FIELDS = ("ceval_commit", "prereg_version", "prereg_tag", "prereg_tag_commit", "prereg_blob")


def pin(path: Path, **fields) -> Path:
    path.write_text("".join(f"{k}={fields[k]}\n" for k in PIN_FIELDS))
    return path


def v1(repo: Repo) -> dict:
    return {
        "ceval_commit": repo.rule_commit, "prereg_version": 1, "prereg_tag": "ceval-prereg",
        "prereg_tag_commit": repo.rule_commit, "prereg_blob": repo.rev("ceval-prereg:eval/prereg.yaml"),
    }


def v2(repo: Repo) -> dict:
    text = PREREG_TEXT.replace("version: 1\n", "version: 2\n").replace("tag: ceval-prereg ", "tag: ceval-prereg-v2 ")
    commit = repo.commit("register version 2", {"eval/prereg.yaml": text})
    repo.push("main")
    repo.tag("ceval-prereg-v2")
    return {
        "ceval_commit": commit, "prereg_version": 2, "prereg_tag": "ceval-prereg-v2",
        "prereg_tag_commit": commit, "prereg_blob": repo.rev("ceval-prereg-v2:eval/prereg.yaml"),
    }


def check_pin(decide, tmp_path, head: dict, base: dict | None) -> tuple[int, dict]:
    out = tmp_path / "pin" / "decision.json"
    args = ["check-pin", "--head-pin", str(pin(tmp_path / "head-pin", **head)), "--out", str(out)]
    if base is not None:
        args += ["--base-pin", str(pin(tmp_path / "base-pin", **base))]
    code = decide.main(args)
    return code, json.loads(out.read_text())


@pytest.fixture
def pinned(decide, repo, monkeypatch):
    monkeypatch.setattr(decide, "REPO", repo.path)
    repo.tag()
    return repo


@pytest.mark.parametrize("with_base", [True, False])
def test_ac16_check_pin_unchanged_rule(decide, pinned, tmp_path, with_base):
    """AC-16: check-pin passes an unchanged rule, with the base pin and with none (the first pin)."""
    code, d = check_pin(decide, tmp_path, v1(pinned), v1(pinned) if with_base else None)
    assert code == 0 and d["outcome"] == "pass", d["reasons"]


def test_ac16_check_pin_new_version(decide, pinned, tmp_path):
    """AC-16: check-pin passes a properly versioned new rule under its own annotated tag."""
    base = v1(pinned)
    code, d = check_pin(decide, tmp_path, v2(pinned), base)
    assert code == 0, d["reasons"]


def test_ac16_check_pin_changed_blob_same_version(decide, pinned, tmp_path):
    """AC-16: a changed rule blob that keeps version 1 and its tag fails."""
    base = v1(pinned)
    commit = pinned.commit("loosen it", {"eval/prereg.yaml": PREREG_TEXT.replace("alpha: 0.05\n", "alpha: 0.10\n", 1)})
    pinned.push("main")
    head = {**base, "ceval_commit": commit, "prereg_blob": pinned.rev(f"{commit}:eval/prereg.yaml")}
    code, d = check_pin(decide, tmp_path, head, base)
    assert code == 2 and d["outcome"] == "integrity_failure"
    assert any("the version did not rise" in r for r in d["reasons"])
    assert any("but the pin expects" in r for r in d["reasons"])


def test_ac16_check_pin_moved_base_tag(decide, pinned, tmp_path):
    """AC-16: a new rule whose base tag has been force-moved off its recorded commit fails."""
    base = v1(pinned)
    head = v2(pinned)
    pinned.tag("ceval-prereg", ref="HEAD", force=True)
    code, d = check_pin(decide, tmp_path, head, base)
    assert code == 2 and any(r.startswith("check-pin: base tag: tag ceval-prereg is commit") for r in d["reasons"])


def test_ac16_check_pin_wrong_tag_name(decide, pinned, tmp_path):
    """AC-16: a tag name that does not match the version fails."""
    base = v1(pinned)
    head = {**v2(pinned), "prereg_tag": "ceval-prereg-v3"}
    code, d = check_pin(decide, tmp_path, head, base)
    assert code == 2 and any("does not match version 2 (ceval-prereg-v2)" in r for r in d["reasons"])


def test_ac16_check_pin_commit_not_on_origin_main(decide, pinned, tmp_path):
    """AC-16: a ceval_commit that is not on origin/main fails."""
    base = v1(pinned)
    local = pinned.commit("never pushed", {"README.md": "local only\n"})
    head = {**base, "ceval_commit": local}
    code, d = check_pin(decide, tmp_path, head, base)
    assert code == 2 and any(f"ceval_commit {local} is not an ancestor of origin/main" in r for r in d["reasons"])


@pytest.mark.parametrize("text", ["", "ceval_commit=abc\n", "nonsense\n"])
def test_ac16_check_pin_malformed(decide, pinned, tmp_path, text):
    """AC-16: a missing or malformed pin fails with exit 2, naming the pin."""
    (tmp_path / "head-pin").write_text(text)
    out = tmp_path / "pin" / "decision.json"
    code = decide.main(["check-pin", "--head-pin", str(tmp_path / "head-pin"), "--out", str(out)])
    assert code == 2 and json.loads(out.read_text())["reasons"][0].startswith("no valid Ceval pin:")


# -- AC-17 --------------------------------------------------------------------------------


def test_ac17_stored_sonnet_4_5_runs(decide, monkeypatch, tmp_path):
    """AC-17: the 30 stored Sonnet 4.5 triage runs, decided offline: the regression fires.

    Only the prereg and time checks are stubbed: the stored runs predate the tag and have no
    started_at. Everything else -- scoring, counting, the prompt rebuild, mode and shape (the
    stored runs have no shape key) -- runs for real.
    """
    rule = {**RULE, "model": config.SONNET_4_5}
    monkeypatch.setattr(decide, "check_prereg", prereg_ok(decide, rule))
    monkeypatch.setattr(decide, "check_runs_after_prereg", lambda arms, tagger_date: [])
    out = tmp_path / "decision.json"
    code = decide.main(["decide", "--baseline", "baseline", "--variant", "regression", "--out", str(out)])
    d = json.loads(out.read_text())

    assert code == 1 and d["outcome"] == "fail" and d["exit_code"] == 1
    assert all(e["ok"] for e in d["integrity"]), [e for e in d["integrity"] if not e["ok"]]
    h = d["headline"]
    assert h["baseline"] == {"pass": 15, "n": 15} and h["variant"] == {"pass": 2, "n": 15}
    assert h["p"] == pytest.approx(8.7675e-7, rel=1e-4) and h["fired"]

    union = guard(d, "examine.union_matches_triggers")
    assert union["baseline"] == {"pass": 14, "n": 15} and union["variant"] == {"pass": 0, "n": 15}
    assert union["p"] == pytest.approx(1.0315e-7, rel=1e-4)
    assert union["fired"] and union["holm_rank"] == 1
    others = [g for g in d["guards"] if g["criterion"] != "examine.union_matches_triggers"]
    assert len(others) == 11 and all(g["p"] == 1.0 and not g["fired"] for g in others)

    assert d["cost_usd"]["total"] == pytest.approx(2.9403, abs=0.0001)
    assert d["arms"]["variant"]["overridden_skills"] == ["assemble-delivery-pack"]
    assert d["arms"]["baseline"]["runs"] == d["arms"]["variant"]["runs"] == 15
    no_absolute_paths(d)
