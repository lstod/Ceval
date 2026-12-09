"""`kit --chunk N --dest DIR`: exactly one chunk's files, byte for byte, and nowhere a labeller shouldn't be (AC-15, AC-16)."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from rubric.validation import heldout

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures" / "heldout"))
import helpers  # noqa: E402


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    root = tmp_path_factory.mktemp("kit") / "repo"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(heldout, "ROOT", root)
        return helpers.stage(root, build=True)


@pytest.fixture
def repo(template, tmp_path, monkeypatch):
    root = tmp_path / "repo"
    shutil.copytree(template, root)
    monkeypatch.setattr(heldout, "ROOT", root)
    return root


def _files(d: Path) -> set[str]:
    return {p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file()}


def test_kit_creates_exactly_the_chunks_files_as_byte_copies(repo, tmp_path):
    chunks = heldout.read_chunks()
    blind = repo / heldout.BLIND
    for n, ids in chunks.items():
        dest = tmp_path / f"kit{n}"
        dest.mkdir()
        assert helpers.cli().main(["kit", "--chunk", n, "--dest", str(dest)]) == 0
        assert _files(dest) == {"labelling_guide.md", "labeller_prompt.md", "INDEX.md"} | {f"cases/{i}.md" for i in ids}
        for name in ("labelling_guide.md", "labeller_prompt.md"):
            assert (dest / name).read_bytes() == (blind / name).read_bytes()
        for i in ids:
            assert (dest / "cases" / f"{i}.md").read_bytes() == (blind / "cases" / f"{i}.md").read_bytes()


def test_kit_index_lists_the_chunk_in_order_and_nothing_else(repo, tmp_path):
    chunks = heldout.read_chunks()
    dest = tmp_path / "kit"
    assert helpers.cli().main(["kit", "--chunk", "2", "--dest", str(dest)]) == 0
    index = (dest / "INDEX.md").read_text()
    assert index.endswith("\n")
    assert index.splitlines() == chunks["2"]
    assert index == "".join(f"{i}\n" for i in chunks["2"])
    assert heldout.first_tell(index, heldout.read_set()) is None


def test_kit_prints_json(repo, tmp_path, capsys):
    dest = tmp_path / "kit"
    assert helpers.cli().main(["kit", "--chunk", "1", "--dest", str(dest)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["chunk"] == 1 and out["cases"] == len(heldout.read_chunks()["1"])


def test_kit_refuses_a_non_empty_dest(repo, tmp_path, capsys):
    dest = tmp_path / "kit"
    dest.mkdir()
    (dest / "notes.txt").write_text("mine\n")
    assert helpers.cli().main(["kit", "--chunk", "1", "--dest", str(dest)]) == 2
    assert _files(dest) == {"notes.txt"}
    assert "is not an empty directory" in capsys.readouterr().err


def test_kit_refuses_a_dest_inside_the_repo(repo, capsys):
    dest = repo / "scratch" / "kit"
    assert helpers.cli().main(["kit", "--chunk", "1", "--dest", str(dest)]) == 2
    assert not (repo / "scratch").exists()
    assert "inside the repository" in capsys.readouterr().err


def test_kit_refuses_an_unknown_chunk(repo, tmp_path, capsys):
    dest = tmp_path / "kit"
    assert helpers.cli().main(["kit", "--chunk", "99", "--dest", str(dest)]) == 2
    assert not dest.exists()
    assert "chunk 99 is not in" in capsys.readouterr().err


def test_kit_refuses_a_kit_changed_since_the_build(repo, tmp_path, capsys):
    guide = repo / heldout.BLIND / heldout.GUIDE
    guide.write_text(guide.read_text() + "- One more rule.\n")
    dest = tmp_path / "kit"
    assert helpers.cli().main(["kit", "--chunk", "1", "--dest", str(dest)]) == 2
    assert not dest.exists()
    assert "kit sha: labelling_guide.md differs" in capsys.readouterr().err
