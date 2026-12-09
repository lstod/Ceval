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
import sys
from datetime import datetime, timedelta, timezone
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

    def both(self, headline=(15, 15), guards: dict | None = None, label_b="pr-base", label_v="pr-head") -> None:
        base, var = {}, {}
        base[HEADLINE], var[HEADLINE] = values(*headline)
        for g in GUARDS:
            base[g], var[g] = values(*(guards or {}).get(g, (15, 15)))
        self.arm(label_b, base)
        self.arm(label_v, var)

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


def no_absolute_paths(decision: dict) -> None:
    for s in strings(decision):
        assert not s.startswith("/"), s
        assert "/Users/" not in s and "/home/" not in s, s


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
    runs.arm("pr-head", cols, _raise=f"no such file {ROOT}/runs/x and /home/runner/work/y and /Users/z/q")
    code, d = runs.run()
    assert code == 2
    assert any(r.startswith("runs_scored: variant seed 9001:") for r in d["reasons"])
    no_absolute_paths(d)
