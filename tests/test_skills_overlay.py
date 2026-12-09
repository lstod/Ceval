"""Overlays reach the self-check as well as the three SKILL.md files (AC-7)."""

from __future__ import annotations

from pathlib import Path

from eval import config, skills
from eval.bizdata import self_check_text, skill_text

ROOT = Path(__file__).resolve().parents[1]
STORED = ROOT / "runs" / "baseline" / "triage" / "fanout" / "sonnet-4-5" / "9001" / "system-prompt.md"


def test_self_check_overlay_is_used_and_reported(monkeypatch, tmp_path):
    """AC-7: variants/<v>/house-format/assets/self-check.md replaces BizData's and is listed."""
    monkeypatch.setattr(config, "VARIANTS_DIR", tmp_path)
    overlay = tmp_path / "pr-head" / "house-format" / "assets" / "self-check.md"
    overlay.parent.mkdir(parents=True)
    overlay.write_text("# a different checklist\n")

    prompt = skills.system_prompt("pr-head")
    assert prompt.endswith("# Skill asset: house-format/assets/self-check.md\n\n# a different checklist\n")
    assert self_check_text() not in prompt
    assert skills.overridden("pr-head") == ["house-format/assets/self-check.md"]


def test_self_check_listed_after_the_skills(monkeypatch, tmp_path):
    """AC-7: overridden() names the Skills first, then the self-check."""
    monkeypatch.setattr(config, "VARIANTS_DIR", tmp_path)
    for name in ("scope-escalation", "assemble-delivery-pack"):
        path = tmp_path / "v" / name / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text(skill_text(name))
    check = tmp_path / "v" / "house-format" / "assets" / "self-check.md"
    check.parent.mkdir(parents=True)
    check.write_text(self_check_text())

    assert skills.overridden("v") == [
        "assemble-delivery-pack",
        "scope-escalation",
        "house-format/assets/self-check.md",
    ]


def test_no_overlay_reads_bizdata(monkeypatch, tmp_path):
    """AC-7: a variant with no self-check overlay still reads BizData's."""
    monkeypatch.setattr(config, "VARIANTS_DIR", tmp_path)
    assert skills.overridden("baseline") == []
    assert skills.variant_self_check_text("baseline") == self_check_text()


def test_baseline_prompt_unchanged():
    """AC-7: with no overlay, system_prompt("baseline") is byte-identical to a stored run's."""
    assert skills.system_prompt("baseline").encode("utf-8") == STORED.read_bytes()


def test_regression_overlay_unchanged():
    """AC-7: the stored regression variant still overlays only its one SKILL.md."""
    assert skills.overridden("regression") == ["assemble-delivery-pack"]
