"""`check_labels()` and `check_label_timing()`: the attempt rules and labelling after the build (AC-17, AC-20)."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from rubric.validation import heldout

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures" / "heldout"))
import helpers  # noqa: E402

BUILD_DATE = "2026-12-09T09:00:30Z"


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    base = tmp_path_factory.mktemp("labels")
    root = base / "repo"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(heldout, "ROOT", root)
        helpers.stage(root, build=True, build_date=BUILD_DATE)
        for labeller in heldout.LABELLERS:
            for n in heldout.read_chunks():
                helpers.session(base / "sessions", labeller, int(n))
    return root


@pytest.fixture
def repo(template, tmp_path, monkeypatch):
    root = tmp_path / "repo"
    shutil.copytree(template, root)
    monkeypatch.setattr(heldout, "ROOT", root)
    return root


def _audit_path(root: Path, labeller="a", chunk=1, attempt=1) -> Path:
    return root / heldout.labels_rel(labeller, chunk, attempt, audit=True)


def _edit_audit(root: Path, labeller="a", chunk=1, k=1, **changes) -> None:
    p = _audit_path(root, labeller, chunk, k)
    record = json.loads(p.read_text())
    record.update(changes)
    p.write_text(json.dumps(record, indent=2) + "\n")


def _rewrite_labels(root: Path, rows: list[dict], labeller="a", chunk=1, attempt=1) -> None:
    """Replace a labels copy and keep the audit's sha in step, so only the content is wrong."""
    p = root / heldout.labels_rel(labeller, chunk, attempt)
    p.write_text("".join(json.dumps(r) + "\n" for r in rows))
    _edit_audit(root, labeller, chunk, attempt, labels_sha256=heldout.sha256_bytes(p.read_bytes()))


def _rows(root: Path, labeller="a", chunk=1, attempt=1) -> list[dict]:
    text = (root / heldout.labels_rel(labeller, chunk, attempt)).read_text()
    return [json.loads(line) for line in text.splitlines()]


def _move_attempt(root: Path, labeller: str, chunk: int, old: int, new: int) -> None:
    for audit in (True, False):
        src = root / heldout.labels_rel(labeller, chunk, old, audit=audit)
        if src.exists():
            src.rename(root / heldout.labels_rel(labeller, chunk, new, audit=audit))
    _edit_audit(root, labeller, chunk, new, attempt=new)


def _add_failed_attempt_before(root: Path, labeller="a", chunk=1, *, ok=False, complete=True, sid="earlier") -> None:
    """Shift the effective attempt up one and put a copy of it, changed, in front as attempt 1."""
    _move_attempt(root, labeller, chunk, 1, 2)
    for audit in (True, False):
        shutil.copyfile(root / heldout.labels_rel(labeller, chunk, 2, audit=audit),
                        root / heldout.labels_rel(labeller, chunk, 1, audit=audit))
    _edit_audit(root, labeller, chunk, 1, attempt=1, ok=ok, complete=complete, subagent_id=sid)


def _fails(match: str, check=heldout.check_labels) -> None:
    with pytest.raises(heldout.CheckFailed, match=match):
        check()


def test_valid_labels_pass_both_checks(repo):
    assert heldout.check_labels() is None
    assert heldout.check_label_timing() is None
    assert len(heldout.effective_attempts()) == 2 * len(heldout.read_chunks())


def test_a_failed_earlier_attempt_is_allowed(repo):
    _add_failed_attempt_before(repo)
    assert heldout.check_labels() is None


def test_missing_attempt(repo):
    _audit_path(repo, "b", 2).unlink()
    (repo / heldout.labels_rel("b", 2, 1)).unlink()
    _fails("labeller b chunk 2 has no attempt")


def test_attempts_not_contiguous(repo):
    _move_attempt(repo, "a", 1, 1, 2)
    _fails(r"labeller a chunk 1 attempts \[2\] are not contiguous from 1")


def test_more_than_three_attempts(repo):
    _move_attempt(repo, "a", 1, 1, 4)
    for k in (1, 2, 3):
        for audit in (True, False):
            shutil.copyfile(repo / heldout.labels_rel("a", 1, 4, audit=audit), repo / heldout.labels_rel("a", 1, k, audit=audit))
        _edit_audit(repo, "a", 1, k, attempt=k, ok=False, subagent_id=f"earlier-{k}")
    _fails("has 4 attempts, more than 3")


def test_effective_attempt_not_ok(repo):
    _edit_audit(repo, ok=False)
    _fails("effective attempt 1 is not ok")


def test_effective_attempt_not_complete(repo):
    _edit_audit(repo, complete=False)
    _fails("effective attempt 1 is not complete")


@pytest.mark.parametrize("field, value, problem", [
    ("paths_outside_allowed", ["/etc/hosts"], "touched paths outside"),
    ("disallowed_tools", ["Shell"], "used a disallowed tool"),
    ("prompt_matches", False, "was not given the prompt unchanged"),
    ("transcript", "agent-transcripts/orch/subagents/x.jsonl", "does not start <local>/"),
])
def test_effective_audit_fields(repo, field, value, problem):
    _edit_audit(repo, **{field: value})
    _fails(problem)


def test_labels_copy_is_not_the_audited_bytes(repo):
    p = repo / heldout.labels_rel("a", 1, 1)
    p.write_text(p.read_text() + "\n")
    _fails("is not the audited byte copy")


def test_labels_copy_missing(repo):
    (repo / heldout.labels_rel("a", 1, 1)).unlink()
    _fails("labels file and labels_sha256 disagree")


def test_earlier_attempt_ok_and_complete(repo):
    _add_failed_attempt_before(repo, ok=True, complete=True)
    _fails("attempt 1 is ok and complete but is not the last attempt")


def test_subagent_reused(repo):
    other = json.loads(_audit_path(repo, "b", 1).read_text())["subagent_id"]
    _edit_audit(repo, "a", 2, subagent_id=other)
    _fails(f"reuses subagent {other}")


def test_mixed_subagent_model(repo):
    _edit_audit(repo, "b", 2, subagent_model="another-model")
    _fails("subagent_model differs across audits")


@pytest.mark.parametrize("value", ["", None])
def test_empty_subagent_model(repo, value):
    _edit_audit(repo, subagent_model=value)
    _fails("has no subagent_model")


def test_model_source_not_declared(repo):
    _edit_audit(repo, subagent_model_source="read from transcript")
    _fails("subagent_model_source is not")


def test_incomplete_labels_file(repo):
    _rewrite_labels(repo, _rows(repo)[:-1])
    _fails("does not label every case once")


def test_unknown_id_in_labels_file(repo):
    _rewrite_labels(repo, _rows(repo) + [{"id": "c-ffffffff", "passed": True, "note": ""}])
    _fails("does not label every case once")


def test_unknown_file_in_the_labels_folder(repo):
    (repo / heldout.LABELS / "labeller_c_chunk1_attempt1.jsonl").write_text("")
    _fails("is not a labeller file of this set")


def test_labels_without_an_audit(repo):
    (repo / heldout.labels_rel("a", 1, 2)).write_text("")
    _fails("has no audit")


def test_timing_null_started_at(repo):
    _edit_audit(repo, "b", 1, started_at=None)
    _fails("labeller b chunk 1 attempt 1 has no started_at", heldout.check_label_timing)


def test_timing_started_in_the_build_commits_own_minute(repo):
    _edit_audit(repo, started_at="2026-12-09T09:00:00Z")
    _fails(r"started 2026-12-09T09:00:00Z, not after the build commit \(2026-12-09T09:00:30Z\)",
           heldout.check_label_timing)


def test_timing_started_the_minute_after_the_build(repo):
    _edit_audit(repo, started_at="2026-12-09T09:01:00Z")
    assert heldout.check_label_timing() is None
