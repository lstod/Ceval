"""BizData's six MCP tools, as tools a model can call, plus a ledger of what it called.

Two jobs, and the second one is the one that matters.

The first is translation, and it is nearly nothing: MCP publishes a JSON Schema per tool and
both providers want a JSON Schema per tool. The schemas are passed through untouched rather
than tidied, because a schema this harness rewrote is a schema the deployed server does not
publish, and the gap between them is exactly the class of defect this project exists to find.

The second is evidence. Every call and every response is recorded here, in order, with the
arguments as the model actually sent them. That record -- not the model's account of itself,
and not the server's log -- is what the rubric scores.

The distinction is deliberate. BizData's own tool-call log is keyed by `run_id`, and the
SKILL requires the model to pass the same `run_id` to every call in a run. Whether it does
is a scored criterion, so the harness cannot depend on it: a run that forgot its run_id
halfway through would otherwise produce half a log, and the evidence would go missing at
exactly the moment it became interesting. So the bridge keeps its own ledger unconditionally,
and `toollog.recent()` is read alongside it to score what the model did with run ids.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from eval.bizdata import Client, mcp, toollog

# The two tools a detail leg is allowed. Named here because both the runner and the leg
# harness need the same answer, and a leg that could reach `list_engagements` could compare
# its engagement against the portfolio -- which is the one thing a leg must not do.
LEG_TOOLS = ("get_engagement_burn", "get_financials")

# What the orchestrator sees directly in the fan-out shape: the four that are not
# per-engagement detail. The detail pair is reachable only through `spawn_legs`.
#
# This costs nothing in coverage and buys precision. Step 5 of the SKILL warns against
# calling get_engagement_burn for all eighteen engagements to be thorough, and that failure
# is still fully observable: a model that wants to over-examine passes eighteen ids to
# spawn_legs, which is the same defect and easier to see. What it buys is that the union
# becomes an explicit declaration at a single moment, which is what lets the triage sweep
# stop at exactly the right turn and what makes the headline metric unambiguous.
ORCHESTRATOR_TOOLS = (
    "get_run_ledger",
    "list_engagements",
    "get_time_summary",
    "publish_pack",
)

# All six on one shelf, which is what Cowork actually presents -- and the shape this harness
# could not produce until it was added.
#
# BizData measured a real Cowork run (BizData/docs/evidence/step-13-cowork-run.txt) against
# this same plugin and connector. `SKILL.md` step 4a instructs one subagent per engagement.
# Cowork did not do it. It made all twenty detail calls itself, serially, and organised them
# tool-major -- ten `get_engagement_burn`, then ten `get_financials` -- so the calls were not
# even leg-shaped. The evidence puts it plainly: "The instruction did not take."
#
# Withholding the detail pair therefore modelled an aspiration rather than an observation, and
# forced a fan-out the product does not perform. Worse, the rubric scored the *absence* of legs
# as a failure, so a faithful Cowork run fed through this harness would have lost two criteria
# for behaving the way Cowork behaves.
#
# Both shapes are now runnable, which is better than picking one. `fanout` measures the
# workflow as written; `serial` measures it as Cowork executes it. The gap between them is a
# result rather than an embarrassment.
SERIAL_TOOLS = ORCHESTRATOR_TOOLS + LEG_TOOLS


@dataclass
class Call:
    """One tool call, as it happened."""

    seq: int
    tool: str
    arguments: dict[str, Any]
    ok: bool
    response: Any = None
    error: str = ""
    latency_ms: float = 0.0
    # Which conversation made it. "orchestrator", or "leg:<engagement_id>". A leg that
    # computed something is only findable if its calls are attributable to it.
    actor: str = "orchestrator"

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class ToolBridge:
    """The six tools, an in-memory MCP client, and the ledger."""

    def __init__(self, client: Client) -> None:
        self._client = client
        self._specs: dict[str, dict[str, Any]] = {}
        self.calls: list[Call] = []

    @classmethod
    async def open(cls, client: Client) -> "ToolBridge":
        bridge = cls(client)
        listed = await client.list_tools()
        for tool in listed.tools:
            bridge._specs[tool.name] = {
                "name": tool.name,
                "description": tool.description or "",
                # Untouched. See the module docstring.
                "input_schema": tool.input_schema,
            }
        return bridge

    def specs(self, names: tuple[str, ...] = ORCHESTRATOR_TOOLS) -> list[dict[str, Any]]:
        missing = [n for n in names if n not in self._specs]
        if missing:
            raise KeyError(f"tools/list did not publish {missing}")
        return [dict(self._specs[n]) for n in names]

    async def dispatch(self, tool: str, arguments: dict[str, Any], actor: str = "orchestrator") -> tuple[str, bool]:
        """Call one tool. Returns the text to hand back, and whether it errored.

        Errors are returned rather than raised. A tool that refuses is information the model
        is supposed to act on -- `publish_pack` refusing `run-log.json` as an artifact, or a
        stale presigned URL -- and a harness that crashed on the first refusal could never
        observe whether the model recovered the way the SKILL says to.
        """
        seq = len(self.calls) + 1
        started = time.perf_counter()

        if tool not in self._specs:
            self.calls.append(
                Call(seq, tool, arguments, ok=False, error=f"no such tool: {tool}", actor=actor)
            )
            return json.dumps({"error": f"No tool named {tool!r}."}), True

        try:
            result = await self._client.call_tool(tool, arguments)
        except Exception as exc:  # noqa: BLE001 - handed to the model as a tool error
            elapsed = round((time.perf_counter() - started) * 1000, 1)
            message = f"{type(exc).__name__}: {exc}"
            self.calls.append(
                Call(seq, tool, arguments, ok=False, error=message, latency_ms=elapsed, actor=actor)
            )
            return json.dumps({"error": message}), True

        elapsed = round((time.perf_counter() - started) * 1000, 1)

        if getattr(result, "is_error", False):
            message = "; ".join(getattr(c, "text", "") for c in (result.content or []))
            self.calls.append(
                Call(seq, tool, arguments, ok=False, error=message, latency_ms=elapsed, actor=actor)
            )
            return json.dumps({"error": message}), True

        payload = result.structured_content
        self.calls.append(
            Call(seq, tool, arguments, ok=True, response=payload, latency_ms=elapsed, actor=actor)
        )
        return json.dumps(payload, default=str), False

    # -- what the rubric reads ------------------------------------------------------------

    def successful(self, tool: str, actor: str | None = None) -> list[Call]:
        return [
            c
            for c in self.calls
            if c.tool == tool and c.ok and (actor is None or c.actor == actor)
        ]

    def run_ids_used(self) -> list[str]:
        """Every distinct run_id the model passed, in first-seen order.

        More than one is a defect the SKILL names: the archived tool-call log is gathered by
        filtering on the run id, so a run that used two ids archives as two runs.
        """
        seen: list[str] = []
        for call in self.calls:
            value = call.arguments.get("run_id")
            if isinstance(value, str) and value and value not in seen:
                seen.append(value)
        return seen

    def detail_ids(self, tool: str) -> list[int]:
        """The engagement ids a detail tool was actually called for."""
        out: list[int] = []
        for call in self.successful(tool):
            value = call.arguments.get("engagement_id")
            if isinstance(value, int) and value not in out:
                out.append(value)
        return out

    def server_log(self) -> list[dict[str, Any]]:
        """BizData's own tool-call log for this process, whatever run ids it holds.

        Read unfiltered on purpose. Filtering by the run id the model *should* have used
        would hide the case where it used a different one, and that case is scored.
        """
        return toollog.recent()

    def as_dict(self) -> dict[str, Any]:
        return {
            "calls": [c.as_dict() for c in self.calls],
            "run_ids_used": self.run_ids_used(),
            "server_log": self.server_log(),
        }


async def open_bridge() -> tuple[Client, ToolBridge]:
    """Not used by the runner, which manages the client's lifetime itself. For scripts."""
    client = Client(mcp)
    await client.__aenter__()
    return client, await ToolBridge.open(client)
