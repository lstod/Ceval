"""`score`: the frozen judge, once per (run, batch), appended as it goes, only after labelling (AC-19)."""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

import pytest

from eval import config, provider
from rubric.validation import heldout

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures" / "heldout"))
import helpers  # noqa: E402


class FakeProvider:
    """Answers every criterion in the prompt as passed, except those in `skip`; can fail after N calls."""

    name = "fake"

    def __init__(self, skip=(), fail_after=None):
        self.calls = 0
        self.skip = set(skip)
        self.fail_after = fail_after

    def converse(self, *, model, system, messages, tools=None, max_tokens=4096, temperature=0.0, force_tool=None):
        if self.fail_after is not None and self.calls >= self.fail_after:
            raise RuntimeError("overloaded, and out of retries")
        self.calls += 1
        prompt = messages[0]["content"][0]["text"]
        criteria = re.findall(r"^## (judge\.\S+)$", prompt, re.M)
        verdicts = [{"criterion": c, "passed": True, "reason": "met", "quotation": "a span"}
                    for c in criteria if c not in self.skip]
        return provider.Reply(
            text="", tool_uses=[provider.ToolUse(id="t", name="score", input={"verdicts": verdicts})],
            usage=provider.Usage(input_tokens=1000, output_tokens=100),
        )


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    root = tmp_path_factory.mktemp("score-built") / "repo"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(heldout, "ROOT", root)
        return helpers.stage(root, build=True)


@pytest.fixture(scope="module")
def labelled(tmp_path_factory):
    root = tmp_path_factory.mktemp("score-labelled") / "repo"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(heldout, "ROOT", root)
        return helpers.stage(root, labelled=True)


def _copy(template: Path, tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "repo"
    shutil.copytree(template, root)
    monkeypatch.setattr(heldout, "ROOT", root)
    return root


@pytest.fixture
def repo(labelled, tmp_path, monkeypatch):
    return _copy(labelled, tmp_path, monkeypatch)


def _use(monkeypatch, fake: FakeProvider) -> FakeProvider:
    monkeypatch.setattr(provider, "get", lambda name=None: fake)
    return fake


def _needed() -> set[tuple[str, str]]:
    return {(r["run"], r["batch"]) for r in heldout.read_set()}


def test_score_judges_each_run_and_batch_once(repo, monkeypatch):
    fake = _use(monkeypatch, FakeProvider())
    assert helpers.cli().main(["score"]) == 0
    log = heldout.read_judge_log()
    assert fake.calls == len(_needed()) == len(log)
    assert {(r["run"], r["batch"]) for r in log} == _needed()
    rows = heldout.read_set()
    assert sorted(v["pair_id"] for r in log for v in r["verdicts"]) == sorted(r["pair_id"] for r in rows)
    frozen = json.loads((repo / heldout.FREEZE).read_text())["judge_sha"]
    for r in log:
        assert set(r) == {"run", "batch", "judge_sha", "judge_model", "scored_at", "usage", "cost_usd", "verdicts"}
        assert r["judge_sha"] == frozen and r["judge_model"] == config.JUDGE == "claude-sonnet-5-5"
        assert r["cost_usd"] > 0 and r["usage"]["input_tokens"] == 1000
        for v in r["verdicts"]:
            assert set(v) == {"pair_id", "criterion", "passed", "judge_error", "reason", "quotation"}
            assert v["passed"] is True and v["judge_error"] is False


def test_score_keeps_only_the_criteria_in_the_set(repo, monkeypatch):
    _use(monkeypatch, FakeProvider())
    heldout.score()
    by_key: dict = {}
    for row in heldout.read_set():
        by_key.setdefault((row["run"], row["batch"]), set()).add(row["criterion"])
    for r in heldout.read_judge_log():
        assert {v["criterion"] for v in r["verdicts"]} == by_key[(r["run"], r["batch"])]


def test_score_resumes_without_rescoring(repo, monkeypatch):
    first = _use(monkeypatch, FakeProvider(fail_after=3))
    with pytest.raises(RuntimeError, match="overloaded"):
        heldout.score()
    assert first.calls == 3 and len(heldout.read_judge_log()) == 3
    kept = (repo / heldout.JUDGE_LOG).read_text()

    second = _use(monkeypatch, FakeProvider())
    out = heldout.score()
    assert out["already_recorded"] == 3 and second.calls == len(_needed()) - 3
    assert (repo / heldout.JUDGE_LOG).read_text().startswith(kept)
    keys = [(r["run"], r["batch"]) for r in heldout.read_judge_log()]
    assert len(keys) == len(set(keys)) == len(_needed())

    third = _use(monkeypatch, FakeProvider())
    assert heldout.score()["calls"] == 0 and third.calls == 0


def test_score_marks_the_no_verdict_sentinel(repo, monkeypatch):
    skipped = heldout.read_set()[0]["criterion"]
    _use(monkeypatch, FakeProvider(skip={skipped}))
    heldout.score()
    verdicts = [v for r in heldout.read_judge_log() for v in r["verdicts"]]
    errors = [v for v in verdicts if v["judge_error"]]
    assert errors and all(v["criterion"] == skipped for v in errors)
    assert all(v["passed"] is False and v["reason"] == heldout.NO_VERDICT for v in errors)
    assert all(not v["judge_error"] for v in verdicts if v["criterion"] != skipped)


def test_score_refuses_without_finished_labels(built, tmp_path, monkeypatch, capsys):
    root = _copy(built, tmp_path, monkeypatch)
    fake = _use(monkeypatch, FakeProvider())
    assert helpers.cli().main(["score"]) == 2
    assert "the labels are not finished" in capsys.readouterr().err
    assert fake.calls == 0 and not (root / heldout.JUDGE_LOG).exists()


def test_score_refuses_with_one_chunk_unlabelled(repo, monkeypatch, capsys):
    (repo / heldout.labels_rel("b", 2, 1, audit=True)).unlink()
    (repo / heldout.labels_rel("b", 2, 1)).unlink()
    fake = _use(monkeypatch, FakeProvider())
    assert helpers.cli().main(["score"]) == 2
    assert "labeller b chunk 2 has no attempt" in capsys.readouterr().err
    assert fake.calls == 0 and not (repo / heldout.JUDGE_LOG).exists()
