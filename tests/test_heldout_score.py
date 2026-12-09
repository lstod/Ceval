"""`score`: the frozen judge, once per (run, batch), appended as it goes, only after labelling (AC-19)."""

from __future__ import annotations

import json
import re
import shutil
import sys
import types
from pathlib import Path

import pytest

from eval import config, provider
from rubric.validation import heldout

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures" / "heldout"))
import helpers  # noqa: E402

# The shape that crashed T24's call 11: the array sent as a string that is not valid JSON, with a
# stray `)` after the first object, as in record 2 of heldout-judge-crashes.jsonl.
GARBLED = (
    '[{"criterion": "judge.x", "passed": true, "reason": "met", "quotation": "a span"}),'
    '{"criterion": "judge.y", "passed": true, "reason": "met", "quotation": "a span"}]'
)


class FakeProvider:
    """Answers every criterion in the prompt as passed, except those in `skip`; can fail after N calls."""

    name = "fake"

    def __init__(self, skip=(), fail_after=None, garble=()):
        self.calls = 0
        self.skip = set(skip)
        self.fail_after = fail_after
        self.garble = set(garble)

    def converse(self, *, model, system, messages, tools=None, max_tokens=4096, temperature=0.0, force_tool=None):
        if self.fail_after is not None and self.calls >= self.fail_after:
            raise RuntimeError("overloaded, and out of retries")
        call = self.calls
        self.calls += 1
        prompt = messages[0]["content"][0]["text"]
        criteria = re.findall(r"^## (judge\.\S+)$", prompt, re.M)
        verdicts = [{"criterion": c, "passed": True, "reason": "met", "quotation": "a span"}
                    for c in criteria if c not in self.skip]
        payload = GARBLED if call in self.garble else verdicts
        return provider.Reply(
            text="", tool_uses=[provider.ToolUse(id="t", name="score", input={"verdicts": payload})],
            usage=provider.Usage(input_tokens=1000, output_tokens=100),
        )


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    root = tmp_path_factory.mktemp("score-built") / "repo"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(heldout, "ROOT", root)
        return helpers.stage(root, build=True)


@pytest.fixture(scope="module")
def labelled(tmp_path_factory):
    root = tmp_path_factory.mktemp("score-labelled") / "repo"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(heldout, "ROOT", root)
        return helpers.stage(root, labelled=True)


def _copy(template: Path, tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "repo"
    shutil.copytree(template, root)
    monkeypatch.setattr(heldout, "ROOT", root)
    return root


@pytest.fixture
def repo(labelled, tmp_path, monkeypatch):
    return _copy(labelled, tmp_path, monkeypatch)


def _use(monkeypatch, fake: FakeProvider) -> FakeProvider:
    monkeypatch.setattr(provider, "get", lambda name=None: fake)
    return fake


def _needed() -> set[tuple[str, str]]:
    return {(r["run"], r["batch"]) for r in heldout.read_set()}


def test_score_judges_each_run_and_batch_once(repo, monkeypatch):
    fake = _use(monkeypatch, FakeProvider())
    assert helpers.cli().main(["score"]) == 0
    log = heldout.read_judge_log()
    assert fake.calls == len(_needed()) == len(log)
    assert {(r["run"], r["batch"]) for r in log} == _needed()
    rows = heldout.read_set()
    assert sorted(v["pair_id"] for r in log for v in r["verdicts"]) == sorted(r["pair_id"] for r in rows)
    frozen = json.loads((repo / heldout.FREEZE).read_text())["judge_sha"]
    for r in log:
        assert set(r) == {"run", "batch", "judge_sha", "judge_model", "scored_at", "usage", "cost_usd", "verdicts"}
        assert r["judge_sha"] == frozen and r["judge_model"] == config.JUDGE == "claude-sonnet-5-5"
        assert r["cost_usd"] > 0 and r["usage"]["input_tokens"] == 1000
        for v in r["verdicts"]:
            assert set(v) == {"pair_id", "criterion", "passed", "judge_error", "reason", "quotation"}
            assert v["passed"] is True and v["judge_error"] is False


def test_score_keeps_only_the_criteria_in_the_set(repo, monkeypatch):
    _use(monkeypatch, FakeProvider())
    heldout.score()
    by_key: dict = {}
    for row in heldout.read_set():
        by_key.setdefault((row["run"], row["batch"]), set()).add(row["criterion"])
    for r in heldout.read_judge_log():
        assert {v["criterion"] for v in r["verdicts"]} == by_key[(r["run"], r["batch"])]


def test_score_resumes_without_rescoring(repo, monkeypatch):
    first = _use(monkeypatch, FakeProvider(fail_after=3))
    with pytest.raises(RuntimeError, match="overloaded"):
        heldout.score()
    assert first.calls == 3 and len(heldout.read_judge_log()) == 3
    kept = (repo / heldout.JUDGE_LOG).read_text()

    second = _use(monkeypatch, FakeProvider())
    out = heldout.score()
    assert out["already_recorded"] == 3 and second.calls == len(_needed()) - 3
    assert (repo / heldout.JUDGE_LOG).read_text().startswith(kept)
    keys = [(r["run"], r["batch"]) for r in heldout.read_judge_log()]
    assert len(keys) == len(set(keys)) == len(_needed())

    third = _use(monkeypatch, FakeProvider())
    assert heldout.score()["calls"] == 0 and third.calls == 0


def test_score_marks_the_no_verdict_sentinel(repo, monkeypatch):
    skipped = heldout.read_set()[0]["criterion"]
    _use(monkeypatch, FakeProvider(skip={skipped}))
    heldout.score()
    verdicts = [v for r in heldout.read_judge_log() for v in r["verdicts"]]
    errors = [v for v in verdicts if v["judge_error"]]
    assert errors and all(v["criterion"] == skipped for v in errors)
    assert all(v["passed"] is False and v["reason"] == heldout.NO_VERDICT for v in errors)
    assert all(not v["judge_error"] for v in verdicts if v["criterion"] != skipped)


def test_score_refuses_without_finished_labels(built, tmp_path, monkeypatch, capsys):
    root = _copy(built, tmp_path, monkeypatch)
    fake = _use(monkeypatch, FakeProvider())
    assert helpers.cli().main(["score"]) == 2
    assert "the labels are not finished" in capsys.readouterr().err
    assert fake.calls == 0 and not (root / heldout.JUDGE_LOG).exists()


def test_score_refuses_with_one_chunk_unlabelled(repo, monkeypatch, capsys):
    (repo / heldout.labels_rel("b", 2, 1, audit=True)).unlink()
    (repo / heldout.labels_rel("b", 2, 1)).unlink()
    fake = _use(monkeypatch, FakeProvider())
    assert helpers.cli().main(["score"]) == 2
    assert "labeller b chunk 2 has no attempt" in capsys.readouterr().err
    assert fake.calls == 0 and not (repo / heldout.JUDGE_LOG).exists()


def _first_call() -> tuple[str, str]:
    return sorted(_needed())[0]


def _crashes(repo: Path) -> list[dict]:
    return heldout.read_crashes()


def test_score_records_a_crash_and_exits_3(repo, monkeypatch, capsys):
    fake = _use(monkeypatch, FakeProvider(garble={0}))
    assert helpers.cli().main(["score"]) == 3
    out = capsys.readouterr()
    assert "re-sample" in out.err
    run, batch = _first_call()
    crashes = _crashes(repo)
    assert len(crashes) == 1
    c = crashes[0]
    assert set(c) == {"run", "batch", "pair_ids", "judge_sha", "judge_model", "crashed_at", "error", "where",
                      "usage", "cost_usd", "tool_input", "backfilled"}
    assert (c["run"], c["batch"]) == (run, batch)
    assert c["pair_ids"] == sorted(r["pair_id"] for r in heldout.read_set() if (r["run"], r["batch"]) == (run, batch))
    assert c["judge_sha"] == json.loads((repo / heldout.FREEZE).read_text())["judge_sha"]
    assert c["judge_model"] == config.JUDGE and c["backfilled"] is False
    assert c["error"] == ("ValueError: score verdicts is a string that is not valid JSON: "
                          "Expecting ',' delimiter: line 1 column 82 (char 81)")
    assert re.fullmatch(r"rubric/judge\.py:\d+", c["where"])
    assert c["usage"]["input_tokens"] == 1000 and c["usage"]["output_tokens"] == 100
    assert c["cost_usd"] == round(provider.Usage(input_tokens=1000, output_tokens=100).cost(config.JUDGE), 6) > 0
    assert len(c["tool_input"]) == 1 and isinstance(c["tool_input"][0]["verdicts"], str)

    log = heldout.read_judge_log()
    assert (run, batch) not in {(r["run"], r["batch"]) for r in log}
    assert len(log) == len(_needed()) - 1 and fake.calls == len(_needed())
    result = json.loads(out.out)
    assert result["crashes"] == 1
    assert result["pending"] == [{"run": run, "batch": batch, "pair_ids": c["pair_ids"]}]


def test_score_resamples_a_crash_once(repo, monkeypatch):
    _use(monkeypatch, FakeProvider(garble={0}))
    assert helpers.cli().main(["score"]) == 3
    second = _use(monkeypatch, FakeProvider())
    assert helpers.cli().main(["score"]) == 0
    assert second.calls == 1 and len(_crashes(repo)) == 1
    log = heldout.read_judge_log()
    row = next(r for r in log if (r["run"], r["batch"]) == _first_call())
    assert "crashed" not in row and row["cost_usd"] > 0
    assert len(log) == len(_needed())
    heldout.check_crashes()

    third = _use(monkeypatch, FakeProvider())
    assert helpers.cli().main(["score"]) == 0 and third.calls == 0


def test_score_writes_the_crashed_row_after_a_second_crash(repo, monkeypatch):
    _use(monkeypatch, FakeProvider(garble={0}))
    assert helpers.cli().main(["score"]) == 3
    second = _use(monkeypatch, FakeProvider(garble={0}))
    assert helpers.cli().main(["score"]) == 0
    assert second.calls == 1 and len(_crashes(repo)) == 2
    run, batch = _first_call()
    row = next(r for r in heldout.read_judge_log() if (r["run"], r["batch"]) == (run, batch))
    pairs = sorted((r for r in heldout.read_set() if (r["run"], r["batch"]) == (run, batch)),
                   key=lambda r: r["pair_id"])
    assert row == {
        "run": run, "batch": batch, "judge_sha": _crashes(repo)[0]["judge_sha"], "judge_model": config.JUDGE,
        "scored_at": row["scored_at"], "usage": None, "cost_usd": 0.0, "crashed": True,
        "verdicts": [{"pair_id": p["pair_id"], "criterion": p["criterion"], "passed": False, "judge_error": True,
                      "reason": "the judge call crashed twice; counted as a judge error", "quotation": ""}
                     for p in pairs],
    }
    heldout.check_crashes()

    third = _use(monkeypatch, FakeProvider())
    assert helpers.cli().main(["score"]) == 0 and third.calls == 0


def test_score_never_calls_a_call_with_two_records(repo, monkeypatch):
    _use(monkeypatch, FakeProvider(garble={0}))
    assert helpers.cli().main(["score"]) == 3
    record = _crashes(repo)[0]
    with (repo / heldout.CRASHES).open("a") as f:
        f.write(json.dumps(record) + "\n")
    fake = _use(monkeypatch, FakeProvider())
    assert helpers.cli().main(["score"]) == 0
    assert fake.calls == 0
    row = next(r for r in heldout.read_judge_log() if (r["run"], r["batch"]) == _first_call())
    assert row["crashed"] is True and len(_crashes(repo)) == 2


def test_score_propagates_a_provider_exception_unrecorded(repo, monkeypatch):
    _use(monkeypatch, FakeProvider(fail_after=0))
    with pytest.raises(RuntimeError, match="overloaded"):
        heldout.score()
    assert not (repo / heldout.CRASHES).exists() and not (repo / heldout.JUDGE_LOG).exists()


class BrokenReply:
    usage = provider.Usage(input_tokens=1000, output_tokens=100)

    @property
    def tool_uses(self):
        raise ValueError("unreadable reply")


class BrokenReplyProvider(FakeProvider):
    def converse(self, **kwargs):
        self.calls += 1
        return BrokenReply()


def test_score_propagates_an_exception_from_a_callee_after_the_reply(repo, monkeypatch):
    fake = _use(monkeypatch, BrokenReplyProvider())
    with pytest.raises(ValueError, match="unreadable reply"):
        heldout.score()
    assert fake.calls == 1
    assert not (repo / heldout.CRASHES).exists() and not (repo / heldout.JUDGE_LOG).exists()


def test_score_propagates_an_exception_in_judge_before_its_reply(repo, monkeypatch):
    from rubric import judge as judge_mod

    monkeypatch.setattr(judge_mod, "BATCHES", [None])
    fake = _use(monkeypatch, FakeProvider())
    with pytest.raises(TypeError) as raised:
        heldout.score()
    innermost = raised.traceback[-1]
    assert innermost.name == "judge" and Path(innermost.path).resolve() == Path(judge_mod.__file__).resolve()
    assert "reply" not in innermost.locals
    assert fake.calls == 0
    assert not (repo / heldout.CRASHES).exists() and not (repo / heldout.JUDGE_LOG).exists()


def test_backfill_crash_writes_the_one_backfilled_record(repo):
    run, batch = _first_call()
    record = heldout.backfill_crash(run, batch, "AttributeError: x", "rubric/judge.py:354", "2030-01-01T00:00:00Z")
    assert _crashes(repo) == [record]
    assert record["backfilled"] is True
    assert record["usage"] is None and record["cost_usd"] is None and record["tool_input"] is None
    assert record["pair_ids"] == sorted(r["pair_id"] for r in heldout.read_set() if (r["run"], r["batch"]) == (run, batch))


def test_backfill_crash_refuses_a_call_with_a_record(repo, monkeypatch):
    _use(monkeypatch, FakeProvider(garble={0}))
    assert helpers.cli().main(["score"]) == 3
    run, batch = _first_call()
    with pytest.raises(heldout.Refused, match="already has a record"):
        heldout.backfill_crash(run, batch, "AttributeError: x", "rubric/judge.py:354", "2030-01-01T00:00:00Z")
    assert len(_crashes(repo)) == 1


def test_backfill_crash_refuses_a_call_with_a_row(repo, monkeypatch):
    _use(monkeypatch, FakeProvider())
    assert helpers.cli().main(["score"]) == 0
    run, batch = _first_call()
    with pytest.raises(heldout.Refused, match="already has a row"):
        heldout.backfill_crash(run, batch, "AttributeError: x", "rubric/judge.py:354", "2030-01-01T00:00:00Z")
    assert not (repo / heldout.CRASHES).exists()


def test_backfill_crash_refuses_a_second_backfill(repo):
    first, second = sorted(_needed())[:2]
    heldout.backfill_crash(*first, "AttributeError: x", "rubric/judge.py:354", "2030-01-01T00:00:00Z")
    with pytest.raises(heldout.Refused, match="already has a backfilled record"):
        heldout.backfill_crash(*second, "AttributeError: x", "rubric/judge.py:354", "2030-01-01T00:00:00Z")
    assert len(_crashes(repo)) == 1


# --- a crash record's usage is the reply's billed usage, or null ---------------------------------


def _frame(usage, reply_usage=None, has_usage=True):
    reply = types.SimpleNamespace(tool_uses=[provider.ToolUse(id="t", name="score", input={"verdicts": "[]"})])
    if has_usage:
        reply.usage = reply_usage
    local = {"reply": reply}
    if usage is not None:
        local["usage"] = usage
    return types.SimpleNamespace(f_locals=local)


def _record(frame):
    rows = heldout.read_set()[:1]
    return heldout.crash_record(rows[0]["run"], rows[0]["batch"], rows, "ab" * 32,
                                AttributeError("'str' object has no attribute 'get'"), frame, 354)


BILLED = provider.Usage(input_tokens=1000, output_tokens=100)


def test_crash_record_measures_usage_that_includes_the_reply(repo):
    record = _record(_frame(BILLED, BILLED))
    assert record["usage"] == BILLED.as_dict()
    assert record["cost_usd"] == round(BILLED.cost(config.JUDGE), 6) > 0


@pytest.mark.parametrize("frame", [
    _frame(provider.Usage(), BILLED),                          # crashed before the reply's usage was added
    _frame(None, BILLED),                                       # no usage in the frame at all
    _frame(BILLED, None),                                       # the reply carries no usage
    _frame(BILLED, has_usage=False),                            # the reply has no usage attribute
    _frame(provider.Usage(), provider.Usage()),                 # the provider reported no tokens
    _frame(BILLED, types.SimpleNamespace(input_tokens="1000")),  # not a token count
], ids=["stale", "no-frame-usage", "reply-usage-none", "no-reply-usage", "zero-tokens", "not-a-count"])
def test_crash_record_leaves_unmeasured_usage_null(repo, frame):
    record = _record(frame)
    assert record["usage"] is None and record["cost_usd"] is None
    assert record["tool_input"] == [{"verdicts": "[]"}]
    assert record["error"] == "AttributeError: 'str' object has no attribute 'get'"


def test_an_unmeasured_crash_counts_as_unmeasured(repo, monkeypatch):
    real = heldout.crash_record

    def stale(run, batch, rows, sha, exc, frame, line):
        frame = types.SimpleNamespace(f_locals={**frame.f_locals, "usage": provider.Usage()})
        return real(run, batch, rows, sha, exc, frame, line)

    monkeypatch.setattr(heldout, "crash_record", stale)
    _use(monkeypatch, FakeProvider(garble={0}))
    out = heldout.score()
    assert out["crashes"] == 1 and out["pending"]
    record = heldout.read_crashes()[0]
    assert record["usage"] is None and record["cost_usd"] is None and record["backfilled"] is False
    assert out["cost_usd"] == round(sum(r["cost_usd"] for r in heldout.read_judge_log()), 6)


# --- score --freeze 2 (AC-8, AC-15) ----------------------------------------------------------------


@pytest.fixture(scope="module")
def first_finished(tmp_path_factory):
    root = tmp_path_factory.mktemp("score-second") / "repo"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(heldout, "ROOT", root)
        mp.setattr(heldout, "JUDGE_ROOT", root)
        helpers.stage(root, labelled=True)
        helpers.finish_first(root)
    return root


@pytest.fixture
def second(first_finished, tmp_path, monkeypatch):
    """`first_finished` on `judge-verdicts-string` with the parse fix and the second freeze committed."""
    root = _copy(first_finished, tmp_path, monkeypatch)
    monkeypatch.setattr(heldout, "JUDGE_ROOT", root)
    helpers.stage_second(root, monkeypatch)
    monkeypatch.setattr(heldout, "utc_now", lambda: helpers.SCORED_AT_2)
    return root


def _first_files(root: Path) -> dict[str, bytes]:
    return {rel: (root / rel).read_bytes() for rel in (heldout.FREEZE, heldout.JUDGE_LOG, heldout.CRASHES,
                                                       heldout.AGREEMENT) if (root / rel).exists()}


def _score2(capsys) -> tuple[int, dict]:
    code = helpers.cli().main(["score", "--freeze", "2"])
    out = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    assert len(out) == 1
    return code, out[0]


def _rows2() -> list[dict]:
    return heldout.read_judge_log(heldout.SECOND)


def test_score_second_list_reply(second, monkeypatch, capsys):
    before = _first_files(second)
    fake = _use(monkeypatch, helpers.Fake("list"))
    code, out = _score2(capsys)
    assert code == 0
    rows = _rows2()
    sha = heldout.frozen(heldout.SECOND)["judge_sha"]
    assert {(r["run"], r["batch"]) for r in rows} == _needed() and len(rows) == len(_needed())
    for r in rows:
        assert set(r) == {"run", "batch", "judge_sha", "judge_model", "scored_at", "usage", "cost_usd", "verdicts",
                          "tool_input"}
        assert r["judge_sha"] == sha != heldout.frozen()["judge_sha"]
        assert [heldout.verdicts_shape(x) for x in r["tool_input"]] == ["list"]
        assert all(v["passed"] is True and v["judge_error"] is False for v in r["verdicts"])
    assert out["provider_calls"] == fake.calls == len(rows) and out["provider_errors"] == 0
    assert _first_files(second) == before
    assert not (second / heldout.CRASHES_2).exists()


def test_score_second_string_reply(second, monkeypatch, capsys):
    _use(monkeypatch, helpers.Fake("string"))
    assert _score2(capsys)[0] == 0
    for r in _rows2():
        assert [heldout.verdicts_shape(x) for x in r["tool_input"]] == ["string"]
        assert all(v["passed"] is True and v["judge_error"] is False for v in r["verdicts"])
        read = heldout.reread_verdicts(r["tool_input"], r["batch"])
        assert all(read[v["criterion"]] == {"passed": v["passed"], "judge_error": v["judge_error"]} for v in r["verdicts"])


def test_score_second_text_only_reply(second, monkeypatch, capsys):
    _use(monkeypatch, helpers.Fake("text"))
    assert _score2(capsys)[0] == 0
    for r in _rows2():
        assert r["tool_input"] == []
        assert all(v["passed"] is False and v["judge_error"] is True and v["reason"] == heldout.NO_VERDICT
                   for v in r["verdicts"])


def test_score_second_malformed_string_crashes_then_resamples(second, monkeypatch, capsys):
    n = len(_needed())
    fake = _use(monkeypatch, helpers.Fake("list", sends={1: "garbled", n + 1: "garbled"}))
    code, out = _score2(capsys)
    assert code == 3 and len(out["pending"]) == 1 and out["provider_calls"] == n
    records = heldout.read_crashes(heldout.SECOND)
    assert len(records) == 1 and records[0]["backfilled"] is False
    assert [heldout.verdicts_shape(x) for x in records[0]["tool_input"]] == ["bad_string"]
    assert records[0]["error"].startswith("ValueError: score verdicts is a string that is not valid JSON: ")
    code, out = _score2(capsys)
    assert code == 0 and out["provider_calls"] == 1 and fake.calls == n + 1
    records = heldout.read_crashes(heldout.SECOND)
    assert len(records) == 2
    key = (records[0]["run"], records[0]["batch"])
    row = next(r for r in _rows2() if (r["run"], r["batch"]) == key)
    assert row["crashed"] is True and row["tool_input"] is None
    assert all(r["tool_input"] is not None for r in _rows2() if r is not row and not r.get("crashed"))
    assert heldout.check_crashes(heldout.SECOND) is None


def test_score_second_crashed_row_without_a_call(second, monkeypatch, capsys):
    fake = _use(monkeypatch, helpers.Fake("list"))
    run, batch = sorted(_needed())[0]
    pairs = [r for r in heldout.read_set() if (r["run"], r["batch"]) == (run, batch)]
    sha = heldout.frozen(heldout.SECOND)["judge_sha"]
    record = {"run": run, "batch": batch, "pair_ids": sorted(p["pair_id"] for p in pairs), "judge_sha": sha,
              "judge_model": config.JUDGE, "crashed_at": helpers.SCORED_AT_2, "error": "ValueError: x",
              "where": "rubric/judge.py:1", "usage": None, "cost_usd": None, "tool_input": None, "backfilled": False}
    (second / heldout.CRASHES_2).write_text(json.dumps(record) + "\n" + json.dumps(record) + "\n")
    code, out = _score2(capsys)
    assert code == 0
    assert out["provider_calls"] == fake.calls == len(_needed()) - 1
    row = next(r for r in _rows2() if (r["run"], r["batch"]) == (run, batch))
    assert row["crashed"] is True and row["tool_input"] is None


def test_score_second_crash_restores_the_profiler(second, monkeypatch, capsys):
    _use(monkeypatch, helpers.Fake("list", sends={1: "garbled"}))

    def mine(frame, event, arg):
        return None

    sys.setprofile(mine)
    try:
        code, _ = _score2(capsys)
        assert sys.getprofile() is mine
    finally:
        sys.setprofile(None)
    assert code == 3 and len(heldout.read_crashes(heldout.SECOND)) == 1


def test_score_second_normal_call_leaves_the_profiler_and_provider(second, monkeypatch, capsys):
    fake = helpers.Fake("list")
    get = lambda name=None: fake  # noqa: E731
    monkeypatch.setattr(provider, "get", get)
    before = sys.getprofile()
    assert _score2(capsys)[0] == 0
    assert sys.getprofile() is before
    assert provider.get is get


def test_score_provider_error_line(second, monkeypatch, capsys):
    n = 3
    fake = _use(monkeypatch, helpers.Fake("list", fail_after=n))
    before = sys.getprofile()
    with pytest.raises(RuntimeError, match="the provider failed"):
        helpers.cli().main(["score", "--freeze", "2"])
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    assert lines == [{"provider_calls": n + 1, "provider_errors": 1}]
    assert fake.calls == n + 1 and len(_rows2()) == n
    assert sys.getprofile() is before


@pytest.mark.parametrize("argv", [["score"], ["score", "--freeze", "1"]])
def test_score_first_freeze_closed(second, monkeypatch, capsys, argv):
    before = _first_files(second)
    monkeypatch.setattr(provider, "get", lambda name=None: pytest.fail("a provider was constructed"))
    assert helpers.cli().main(argv) == 2
    err = capsys.readouterr().err
    assert err == ("refused: the first freeze (heldout-freeze.json, b0ad73508a41) is closed: heldout-freeze-2.json "
                   "exists; score with --freeze 2\n")
    assert _first_files(second) == before


def _refuses2(capsys, match: str) -> None:
    assert helpers.cli().main(["score", "--freeze", "2"]) == 2
    assert match in capsys.readouterr().err
    assert not (heldout.path(heldout.JUDGE_LOG_2)).exists()


def test_score_second_refuses_without_the_second_freeze(first_finished, tmp_path, monkeypatch, capsys):
    root = _copy(first_finished, tmp_path, monkeypatch)
    monkeypatch.setattr(heldout, "JUDGE_ROOT", root)
    helpers.stage_second(root, monkeypatch, freeze=False)
    monkeypatch.setattr(provider, "get", lambda name=None: pytest.fail("a provider was constructed"))
    _refuses2(capsys, "heldout-freeze-2.json does not exist")


def test_score_second_refuses_an_uncommitted_freeze_file(second, monkeypatch, capsys):
    monkeypatch.setattr(provider, "get", lambda name=None: pytest.fail("a provider was constructed"))
    target = second / heldout.FREEZE_2
    target.write_text(target.read_text().replace('"freeze": 2', '"freeze": 2 ', 1))
    _refuses2(capsys, "is not committed as it stands")


def test_score_second_refuses_a_moved_judge(second, monkeypatch, capsys):
    monkeypatch.setattr(provider, "get", lambda name=None: pytest.fail("a provider was constructed"))
    monkeypatch.setattr(heldout, "judge_sha", lambda: "f" * 64)
    _refuses2(capsys, "differs from frozen")


def test_score_second_refuses_unfinished_labels(second, monkeypatch, capsys):
    monkeypatch.setattr(provider, "get", lambda name=None: pytest.fail("a provider was constructed"))

    def unfinished():
        raise heldout.CheckFailed("labels: chunk 1 has no audit")

    monkeypatch.setattr(heldout, "check_labels", unfinished)
    _refuses2(capsys, "the labels are not finished")


def test_backfill_crash_refuses_the_second_freeze(second):
    run, batch = sorted(_needed())[0]
    with pytest.raises(heldout.Refused, match="is closed: heldout-freeze-2.json exists"):
        heldout.backfill_crash(run, batch, "ValueError: x", "rubric/judge.py:1", helpers.SCORED_AT_2)
    assert not (second / heldout.CRASHES_2).exists()
