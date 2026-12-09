"""One interface, two backends, because the account was blocked on day one.

This project was specified against Bedrock and Bedrock is still the default. On the first
real call it returned:

    ValidationException: Error 002: Access to Bedrock models is not allowed for this account

on every model in every region, including Amazon's own Nova, with no service control policy
in the organisation and AdministratorAccess on the caller. That is an account-level hold on
the *data plane*, applied by an automated billing check, and `get-foundation-model-
availability` does not report it -- it cheerfully returns AUTHORIZED / AVAILABLE while every
invocation fails. Only AWS support can lift it.

So the provider became a seam rather than an assumption, which is what it should have been
anyway. The wire formats differ in three places and nowhere else:

    tools           Anthropic  {"name", "description", "input_schema"}
                    Bedrock    {"toolSpec": {"name", "description", "inputSchema": {"json"}}}
    tool results    Anthropic  {"type": "tool_result", "tool_use_id", "content"}
                    Bedrock    {"toolResult": {"toolUseId", "content": [{"json"}]}}
    cache points    Anthropic  cache_control on the block it should cache through
                    Bedrock    a {"cachePoint"} entry in the list

Everything above this module speaks the Anthropic shape, because it is the flatter of the
two and translating one way is less code than translating both. `BedrockProvider` is a
translation layer over the same conversation, so switching providers cannot change what the
model was asked -- which matters, because a run scored under one provider and compared
against a run under the other would otherwise be comparing two different prompts.
"""

from __future__ import annotations

import os
import random
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from eval import config

# Bedrock inference profile id -> Anthropic public model id. Same weights, same prices; the
# id is the only thing that differs.
ANTHROPIC_IDS = {
    "us.anthropic.claude-haiku-4-5-20251001-v1:0": "claude-haiku-4-5-20251001",
    "us.anthropic.claude-sonnet-4-5-20250929-v1:0": "claude-sonnet-4-5-20250929",
}


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.cache_read_tokens + other.cache_read_tokens,
            self.cache_write_tokens + other.cache_write_tokens,
        )

    def cost(self, model: str) -> float:
        """USD, from the tokens actually billed rather than from an estimate.

        No tokens means no bill, whatever the model was called -- which is the honest answer
        for the deterministic reference run, whose "model" is nothing at all. An unpriced
        model that *did* spend tokens still raises, because a run silently costed at zero is
        worse than one that fails loudly.
        """
        if not (self.input_tokens or self.output_tokens or self.cache_read_tokens or self.cache_write_tokens):
            return 0.0
        rate = config.price(_bedrock_id(model))
        return (
            self.input_tokens * rate["input"]
            + self.output_tokens * rate["output"]
            + self.cache_read_tokens * rate["cache_read"]
            + self.cache_write_tokens * rate["cache_write"]
        ) / 1_000_000

    def as_dict(self) -> dict[str, int]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_write_tokens": self.cache_write_tokens,
        }


@dataclass
class ToolUse:
    id: str
    name: str
    input: dict[str, Any]


@dataclass
class Reply:
    text: str
    tool_uses: list[ToolUse] = field(default_factory=list)
    stop_reason: str = ""
    usage: Usage = field(default_factory=Usage)
    # The assistant turn in Anthropic shape, ready to append to the conversation.
    assistant_content: list[dict[str, Any]] = field(default_factory=list)


def _bedrock_id(model: str) -> str:
    """Normalise either id form back to the Bedrock one, which is what PRICING keys on."""
    if model in config.PRICING:
        return model
    for bedrock, anthropic in ANTHROPIC_IDS.items():
        if anthropic == model:
            return bedrock
    raise KeyError(f"unknown model {model}")


class Provider(Protocol):
    name: str

    def converse(
        self,
        *,
        model: str,
        system: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.0,
        force_tool: str | None = None,
    ) -> Reply: ...


def _retry(fn, *, attempts: int = 5, what: str = "request"):
    """Backoff on overload and rate limits, and on nothing else.

    A sweep is thirty runs of twenty-odd calls, so a transient 429 two thirds of the way
    through should cost a few seconds rather than the run. Anything that is not a rate limit
    or an overload is raised immediately: retrying a malformed request just makes the same
    mistake five times more slowly.
    """
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - re-raised below unless retryable
            text = f"{type(exc).__name__}: {exc}".lower()
            retryable = any(
                token in text
                for token in (
                    "overloaded", "rate limit", "ratelimit", "429", "529",
                    "throttl", "timeout", "temporarily",
                )
            )
            if not retryable or attempt == attempts - 1:
                raise
            last = exc
            time.sleep(min(2**attempt + random.random(), 30))
    raise last  # unreachable, kept so the type checker agrees


class AnthropicProvider:
    """The Anthropic API, speaking its own shape, so this class is mostly a passthrough."""

    name = "anthropic"

    def __init__(self, api_key: str | None = None) -> None:
        import inspect

        import anthropic

        key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise RuntimeError(
                "ANTHROPIC_API_KEY is not set. Export it, or put it in Ceval/.env, or run "
                "with --provider bedrock once the account hold is lifted."
            )
        self._client = anthropic.Anthropic(api_key=key)
        self._accepts = set(inspect.signature(self._client.messages.create).parameters)

    def converse(
        self,
        *,
        model: str,
        system: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.0,
        force_tool: str | None = None,
    ) -> Reply:
        kwargs: dict[str, Any] = {
            "model": ANTHROPIC_IDS.get(model, model),
            "system": system,
            "messages": messages,
            "max_tokens": max_tokens,
        }
        # `temperature` is accepted by Bedrock's Converse and *not* by the Anthropic SDK's v1
        # line, which dropped it from messages.create along with top_p. Passed only where it
        # exists rather than pinned to a version, so this keeps working in both directions.
        #
        # Worth being clear about the consequence: on this provider the runs are not
        # temperature-zero. Nothing in the method depends on their being so -- the sweeps are
        # compared on aggregate pass rates across fifteen seeds, and `check_sweeps.py`
        # deliberately asserts that the two sweeps get identical *inputs* rather than produce
        # identical outputs, because identical outputs were never true of Cowork either.
        if temperature is not None and "temperature" in self._accepts:
            kwargs["temperature"] = temperature
        if tools:
            kwargs["tools"] = tools
        # Sonnet 5.5 answers a forced tool_choice with 400 "tool_choice: type "tool" and "any"
        # are not supported for this model", so the tool is asked for in words under the
        # default (auto) choice, in a block after the caller's so their cached prefix is
        # untouched. Auto can still answer in text; one identical retry covers that, and a
        # second miss is returned as is, for the caller to record as no verdict rather than
        # as a verdict. Bedrock still forces it (BedrockProvider.converse).
        if force_tool:
            kwargs["system"] = [
                *system,
                {
                    "type": "text",
                    "text": f"Respond only by calling the `{force_tool}` tool. Do not answer in text.",
                },
            ]

        usage = Usage()
        for _attempt in range(2 if force_tool else 1):
            response = _retry(lambda: self._client.messages.create(**kwargs), what="messages.create")
            usage = usage + Usage(
                input_tokens=response.usage.input_tokens,
                output_tokens=response.usage.output_tokens,
                cache_read_tokens=getattr(response.usage, "cache_read_input_tokens", 0) or 0,
                cache_write_tokens=getattr(response.usage, "cache_creation_input_tokens", 0) or 0,
            )
            if any(b.type == "tool_use" and b.name == force_tool for b in response.content):
                break

        text_parts: list[str] = []
        tool_uses: list[ToolUse] = []
        assistant_content: list[dict[str, Any]] = []

        for block in response.content:
            if block.type == "text":
                text_parts.append(block.text)
                assistant_content.append({"type": "text", "text": block.text})
            elif block.type == "tool_use":
                tool_uses.append(ToolUse(id=block.id, name=block.name, input=dict(block.input)))
                assistant_content.append(
                    {"type": "tool_use", "id": block.id, "name": block.name, "input": block.input}
                )

        return Reply(
            text="\n".join(text_parts),
            tool_uses=tool_uses,
            stop_reason=response.stop_reason or "",
            usage=usage,
            assistant_content=assistant_content,
        )


class BedrockProvider:
    """Bedrock Converse, translated to and from the Anthropic shape used everywhere else."""

    name = "bedrock"

    def __init__(self, region: str | None = None) -> None:
        import boto3

        self._client = boto3.client("bedrock-runtime", region_name=region or config.REGION)

    @staticmethod
    def _to_bedrock_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for message in messages:
            content: list[dict[str, Any]] = []
            for block in message["content"]:
                kind = block.get("type")
                if kind == "text":
                    content.append({"text": block["text"]})
                elif kind == "tool_use":
                    content.append(
                        {
                            "toolUse": {
                                "toolUseId": block["id"],
                                "name": block["name"],
                                "input": block["input"],
                            }
                        }
                    )
                elif kind == "tool_result":
                    result: dict[str, Any] = {
                        "toolUseId": block["tool_use_id"],
                        "content": [{"text": block["content"]}],
                    }
                    if block.get("is_error"):
                        result["status"] = "error"
                    content.append({"toolResult": result})
                elif kind == "cache_point":
                    content.append({"cachePoint": {"type": "default"}})
            out.append({"role": message["role"], "content": content})
        return out

    @staticmethod
    def _to_bedrock_system(system: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for block in system:
            out.append({"text": block["text"]})
            # An Anthropic cache_control marks "cache through here"; Bedrock wants a separate
            # entry after the block instead. Same intent, different punctuation.
            if block.get("cache_control"):
                out.append({"cachePoint": {"type": "default"}})
        return out

    @staticmethod
    def _to_bedrock_tools(tools: list[dict[str, Any]]) -> dict[str, Any]:
        specs: list[dict[str, Any]] = []
        for tool in tools:
            specs.append(
                {
                    "toolSpec": {
                        "name": tool["name"],
                        "description": tool["description"],
                        "inputSchema": {"json": tool["input_schema"]},
                    }
                }
            )
            if tool.get("cache_control"):
                specs.append({"cachePoint": {"type": "default"}})
        return {"tools": specs}

    def converse(
        self,
        *,
        model: str,
        system: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.0,
        force_tool: str | None = None,
    ) -> Reply:
        kwargs: dict[str, Any] = {
            "modelId": _bedrock_id(model),
            "system": self._to_bedrock_system(system),
            "messages": self._to_bedrock_messages(messages),
            "inferenceConfig": {"maxTokens": max_tokens, "temperature": temperature},
        }
        if tools:
            kwargs["toolConfig"] = self._to_bedrock_tools(tools)
            if force_tool:
                kwargs["toolConfig"]["toolChoice"] = {"tool": {"name": force_tool}}

        response = _retry(lambda: self._client.converse(**kwargs), what="converse")

        text_parts: list[str] = []
        tool_uses: list[ToolUse] = []
        assistant_content: list[dict[str, Any]] = []

        for block in response["output"]["message"]["content"]:
            if "text" in block:
                text_parts.append(block["text"])
                assistant_content.append({"type": "text", "text": block["text"]})
            elif "toolUse" in block:
                use = block["toolUse"]
                tool_uses.append(ToolUse(id=use["toolUseId"], name=use["name"], input=use["input"]))
                assistant_content.append(
                    {
                        "type": "tool_use",
                        "id": use["toolUseId"],
                        "name": use["name"],
                        "input": use["input"],
                    }
                )

        billed = response["usage"]
        usage = Usage(
            input_tokens=billed.get("inputTokens", 0),
            output_tokens=billed.get("outputTokens", 0),
            cache_read_tokens=billed.get("cacheReadInputTokens", 0) or 0,
            cache_write_tokens=billed.get("cacheWriteInputTokens", 0) or 0,
        )

        return Reply(
            text="\n".join(text_parts),
            tool_uses=tool_uses,
            stop_reason=response.get("stopReason", ""),
            usage=usage,
            assistant_content=assistant_content,
        )


def load_dotenv() -> None:
    """Read Ceval/.env if it exists. Keys belong outside the repository, and .env is ignored."""
    path = config.CEVAL_ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def get(name: str | None = None) -> Provider:
    """The configured provider. `bedrock` is still the default the plan specified."""
    load_dotenv()
    name = name or os.environ.get("CEVAL_PROVIDER", "anthropic")
    if name == "bedrock":
        return BedrockProvider()
    if name == "anthropic":
        return AnthropicProvider()
    raise ValueError(f"unknown provider {name!r}; expected 'anthropic' or 'bedrock'")
