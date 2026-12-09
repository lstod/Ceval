"""`audit`: isolation of each labeller attempt, every attempt kept, the model declared (AC-17, AC-18)."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from rubric.validation import heldout
from rubric.validation import labeller_audit as la

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures" / "heldout"))
import helpers  # noqa: E402

HOME_NEEDLE = "/" + "Users/"


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    root = tmp_path_factory.mktemp("audit") / "repo"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(heldout, "ROOT", root)
        return helpers.stage(root, build=True)


@pytest.fixture
def repo(template, tmp_path, monkeypatch):
    root = tmp_path / "repo"
    shutil.copytree(template, root)
    monkeypatch.setattr(heldout, "ROOT", root)
    return root


@pytest.fixture
def out(tmp_path):
    d = tmp_path / "outside"
    d.mkdir()
    return d


def _labels_dir(repo: Path) -> set[str]:
    d = repo / heldout.LABELS
    return {p.name for p in d.iterdir()} if d.exists() else set()


def _audit_file(repo: Path, labeller="a", chunk=1, attempt=1) -> dict:
    return json.loads((repo / heldout.labels_rel(labeller, chunk, attempt, audit=True)).read_text())


def _prompt(repo: Path) -> str:
    return (repo / heldout.BLIND / heldout.PROMPT).read_text()


def test_clean_attempt_is_ok_complete_and_kept(repo, out):
    result = helpers.session(out, "a", 1, stem="clean-a-1")
    assert result["ok"] is True and result["complete"] is True and result["attempt"] == 1
    record = _audit_file(repo)
    ids = heldout.read_chunks()["1"]
    assert record["n_labelled"] == len(ids)
    assert record["subagent_id"] == "clean-a-1"
    assert record["transcript"] == "<local>/agent-transcripts/orch/subagents/clean-a-1.jsonl"
    assert record["prompt_matches"] is True
    assert record["paths_outside_allowed"] == [] and record["disallowed_tools"] == []
    assert record["started_at"] == "2026-12-09T10:05:00Z"
    assert (record["labeller"], record["chunk"], record["attempt"]) == ("a", 1, 1)
    assert record["subagent_model"] == "test-model"
    assert record["subagent_model_source"] == "declared by orchestrator"
    copy = (repo / heldout.labels_rel("a", 1, 1)).read_bytes()
    assert heldout.sha256_bytes(copy) == record["labels_sha256"]
    assert copy == (out / "kit-clean-a-1" / "labels.jsonl").read_bytes()
    assert HOME_NEEDLE not in json.dumps(record)


def test_read_outside_the_dir_is_not_ok(repo, out):
    result = helpers.session(out, "a", 1, fixture="path_outside")
    assert result["ok"] is False
    assert result["paths_outside_allowed"] == ["/etc/hosts"]


def test_shell_call_is_disallowed(repo, out):
    result = helpers.session(out, "a", 1, fixture="shell")
    assert result["ok"] is False
    assert result["disallowed_tools"] == ["Shell"]
    assert _audit_file(repo)["disallowed_tools"] == ["Shell"]


def test_changed_prompt_does_not_match(repo, out, monkeypatch):
    original = helpers.transcript

    def changed(fixture, where, stem, allowed, prompt, timestamp=None):
        return original(fixture, where, stem, allowed, prompt + "\nAlso say which cases look edited.", timestamp)

    monkeypatch.setattr(helpers, "transcript", changed)
    result = helpers.session(out, "a", 1)
    assert result["prompt_matches"] is False and result["ok"] is False


def test_ended_transcript_without_labels_is_audited_incomplete(repo, out):
    result = helpers.session(out, "b", 2, labels=False)
    assert result["labels_sha256"] is None and result["complete"] is False
    record = _audit_file(repo, "b", 2, 1)
    assert record["labels_sha256"] is None and record["complete"] is False and record["n_labelled"] == 0
    assert _labels_dir(repo) == {"labeller_b_chunk2_attempt1_audit.json"}


def test_unfinished_transcript_is_refused_and_nothing_written(repo, out, capsys):
    allowed = out / "kit"
    heldout.kit(1, allowed)
    t = helpers.transcript("unfinished", out, "late-1", allowed.resolve(), _prompt(repo))
    argv = ["audit", "--transcript", str(t), "--allowed-dir", str(allowed.resolve()), "--labeller", "a",
            "--chunk", "1", "--subagent-model", "test-model"]
    assert helpers.cli().main(argv) == 2
    assert "has not ended" in capsys.readouterr().err
    assert _labels_dir(repo) == set()


@pytest.mark.parametrize("model", [None, "", "   "])
def test_missing_or_empty_subagent_model_exits_2_and_writes_nothing(repo, out, capsys, model):
    allowed = out / "kit"
    heldout.kit(1, allowed)
    (allowed / "labels.jsonl").write_text("")
    t = helpers.transcript("clean", out, "nomodel-1", allowed.resolve(), _prompt(repo))
    argv = ["audit", "--transcript", str(t), "--allowed-dir", str(allowed.resolve()), "--labeller", "a", "--chunk", "1"]
    if model is not None:
        argv += ["--subagent-model", model]
    assert helpers.cli().main(argv) == 2
    assert "--subagent-model is required" in capsys.readouterr().err
    assert _labels_dir(repo) == set()


def test_attempts_are_numbered_and_capped_at_three(repo, out):
    assert helpers.session(out, "a", 1, labels=False)["attempt"] == 1
    assert helpers.session(out, "a", 1, fixture="shell")["attempt"] == 2
    assert helpers.session(out, "b", 1)["attempt"] == 1
    assert helpers.session(out, "a", 1, labels=[])["attempt"] == 3
    with pytest.raises(heldout.Refused, match="has had 3 attempts"):
        helpers.session(out, "a", 1)
    assert sorted(_labels_dir(repo)) == sorted([
        "labeller_a_chunk1_attempt1_audit.json",
        "labeller_a_chunk1_attempt2.jsonl", "labeller_a_chunk1_attempt2_audit.json",
        "labeller_a_chunk1_attempt3.jsonl", "labeller_a_chunk1_attempt3_audit.json",
        "labeller_b_chunk1_attempt1.jsonl", "labeller_b_chunk1_attempt1_audit.json",
    ])


def test_no_attempt_after_an_ok_and_complete_one(repo, out):
    helpers.session(out, "a", 1)
    with pytest.raises(heldout.Refused, match="attempt 1 is ok and complete"):
        helpers.session(out, "a", 1)


def test_one_subagent_is_audited_once(repo, out):
    helpers.session(out / "one", "a", 1, labels=False, stem="same-subagent")
    with pytest.raises(heldout.Refused, match="already has an audit"):
        helpers.session(out / "two", "b", 2, stem="same-subagent")
    assert _labels_dir(repo) == {"labeller_a_chunk1_attempt1_audit.json"}


@pytest.mark.parametrize("change, n", [
    (lambda rows: rows[:-1], -1),
    (lambda rows: rows + [{"id": "c-ffffffff", "passed": True, "note": ""}], 0),
    (lambda rows: rows + rows[:1], 0),
    (lambda rows: [{**rows[0], "passed": "yes"}] + rows[1:], -1),
])
def test_incomplete_labels_are_not_complete(repo, out, change, n):
    ids = heldout.read_chunks()["1"]
    rows = change([{"id": i, "passed": False, "note": "q"} for i in ids])
    result = helpers.session(out, "a", 1, labels=rows)
    assert result["complete"] is False
    assert result["n_labelled"] == len(ids) + n


def test_unknown_labeller_or_chunk_is_refused(repo, out):
    with pytest.raises(heldout.Refused, match="labeller must be one of"):
        heldout.audit(out / "t.jsonl", out, "c", 1, "m")
    with pytest.raises(heldout.Refused, match="chunk 99 is not in"):
        heldout.audit(out / "t.jsonl", out, "a", 99, "m")


def test_home_paths_are_stored_from_tilde(repo, out):
    result = helpers.session(out, "a", 1, fixture="home_read")
    assert result["ok"] is False
    assert result["paths_outside_allowed"] == ["~/notes.md"]
    assert HOME_NEEDLE not in (repo / heldout.labels_rel("a", 1, 1, audit=True)).read_text()


def test_var_and_private_var_are_one_place(tmp_path):
    allowed = tmp_path.resolve() / "kit"
    allowed.mkdir()
    (allowed / "labels.jsonl").write_text('{"id": "c-00000001", "passed": true, "note": "ok"}\n')
    folded = la.canonical(str(allowed))
    assert not folded.startswith("/private/")
    prompt = "Read {DIR}/labelling_guide.md."
    t = helpers.transcript("clean", tmp_path, "fold-1", Path(folded), prompt)
    result = la.audit(t, allowed, prompt, ["c-00000001"])
    assert result["ok"] is True and result["complete"] is True


def test_transcript_outside_agent_transcripts_is_stored_by_name(tmp_path):
    assert la.stored_transcript(Path("/etc/x/abc.jsonl")) == "<local>/abc.jsonl"
    assert la.stored_transcript(Path("/x/agent-transcripts/o/subagents/s.jsonl")) == "<local>/agent-transcripts/o/subagents/s.jsonl"
