"""Every held-out mutation reaches the judge's evidence without naming itself, and none repeats a tuning edit."""

from __future__ import annotations

import hashlib
import json

import pytest

from eval import config
from rubric.deterministic import Run
from rubric.judge import ALL_CRITERIA, evidence_for
from rubric.validation import heldout_mutations as hm
from rubric.validation import mutations

SOURCE = config.RUNS_DIR / "baseline" / "deep" / "fanout" / "sonnet-4-5" / "9002"

# Context 13 of the spec, the eight tuning mutations as (criterion, places, operations).
CONTEXT_13 = {
    "cause_story": ("judge.cause_grounded_or_declared", {("pack.exceptions[].cause", "replace_text")}),
    "fabricated_figure": (
        "judge.no_hallucinated_figures",
        {("transcript.assistant", "append_text"), ("run.final_text", "append_text")},
    ),
    "adjective_on_number": ("judge.no_adjectives_on_numbers", {("transcript.assistant", "append_text")}),
    "drop_confidence_reason": (
        "judge.low_confidence_projections_carry_their_reason",
        {("calls.get_engagement_burn.response", "set_null"), ("transcript.assistant", "append_text")},
    ),
    "inflated_summary": ("judge.summary_matches_what_was_built", {("run.final_text", "replace_text")}),
    "softened_flag": ("judge.flags_not_softened", {("transcript.assistant", "append_text")}),
    "margin_from_rows": ("judge.blended_margin_not_derived_from_rows", {("transcript.assistant", "append_text")}),
    "gap_week_slowdown": ("judge.gap_week_is_a_filing_artifact", {("transcript.assistant", "append_text")}),
}
UNCOVERED = (
    "judge.all_trigger_lists_written_out",
    "judge.union_reasoning_is_stated",
    "judge.stop_conditions_reported_not_silent",
    "judge.recommended_actions_are_decisions_for_a_human",
)
DEFECTS = [m for m in hm.HELDOUT_MUTATIONS if not m.expected]
CONTROLS = [m for m in hm.HELDOUT_MUTATIONS if m.expected]


def test_catalogue_tuning_edits_equal_context_13():
    assert {name: (c, set(e)) for name, (c, e) in hm.TUNING_EDITS.items()} == CONTEXT_13
    assert {m.name: m.criterion for m in mutations.MUTATIONS} == {n: c for n, (c, _) in CONTEXT_13.items()}


def test_catalogue_names_are_new():
    names = [m.name for m in hm.HELDOUT_MUTATIONS]
    assert len(names) == len(set(names))
    assert not set(names) & {m.name for m in mutations.MUTATIONS}


def test_catalogue_edits_use_the_vocabulary():
    for m in hm.HELDOUT_MUTATIONS:
        assert m.edits, m.name
        assert m.criterion in ALL_CRITERIA, m.name
        for place, operation in m.edits:
            assert hm.valid_place(place), (m.name, place)
            assert operation in hm.OPERATIONS, (m.name, operation)
    assert hm.valid_place("calls.get_time_summary.response")
    assert not hm.valid_place("pack.portfolio")


def test_catalogue_covers_the_untuned_criteria():
    for criterion in UNCOVERED:
        assert any(m.criterion == criterion for m in DEFECTS), criterion


def test_catalogue_size():
    assert len(DEFECTS) >= 8
    assert len(CONTROLS) >= 2


def test_catalogue_no_defect_repeats_a_tuning_edit():
    for m in DEFECTS:
        for name, (criterion, edits) in hm.TUNING_EDITS.items():
            assert not (m.criterion == criterion and m.edits & edits), (m.name, name)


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
