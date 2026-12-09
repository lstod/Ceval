"""Shared by tests/test_heldout_*.py: a temporary repository for heldout.ROOT, and the CLI."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path

CEVAL = Path(__file__).resolve().parents[3]
FIXTURES = Path(__file__).resolve().parent


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()


def init_repo(root: Path) -> Path:
    """An empty repository with one commit on `main`, authored as nobody in particular."""
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "test")
    git(root, "config", "user.email", "test@example.invalid")
    git(root, "config", "commit.gpgsign", "false")
    (root / ".keep").write_text("")
    commit(root, "root", ".keep")
    return root


def commit(root: Path, message: str, *paths: str, date: str | None = None) -> str:
    """Commit exactly `paths`; `date` (e.g. "2026-12-09T00:00:00Z") pins both git dates."""
    git(root, "add", "--", *paths)
    env = dict(os.environ)
    if date:
        env["GIT_COMMITTER_DATE"] = date
        env["GIT_AUTHOR_DATE"] = date
    subprocess.run(
        ["git", "commit", "-q", "-m", message, "--", *paths],
        cwd=root, capture_output=True, text=True, check=True, env=env,
    )
    return git(root, "rev-parse", "HEAD")


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


def in_sample(root: Path, no_verdict: int = 0) -> None:
    write_json(
        root / "rubric" / "validation" / "agreement-sonnet-5-5.json",
        {"summary": {"judge_model": "claude-sonnet-5-5", "no_verdict": no_verdict}, "rows": []},
    )


# Stored Sonnet 4.5 deep runs standing in for the Sonnet 5.5 sources, read-only: each is copied.
STAND_INS = {
    ("baseline", 9016): "runs/baseline/deep/fanout/sonnet-4-5/9002",
    ("regression", 9016): "runs/regression/deep/fanout/sonnet-4-5/9002",
    ("baseline", 9017): "runs/baseline/deep/fanout/sonnet-4-5/9003",
    ("regression", 9017): "runs/regression/deep/fanout/sonnet-4-5/9003",
}


def add_sources(root: Path, seeds=(9016, 9017)) -> list[str]:
    """Copy the stand-ins in as `sonnet-5-5` runs of `seeds`, rewriting seed and model only."""
    import shutil

    added = []
    for (variant, seed), src in STAND_INS.items():
        if seed not in seeds:
            continue
        rel = f"runs/{variant}/deep/fanout/sonnet-5-5/{seed}"
        shutil.copytree(CEVAL / src, root / rel)
        meta = json.loads((root / rel / "run.json").read_text())
        meta.update(seed=seed, model="claude-sonnet-5-5")
        write_json(root / rel / "run.json", meta)
        added.append(rel)
    return added


def cli():
    """scripts/heldout.py as a module, so tests call main(argv) and read its exit code."""
    spec = importlib.util.spec_from_file_location("_heldout_cli", CEVAL / "scripts" / "heldout.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
