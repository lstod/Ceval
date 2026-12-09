"""The one call change Sonnet 5.5 needs, against fake clients: no constructor is ever called."""

from __future__ import annotations

from types import SimpleNamespace

from eval.provider import AnthropicProvider, BedrockProvider, Usage

JUDGE_SYSTEM = [{"type": "text", "text": "You grade runs.", "cache_control": {"type": "ephemeral"}}]
MESSAGES = [{"role": "user", "content": [{"type": "text", "text": "Grade this."}]}]
SCORE_TOOL = {"name": "score", "description": "Record verdicts.", "input_schema": {"type": "object"}}
INSTRUCTION = "Respond only by calling the `score` tool. Do not answer in text."


def _text(text="I think it passes."):
    return SimpleNamespace(type="text", text=text)


def _tool_use(name="score"):
    return SimpleNamespace(type="tool_use", id="toolu_1", name=name, input={"verdicts": []})


def _response(*blocks, tokens=(100, 10, 50, 5)):
    inp, out, read, write = tokens
    return SimpleNamespace(
        content=list(blocks),
        stop_reason="tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn",
        usage=SimpleNamespace(
            input_tokens=inp,
            output_tokens=out,
            cache_read_input_tokens=read,
            cache_creation_input_tokens=write,
        ),
    )


class FakeMessages:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.responses.pop(0)


def _anthropic(*responses, accepts=()):
    provider = object.__new__(AnthropicProvider)
    provider._client = SimpleNamespace(messages=FakeMessages(responses))
    provider._accepts = set(accepts)
    return provider


def _judge_call(provider, force_tool="score"):
    return provider.converse(
        model="claude-sonnet-5-5",
        system=JUDGE_SYSTEM,
        messages=MESSAGES,
        tools=[SCORE_TOOL],
        force_tool=force_tool,
        max_tokens=4096,
    )


def test_force_tool_uses_auto_and_instruction():
    provider = _anthropic(_response(_tool_use()))
    reply = _judge_call(provider)

    (sent,) = provider._client.messages.calls
    assert "tool_choice" not in sent
    assert sent["system"][:-1] == JUDGE_SYSTEM
    assert sent["system"][-1] == {"type": "text", "text": INSTRUCTION}
    assert sum("Respond only by calling the `score` tool" in b["text"] for b in sent["system"]) == 1
    assert sent["tools"] == [SCORE_TOOL]
    assert sent["model"] == "claude-sonnet-5-5"
    assert [use.name for use in reply.tool_uses] == ["score"]


def test_no_force_tool_unchanged():
    for accepts, temperature in (((), None), (("temperature",), 0.0)):
        provider = _anthropic(_response(_tool_use("record_period")), accepts=accepts)
        reply = provider.converse(
            model="us.anthropic.claude-haiku-4-5-20251001-v1:0",
            system=JUDGE_SYSTEM,
            messages=MESSAGES,
            tools=[SCORE_TOOL],
            max_tokens=256,
        )
        expected = {
            "model": "claude-haiku-4-5-20251001",
            "system": JUDGE_SYSTEM,
            "messages": MESSAGES,
            "max_tokens": 256,
            "tools": [SCORE_TOOL],
        }
        if temperature is not None:
            expected["temperature"] = temperature
        assert provider._client.messages.calls == [expected]
        assert reply.usage == Usage(100, 10, 50, 5)


def test_no_force_tool_text_reply_is_not_retried():
    provider = _anthropic(_response(_text()))
    provider.converse(model="claude-sonnet-5-5", system=JUDGE_SYSTEM, messages=MESSAGES)
    assert len(provider._client.messages.calls) == 1


def test_retry_once_when_first_reply_is_text():
    provider = _anthropic(
        _response(_text(), tokens=(100, 10, 50, 5)),
        _response(_tool_use(), tokens=(200, 20, 60, 6)),
    )
    reply = _judge_call(provider)

    calls = provider._client.messages.calls
    assert len(calls) == 2
    assert calls[0] == calls[1]
    assert reply.usage == Usage(300, 30, 110, 11)
    assert [use.name for use in reply.tool_uses] == ["score"]


def test_retry_once_then_return_the_second_miss():
    provider = _anthropic(
        _response(_text("first"), tokens=(100, 10, 50, 5)),
        _response(_text("second"), _tool_use("other"), tokens=(200, 20, 60, 6)),
    )
    reply = _judge_call(provider)

    assert len(provider._client.messages.calls) == 2
    assert not any(use.name == "score" for use in reply.tool_uses)
    assert reply.text == "second"
    assert reply.usage == Usage(300, 30, 110, 11)


def test_retry_once_then_both_text_only():
    provider = _anthropic(_response(_text("first")), _response(_text("second")))
    reply = _judge_call(provider)

    assert len(provider._client.messages.calls) == 2
    assert reply.tool_uses == []


def test_retry_once_not_needed_when_first_reply_calls_the_tool():
    provider = _anthropic(_response(_text("thinking aloud"), _tool_use()))
    reply = _judge_call(provider)

    assert len(provider._client.messages.calls) == 1
    assert reply.usage == Usage(100, 10, 50, 5)


def test_bedrock_still_forces():
    sent: list[dict] = []

    def converse(**kwargs):
        sent.append(kwargs)
        return {
            "output": {"message": {"content": [
                {"toolUse": {"toolUseId": "t1", "name": "score", "input": {"verdicts": []}}}
            ]}},
            "usage": {"inputTokens": 10, "outputTokens": 2},
            "stopReason": "tool_use",
        }

    provider = object.__new__(BedrockProvider)
    provider._client = SimpleNamespace(converse=converse)
    reply = provider.converse(
        model="us.anthropic.claude-sonnet-4-5-20250929-v1:0",
        system=JUDGE_SYSTEM,
        messages=MESSAGES,
        tools=[SCORE_TOOL],
        force_tool="score",
    )

    (kwargs,) = sent
    assert kwargs["toolConfig"]["toolChoice"] == {"tool": {"name": "score"}}
    assert [b["text"] for b in kwargs["system"] if "text" in b] == ["You grade runs."]
    assert [use.name for use in reply.tool_uses] == ["score"]
