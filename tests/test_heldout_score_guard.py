"""score.py passes over held-out source runs and refuses to score one by name; mark fences them."""

from __future__ import annotations

import argparse
import importlib.util
import json

import pytest

from eval import config
from rubric.validation import heldout
from tests.fixtures.heldout import helpers

MESSAGE = "is a held-out run (rubric/validation/heldout.jsonl); score it with scripts/heldout.py"


@pytest.fixture
def score():
    spec = importlib.util.spec_from_file_location("_score", helpers.CEVAL / "scripts" / "score.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(root, variant, seed, slug="sonnet-5-5"):
    d = root / "runs" / variant / "deep" / "fanout" / slug / str(seed)
    d.mkdir(parents=True)
    (d / "run.json").write_text(json.dumps({"seed": seed, "variant": variant}))
    return d


def _args(**kw):
    base = dict(run=None, variant=None, mode=None, model=None, shape=None)
    return argparse.Namespace(**{**base, **kw})


def test_find_runs_skips_marked_and_keeps_unmarked(score, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUNS_DIR", tmp_path / "runs")
    old = _run(tmp_path, "baseline", 9001, slug="sonnet-4-5")
    new = _run(tmp_path, "baseline", 9016)
    unmarked = _run(tmp_path, "regression", 9016)
    (new / "HELDOUT").write_text(heldout.MARKER_TEXT)

    found = score.find_runs(_args())
    assert old in found
    assert unmarked in found
    assert new not in found
    assert score.find_runs(_args(mode="deep", model="sonnet-5-5")) == [unmarked]


def test_run_flag_on_a_marked_run_exits_2(score, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "RUNS_DIR", tmp_path / "runs")
    new = _run(tmp_path, "baseline", 9016)
    (new / "HELDOUT").write_text(heldout.MARKER_TEXT)

    with pytest.raises(SystemExit) as exc:
        score.find_runs(_args(run=str(new)))
    assert exc.value.code == 2
    assert capsys.readouterr().err.strip() == f"refused: {new} {MESSAGE}"


def test_run_flag_on_an_unmarked_run_is_scored(score, tmp_path):
    unmarked = _run(tmp_path, "baseline", 9001, slug="sonnet-4-5")
    assert score.find_runs(_args(run=str(unmarked))) == [unmarked]


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.setattr(heldout, "ROOT", root)
    return root


def test_mark_writes_both_variants(repo):
    dirs = [_run(repo, v, s) for s in (9016, 9017) for v in ("baseline", "regression")]
    assert helpers.cli().main(["mark", "--seeds", "9016", "9017"]) == 0
    for d in dirs:
        assert (d / "HELDOUT").read_text() == heldout.MARKER_TEXT
    assert heldout.marked_sources() == sorted(d.relative_to(repo).as_posix() for d in dirs)


def test_mark_refuses_a_missing_run_and_writes_nothing(repo, capsys):
    base = _run(repo, "baseline", 9016)
    assert helpers.cli().main(["mark", "--seeds", "9016"]) == 2
    assert not (base / "HELDOUT").exists()
    assert "regression/deep/fanout/sonnet-5-5/9016 has no run.json" in capsys.readouterr().err


def test_mark_refuses_an_already_marked_run(repo):
    base = _run(repo, "baseline", 9016)
    reg = _run(repo, "regression", 9016)
    (reg / "HELDOUT").write_text("earlier\n")
    assert helpers.cli().main(["mark", "--seeds", "9016"]) == 2
    assert not (base / "HELDOUT").exists()
    assert (reg / "HELDOUT").read_text() == "earlier\n"
