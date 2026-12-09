"""The offline fixture is active: no test can reach a model, whichever door it tries."""

from __future__ import annotations

import pytest

from eval import provider

OFFLINE = "tests are offline: no provider may be constructed"


def test_get_raises():
    with pytest.raises(RuntimeError, match=OFFLINE):
        provider.get("anthropic")


def test_anthropic_provider_raises():
    with pytest.raises(RuntimeError, match=OFFLINE):
        provider.AnthropicProvider()


def test_bedrock_provider_raises():
    with pytest.raises(RuntimeError, match=OFFLINE):
        provider.BedrockProvider()
