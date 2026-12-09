"""No held-out test lost coverage since `26e3870` (AC-24).

Every test function in `tests/test_heldout_*.py` at `26e3870` must still exist, and keep at least
as many `assert` statements plus `pytest.raises` contexts. A function whose source changed at all
is listed in `tests/fixtures/heldout/changed_tests.txt` with a reason, so a change is a recorded
decision rather than drift; a listed function whose count drops must name the test that now
holds the assertion it lost (`replaced by <file>::<function>`), and a listed function that did not
change fails, so the list cannot go stale.
"""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

import pytest

from eval import config

BASE = "26e3870"
LISTED = Path(__file__).resolve().parent / "fixtures" / "heldout" / "changed_tests.txt"
TEST_FILE = re.compile(r"tests/test_heldout_[^/]+\.py")
REPLACED_BY = re.compile(r"replaced by (tests/test_[^/\s]+\.py::test_\w+)")


def _is_raises(expr: ast.expr) -> bool:
    return isinstance(expr, ast.Call) and ast.unparse(expr.func) == "pytest.raises"


def count(fn: ast.AST) -> int:
    """`assert` statements plus `pytest.raises` contexts anywhere in `fn`."""
    n = 0
    for node in ast.walk(fn):
        if isinstance(node, ast.Assert):
            n += 1
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            n += sum(_is_raises(item.context_expr) for item in node.items)
    return n


def functions(source: str) -> dict[str, ast.FunctionDef]:
    """Each top-level `test_*` function by name."""
    return {n.name: n for n in ast.parse(source).body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test_")}


def read_listed(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        node, _, reason = line.partition(" ")
        out[node] = reason.strip()
    return out


def problems(before: dict[str, str], after: dict[str, str], listed: dict[str, str]) -> list[str]:
    """Every violation, given each file's source at the base and now, and the listed changes."""
    out: list[str] = []
    now_ids = {f"{rel}::{name}" for rel, src in after.items() for name in functions(src)}
    known: set[str] = set()
    for rel, src in sorted(before.items()):
        then = functions(src)
        now = functions(after[rel]) if rel in after else {}
        for name, fn in then.items():
            node = f"{rel}::{name}"
            known.add(node)
            if name not in now:
                out.append(f"{node} is missing")
                continue
            changed = ast.dump(fn) != ast.dump(now[name])
            if node in listed and not changed:
                out.append(f"{node} is listed but unchanged")
            elif changed and node not in listed:
                out.append(f"{node} changed and is not listed")
            if count(now[name]) < count(fn):
                if node not in listed:
                    out.append(f"{node} lost assertions ({count(fn)} to {count(now[name])}) and is not listed")
                else:
                    m = REPLACED_BY.search(listed[node])
                    if not m or m[1] not in now_ids:
                        out.append(f"{node} lost assertions and its reason names no replacement test")
    for node, reason in sorted(listed.items()):
        if node not in known:
            out.append(f"{node} is listed but was not a test at the base")
        if not reason:
            out.append(f"{node} is listed with no reason")
    return out


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=config.CEVAL_ROOT, capture_output=True, text=True, check=True).stdout


def test_no_heldout_test_lost_coverage():
    rels = [p for p in _git("ls-tree", "-r", "--name-only", BASE, "tests/").split() if TEST_FILE.fullmatch(p)]
    assert rels, f"no tests/test_heldout_*.py at {BASE}"
    before = {rel: _git("show", f"{BASE}:{rel}") for rel in rels}
    after = {rel: (config.CEVAL_ROOT / rel).read_text() for rel in rels if (config.CEVAL_ROOT / rel).exists()}
    found = problems(before, after, read_listed(LISTED.read_text()))
    assert found == [], "\n".join(found)


def test_the_list_holds_one_line_per_function():
    lines = [line for line in LISTED.read_text().splitlines() if line.strip()]
    assert len(lines) == len(read_listed(LISTED.read_text()))
    assert all(re.fullmatch(r"tests/test_heldout_[^/]+\.py::test_\w+ \S.*", line) for line in lines)


# --- the guard itself, on synthetic sources -----------------------------------------------------

BEFORE = '''
import pytest

def test_a():
    assert 1
    assert 2

def test_b():
    with pytest.raises(ValueError):
        int("x")
    assert True

def helper():
    assert 0
'''


def _check(after: str, listed: dict[str, str] | None = None, before: str = BEFORE) -> list[str]:
    return problems({"tests/test_heldout_x.py": before}, {"tests/test_heldout_x.py": after}, listed or {})


def test_guard_counts_asserts_and_raises():
    fns = functions(BEFORE)
    assert set(fns) == {"test_a", "test_b"}
    assert count(fns["test_a"]) == 2 and count(fns["test_b"]) == 2


def test_guard_passes_an_unchanged_file():
    assert _check(BEFORE) == []


def test_guard_passes_an_added_test_and_a_changed_helper():
    assert _check(BEFORE.replace("assert 0", "assert 1") + "\ndef test_c():\n    assert 3\n") == []


def test_guard_fails_a_missing_function():
    assert _check(BEFORE.replace("def test_a", "def test_renamed")) == ["tests/test_heldout_x.py::test_a is missing"]


def test_guard_fails_an_unlisted_drop():
    found = _check(BEFORE.replace("    assert 2\n", ""))
    assert "tests/test_heldout_x.py::test_a lost assertions (2 to 1) and is not listed" in found


def test_guard_fails_a_dropped_raises():
    after = BEFORE.replace('    with pytest.raises(ValueError):\n        int("x")\n', '    int("1")\n')
    assert "tests/test_heldout_x.py::test_b lost assertions (2 to 1) and is not listed" in _check(after)


def test_guard_fails_an_unlisted_change_that_keeps_the_count():
    assert _check(BEFORE.replace("assert 2", "assert 3")) == ["tests/test_heldout_x.py::test_a changed and is not listed"]


def test_guard_fails_a_listed_drop_without_its_replacement():
    after = BEFORE.replace("    assert 2\n", "")
    found = _check(after, {"tests/test_heldout_x.py::test_a": "moved elsewhere"})
    assert found == ["tests/test_heldout_x.py::test_a lost assertions and its reason names no replacement test"]
    found = _check(after, {"tests/test_heldout_x.py::test_a": "replaced by tests/test_heldout_x.py::test_gone"})
    assert found == ["tests/test_heldout_x.py::test_a lost assertions and its reason names no replacement test"]


def test_guard_passes_a_listed_drop_naming_its_replacement():
    after = BEFORE.replace("    assert 2\n", "") + "\ndef test_c():\n    assert 2\n"
    assert _check(after, {"tests/test_heldout_x.py::test_a": "replaced by tests/test_heldout_x.py::test_c"}) == []


def test_guard_fails_a_listed_function_that_is_unchanged():
    assert _check(BEFORE, {"tests/test_heldout_x.py::test_a": "x"}) == [
        "tests/test_heldout_x.py::test_a is listed but unchanged"]


def test_guard_fails_a_stale_or_empty_entry():
    found = _check(BEFORE, {"tests/test_heldout_x.py::test_z": "x"})
    assert "tests/test_heldout_x.py::test_z is listed but was not a test at the base" in found
    after = BEFORE.replace("assert 2", "assert 3")
    assert "tests/test_heldout_x.py::test_a is listed with no reason" in _check(after, {"tests/test_heldout_x.py::test_a": ""})


@pytest.mark.parametrize("line, ok", [
    ("tests/test_heldout_score.py::test_x a reason", True),
    ("tests/test_heldout_score.py::test_x", False),
    ("tests/other.py::test_x a reason", False),
])
def test_guard_list_line_shape(line, ok):
    assert bool(re.fullmatch(r"tests/test_heldout_[^/]+\.py::test_\w+ \S.*", line)) is ok
