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

# The shape that crashed T24's call 11: the array sent as a string that is not valid JSON, with a
# stray `)` after the first object, as in record 2 of heldout-judge-crashes.jsonl.
GARBLED = (
    '[{"criterion": "judge.x", "passed": true, "reason": "met", "quotation": "a span"}),'
    '{"criterion": "judge.y", "passed": true, "reason": "met", "quotation": "a span"}]'
)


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


IN_SAMPLE_ROWS = (
    "| Sonnet 4.5 | 93% (14/15) | 11/11 defects caught | 3/4 correct behaviours left alone | in-sample; retired |",
    "| Sonnet 5.5 | 93% (14/15) | 10/11 defects caught | 4/4 correct behaviours left alone | in-sample; no missing verdicts |",
)


def docs(result: dict) -> dict[str, str]:
    """README.md, rubric/rubric.md and the evidence file as they must read for `result`."""
    floor = result["consensus"]["class_floor_met"]
    conditional = []
    if not (floor["pass"] and floor["fail"]):
        conditional.append(f"The {heldout.FLOOR_NOT_MET}.")
    if result["labellers"]["agreement_low"]:
        conditional.append(f"The {heldout.AGREEMENT_LOW}.")
    conditional += [c for c in result["caveats"] if c.startswith(heldout.CRASH_CAVEAT)]
    costs = [("Deep runs", result["cost"]["deep_runs_usd"]), ("Held-out judge", result["cost"]["judge_usd"]),
             ("Labellers (estimate)", result["cost"]["labellers"]["estimated_usd_lower_bound"])]
    row = heldout.heldout_row(result)
    readme = "\n".join([
        "# Ceval", "",
        heldout.VALIDATION_HEADING, "",
        "| judge | agreement | sensitivity | specificity | status |", "|---|---|---|---|---|",
        *IN_SAMPLE_ROWS, row, "",
        "The out-of-sample row carries Wilson 95% intervals, and the intervals are wide. Labellers and judge "
        "are the same model family. The figure is one-off, tied to judge sha "
        f"{result['judge']['sha'][:12]}. With few natural pairs failing, the fail class leans on injected defects.",
        *conditional, "",
        "### The control run", "", "Text.", "",
        heldout.COST_HEADING, "",
        "| item | USD |", "|---|---|", *[f"| {name} | ${'%.2f' % usd} |" for name, usd in costs], "",
    ])
    rubric = "\n".join(["# The rubric", "", "## The judge", "",
                        "| judge | agreement | sensitivity | specificity | status |", "|---|---|---|---|---|",
                        *IN_SAMPLE_ROWS, row, ""])
    evidence = "\n".join([
        "# Step 6: the judge on a held-out set", "",
        heldout.evidence_table(result),
        *conditional, "",
        f"Caveat: {heldout.MODEL_DECLARED}.", "",
        f"{heldout.SCORE_NO_CRASH_PATH}.", "",
        *[f"- {name}: ${'%.2f' % usd}" for name, usd in costs], "",
    ])
    return {heldout.README: readme, heldout.RUBRIC_MD: rubric, heldout.EVIDENCE: evidence}


def write_docs(root: Path, result: dict) -> None:
    for rel, text in docs(result).items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)


class CrashOnceProvider(FakeProvider):
    """Sends its first reply's verdicts as `GARBLED`, the shape that crashed T24's call 11."""

    def __init__(self):
        self.calls = 0

    def converse(self, **kwargs):
        reply = super().converse(**kwargs)
        self.calls += 1
        if self.calls == 1:
            use = reply.tool_uses[0]
            reply.tool_uses[0] = provider.ToolUse(id=use.id, name=use.name, input={"verdicts": GARBLED})
        return reply


def finish(root: Path, crash: bool = False) -> None:
    """Score, agree, write the docs, and commit each, on a labelled staged repository at heldout.ROOT.

    With `crash`, the first call crashes once and the second `score` re-samples it."""
    fake = CrashOnceProvider() if crash else FakeProvider()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(provider, "get", lambda name=None: fake)
        mp.setattr(heldout, "utc_now", lambda: SCORED_AT)
        assert bool(heldout.score()["pending"]) is crash
        if crash:
            assert heldout.score()["pending"] == []
    helpers.commit(root, "judge", heldout.JUDGE_LOG, *([heldout.CRASHES] if crash else []))
    heldout.agree()
    helpers.commit(root, "agreement", heldout.AGREEMENT)
    write_docs(root, json.loads((root / heldout.AGREEMENT).read_text()))
    helpers.commit(root, "docs", heldout.README, heldout.RUBRIC_MD, heldout.EVIDENCE)


@pytest.fixture(scope="module")
def passing(tmp_path_factory):
    root = tmp_path_factory.mktemp("verify") / "repo"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(heldout, "ROOT", root)
        mp.setattr(heldout, "JUDGE_ROOT", root)
        helpers.stage(root, labelled=True)
        finish(root)
    return root


@pytest.fixture
def repo(passing, tmp_path, monkeypatch):
    root = tmp_path / "repo"
    shutil.copytree(passing, root)
    monkeypatch.setattr(heldout, "ROOT", root)
    monkeypatch.setattr(heldout, "JUDGE_ROOT", root)
    helpers.first_freeze_commit(root, monkeypatch)
    return root


@pytest.fixture(scope="module")
def passing_crashed(tmp_path_factory):
    root = tmp_path_factory.mktemp("verify-crashed") / "repo"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(heldout, "ROOT", root)
        mp.setattr(heldout, "JUDGE_ROOT", root)
        helpers.stage(root, labelled=True)
        finish(root, crash=True)
    return root


@pytest.fixture
def crashed(passing_crashed, tmp_path, monkeypatch):
    root = tmp_path / "repo"
    shutil.copytree(passing_crashed, root)
    monkeypatch.setattr(heldout, "ROOT", root)
    monkeypatch.setattr(heldout, "JUDGE_ROOT", root)
    helpers.first_freeze_commit(root, monkeypatch)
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


# --- the first freeze's anchors, on the real history (AC-11) ---------------------------------------


def _real_git(*args: str) -> str:
    import subprocess

    from eval import config

    return subprocess.run(["git", "-C", str(config.CEVAL_ROOT), *args], capture_output=True, text=True,
                          check=True).stdout.strip()


def test_anchors_are_the_literal_commits():
    assert heldout.FIRST_BASE == "b8429a759ed9ff42adb4cf62d328e541f309e61d"
    assert heldout.FIRST_TIP == "b2bcc1e883051729515e95d19ad4b220c6c5f84f"
    assert heldout.FIRST_MERGE == "efd31fc571239efb222069255865c912c3737120"
    assert heldout.FIRST_FREEZE_COMMIT == "31fadc360710fe8f68a975d943ffb20921d91c50"


def test_anchors_have_their_shape_on_the_real_history():
    assert _real_git("rev-parse", f"{heldout.FIRST_MERGE}^2") == heldout.FIRST_TIP
    assert _real_git("merge-base", f"{heldout.FIRST_MERGE}^1", heldout.FIRST_TIP) == heldout.FIRST_BASE
    assert _real_git("log", "--diff-filter=A", "--format=%H", "--", heldout.FREEZE) == heldout.FIRST_FREEZE_COMMIT


def test_anchors_judge_sha_at_the_first_freeze_is_the_frozen_sha():
    from eval import config

    record = json.loads((config.CEVAL_ROOT / heldout.FREEZE).read_text())
    assert record["judge_sha"] == "b0ad73508a4196efee0dc9f763718dc579c1192277c1ed912a30d5ed99f9e779"
    assert heldout.judge_sha_at(heldout.FIRST_FREEZE_COMMIT, record) == record["judge_sha"]


def test_anchors_class_source_matches_inspect():
    import inspect

    from eval import config
    from rubric import deterministic

    text = (config.CEVAL_ROOT / "rubric" / "deterministic.py").read_text()
    assert heldout.class_source(text, "Run") == inspect.getsource(deterministic.Run)
    assert heldout.class_source(text, "NoSuchClass") is None


def test_anchors_second_status_fills_the_row():
    result = json.loads((Path(__file__).resolve().parents[1] / heldout.AGREEMENT).read_text())
    first = heldout.heldout_row(result)
    second = heldout.heldout_row(result, heldout.SECOND_STATUS)
    assert first.rsplit("|", 2)[0] == second.rsplit("|", 2)[0]
    assert second.endswith("| out-of-sample: re-scored once on the same 32 held-out pairs after a parse fix, "
                           "n=32 against labeller consensus, judge sha b0ad73508a41 |")


def test_anchors_first_range_checks_pass_on_the_real_history():
    assert heldout.check_anchors() is None
    assert heldout.check_first_runs() is None
    assert heldout.check_first_paths() is None
    assert heldout.check_first_artifacts() is None


# --- the first freeze after its merge, on the anchors (AC-11, AC-14) --------------------------------


def _tamper(root: Path, rel: str) -> str:
    """A trailing space on the last line of `rel` (or of the first file under it), committed."""
    target = root / rel
    if target.is_dir():
        target = sorted(p for p in target.rglob("*") if p.is_file())[0]
    target.write_bytes(target.read_bytes().rstrip(b"\n") + b" \n")
    changed = target.relative_to(root).as_posix()
    helpers.commit(root, f"tamper with {changed}", changed)
    return changed


def test_first_merged_verify_passes(repo, capsys, monkeypatch):
    merge = helpers.merge_first(repo, monkeypatch)
    assert helpers.cli().main(["verify"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["base"] == heldout.FIRST_BASE == helpers.git(repo, "merge-base", f"{merge}^1", f"{merge}^2")


FIRST_ARTIFACTS = [heldout.FREEZE, heldout.JUDGE_LOG, heldout.AGREEMENT, heldout.SET, heldout.SHA, heldout.BUILD,
                   heldout.DRYRUN, heldout.COPIES, heldout.BLIND, heldout.LABELS]


def _artifact_fails(root: Path, rel: str, capsys) -> None:
    changed = _tamper(root, rel)
    assert helpers.cli().main(["verify"]) == 1
    assert capsys.readouterr().err.startswith("verify failed: ")
    with pytest.raises(heldout.CheckFailed, match=f"no-change: commit [0-9a-f]{{12}}, after FIRST_MERGE "
                                                  f"[0-9a-f]{{12}}, changes {re.escape(changed)}$"):
        heldout.check_first_artifacts()


@pytest.mark.parametrize("rel", FIRST_ARTIFACTS)
def test_first_artifact_changed_after_the_merge(repo, capsys, monkeypatch, rel):
    helpers.merge_first(repo, monkeypatch)
    _artifact_fails(repo, rel, capsys)


def test_first_crash_log_changed_after_the_merge(crashed, capsys, monkeypatch):
    helpers.merge_first(crashed, monkeypatch)
    _artifact_fails(crashed, heldout.CRASHES, capsys)


def test_source_run_file_changed_after_the_merge(repo, capsys, monkeypatch):
    helpers.merge_first(repo, monkeypatch)
    _artifact_fails(repo, f"{heldout.marked_sources()[0]}/run.json", capsys)


def test_prior_run_file_changed_after_first_base(repo, capsys, monkeypatch):
    helpers.merge_first(repo, monkeypatch)
    _tamper(repo, helpers.PRIOR_RUN)
    err = _fails(capsys, "runs:")
    assert f"{helpers.PRIOR_RUN} existed before the judge-heldout branch" in err


def test_first_range_path_outside_the_list(repo, capsys, monkeypatch):
    (repo / "docs").mkdir(exist_ok=True)
    (repo / "docs" / "notes.md").write_text("notes\n")
    helpers.commit(repo, "notes", "docs/notes.md")
    helpers.merge_first(repo, monkeypatch)
    err = _fails(capsys, "paths:")
    assert "docs/notes.md is outside the allowed path list" in err


def test_judge_change_before_the_fix(repo, capsys, monkeypatch):
    judge = repo / "rubric" / "judge.py"
    judge.write_text(judge.read_text() + "\n# an earlier edit\n")
    helpers.commit(repo, "edit the judge", "rubric/judge.py")
    judge.write_bytes((helpers.CEVAL / "rubric" / "judge.py").read_bytes())
    helpers.commit(repo, "the fix", "rubric/judge.py")
    helpers.merge_first(repo, monkeypatch)
    err = _fails(capsys, "judge:")
    assert "2 commits after" in err


def test_provider_change_before_the_fix(repo, capsys, monkeypatch):
    prov = repo / "eval" / "provider.py"
    prov.write_text(prov.read_text() + "\n# an earlier edit\n")
    helpers.commit(repo, "edit the provider", "eval/provider.py")
    (repo / "rubric" / "judge.py").write_bytes((helpers.CEVAL / "rubric" / "judge.py").read_bytes())
    helpers.commit(repo, "the fix", "rubric/judge.py")
    helpers.merge_first(repo, monkeypatch)
    err = _fails(capsys, "judge:")
    assert "changed between the first freeze commit" in err


@pytest.mark.parametrize("name, other, check", [
    ("FIRST_BASE", "FIRST_TIP", "base:"),
    ("FIRST_TIP", "FIRST_BASE", "base:"),
    ("FIRST_MERGE", "FIRST_TIP", "base:"),
    ("FIRST_FREEZE_COMMIT", "FIRST_TIP", "commits:"),
])
def test_wrong_anchor(repo, capsys, monkeypatch, name, other, check):
    helpers.merge_first(repo, monkeypatch)
    monkeypatch.setattr(heldout, name, getattr(heldout, other))
    _fails(capsys, check)


def test_anchor_not_in_the_repository(repo, capsys, monkeypatch):
    helpers.merge_first(repo, monkeypatch)
    monkeypatch.setattr(heldout, "FIRST_MERGE", "e" * 40)
    _fails(capsys, "base:")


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


# --- the README, rubric.md and the evidence file (AC-24, AC-25) -----------------------------------
# The staged labels pass everything, so the fail class is empty: the class-floor sentence is
# required and the agreement-low one is forbidden.


def _result(repo: Path) -> dict:
    return json.loads((repo / heldout.AGREEMENT).read_text())


def _replace(repo: Path, rel: str, old: str, new: str) -> None:
    target = repo / rel
    text = target.read_text()
    assert old in text, old
    target.write_text(text.replace(old, new))


def test_the_fixture_exercises_one_conditional_each_way(repo):
    result = _result(repo)
    assert result["consensus"]["class_floor_met"]["fail"] is False
    assert result["labellers"]["agreement_low"] is False


def test_readme_and_evidence_pass_when_they_match(repo):
    assert heldout.check_readme() is None
    assert heldout.check_evidence() is None


@pytest.mark.parametrize("phrase", heldout.README_PHRASES)
def test_readme_phrase_missing(repo, phrase):
    _replace(repo, heldout.README, phrase, "x")
    with pytest.raises(heldout.CheckFailed, match=f"readme: the judge-validation section lacks {re.escape(repr(phrase))}"):
        heldout.check_readme()


def test_readme_class_floor_sentence_missing(repo):
    _replace(repo, heldout.README, heldout.FLOOR_NOT_MET, "class floor")
    with pytest.raises(heldout.CheckFailed, match="lacks 'class floor not met after consensus'"):
        heldout.check_readme()


def test_readme_agreement_low_sentence_without_its_condition(repo):
    _replace(repo, heldout.README, "The class floor", f"The {heldout.AGREEMENT_LOW}. The class floor")
    with pytest.raises(heldout.CheckFailed, match="says 'labeller agreement low'"):
        heldout.check_readme()


def test_readme_agreement_low_condition_without_its_sentence(repo):
    _edit_json(repo, heldout.AGREEMENT, lambda d: d["labellers"].update(agreement_low=True))
    with pytest.raises(heldout.CheckFailed, match="lacks 'labeller agreement low'"):
        heldout.check_readme()


def test_readme_class_floor_sentence_without_its_condition(repo):
    _edit_json(repo, heldout.AGREEMENT, lambda d: d["consensus"].update(class_floor_met={"pass": True, "fail": True}))
    with pytest.raises(heldout.CheckFailed, match="says 'class floor not met after consensus'"):
        heldout.check_readme()


def test_readme_future_heading_still_there(repo):
    _replace(repo, heldout.README, "### The control run", heldout.FUTURE_HEADING + "\n\nText.\n\n### The control run")
    with pytest.raises(heldout.CheckFailed, match="still has"):
        heldout.check_readme()


def test_readme_row_figure_differs(repo):
    row = heldout.heldout_row(_result(repo))
    _replace(repo, heldout.README, row, row.replace("fails caught", "fails  caught"))
    with pytest.raises(heldout.CheckFailed, match="readme: no validation table row equals"):
        heldout.check_readme()


def test_readme_row_after_the_json_changes(repo):
    _edit_json(repo, heldout.AGREEMENT, lambda d: d["judge_vs"]["consensus"]["agreement"].update(k=0))
    with pytest.raises(heldout.CheckFailed, match="readme: no validation table row equals"):
        heldout.check_readme()


def test_readme_table_lost_an_in_sample_row(repo):
    _replace(repo, heldout.README, IN_SAMPLE_ROWS[0] + "\n", "")
    with pytest.raises(heldout.CheckFailed, match="has 2 rows, not 3"):
        heldout.check_readme()


def test_rubric_md_row_differs(repo):
    row = heldout.heldout_row(_result(repo))
    _replace(repo, heldout.RUBRIC_MD, row, row.replace("Sonnet 5.5", "Sonnet 5"))
    with pytest.raises(heldout.CheckFailed, match="no rubric/rubric.md row equals"):
        heldout.check_readme()


def test_readme_cost_missing(repo):
    usd = "%.2f" % _result(repo)["cost"]["judge_usd"]
    _replace(repo, heldout.README, f"| Held-out judge | ${usd} |", "| Held-out judge | ? |")
    with pytest.raises(heldout.CheckFailed, match="cost section lacks the held-out judge cost"):
        heldout.check_readme()


def test_evidence_table_figure_differs(repo):
    _edit_json(repo, heldout.AGREEMENT, lambda d: d["splits"]["natural"].update(kappa=0.1234))
    with pytest.raises(heldout.CheckFailed, match="evidence: .* has no result table equal"):
        heldout.check_evidence()


def test_evidence_class_floor_sentence_missing(repo):
    _replace(repo, heldout.EVIDENCE, heldout.FLOOR_NOT_MET, "class floor")
    with pytest.raises(heldout.CheckFailed, match="evidence: .* lacks 'class floor not met after consensus'"):
        heldout.check_evidence()


def test_evidence_agreement_low_sentence_without_its_condition(repo):
    _replace(repo, heldout.EVIDENCE, "The class floor", f"The {heldout.AGREEMENT_LOW}. The class floor")
    with pytest.raises(heldout.CheckFailed, match="evidence: .* says 'labeller agreement low'"):
        heldout.check_evidence()


def test_evidence_model_declaration_missing(repo):
    _replace(repo, heldout.EVIDENCE, heldout.MODEL_DECLARED, "the labeller model is known")
    with pytest.raises(heldout.CheckFailed, match="evidence: .* lacks 'labeller model was declared"):
        heldout.check_evidence()


def test_evidence_cost_missing(repo):
    usd = "%.2f" % _result(repo)["cost"]["deep_runs_usd"]
    _replace(repo, heldout.EVIDENCE, f"- Deep runs: ${usd}", "- Deep runs: ?")
    with pytest.raises(heldout.CheckFailed, match="lacks the deep runs cost"):
        heldout.check_evidence()


def test_verify_fails_on_a_readme_violation(repo, capsys):
    _replace(repo, heldout.README, "the intervals are wide", "the intervals are fine")
    helpers.commit(repo, "edit the readme", heldout.README)
    _fails(capsys, "readme:")


# --- judge crashes (AC-19, AC-20, AC-24, AC-25) -----------------------------------------------------
# `crashed` is a passing repository whose first judge call crashed once and was re-sampled.


def _records(root: Path) -> list[dict]:
    return heldout.read_crashes()


def _write_records(root: Path, records: list[dict]) -> None:
    (root / heldout.CRASHES).write_text("".join(json.dumps(r) + "\n" for r in records))


def _rows(root: Path) -> list[dict]:
    return heldout.read_judge_log()


def _write_rows(root: Path, rows: list[dict]) -> None:
    (root / heldout.JUDGE_LOG).write_text("".join(json.dumps(r) + "\n" for r in rows))


def _crashes_fail(match: str) -> None:
    with pytest.raises(heldout.CheckFailed, match=match):
        heldout.check_crashes()


def _row_index(root: Path, record: dict) -> int:
    return next(i for i, r in enumerate(_rows(root)) if (r["run"], r["batch"]) == (record["run"], record["batch"]))


def _crashed_row(root: Path, record: dict) -> dict:
    pairs = [r for r in heldout.read_set() if (r["run"], r["batch"]) == (record["run"], record["batch"])]
    row = heldout.crashed_row(record["run"], record["batch"], pairs, record["judge_sha"])
    row["scored_at"] = SCORED_AT
    return row


def test_verify_passes_with_a_resampled_crash(crashed, capsys):
    records = _records(crashed)
    assert len(records) == 1 and records[0]["backfilled"] is False and records[0]["cost_usd"] > 0
    result = _result(crashed)
    assert result["judge_crashes"]["crashed"] == 1
    assert any(c.startswith("judge crashed on 1 of") for c in result["caveats"])
    assert helpers.cli().main(["verify"]) == 0


def test_check_crashes_passes_a_call_with_two_records_and_its_crashed_row(crashed):
    record = _records(crashed)[0]
    _write_records(crashed, [record, record])
    rows = _rows(crashed)
    rows[_row_index(crashed, record)] = _crashed_row(crashed, record)
    _write_rows(crashed, rows)
    assert heldout.check_crashes() is None


def test_crash_by_another_judge_sha(crashed):
    _write_records(crashed, [{**_records(crashed)[0], "judge_sha": "0" * 64}])
    _crashes_fail("crashes: .* has judge sha 0+, not the frozen")


def test_crash_on_a_call_the_set_does_not_need(crashed):
    _write_records(crashed, [{**_records(crashed)[0], "batch": "no-such-batch"}])
    _crashes_fail("crashes: .* is not a call the set needs")


def test_crash_with_other_pair_ids(crashed):
    _write_records(crashed, [{**_records(crashed)[0], "pair_ids": ["h-999"]}])
    _crashes_fail(r"crashes: .* pair_ids \['h-999'\] are not that call's pairs")


def test_crash_before_labelling_finished(crashed):
    _write_records(crashed, [{**_records(crashed)[0], "crashed_at": "2026-01-01T00:00:00Z"}])
    _crashes_fail("crashes: .* not after the last effective audit finished")


def test_call_with_three_records(crashed):
    _write_records(crashed, _records(crashed) * 3)
    _crashes_fail("crashes: .* has 3 crash records, more than 2")


def test_call_crashed_once_without_its_row(crashed):
    record = _records(crashed)[0]
    rows = _rows(crashed)
    del rows[_row_index(crashed, record)]
    _write_rows(crashed, rows)
    _crashes_fail("crashes: .* has 0 judge-log rows, not 1")


def test_call_scored_before_its_crash(crashed):
    _write_records(crashed, [{**_records(crashed)[0], "crashed_at": "2031-01-01T00:00:00Z"}])
    _crashes_fail("crashes: .* was scored at .*, before its last crash")


def test_call_crashed_once_with_a_crashed_row(crashed):
    record = _records(crashed)[0]
    rows = _rows(crashed)
    rows[_row_index(crashed, record)] = _crashed_row(crashed, record)
    _write_rows(crashed, rows)
    _crashes_fail("crashes: .* crashed once but has a crashed row")


def test_call_crashed_twice_without_the_crashed_row(crashed):
    _write_records(crashed, _records(crashed) * 2)
    _crashes_fail("crashes: .* crashed twice but its row is not the crashed row of Format")


def test_crashed_row_not_in_format(crashed):
    record = _records(crashed)[0]
    _write_records(crashed, [record, record])
    rows = _rows(crashed)
    row = _crashed_row(crashed, record)
    row["verdicts"][0]["reason"] = "crashed"
    rows[_row_index(crashed, record)] = row
    _write_rows(crashed, rows)
    _crashes_fail("crashes: .* crashed twice but its row is not the crashed row of Format")


def test_crashed_row_without_crash_records(repo):
    rows = _rows(repo)
    first = rows[0]
    rows[0] = _crashed_row(repo, {**first, "judge_sha": first["judge_sha"]})
    _write_rows(repo, rows)
    _crashes_fail("crashes: .* has a crashed row without two crash records")


def test_two_backfilled_records(crashed):
    record = _records(crashed)[0]
    other = next(r for r in _rows(crashed) if (r["run"], r["batch"]) != (record["run"], record["batch"]))
    pair_ids = sorted(r["pair_id"] for r in heldout.read_set() if (r["run"], r["batch"]) == (other["run"], other["batch"]))
    second = {**record, "run": other["run"], "batch": other["batch"], "pair_ids": pair_ids, "backfilled": True}
    _write_records(crashed, [{**record, "backfilled": True}, second])
    _crashes_fail("crashes: more than one record is backfilled")


def test_crash_log_committed_without_the_judge_log(crashed):
    with (crashed / heldout.CRASHES).open("a") as f:
        f.write("\n")
    helpers.commit(crashed, "crashes alone", heldout.CRASHES)
    _crashes_fail(f"crashes: commit [0-9a-f]{{12}} touches {re.escape(heldout.CRASHES)} but not")


def test_verify_fails_on_a_crash_violation(crashed, capsys):
    _write_records(crashed, _records(crashed) * 3)
    _fails(capsys, "crashes:")


def test_judge_crashes_differs_from_its_recomputation(crashed, capsys):
    _edit_json(crashed, heldout.AGREEMENT, lambda d: d["judge_crashes"].update(calls=1))
    _fails(capsys, "judge_crashes:")


def test_judge_crashes_missing_a_crash(repo, capsys):
    _edit_json(repo, heldout.AGREEMENT, lambda d: d["judge_crashes"].update(crashed=1))
    _fails(capsys, "judge_crashes:")


def _crash_caveat(root: Path) -> str:
    return next(c for c in _result(root)["caveats"] if c.startswith(heldout.CRASH_CAVEAT))


def test_readme_and_evidence_pass_with_the_crash_caveat(crashed):
    assert heldout.check_readme() is None
    assert heldout.check_evidence() is None


def test_readme_crash_caveat_missing(crashed):
    caveat = _crash_caveat(crashed)
    _replace(crashed, heldout.README, caveat, "The judge crashed once.")
    with pytest.raises(heldout.CheckFailed, match="readme: .* lacks 'judge crashed on"):
        heldout.check_readme()


def test_readme_crash_caveat_not_verbatim(crashed):
    caveat = _crash_caveat(crashed)
    _replace(crashed, heldout.README, caveat, caveat.replace("re-sampled once", "re-sampled"))
    with pytest.raises(heldout.CheckFailed, match="readme: .* lacks 'judge crashed on"):
        heldout.check_readme()


def test_readme_crash_caveat_without_a_crash(repo):
    _replace(repo, heldout.README, "The class floor", "The judge crashed on 1 of 9 calls. The class floor")
    with pytest.raises(heldout.CheckFailed, match="readme: .* says 'judge crashed on'"):
        heldout.check_readme()


def test_agreement_records_a_crash_without_its_caveat(crashed):
    _edit_json(crashed, heldout.AGREEMENT,
               lambda d: d.update(caveats=[c for c in d["caveats"] if not c.startswith(heldout.CRASH_CAVEAT)]))
    with pytest.raises(heldout.CheckFailed, match="records crashes but has no 'judge crashed on' caveat"):
        heldout.check_readme()


def test_evidence_crash_caveat_missing(crashed):
    caveat = _crash_caveat(crashed)
    _replace(crashed, heldout.EVIDENCE, caveat, "The judge crashed once.")
    with pytest.raises(heldout.CheckFailed, match="evidence: .* lacks 'judge crashed on"):
        heldout.check_evidence()


def test_evidence_crash_caveat_without_a_crash(repo):
    _replace(repo, heldout.EVIDENCE, "The class floor", "The judge crashed on 1 of 9 calls. The class floor")
    with pytest.raises(heldout.CheckFailed, match="evidence: .* says 'judge crashed on'"):
        heldout.check_evidence()


def test_evidence_score_crash_sentence_missing(repo):
    _replace(repo, heldout.EVIDENCE, heldout.SCORE_NO_CRASH_PATH, "scripts/score.py --judge is fine")
    with pytest.raises(heldout.CheckFailed, match="evidence: .* lacks 'scripts/score.py --judge has no crash path"):
        heldout.check_evidence()


# --- every stored figure is recomputed (AC-20) ------------------------------------------------------


def test_check_figures_passes_on_the_committed_json(repo):
    assert heldout.check_figures_json() is None


def test_check_figures_passes_with_a_crash(crashed):
    assert heldout.check_figures_json() is None


@pytest.mark.parametrize("key, change", [
    ("judge_vs.consensus.agreement.k", lambda d: d["judge_vs"]["consensus"]["agreement"].update(k=1)),
    ("consensus.pass", lambda d: d["consensus"].update({"pass": d["consensus"]["pass"] + 1})),
    ("splits.natural.kappa", lambda d: d["splits"]["natural"].update(kappa=0.1234)),
    ("cost.judge_usd", lambda d: d["cost"].update(judge_usd=d["cost"]["judge_usd"] + 0.01)),
    ("labellers.a_vs_b.kappa", lambda d: d["labellers"]["a_vs_b"].update(kappa=0.5)),
    ("caveats[0]", lambda d: d["caveats"].__setitem__(0, "edited")),
])
def test_verify_fails_on_a_hand_edited_figure(repo, capsys, key, change):
    _edit_json(repo, heldout.AGREEMENT, change)
    err = _fails(capsys, "figures:")
    assert f"{heldout.AGREEMENT} {key} differs from its recomputation" in err


def test_verify_fails_on_a_missing_figure(repo, capsys):
    _edit_json(repo, heldout.AGREEMENT, lambda d: d.pop("judge_errors"))
    err = _fails(capsys, "figures:")
    assert "key judge_errors is missing" in err


def test_computed_at_is_not_a_figure(repo):
    _edit_json(repo, heldout.AGREEMENT, lambda d: d.update(computed_at="2031-01-01T00:00:00Z"))
    assert heldout.check_figures_json() is None


# --- the second freeze (AC-7, AC-12, AC-13, AC-14, AC-25) -------------------------------------------
# `second` is `repo` taken through the first merge, the parse fix, the second freeze, a fake second
# scoring, its agreement and four-row docs, all on `judge-verdicts-string`.


def _insert_after(text: str, anchor: str, *new: str) -> str:
    lines = text.split("\n")
    i = lines.index(anchor) + 1
    return "\n".join(lines[:i] + list(new) + lines[i:])


def _insert_before(text: str, anchor: str, *new: str) -> str:
    lines = text.split("\n")
    i = lines.index(anchor)
    return "\n".join(lines[:i] + list(new) + lines[i:])


# The README paragraph the parse fix makes stale, as merged with the first figure.
STALE_README = ("Its one crashed call sent the `score` tool's `verdicts` as a JSON string, which the",
                heldout.README_STALE_END)
FULL_ACCOUNT = "Full account: [`docs/evidence/step-6-judge-heldout.md`](docs/evidence/step-6-judge-heldout.md)."


# The evidence passages the parse fix makes stale, as merged with the first figure.
STALE_EVIDENCE = (heldout.EVIDENCE_STALE_START + ", and the gates refuse every paid subcommand",
                  "if the sha moves.")
REFUSAL = (heldout.REFUSAL_START + " `score` skips every recorded call, and a new judge sha fails the freeze",
           "gate. A new figure for a changed judge needs a new held-out set.")


def first_evidence(result: dict) -> str:
    """The evidence file as merged with the first figure: `docs()`'s lines, under the real file's headings."""
    lines = docs(result)[heldout.EVIDENCE].split("\n")
    title, rest = lines[0], "\n".join(lines[2:])
    table_and_caveats, rest = rest.split(f"\n\nCaveat: {heldout.MODEL_DECLARED}.", 1)
    costs = rest.split(f"{heldout.SCORE_NO_CRASH_PATH}.\n\n", 1)[1]
    return "\n".join([
        title, "", heldout.RESULT_HEADING, "", table_and_caveats, "",
        "## The frozen judge", "", *STALE_EVIDENCE, "",
        "## Crashes", "", f"Caveat: {heldout.MODEL_DECLARED}.", "", f"{heldout.SCORE_NO_CRASH_PATH}.", "",
        heldout.COST_HEADING, "", costs.rstrip("\n"), "",
        heldout.DEVIATIONS_HEADING, "", "None.", "",
        "## Reproduction", "", *REFUSAL, "",
    ])


def first_docs(root: Path) -> None:
    """Rewrite the first docs, on `judge-heldout`, with the passages and headings the second
    freeze's checks rely on, as the real files have them."""
    readme = (root / heldout.README).read_text()
    (root / heldout.README).write_text(_insert_before(readme, "### The control run", *STALE_README, FULL_ACCOUNT, ""))
    (root / heldout.EVIDENCE).write_text(first_evidence(_result(root)))
    helpers.commit(root, "first docs, as merged", heldout.README, heldout.EVIDENCE)


def _last_line(text: str, start: str) -> str:
    """The last line of the paragraph whose first line starts with `start`."""
    lines = text.split("\n")
    i = next(n for n, line in enumerate(lines) if line.startswith(start))
    while i + 1 < len(lines) and lines[i + 1].strip():
        i += 1
    return lines[i]


def docs2(root: Path) -> dict[str, str]:
    """The three docs as they must read once the second figure exists, built from the first docs on
    disk by adding lines only."""
    first, second = _result(root), json.loads((root / heldout.AGREEMENT_2).read_text())
    row3, row4 = heldout.heldout_row(first), heldout.heldout_row(second, heldout.SECOND_STATUS)
    new12 = second["judge"]["sha"][:12]
    caveats = heldout.rescore_caveats(second["rescore"], second["judge"]["sha"])
    out = {rel: (root / rel).read_text() for rel in (heldout.README, heldout.RUBRIC_MD, heldout.EVIDENCE)}

    readme = _insert_after(out[heldout.README], row3, row4)
    crash2 = [c for c in second["caveats"] if c.startswith(heldout.CRASH_CAVEAT)][:1]
    end = _last_line(readme, "The out-of-sample row carries")
    readme = _insert_after(readme, end, *crash2, "", heldout.PRE_FIX_NOTE, "",
                           f"{heldout.FOURTH_ROW} after a parse fix, judge sha {new12}. " + ". ".join(caveats)
                           + ". Full account: [`docs/evidence/step-6-judge-heldout.md`]"
                           + heldout.README_EVIDENCE_LINK + ".")
    readme = _insert_after(readme, heldout.README_STALE_END,
                           heldout.README_QUALIFIER.format(first12=first["judge"]["sha"][:12]))
    readme = _insert_after(readme, _last_line(readme, "| Labellers (estimate)"),
                           heldout.RESCORE_COST_ROW.format(new12=new12) + f" | ${'%.2f' % second['cost']['judge_usd']} |")
    out[heldout.README] = readme

    rubric = _insert_after(out[heldout.RUBRIC_MD], row3, row4)
    out[heldout.RUBRIC_MD] = rubric.rstrip("\n") + "\n".join([
        "", "", heldout.PRE_FIX_NOTE, "",
        f"{heldout.RUBRIC_POINTER} [`docs/evidence/step-6-judge-heldout.md`]{heldout.RUBRIC_POINTER_LINK}.", ""])

    record = heldout.frozen(heldout.SECOND)
    fix, figure = record["fix_commit"], record["first_freeze"]["figure"]
    fixed_on = heldout._committed_at(fix).strftime("%Y-%m-%d")
    records = [json.loads(line) for line in (root / heldout.CRASHES_2).read_text().splitlines()] \
        if (root / heldout.CRASHES_2).exists() else []
    section = [
        heldout.RESCORE_HEADING.format(new12=new12), "",
        heldout.rescore_table(first, second), heldout.evidence_table(second), heldout.pairs_changed_table(second),
        *[f"- {c}" for c in caveats], "",
        *crash2, *([""] if crash2 else []),
        *[f"- `{c['run']}`, batch `{c['batch']}`, pairs {', '.join(c['pair_ids'])}, crashed at {c['crashed_at']}, "
          f"`{c['error']}` at `{c['where']}`" for c in records], *([""] if records else []),
        *[f"- {d}" for d in heldout.DISCLOSURES],
        f"- the fix commit is {fix}, committed {fixed_on}, after {figure} was published in "
        f"{heldout.FIRST_MERGE[:7]}; the re-score was decided after {figure} was published and the labels were known",
        f"- judge shas: {first['judge']['sha']} then {second['judge']['sha']}",
        f"- the re-score cost ${'%.2f' % second['cost']['judge_usd']}", "",
    ]
    evidence = _insert_before(out[heldout.EVIDENCE], "## The frozen judge", *section)
    evidence = _insert_after(evidence, STALE_EVIDENCE[-1], heldout.EVIDENCE_QUALIFIER.format(
        fix12=fix[:12], first7=heldout.FIRST_FREEZE_COMMIT[:7]))
    evidence = _insert_after(evidence, f"{heldout.SCORE_NO_CRASH_PATH}.", heldout.SINCE_THE_FIX.format(new12=new12))
    evidence = _insert_before(evidence, heldout.DEVIATIONS_HEADING,
                              "| item | USD |", "|---|---|",
                              heldout.RESCORE_COST_ROW.format(new12=new12) + f" | ${'%.2f' % second['cost']['judge_usd']} |",
                              "")
    evidence = _insert_after(evidence, "None.", "",
                             "- The first-freeze checks moved from `merge-base main HEAD` and `$freeze..HEAD` to "
                             "`FIRST_BASE..FIRST_TIP`, `FIRST_FREEZE_COMMIT..fix^` and `FIRST_MERGE..HEAD`, because "
                             "`verify` failed on `main` with `runs: nothing was added under runs/`.",
                             "- The crash-path tests send a malformed string where they sent a well-formed one: "
                             "well-formed to a malformed string.",
                             "- `current_sha_matches` is recomputed at `fix^`.",
                             f"- {heldout.CAPTURE_LINE}",
                             "- provider-error invocations in the re-score: 0")
    evidence = _insert_after(evidence, REFUSAL[-1], "",
                             f"{heldout.EXCEPTION_START} gate-keeper efe8ab02 allowed one re-score of these pairs "
                             "after a parse fix: the same set seen twice, weaker than a fresh set. It does not "
                             "satisfy the principle of the sentence above.")
    out[heldout.EVIDENCE] = evidence
    return out


def finish_second(root: Path, fake: helpers.Fake | None = None) -> None:
    helpers.finish_second(root, fake)
    for rel, text in docs2(root).items():
        (root / rel).write_text(text)
    helpers.commit(root, "second docs", heldout.README, heldout.RUBRIC_MD, heldout.EVIDENCE)


def _second_stage(root: Path, fake: helpers.Fake | None = None, crash: bool = False,
                  before_merge=None) -> Path:
    """A finished second freeze; `before_merge(root)`, if given, runs on `judge-heldout` before the
    first merge, so what it commits lands in the first range."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(heldout, "ROOT", root)
        mp.setattr(heldout, "JUDGE_ROOT", root)
        helpers.stage(root, labelled=True)
        finish(root, crash=crash)
        first_docs(root)
        if before_merge is not None:
            before_merge(root)
        helpers.stage_second(root, mp)
        finish_second(root, fake)
    return root


@pytest.fixture(scope="module")
def passing_second(tmp_path_factory):
    return _second_stage(tmp_path_factory.mktemp("verify-second") / "repo")


def _copy_second(source: Path, tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "repo"
    shutil.copytree(source, root)
    monkeypatch.setattr(heldout, "ROOT", root)
    monkeypatch.setattr(heldout, "JUDGE_ROOT", root)
    helpers.second_anchors(root, monkeypatch)
    return root


@pytest.fixture
def second(passing_second, tmp_path, monkeypatch):
    return _copy_second(passing_second, tmp_path, monkeypatch)


def test_second_fixture_is_on_the_branch_with_both_freezes(second):
    assert helpers.git(second, "branch", "--show-current") == "judge-verdicts-string"
    assert heldout.freeze_files() == sorted([heldout.FREEZE, heldout.FREEZE_2])
    assert heldout.check_freezes()["fix_commit"] == heldout.fix_commit()


@pytest.mark.parametrize("tracked", [True, False])
def test_second_third_freeze_file(second, capsys, tracked):
    third = "rubric/validation/heldout-freeze-3.json"
    shutil.copy(second / heldout.FREEZE_2, second / third)
    if tracked:
        helpers.commit(second, "a third freeze", third)
    err = _fails(capsys, "freezes:")
    assert third in err


def test_second_judge_commit_after_the_freeze(second, capsys):
    judge = second / "rubric" / "judge.py"
    judge.write_text(judge.read_text() + "\n# a later edit\n")
    helpers.commit(second, "edit the judge", "rubric/judge.py")
    err = _fails(capsys, "judge:")
    assert "2 commits after" in err
    with pytest.raises(heldout.CheckFailed, match="parse fix: 2 commits after"):
        heldout.fix_commit()


def test_second_provider_commit_after_the_freeze(second, capsys):
    prov = second / "eval" / "provider.py"
    prov.write_text(prov.read_text() + "\n# a later edit\n")
    helpers.commit(second, "edit the provider", "eval/provider.py")
    err = _fails(capsys, "parse fix:")
    assert "eval/provider.py changed after" in err


def test_second_judge_sha_moved(second, capsys):
    judge = second / "rubric" / "judge.py"
    judge.write_text(judge.read_text() + "\n# not committed\n")
    err = _fails(capsys, "second judge:")
    assert "at HEAD" in err


def test_second_freeze_file_touched_twice(second, capsys):
    _edit_json(second, heldout.FREEZE_2, lambda d: d.update(planned={"calls": 1, "usd": "0"}))
    helpers.commit(second, "edit the second freeze", heldout.FREEZE_2)
    err = _fails(capsys, "freezes:")
    assert "touched by 2 commits" in err


def test_second_freeze_commit_with_another_path(second, capsys):
    old = helpers.git(second, "rev-parse", "HEAD")
    helpers.git(second, "reset", "-q", "--hard", f"{heldout.resolve(heldout.FREEZE_2)}^")
    helpers.git(second, "checkout", old, "--", heldout.FREEZE_2)
    (second / "tests" / "fixtures" / "heldout").mkdir(parents=True, exist_ok=True)
    (second / "tests" / "fixtures" / "heldout" / "stray.txt").write_text("stray\n")
    helpers.commit(second, "second freeze, with a stray file", heldout.FREEZE_2, "tests/fixtures/heldout/stray.txt")
    rest = [heldout.JUDGE_LOG_2, heldout.AGREEMENT_2, heldout.README, heldout.RUBRIC_MD, heldout.EVIDENCE]
    helpers.git(second, "checkout", old, "--", *rest)
    helpers.commit(second, "the rest", *rest)
    err = _fails(capsys, "freezes:")
    assert f"the commit adding {heldout.FREEZE_2} also holds tests/fixtures/heldout/stray.txt" in err


@pytest.mark.parametrize("key, value, check", [
    ("statement", "Reported if it goes up.", "freezes:"),
    ("ruling", "none", "freezes:"),
    ("planned", {"calls": 1, "usd": "0"}, "freezes:"),
    ("first_freeze", {}, "freezes:"),
    ("base_commit", "0" * 40, "freezes:"),
    ("frozen_at", "yesterday", "freezes:"),
    ("branch_base", "e" * 40, "freezes:"),
    ("fix_commit", "0" * 40, "parse fix:"),
    ("judge_sha", "0" * 64, "second judge:"),
    ("fix_parent_sha", "0" * 64, "second judge:"),
])
def test_second_freeze_file_wrong_field(second, capsys, key, value, check):
    _edit_json(second, heldout.FREEZE_2, lambda d: d.update({key: value}))
    _fails(capsys, check)


def test_second_freeze_file_extra_key(second, capsys):
    _edit_json(second, heldout.FREEZE_2, lambda d: d.update(note="x"))
    _fails(capsys, "freezes:")


def test_second_freeze_committed_after_the_first_log(second, capsys):
    old = helpers.git(second, "rev-parse", "HEAD")
    f2 = heldout.resolve(heldout.FREEZE_2)
    helpers.git(second, "reset", "-q", "--hard", f"{f2}^")
    helpers.git(second, "checkout", old, "--", heldout.JUDGE_LOG_2)
    helpers.commit(second, "second judge", heldout.JUDGE_LOG_2)
    helpers.git(second, "checkout", old, "--", heldout.FREEZE_2)
    _edit_json(second, heldout.FREEZE_2, lambda d: d.update(base_commit=helpers.git(second, "rev-parse", "HEAD")))
    helpers.commit(second, "second freeze", heldout.FREEZE_2)
    helpers.git(second, "checkout", old, "--", heldout.AGREEMENT_2, heldout.README, heldout.RUBRIC_MD, heldout.EVIDENCE)
    helpers.commit(second, "the rest", heldout.AGREEMENT_2, heldout.README, heldout.RUBRIC_MD, heldout.EVIDENCE)
    err = _fails(capsys, "order:")
    assert f"is not an ancestor of the first commit touching {heldout.JUDGE_LOG_2}" in err


def test_second_agreement_committed_before_the_log(second, capsys):
    old = helpers.git(second, "rev-parse", "HEAD")
    helpers.git(second, "reset", "-q", "--hard", heldout.resolve(heldout.FREEZE_2))
    helpers.git(second, "checkout", old, "--", heldout.AGREEMENT_2)
    helpers.commit(second, "second agreement", heldout.AGREEMENT_2)
    helpers.git(second, "checkout", old, "--", heldout.JUDGE_LOG_2, heldout.README, heldout.RUBRIC_MD, heldout.EVIDENCE)
    helpers.commit(second, "the rest", heldout.JUDGE_LOG_2, heldout.README, heldout.RUBRIC_MD, heldout.EVIDENCE)
    err = _fails(capsys, "order:")
    assert f"is not an ancestor of the commit adding {heldout.AGREEMENT_2}" in err


def test_second_scored_before_the_freeze(second, capsys):
    rows = [json.loads(line) for line in (second / heldout.JUDGE_LOG_2).read_text().splitlines()]
    rows[3]["scored_at"] = "2020-01-01T00:00:00Z"
    (second / heldout.JUDGE_LOG_2).write_text("".join(json.dumps(r) + "\n" for r in rows))
    err = _fails(capsys, "order:")
    assert "scored_at 2020-01-01T00:00:00Z is not after the second freeze" in err


def test_second_branch_base_not_after_the_first_merge(second, capsys):
    _edit_json(second, heldout.FREEZE_2, lambda d: d.update(branch_base=heldout.FIRST_BASE))
    err = _fails(capsys, "order:")
    assert "branch_base" in err


def test_second_first_range_path_outside_the_list(tmp_path, capsys, monkeypatch):
    def stray(root: Path) -> None:
        (root / "docs").mkdir(exist_ok=True)
        (root / "docs" / "notes.md").write_text("notes\n")
        helpers.commit(root, "notes", "docs/notes.md")

    root = _second_stage(tmp_path / "repo", before_merge=stray)
    monkeypatch.setattr(heldout, "ROOT", root)
    monkeypatch.setattr(heldout, "JUDGE_ROOT", root)
    helpers.second_anchors(root, monkeypatch)
    assert helpers.git(root, "branch", "--show-current") == "judge-verdicts-string"
    err = _fails(capsys, "paths:")
    assert "docs/notes.md is outside the allowed path list" in err


@pytest.fixture(scope="module")
def passing_second_crashed(tmp_path_factory):
    return _second_stage(tmp_path_factory.mktemp("verify-second-crashed") / "repo",
                         helpers.Fake(sends={1: "garbled"}), crash=True)


@pytest.fixture
def second_crashed(passing_second_crashed, tmp_path, monkeypatch):
    return _copy_second(passing_second_crashed, tmp_path, monkeypatch)


def _rows2(root: Path) -> list[dict]:
    return [json.loads(line) for line in (root / heldout.JUDGE_LOG_2).read_text().splitlines()]


def _write_rows2(root: Path, rows: list[dict]) -> None:
    (root / heldout.JUDGE_LOG_2).write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_second_crashed_fixture_has_one_resampled_crash(second_crashed):
    records = [json.loads(line) for line in (second_crashed / heldout.CRASHES_2).read_text().splitlines()]
    assert len(records) == 1 and records[0]["backfilled"] is False
    assert heldout.verdicts_shape(records[0]["tool_input"][0]) == "bad_string"
    assert heldout.check_second_logs(heldout.frozen(heldout.SECOND)) is None


def test_second_freeze_without_logs_fails_at_second_logs(second, capsys):
    helpers.git(second, "reset", "-q", "--hard", heldout.resolve(heldout.FREEZE_2))
    err = _fails(capsys, "second logs:")
    assert f"{heldout.JUDGE_LOG_2} does not exist" in err


def test_second_log_row_with_the_first_sha(second, capsys):
    rows = _rows2(second)
    rows[0]["judge_sha"] = heldout.frozen(heldout.FIRST)["judge_sha"]
    _write_rows2(second, rows)
    err = _fails(capsys, "second logs:")
    assert "not the second" in err


def test_second_log_missing_a_pair(second, capsys):
    _write_rows2(second, _rows2(second)[:-1])
    err = _fails(capsys, "second logs:")
    assert "has no row for" in err


def test_second_log_row_judging_a_pair_twice(second, capsys):
    rows = _rows2(second)
    rows[1]["verdicts"] = rows[1]["verdicts"] + rows[0]["verdicts"]
    _write_rows2(second, rows)
    err = _fails(capsys, "second logs:")
    assert "does not judge each pair of the set once" in err


def test_second_log_row_without_its_tool_input(second, capsys):
    rows = _rows2(second)
    rows[2]["tool_input"] = None
    _write_rows2(second, rows)
    err = _fails(capsys, "second logs:")
    assert "has no stored tool_input" in err


def test_second_log_crashed_row_with_a_tool_input(second, capsys):
    rows = _rows2(second)
    rows[0]["crashed"] = True
    _write_rows2(second, rows)
    err = _fails(capsys, "second logs:")
    assert "is a crashed row with a tool_input" in err


def test_second_log_row_disagrees_with_its_tool_input(second, capsys):
    rows = _rows2(second)
    rows[0]["verdicts"][0]["passed"] = not rows[0]["verdicts"][0]["passed"]
    _write_rows2(second, rows)
    err = _fails(capsys, "second logs:")
    assert "but its stored tool_input gives" in err


@pytest.mark.parametrize("value, shape", [(helpers.GARBLED, "bad_string"), (7, "other")])
def test_second_log_unreadable_shape_on_a_row_not_crashed(second, capsys, value, shape):
    rows = _rows2(second)
    rows[0]["tool_input"][0]["verdicts"] = value
    _write_rows2(second, rows)
    err = _fails(capsys, "second logs:")
    assert f"stores a {shape!r} verdicts shape" in err


def test_second_log_text_only_row_passes_step_13(second):
    rows = _rows2(second)
    rows[0]["tool_input"] = []
    for v in rows[0]["verdicts"]:
        v.update(passed=False, judge_error=True)
    _write_rows2(second, rows)
    assert heldout.check_second_logs(heldout.frozen(heldout.SECOND)) is None


def test_second_backfilled_record(second_crashed, capsys):
    target = second_crashed / heldout.CRASHES_2
    records = [json.loads(line) for line in target.read_text().splitlines()]
    records[0]["backfilled"] = True
    target.write_text("".join(json.dumps(r) + "\n" for r in records))
    err = _fails(capsys, "second logs:")
    assert "has a backfilled record" in err


@pytest.mark.parametrize("change", [
    lambda d: d["judge_vs"]["consensus"]["agreement"].update(k=0),
    lambda d: d["rescore"].update(attributed={"resampling": 99}),
    lambda d: d["rescore"].update(decoded_string_calls=5),
    lambda d: d["cost"].update(spent_by_this_scoring_usd=0.0),
    lambda d: d["caveats"].pop(),
])
def test_second_agreement_differs_from_its_recomputation(second, capsys, change):
    _edit_json(second, heldout.AGREEMENT_2, change)
    _fails(capsys, "second agreement:")


def test_second_agreement_flags_recomputed_from_tool_input(second, capsys):
    rows = _rows2(second)
    rows[0]["tool_input"][0]["verdicts"] = json.dumps(rows[0]["tool_input"][0]["verdicts"])
    _write_rows2(second, rows)
    err = _fails(capsys, "second agreement:")
    assert "differs from its recomputation" in err


def test_second_branch_path_outside_the_list(second, capsys):
    (second / "docs").mkdir(exist_ok=True)
    (second / "docs" / "notes.md").write_text("notes\n")
    helpers.commit(second, "notes", "docs/notes.md")
    err = _fails(capsys, "branch paths:")
    assert "docs/notes.md is outside" in err


def test_second_runs_addition_on_the_branch(second, capsys):
    added = "runs/triage/fanout/sonnet-5-5/9999/notes.json"
    (second / added).parent.mkdir(parents=True, exist_ok=True)
    (second / added).write_text("{}\n")
    helpers.commit(second, "a run", added)
    err = _fails(capsys, "branch paths:")
    assert f"{added} is outside" in err


def test_second_tip_stops_at_the_merge_that_brought_the_freeze_in(second):
    tip = helpers.git(second, "rev-parse", "HEAD")
    helpers.git(second, "checkout", "-q", "main")
    helpers.git(second, "merge", "-q", "--no-ff", "-m", "merge judge-verdicts-string", "judge-verdicts-string")
    (second / "docs").mkdir(exist_ok=True)
    (second / "docs" / "later.md").write_text("a later change on main\n")
    helpers.commit(second, "later", "docs/later.md")
    assert heldout.second_tip() == tip
    assert heldout.check_branch_paths(heldout.frozen(heldout.SECOND)) is None


def test_second_records_closed_log_and_agreement_edited_later(second, capsys):
    (second / heldout.JUDGE_LOG_2).write_text("".join(
        json.dumps(r, separators=(",", ":")) + "\n" for r in _rows2(second)))
    _edit_json(second, heldout.AGREEMENT_2, lambda d: d.update(computed_at="2031-01-01T00:00:00Z"))
    helpers.commit(second, "edit both", heldout.JUDGE_LOG_2, heldout.AGREEMENT_2)
    err = _fails(capsys, "second records:")
    assert "touches a second-freeze record after the agreement commit" in err


def test_second_records_closed_row_appended_after_the_agreement(second, capsys):
    rows = _rows2(second)
    _write_rows2(second, rows + [rows[0]])
    helpers.commit(second, "append", heldout.JUDGE_LOG_2)
    assert helpers.cli().main(["verify"]) == 1
    assert capsys.readouterr().err.startswith("verify failed: second logs:")
    with pytest.raises(heldout.CheckFailed, match="second records: commit [0-9a-f]{12} touches a second-freeze record"):
        heldout.check_second_records()


def test_second_records_closed_log_line_rewritten_before_the_agreement(second, capsys):
    old = helpers.git(second, "rev-parse", "HEAD")
    helpers.git(second, "reset", "-q", "--hard", heldout.resolve(heldout.FREEZE_2))
    helpers.git(second, "checkout", old, "--", heldout.JUDGE_LOG_2)
    rows = _rows2(second)
    first = [dict(rows[0], cost_usd=1.0)] + rows[1:]
    _write_rows2(second, first)
    helpers.commit(second, "second judge", heldout.JUDGE_LOG_2)
    _write_rows2(second, rows)
    helpers.commit(second, "rewrite a line", heldout.JUDGE_LOG_2)
    helpers.git(second, "checkout", old, "--", heldout.AGREEMENT_2)
    helpers.commit(second, "second agreement", heldout.AGREEMENT_2)
    helpers.git(second, "checkout", old, "--", heldout.README, heldout.RUBRIC_MD, heldout.EVIDENCE)
    helpers.commit(second, "second docs", heldout.README, heldout.RUBRIC_MD, heldout.EVIDENCE)
    err = _fails(capsys, "second records:")
    assert f"rewrites {heldout.JUDGE_LOG_2} instead of appending to it" in err


def test_second_records_closed_agreement_added_twice(second, capsys):
    helpers.git(second, "rm", "-q", heldout.AGREEMENT_2)
    helpers.git(second, "commit", "-q", "-m", "remove")
    helpers.git(second, "checkout", "HEAD~2", "--", heldout.AGREEMENT_2)
    helpers.commit(second, "add again", heldout.AGREEMENT_2)
    assert helpers.cli().main(["verify"]) == 1
    assert capsys.readouterr().err.startswith("verify failed: ")
    with pytest.raises(heldout.CheckFailed, match="second records: "):
        heldout.check_second_records()


# AC-14's tamper cases, on a repository with a second freeze.


@pytest.mark.parametrize("rel", FIRST_ARTIFACTS)
def test_second_first_artifact_changed(second, capsys, rel):
    _artifact_fails(second, rel, capsys)


def test_second_first_crash_log_changed(second_crashed, capsys):
    _artifact_fails(second_crashed, heldout.CRASHES, capsys)


def test_second_source_run_file_changed(second, capsys):
    _artifact_fails(second, f"{heldout.marked_sources()[0]}/run.json", capsys)


def test_second_prior_run_file_changed(second, capsys):
    _tamper(second, helpers.PRIOR_RUN)
    err = _fails(capsys, "runs:")
    assert f"{helpers.PRIOR_RUN} existed before the judge-heldout branch" in err


def test_second_judge_change_before_the_fix(second, capsys):
    fix = heldout.fix_commit()
    helpers.git(second, "reset", "-q", "--hard", f"{fix}^")
    judge = second / "rubric" / "judge.py"
    judge.write_text(judge.read_text() + "\n# an earlier edit\n")
    helpers.commit(second, "edit the judge", "rubric/judge.py")
    judge.write_bytes(helpers.fixed_judge())
    helpers.commit(second, "the fix", "rubric/judge.py")
    err = _fails(capsys, "judge:")
    assert "2 commits after" in err


@pytest.mark.parametrize("name, other, check", [
    ("FIRST_BASE", "FIRST_TIP", "base:"),
    ("FIRST_TIP", "FIRST_BASE", "base:"),
    ("FIRST_MERGE", "FIRST_TIP", "base:"),
    ("FIRST_FREEZE_COMMIT", "FIRST_TIP", "commits:"),
])
def test_second_wrong_anchor(second, capsys, monkeypatch, name, other, check):
    monkeypatch.setattr(heldout, name, getattr(heldout, other))
    _fails(capsys, check)


# README.md and rubric/rubric.md once the second figure exists (AC-16, AC-17).


def _second_result(root: Path) -> dict:
    return json.loads((root / heldout.AGREEMENT_2).read_text())


def _readme_fails(root: Path, rel: str, old: str, new: str, match: str) -> None:
    _replace(root, rel, old, new)
    with pytest.raises(heldout.CheckFailed, match=match):
        heldout.check_readme()


def test_second_readme_and_rubric_md_pass(second):
    assert heldout.check_readme() is None


def test_second_readme_crashed_passes_with_both_crash_lines(second_crashed):
    lines = (second_crashed / heldout.README).read_text().splitlines()
    assert len([line for line in lines if line.startswith(heldout.CRASH_CAVEAT)]) == 2
    assert heldout.check_readme() is None


def test_second_readme_three_rows(second):
    row4 = heldout.heldout_row(_second_result(second), heldout.SECOND_STATUS)
    _readme_fails(second, heldout.README, row4 + "\n", "", "has 3 rows, not 4")


def test_second_readme_fourth_row_differs(second):
    row4 = heldout.heldout_row(_second_result(second), heldout.SECOND_STATUS)
    _readme_fails(second, heldout.README, row4, row4.replace("re-scored once", "re-scored"),
                  "fourth validation table row does not equal")


def test_second_readme_fourth_row_after_the_json_changes(second):
    _edit_json(second, heldout.AGREEMENT_2, lambda d: d["judge_vs"]["consensus"]["agreement"].update(k=0))
    with pytest.raises(heldout.CheckFailed, match="fourth validation table row does not equal"):
        heldout.check_readme()


@pytest.mark.parametrize("which", [0, 1, 2])
def test_second_readme_first_rows_not_as_merged(second, which):
    rows = [*IN_SAMPLE_ROWS, heldout.heldout_row(_result(second))]
    _readme_fails(second, heldout.README, rows[which], rows[which].replace("Sonnet", "Sonnet "),
                  "first three rows are not as merged")


def test_second_readme_fourth_row_paragraph_missing(second):
    _readme_fails(second, heldout.README, heldout.FOURTH_ROW, "The last row", "0 paragraphs starting")


@pytest.mark.parametrize("n", [0, 1, 2])
def test_second_readme_fourth_row_paragraph_lacks_a_caveat(second, n):
    result = _second_result(second)
    sentence = heldout.rescore_caveats(result["rescore"], result["judge"]["sha"])[n]
    _readme_fails(second, heldout.README, sentence, sentence[:-5], "fourth-row paragraph lacks")


def test_second_readme_fourth_row_paragraph_lacks_its_link(second):
    _readme_fails(second, heldout.README, heldout.README_EVIDENCE_LINK + ".", "(docs/evidence/).",
                  "lacks the link")


def _crash2(root: Path) -> str:
    return [c for c in _second_result(root)["caveats"] if c.startswith(heldout.CRASH_CAVEAT)][0]


def test_second_readme_crash_lines_byte_identical_both_kept(second_crashed):
    first = [c for c in _result(second_crashed)["caveats"] if c.startswith(heldout.CRASH_CAVEAT)][0]
    assert first == _crash2(second_crashed)
    text = (second_crashed / heldout.README).read_text()
    (second_crashed / heldout.README).write_text(text.replace(first + "\n", "", 1))
    with pytest.raises(heldout.CheckFailed, match="lines are 1, not the 2"):
        heldout.check_readme()


def test_second_readme_crash_line_three_times(second_crashed):
    _readme_fails(second_crashed, heldout.README, heldout.PRE_FIX_NOTE,
                  _crash2(second_crashed) + "\n\n" + heldout.PRE_FIX_NOTE, "lines are 3, not the 2")


def _distinct_crash_lines(root: Path) -> tuple[str, str]:
    first = _crash2(root)
    second = first + ", in the re-score"
    _edit_json(root, heldout.AGREEMENT_2, lambda d: d.update(
        caveats=[second if c == first else c for c in d["caveats"]]))
    text = (root / heldout.README).read_text()
    i = text.index(first) + len(first) + 1
    (root / heldout.README).write_text(text[:i] + text[i:].replace(first, second, 1))
    return first, second


def test_second_readme_crash_lines_in_file_order(second_crashed):
    _distinct_crash_lines(second_crashed)
    assert heldout.check_readme() is None


def test_second_readme_crash_lines_out_of_order(second_crashed):
    first, second = _distinct_crash_lines(second_crashed)
    text = (second_crashed / heldout.README).read_text()
    (second_crashed / heldout.README).write_text(
        text.replace(second, "\0").replace(first, second).replace("\0", first))
    with pytest.raises(heldout.CheckFailed, match="in order and verbatim"):
        heldout.check_readme()


def test_second_readme_crash_line_without_a_crash(second):
    _readme_fails(second, heldout.README, heldout.PRE_FIX_NOTE,
                  "judge crashed on 1 of 9 calls\n\n" + heldout.PRE_FIX_NOTE, "lines are 1, not the 0")


def test_second_readme_rescore_cost_row_missing(second):
    prefix = heldout.RESCORE_COST_ROW.format(new12=_second_result(second)["judge"]["sha"][:12])
    _readme_fails(second, heldout.README, prefix, "| held-out judge, again", "cost section has no row starting")


def test_second_readme_rescore_cost_row_wrong_usd(second):
    usd = "%.2f" % _second_result(second)["cost"]["judge_usd"]
    prefix = heldout.RESCORE_COST_ROW.format(new12=_second_result(second)["judge"]["sha"][:12])
    _readme_fails(second, heldout.README, f"{prefix} | ${usd}", f"{prefix} | $9{usd}", "cost section has no row")


def test_second_readme_pre_fix_note_missing(second):
    _readme_fails(second, heldout.README, heldout.PRE_FIX_NOTE, "The in-sample rows ran before the parse fix.",
                  "pre-fix note 0 times")


def test_second_readme_pre_fix_note_twice(second):
    _readme_fails(second, heldout.README, "### The control run",
                  heldout.PRE_FIX_NOTE + "\n\n### The control run", "pre-fix note 2 times")


def test_second_readme_pre_fix_note_inside_a_paragraph(second):
    _readme_fails(second, heldout.README, heldout.PRE_FIX_NOTE + "\n\n", heldout.PRE_FIX_NOTE + "\n",
                  "pre-fix note is not its own paragraph")


def test_second_readme_qualifier_missing(second):
    qualifier = heldout.README_QUALIFIER.format(first12=_result(second)["judge"]["sha"][:12])
    _readme_fails(second, heldout.README, qualifier + "\n", "", "without .* as the next line")


def test_second_readme_qualified_paragraph_edited(second):
    _readme_fails(second, heldout.README, STALE_README[0], STALE_README[0] + " never", "no longer has the passage")


def test_second_readme_existing_line_edited(second):
    _readme_fails(second, heldout.README, "Text.", "Text, edited.", "line [0-9]+ at [0-9a-f]{12} is edited or gone")


def test_second_rubric_md_rows_not_consecutive(second):
    row4 = heldout.heldout_row(_second_result(second), heldout.SECOND_STATUS)
    _readme_fails(second, heldout.RUBRIC_MD, row4, "\n" + row4, "not have the two out-of-sample rows as consecutive")


def test_second_rubric_md_in_sample_row_edited(second):
    _readme_fails(second, heldout.RUBRIC_MD, IN_SAMPLE_ROWS[1], IN_SAMPLE_ROWS[1].replace("4/4", "3/4"),
                  "has changed above its out-of-sample rows")


def test_second_rubric_md_pointer_missing(second):
    _readme_fails(second, heldout.RUBRIC_MD, heldout.RUBRIC_POINTER, "See", "has 0 lines starting")


def test_second_rubric_md_second_pointer(second):
    _readme_fails(second, heldout.RUBRIC_MD, heldout.PRE_FIX_NOTE,
                  heldout.RUBRIC_POINTER + " below.\n\n" + heldout.PRE_FIX_NOTE, "has 2 lines starting")


def test_second_rubric_md_pointer_wrong_link_target(second):
    _readme_fails(second, heldout.RUBRIC_MD, heldout.RUBRIC_POINTER_LINK, "(docs/evidence/step-6-judge-heldout.md)",
                  "pointer does not link")


def test_second_rubric_md_pre_fix_note_missing(second):
    _readme_fails(second, heldout.RUBRIC_MD, heldout.PRE_FIX_NOTE + "\n", "", "pre-fix note 0 times")


def test_second_rubric_md_pre_fix_note_twice(second):
    _readme_fails(second, heldout.RUBRIC_MD, heldout.PRE_FIX_NOTE,
                  heldout.PRE_FIX_NOTE + "\n\n" + heldout.PRE_FIX_NOTE, "pre-fix note 2 times")


# The evidence file once the second figure exists (AC-18), and the whole second freeze (AC-12).


def _evidence_fails(root: Path, old: str, new: str, match: str) -> None:
    _replace(root, heldout.EVIDENCE, old, new)
    with pytest.raises(heldout.CheckFailed, match=match):
        heldout.check_evidence()


def test_second_evidence_passes(second):
    assert heldout.check_evidence() is None


def test_second_evidence_passes_with_crashes(second_crashed):
    assert heldout.check_evidence() is None


def test_second_evidence_result_section_edited(second):
    _evidence_fails(second, "## The result\n\n", "## The result\n\nAs measured.\n\n", "is not byte-identical")


def test_second_evidence_rescore_section_not_next(second):
    new12 = _second_result(second)["judge"]["sha"][:12]
    heading = heldout.RESCORE_HEADING.format(new12=new12)
    _evidence_fails(second, heading, "## Notes\n\nNone.\n\n" + heading, "the section after '## The result' is '## Notes'")


@pytest.mark.parametrize("which", ["side-by-side table", "result table", "pairs_changed table"])
def test_second_evidence_table_differs(second, which):
    second_result = _second_result(second)
    part = {"side-by-side table": heldout.rescore_table(_result(second), second_result),
            "result table": heldout.evidence_table(second_result),
            "pairs_changed table": heldout.pairs_changed_table(second_result)}[which]
    header = part.splitlines()[0]
    text = (second / heldout.EVIDENCE).read_text()
    i = text.index(heldout.RESCORE_HEADING.format(new12=second_result["judge"]["sha"][:12]))
    (second / heldout.EVIDENCE).write_text(text[:i] + text[i:].replace(header, header.replace(" |", "  |", 1), 1))
    with pytest.raises(heldout.CheckFailed, match=f"has no {which}"):
        heldout.check_evidence()


def test_second_evidence_lacks_a_caveat(second):
    result = _second_result(second)
    sentence = heldout.rescore_caveats(result["rescore"], result["judge"]["sha"])[1]
    _evidence_fails(second, sentence, sentence[:-4], "re-score section lacks")


def test_second_evidence_crash_caveat_missing(second_crashed):
    crash2 = _crash2(second_crashed)
    text = (second_crashed / heldout.EVIDENCE).read_text()
    i = text.index(heldout.RESCORE_HEADING.format(new12=_second_result(second_crashed)["judge"]["sha"][:12]))
    (second_crashed / heldout.EVIDENCE).write_text(text[:i] + text[i:].replace(crash2 + "\n", "", 1))
    with pytest.raises(heldout.CheckFailed, match="lines are not exactly"):
        heldout.check_evidence()


def test_second_evidence_crash_caveat_in_another_section(second_crashed):
    crash2 = [c for c in _second_result(second_crashed)["caveats"] if c.startswith(heldout.CRASH_CAVEAT)][0]
    _evidence_fails(second_crashed, "## Crashes\n\n", f"## Crashes\n\n{crash2}\n\n", "lines are not exactly")


def test_second_evidence_crash_caveat_without_a_crash(second):
    _evidence_fails(second, "- judge shas:", "judge crashed on 1 of 9 calls\n\n- judge shas:", "lines are not exactly")


def test_second_evidence_crash_record_missing(second_crashed):
    record = json.loads((second_crashed / heldout.CRASHES_2).read_text().splitlines()[0])
    _evidence_fails(second_crashed, f"crashed at {record['crashed_at']}", "crashed at some point",
                    "lacks the second crash record")


@pytest.mark.parametrize("n", range(len(heldout.DISCLOSURES)))
def test_second_evidence_disclosure_missing(second, n):
    _evidence_fails(second, heldout.DISCLOSURES[n], heldout.DISCLOSURES[n][:-3], "disclosures lack")


@pytest.mark.parametrize("what", ["fix commit", "date", "published", "decided", "first sha", "second sha"])
def test_second_evidence_disclosure_value_missing(second, what):
    record = heldout.frozen(heldout.SECOND)
    fixed_on = heldout._committed_at(record["fix_commit"]).strftime("%Y-%m-%d")
    old = {"fix commit": f"is {record['fix_commit']}", "date": f"committed {fixed_on}",
           "published": "was published in", "decided": "the labels were known",
           "first sha": f"judge shas: {_result(second)['judge']['sha']}",
           "second sha": f"then {_second_result(second)['judge']['sha']}",
           "cost": f"the re-score cost ${'%.2f' % _second_result(second)['cost']['judge_usd']}"}[what]
    _evidence_fails(second, old, "x", "disclosures lack")


def test_second_evidence_since_the_fix_missing(second):
    since = heldout.SINCE_THE_FIX.format(new12=_second_result(second)["judge"]["sha"][:12])
    _evidence_fails(second, since + "\n", "", "is not followed by")


def test_second_evidence_qualifier_missing(second):
    _evidence_fails(second, "(Through the parent of the parse-fix commit", "(Through the parse-fix commit",
                    "without .* as the next line")


def test_second_evidence_qualified_paragraph_edited(second):
    _evidence_fails(second, STALE_EVIDENCE[-1], "if the sha moves at all.", "no longer has the passage")


def test_second_evidence_refusal_paragraph_edited(second):
    _evidence_fails(second, REFUSAL[0], REFUSAL[0] + " now", "no longer has the paragraph starting")


def test_second_evidence_exception_missing(second):
    _evidence_fails(second, heldout.EXCEPTION_START, "Exception:", "is not followed by one starting")


@pytest.mark.parametrize("phrase", heldout.EXCEPTION_PHRASES)
def test_second_evidence_exception_lacks_a_phrase(second, phrase):
    text = (second / heldout.EVIDENCE).read_text()
    i = text.index(heldout.EXCEPTION_START)
    (second / heldout.EVIDENCE).write_text(text[:i] + text[i:].replace(phrase, "x", 1))
    with pytest.raises(heldout.CheckFailed, match="paragraph lacks"):
        heldout.check_evidence()


def test_second_evidence_cost_row_missing(second):
    prefix = heldout.RESCORE_COST_ROW.format(new12=_second_result(second)["judge"]["sha"][:12])
    _evidence_fails(second, prefix, "| held-out judge, again", "cost section has no row starting")


@pytest.mark.parametrize("phrase", heldout.DEVIATION_PHRASES)
def test_second_evidence_deviation_missing(second, phrase):
    text = (second / heldout.EVIDENCE).read_text()
    i = text.index(heldout.DEVIATIONS_HEADING)
    (second / heldout.EVIDENCE).write_text(text[:i] + text[i:].replace(phrase, "x"))
    with pytest.raises(heldout.CheckFailed, match="Deviations section lacks"):
        heldout.check_evidence()


def test_second_evidence_capture_line_not_exact(second):
    _evidence_fails(second, heldout.CAPTURE_LINE, heldout.CAPTURE_LINE + " at all", "has no line .`tool_input`")


def test_second_evidence_provider_errors_line_missing(second):
    _evidence_fails(second, "provider-error invocations in the re-score: 0", "provider errors: none",
                    "has no line 'provider-error invocations")


def test_second_evidence_existing_line_edited(second):
    _evidence_fails(second, "None.", "Nothing.", "line [0-9]+ at [0-9a-f]{12} is edited or gone")


def test_wording_scan_flags_a_corrected_figure():
    diff = "+++ b/README.md\n@@ -1 +1 @@\n+the corrected figure is 30/32\n"
    assert heldout.wording_scan(diff, "0123456789ab") == ["the corrected figure is 30/32"]


def test_wording_scan_flags_a_new_held_out_set():
    assert heldout.wording_scan("+a new held-out set gives 30/32\n", "0123456789ab") == ["a new held-out set gives 30/32"]


@pytest.mark.parametrize("line", [
    "+the figure is 30/32, not the parse fix",
    "+the Updated row",
    "+judge sha 0123456789ab gives the true figure",
    "+29/32 was conservative",
    "+what 29/32 should have been",
    "+a fresh set of pairs, the set",
])
def test_wording_scan_flags_each_word(line):
    assert heldout.wording_scan(line, "0123456789ab") == [line[1:]]


@pytest.mark.parametrize("line", [
    "+A new figure for a changed judge needs a new held-out set.",
    "+- the first-freeze checks now run over fixed commits",
    "+the same set seen twice, weaker than a fresh set",
    "+re-scored once on the same 32 held-out pairs after a parse fix, judge sha 0123456789ab",
    "-the corrected figure is 30/32",
    "+++ b/fixed row",
])
def test_wording_scan_passes(line):
    assert heldout.wording_scan(line, "0123456789ab") == []


def test_second_freeze_end_to_end_passes(second, capsys):
    assert helpers.cli().main(["verify"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True and out["base"] == heldout.FIRST_BASE


def test_second_freeze_end_to_end_passes_with_crashes(second_crashed, capsys):
    assert helpers.cli().main(["verify"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_second_freeze_end_to_end_fails_on_a_docs_violation(second, capsys):
    _replace(second, heldout.EVIDENCE, heldout.CAPTURE_LINE, "captured")
    helpers.commit(second, "edit the evidence", heldout.EVIDENCE)
    _fails(capsys, "evidence:")
