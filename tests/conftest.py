"""The suite is offline, and this fixture is what makes that a fact rather than a habit.

Unsetting ANTHROPIC_API_KEY is not enough: `provider.get()` calls `load_dotenv()`, which
fills the key back in from Ceval/.env, so a test that reached a real provider would make a
paid call and pass. Every way of constructing one raises instead, for every test, whether the
test asked for it or not.
"""

from __future__ import annotations

import pytest

from eval import provider

OFFLINE = "tests are offline: no provider may be constructed"


def _refuse(*_args, **_kwargs):
    raise RuntimeError(OFFLINE)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(provider, "get", _refuse)
    monkeypatch.setattr(provider.AnthropicProvider, "__init__", _refuse)
    monkeypatch.setattr(provider.BedrockProvider, "__init__", _refuse)
