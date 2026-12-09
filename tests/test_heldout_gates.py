"""The sha gate (AC-14): every step that reads the set refuses a set that is not the committed one,
before any side effect and before any provider is built."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

from eval import provider
from rubric.validation import heldout

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures" / "heldout"))
import helpers  # noqa: E402


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    root = tmp_path_factory.mktemp("gates") / "repo"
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
def calls(monkeypatch):
    """A fake provider that counts how often anything asks for one."""
    count = {"n": 0}

    def fake(*_args, **_kwargs):
        count["n"] += 1
        raise AssertionError("a gated step asked for a provider")

    monkeypatch.setattr(provider, "get", fake)
    return count


def _set_edited(root: Path) -> None:
    """The working set differs from heldout.sha256 (and from HEAD)."""
    s = root / heldout.SET
    s.write_text(s.read_text().replace('"chunk": 1', '"chunk": 2', 1))


def _sha_moved(root: Path) -> None:
    """heldout.sha256 rewritten to match an edited set, so it differs from HEAD."""
    _set_edited(root)
    data = (root / heldout.SET).read_bytes()
    (root / heldout.SHA).write_text(f"{heldout.sha256_bytes(data)}  {heldout.SET}\n")


def _set_committed_alone(root: Path) -> None:
    """HEAD holds an edited set beside the old sha; the working set is the old one again.

    The working set matches heldout.sha256 and heldout.sha256 matches HEAD, so only the
    comparison of the working set with HEAD catches it.
    """
    original = (root / heldout.SET).read_bytes()
    _set_edited(root)
    helpers.commit(root, "edit the set", heldout.SET)
    (root / heldout.SET).write_bytes(original)


def _sha_uncommitted(root: Path) -> None:
    helpers.git(root, "rm", "-q", "--cached", heldout.SHA)
    helpers.git(root, "commit", "-q", "-m", "untrack the sha")


BREAKS = {
    "set_differs_from_sha_file": (_set_edited, "differs from rubric/validation/heldout.sha256"),
    "sha_file_differs_from_head": (_sha_moved, "heldout.sha256 differs from HEAD"),
    "sha_file_not_committed": (_sha_uncommitted, "heldout.sha256 is not committed"),
    "set_differs_from_head": (_set_committed_alone, "heldout.jsonl differs from HEAD"),
}

# Each gated subcommand, as argv given a fresh output directory outside the repository.
COMMANDS = {
    "kit": lambda out: ["kit", "--chunk", "1", "--dest", str(out)],
    "audit": lambda out: ["audit", "--transcript", str(out / "t.jsonl"), "--allowed-dir", str(out),
                          "--labeller", "a", "--chunk", "1", "--subagent-model", "test-model"],
    "score": lambda out: ["score"],
    "agree": lambda out: ["agree"],
}


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file() and ".git" not in p.parts}


def test_sha_gate_passes_on_the_committed_set(repo):
    assert heldout.sha_gate() is None


@pytest.mark.parametrize("command", sorted(COMMANDS))
@pytest.mark.parametrize("brk", sorted(BREAKS))
def test_sha_gate_refuses(repo, tmp_path, calls, capsys, command, brk):
    breaker, message = BREAKS[brk]
    breaker(repo)
    before = _tree(repo)
    out = tmp_path / "out"
    assert helpers.cli().main(COMMANDS[command](out)) == 2
    assert message in capsys.readouterr().err
    assert _tree(repo) == before
    assert not out.exists()
    assert calls["n"] == 0
