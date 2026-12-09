"""The candidate pool, the selection rules (AC-11), condition_absent and the dry run (AC-7, AC-9)."""

from __future__ import annotations

import json
import random
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from eval import config
from rubric.validation import heldout
from rubric.validation import heldout_mutations as hm

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures" / "heldout"))
import helpers  # noqa: E402

BATCH = heldout._batches()
SEEDS = (9016, 9017)


def _cand(origin, seed, variant, criterion, mutation=None, absent=False, chars=10_000):
    rel = heldout.source_rel(variant, seed)
    if origin == "natural":
        key, run, why = f"natural|{rel}|{criterion}", rel, "natural pair"
    else:
        key, run, why = f"{origin}|{mutation}|{rel}", heldout.copy_rel(mutation, variant, seed), hm.BY_NAME[mutation].why
    return {
        "key": key, "origin": origin, "run": run, "source_run": rel, "seed": seed, "variant": variant,
        "criterion": criterion, "batch": BATCH[criterion], "mutation": mutation,
        "condition_absent": absent, "why": why, "chars": chars,
    }


def synthetic_pool(seeds=SEEDS):
    """Every natural pair and every catalogue mutation on every source of `seeds`."""
    out = []
    for seed in seeds:
        for variant in config.VARIANTS:
            out += [_cand("natural", seed, variant, c) for c in BATCH]
            for m in hm.HELDOUT_MUTATIONS:
                if m.criterion == heldout.ALL_TRIGGERS and variant == "regression":
                    continue
                origin = "injected_control" if m.expected else "injected_defect"
                out.append(_cand(origin, seed, variant, m.criterion, m.name))
    return out


def _keys(items):
    return [c["key"] for c in items]


# --- selection ---------------------------------------------------------------------------------


def test_selection_meets_the_targets_on_a_rich_pool():
    selected, chunks = heldout.plan(synthetic_pool())
    counts = heldout._counts(selected, "origin")
    assert counts == {"injected_control": 4, "injected_defect": 16, "natural": 16}
    assert heldout.check_rules(selected, len(chunks)) is None


def test_selection_is_deterministic_in_any_input_order():
    pool = synthetic_pool()
    first = heldout.select(pool, 4)
    for n in range(5):
        shuffled = list(pool)
        random.Random(n).shuffle(shuffled)
        assert _keys(heldout.select(shuffled, 4)) == _keys(first)
    assert _keys(heldout.plan(pool)[0]) == _keys(heldout.plan(list(reversed(pool)))[0])


def test_selection_follows_the_salted_sha256_order():
    selected = heldout.select(synthetic_pool(), 4)
    assert _keys(selected) == sorted(_keys(selected), key=heldout._rank)


def test_selection_caps_each_criterion_at_four():
    pool = [_cand("natural", s, v, heldout.GAP) for s in heldout.HELDOUT_SEEDS for v in config.VARIANTS]
    assert len(pool) == 6
    assert len(heldout.select(pool, 8)) == heldout.PER_CRITERION_MAX


def test_selection_takes_one_condition_absent_pair_per_flagged_criterion():
    pool = [
        _cand("natural", s, v, c, absent=True)
        for s in SEEDS for v in config.VARIANTS
        for c in (heldout.STOP, heldout.GAP, heldout.LOW_CONFIDENCE, "judge.flags_not_softened")
    ]
    selected = heldout.select(pool, 8)
    assert sorted(c["criterion"] for c in selected) == sorted(heldout.FLAGGED)


def test_selection_drops_trigger_pairs_on_regression_sources():
    pool = [_cand("natural", s, "regression", heldout.ALL_TRIGGERS) for s in SEEDS]
    pool += [_cand("injected_defect", s, "regression", heldout.ALL_TRIGGERS, "trigger_list_dropped") for s in SEEDS]
    assert heldout.select(pool, 8) == []


def test_selection_never_holds_a_natural_and_a_defect_on_one_run_and_criterion():
    criterion = "judge.no_hallucinated_figures"
    pool = []
    for s in SEEDS:
        for v in config.VARIANTS:
            pool += [_cand("natural", s, v, criterion), _cand("injected_defect", s, v, criterion, "row_figure_altered")]
    selected = heldout.select(pool, 8)
    assert heldout._counts(selected, "origin") == {"injected_defect": 4}
    pairs = [(c["source_run"], c["criterion"]) for c in selected]
    assert len(pairs) == len(set(pairs))


def test_selection_ignores_seeds_outside_the_held_out_range():
    pool = [_cand("natural", 9002, v, c) for v in config.VARIANTS for c in BATCH]
    pool += [_cand("injected_defect", 9002, "baseline", "judge.flags_not_softened", "flag_downgraded_in_row")]
    assert heldout.select(pool, 8) == []


def test_selection_adds_each_control_with_its_natural_pair():
    selected = heldout.select(synthetic_pool(), 4)
    naturals = {(c["source_run"], c["criterion"]) for c in selected if c["origin"] == "natural"}
    controls = [c for c in selected if c["origin"] == "injected_control"]
    assert controls
    assert all((c["source_run"], c["criterion"]) in naturals for c in controls)


def test_selection_skips_a_control_whose_natural_pair_is_not_in_the_pool():
    pool = [_cand("injected_control", s, v, "judge.cause_grounded_or_declared", "cause_declared")
            for s in SEEDS for v in config.VARIANTS]
    assert heldout.select(pool, 8) == []


@pytest.mark.parametrize("n_chunks", [3, 4, 5])
def test_selection_keeps_each_group_within_the_chunk_count(n_chunks):
    selected = heldout.select(synthetic_pool(), n_chunks)
    groups = heldout._counts([{"g": f"{c['source_run']}|{c['batch']}"} for c in selected], "g")
    assert max(groups.values()) <= n_chunks


def test_chunks_hold_no_two_cases_of_one_group_and_respect_the_caps():
    selected, chunks = heldout.plan(synthetic_pool())
    assert sorted(_keys(c for ch in chunks for c in ch)) == sorted(_keys(selected))
    for ch in chunks:
        assert len(ch) <= heldout.CHUNK_MAX_CASES
        assert sum(c["chars"] for c in ch) <= heldout.CHUNK_MAX_CHARS
        groups = [(c["source_run"], c["batch"]) for c in ch]
        assert len(groups) == len(set(groups))


def test_chunk_says_why_a_case_does_not_fit():
    big = [_cand("natural", 9016, "baseline", c, chars=heldout.CHUNK_MAX_CHARS) for c in BATCH][:2]
    assert "fits no chunk of 1" in heldout.chunk(big, 1)


def test_selection_reads_no_score_judge_or_label_file(monkeypatch):
    """`select` and `plan` take candidates only: any file read during them is a failure."""
    def no_reads(*_args, **_kwargs):
        raise AssertionError("selection read a file")

    monkeypatch.setattr(Path, "read_text", no_reads)
    monkeypatch.setattr(Path, "read_bytes", no_reads)
    monkeypatch.setattr(Path, "open", no_reads)
    monkeypatch.setattr("builtins.open", no_reads)
    selected, chunks = heldout.plan(synthetic_pool())
    assert len(selected) == 36 and not isinstance(chunks, str)


# --- check_set ---------------------------------------------------------------------------------


def _blind(key: str) -> str:
    return "c-" + heldout.sha256_bytes(key.encode())[:8]


@pytest.fixture
def valid(tmp_path, monkeypatch):
    """A valid synthetic set under a temp ROOT, with a stub run.json behind every path it names."""
    monkeypatch.setattr(heldout, "ROOT", tmp_path)
    selected, chunks = heldout.plan(synthetic_pool())
    rows = heldout.to_rows(selected, chunks, _blind)
    for row in rows:
        _stub(tmp_path, row["run"])
        _stub(tmp_path, row["source_run"])
    return rows, len(chunks)


def _stub(root: Path, rel: str) -> None:
    helpers.write_json(root / rel / "run.json", {})


def _move(root: Path, row: dict, variant: str, seed: int) -> None:
    """Point a natural row at another source run, keeping the schema consistent."""
    row.update(variant=variant, seed=seed, source_run=heldout.source_rel(variant, seed))
    row["run"] = row["source_run"]
    _stub(root, row["run"])


def _free_naturals(rows):
    partners = {r["control_source_pair"] for r in rows if r["control_source_pair"]}
    return [r for r in rows if r["origin"] == "natural" and r["pair_id"] not in partners]


def _extra(rows, row):
    """A copy of `row` with fresh ids, appended so pair_ids stay in order."""
    n = len(rows) + 1
    return {**row, "pair_id": f"h-{n:03d}", "blind_id": _blind(f"extra{n}")}


def _broken(rows, n_chunks, match):
    with pytest.raises(heldout.CheckFailed, match=match):
        heldout.check_set(rows, n_chunks)


def test_check_set_returns_none_on_a_valid_set(valid):
    rows, n = valid
    assert len(rows) == 36
    assert [r["pair_id"] for r in rows] == [f"h-{i:03d}" for i in range(1, 37)]
    assert all(list(r) == list(heldout.FIELDS) for r in rows)
    assert heldout.check_set(rows, n) is None


def test_check_set_reads_the_committed_paths(valid, tmp_path):
    rows, n = valid
    (tmp_path / heldout.SET).write_text("".join(json.dumps(r) + "\n" for r in rows))
    chunks = {str(i): [r["blind_id"] for r in rows if r["chunk"] == i] for i in range(1, n + 1)}
    helpers.write_json(tmp_path / heldout.BLIND / "chunks.json", chunks)
    assert heldout.check_set() is None


def test_check_set_refuses_a_missing_set(tmp_path, monkeypatch):
    monkeypatch.setattr(heldout, "ROOT", tmp_path)
    with pytest.raises(heldout.CheckFailed, match="does not exist"):
        heldout.check_set()


def test_check_set_refuses_fewer_than_30_pairs(valid):
    rows, n = valid
    _broken(rows[:29], n, "rule pairs_min")


def test_check_set_refuses_fewer_than_12_defects(valid):
    rows, n = valid
    drop = {r["pair_id"] for r in rows if r["origin"] == "injected_defect"}
    drop = set(sorted(drop)[:5])
    _broken([r for r in rows if r["pair_id"] not in drop], n, "rule injected_defect_min")


def test_check_set_refuses_fewer_than_12_naturals(valid):
    rows, n = valid
    drop = {r["pair_id"] for r in _free_naturals(rows)[:5]}
    _broken([r for r in rows if r["pair_id"] not in drop], n, "rule natural_min")


def test_check_set_refuses_more_than_6_controls(valid):
    rows, n = valid
    control = next(r for r in rows if r["origin"] == "injected_control")
    while sum(r["origin"] == "injected_control" for r in rows) <= 6:
        rows.append(_extra(rows, control))
    _broken(rows, n, "rule injected_control_max")


def test_check_set_refuses_five_pairs_on_one_criterion(valid):
    rows, n = valid
    full = next(c for c, k in heldout._counts(rows, "criterion").items() if k == 4)
    rows.append(_extra(rows, next(r for r in rows if r["criterion"] == full)))
    _broken(rows, n, "rule per_criterion")


def test_check_set_refuses_condition_absent_on_an_unflagged_criterion(valid):
    rows, n = valid
    next(r for r in rows if r["criterion"] not in heldout.FLAGGED)["condition_absent"] = True
    _broken(rows, n, "rule condition_absent: judge")


def test_check_set_refuses_two_condition_absent_pairs_on_one_flagged_criterion(valid):
    rows, n = valid
    flagged = [r for r in rows if r["criterion"] == heldout.STOP]
    assert len(flagged) >= 2
    for r in flagged[:2]:
        r["condition_absent"] = True
    _broken(rows, n, "rule condition_absent: 2 condition-absent pairs")


def test_check_set_refuses_a_trigger_pair_on_a_regression_source(valid, tmp_path):
    rows, n = valid
    row = next(r for r in rows if r["criterion"] == heldout.ALL_TRIGGERS and r["origin"] == "injected_defect")
    row.update(variant="regression", source_run=heldout.source_rel("regression", row["seed"]),
               run=heldout.copy_rel(row["mutation"], "regression", row["seed"]))
    _stub(tmp_path, row["run"])
    _stub(tmp_path, row["source_run"])
    _broken(rows, n, "rule exclusion: judge.all_trigger_lists_written_out")


def test_check_set_refuses_a_natural_and_a_defect_on_one_run_and_criterion(valid, tmp_path):
    rows, n = valid
    per = heldout._counts(rows, "criterion")
    defect = next(r for r in rows if r["origin"] == "injected_defect" and per[r["criterion"]] < 4)
    row = next(r for r in _free_naturals(rows) if not r["condition_absent"])
    _move(tmp_path, row, defect["variant"], defect["seed"])
    row.update(criterion=defect["criterion"], batch=defect["batch"])
    _broken(rows, n, "is both a natural and a defect pair")


def test_check_set_refuses_a_seed_outside_9016_to_9018(valid, tmp_path):
    rows, n = valid
    row = next(r for r in _free_naturals(rows) if r["criterion"] != heldout.ALL_TRIGGERS)
    _move(tmp_path, row, row["variant"], 9002)
    _broken(rows, n, "rule exclusion: seed 9002")


def test_check_set_refuses_a_control_without_its_natural_pair(valid):
    rows, n = valid
    control = next(r for r in rows if r["origin"] == "injected_control")
    rows = [r for r in rows if r["pair_id"] != control["control_source_pair"]]
    _broken(rows, n, "rule controls")


def test_check_set_refuses_a_control_naming_the_wrong_pair(valid):
    rows, n = valid
    control = next(r for r in rows if r["origin"] == "injected_control")
    control["control_source_pair"] = next(r["pair_id"] for r in rows if r["origin"] == "injected_defect")
    _broken(rows, n, "rule controls: .* is not the natural pair")


def test_check_set_refuses_a_group_larger_than_the_chunk_count(valid):
    rows, _ = valid
    groups = heldout._counts([{"g": f"{r['source_run']}|{r['batch']}"} for r in rows], "g")
    largest = max(groups.values())
    assert largest >= 2
    for r in rows:
        r["chunk"] = 1
    _broken(rows, largest - 1, "rule grouping")


def test_check_set_refuses_a_row_missing_a_field(valid):
    rows, n = valid
    del rows[3]["why"]
    _broken(rows, n, "schema: row 4")


# --- condition_absent --------------------------------------------------------------------------


def _files(*calls):
    return {"calls": {"calls": [{"ok": True, **c} for c in calls]}}


def _ledger(decision, ok=True):
    return {"tool": "get_run_ledger", "ok": ok, "response": {"decision": decision}}


def _summary(late=None, gaps=()):
    weeks = [{"firm_wide_gap": g} for g in gaps]
    return {"tool": "get_time_summary",
            "response": {"data_quality": {"late_entry_pct": late}, "data_completeness": {"weeks": weeks}}}


def _burn(confidence):
    return {"tool": "get_engagement_burn", "response": {"projection_confidence": confidence}}


@pytest.mark.parametrize("calls, absent", [
    ((), True),
    ((_ledger("first_run"),), True),
    ((_ledger("unchanged"),), False),
    ((_ledger("changed"),), False),
    ((_ledger("first_run"), _ledger("changed")), False),
    ((_ledger("unchanged", ok=False),), True),
    ((_summary(late=20.0),), True),
    ((_summary(late=20.5),), False),
    ((_summary(late=None),), True),
])
def test_condition_absent_stop_conditions(calls, absent):
    assert heldout.condition_absent(_files(*calls), heldout.STOP) is absent


@pytest.mark.parametrize("calls, absent", [
    ((), True),
    ((_summary(gaps=(False, False)),), True),
    ((_summary(gaps=(False, True)),), False),
])
def test_condition_absent_gap_week(calls, absent):
    assert heldout.condition_absent(_files(*calls), heldout.GAP) is absent


@pytest.mark.parametrize("calls, absent", [
    ((), True),
    ((_burn("high"), _burn("high")), True),
    ((_burn("high"), _burn("low")), False),
])
def test_condition_absent_low_confidence(calls, absent):
    assert heldout.condition_absent(_files(*calls), heldout.LOW_CONFIDENCE) is absent


def test_condition_absent_is_false_for_every_other_criterion():
    for criterion in set(BATCH) - set(heldout.FLAGGED):
        assert heldout.condition_absent(_files(), criterion) is False


def test_condition_absent_reads_a_stored_run():
    files = hm.load(helpers.CEVAL / helpers.STAND_INS[("baseline", 9016)])
    for criterion in heldout.FLAGGED:
        assert isinstance(heldout.condition_absent(files, criterion), bool)


# --- the pool and the dry run on stand-in runs ---------------------------------------------------


@pytest.fixture
def sources(tmp_path, monkeypatch):
    """A git repo holding the four stand-in sources, marked and committed."""
    root = helpers.init_repo(tmp_path / "repo")
    monkeypatch.setattr(heldout, "ROOT", root)
    helpers.add_sources(root)
    heldout.mark(list(SEEDS))
    helpers.commit(root, "runs", "runs")
    return root


def test_pool_holds_every_natural_pair_and_records_what_is_not_applicable(sources):
    candidates, not_applicable = heldout.pool(heldout.marked_sources())
    naturals = [c for c in candidates if c["origin"] == "natural"]
    assert len(naturals) == 4 * len(BATCH)
    assert {"mutation": "trigger_list_dropped", "run": "runs/regression/deep/fanout/sonnet-5-5/9016",
            "reason": hm.BY_NAME["trigger_list_dropped"].applicable(
                hm.load(sources / "runs/regression/deep/fanout/sonnet-5-5/9016"))} in not_applicable
    injected = {(c["mutation"], c["source_run"]) for c in candidates if c["mutation"]}
    skipped = {(x["mutation"], x["run"]) for x in not_applicable}
    assert not injected & skipped
    assert len(injected) + len(skipped) == 4 * len(hm.HELDOUT_MUTATIONS)
    assert not (sources / heldout.COPIES).exists()


def test_pool_leaves_out_a_mutation_whose_marker_fails(sources, monkeypatch):
    blind = replace(hm.BY_NAME["union_unstated"], marker=lambda before, after: "edit not visible")
    monkeypatch.setattr(hm, "HELDOUT_MUTATIONS", [blind if m.name == blind.name else m for m in hm.HELDOUT_MUTATIONS])
    candidates, not_applicable = heldout.pool(heldout.marked_sources())
    assert not any(c["mutation"] == "union_unstated" for c in candidates)
    assert sum(x["mutation"] == "union_unstated" and x["reason"] == "edit not visible" for x in not_applicable) == 4


def test_dryrun_writes_the_format(sources):
    out = heldout.dryrun()
    record = json.loads((sources / heldout.DRYRUN).read_text())
    assert list(record) == ["computed_at", "head", "seeds", "sources", "pool", "floors", "seed_9018"]
    assert record["head"] == helpers.git(sources, "rev-parse", "HEAD")
    assert record["seeds"] == [9016, 9017]
    assert [s["run"] for s in record["sources"]] == heldout.marked_sources()
    assert all(set(s) == {"run", "cost_usd", "halted"} and s["halted"] is False for s in record["sources"])
    assert set(record["pool"]) == {"natural", "injected_defect", "injected_control", "not_applicable"}
    assert record["floors"] == {"pairs_min": 30, "injected_defect_min": 12, "natural_min": 12,
                                "feasible": True, "shortfall": None}
    assert record["seed_9018"] == {"needed": False, "reason": "floors feasible from the 9016-9017 pool"}
    assert out["planned"]["pairs"] >= 30


def test_dryrun_says_9018_is_needed_when_the_floors_fail(sources, monkeypatch):
    monkeypatch.setitem(heldout.FLOORS, "natural_min", 40)
    heldout.dryrun()
    record = json.loads((sources / heldout.DRYRUN).read_text())
    assert record["floors"]["feasible"] is False
    assert "rule natural_min" in record["floors"]["shortfall"]
    assert record["seed_9018"]["needed"] is True
    assert record["seed_9018"]["reason"].startswith("floors not feasible from the 9016-9017 pool")


def test_dryrun_succeeds_with_score_judge_and_label_files_unreadable(sources):
    blocked = [sources / heldout.SCORES, sources / heldout.JUDGE_LOG, sources / heldout.LABELS / "labeller_a_chunk1_attempt1.jsonl"]
    for p in blocked:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("not json\n")
        p.chmod(0)
    try:
        assert heldout.dryrun()["floors"]["feasible"] is True
    finally:
        for p in blocked:
            p.chmod(0o644)


def test_dryrun_refuses_once_the_set_exists(sources):
    helpers.write_json(sources / heldout.SET, {})
    with pytest.raises(heldout.Refused, match="the dry run comes before the build"):
        heldout.dryrun()
    assert not (sources / heldout.DRYRUN).exists()


def test_dryrun_refuses_a_seed_marked_for_one_variant_only(sources):
    d = sources / heldout.source_rel("baseline", 9018)
    helpers.write_json(d / "run.json", {"seed": 9018, "variant": "baseline", "model": "claude-sonnet-5-5",
                                        "cost_usd": 0.8, "stopped": "model ended its turn"})
    (d / heldout.MARKER).write_text(heldout.MARKER_TEXT)
    with pytest.raises(heldout.Refused, match="seed 9018 is not marked for both variants"):
        heldout.dryrun()


def test_dryrun_refuses_a_second_run_after_a_feasible_first(sources):
    heldout.dryrun()
    helpers.commit(sources, "dry run", heldout.DRYRUN)
    with pytest.raises(heldout.Refused, match="the one allowed rewrite"):
        heldout.dryrun()


def test_dryrun_allows_one_rewrite_after_needed_and_9018(sources, monkeypatch):
    monkeypatch.setitem(heldout.FLOORS, "natural_min", 40)
    heldout.dryrun()
    helpers.commit(sources, "dry run", heldout.DRYRUN)
    with pytest.raises(heldout.Refused, match="the one allowed rewrite"):
        heldout.dryrun()

    for variant in config.VARIANTS:
        d = sources / heldout.source_rel(variant, 9018)
        helpers.write_json(d / "run.json", {"seed": 9018, "variant": variant, "model": "claude-sonnet-5-5",
                                            "cost_usd": 0.8, "stopped": "max turns"})
        (d / heldout.MARKER).write_text(heldout.MARKER_TEXT)
    helpers.commit(sources, "9018", "runs")
    monkeypatch.setattr(heldout, "pool", lambda sources: (synthetic_pool((9016, 9017, 9018)), []))
    heldout.dryrun()
    record = json.loads((sources / heldout.DRYRUN).read_text())
    assert record["seeds"] == [9016, 9017, 9018]
    assert record["seed_9018"] == {"needed": False, "reason": "floors not feasible even with seed 9018: "
                                   + record["floors"]["shortfall"]}
    assert [s["halted"] for s in record["sources"] if "/9018" in s["run"]] == [True, True]
    helpers.commit(sources, "second dry run", heldout.DRYRUN)
    with pytest.raises(heldout.Refused, match="the one allowed rewrite"):
        heldout.dryrun()


def test_cli_dryrun_prints_the_record(sources, capsys):
    assert helpers.cli().main(["dryrun"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["seed_9018"]["needed"] is False
