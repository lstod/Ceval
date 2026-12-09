"""Model ids, prices, slugs and aliases: what a run is stored under and what it costs."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from eval import config, provider
from eval.provider import Usage

ROOT = Path(__file__).resolve().parents[1]

SONNET_4_5_ANTHROPIC = "claude-sonnet-4-5-20250929"
HAIKU_4_5_ANTHROPIC = "claude-haiku-4-5-20251001"


def test_constants():
    assert config.HAIKU == "us.anthropic.claude-haiku-4-5-20251001-v1:0"
    assert config.SONNET_4_5 == "us.anthropic.claude-sonnet-4-5-20250929-v1:0"
    assert config.SONNET_5_5 == "claude-sonnet-5-5"
    assert config.RUNNER == config.JUDGE == config.SONNET_5_5
    assert config.GATE_RUNNER == config.LEG_MODEL == config.HAIKU
    assert not hasattr(config, "SONNET")


def test_prices():
    assert config.PRICING["claude-sonnet-5-5"] == {
        "input": 2.00, "output": 10.00, "cache_read": 0.10, "cache_write": 2.50,
    }
    assert config.PRICING[config.HAIKU] == {
        "input": 1.00, "output": 5.00, "cache_read": 0.10, "cache_write": 1.25,
    }
    assert config.PRICING[config.SONNET_4_5] == {
        "input": 3.00, "output": 15.00, "cache_read": 0.30, "cache_write": 3.75,
    }
    assert len(config.PRICING) == 3


@pytest.mark.parametrize(
    ("model", "usd"),
    [
        ("claude-sonnet-5-5", 14.60),
        (config.SONNET_4_5, 22.05),
        (SONNET_4_5_ANTHROPIC, 22.05),
        (config.HAIKU, 7.35),
        (HAIKU_4_5_ANTHROPIC, 7.35),
    ],
)
def test_million_of_each_costs(model, usd):
    assert Usage(1_000_000, 1_000_000, 1_000_000, 1_000_000).cost(model) == pytest.approx(usd)


def test_every_configured_model_is_priced():
    for model in (config.RUNNER, config.JUDGE, config.LEG_MODEL, config.GATE_RUNNER):
        assert config.price(model)


def test_anthropic_ids_unchanged():
    assert provider.ANTHROPIC_IDS == {
        config.HAIKU: HAIKU_4_5_ANTHROPIC,
        config.SONNET_4_5: SONNET_4_5_ANTHROPIC,
    }


def test_bedrock_id_passthrough():
    assert provider._bedrock_id("claude-sonnet-5-5") == "claude-sonnet-5-5"


def test_priced_id_mirrors_bedrock_id():
    for model in [*config.PRICING, *provider.ANTHROPIC_IDS.values()]:
        assert config._priced_id(model) == provider._bedrock_id(model)


@pytest.mark.parametrize(
    ("model", "slug"),
    [
        ("us.anthropic.claude-sonnet-4-5-20250929-v1:0", "sonnet-4-5"),
        ("claude-sonnet-4-5-20250929", "sonnet-4-5"),
        ("us.anthropic.claude-haiku-4-5-20251001-v1:0", "haiku-4-5"),
        ("claude-haiku-4-5-20251001", "haiku-4-5"),
        ("claude-sonnet-5-5", "sonnet-5-5"),
        ("claude-opus-4-20250514", "opus-4"),
        ("none (deterministic)", "none"),
        ("", "none"),
    ],
)
def test_model_slug(model, slug):
    assert config.model_slug(model) == slug


def test_model_slug_refuses_what_it_cannot_read():
    with pytest.raises(ValueError, match="cannot derive a run-directory slug"):
        config.model_slug("gpt-4o")


def test_aliases():
    assert config.MODEL_ALIASES == {
        "haiku": config.HAIKU,
        "sonnet": config.SONNET_5_5,
        "haiku-4-5": config.HAIKU,
        "sonnet-4-5": config.SONNET_4_5,
        "sonnet-5-5": config.SONNET_5_5,
    }


def test_resolve_model():
    assert config.resolve_model("sonnet") == "claude-sonnet-5-5"
    assert config.resolve_model("sonnet-5-5") == config.JUDGE
    assert config.resolve_model("haiku") == config.HAIKU
    assert config.resolve_model(SONNET_4_5_ANTHROPIC) == SONNET_4_5_ANTHROPIC
    for alias, model in config.MODEL_ALIASES.items():
        assert config.resolve_model(alias) == model
        assert config.resolve_model(model) == model
    with pytest.raises(KeyError):
        config.resolve_model("claude-sonnet-4-6")
    with pytest.raises(ValueError):
        config.resolve_model("claude-3-5-haiku-20241022")


def test_runner_reexports_the_one_slug_helper():
    from eval import runner

    assert runner.model_slug is config.model_slug
    assert runner.model_slug("claude-sonnet-5-5") == "sonnet-5-5"


def test_run_dir_for_sonnet_5_5():
    from eval.runner import run_dir

    for alias in ("sonnet", "sonnet-5-5"):
        path = run_dir("baseline", "triage", 9001, config.MODEL_ALIASES[alias])
        assert path == config.RUNS_DIR / "baseline" / "triage" / "fanout" / "sonnet-5-5" / "9001"
        assert path.as_posix().endswith("runs/baseline/triage/fanout/sonnet-5-5/9001")


def test_stored_run_slugs():
    """Every stored run already sits where the derived slug would put it."""
    import json

    validation = config.RUNS_DIR / "_validation"
    checked = 0
    for path in sorted(config.RUNS_DIR.rglob("run.json")):
        if validation in path.parents:
            continue
        meta = json.loads(path.read_text())
        assert path.parent.parent.name == config.model_slug(meta["model"]), path
        checked += 1
    assert checked >= 55

    mutated = sorted(validation.rglob("run.json"))
    assert len(mutated) == 8
    for path in mutated:
        assert config.model_slug(json.loads(path.read_text())["model"]) == "sonnet-4-5"


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(f"_script_{name}", ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ReseedReached(Exception):
    pass


@pytest.mark.parametrize(
    ("script", "argv"),
    [
        ("sweep", ["--model", "claude-3-5-haiku-20241022"]),
        ("run_once", ["--seed", "9001", "--model", "claude-3-5-haiku-20241022"]),
    ],
)
def test_scripts_resolve_before_spend(monkeypatch, script, argv):
    module = _load_script(script)

    def reseed(*_args, **_kwargs):
        raise ReseedReached

    monkeypatch.setattr(module, "reseed", reseed)
    monkeypatch.setattr(sys, "argv", [f"{script}.py", *argv])
    with pytest.raises(ValueError, match="cannot derive a run-directory slug"):
        module.main()
