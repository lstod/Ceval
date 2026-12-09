"""Every held-out mutation reaches the judge's evidence without naming itself, and none repeats a tuning edit."""

from __future__ import annotations

import hashlib
import json

import pytest

from eval import config
from rubric.deterministic import Run
from rubric.judge import evidence_for
from rubric.validation import heldout_mutations as hm

SOURCE = config.RUNS_DIR / "baseline" / "deep" / "fanout" / "sonnet-4-5" / "9002"


def _digest(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture(scope="module")
def source_evidence():
    run = Run(SOURCE)
    return {batch: evidence_for(run, batch) for batch in ("triage", "exceptions", "narrative")}


@pytest.mark.parametrize("mutation", hm.HELDOUT_MUTATIONS, ids=lambda m: m.name)
def test_visibility(mutation, tmp_path, source_evidence):
    before = _digest(SOURCE)
    assert mutation.applicable(hm.load(SOURCE)) is None

    target = tmp_path / "copy"
    hm.write_copy(mutation, SOURCE, target)
    mutated = evidence_for(Run(target), mutation.batch)
    source = source_evidence[mutation.batch]

    assert mutated != source
    assert mutation.marker(source, mutated) is None
    assert json.loads((target / "run.json").read_text())["variant"] == "baseline"
    assert mutation.name not in mutated
    assert "mutat" not in mutated.lower()
    assert _digest(SOURCE) == before


@pytest.mark.parametrize("mutation", hm.HELDOUT_MUTATIONS, ids=lambda m: m.name)
def test_marker_rejects_an_unchanged_copy(mutation, source_evidence):
    source = source_evidence[mutation.batch]
    assert mutation.marker(source, source) is not None


def test_write_copy_refuses_an_existing_target(tmp_path):
    target = tmp_path / "copy"
    target.mkdir()
    (target / "keep").write_text("x")
    with pytest.raises(FileExistsError):
        hm.write_copy(hm.HELDOUT_MUTATIONS[0], SOURCE, target)
    assert [p.name for p in target.iterdir()] == ["keep"]


def test_trigger_list_dropped_is_baseline_only():
    files = hm.load(config.RUNS_DIR / "regression" / "deep" / "fanout" / "sonnet-4-5" / "9002")
    assert "baseline" in hm.BY_NAME["trigger_list_dropped"].applicable(files)


def test_trigger_blocks_reads_tables_and_labelled_lists():
    text = "\n".join(
        [
            "| A | burn_pct > 70 | 16, 22 |",
            "**B. health_band is not green:**",
            "- 7",
            "",
            "**C) person_concentration_pct > 70:** none",
            "A. sentence that names no field",
        ]
    )
    assert [(k, s, e) for k, s, e in hm.trigger_blocks(text)] == [
        ("burn", 0, 1), ("health", 1, 3), ("concentration", 4, 5),
    ]


def test_union_spans_need_most_of_the_union():
    union = {4, 6, 7, 12, 16}
    text = "Union of A-F:\n4, 6, 7, 12\n\nEngagement 16 burn is 139.9%.\nOnly 4 and 6 here."
    assert hm.union_spans(text, union) == [(0, 2)]
    assert hm.union_spans("4, 6 and 7.", union) == []
