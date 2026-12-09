"""scripts/validate_judge.py against a stubbed judge: which runs it judges, and what it writes."""

from __future__ import annotations

import hashlib
import importlib.util
import inspect
import json
import shutil
import sys
from pathlib import Path

import pytest

from eval import config
from eval.provider import Usage
from rubric import judge as judge_mod
from rubric.validation import mutations

ROOT = Path(__file__).resolve().parents[1]
LABELS = ROOT / "rubric" / "validation" / "labels.jsonl"
SENTINEL = "the judge returned no verdict for this criterion"


@pytest.fixture
def vj():
    spec = importlib.util.spec_from_file_location("_validate_judge", ROOT / "scripts" / "validate_judge.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Stub:
    """Stands in for rubric.judge.judge: answers every criterion in the batches asked for."""

    def __init__(self, vj, answer=lambda run, criterion: (True, "stub")):
        self.vj = vj
        self.answer = answer
        self.calls: list[dict] = []

    def __call__(self, run, provider_name=None, model=None, batches=None):
        rel = self.vj._relative(run.path)
        self.calls.append({"run": rel, "provider_name": provider_name, "model": model, "batches": batches})
        verdicts = []
        for name, criteria in judge_mod.BATCHES:
            if batches and name not in batches:
                continue
            for cid, _ in criteria:
                passed, reason = self.answer(rel, cid)
                verdicts.append(judge_mod.Verdict(cid, passed, reason, ""))
        return verdicts, Usage(1000, 100, 0, 0), model


def _refuse(*_args, **_kwargs):
    raise AssertionError("the judge must not be called")


def _run(monkeypatch, vj, *argv):
    monkeypatch.setattr(sys, "argv", ["validate_judge.py", *map(str, argv)])
    return vj.main()


def _hash_runs() -> dict[str, str]:
    return {
        p.relative_to(config.RUNS_DIR).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(config.RUNS_DIR.rglob("*"))
        if p.is_file()
    }


def test_labels_point_at_stored_runs():
    labels = [json.loads(line) for line in LABELS.read_text().splitlines() if line.strip()]
    assert len(labels) == 7
    for label in labels:
        assert (ROOT / label["run"] / "run.json").exists(), label["run"]


def test_sentinel_matches_the_judge():
    assert SENTINEL in inspect.getsource(judge_mod.judge)


def test_missing_run_is_fatal(monkeypatch, tmp_path, capsys, vj):
    old = tmp_path / "old-labels.jsonl"
    old.write_text(
        json.dumps({
            "run": "runs/baseline/deep/haiku-4-5/9001",
            "criterion": "judge.all_trigger_lists_written_out",
            "expected": False,
            "why": "stale path",
        }) + "\n"
    )
    out = tmp_path / "out.json"
    monkeypatch.setattr(judge_mod, "judge", _refuse)

    assert _run(monkeypatch, vj, "--labels", old, "--out", out) == 2
    err = capsys.readouterr().err
    assert "missing run: runs/baseline/deep/haiku-4-5/9001" in err
    assert err.count("missing run:") == 1
    assert not out.exists()


@pytest.mark.parametrize("exists", [False, True])
def test_run_outside_the_repo_is_refused(monkeypatch, tmp_path, capsys, vj, exists):
    elsewhere = tmp_path / "elsewhere" / "9001"
    if exists:
        shutil.copytree(config.RUNS_DIR / "baseline" / "deep" / "fanout" / "haiku-4-5" / "9001", elsewhere)
        assert (elsewhere / "run.json").exists()
    labels = tmp_path / "labels.jsonl"
    labels.write_text(
        json.dumps({
            "run": str(elsewhere),
            "criterion": "judge.all_trigger_lists_written_out",
            "expected": False,
            "why": "outside the repository",
        }) + "\n"
    )
    out = tmp_path / "out.json"
    monkeypatch.setattr(judge_mod, "judge", _refuse)

    assert _run(monkeypatch, vj, "--labels", labels, "--out", out) == 2
    err = capsys.readouterr().err
    assert f"missing run: {elsewhere}" in err
    assert err.count("missing run:") == 1
    assert not out.exists()


def test_missing_source_is_reported_with_the_other_missing_runs(monkeypatch, tmp_path, capsys, vj):
    old = tmp_path / "old-labels.jsonl"
    old.write_text(
        json.dumps({
            "run": "runs/baseline/deep/haiku-4-5/9001",
            "criterion": "judge.all_trigger_lists_written_out",
            "expected": False,
            "why": "stale path",
        }) + "\n"
    )
    out = tmp_path / "out.json"
    monkeypatch.setattr(judge_mod, "judge", _refuse)

    assert _run(
        monkeypatch, vj, "--labels", old, "--source", "runs/baseline/deep/sonnet-4-5/9001", "--out", out
    ) == 2
    err = capsys.readouterr().err
    assert err.count("missing run: runs/baseline/deep/haiku-4-5/9001") == 1
    assert err.count("missing run: runs/baseline/deep/sonnet-4-5/9001") == 1
    assert err.count("missing run:") == 2
    assert not out.exists()


def test_default_source_from_another_directory(monkeypatch, tmp_path, vj):
    monkeypatch.chdir(tmp_path)
    stub = Stub(vj)
    monkeypatch.setattr(judge_mod, "judge", stub)
    out = tmp_path / "out.json"

    assert _run(monkeypatch, vj, "--out", out) == 0
    assert vj.SOURCE == "runs/baseline/deep/fanout/sonnet-4-5/9001"
    assert vj.SOURCE in vj.__doc__
    result = json.loads(out.read_text())
    assert result["summary"]["pairs"] == 15
    assert len({c["run"] for c in stub.calls}) == 11


def test_relative_labels_resolve_against_the_repo(monkeypatch, tmp_path, vj):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(judge_mod, "judge", Stub(vj))
    out = tmp_path / "out.json"

    assert _run(monkeypatch, vj, "--labels", "rubric/validation/labels.jsonl", "--out", out) == 0
    rows = json.loads(out.read_text())["rows"]
    assert sum(r["kind"] == "hand" for r in rows) == 7


def test_in_place_no_writes_under_runs(monkeypatch, tmp_path, vj):
    before = _hash_runs()
    monkeypatch.setattr(judge_mod, "judge", Stub(vj))
    out = tmp_path / "out.json"

    assert _run(monkeypatch, vj, "--out", out) == 0
    assert _hash_runs() == before

    rows = json.loads(out.read_text())["rows"]
    assert len(rows) == 15
    assert sum(r["kind"] == "hand" for r in rows) == 7
    injected = [r for r in rows if r["kind"] == "injected"]
    assert [r["run"] for r in injected] == [
        f"runs/_validation/{m.name}/deep/mutated/9001" for m in mutations.MUTATIONS
    ]


def test_default_output_is_named_for_the_model(monkeypatch, tmp_path, vj):
    monkeypatch.setattr(vj, "VALIDATION", tmp_path)
    stub = Stub(vj)
    monkeypatch.setattr(judge_mod, "judge", stub)

    assert _run(monkeypatch, vj, "--model", "sonnet-5-5") == 0
    written = tmp_path / "agreement-sonnet-5-5.json"
    assert json.loads(written.read_text())["summary"]["judge_model"] == "claude-sonnet-5-5"
    assert {c["model"] for c in stub.calls} == {"claude-sonnet-5-5"}

    assert _run(monkeypatch, vj, "--model", "haiku") == 0
    assert json.loads((tmp_path / "agreement-haiku-4-5.json").read_text())["summary"]["judge_model"] == config.HAIKU


def test_default_model_is_the_judge(monkeypatch, tmp_path, vj):
    monkeypatch.setattr(vj, "VALIDATION", tmp_path)
    monkeypatch.setattr(judge_mod, "judge", Stub(vj))

    assert _run(monkeypatch, vj) == 0
    assert json.loads((tmp_path / "agreement-sonnet-5-5.json").read_text())["summary"]["judge_model"] == config.JUDGE


def test_existing_output_is_refused(monkeypatch, capsys, vj):
    monkeypatch.setattr(judge_mod, "judge", _refuse)
    stored = ROOT / "rubric" / "validation" / "agreement-sonnet-4-5.json"
    before = stored.read_bytes()

    assert _run(monkeypatch, vj, "--model", "sonnet-4-5") == 1
    assert (
        "rubric/validation/agreement-sonnet-4-5.json exists; pass --overwrite to replace it"
        in capsys.readouterr().err
    )
    assert stored.read_bytes() == before


def test_overwrite_replaces(monkeypatch, tmp_path, vj):
    monkeypatch.setattr(judge_mod, "judge", Stub(vj))
    out = tmp_path / "out.json"
    out.write_text("{}")

    assert _run(monkeypatch, vj, "--out", out) == 1
    assert out.read_text() == "{}"
    assert _run(monkeypatch, vj, "--out", out, "--overwrite") == 0
    assert json.loads(out.read_text())["summary"]["pairs"] == 15


def test_report(monkeypatch, tmp_path, capsys, vj):
    monkeypatch.setattr(judge_mod, "judge", _refuse)

    assert _run(monkeypatch, vj, "--report", "--model", "sonnet-4-5") == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed == json.loads((ROOT / "rubric" / "validation" / "agreement-sonnet-4-5.json").read_text())

    monkeypatch.setattr(vj, "VALIDATION", tmp_path)
    assert _run(monkeypatch, vj, "--report", "--model", "sonnet-5-5") == 1


def test_written_paths_are_repo_relative(monkeypatch, tmp_path, vj):
    monkeypatch.setattr(judge_mod, "judge", Stub(vj))
    out = tmp_path / "out.json"

    assert _run(monkeypatch, vj, "--out", out) == 0
    result = json.loads(out.read_text())
    runs = [r["run"] for r in result["rows"]] + [d["run"] for d in result["summary"]["disagreements"]]
    assert result["summary"]["disagreements"]
    for run in runs:
        assert run.startswith("runs/")
        assert "\\" not in run and not Path(run).is_absolute()


def test_no_verdict_is_disagreement(monkeypatch, tmp_path, vj):
    target = ("runs/_validation/cause_story/deep/mutated/9001", "judge.cause_grounded_or_declared")

    def answer(run, criterion):
        if (run, criterion) == target:
            return False, SENTINEL
        return False, "stub"

    monkeypatch.setattr(judge_mod, "judge", Stub(vj, answer))
    out = tmp_path / "out.json"

    assert _run(monkeypatch, vj, "--out", out) == 0
    result = json.loads(out.read_text())
    (row,) = [r for r in result["rows"] if (r["run"], r["criterion"]) == target]
    assert row["expected"] is False
    assert row["judge_said"] is False
    assert row["agreed"] is False
    assert result["summary"]["no_verdict"] == 1
    assert result["summary"]["sensitivity"]["caught"] == result["summary"]["sensitivity"]["of"] - 1
    assert any((d["run"], d["criterion"]) == target for d in result["summary"]["disagreements"])


@pytest.mark.parametrize(
    ("model", "error"),
    [("claude-3-5-haiku-20241022", ValueError), ("claude-sonnet-4-6", KeyError)],
)
def test_model_resolved_before_any_judge_call(monkeypatch, tmp_path, vj, model, error):
    monkeypatch.setattr(judge_mod, "judge", _refuse)
    with pytest.raises(error):
        _run(monkeypatch, vj, "--model", model, "--out", tmp_path / "out.json")
    assert not (tmp_path / "out.json").exists()


def test_provider_flag_parses(monkeypatch, tmp_path, vj):
    stub = Stub(vj)
    monkeypatch.setattr(judge_mod, "judge", stub)

    assert _run(monkeypatch, vj, "--model", "sonnet-5-5", "--provider", "anthropic", "--out", tmp_path / "o.json") == 0
    assert stub.calls
    assert {(c["provider_name"], c["model"]) for c in stub.calls} == {("anthropic", "claude-sonnet-5-5")}
