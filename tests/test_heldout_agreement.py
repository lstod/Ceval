"""`agree` (AC-4, AC-22, AC-23): every figure against hand-computed values, the costs, the caveats,
and the refusals."""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

import pytest

from eval import provider
from rubric.validation import heldout

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures" / "heldout"))
import helpers  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "heldout" / "agreement" / "pairs.json"


def _m(k, n, rate, lo, hi):
    return {"k": k, "n": n, "rate": rate, "wilson95": [lo, hi]}


NONE_M = {"k": 0, "n": 0, "rate": None, "wilson95": None}


def _load():
    data = json.loads(FIXTURE.read_text())
    judged = {k: (v[0], v[1]) for k, v in data["judge"].items()}
    return data["rows"], data["labeller_a"], data["labeller_b"], judged


@pytest.fixture(scope="module")
def figures():
    return heldout.agreement_figures(*_load())


# --- the fixture, by hand ------------------------------------------------------------------------
# Consensus: h-001 T, h-002 tie, h-003 T, h-004 F, h-005 T, h-006 F, h-007 F, h-008 T, h-009 T, h-010 tie.
# Judge: h-001 T, h-002 F, h-003 F, h-004 F, h-005 T, h-006 F, h-007 error, h-008 F, h-009 T, h-010 T.
# For kappa a judge error is read as the opposite of the reference.


def test_labeller_a_vs_b(figures):
    # 8 of 10 agree; a passes 7, b passes 5: pe = .7*.5 + .3*.5 = .5, kappa = (.8 - .5)/.5 = .6.
    assert figures["a_vs_b"] == {"n": 10, "agree": 8, "rate": 0.8, "wilson95": [0.4902, 0.9433], "kappa": 0.6}
    assert figures["tie_share"] == 0.2


def test_agreement_low_from_ties_alone(figures):
    # kappa 0.6 is not below 0.6, but ties are 20% of pairs, over 10%.
    assert figures["agreement_low"] is True


def test_consensus_counts_and_realised_floor_failure(figures):
    assert figures["consensus"] == {
        "pairs": 8, "pass": 5, "fail": 3, "ties": 2,
        "realised_vs_construct": {"presumed_pass->fail": 1, "fail->pass": 1},
        "class_floor_met": {"pass": False, "fail": False},
    }


def test_invalid_control(figures):
    assert figures["controls"] == {
        "valid": 1,
        "invalid": [{"pair_id": "h-010", "source_pair": "h-004", "source_consensus": False}],
    }


def test_judge_vs_consensus(figures):
    # n 8; agrees on h-001, h-004, h-005, h-006, h-009. Fails h-004, h-006, h-007: judge fails 2.
    # Passes h-001, h-003, h-005, h-008, h-009: judge passes 3. Kappa: judge .5 pass, reference
    # .625: pe = .5, po = .625, kappa .25.
    assert figures["judge_vs"]["consensus"] == {
        "n": 8,
        "agreement": _m(5, 8, 0.625, 0.3057, 0.8632),
        "sensitivity": _m(2, 3, 0.6667, 0.2077, 0.9385),
        "specificity": _m(3, 5, 0.6, 0.2307, 0.8824),
        "kappa": 0.25,
    }


def test_judge_vs_each_labeller(figures):
    # a: 6 of 10; fails h-004, h-006, h-007 (2 caught); passes 7 (4 kept); kappa (.6-.5)/.5 = .2.
    assert figures["judge_vs"]["labeller_a"] == {
        "n": 10,
        "agreement": _m(6, 10, 0.6, 0.3127, 0.8318),
        "sensitivity": _m(2, 3, 0.6667, 0.2077, 0.9385),
        "specificity": _m(4, 7, 0.5714, 0.2505, 0.8418),
        "kappa": 0.2,
    }
    # b: 6 of 10; fails h-002, h-004, h-006, h-007, h-010 (3 caught); passes 5 (3 kept); kappa .2.
    assert figures["judge_vs"]["labeller_b"] == {
        "n": 10,
        "agreement": _m(6, 10, 0.6, 0.3127, 0.8318),
        "sensitivity": _m(3, 5, 0.6, 0.2307, 0.8824),
        "specificity": _m(3, 5, 0.6, 0.2307, 0.8824),
        "kappa": 0.2,
    }


def test_judge_vs_injected_drops_the_invalid_control(figures):
    # Defects h-006, h-007, h-008 and the valid control h-009; h-010 is left out.
    # Judge F, error, F, T against F, F, F, T: 3 of 4; kappa (.75 - .5)/.5 = .5.
    assert figures["judge_vs"]["injected"] == {
        "n": 4,
        "agreement": _m(3, 4, 0.75, 0.3006, 0.9544),
        "sensitivity": _m(2, 3, 0.6667, 0.2077, 0.9385),
        "specificity": _m(1, 1, 1.0, 0.2065, 1.0),
        "kappa": 0.5,
    }
    # a says F, F, T, T and b the same, against F, F, F, T.
    assert figures["labellers_vs_injected"] == {
        "labeller_a": {"n": 4, "agreement": _m(3, 4, 0.75, 0.3006, 0.9544)},
        "labeller_b": {"n": 4, "agreement": _m(3, 4, 0.75, 0.3006, 0.9544)},
    }


def test_splits(figures):
    s = figures["splits"]
    # natural, ties out: h-001, h-003, h-004, h-005.
    assert s["natural"] == {
        "n": 4,
        "agreement": _m(3, 4, 0.75, 0.3006, 0.9544),
        "sensitivity": _m(1, 1, 1.0, 0.2065, 1.0),
        "specificity": _m(2, 3, 0.6667, 0.2077, 0.9385),
        "kappa": 0.5,
    }
    # defects h-006, h-007, h-008 against consensus F, F, T: kappa (1/3 - 5/9)/(4/9) = -.5.
    assert s["injected_defect"] == {
        "n": 3,
        "agreement": _m(1, 3, 0.3333, 0.0615, 0.7923),
        "sensitivity": _m(1, 2, 0.5, 0.0945, 0.9055),
        "specificity": _m(0, 1, 0.0, 0.0, 0.7935),
        "kappa": -0.5,
    }
    # controls, ties out: h-009 alone.
    assert s["injected_control"] == {
        "n": 1,
        "agreement": _m(1, 1, 1.0, 0.2065, 1.0),
        "sensitivity": NONE_M,
        "specificity": _m(1, 1, 1.0, 0.2065, 1.0),
        "kappa": 1.0,
    }
    # without h-003: h-001, h-004..h-009. Kappa: both .5714 pass, po 5/7, pe 25/49: 10/24.
    assert s["excluding_condition_absent"] == {
        "n": 7,
        "agreement": _m(5, 7, 0.7143, 0.3589, 0.9178),
        "sensitivity": _m(2, 3, 0.6667, 0.2077, 0.9385),
        "specificity": _m(3, 4, 0.75, 0.3006, 0.9544),
        "kappa": 0.4167,
    }


def test_disagreement_pairs_list_every_tie_and_error(figures):
    d = {x["pair_id"]: x for x in figures["disagreement_pairs"]}
    assert list(d) == ["h-002", "h-003", "h-007", "h-008", "h-010"]
    assert d["h-002"] == {"pair_id": "h-002", "criterion": "judge.x", "origin": "natural", "kind": ["labellers_tie"],
                          "labeller_a": True, "labeller_b": False, "judge": False, "judge_error": False,
                          "injected_label": None}
    assert d["h-007"]["kind"] == ["judge_error"] and d["h-007"]["injected_label"] is False
    assert d["h-003"]["kind"] == d["h-008"]["kind"] == ["judge_vs_consensus"]
    assert d["h-010"]["kind"] == ["labellers_tie"] and d["h-010"]["judge"] is True
    assert figures["judge_errors"] == 1


def test_agreement_low_at_kappa_half():
    # a T, T, F, F and b T, T, T, F: po .75, a .5 and b .75 pass, pe .5, kappa .5.
    rows = [{"pair_id": f"h-{i}", "criterion": "judge.x", "origin": "natural", "injected_label": None,
             "control_source_pair": None, "condition_absent": False} for i in range(4)]
    a = dict(zip([r["pair_id"] for r in rows], [True, True, False, False]))
    b = dict(zip([r["pair_id"] for r in rows], [True, True, True, False]))
    f = heldout.agreement_figures(rows, a, b, {i: (True, False) for i in a})
    assert f["a_vs_b"]["kappa"] == 0.5 and f["agreement_low"] is True


def _natural(n):
    return [{"pair_id": f"h-{i:03d}", "criterion": "judge.x", "origin": "natural", "injected_label": None,
             "control_source_pair": None, "condition_absent": False} for i in range(n)]


def test_agreement_low_from_kappa_alone():
    # One tie in ten is not over 10%, but a passes all and b nine: pe .9, kappa 0.
    rows = _natural(10)
    a = {r["pair_id"]: True for r in rows}
    b = {**a, "h-009": False}
    f = heldout.agreement_figures(rows, a, b, {i: (True, False) for i in a})
    assert f["tie_share"] == 0.1 and f["a_vs_b"]["kappa"] == 0.0 and f["agreement_low"] is True


def test_agreement_not_low_and_class_floor_met():
    rows = _natural(24)
    a = {r["pair_id"]: i < 12 for i, r in enumerate(rows)}
    f = heldout.agreement_figures(rows, a, dict(a), {i: (v, False) for i, v in a.items()})
    assert f["a_vs_b"]["kappa"] == 1.0 and f["tie_share"] == 0.0 and f["agreement_low"] is False
    assert f["consensus"]["class_floor_met"] == {"pass": True, "fail": True}
    assert f["consensus"]["realised_vs_construct"]["presumed_pass->fail"] == 12


def test_labeller_cost_formula():
    # Sonnet 5.5 at $2 in and $10 out per million: ceil(2600000/4) = 650000 tokens in, 200*72 =
    # 14400 out: (650000*2 + 14400*10)/1e6 = 1.444. ceil rounds 2600001 chars up to 650001 tokens.
    assert heldout.labeller_cost(2_600_000, 72) == 1.444
    assert heldout.labeller_cost(2_600_001, 72) == round((650_001 * 2 + 14_400 * 10) / 1e6, 4)
    assert heldout.labeller_cost(0, 0) == 0.0


def test_caveats_follow_the_figures(figures):
    out = heldout.caveats(figures, "ab" * 32, "test-model")
    text = "\n".join(out)
    for phrase in ("same model family", "judge sha abababababab", "Wilson",
                   "class floor not met after consensus", "labeller agreement low",
                   "labeller model was declared by the orchestrator, not read from transcripts"):
        assert phrase in text
    met = heldout.agreement_figures(_natural(24), *([{f"h-{i:03d}": i < 12 for i in range(24)}] * 2),
                                    {f"h-{i:03d}": (i < 12, False) for i in range(24)})
    text = "\n".join(heldout.caveats(met, "ab" * 32, "test-model"))
    assert "class floor met after consensus" in text
    assert "class floor not met" not in text and "labeller agreement low" not in text
    assert not any(c.startswith("judge crashed on") for c in heldout.caveats(met, "ab" * 32, "test-model"))


# --- a crashed call, by hand -------------------------------------------------------------------
# The call judging h-001 and h-002 crashed once and was re-sampled (its verdicts stand above); a
# backfilled crash hit the call judging h-005, also re-sampled. Read as judge errors, h-001 and h-005
# (consensus pass) become disagreements; h-002 is a tie and stays out of the headline.

CRASHES = [
    {"run": "r1", "batch": "triage", "pair_ids": ["h-001", "h-002"], "cost_usd": 0.0123},
    {"run": "r2", "batch": "triage", "pair_ids": ["h-005"], "cost_usd": None},
]
LOG = [{} for _ in range(6)]


def test_crash_bound_differs_from_the_headline(figures):
    jc = heldout.crash_figures(*_load(), LOG, CRASHES)
    # Calls: 6 rows plus 2 crash records. Bound n 8; agrees on h-004, h-006, h-009 only. Fails
    # h-004, h-006, h-007: 2 caught, as before. Passes h-001, h-003, h-005, h-008, h-009: the judge
    # passes h-009 only. Kappa: judge .25 pass, reference .625: pe = .25*.625 + .75*.375 = .4375,
    # po = .375, kappa = (.375 - .4375)/.5625 = -.1111.
    assert jc == {
        "calls": 8, "crashed": 2, "affected_pairs": ["h-001", "h-002", "h-005"], "crashed_twice": [],
        "unmeasured": 1,
        "bound_consensus": {
            "n": 8,
            "agreement": _m(3, 8, 0.375, 0.1368, 0.6943),
            "sensitivity": _m(2, 3, 0.6667, 0.2077, 0.9385),
            "specificity": _m(1, 5, 0.2, 0.0362, 0.6245),
            "kappa": -0.1111,
        },
    }
    assert jc["bound_consensus"] != figures["judge_vs"]["consensus"]
    assert jc["bound_consensus"]["agreement"]["k"] < figures["judge_vs"]["consensus"]["agreement"]["k"]


def test_crash_figures_count_calls_and_twice_crashed_pairs():
    rows, a, b, judged = _load()
    twice = [{"run": "r1", "batch": "triage", "pair_ids": ["h-001", "h-002"], "cost_usd": 0.01}] * 2
    log = [{} for _ in range(5)] + [{"crashed": True}]
    jc = heldout.crash_figures(rows, a, b, judged, log, twice)
    assert jc["calls"] == 7 and jc["crashed"] == 2 and jc["unmeasured"] == 0
    assert jc["affected_pairs"] == jc["crashed_twice"] == ["h-001", "h-002"]
    none = heldout.crash_figures(rows, a, b, judged, log[:5], [])
    assert none["calls"] == 5 and none["crashed"] == 0 and none["affected_pairs"] == []
    assert none["bound_consensus"] == heldout.agreement_figures(rows, a, b, judged)["judge_vs"]["consensus"]


def test_crash_caveat_gives_the_bound(figures):
    jc = heldout.crash_figures(*_load(), LOG, CRASHES)
    with_crash = {**figures, "judge_crashes": jc}
    found = [c for c in heldout.caveats(with_crash, "ab" * 32, "test-model") if c.startswith("judge crashed on")]
    assert found == [heldout.crash_caveat(jc)]
    caveat = found[0]
    assert caveat.startswith("judge crashed on 2 of 8 calls (pairs h-001, h-002, h-005)")
    assert "re-sampled once" in caveat and "1 crash record(s) have no measured cost" in caveat
    assert "agreement 3/8, sensitivity 2/3 and specificity 1/5" in caveat


# --- agree on a staged repository --------------------------------------------------------------


class FakeProvider:
    name = "fake"

    def converse(self, *, model, system, messages, tools=None, max_tokens=4096, temperature=0.0, force_tool=None):
        prompt = messages[0]["content"][0]["text"]
        criteria = re.findall(r"^## (judge\.\S+)$", prompt, re.M)
        verdicts = [{"criterion": c, "passed": True, "reason": "met", "quotation": "a span"} for c in criteria]
        return provider.Reply(
            text="", tool_uses=[provider.ToolUse(id="t", name="score", input={"verdicts": verdicts})],
            usage=provider.Usage(input_tokens=1000, output_tokens=100),
        )


@pytest.fixture(scope="module")
def scored(tmp_path_factory):
    root = tmp_path_factory.mktemp("agree") / "repo"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(heldout, "ROOT", root)
        mp.setattr(provider, "get", lambda name=None: FakeProvider())
        helpers.stage(root, labelled=True)
        heldout.score()
    return root


@pytest.fixture
def repo(scored, tmp_path, monkeypatch):
    root = tmp_path / "repo"
    shutil.copytree(scored, root)
    shutil.copytree(scored.parent / "sessions", tmp_path / "sessions")
    monkeypatch.setattr(heldout, "ROOT", root)
    return root


FORMAT_KEYS = {
    "schema", "computed_at", "judge", "set", "labellers", "consensus", "controls", "judge_vs",
    "labellers_vs_injected", "splits", "disagreement_pairs", "judge_errors", "judge_crashes", "cost", "caveats",
}


def test_agree_writes_every_format_key(repo):
    assert helpers.cli().main(["agree"]) == 0
    out = json.loads((repo / heldout.AGREEMENT).read_text())
    assert set(out) == FORMAT_KEYS
    assert set(out["judge"]) == {"sha", "model", "frozen_at", "current_sha_matches"}
    assert set(out["set"]) == {"path", "sha256", "pairs", "freeze_commit", "build_commit", "by_origin",
                               "by_construct_class", "by_criterion", "condition_absent"}
    assert set(out["labellers"]) == {"family", "same_family_as_judge", "subagent_models", "subagent_model_source",
                                     "audits_ok", "attempts", "subagent_ids", "a_vs_b", "tie_share", "agreement_low"}
    assert set(out["judge_vs"]) == {"consensus", "labeller_a", "labeller_b", "injected"}
    assert set(out["splits"]) == {"natural", "injected_defect", "injected_control", "excluding_condition_absent"}
    assert set(out["cost"]["labellers"]) == {"api_usd", "chars_read", "cases_labelled", "rates",
                                             "estimated_usd_lower_bound", "formula"}

    frozen = json.loads((repo / heldout.FREEZE).read_text())
    assert out["judge"]["sha"] == frozen["judge_sha"] and out["judge"]["current_sha_matches"] is True
    assert out["set"]["build_commit"] == helpers.git(repo, "log", "-1", "--format=%H", "--grep=^build$").strip()
    assert out["set"]["freeze_commit"] == helpers.git(repo, "log", "-1", "--format=%H", "--grep=^freeze$").strip()
    assert out["set"]["pairs"] == len(heldout.read_set())
    assert out["labellers"]["subagent_model_source"] == "declared by orchestrator"
    assert out["labellers"]["subagent_models"] == {"a": "test-model", "b": "test-model"}
    assert out["labellers"]["audits_ok"] is True
    n_chunks = len(heldout.read_chunks())
    assert out["labellers"]["attempts"] == {x: {str(n): 1 for n in range(1, n_chunks + 1)} for x in "ab"}


def test_agree_records_the_three_costs(repo, tmp_path):
    heldout.agree()
    out = json.loads((repo / heldout.AGREEMENT).read_text())
    cost = out["cost"]
    log = heldout.read_judge_log()
    assert cost["judge_usd"] == round(sum(r["cost_usd"] for r in log), 6) > 0
    assert cost["deep_runs_usd"] == json.loads((repo / heldout.BUILD).read_text())["deep_runs_cost_usd"]

    kits = sorted((tmp_path / "sessions").glob("kit-*"))
    assert len(kits) == 2 * len(heldout.read_chunks())
    chars = sum(len((k / name).read_text()) for k in kits for name in (heldout.GUIDE, heldout.PROMPT))
    chars += sum(len(p.read_text()) for k in kits for p in (k / "cases").glob("*.md"))
    labelled = 2 * len(heldout.read_set())
    lab = cost["labellers"]
    assert lab["api_usd"] == 0.0
    assert lab["chars_read"] == chars and lab["cases_labelled"] == labelled
    assert lab["rates"] == "claude-sonnet-5-5 PRICING (proxy)"
    assert lab["formula"] == "ceil(chars_read/4)*input + 200*cases_labelled*output, per 1e6"
    assert lab["estimated_usd_lower_bound"] == round((-(-chars // 4) * 2.0 + 200 * labelled * 10.0) / 1e6, 4) > 0


def test_caveat_declares_labeller_model(repo):
    heldout.agree()
    caveats = json.loads((repo / heldout.AGREEMENT).read_text())["caveats"]
    assert "labeller model was declared by the orchestrator, not read from transcripts" in caveats
    text = "\n".join(caveats)
    assert "same model family" in text and "judge sha" in text and "Wilson" in text
    assert "class floor" in text


def test_agree_writes_no_home_path(repo):
    heldout.agree()
    assert "/" + "Users/" not in (repo / heldout.AGREEMENT).read_text()


def test_agree_refuses_a_judge_log_row_by_another_sha(repo, capsys):
    log = repo / heldout.JUDGE_LOG
    rows = [json.loads(line) for line in log.read_text().splitlines()]
    rows[1]["judge_sha"] = "0" * 64
    log.write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert helpers.cli().main(["agree"]) == 2
    assert "not the frozen" in capsys.readouterr().err
    assert not (repo / heldout.AGREEMENT).exists()


def test_agree_refuses_labels_that_fail_check_labels(repo, capsys):
    (repo / heldout.labels_rel("a", 1, 1, audit=True)).unlink()
    assert helpers.cli().main(["agree"]) == 2
    assert "check_labels" in capsys.readouterr().err
    assert not (repo / heldout.AGREEMENT).exists()


def test_agree_refuses_a_missing_verdict(repo, capsys):
    log = repo / heldout.JUDGE_LOG
    log.write_text("".join(log.read_text().splitlines(keepends=True)[1:]))
    assert helpers.cli().main(["agree"]) == 2
    assert "no verdict for" in capsys.readouterr().err
    assert not (repo / heldout.AGREEMENT).exists()


def _add_crash(repo: Path, **changes) -> dict:
    row = heldout.read_judge_log()[0]
    record = {
        "run": row["run"], "batch": row["batch"],
        "pair_ids": sorted(v["pair_id"] for v in row["verdicts"]),
        "judge_sha": row["judge_sha"], "judge_model": row["judge_model"], "crashed_at": row["scored_at"],
        "error": "AttributeError: 'str' object has no attribute 'get'", "where": "rubric/judge.py:354",
        "usage": {"input_tokens": 1000, "output_tokens": 100, "cache_read_tokens": 0, "cache_write_tokens": 0},
        "cost_usd": 0.0045, "tool_input": [{"verdicts": "[]"}], "backfilled": False,
    }
    record.update(changes)
    with (repo / heldout.CRASHES).open("a") as f:
        f.write(json.dumps(record) + "\n")
    return record


def test_agree_records_no_crashes(repo):
    heldout.agree()
    out = json.loads((repo / heldout.AGREEMENT).read_text())
    jc = out["judge_crashes"]
    assert jc["calls"] == len(heldout.read_judge_log()) and jc["crashed"] == 0
    assert jc["affected_pairs"] == [] and jc["crashed_twice"] == [] and jc["unmeasured"] == 0
    assert jc["bound_consensus"] == out["judge_vs"]["consensus"]
    assert not any(c.startswith("judge crashed on") for c in out["caveats"])


def test_agree_adds_crash_costs_and_the_caveat(repo):
    measured = _add_crash(repo)
    _add_crash(repo, cost_usd=None, usage=None, tool_input=None, backfilled=True)
    heldout.agree()
    out = json.loads((repo / heldout.AGREEMENT).read_text())
    log = heldout.read_judge_log()
    assert out["cost"]["judge_usd"] == round(sum(r["cost_usd"] for r in log) + measured["cost_usd"], 6)
    jc = out["judge_crashes"]
    assert jc["calls"] == len(log) + 2 and jc["crashed"] == 2 and jc["unmeasured"] == 1
    assert jc["affected_pairs"] == jc["crashed_twice"] == measured["pair_ids"]
    assert [c for c in out["caveats"] if c.startswith("judge crashed on")] == [heldout.crash_caveat(jc)]


def test_agree_refuses_a_crash_record_by_another_sha(repo, capsys):
    _add_crash(repo, judge_sha="0" * 64)
    assert helpers.cli().main(["agree"]) == 2
    assert f"{heldout.CRASHES} has a call by judge sha" in capsys.readouterr().err
    assert not (repo / heldout.AGREEMENT).exists()


# --- agree --freeze 2: the re-score beside the first figure (AC-9, AC-10) -------------------------


@pytest.fixture(scope="module")
def first_finished(tmp_path_factory):
    root = tmp_path_factory.mktemp("agree-second") / "repo"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(heldout, "ROOT", root)
        mp.setattr(heldout, "JUDGE_ROOT", root)
        helpers.stage(root, labelled=True)
        helpers.finish_first(root)
    return root


@pytest.fixture
def frozen2(first_finished, tmp_path, monkeypatch):
    root = tmp_path / "repo"
    shutil.copytree(first_finished, root)
    shutil.copytree(first_finished.parent / "sessions", tmp_path / "sessions")
    monkeypatch.setattr(heldout, "ROOT", root)
    monkeypatch.setattr(heldout, "JUDGE_ROOT", root)
    helpers.stage_second(root, monkeypatch)
    monkeypatch.setattr(heldout, "utc_now", lambda: helpers.SCORED_AT_2)
    return root


def _rescore(root: Path, monkeypatch, fake) -> dict:
    """Score the second freeze with `fake`, commit its logs, run `agree --freeze 2`; the file it wrote."""
    monkeypatch.setattr(provider, "get", lambda name=None: fake)
    while heldout.score(which=heldout.SECOND)["pending"]:
        pass
    helpers.commit(root, "second judge", heldout.JUDGE_LOG_2,
                   *([heldout.CRASHES_2] if (root / heldout.CRASHES_2).exists() else []))
    assert helpers.cli().main(["agree", "--freeze", "2"]) == 0
    return json.loads((root / heldout.AGREEMENT_2).read_text())


def _single_pair_call() -> tuple[int, str]:
    """The call number (from 1, in score's order) of the first call judging one pair, and that pair."""
    for n, (key, rows) in enumerate(sorted(heldout.needed_calls().items()), start=1):
        if len(rows) == 1:
            return n, rows[0]["pair_id"]
    raise AssertionError("no call judges exactly one pair")


def test_agree_second_writes_every_key_of_the_first(frozen2, monkeypatch):
    out = _rescore(frozen2, monkeypatch, helpers.Fake("list"))
    first = json.loads((frozen2 / heldout.AGREEMENT).read_text())
    assert set(out) == set(first) | {"rescore"}
    assert set(out["cost"]) == set(first["cost"]) | {"spent_by_this_scoring_usd"}
    second = heldout.frozen(heldout.SECOND)
    assert out["judge"]["sha"] == second["judge_sha"] != first["judge"]["sha"]
    assert out["judge"]["current_sha_matches"] is True
    assert out["set"]["freeze_commit"] == heldout.resolve(heldout.FREEZE_2)
    assert out["cost"]["spent_by_this_scoring_usd"] == out["cost"]["judge_usd"] == round(
        sum(r["cost_usd"] for r in heldout.read_judge_log(heldout.SECOND)), 6)
    assert out["cost"]["deep_runs_usd"] == first["cost"]["deep_runs_usd"]
    assert out["cost"]["labellers"] == first["cost"]["labellers"]
    assert f"one-off, tied to judge sha {second['judge_sha'][:12]}" in " ".join(out["caveats"])
    block = out["rescore"]
    assert set(block) == {"first", "same_set", "pairs_changed", "attributed", "read_via_parse_fix_pairs", "calls",
                          "decoded_string_calls", "decoded_string_pairs"}
    assert block["first"] == {"agreement": heldout.AGREEMENT, "judge_sha": first["judge"]["sha"],
                              "judge_vs_consensus": {k: first["judge_vs"]["consensus"][k]
                                                     for k in ("agreement", "sensitivity", "specificity")}}
    assert block["same_set"] == {"sha256": first["set"]["sha256"], "pairs": first["set"]["pairs"]}
    assert block["calls"] == len(heldout.needed_calls())
    assert heldout.check_figures_json(heldout.SECOND) is None
    assert heldout.check_judge_crashes_json(heldout.SECOND) is None


def _sentences(out: dict) -> list[str]:
    return out["caveats"][-3:]


def test_rescore_no_change_and_nothing_decoded(frozen2, monkeypatch):
    out = _rescore(frozen2, monkeypatch, helpers.Fake("list"))
    block, pairs = out["rescore"], out["set"]["pairs"]
    assert block["pairs_changed"] == [] and block["attributed"] == {"resampling": 0}
    assert block["read_via_parse_fix_pairs"] == [] and block["decoded_string_calls"] == 0
    assert block["decoded_string_pairs"] == []
    sha12 = out["judge"]["sha"][:12]
    assert _sentences(out) == [
        f"re-scored once on the same {pairs} held-out pairs after a parse fix, judge sha {sha12}: the set and its "
        f"labels were seen before this scoring, so this is the same set seen twice, weaker than a fresh set",
        "0 pairs differ from the first scoring",
        f"the parse fix decoded 0 of {block['calls']} calls, so it touched no verdict",
    ]


def test_rescore_a_changed_list_read_pair(frozen2, monkeypatch):
    n, pair = _single_pair_call()
    out = _rescore(frozen2, monkeypatch, helpers.Fake("list", fails={n}))
    block = out["rescore"]
    row = next(r for r in heldout.read_set() if r["pair_id"] == pair)
    assert block["pairs_changed"] == [{
        "pair_id": pair, "criterion": row["criterion"],
        "first": {"passed": True, "judge_error": False}, "second": {"passed": False, "judge_error": False},
        "consensus": True, "attribution": "resampling", "read_via_parse_fix": False}]
    assert block["attributed"] == {"resampling": 1} and block["read_via_parse_fix_pairs"] == []
    assert _sentences(out)[1] == (
        f"1 pair(s) differ from the first scoring ({pair}); every call in this scoring was a new sample, so each "
        f"difference is attributed to resampling; 0 of them (none) were read only because of the parse fix, "
        f"their new reply having sent verdicts as a string that decoded, which the judge before the fix would "
        f"have crashed on")


def test_rescore_a_changed_decoded_string_pair_and_an_unchanged_one(frozen2, monkeypatch):
    n, pair = _single_pair_call()
    other = n + 1
    other_pairs = sorted(r["pair_id"] for r in sorted(heldout.needed_calls().items())[other - 1][1])
    out = _rescore(frozen2, monkeypatch, helpers.Fake("list", sends={n: "string", other: "string"}, fails={n}))
    block = out["rescore"]
    assert [x["pair_id"] for x in block["pairs_changed"]] == [pair]
    assert block["pairs_changed"][0]["attribution"] == "resampling"
    assert block["pairs_changed"][0]["read_via_parse_fix"] is True
    assert block["read_via_parse_fix_pairs"] == [pair]
    assert not set(other_pairs) & {x["pair_id"] for x in block["pairs_changed"]}
    assert block["decoded_string_calls"] == 2
    assert block["decoded_string_pairs"] == sorted([pair, *other_pairs])
    assert _sentences(out)[1].endswith(
        f"1 of them ({pair}) were read only because of the parse fix, their new reply having sent verdicts as a "
        f"string that decoded, which the judge before the fix would have crashed on")
    assert _sentences(out)[2] == (f"the parse fix decoded 2 of {block['calls']} calls "
                                  f"(pairs {', '.join(block['decoded_string_pairs'])})")
    assert not any("not the parse fix" in c or "not to the parse fix" in c for c in out["caveats"])


@pytest.mark.parametrize("argv", [["agree"], ["agree", "--freeze", "1"]])
def test_agree_first_freeze_closed(frozen2, capsys, argv):
    before = (frozen2 / heldout.AGREEMENT).read_bytes()
    assert helpers.cli().main(argv) == 2
    assert "is closed: heldout-freeze-2.json exists; agree with --freeze 2" in capsys.readouterr().err
    assert (frozen2 / heldout.AGREEMENT).read_bytes() == before


def test_report_prints_both_summaries_first_first(frozen2, monkeypatch, capsys):
    out = _rescore(frozen2, monkeypatch, helpers.Fake("list"))
    capsys.readouterr()
    assert helpers.cli().main(["report"]) == 0
    captured = capsys.readouterr()
    first12 = heldout.frozen()["judge_sha"][:12]
    second12 = out["judge"]["sha"][:12]
    assert captured.out.index(f"first freeze {first12} (as measured)") < captured.out.index(f"second freeze {second12}")
    assert captured.err == ""


def test_report_warns_against_the_latest_freeze(frozen2, monkeypatch, capsys):
    monkeypatch.setattr(heldout, "judge_sha", lambda: heldout.frozen()["judge_sha"])
    assert helpers.cli().main(["report"]) == 0
    err = capsys.readouterr().err
    assert f"differs from frozen {heldout.frozen(heldout.SECOND)['judge_sha']}" in err
