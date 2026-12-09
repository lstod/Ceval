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


# --- the parse fix is one commit, confined to the reply-reading statement (AC-4) -----------------

FIXED_JUDGE = helpers.CEVAL / "rubric" / "judge.py"


@pytest.fixture
def fixable(tmp_path, monkeypatch):
    """A repository whose root commit holds the judge files as first frozen, then a first freeze
    commit standing in for FIRST_FREEZE_COMMIT; the judge files are hashed from here."""
    root = helpers.init_repo(tmp_path / "repo", judge=True)
    monkeypatch.setattr(heldout, "ROOT", root)
    monkeypatch.setattr(heldout, "JUDGE_ROOT", root)
    helpers.write_json(root / heldout.FREEZE, {"judge_sha": "0" * 64, "judge_model": config.JUDGE,
                                               "files": sorted(heldout.judge_files())})
    monkeypatch.setattr(heldout, "FIRST_FREEZE_COMMIT", helpers.commit(root, "freeze", heldout.FREEZE))
    return root


def _write(root, rel: str, text: str) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text)


def _fix(root, text: str | None = None, *also: str) -> str:
    """Commit `text` (default: this checkout's fixed judge) as rubric/judge.py, with `also`."""
    _write(root, "rubric/judge.py", FIXED_JUDGE.read_text() if text is None else text)
    return helpers.commit(root, "fix", "rubric/judge.py", *also)


def _fails(match: str) -> None:
    with pytest.raises(heldout.CheckFailed, match=match):
        heldout.fix_commit()
        heldout.check_parse_fix_only()


def test_fix_commit_the_checkout_differs_only_inside_the_statement():
    before = helpers.real_bytes("rubric/judge.py").decode()
    assert FIXED_JUDGE.read_text() != before
    b, a = heldout.reply_statement(before), heldout.reply_statement(FIXED_JUDGE.read_text())
    assert b[0] == a[0] and before.splitlines()[b[1]:] == FIXED_JUDGE.read_text().splitlines()[a[1]:]


def test_parse_fix_passes_an_edit_inside_the_statement(fixable):
    fix = _fix(fixable)
    assert heldout.fix_commit() == fix
    assert heldout.check_parse_fix_only() is None


def test_fix_commit_refuses_no_fix(fixable):
    _fails("parse fix: 0 commits after .* touch rubric/judge.py, not 1")


def test_fix_commit_refuses_a_second_judge_commit(fixable):
    _fix(fixable)
    _fix(fixable, FIXED_JUDGE.read_text().replace("raw = json.loads(raw)", "raw = json.loads(raw)  # again"))
    _fails("parse fix: 2 commits after .* touch rubric/judge.py, not 1")


def test_fix_commit_refuses_a_fix_that_touches_another_path(fixable):
    _write(fixable, "notes.md", "x\n")
    _fix(fixable, None, "notes.md")
    _fails("parse fix: the fix commit [0-9a-f]{12} touches notes.md besides rubric/judge.py")


def test_fix_commit_refuses_a_merge(fixable):
    helpers.git(fixable, "checkout", "-q", "-b", "side")
    _write(fixable, "notes.md", "x\n")
    helpers.commit(fixable, "side", "notes.md")
    helpers.git(fixable, "checkout", "-q", "main")
    helpers.git(fixable, "merge", "-q", "--no-ff", "--no-commit", "side")
    _write(fixable, "rubric/judge.py", FIXED_JUDGE.read_text())
    helpers.git(fixable, "add", "rubric/judge.py")
    helpers.git(fixable, "commit", "-q", "-m", "merge with the fix")
    _fails("parse fix: the commit touching rubric/judge.py, [0-9a-f]{12}, is a merge")


@pytest.mark.parametrize("old, new, where", [
    ("You are grading one run", "You are grading a run", "line 37 differs before"),
    ("            max_tokens=4096,", "            max_tokens=4097,", r"line \d+ differs before"),
    ("import json\n", "import json\nimport re\n", "line 29 differs before"),
    ("        # A criterion the judge skipped", "        # A criterion the judge left out", r"line \d+ differs after"),
], ids=["judge_system", "converse_argument", "import", "line_after"])
def test_parse_fix_refuses_an_edit_outside_the_statement(fixable, old, new, where):
    text = FIXED_JUDGE.read_text()
    assert old in text
    _fix(fixable, text.replace(old, new, 1))
    _fails(f"parse fix: rubric/judge.py {where}")


def test_parse_fix_refuses_a_provider_change(fixable):
    _fix(fixable)
    _write(fixable, "eval/provider.py", (fixable / "eval" / "provider.py").read_text() + "\n# later\n")
    helpers.commit(fixable, "provider", "eval/provider.py")
    _fails("parse fix: eval/provider.py changed after")


@pytest.mark.parametrize("before_fix", [True, False], ids=["before_the_fix", "after_the_fix"])
def test_parse_fix_refuses_a_run_source_change(fixable, before_fix):
    det = fixable / "rubric" / "deterministic.py"

    def change():
        text = det.read_text()
        assert "\nclass Run:\n" in text
        _write(fixable, "rubric/deterministic.py", text.replace("\nclass Run:\n", "\nclass Run:  # changed\n", 1))
        helpers.commit(fixable, "run", "rubric/deterministic.py")

    if before_fix:
        change()
    _fix(fixable)
    if not before_fix:
        change()
    _fails("parse fix: the Run class differs at")


def test_parse_fix_refuses_an_extra_first_party_module(fixable, monkeypatch):
    _fix(fixable)
    extra = types.ModuleType("stub_first_party")
    extra.__file__ = str(config.CEVAL_ROOT / "scorecard" / "store.py")
    monkeypatch.setattr(judge_mod, "stub_first_party", extra, raising=False)
    _fails(r"parse fix: judge_files\(\) is .*scorecard/store.py")


def test_parse_fix_refuses_another_judge_model(fixable, monkeypatch):
    _fix(fixable)
    monkeypatch.setattr(config, "JUDGE", "claude-opus-5-5")
    _fails("parse fix: config.JUDGE 'claude-opus-5-5' is not the frozen")


# --- freeze --second (AC-6) ------------------------------------------------------------------------


@pytest.fixture(scope="module")
def first_finished(tmp_path_factory):
    """A labelled repository whose first freeze is scored and agreed, still on `judge-heldout`."""
    root = tmp_path_factory.mktemp("second") / "repo"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(heldout, "ROOT", root)
        mp.setattr(heldout, "JUDGE_ROOT", root)
        helpers.stage(root, labelled=True)
        helpers.finish_first(root)
    return root


@pytest.fixture
def ready(first_finished, tmp_path, monkeypatch):
    """`first_finished` merged, on `judge-verdicts-string` with the parse fix committed, not yet frozen."""
    import shutil

    root = tmp_path / "repo"
    shutil.copytree(first_finished, root)
    monkeypatch.setattr(heldout, "ROOT", root)
    monkeypatch.setattr(heldout, "JUDGE_ROOT", root)
    helpers.stage_second(root, monkeypatch, freeze=False)
    return root


SECOND_KEYS = {"freeze", "judge_sha", "judge_model", "files", "source", "frozen_at", "base_commit", "branch_base",
               "first_freeze", "fix_commit", "fix_parent_sha", "ruling", "statement", "planned",
               "in_sample_no_verdict", "no_verdict_ruling"}


def test_freeze_second_writes_every_field(ready, capsys):
    first = heldout.frozen()
    assert helpers.cli().main(["freeze", "--second"]) == 0
    printed = json.loads(capsys.readouterr().out)
    record = json.loads((ready / heldout.FREEZE_2).read_text())
    assert set(record) == SECOND_KEYS
    assert printed == {k: record[k] for k in ("judge_sha", "judge_model", "files", "fix_commit")}
    assert record["freeze"] == 2 and record["judge_model"] == "claude-sonnet-5-5"
    assert record["judge_sha"] == heldout.judge_sha() != first["judge_sha"]
    assert first["judge_sha"] == "b0ad73508a4196efee0dc9f763718dc579c1192277c1ed912a30d5ed99f9e779"
    assert record["files"] == ["eval/provider.py", "rubric/judge.py"]
    assert record["source"] == ["rubric.deterministic.Run"]
    assert record["base_commit"] == helpers.git(ready, "rev-parse", "HEAD") == record["fix_commit"]
    assert record["fix_commit"] == heldout.fix_commit()
    assert record["fix_parent_sha"] == first["judge_sha"]
    assert record["branch_base"] == helpers.git(ready, "merge-base", "main", "HEAD") == heldout.FIRST_MERGE
    agreed = json.loads((ready / heldout.AGREEMENT).read_text())["judge_vs"]["consensus"]["agreement"]
    assert record["first_freeze"] == {
        "path": heldout.FREEZE, "commit": heldout.FIRST_FREEZE_COMMIT, "judge_sha": first["judge_sha"],
        "agreement": heldout.AGREEMENT, "published_in": heldout.FIRST_MERGE,
        "figure": f"{agreed['k']}/{agreed['n']}"}
    assert record["ruling"] == heldout.SECOND_RULING
    assert record["statement"] == heldout.STATEMENT
    assert heldout.STATEMENT == ("This judge scores the same 32 held-out pairs once. Its figure is reported as "
                                 "measured, whatever it is, beside 29/32 under judge sha b0ad73508a41, and is "
                                 "never re-run.")
    assert record["planned"] == {"calls": len(heldout.needed_calls()), "usd": "about 1.06-1.10"}
    assert record["in_sample_no_verdict"] == 0 and record["no_verdict_ruling"] is None


def _refuses(root, capsys, argv=("freeze", "--second"), match: str = "") -> str:
    before = _files(root)
    assert helpers.cli().main(list(argv)) == 2
    err = capsys.readouterr().err
    assert err.startswith("refused: ") and match in err, err
    assert _files(root) == before
    return err


def test_freeze_second_refuses_a_second_time(ready, capsys):
    assert helpers.cli().main(["freeze", "--second"]) == 0
    capsys.readouterr()
    _refuses(ready, capsys, match="heldout-freeze-2.json exists")


@pytest.mark.parametrize("name", ["heldout-freeze-3.json", "heldout-freeze-x.json"])
def test_freeze_second_refuses_a_third_freeze_file(ready, capsys, name):
    (ready / heldout.VALIDATION / name).write_text("{}\n")
    _refuses(ready, capsys, match=f"{name} exists")


def test_freeze_second_refuses_without_the_first_freeze(ready, capsys):
    (ready / heldout.FREEZE).unlink()
    _refuses(ready, capsys, match="heldout-freeze.json is missing")


def test_freeze_second_refuses_another_model(ready, capsys, monkeypatch):
    monkeypatch.setattr(config, "JUDGE", "claude-opus-5-5")
    _refuses(ready, capsys, match="config.JUDGE is 'claude-opus-5-5'")


def test_freeze_second_refuses_the_first_sha(ready, capsys, monkeypatch):
    first = heldout.frozen()["judge_sha"]
    monkeypatch.setattr(heldout, "judge_sha", lambda: first)
    _refuses(ready, capsys, match="is the first freeze's")


def test_freeze_second_refuses_a_second_judge_commit(ready, capsys):
    judge = ready / "rubric" / "judge.py"
    judge.write_text(judge.read_text().replace("raw = json.loads(raw)", "raw = json.loads(raw)  # again"))
    helpers.commit(ready, "again", "rubric/judge.py")
    _refuses(ready, capsys, match="2 commits after")


def test_freeze_second_refuses_an_edit_outside_the_statement(ready, capsys):
    prov = ready / "eval" / "provider.py"
    prov.write_text(prov.read_text() + "\n# later\n")
    helpers.commit(ready, "provider", "eval/provider.py")
    _refuses(ready, capsys, match="eval/provider.py changed after")


@pytest.mark.parametrize("rel", ["rubric/judge.py", "eval/provider.py", "rubric/deterministic.py"])
def test_freeze_second_refuses_uncommitted_judge_bytes(ready, capsys, rel):
    target = ready / rel
    target.write_text(target.read_text() + "\n# not committed\n")
    _refuses(ready, capsys, match="differs from HEAD")


@pytest.mark.parametrize("rel", [heldout.JUDGE_LOG_2, heldout.CRASHES_2])
def test_freeze_second_refuses_an_existing_second_log(ready, capsys, rel):
    (ready / rel).write_text("")
    _refuses(ready, capsys, match=f"{rel} exists before the second freeze")


def test_freeze_second_refuses_a_branch_base_without_the_first_merge(ready, capsys):
    helpers.git(ready, "branch", "-f", "main", f"{heldout.FIRST_MERGE}^1")
    _refuses(ready, capsys, match="does not contain FIRST_MERGE")


def test_freeze_second_refuses_without_the_first_agreement(ready, capsys):
    (ready / heldout.AGREEMENT).unlink()
    _refuses(ready, capsys, match="heldout-agreement.json is missing")


def test_freeze_second_refuses_a_ruling(ready, capsys):
    _refuses(ready, capsys, argv=("freeze", "--second", "--ruling", "x"), match="--ruling is for the first freeze")


def test_freeze_second_leaves_plain_freeze_refusing(ready, capsys):
    _refuses(ready, capsys, argv=("freeze",), match="heldout-freeze.json exists")
    assert helpers.cli().main(["freeze", "--second"]) == 0
    capsys.readouterr()
    _refuses(ready, capsys, argv=("freeze",), match="heldout-freeze.json exists")
