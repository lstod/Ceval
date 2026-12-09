"""The candidate pool, the selection rules (AC-11), condition_absent and the dry run (AC-7, AC-9)."""

from __future__ import annotations

import json
import random
import subprocess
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


# --- resolve and build ---------------------------------------------------------------------------


def test_resolve_names_the_one_adding_commit(tmp_path, monkeypatch):
    root = helpers.init_repo(tmp_path / "repo")
    monkeypatch.setattr(heldout, "ROOT", root)
    with pytest.raises(heldout.CheckFailed, match="cannot resolve the commit adding a.txt"):
        heldout.resolve("a.txt")
    (root / "a.txt").write_text("1\n")
    added = helpers.commit(root, "add", "a.txt")
    (root / "a.txt").write_text("2\n")
    helpers.commit(root, "edit", "a.txt")
    assert heldout.resolve("a.txt") == added

    helpers.git(root, "rm", "-q", "a.txt")
    helpers.git(root, "commit", "-q", "-m", "remove")
    (root / "a.txt").write_text("3\n")
    helpers.commit(root, "add again", "a.txt")
    with pytest.raises(heldout.CheckFailed, match="cannot resolve"):
        heldout.resolve("a.txt")


@pytest.fixture
def staged(tmp_path, monkeypatch):
    """Frozen, sources marked and committed, dry run committed: ready for build."""
    root = helpers.init_repo(tmp_path / "repo")
    monkeypatch.setattr(heldout, "ROOT", root)
    helpers.in_sample(root)
    heldout.freeze()
    helpers.commit(root, "freeze", heldout.IN_SAMPLE, heldout.FREEZE)
    helpers.add_sources(root)
    heldout.mark(list(SEEDS))
    helpers.commit(root, "runs", "runs")
    heldout.dryrun()
    helpers.commit(root, "dry run", heldout.DRYRUN)
    return root


def _tree(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if ".git" not in p.parts}


def test_build_writes_the_set_its_sha_and_its_record(staged):
    out = heldout.build()
    rows = heldout.read_set()
    record = json.loads((staged / heldout.BUILD).read_text())
    assert out["pairs"] == len(rows) == record["selected"]["pairs"] >= 30
    assert heldout.check_set(rows, record["chunks"]["count"]) is None

    data = (staged / heldout.SET).read_bytes()
    assert (staged / heldout.SHA).read_text() == f"{heldout.sha256_bytes(data)}  {heldout.SET}\n"
    assert [r["pair_id"] for r in rows] == sorted(r["pair_id"] for r in rows)

    assert record["freeze_commit"] == heldout.resolve(heldout.FREEZE)
    assert record["dryrun_commit"] == helpers.git(staged, "log", "-1", "--format=%H", "--", heldout.DRYRUN)
    assert record["judge_sha"] == heldout.judge_sha()
    assert record["salt"] == heldout.SALT
    assert [s["run"] for s in record["sources"]] == heldout.marked_sources()
    costs = [json.loads((staged / s["run"] / "run.json").read_text())["cost_usd"] for s in record["sources"]]
    assert [s["cost_usd"] for s in record["sources"]] == costs
    assert record["deep_runs_cost_usd"] == round(sum(costs), 6)
    assert all(s["model"] == "claude-sonnet-5-5" and s["halted"] is False for s in record["sources"])
    assert record["selected"]["by_origin"] == heldout._counts(rows, "origin")
    assert record["selected"]["by_construct_class"] == heldout._counts(rows, "construct_class")
    assert record["selected"]["condition_absent"] == sum(r["condition_absent"] for r in rows)
    assert record["chunks"]["count"] == len({r["chunk"] for r in rows})
    assert all(n <= heldout.CHUNK_MAX_CHARS for n in record["chunks"]["chars"].values())
    assert any(x["mutation"] == "trigger_list_dropped" for x in record["pool"]["not_applicable"])


def test_build_copies_carry_their_edit_and_keep_the_variant(staged):
    from rubric.deterministic import Run
    from rubric.judge import evidence_for

    heldout.build()
    injected = [r for r in heldout.read_set() if r["mutation"]]
    assert injected
    copies = {p.parent.relative_to(staged).as_posix() for p in (staged / heldout.COPIES).rglob("run.json")}
    assert copies == {r["run"] for r in injected}
    for row in injected:
        assert row["run"] == f"{heldout.COPIES}/{row['mutation']}/{row['variant']}/{row['seed']}"
        meta = json.loads((staged / row["run"] / "run.json").read_text())
        assert (meta["variant"], meta["seed"]) == (row["variant"], row["seed"])
        before = evidence_for(Run(staged / row["source_run"]), row["batch"])
        after = evidence_for(Run(staged / row["run"]), row["batch"])
        assert after != before


@pytest.mark.parametrize("rel", [
    heldout.SET, heldout.SHA, heldout.BUILD, f"{heldout.COPIES}/union_unstated/baseline/9016/run.json",
    f"{heldout.BLIND}/chunks.json",
])
def test_refuses_existing(staged, rel, capsys):
    helpers.write_json(staged / rel, {})
    before = _tree(staged)
    assert helpers.cli().main(["build"]) == 2
    assert _tree(staged) == before
    assert "never writes over an earlier build" in capsys.readouterr().err


def test_build_refuses_without_a_committed_dry_run(staged, capsys):
    (staged / heldout.DRYRUN).write_text((staged / heldout.DRYRUN).read_text() + " ")
    assert helpers.cli().main(["build"]) == 2
    assert "is not committed as it stands" in capsys.readouterr().err
    assert not (staged / heldout.SET).exists()


def test_build_refuses_when_the_dry_run_seeds_differ_from_the_marked_runs(staged, capsys):
    for variant in config.VARIANTS:
        d = staged / heldout.source_rel(variant, 9018)
        helpers.write_json(d / "run.json", {"seed": 9018, "variant": variant, "model": "claude-sonnet-5-5",
                                            "cost_usd": 0.8, "stopped": "model ended its turn"})
        (d / heldout.MARKER).write_text(heldout.MARKER_TEXT)
    assert helpers.cli().main(["build"]) == 2
    assert "seeds [9016, 9017] differ from the marked runs' seeds [9016, 9017, 9018]" in capsys.readouterr().err
    assert not (staged / heldout.SET).exists()


def test_build_refuses_a_moved_judge(staged, monkeypatch, capsys):
    monkeypatch.setattr(config, "JUDGE", "claude-opus-4-1")
    assert helpers.cli().main(["build"]) == 2
    assert "differs from frozen" in capsys.readouterr().err
    assert not (staged / heldout.SET).exists()


def test_build_exits_2_naming_the_first_unmet_rule_and_writes_nothing(staged, monkeypatch, capsys):
    monkeypatch.setitem(heldout.FLOORS, "natural_min", 40)
    before = _tree(staged)
    assert helpers.cli().main(["build"]) == 2
    assert "check failed: rule natural_min" in capsys.readouterr().err
    assert _tree(staged) == before


def test_build_succeeds_with_score_judge_and_label_files_unreadable(staged):
    blocked = [staged / heldout.SCORES, staged / heldout.JUDGE_LOG]
    for p in blocked:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("not json\n")
        p.chmod(0)
    try:
        assert heldout.build()["pairs"] >= 30
    finally:
        for p in blocked:
            p.chmod(0o644)


def test_build_selection_is_the_same_in_two_builds_apart_from_blind_ids(staged, tmp_path, monkeypatch):
    heldout.build()
    first = heldout.read_set()
    other = helpers.init_repo(tmp_path / "other")
    monkeypatch.setattr(heldout, "ROOT", other)
    helpers.in_sample(other)
    heldout.freeze()
    helpers.commit(other, "freeze", heldout.IN_SAMPLE, heldout.FREEZE)
    helpers.add_sources(other)
    heldout.mark(list(SEEDS))
    helpers.commit(other, "runs", "runs")
    heldout.dryrun()
    helpers.commit(other, "dry run", heldout.DRYRUN)
    heldout.build()
    second = heldout.read_set()
    strip = lambda rows: [{k: v for k, v in r.items() if k != "blind_id"} for r in rows]  # noqa: E731
    assert strip(first) == strip(second)
    assert {r["blind_id"] for r in first} != {r["blind_id"] for r in second}


def test_committed_heldout_schema(monkeypatch):
    """AC-12 on the committed set. Skipped until the build commit lands; T22 requires it to pass."""
    if subprocess.run(["git", "cat-file", "-e", f"HEAD:{heldout.SHA}"], cwd=helpers.CEVAL,
                      capture_output=True).returncode != 0:
        pytest.skip(f"{heldout.SHA} is not in HEAD")
    monkeypatch.setattr(heldout, "ROOT", helpers.CEVAL)
    rows = heldout.read_set()
    heldout.check_schema(rows)
    heldout.check_set(rows)


# --- the blind kit -----------------------------------------------------------------------------


@pytest.fixture(scope="module")
def built_template(tmp_path_factory):
    root = helpers.init_repo(tmp_path_factory.mktemp("built") / "repo")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(heldout, "ROOT", root)
        helpers.in_sample(root)
        heldout.freeze()
        helpers.commit(root, "freeze", heldout.IN_SAMPLE, heldout.FREEZE)
        helpers.add_sources(root)
        heldout.mark(list(SEEDS))
        helpers.commit(root, "runs", "runs")
        heldout.dryrun()
        helpers.commit(root, "dry run", heldout.DRYRUN)
        heldout.build()
    return root


@pytest.fixture
def built(built_template, tmp_path, monkeypatch):
    import shutil

    root = tmp_path / "repo"
    shutil.copytree(built_template, root)
    monkeypatch.setattr(heldout, "ROOT", root)
    return root


def _case(root: Path, blind_id: str) -> Path:
    return root / heldout.BLIND / "cases" / f"{blind_id}.md"


def _chunks(root: Path) -> dict:
    return json.loads((root / heldout.BLIND / heldout.CHUNKS_FILE).read_text())


def _write_chunks(root: Path, chunks: dict) -> None:
    (root / heldout.BLIND / heldout.CHUNKS_FILE).write_text(json.dumps(chunks))


def test_blind_cases(built):
    rows = heldout.read_set()
    cases = heldout.read_cases()
    assert set(cases) == {r["blind_id"] for r in rows}
    for row in rows:
        text = cases[row["blind_id"]]
        assert text.startswith(f"# Case {row['blind_id']}\n\n## Criterion: {row['criterion']}\n\n")
        assert heldout.first_tell(text, rows) is None
    chunks = _chunks(built)
    assert list(chunks) == [str(n) for n in range(1, len(chunks) + 1)]
    assert all(len(ids) <= heldout.CHUNK_MAX_CASES for ids in chunks.values())
    assert heldout.check_blind() is None


def test_blind_build_record_matches_the_kit(built):
    record = json.loads((built / heldout.BUILD).read_text())
    assert record["kit_sha256"] == heldout.kit_sha()
    cases = heldout.read_cases()
    assert record["chunks"]["chars"] == {n: sum(len(cases[i]) for i in ids) for n, ids in _chunks(built).items()}


@pytest.mark.parametrize("tell", ["pair_id", "natural", "injected_defect", "source_run", "copy", "mutation",
                                  "Mutated", "INJECT", "HeldOut"])
def test_blind_cases_refuse_each_tell(built, tell):
    rows = heldout.read_set()
    copy = next(r for r in rows if r["mutation"])
    text = {"pair_id": rows[5]["pair_id"], "source_run": rows[0]["source_run"], "copy": copy["run"],
            "mutation": copy["mutation"]}.get(tell, tell)
    victim = _case(built, rows[3]["blind_id"])
    victim.write_text(victim.read_text() + f"\n{text}\n")
    with pytest.raises(heldout.CheckFailed, match=f"blind: case {rows[3]['blind_id']} contains"):
        heldout.check_blind()


def test_blind_cases_refuse_evidence_that_is_not_the_runs(built):
    rows = heldout.read_set()
    victim = _case(built, rows[0]["blind_id"])
    victim.write_text(victim.read_text() + "one more line\n")
    with pytest.raises(heldout.CheckFailed, match="verbatim"):
        heldout.check_blind()


def test_blind_cases_refuse_a_broken_template(built):
    rows = heldout.read_set()
    victim = _case(built, rows[0]["blind_id"])
    victim.write_text(victim.read_text().replace("## Evidence", "## Evidence for you", 1))
    with pytest.raises(heldout.CheckFailed, match="does not follow the template"):
        heldout.check_blind()


def test_blind_cases_refuse_a_missing_or_extra_case_file(built):
    rows = heldout.read_set()
    extra = _case(built, "c-00000000")
    extra.write_text("# Case c-00000000\n")
    with pytest.raises(heldout.CheckFailed, match="one per pair"):
        heldout.check_blind()
    extra.unlink()
    _case(built, rows[0]["blind_id"]).unlink()
    with pytest.raises(heldout.CheckFailed, match="one per pair"):
        heldout.check_blind()


def test_blind_chunks_refuse_two_cases_of_one_group(built):
    rows = heldout.read_set()
    chunks = _chunks(built)
    a, b = next((x, y) for x in rows for y in rows
                if x["pair_id"] < y["pair_id"] and (x["source_run"], x["batch"]) == (y["source_run"], y["batch"]))
    chunks[str(b["chunk"])].remove(b["blind_id"])
    chunks[str(a["chunk"])].append(b["blind_id"])
    _write_chunks(built, chunks)
    with pytest.raises(heldout.CheckFailed, match="two cases of one run and batch"):
        heldout.check_blind()


def test_blind_chunks_refuse_a_control_beside_its_source_pair(built):
    rows = heldout.read_set()
    by_pair = {r["pair_id"]: r for r in rows}
    control = next(r for r in rows if r["origin"] == "injected_control")
    partner = by_pair[control["control_source_pair"]]
    assert partner["chunk"] != control["chunk"]
    chunks = _chunks(built)
    chunks[str(control["chunk"])].remove(control["blind_id"])
    chunks[str(partner["chunk"])].append(control["blind_id"])
    _write_chunks(built, chunks)
    with pytest.raises(heldout.CheckFailed, match=f"blind: chunk {partner['chunk']}"):
        heldout.check_blind()


def test_blind_chunks_refuse_more_than_12_cases(built):
    chunks = _chunks(built)
    merged = {"1": chunks["1"] + chunks["2"], **{str(n - 1): ids for n, ids in
                                                    ((int(k), v) for k, v in chunks.items()) if n > 2}}
    _write_chunks(built, merged)
    with pytest.raises(heldout.CheckFailed, match="blind: chunk 1 has .* cases, more than 12"):
        heldout.check_blind()


def test_blind_chunks_refuse_too_many_characters(built, monkeypatch):
    monkeypatch.setattr(heldout, "CHUNK_MAX_CHARS", 1000)
    with pytest.raises(heldout.CheckFailed, match="characters, more than 1000"):
        heldout.check_blind()


def test_blind_chunks_refuse_a_case_listed_twice_or_not_at_all(built):
    chunks = _chunks(built)
    dropped = chunks["1"].pop()
    _write_chunks(built, chunks)
    with pytest.raises(heldout.CheckFailed, match="every case exactly once"):
        heldout.check_blind()
    chunks["1"] += [dropped, dropped]
    _write_chunks(built, chunks)
    with pytest.raises(heldout.CheckFailed, match="every case exactly once"):
        heldout.check_blind()


def test_blind_chunks_refuse_keys_that_are_not_one_to_n(built):
    chunks = _chunks(built)
    chunks["9"] = chunks.pop("1")
    _write_chunks(built, chunks)
    with pytest.raises(heldout.CheckFailed, match="keys are not"):
        heldout.check_blind()


def test_blind_chunks_refuse_a_row_in_another_chunk(built):
    rows = heldout.read_set()
    rows[0]["chunk"] = rows[0]["chunk"] % len(_chunks(built)) + 1
    (built / heldout.SET).write_text("".join(json.dumps(r) + "\n" for r in rows))
    with pytest.raises(heldout.CheckFailed, match="but its row says"):
        heldout.check_blind()


@pytest.mark.parametrize("name", [heldout.GUIDE, heldout.PROMPT, "case", "new case"])
def test_kit_sha_refuses_a_changed_kit_file(built, name):
    assert heldout.check_kit_sha() is None
    rows = heldout.read_set()
    target = {"case": _case(built, rows[0]["blind_id"]), "new case": _case(built, "c-00000000")}.get(
        name, built / heldout.BLIND / name)
    target.write_text((target.read_text() if target.exists() else "") + " ")
    expected = name if name in (heldout.GUIDE, heldout.PROMPT) else "cases_manifest"
    with pytest.raises(heldout.CheckFailed, match=f"kit sha: {expected} differs"):
        heldout.check_kit_sha()


def test_kit_sha_refuses_a_record_without_it(built):
    record = json.loads((built / heldout.BUILD).read_text())
    del record["kit_sha256"]
    (built / heldout.BUILD).write_text(json.dumps(record))
    with pytest.raises(heldout.CheckFailed, match="kit sha"):
        heldout.check_kit_sha()


def _sentences(text: str) -> list[str]:
    import re

    return [s for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]


def test_guide_holds_every_non_tool_sentence_of_the_judge_prompt(built):
    from rubric.judge import JUDGE_SYSTEM

    guide = (built / heldout.BLIND / heldout.GUIDE).read_text()
    assert guide == heldout.labelling_guide()
    kept = [s for s in _sentences(JUDGE_SYSTEM) if "score" not in s and "tool" not in s]
    assert len(kept) > 10
    for sentence in kept:
        assert sentence in guide, sentence


def test_guide_rewrites_rule_3_for_labels(built):
    guide = (built / heldout.BLIND / heldout.GUIDE).read_text()
    assert "Put the deciding quotation in `note`" in guide
    assert guide.count("3. Quote.") == 1


def test_guide_holds_every_criterion_with_its_text(built):
    from rubric.judge import BATCHES

    guide = (built / heldout.BLIND / heldout.GUIDE).read_text()
    criteria = [(c, t) for _, batch in BATCHES for c, t in batch]
    assert len(criteria) == 12
    for criterion, text in criteria:
        assert f"**{criterion}**\n\n{text}\n" in guide


def test_guide_has_only_the_procedure_headings_and_no_tells(built):
    import re

    guide = (built / heldout.BLIND / heldout.GUIDE).read_text()
    assert re.findall(r"^#+ .*$", guide, re.M) == [
        "# Labelling guide", "## 1. The grader's rules", "## 2. The criteria", "## 3. Procedure",
    ]
    for s in ("A  burn_pct", "person_concentration_pct > 70", "heldout.jsonl"):
        assert s not in guide
    for word in ("mutat", "inject", "heldout"):
        assert word not in guide.lower()
    for m in hm.HELDOUT_MUTATIONS:
        assert m.name not in guide
    for line in ("- Each case is one criterion and the evidence for it.",
                 "- Decide `passed` true or false for that criterion only, from that evidence only.",
                 "- Use no outside knowledge of the process."):
        assert line in guide


def test_guide_check_refuses_a_tell():
    rows = []
    with pytest.raises(heldout.CheckFailed, match="labelling_guide.md contains 'mutat'"):
        heldout._check_kit(rows, {}, {}, heldout.labelling_guide() + "a mutated case\n", heldout.LABELLER_PROMPT)


def test_prompt_holds_only_the_dir_placeholder_and_the_format_bullets(built):
    import re

    prompt = (built / heldout.BLIND / heldout.PROMPT).read_text()
    assert prompt == heldout.LABELLER_PROMPT
    assert set(re.findall(r"\{[^}]*\}", prompt)) == {"{DIR}"}
    for s in ("{DIR}/labelling_guide.md, then {DIR}/INDEX.md, then {DIR}/cases/<id>.md", "in that order",
              "on its own", "After each case, rewrite {DIR}/labels.jsonl with every label so far",
              "Use only the Read and Write tools, and only on paths inside {DIR}", "Read nothing else",
              "do not ask questions", "reply with the number of cases labelled"):
        assert s in prompt
    assert "/" + "Users/" not in prompt
    assert not re.search(r"(?<![\w}.])/[\w.]", prompt)


@pytest.mark.parametrize("bad", ["", " see /etc/hosts too"])
def test_prompt_check_refuses_no_placeholder_or_an_absolute_path(bad):
    prompt = heldout.LABELLER_PROMPT + bad if bad else heldout.LABELLER_PROMPT.replace("{DIR}", "here")
    with pytest.raises(heldout.CheckFailed, match="no absolute path"):
        heldout._check_kit([], {}, {}, heldout.labelling_guide(), prompt)
