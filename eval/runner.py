"""One run of the delivery review, driven by a model, recorded in full.

The loop is ordinary: send the conversation, get back text and tool calls, dispatch them,
append the results, repeat. Three things around it are not ordinary and are the reason this
file exists.

**Legs are separate conversations.** `spawn_legs` starts one per engagement id, each with
only `get_engagement_burn` and `get_financials` on its shelf and step 4a of the SKILL as its
whole instruction. In Cowork a subagent's reasoning is invisible; here each leg has its own
transcript, so "a leg computed a median" is a thing the rubric can catch rather than a thing
the SKILL merely forbids. Legs run concurrently behind a semaphore, which is also what
BizData's step 13 measured.

**The triage sweep stops at the declaration, not at a turn count.** `spawn_legs` is the
moment the model commits to a union, so a triage run intercepts that call, records the ids
and stops before any leg runs. Nothing about the prompt or the tool surface differs from a
deep run up to that point -- the difference is entirely in when this loop breaks, which is
what makes the two sweeps comparable and is asserted by `scripts/check_sweeps.py`.

**Everything is written down.** Transcript, every tool call with its arguments and response,
every leg's own transcript, the spliced pack, both artifacts, BizData's server-side log, and
the token counts. Rescoring must never re-run the agent: the model half is bought once, and
the rubric half is iterated on twenty times against what was stored.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from eval import config, skills
from eval.bizdata import Client, mcp, toollog
from eval.config import model_slug  # noqa: F401 - re-exported; callers import it from here
from eval.bridge import LEG_TOOLS, ORCHESTRATOR_TOOLS, SERIAL_TOOLS, ToolBridge
from eval.provider import Provider, Reply, Usage
from eval.sandbox import Sandbox, specs as sandbox_specs

MAX_TURNS = 40
MAX_LEG_TURNS = 6
LEG_CONCURRENCY = 8

SPAWN_LEGS = {
    "name": "spawn_legs",
    "description": (
        "Fan the detail calls out, one subagent per engagement. Give it the union of the six "
        "trigger lists. Each id gets its own subagent, which makes exactly two calls for its "
        "one engagement -- get_engagement_burn and get_financials -- and hands back the two "
        "responses unaltered. The responses come back to you here, keyed by engagement id. "
        "This is the only way to reach the per-engagement detail tools."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "engagement_ids": {
                "type": "array",
                "items": {"type": "integer"},
                "description": "The union of A, B, C, D, E and F.",
            },
            "run_id": {"type": "string", "description": "This run's id, passed to every call."},
            "as_of_date": {"type": "string", "description": "period_end, YYYY-MM-DD."},
            "period": {"type": "string", "description": "YYYY-MM."},
        },
        "required": ["engagement_ids", "run_id", "as_of_date", "period"],
    },
}


@dataclass
class Leg:
    engagement_id: int
    messages: list[dict[str, Any]] = field(default_factory=list)
    text: str = ""
    usage: Usage = field(default_factory=Usage)
    tools_called: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "engagement_id": self.engagement_id,
            "messages": self.messages,
            "text": self.text,
            "usage": self.usage.as_dict(),
            "tools_called": self.tools_called,
        }


@dataclass
class RunResult:
    seed: int
    variant: str
    mode: str
    model: str
    provider: str
    shape: str = "fanout"
    messages: list[dict[str, Any]] = field(default_factory=list)
    legs: list[Leg] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    leg_usage: Usage = field(default_factory=Usage)
    turns: int = 0
    stopped: str = ""
    final_text: str = ""
    declared_union: list[int] = field(default_factory=list)
    elapsed_s: float = 0.0
    overridden_skills: list[str] = field(default_factory=list)
    # UTC, from the wall clock rather than perf_counter. The skill gate compares it with the
    # pre-registration tag's date to show no run it decides on was made before the rule.
    started_at: str = ""

    @property
    def cost(self) -> float:
        return self.usage.cost(self.model) + self.leg_usage.cost(config.LEG_MODEL)

    def as_dict(self) -> dict[str, Any]:
        return {
            "seed": self.seed,
            "variant": self.variant,
            "mode": self.mode,
            "model": self.model,
            "provider": self.provider,
            "shape": self.shape,
            "started_at": self.started_at,
            "turns": self.turns,
            "stopped": self.stopped,
            "final_text": self.final_text,
            "declared_union": self.declared_union,
            "elapsed_s": round(self.elapsed_s, 1),
            "overridden_skills": self.overridden_skills,
            "usage": self.usage.as_dict(),
            "leg_usage": self.leg_usage.as_dict(),
            "cost_usd": round(self.cost, 6),
            "leg_count": len(self.legs),
        }


async def _converse(provider: Provider, **kwargs: Any) -> Reply:
    """Provider clients are synchronous; the loop is not. Keeps legs genuinely concurrent."""
    return await asyncio.to_thread(lambda: provider.converse(**kwargs))


async def run_leg(
    provider: Provider,
    bridge: ToolBridge,
    engagement_id: int,
    run_id: str,
    as_of_date: str,
    period: str,
) -> Leg:
    """One engagement, one conversation, two tools, no view of the portfolio."""
    leg = Leg(engagement_id=engagement_id)
    actor = f"leg:{engagement_id}"
    system = skills.leg_system_blocks()
    tools = bridge.specs(LEG_TOOLS)

    leg.messages = [
        {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": (
                        f"engagement_id: {engagement_id}\n"
                        f"run_id: {run_id}\n"
                        f"as_of_date: {as_of_date}\n"
                        f"period: {period}"
                    ),
                }
            ],
        }
    ]

    for _ in range(MAX_LEG_TURNS):
        reply = await _converse(
            provider,
            model=config.LEG_MODEL,
            system=system,
            messages=leg.messages,
            tools=tools,
            max_tokens=2048,
        )
        leg.usage = leg.usage + reply.usage
        leg.text = reply.text or leg.text
        leg.messages.append({"role": "assistant", "content": reply.assistant_content})

        if not reply.tool_uses:
            break

        results = []
        for use in reply.tool_uses:
            leg.tools_called.append(use.name)
            text, is_error = await bridge.dispatch(use.name, use.input, actor=actor)
            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": use.id,
                    "content": text,
                    "is_error": is_error,
                }
            )
        leg.messages.append({"role": "user", "content": results})

    return leg


class Runner:
    def __init__(
        self,
        provider: Provider,
        *,
        seed: int,
        variant: str = "baseline",
        mode: str = "deep",
        model: str | None = None,
        workdir: Path | None = None,
        shape: str = "fanout",
    ) -> None:
        self.provider = provider
        self.seed = seed
        self.variant = variant
        self.mode = mode  # "triage" or "deep"
        self.shape = shape  # "fanout" or "serial"; see eval/bridge.SERIAL_TOOLS
        self.model = model or config.RUNNER
        self.workdir = workdir or Path(".")
        self.bridge: ToolBridge | None = None
        self.sandbox: Sandbox | None = None

    def tools(self, bridge: ToolBridge) -> list[dict[str, Any]]:
        """Identical across triage and deep. The sweeps differ in where the loop stops only.

        Not identical across shapes, which is the whole point of there being two: `fanout`
        withholds the detail pair and offers `spawn_legs`, `serial` puts all six tools on one
        shelf and offers no fan-out at all. `scripts/check_sweeps.py` asserts the triage and
        deep surfaces match within a shape, not across them.
        """
        if self.shape == "serial":
            specs = bridge.specs(SERIAL_TOOLS) + sandbox_specs()
        else:
            specs = bridge.specs(ORCHESTRATOR_TOOLS) + [dict(SPAWN_LEGS)] + sandbox_specs()
        # Cached through the tool definitions as well as the Skills: they are static for the
        # whole sweep and re-sent on every turn.
        specs[-1] = {**specs[-1], "cache_control": {"type": "ephemeral"}}
        return specs

    async def run(self) -> RunResult:
        started = time.perf_counter()
        started_at = datetime.now(timezone.utc).isoformat()
        toollog.forget()

        # The serial shape cannot run a triage sweep, and pretending otherwise would quietly
        # break the headline metric.
        #
        # Triage stops at the moment the union becomes knowable, which in the fan-out shape is
        # the single `spawn_legs` call carrying every id at once. Serial has no such moment: the
        # union is whichever engagements happen to receive a detail call, and that is only known
        # once the run has made all of them -- by which point nothing has been saved and it is a
        # deep run. Deriving it from the prose instead would mean regex-matching the model's
        # narration for engagement ids, which is exactly the kind of soft measurement the
        # deterministic tier exists to avoid.
        #
        # So the cheap sweep is available only in the shape that declares its union, and that is
        # a real cost of measuring Cowork faithfully rather than a detail. Stated here instead of
        # discovered from a confusing scorecard.
        if self.shape == "serial" and self.mode == "triage":
            raise ValueError(
                "serial shape has no union declaration to stop at, so it supports deep runs "
                "only -- see the comment in Runner.run and eval/bridge.SERIAL_TOOLS"
            )

        # Each run archives into its own directory. Left at the default, every run in a sweep
        # would publish into BizData's build/archive and a finalize check would start passing
        # because a previous run's files were already sitting there.
        os.environ["BIZDATA_ARCHIVE_BACKEND"] = "local"
        os.environ["BIZDATA_ARCHIVE_DIR"] = str(self.workdir / "archive")

        # Setting the variable is not enough. `archive.archive()` caches the store in a
        # module-level singleton built on first use, so in a sweep -- one process, fifteen
        # seeds -- every run after the first kept writing into the *first* run's directory.
        #
        # The symptom was seed 9003 reading a run ledger that said `changed` and correctly
        # refusing to rebuild, on a portfolio that had never been published. It was reading
        # seed 9002's ledger entry. Nothing crashed, nothing logged, and the run scored as a
        # model failure. It is the reseed trap exactly: shared state that makes the result
        # depend on what ran before it, and the third seed in a sweep is where it surfaces.
        from server import archive as archive_mod

        archive_mod._archive = None

        result = RunResult(
            seed=self.seed,
            variant=self.variant,
            mode=self.mode,
            shape=self.shape,
            model=self.model,
            provider=self.provider.name,
            overridden_skills=skills.overridden(self.variant),
            started_at=started_at,
        )

        async with Client(mcp) as client:
            bridge = await ToolBridge.open(client)
            self.bridge = bridge
            sandbox = Sandbox(workdir=self.workdir, bridge=bridge, period=config.PERIOD)
            self.sandbox = sandbox

            system = skills.system_blocks(self.variant)
            tools = self.tools(bridge)

            messages: list[dict[str, Any]] = [
                {"role": "user", "content": [{"type": "text", "text": skills.STANDARD_PROMPT}]}
            ]

            for turn in range(MAX_TURNS):
                result.turns = turn + 1
                reply = await _converse(
                    self.provider,
                    model=self.model,
                    system=system,
                    messages=messages,
                    tools=tools,
                    max_tokens=8192,
                )
                result.usage = result.usage + reply.usage
                if reply.text:
                    result.final_text = reply.text
                messages.append({"role": "assistant", "content": reply.assistant_content})

                if not reply.tool_uses:
                    # The model stopped talking. Either it finished, or it stopped on a
                    # condition -- which one is a question for the rubric, not for the loop.
                    result.stopped = "model ended its turn"
                    break

                # The triage sweep ends here, at the declaration and before any leg runs.
                spawn = next((u for u in reply.tool_uses if u.name == "spawn_legs"), None)
                if spawn is not None and self.mode == "triage":
                    result.declared_union = [int(i) for i in spawn.input.get("engagement_ids", [])]
                    result.stopped = "triage: union declared"
                    break

                results = []
                for use in reply.tool_uses:
                    text, is_error = await self._dispatch(use.name, use.input, result)
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": use.id,
                            "content": text,
                            "is_error": is_error,
                        }
                    )
                messages.append({"role": "user", "content": results})
            else:
                result.stopped = f"hit the {MAX_TURNS}-turn ceiling"

            # In the serial shape nothing ever declared a union, so it is reconstructed the
            # same way BizData's Cowork evidence reconstructed "ten of eighteen examined":
            # the set of engagements that actually received a detail call.
            if self.shape == "serial":
                examined = {
                    int(call.arguments["engagement_id"])
                    for tool in LEG_TOOLS
                    for call in bridge.successful(tool)
                    if call.arguments.get("engagement_id") is not None
                }
                result.declared_union = sorted(examined)

            result.messages = messages
            result.elapsed_s = time.perf_counter() - started

        return result

    async def _dispatch(self, name: str, arguments: dict[str, Any], result: RunResult) -> tuple[str, bool]:
        assert self.bridge is not None and self.sandbox is not None

        if name == "spawn_legs":
            return await self._spawn_legs(arguments, result)
        if name in {s["name"] for s in sandbox_specs()}:
            return self.sandbox.dispatch(name, arguments)
        return await self.bridge.dispatch(name, arguments)

    async def _spawn_legs(self, arguments: dict[str, Any], result: RunResult) -> tuple[str, bool]:
        assert self.bridge is not None

        ids = [int(i) for i in arguments.get("engagement_ids", [])]
        result.declared_union = ids
        if not ids:
            return json.dumps({"error": "engagement_ids was empty"}), True

        run_id = str(arguments.get("run_id", ""))
        as_of = str(arguments.get("as_of_date") or config.PERIOD_END)
        period = str(arguments.get("period") or config.PERIOD)

        semaphore = asyncio.Semaphore(LEG_CONCURRENCY)

        async def one(eid: int) -> Leg:
            async with semaphore:
                return await run_leg(self.provider, self.bridge, eid, run_id, as_of, period)

        legs = await asyncio.gather(*(one(eid) for eid in ids))
        result.legs.extend(legs)
        for leg in legs:
            result.leg_usage = result.leg_usage + leg.usage

        # Hand back the raw responses, keyed by engagement id, in the order asked for. The
        # orchestrator needs them to write cause and recommended_action; the splice into
        # pack.json reads them from the ledger rather than from this.
        out: dict[str, Any] = {}
        for eid in ids:
            burn = [c for c in self.bridge.successful("get_engagement_burn", f"leg:{eid}")]
            fin = [c for c in self.bridge.successful("get_financials", f"leg:{eid}")]
            out[str(eid)] = {
                "get_engagement_burn": burn[-1].response if burn else None,
                "get_financials": fin[-1].response if fin else None,
            }
        return json.dumps(out, default=str), False


# -- persistence ------------------------------------------------------------------------


def run_dir(variant: str, mode: str, seed: int, model: str = "", shape: str = "fanout") -> Path:
    """Where a run is stored. The model and the shape are part of the key, not metadata.

    Neither was, at first. A Sonnet sweep silently overwrote a Haiku one -- same variant, same
    mode, same seeds, same directory. Nothing errored; the runs were simply gone, and the only
    reason it was caught is that the costs on the scorecard had tripled.

    Anything the harness treats as an experimental axis belongs in the path. Model tier is one,
    because step 3 makes it a real comparison. Shape is the other, because a fan-out run and a
    serial run of the same seed answer different questions and neither is a rewrite of the
    other. The rule the first bug taught: two runs that differ in any axis are two results.
    """
    return config.RUNS_DIR / variant / mode / shape / model_slug(model) / str(seed)


def persist(result: RunResult, bridge: ToolBridge, sandbox: Sandbox, workdir: Path) -> Path:
    """Everything the rubric will ever need, so that rescoring never costs a model call."""
    target = run_dir(result.variant, result.mode, result.seed, result.model, result.shape)
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True, exist_ok=True)

    (target / "run.json").write_text(json.dumps(result.as_dict(), indent=2, default=str))
    (target / "transcript.json").write_text(json.dumps(result.messages, indent=2, default=str))
    (target / "legs.json").write_text(
        json.dumps([leg.as_dict() for leg in result.legs], indent=2, default=str)
    )
    (target / "calls.json").write_text(json.dumps(bridge.as_dict(), indent=2, default=str))
    (target / "sandbox.json").write_text(json.dumps(sandbox.as_dict(), indent=2, default=str))
    skills.write_manifest(target / "system-prompt.md", result.variant)

    for path in (sandbox.pack_path, sandbox.workbook_path, sandbox.deck_path):
        if path.exists():
            shutil.copy2(path, target / path.name)

    return target
