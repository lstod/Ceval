"""A rebuild of the injected defects reproduces the stored copies, and never overwrites one."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from eval import config
from rubric.validation import mutations

SOURCE = config.RUNS_DIR / "baseline" / "deep" / "fanout" / "sonnet-4-5" / "9001"


def _files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _hashes(root: Path) -> dict[str, str]:
    return {name: hashlib.sha256(data).hexdigest() for name, data in _files(root).items()}


def test_rebuild_matches_stored(tmp_path):
    built = mutations.build(SOURCE, tmp_path)

    assert [m.name for m, _ in built] == [m.name for m in mutations.MUTATIONS]
    for mutation, target in built:
        assert target == tmp_path / mutation.name / "deep" / "mutated" / "9001"
        stored = mutations.VALIDATION_DIR / mutation.name / "deep" / "mutated" / "9001"
        rebuilt, original = _files(target), _files(stored)
        assert sorted(rebuilt) == sorted(original), mutation.name
        assert len(original) == 9
        for name in original:
            assert rebuilt[name] == original[name], f"{mutation.name}/{name}"


def test_build_refuses_existing(tmp_path):
    mutations.build(SOURCE, tmp_path)
    before = _hashes(tmp_path)

    with pytest.raises(FileExistsError):
        mutations.build(SOURCE, tmp_path)
    with pytest.raises(FileExistsError):
        mutations.build(SOURCE, tmp_path, only=["cause_story"])

    assert _hashes(tmp_path) == before


def test_target_dir_is_required():
    with pytest.raises(TypeError):
        mutations.build(SOURCE)  # type: ignore[call-arg]
