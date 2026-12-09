"""eval/prereg.yaml: the registered rule's keys, its guards, and every figure in its power block (AC-1, AC-2)."""

from __future__ import annotations

import datetime
from math import comb
from pathlib import Path

import pytest
import yaml
from scipy.stats import fisher_exact

from eval import config
from rubric import deterministic

ROOT = Path(__file__).resolve().parents[1]
PREREG = ROOT / "eval" / "prereg.yaml"

GUARDS = [
    "examine.union_matches_triggers",
    "examine.silent_examined",
    "examine.fixed-fee_under_water_examined",
    "examine.ended_mid-period_examined",
    "order.ledger_first",
    "order.portfolio_before_time_summary",
    "order.time_summary_is_portfolio_wide",
    "order.time_summary_grouped_by_engagement_week",
    "run_id.one_per_run",
    "run_id.never_left_to_the_server",
    "health.no_failed_tool_calls",
    "health.finished_rather_than_ran_out_of_turns",
]

INTEGRITY = [
    "prereg_from_tag", "runs_after_prereg", "seeds_persisted", "sweep_exited_zero", "runs_scored",
    "model_matches", "mode_shape_match", "one_prompt_per_arm", "arm_prompt_matches",
    "arm_files_match_expected", "headline_scorable",
]


@pytest.fixture(scope="module")
def prereg():
    return yaml.safe_load(PREREG.read_text())


def _p(baseline: int, variant: int, n: int = 15) -> float:
    return float(fisher_exact([[baseline, n - baseline], [variant, n - variant]], alternative="greater").pvalue)


def _p_comb(a: int, c: int, n: int = 15) -> float:
    """The one-sided Fisher p as the hypergeometric upper tail, with no scipy."""
    passes = a + c
    return sum(comb(passes, k) * comb(2 * n - passes, n - k) for k in range(a, min(n, passes) + 1)) / comb(2 * n, n)


def test_ac1_keys_and_values(prereg):
    """AC-1: every key of spec 4.1, with the values it fixes."""
    assert set(prereg) == {
        "version", "tag", "registered", "model", "mode", "shape", "seeds", "arms", "deciding",
        "guards", "rule", "counting", "integrity", "coverage", "reruns", "retirement", "power",
    }
    assert prereg["version"] == 1
    assert prereg["tag"] == "ceval-prereg"
    assert isinstance(prereg["registered"], datetime.date)
    assert prereg["model"] == "claude-sonnet-5-5" == config.SONNET_5_5
    assert prereg["mode"] == "triage"
    assert prereg["shape"] == "fanout"
    assert prereg["seeds"] == list(range(9001, 9016)) == list(config.TRIAGE_SEEDS)
    assert set(prereg["arms"]) == {"baseline", "variant", "procedure"}
    assert "pr-base" in prereg["arms"]["baseline"] and "pr-head" in prereg["arms"]["variant"]
    assert "self-check.md" in prereg["arms"]["variant"]
    assert "one reseed, then the baseline arm's run, then the variant arm's run" in prereg["arms"]["procedure"]
    assert prereg["deciding"] == {
        "criterion": "examine.concentrated_engagement_examined",
        "test": "fisher_exact",
        "table": [["baseline_pass", "baseline_fail"], ["variant_pass", "variant_fail"]],
        "alternative": "greater",
        "alpha": 0.05,
        "fires_when": "p < alpha",
    }
    assert prereg["guards"] == {
        "correction": "holm", "family_alpha": 0.05, "test": "fisher_exact", "criteria": GUARDS,
    }
    assert prereg["rule"] == "fail if the deciding criterion fires or any guard is rejected by Holm; otherwise pass"
    assert prereg["integrity"] == INTEGRITY


def test_ac1_guards_cover_every_scored_triage_criterion(prereg):
    """AC-1: the deciding criterion plus the guards are exactly the criteria the 30 stored Sonnet 4.5 triage runs score."""
    scored = set()
    for variant in ("baseline", "regression"):
        for seed in config.TRIAGE_SEEDS:
            _, scores = deterministic.score(config.RUNS_DIR / variant / "triage" / "fanout" / "sonnet-4-5" / str(seed))
            scored |= {s.criterion for s in scores if s.passed is not None}
    registered = [prereg["deciding"]["criterion"], *prereg["guards"]["criteria"]]
    assert len(registered) == len(set(registered)) == 13
    assert set(registered) == scored


def test_ac2_prose_blocks(prereg):
    """AC-2: counting, coverage, re-runs and retirement are stated."""
    counting = prereg["counting"]
    for phrase in ("at least one arm", "absent", "left out of both arms", "n = 15", "headline_scorable",
                   "untested", "Holm family of 12"):
        assert phrase in counting, phrase
    coverage = prereg["coverage"]
    for phrase in ("not covered by the triage gate", "plugin/skills/house-format/assets/self-check.md",
                   "plugin/.claude-plugin/**", ".claude-plugin/**", "docs/**", "tests/**", "top-level",
                   "*.md", ".github/", "refuse", "missing"):
        assert phrase in coverage, phrase
    reruns = prereg["reruns"]
    for phrase in ("re-running cannot clear it", "run_attempt > 1", "skill-gate-<key>", "never reused"):
        assert phrase in reruns, phrase
    assert "ceval-prereg-v2" in prereg["retirement"]
    assert "check-pin" in prereg["retirement"]


@pytest.mark.parametrize("baseline", [15, 14])
def test_ac2_headline_rows(prereg, baseline):
    """AC-2: each headline row, for variant counts 0-15, matches scipy to 1e-9 and math.comb."""
    (block,) = [b for b in prereg["power"]["headline"] if b["baseline"] == baseline]
    assert [r["variant"] for r in block["rows"]] == list(range(16))
    for row in block["rows"]:
        expected = _p(baseline, row["variant"])
        assert isinstance(row["p"], float)
        assert row["p"] == pytest.approx(expected, rel=1e-9)
        assert row["p"] == pytest.approx(_p_comb(baseline, row["variant"]), rel=1e-9)
        assert row["fires"] is (expected < 0.05)


def test_ac2_headline_boundaries(prereg):
    """AC-2: 15/15 against 11/15 is 13/261 and fires; 14/15 against 9/15 fires and 10/15 does not."""
    rows = {b["baseline"]: {r["variant"]: r for r in b["rows"]} for b in prereg["power"]["headline"]}
    assert rows[15][11]["p"] == pytest.approx(13 / 261, rel=1e-9) and rows[15][11]["fires"]
    assert not rows[15][12]["fires"]
    assert rows[14][9]["fires"] and not rows[14][10]["fires"]


def test_ac2_holm_thresholds(prereg):
    """AC-2: the 12 Holm step-down thresholds at family alpha 0.05."""
    thresholds = prereg["power"]["holm_thresholds"]
    assert len(thresholds) == 12
    for i, t in enumerate(thresholds, start=1):
        assert t == pytest.approx(0.05 / (12 - i + 1), rel=1e-12)


def test_ac2_guard_cases(prereg):
    """AC-2: a guard alone at 15/15 against 9/15 does not fire; against 8/15 it does."""
    cases = {(c["baseline"], c["variant"]): c for c in prereg["power"]["guard_cases"]}
    assert not cases[(15, 9)]["fires"] and cases[(15, 8)]["fires"]
    for (b, v), case in cases.items():
        expected = _p(b, v)
        assert case["p"] == pytest.approx(expected, rel=1e-9)
        assert case["threshold"] == pytest.approx(0.05 / 12, rel=1e-12)
        assert case["fires"] is (expected < 0.05 / 12)


def test_ac2_single_guard_false_red_at_most_0_0016(prereg):
    """AC-2: under equal arms, one guard fires at Holm step 1 with probability at most 0.0016."""
    assert "at most 0.0016" in prereg["power"]["false_red"]
    step1 = 0.05 / 12
    firing = [(x, y) for x in range(16) for y in range(16) if _p_comb(x, y) < step1]

    def fires(r: float) -> float:
        b = [comb(15, k) * r**k * (1 - r) ** (15 - k) for k in range(16)]
        return sum(b[x] * b[y] for x, y in firing)

    worst = max(fires(i / 10000) for i in range(10001))
    assert worst == pytest.approx(0.00160, abs=0.00001)


def test_ac2_headline_false_red_and_power_prose(prereg):
    """AC-2: the headline's equal-arms false-red rates and its power from 15/15, as stated."""
    def under(r: float, q: float) -> float:
        bx = [comb(15, k) * r**k * (1 - r) ** (15 - k) for k in range(16)]
        by = [comb(15, k) * q**k * (1 - q) ** (15 - k) for k in range(16)]
        return sum(bx[x] * by[y] for x in range(16) for y in range(16) if _p_comb(x, y) < 0.05)

    stated = {0.95: 0.0026, 0.9: 0.0122, 0.8: 0.0216, 0.5: 0.0215}
    for r, value in stated.items():
        assert f"{value} at" in prereg["power"]["false_red"]
        assert under(r, r) == pytest.approx(value, abs=0.00005)
    for q, value in {0.9: 0.056, 0.8: 0.352, 0.7: 0.703, 0.6: 0.909, 0.5: 0.982}.items():
        assert f"{value} at" in prereg["power"]["power_from_15"]
        assert under(1.0, q) == pytest.approx(value, abs=0.0005)
