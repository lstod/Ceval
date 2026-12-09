"""`judge()` reads a `score` reply's `verdicts` as a list, or as a string that decodes to a list of
objects matching the tool's item schema; anything else raises in judge()'s own frame (AC-1 to AC-3).

A list reply is read exactly as at the first freeze: `test_list_identical_*` runs that commit's
`judge()` beside today's on the same replies.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib.util
import json
import subprocess
import sys

import pytest

from eval import config, provider
from rubric import judge as judge_mod
from rubric.deterministic import Run
from rubric.validation import heldout

FIRST_FREEZE_COMMIT = "31fadc360710fe8f68a975d943ffb20921d91c50"
RUN = config.CEVAL_ROOT / "runs" / "baseline" / "deep" / "fanout" / "sonnet-4-5" / "9001"
BATCH = "triage"
CRITERIA = [cid for cid, _ in dict(judge_mod.BATCHES)[BATCH]]
CRASHES = config.CEVAL_ROOT / "rubric" / "validation" / "heldout-judge-crashes.jsonl"

NOT_JSON = "score verdicts is a string that is not valid JSON: "
NOT_OBJECTS = "score verdicts is not a list of objects"
NOT_SCHEMA = "score verdicts string has an item that does not match the score tool schema"


def item(cid: str, passed=True, **changes) -> dict:
    return {"criterion": cid, "passed": passed, "reason": "r", "quotation": "q", **changes}


def without(d: dict, key: str) -> dict:
    return {k: v for k, v in d.items() if k != key}


VALID = [item(c, i % 2 == 0) for i, c in enumerate(CRITERIA)]


def h025() -> str:
    """The `verdicts` string of h-025's second crash, as captured; its first reply was never captured."""
    records = [json.loads(line) for line in CRASHES.read_text().splitlines() if line.strip()]
    return records[1]["tool_input"][0]["verdicts"]


# (tool input, expected exception as (type, message), or None when judge() reads it).
LISTS = {
    "valid_list": ({"verdicts": VALID}, None),
    "empty_list": ({"verdicts": []}, None),
    "missing_key": ({}, None),
    "unknown_criterion": ({"verdicts": [item("judge.not_a_criterion"), VALID[1]]}, None),
    "missing_fields": ({"verdicts": [{"criterion": CRITERIA[0]}, {"passed": True}]}, None),
    "non_dict_item": ({"verdicts": [1, VALID[0]]}, ("AttributeError", "'int' object has no attribute 'get'")),
}
STRINGS = {
    "string": ({"verdicts": json.dumps(VALID)}, None),
    "h025": ({"verdicts": None}, ("ValueError", NOT_JSON + "Expecting ',' delimiter: line 1 column 284 (char 283)")),
    "json_object": ({"verdicts": json.dumps({"criterion": "x"})}, ("ValueError", NOT_OBJECTS)),
    "json_number": ({"verdicts": "42"}, ("ValueError", NOT_OBJECTS)),
    "json_null": ({"verdicts": "null"}, ("ValueError", NOT_OBJECTS)),
    "json_string": ({"verdicts": '"x"'}, ("ValueError", NOT_OBJECTS)),
    "non_object_item": ({"verdicts": "[1, {}]"}, ("ValueError", NOT_OBJECTS)),
    "passed_string": ({"verdicts": json.dumps([item(CRITERIA[0], "false")])}, ("ValueError", NOT_SCHEMA)),
    "passed_zero": ({"verdicts": json.dumps([item(CRITERIA[0], 0)])}, ("ValueError", NOT_SCHEMA)),
    "passed_missing": ({"verdicts": json.dumps([without(item(CRITERIA[0]), "passed")])}, ("ValueError", NOT_SCHEMA)),
    "criterion_not_string": ({"verdicts": json.dumps([item(7)])}, ("ValueError", NOT_SCHEMA)),
    "reason_not_string": ({"verdicts": json.dumps([item(CRITERIA[0], reason=5)])}, ("ValueError", NOT_SCHEMA)),
    "quotation_missing": ({"verdicts": json.dumps([without(item(CRITERIA[0]), "quotation")])}, ("ValueError", NOT_SCHEMA)),
}
OTHERS = {
    "raw_dict": ({"verdicts": {}}, ("ValueError", NOT_OBJECTS)),
    "raw_number": ({"verdicts": 42}, ("ValueError", NOT_OBJECTS)),
    "raw_bool": ({"verdicts": True}, ("ValueError", NOT_OBJECTS)),
    "raw_null": ({"verdicts": None}, ("ValueError", NOT_OBJECTS)),
    "passed_string_in_a_list": ({"verdicts": [item(CRITERIA[0], "false")]}, None),
}
CASES = {**LISTS, **STRINGS, **OTHERS}


def tool_input(name: str) -> dict:
    return {"verdicts": h025()} if name == "h025" else CASES[name][0]


class ReplyProvider:
    """One reply per call, with one `score` tool use per input given."""

    name = "fake"

    def __init__(self, inputs):
        self.inputs = inputs
        self.calls = 0

    def converse(self, **_kwargs):
        self.calls += 1
        uses = [provider.ToolUse(id=f"t{i}", name="score", input=x) for i, x in enumerate(self.inputs)]
        return provider.Reply(text="", tool_uses=uses, usage=provider.Usage(input_tokens=1000, output_tokens=100))


def run_judge(monkeypatch, inputs, module=judge_mod):
    fake = ReplyProvider(inputs)
    monkeypatch.setattr(provider, "get", lambda name=None: fake)
    out = module.judge(Run(RUN), batches=[BATCH])
    assert fake.calls == 1
    return out


def outcome(monkeypatch, inputs, module=judge_mod):
    """`(verdicts as tuples, usage, model)`, or `(type, message)` of what judge() raised."""
    try:
        verdicts, usage, model = run_judge(monkeypatch, inputs, module)
    except Exception as exc:  # noqa: BLE001
        return (type(exc).__name__, str(exc))
    return ([dataclasses.astuple(v) for v in verdicts], usage, model)


def statement_lines(source: str) -> range:
    """The lines of the `for use in reply.tool_uses:` statement inside `judge()`."""
    fn = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "judge")
    loop = next(n for n in ast.walk(fn) if isinstance(n, ast.For) and ast.unparse(n.iter) == "reply.tool_uses")
    return range(loop.lineno, loop.end_lineno + 1)


STATEMENT = statement_lines((config.CEVAL_ROOT / "rubric" / "judge.py").read_text())


@pytest.fixture(scope="module")
def first_judge(tmp_path_factory):
    """`rubric/judge.py` as committed at the first freeze, loaded as a module of its own."""
    source = subprocess.run(["git", "show", f"{FIRST_FREEZE_COMMIT}:rubric/judge.py"], cwd=config.CEVAL_ROOT,
                            capture_output=True, check=True).stdout
    target = tmp_path_factory.mktemp("first-judge") / "judge_at_first_freeze.py"
    target.write_bytes(source)
    name = "_judge_at_first_freeze"
    spec = importlib.util.spec_from_file_location(name, target)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        del sys.modules[name]
    return module


def by_criterion(verdicts) -> dict:
    return {v.criterion: v for v in verdicts}


# --- AC-1: what is read ------------------------------------------------------------------------


def test_a_well_formed_string_reads_as_the_list(monkeypatch):
    listed = outcome(monkeypatch, [{"verdicts": VALID}])
    assert outcome(monkeypatch, [{"verdicts": json.dumps(VALID)}]) == listed
    verdicts = by_criterion(run_judge(monkeypatch, [{"verdicts": json.dumps(VALID)}])[0])
    assert {c: verdicts[c].passed for c in CRITERIA} == {x["criterion"]: x["passed"] for x in VALID}
    assert not any(v.reason == heldout.NO_VERDICT for v in verdicts.values())


def test_a_missing_key_gives_the_no_verdict_sentinel(monkeypatch):
    verdicts = run_judge(monkeypatch, [{}])[0]
    assert sorted(v.criterion for v in verdicts) == sorted(CRITERIA)
    assert all(v.passed is False and v.reason == heldout.NO_VERDICT for v in verdicts)


def test_a_string_and_a_list_in_one_reply_are_both_read(monkeypatch):
    half = len(VALID) // 2
    verdicts = by_criterion(run_judge(monkeypatch, [{"verdicts": VALID[:half]},
                                                    {"verdicts": json.dumps(VALID[half:])}])[0])
    assert {c: verdicts[c].passed for c in CRITERIA} == {x["criterion"]: x["passed"] for x in VALID}


def test_a_passed_string_in_a_list_still_reads_as_a_pass(monkeypatch):
    verdicts = by_criterion(run_judge(monkeypatch, [{"verdicts": [item(CRITERIA[0], "false")]}])[0])
    assert verdicts[CRITERIA[0]].passed is True


# --- AC-1, AC-3: what raises, from judge()'s own frame ------------------------------------------


def test_h025_string_is_the_captured_one():
    assert len(h025()) == 1365
    with pytest.raises(ValueError):
        json.loads(h025())


@pytest.mark.parametrize("name", [n for n, (_, raised) in CASES.items() if raised])
def test_raises_inside_the_reply_reading_statement(monkeypatch, name):
    kind, message = CASES[name][1]
    with pytest.raises(Exception) as raised:
        run_judge(monkeypatch, [tool_input(name)])
    assert (type(raised.value).__name__, str(raised.value)) == (kind, message)
    crash = heldout.judge_crash(raised.value)
    assert crash is not None, "judge_crash does not recognise the raise"
    frame, line = crash
    assert line in STATEMENT
    assert "reply" in frame.f_locals


def test_h025_string_raises_with_the_decoder_message(monkeypatch):
    with pytest.raises(ValueError) as raised:
        run_judge(monkeypatch, [{"verdicts": h025()}])
    assert str(raised.value) == NOT_JSON + "Expecting ',' delimiter: line 1 column 284 (char 283)"
    assert heldout.judge_crash(raised.value)[1] in STATEMENT


# --- AC-2: list replies are byte-identical to the first freeze ----------------------------------


def test_first_judge_is_the_frozen_bytes(first_judge):
    assert first_judge.judge is not judge_mod.judge
    source = subprocess.run(["git", "show", f"{FIRST_FREEZE_COMMIT}:rubric/judge.py"], cwd=config.CEVAL_ROOT,
                            capture_output=True, check=True).stdout
    assert heldout.sha256_bytes(source) == "9cfe41a00ce3f6022c1165cc3fd3f25e0ba4291d908df55f478668431114c02d"


@pytest.mark.parametrize("name", list(LISTS))
def test_list_identical_to_the_first_freeze(monkeypatch, first_judge, name):
    now = outcome(monkeypatch, [tool_input(name)])
    then = outcome(monkeypatch, [tool_input(name)], first_judge)
    assert now == then
    assert (now[0] in ("AttributeError",)) == bool(LISTS[name][1])


def test_list_identical_with_a_passed_string(monkeypatch, first_judge):
    inputs = [{"verdicts": [item(CRITERIA[0], "false")]}]
    assert outcome(monkeypatch, inputs) == outcome(monkeypatch, inputs, first_judge)


# --- AC-3: heldout's re-read of a stored reply agrees with judge() -------------------------------

SHAPES = {
    "valid_list": "list", "empty_list": "list", "missing_key": "missing", "unknown_criterion": "list",
    "missing_fields": "list", "non_dict_item": "list",
    "string": "string", "h025": "bad_string", "json_object": "bad_string", "json_number": "bad_string",
    "json_null": "bad_string", "json_string": "bad_string", "non_object_item": "bad_string",
    "passed_string": "bad_string", "passed_zero": "bad_string", "passed_missing": "bad_string",
    "criterion_not_string": "bad_string", "reason_not_string": "bad_string", "quotation_missing": "bad_string",
    "raw_dict": "other", "raw_number": "other", "raw_bool": "other", "raw_null": "other",
    "passed_string_in_a_list": "list",
}
# Inputs beyond the AC-2 and AC-3 cases: a duplicated criterion (the last item wins), as a list and
# as a string, and a reply with no `score` tool use at all.
REREAD_EXTRA = {
    "duplicate_in_a_list": [{"verdicts": [item(CRITERIA[0], True), item(CRITERIA[0], False)]}],
    "duplicate_in_a_string": [{"verdicts": json.dumps([item(CRITERIA[0], False), item(CRITERIA[0], True)])}],
    "duplicate_across_uses": [{"verdicts": [item(CRITERIA[0], True)]}, {"verdicts": json.dumps([item(CRITERIA[0], False)])}],
    "no_score_tool_use": [],
}


def test_verdicts_shape_names_every_case():
    assert set(SHAPES) == set(CASES)


@pytest.mark.parametrize("name", list(CASES))
def test_verdicts_shape_agrees_with_judge(monkeypatch, name):
    value = tool_input(name)
    shape = heldout.verdicts_shape(value)
    assert shape == SHAPES[name]
    raises = shape in ("bad_string", "other") or (
        shape == "list" and not all(isinstance(x, dict) for x in value["verdicts"]))
    assert isinstance(outcome(monkeypatch, [value])[0], str) is raises


def _judged(monkeypatch, inputs) -> dict | None:
    """judge()'s `passed` and `judge_error` per criterion as `score` writes them, or None if it raised."""
    try:
        verdicts = run_judge(monkeypatch, inputs)[0]
    except Exception:  # noqa: BLE001
        return None
    return {c: {"passed": v.passed, "judge_error": v.reason == heldout.NO_VERDICT}
            for c, v in by_criterion(verdicts).items()}


@pytest.mark.parametrize("inputs", [[tool_input(n)] for n in CASES] + list(REREAD_EXTRA.values()),
                         ids=list(CASES) + list(REREAD_EXTRA))
def test_reread_verdicts_agrees_with_judge(monkeypatch, inputs):
    judged = _judged(monkeypatch, inputs)
    if judged is None:
        with pytest.raises(ValueError):
            heldout.reread_verdicts(inputs, BATCH)
    else:
        assert heldout.reread_verdicts(inputs, BATCH) == judged
        assert sorted(judged) == sorted(CRITERIA)


def test_reread_verdicts_last_item_wins(monkeypatch):
    read = heldout.reread_verdicts(REREAD_EXTRA["duplicate_in_a_list"], BATCH)
    assert read[CRITERIA[0]] == {"passed": False, "judge_error": False}


def test_reread_verdicts_no_score_tool_use_is_all_sentinels():
    assert heldout.reread_verdicts([], BATCH) == {c: {"passed": False, "judge_error": True} for c in sorted(CRITERIA)}
