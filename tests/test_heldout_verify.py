"""`verify` (AC-20): exit 0 on a repository taken through every step, then exit 1 naming the first
violation when each check is broken in turn."""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

import pytest

from eval import provider
from rubric.validation import heldout

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures" / "heldout"))
import helpers  # noqa: E402

# After every fixture audit has finished, whenever the suite runs.
SCORED_AT = "2030-01-01T00:00:00Z"


class FakeProvider:
    name = "fake"

    def converse(self, *, model, system, messages, tools=None, max_tokens=4096, temperature=0.0, force_tool=None):
        prompt = messages[0]["content"][0]["text"]
        criteria = re.findall(r"^## (judge\.\S+)$", prompt, re.M)
        verdicts = [{"criterion": c, "passed": True, "reason": "met", "quotation": "a span"} for c in criteria]
        return provider.Reply(
            text="", tool_uses=[provider.ToolUse(id="t", name="score", input={"verdicts": verdicts})],
            usage=provider.Usage(input_tokens=1000, output_tokens=100),
        )


def finish(root: Path) -> None:
    """Score, agree, and commit each, on a labelled staged repository at heldout.ROOT."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(provider, "get", lambda name=None: FakeProvider())
        mp.setattr(heldout, "utc_now", lambda: SCORED_AT)
        heldout.score()
    helpers.commit(root, "judge", heldout.JUDGE_LOG)
    heldout.agree()
    helpers.commit(root, "agreement", heldout.AGREEMENT)


@pytest.fixture(scope="module")
def passing(tmp_path_factory):
    root = tmp_path_factory.mktemp("verify") / "repo"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(heldout, "ROOT", root)
        helpers.stage(root, labelled=True)
        finish(root)
    return root


@pytest.fixture
def repo(passing, tmp_path, monkeypatch):
    root = tmp_path / "repo"
    shutil.copytree(passing, root)
    monkeypatch.setattr(heldout, "ROOT", root)
    return root


def _fails(capsys, name: str) -> str:
    assert helpers.cli().main(["verify"]) == 1
    err = capsys.readouterr().err
    assert err.startswith(f"verify failed: {name}"), err
    return err


def _edit_json(root: Path, rel: str, change) -> None:
    target = root / rel
    data = json.loads(target.read_text())
    change(data)
    target.write_text(json.dumps(data, indent=2) + "\n")


def test_verify_passes(repo, capsys):
    assert helpers.cli().main(["verify"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["base"] == helpers.git(repo, "rev-parse", "main")
    assert out["build_commit"] == heldout.resolve(heldout.SHA)


# --- base and commits ------------------------------------------------------------------------------


def test_base_without_the_in_sample_result(repo, capsys):
    helpers.git(repo, "branch", "-f", "main", "main~1")
    _fails(capsys, "base:")


def test_base_without_main(repo, capsys):
    helpers.git(repo, "branch", "-D", "main")
    _fails(capsys, "base:")


def test_build_record_names_another_freeze_commit(repo, capsys):
    _edit_json(repo, heldout.BUILD, lambda d: d.update(freeze_commit="0" * 40))
    _fails(capsys, "commits:")


def test_agreement_names_another_build_commit(repo, capsys):
    _edit_json(repo, heldout.AGREEMENT, lambda d: d["set"].update(build_commit="0" * 40))
    _fails(capsys, "commits:")


def test_freeze_file_added_twice(repo, capsys):
    helpers.git(repo, "rm", "-q", heldout.FREEZE)
    helpers.git(repo, "commit", "-q", "-m", "remove the freeze")
    helpers.git(repo, "checkout", "-q", "HEAD~1", "--", heldout.FREEZE)
    helpers.git(repo, "commit", "-q", "-m", "add it again")
    err = _fails(capsys, "commits:")
    assert "cannot resolve the commit adding" in err


# --- the judge and the gates -----------------------------------------------------------------------


def test_judge_file_changed_after_the_freeze(repo, capsys):
    (repo / "rubric" / "judge.py").write_text("# a later edit\n")
    helpers.commit(repo, "edit the judge", "rubric/judge.py")
    _fails(capsys, "judge:")


def test_judge_sha_moved(repo, capsys, monkeypatch):
    monkeypatch.setattr(heldout, "judge_sha", lambda: "f" * 64)
    _fails(capsys, "judge:")


def test_sha_gate(repo, capsys):
    s = repo / heldout.SET
    s.write_text(s.read_text().replace('"chunk": 1', '"chunk": 2', 1))
    _fails(capsys, "gates:")


def test_missing_verdicts_without_a_ruling(repo, capsys):
    _edit_json(repo, heldout.FREEZE, lambda d: d.update(in_sample_no_verdict=1, no_verdict_ruling=None))
    _fails(capsys, "gates:")


# --- ancestry --------------------------------------------------------------------------------------


def test_dry_run_rewritten_without_needing_9018(repo, capsys):
    _edit_json(repo, heldout.DRYRUN, lambda d: d.update(computed_at="2030-01-02T00:00:00Z"))
    helpers.commit(repo, "a second dry run", heldout.DRYRUN)
    _fails(capsys, "ancestry:")


def test_9018_run_the_dry_run_did_not_ask_for(repo, capsys):
    rel = heldout.source_rel("baseline", 9018)
    helpers.write_json(repo / rel / "run.json", {"seed": 9018})
    (repo / rel / heldout.MARKER).write_text("held out\n")
    helpers.commit(repo, "a 9018 run", rel)
    _fails(capsys, "ancestry:")


def test_marker_added_apart_from_its_run(repo, capsys):
    rel = heldout.marked_sources()[0]
    helpers.git(repo, "rm", "-q", f"{rel}/{heldout.MARKER}")
    helpers.git(repo, "commit", "-q", "-m", "drop a marker")
    helpers.git(repo, "checkout", "-q", "HEAD~1", "--", f"{rel}/{heldout.MARKER}")
    helpers.git(repo, "commit", "-q", "-m", "restore it")
    _fails(capsys, "ancestry:")


def test_labels_committed_after_the_judge(repo, capsys):
    extra = repo / heldout.LABELS / "late.txt"
    extra.write_text("late\n")
    helpers.commit(repo, "late labels", heldout.LABELS)
    _fails(capsys, "ancestry:")


# --- the build commit's paths and the kit ----------------------------------------------------------


def test_later_edit_to_the_blind_kit(repo, capsys):
    guide = repo / heldout.BLIND / heldout.GUIDE
    guide.write_text(guide.read_text() + "\nOne more line.\n")
    helpers.commit(repo, "edit the guide", heldout.BLIND)
    _fails(capsys, "no-change:")


def test_tampered_kit_sha256(repo, capsys):
    _edit_json(repo, heldout.BUILD, lambda d: d["kit_sha256"].update(cases_manifest="0" * 64))
    _fails(capsys, "kit sha:")


# --- the set, the kit, the labels and their timing ---------------------------------------------------


def test_set_names_a_copy_that_is_gone(repo, capsys):
    copy = next(r["run"] for r in heldout.read_set() if r["origin"] != "natural")
    shutil.rmtree(repo / copy)
    _fails(capsys, "schema:")


def test_chunks_file_drops_a_case(repo, capsys):
    _edit_json(repo, f"{heldout.BLIND}/{heldout.CHUNKS_FILE}", lambda d: d["1"].pop())
    _fails(capsys, "blind:")


def test_missing_audit(repo, capsys):
    (repo / heldout.labels_rel("a", 1, 1, audit=True)).unlink()
    _fails(capsys, "labels:")


def test_labelling_started_before_the_build_commit(repo, capsys):
    _edit_json(repo, heldout.labels_rel("b", 1, 1, audit=True), lambda d: d.update(started_at="2026-12-09T09:00:00Z"))
    _fails(capsys, "timing:")


def test_scored_before_labelling_finished(repo, capsys):
    log = repo / heldout.JUDGE_LOG
    rows = [json.loads(line) for line in log.read_text().splitlines()]
    rows[0]["scored_at"] = "2026-01-01T00:00:00Z"
    log.write_text("".join(json.dumps(r) + "\n" for r in rows))
    _fails(capsys, "scored:")


# --- runs, paths, home paths and the scorecard ------------------------------------------------------


def test_added_run_outside_the_source_dirs(repo, capsys):
    rel = "runs/baseline/deep/fanout/sonnet-5-5/9001/run.json"
    helpers.write_json(repo / rel, {"seed": 9001})
    helpers.commit(repo, "another run", rel)
    _fails(capsys, "runs:")


def test_changed_path_outside_the_list(repo, capsys):
    (repo / "docs").mkdir()
    (repo / "docs" / "notes.md").write_text("notes\n")
    helpers.commit(repo, "notes", "docs/notes.md")
    _fails(capsys, "paths:")


def test_planted_home_path(repo, capsys):
    planted = repo / "tests" / "fixtures" / "heldout" / "planted.txt"
    planted.parent.mkdir(parents=True)
    planted.write_text("see " + "/" + "Users/" + "someone/notes\n")
    helpers.commit(repo, "plant", "tests/fixtures/heldout/planted.txt")
    err = _fails(capsys, "home path:")
    assert "tests/fixtures/heldout/planted.txt:1" in err
    assert "/" + "Users/" not in err


def test_scores_row_for_a_held_out_seed(repo, capsys):
    (repo / heldout.SCORES).parent.mkdir(parents=True, exist_ok=True)
    (repo / heldout.SCORES).write_text('{"seed": 9001}\n{"seed": 9017}\n')
    err = _fails(capsys, "scores:")
    assert "line 2" in err
