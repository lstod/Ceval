"""Runs and sweep logs carry a UTC wall-clock time (AC-8)."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from eval import runner as runner_mod
from eval.provider import Reply
from eval.runner import RunResult, Runner

ROOT = Path(__file__).resolve().parents[1]


def _utc(text: str) -> datetime:
    when = datetime.fromisoformat(text)
    assert when.tzinfo is not None and when.utcoffset() == timedelta(0), text
    return when


class _Client:
    def __init__(self, *_args):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False


class _Bridge:
    def specs(self, names):
        return [{"name": n, "description": "", "input_schema": {"type": "object"}} for n in names]


class _Provider:
    name = "stub"

    def converse(self, **_kwargs):
        return Reply(text="nothing to do")


def test_ac8_run_result_has_started_at(monkeypatch, tmp_path):
    """AC-8: Runner.run() stamps started_at in UTC as it starts, and as_dict() emits it."""
    async def _open(_client):
        return _Bridge()

    monkeypatch.setattr(runner_mod, "Client", _Client)
    monkeypatch.setattr(runner_mod.ToolBridge, "open", _open)
    monkeypatch.setenv("BIZDATA_ARCHIVE_BACKEND", "local")
    monkeypatch.setenv("BIZDATA_ARCHIVE_DIR", str(tmp_path / "archive"))

    before = datetime.now().astimezone()
    result = asyncio.run(Runner(_Provider(), seed=9001, mode="triage", workdir=tmp_path).run())
    after = datetime.now().astimezone()

    started = _utc(result.as_dict()["started_at"])
    assert before <= started <= after
    assert result.stopped == "model ended its turn"


def test_ac8_as_dict_carries_started_at():
    """AC-8: the field is part of run.json, not just of the in-memory result."""
    row = RunResult(seed=1, variant="v", mode="triage", model="m", provider="p", started_at="x")
    assert row.as_dict()["started_at"] == "x"


def test_ac8_sweep_prints_started_first(monkeypatch, capsys):
    """AC-8: the first line sweep.py prints is `sweep started <ISO UTC>`."""
    spec = importlib.util.spec_from_file_location("_sweep", ROOT / "scripts" / "sweep.py")
    sweep = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sweep)

    def _reseed(*_args, **_kwargs):
        raise RuntimeError("no database in tests")

    monkeypatch.setattr(sweep, "reseed", _reseed)
    monkeypatch.setattr(sys, "argv", ["sweep.py", "--mode", "triage", "--seeds", "9001"])
    with pytest.raises(RuntimeError, match="no database in tests"):
        sweep.main()

    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("sweep started ")
    _utc(lines[0].split()[2])
    assert "run(s): 1 seed(s) x 2 variant(s)" in lines[1]
