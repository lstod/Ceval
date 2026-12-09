"""scripts/skill_files_sha.py: one hash for the four prompt files, with no Ceval or BizData import (AC-9)."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

from eval import bizdata, config, skills

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "skill_files_sha.py"

GIT_ENV = {
    "GIT_AUTHOR_NAME": "test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
}


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), "-c", "commit.gpgSign=false", *args],
        capture_output=True, text=True, env={**os.environ, **GIT_ENV}, check=True,
    )
    return done.stdout.strip()


def _sha(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True)


def _load():
    import importlib.util

    spec = importlib.util.spec_from_file_location("_skill_files_sha", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def tree(tmp_path):
    """A BizData-shaped git repo holding edited copies of the four files, committed."""
    repo = tmp_path / "bizdata"
    for path in _load().FILES:
        src = config.BIZDATA_ROOT / path
        dst = repo / path
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(src.read_bytes() + f"\nedited in {path}\n".encode())
    (repo / "server").mkdir()
    (repo / "server" / "app.py").write_text("")
    _git(tmp_path, "init", "-q", str(repo))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "four files")
    return repo


def test_ac9_standard_library_only():
    """AC-9: every import in the script is a standard-library module."""
    tree_ = ast.parse(SCRIPT.read_text())
    names = set()
    for node in ast.walk(tree_):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            names.add(node.module.split(".")[0])
    assert names
    assert names <= sys.stdlib_module_names, names - sys.stdlib_module_names


def test_ac9_files_are_the_prompt_files():
    """AC-9: the three Skills are eval.bizdata's, then the self-check, in that order."""
    files = _load().FILES
    assert files[:3] == tuple(f"plugin/skills/{s}/SKILL.md" for s in bizdata.SKILLS)
    assert files[3] == f"plugin/skills/{skills.SELF_CHECK}"


def test_ac9_same_sha_in_every_mode(tree, tmp_path):
    """AC-9: --dir, --repo/--ref and an overlay written from the repo give one sha."""
    by_dir = _sha("--dir", str(tree))
    by_ref = _sha("--repo", str(tree), "--ref", "HEAD")
    overlay = tmp_path / "variants" / "pr-head"
    written = _sha("--repo", str(tree), "--ref", "HEAD", "--write-overlay", str(overlay))
    by_overlay = _sha("--dir", str(overlay))

    for done in (by_dir, by_ref, written, by_overlay):
        assert done.returncode == 0, done.stderr
    assert len(by_dir.stdout.strip()) == 64
    assert by_dir.stdout == by_ref.stdout == written.stdout == by_overlay.stdout


def test_ac9_sha_follows_the_bytes(tree):
    """AC-9: one changed byte in one file changes the sha; the base commit keeps its own."""
    base = _sha("--repo", str(tree), "--ref", "HEAD").stdout
    path = tree / "plugin/skills/house-format/SKILL.md"
    path.write_bytes(path.read_bytes() + b".")
    _git(tree, "commit", "-q", "-am", "one byte")
    assert _sha("--repo", str(tree), "--ref", "HEAD").stdout != base
    assert _sha("--repo", str(tree), "--ref", "HEAD^1").stdout == base


def test_ac9_missing_file_exits_3(tree):
    """AC-9: a deleted prompt file exits 3 and names the file, in both read modes."""
    _git(tree, "rm", "-q", "plugin/skills/house-format/assets/self-check.md")
    _git(tree, "commit", "-q", "-m", "drop the self-check")

    by_ref = _sha("--repo", str(tree), "--ref", "HEAD")
    assert by_ref.returncode == 3
    assert "plugin/skills/house-format/assets/self-check.md" in by_ref.stderr
    assert by_ref.stdout == ""

    by_dir = _sha("--dir", str(tree))
    assert by_dir.returncode == 3
    assert "plugin/skills/house-format/assets/self-check.md" in by_dir.stderr


def test_ac9_overlay_into_existing_dest_refused(tree, tmp_path):
    """AC-9: --write-overlay refuses a DEST that already exists, and writes nothing into it."""
    dest = tmp_path / "pr-head"
    dest.mkdir()
    done = _sha("--repo", str(tree), "--ref", "HEAD", "--write-overlay", str(dest))
    assert done.returncode == 3
    assert "already exists" in done.stderr
    assert list(dest.iterdir()) == []


def test_ac9_overlay_prompt_equals_tree_prompt(tree, tmp_path, monkeypatch):
    """AC-9: system_prompt over an overlay of a tree's files equals the prompt built under that tree."""
    variants = tmp_path / "variants"
    done = _sha("--repo", str(tree), "--ref", "HEAD", "--write-overlay", str(variants / "pr-head"))
    assert done.returncode == 0, done.stderr

    monkeypatch.setattr(config, "VARIANTS_DIR", variants)
    from_overlay = skills.system_prompt("pr-head")
    assert skills.overridden("pr-head") == [*bizdata.SKILLS, skills.SELF_CHECK]

    monkeypatch.setattr(bizdata, "BIZDATA_ROOT", tree)
    from_tree = skills.system_prompt("baseline")

    assert from_overlay == from_tree
    assert "edited in plugin/skills/house-format/assets/self-check.md" in from_tree
    monkeypatch.undo()
    assert skills.system_prompt("baseline") != from_tree
