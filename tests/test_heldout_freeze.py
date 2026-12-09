"""The judge sha covers what decides a verdict and nothing else, and freeze refuses what it must."""

from __future__ import annotations

import json
import types

import pytest

from eval import config
from rubric import deterministic
from rubric import judge as judge_mod
from rubric.validation import heldout
from tests.fixtures.heldout import helpers


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = helpers.init_repo(tmp_path / "repo")
    monkeypatch.setattr(heldout, "ROOT", root)
    return root


def _redirect(monkeypatch, tmp_path, rel: str) -> None:
    """Hash a temp copy of `rel` with its last character changed, in place of the real file."""
    original = heldout.judge_files
    real = original()[rel]
    text = real.read_text()
    copy = tmp_path / rel.replace("/", "__")
    copy.write_text(text[:-1] + ("x" if text[-1] != "x" else "y"))
    monkeypatch.setattr(heldout, "judge_files", lambda: {**original(), rel: copy})


def test_judge_sha_is_stable():
    assert heldout.judge_sha() == heldout.judge_sha()
    assert len(heldout.judge_sha()) == 64


def test_judge_sha_document_matches_the_format():
    doc = heldout.judge_doc()
    assert set(doc) == {"schema", "judge_model", "files", "source"}
    assert doc["schema"] == 2
    assert doc["judge_model"] == config.JUDGE
    assert list(doc["source"]) == ["rubric.deterministic.Run"]
    expected = json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    assert heldout.judge_sha() == heldout.sha256_bytes(expected.encode("utf-8"))


def test_judge_sha_changes_with_the_judge_model(monkeypatch):
    before = heldout.judge_sha()
    monkeypatch.setattr(config, "JUDGE", "claude-opus-5-5")
    assert heldout.judge_sha() != before


@pytest.mark.parametrize("rel", ["rubric/judge.py", "eval/provider.py"])
def test_judge_sha_changes_with_one_character_of_a_hashed_file(monkeypatch, tmp_path, rel):
    before = heldout.judge_sha()
    _redirect(monkeypatch, tmp_path, rel)
    assert heldout.judge_sha() != before


def test_judge_sha_changes_with_the_run_class_source(monkeypatch):
    before = heldout.judge_sha()

    class Run(deterministic.Run):
        """A different source text is a different evidence loader."""

    monkeypatch.setattr(deterministic, "Run", Run)
    assert heldout.judge_sha() != before


def test_judge_sha_ignores_prices_and_paths(monkeypatch, tmp_path):
    before = heldout.judge_sha()
    monkeypatch.setattr(config, "PRICING", {**config.PRICING, "claude-sonnet-5-5": {"input": 99.0}})
    monkeypatch.setattr(config, "RUNS_DIR", tmp_path)
    assert heldout.judge_sha() == before


def test_judge_sha_files_follow_the_judge_imports(monkeypatch):
    files = heldout.judge_files()
    assert {"rubric/judge.py", "eval/provider.py"} <= set(files)
    assert "eval/config.py" not in files

    first_party = types.ModuleType("stub_first_party")
    first_party.__file__ = str(config.CEVAL_ROOT / "scorecard" / "store.py")
    third_party = types.ModuleType("stub_third_party")
    third_party.__file__ = str(
        config.CEVAL_ROOT / ".venv" / "lib" / "python3.12" / "site-packages" / "stub" / "__init__.py"
    )
    monkeypatch.setattr(judge_mod, "stub_first_party", first_party, raising=False)
    monkeypatch.setattr(judge_mod, "stub_third_party", third_party, raising=False)

    files = heldout.judge_files()
    assert "scorecard/store.py" in files
    assert not any("site-packages" in rel for rel in files)


def test_freeze_writes_the_format(repo):
    helpers.in_sample(repo, no_verdict=0)
    printed = heldout.freeze()

    record = json.loads((repo / heldout.FREEZE).read_text())
    assert set(record) == {
        "judge_sha", "judge_model", "files", "source", "frozen_at", "base_commit",
        "in_sample_no_verdict", "no_verdict_ruling",
    }
    assert record["judge_sha"] == heldout.judge_sha() == printed["judge_sha"]
    assert record["judge_model"] == "claude-sonnet-5-5"
    assert {"eval/provider.py", "rubric/judge.py"} <= set(record["files"])
    assert record["source"] == ["rubric.deterministic.Run"]
    assert record["base_commit"] == helpers.git(repo, "rev-parse", "HEAD")
    assert record["in_sample_no_verdict"] == 0
    assert record["no_verdict_ruling"] is None


def test_freeze_refuses_a_second_freeze(repo):
    helpers.in_sample(repo)
    heldout.freeze()
    before = (repo / heldout.FREEZE).read_bytes()
    assert helpers.cli().main(["freeze"]) == 2
    assert (repo / heldout.FREEZE).read_bytes() == before


def test_freeze_refuses_another_judge_model(repo, monkeypatch, capsys):
    helpers.in_sample(repo)
    monkeypatch.setattr(config, "JUDGE", "claude-opus-5-5")
    assert helpers.cli().main(["freeze"]) == 2
    assert not (repo / heldout.FREEZE).exists()
    assert "refused: config.JUDGE" in capsys.readouterr().err


def test_freeze_refuses_missing_verdicts_without_a_ruling(repo, capsys):
    helpers.in_sample(repo, no_verdict=1)
    assert helpers.cli().main(["freeze"]) == 2
    assert not (repo / heldout.FREEZE).exists()
    assert "no_verdict 1" in capsys.readouterr().err

    assert helpers.cli().main(["freeze", "--ruling", "   "]) == 2
    assert not (repo / heldout.FREEZE).exists()


def test_freeze_refuses_missing_verdicts_stores_the_ruling(repo):
    helpers.in_sample(repo, no_verdict=1)
    assert helpers.cli().main(["freeze", "--ruling", "run log 2026-12-09 ruling 3"]) == 0
    record = json.loads((repo / heldout.FREEZE).read_text())
    assert record["in_sample_no_verdict"] == 1
    assert record["no_verdict_ruling"] == "run log 2026-12-09 ruling 3"


def test_freeze_refuses_without_the_in_sample_result(repo):
    assert helpers.cli().main(["freeze"]) == 2
    assert not (repo / heldout.FREEZE).exists()


def test_report_without_a_freeze_says_so(repo, capsys):
    assert helpers.cli().main(["report"]) == 0
    captured = capsys.readouterr()
    assert "not frozen" in captured.out
    assert "WARNING" not in captured.err


# --- a judge changed after the freeze (AC-4) ----------------------------------------------------


@pytest.fixture(scope="module")
def staged(tmp_path_factory):
    """Two repositories: one through the dry run, unbuilt, and one built and labelled."""
    base = tmp_path_factory.mktemp("changed")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(heldout, "ROOT", base / "unbuilt" / "repo")
        helpers.stage(base / "unbuilt" / "repo")
        mp.setattr(heldout, "ROOT", base / "labelled" / "repo")
        helpers.stage(base / "labelled" / "repo", labelled=True)
    return base


@pytest.fixture
def changed(staged, tmp_path, monkeypatch):
    """The provider's bytes differ from the frozen judge's, and any provider request is counted."""
    import shutil

    from eval import provider

    shutil.copytree(staged, tmp_path / "staged")
    _redirect(monkeypatch, tmp_path, "eval/provider.py")
    calls = {"n": 0}

    def fake(*_args, **_kwargs):
        calls["n"] += 1
        raise AssertionError("a gated step asked for a provider")

    monkeypatch.setattr(provider, "get", fake)

    def at(which: str):
        root = tmp_path / "staged" / which / "repo"
        monkeypatch.setattr(heldout, "ROOT", root)
        return root

    return at, calls


def _files(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file() and ".git" not in p.parts}


def test_changed_judge_report_warns_and_exits_zero(changed, capsys):
    at, calls = changed
    at("labelled")
    assert helpers.cli().main(["report"]) == 0
    captured = capsys.readouterr()
    frozen = json.loads(heldout.path(heldout.FREEZE).read_text())["judge_sha"]
    assert f"differs from frozen {frozen}" in captured.err and "WARNING: judge sha" in captured.err
    assert f"applies to {frozen} only" in captured.err
    assert captured.out and calls["n"] == 0


@pytest.mark.parametrize("command,which", [("score", "labelled"), ("agree", "labelled"), ("build", "unbuilt")])
def test_changed_judge_refuses(changed, capsys, command, which):
    at, calls = changed
    root = at(which)
    before = _files(root)
    assert helpers.cli().main([command]) == 2
    assert "differs from frozen" in capsys.readouterr().err
    assert _files(root) == before
    assert calls["n"] == 0
