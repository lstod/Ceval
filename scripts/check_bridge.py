#!/usr/bin/env python3
"""Step 0's Done-when conditions, as assertions.

    scripts/check_bridge.py                one seed, reseeded
    scripts/check_bridge.py --no-reseed    whatever is loaded now
    scripts/check_bridge.py --no-provider  skip the model round trip

Two halves, and both have to hold before anything else in this repository is worth writing.

The BizData half: that the sibling checkout imports, that Postgres holds a fixture seed, that
`Client(mcp)` answers `tools/list` with the six tools the Skills call by name, and that a
real call comes back with a tool-call log line beside it. If this half fails, every score
this harness produces is a score of the wrong thing.

The provider half: one round trip on `config.RUNNER` through the provider seam
(`eval.provider`), asserting the model id answers and that tool use comes back in the shape
the runner will parse. This is the cheapest possible proof -- a handful of tokens -- and it
fails loudly on the mistake that costs an hour, which is a model id the provider will not
serve: a bare Bedrock id told on-demand throughput is not supported, or a retired one that
answers 404. Its budget is 2,048 tokens because Sonnet 5.5 cannot turn thinking off, and
thinking counts against it before the tool call does.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval import config  # noqa: E402
from eval.bizdata import (  # noqa: E402
    Checks,
    Client,
    READ_TOOLS,
    RUN_TOOLS,
    SERVICE_PRINCIPAL,
    anchors_for,
    mcp,
    report,
    reseed,
    self_check_text,
    service_caller,
    skill_text,
    toollog,
)

SEED = 9001

# The six the Skills call by name. Asserted as a set rather than a count because "six tools"
# passing while one of them is the wrong six is the failure worth catching.
EXPECTED_TOOLS = {
    "list_engagements",
    "get_engagement_burn",
    "get_time_summary",
    "get_financials",
    "get_run_ledger",
    "publish_pack",
}


async def check_bizdata(checks: Checks, reseed_first: bool) -> None:
    if reseed_first:
        reseed(SEED, config.DSN)

    # A failure here is a failed check rather than a traceback, so the rest of the report
    # still prints: against an unscoped BizData there is no resolver at all.
    try:
        person_id, kind = service_caller()
        detail = f"person_id {person_id}, kind {kind}"
    except Exception as exc:  # noqa: BLE001
        person_id, kind, detail = None, None, f"{type(exc).__name__}: {exc}"
    checks.add(
        f"BizData resolves {SERVICE_PRINCIPAL} as the service caller",
        kind == "service" and person_id == -1,
        detail,
    )

    anchors = anchors_for(SEED)

    checks.add(
        "anchors carry the concentration engagement the A/B turns on",
        isinstance(anchors.get("case_8_concentration_engagement"), int),
        f"engagement {anchors.get('case_8_concentration_engagement')}, "
        f"share {anchors.get('case_8_share')}",
    )
    checks.add(
        "anchors carry the other four behavioural mess cases",
        all(
            isinstance(anchors.get(key), int)
            for key in (
                "case_3_silent_engagement",
                "case_4_fixed_fee_engagement",
                "case_6_mid_period_end_engagement",
            )
        )
        and bool(anchors.get("case_7_week_start")),
        f"silent {anchors.get('case_3_silent_engagement')}, "
        f"fixed-fee {anchors.get('case_4_fixed_fee_engagement')}, "
        f"ends mid-period {anchors.get('case_6_mid_period_end_engagement')}, "
        f"gap week {anchors.get('case_7_week_start')}",
    )

    # The three Skills, read from BizData rather than from a copy. Their combined size is
    # what the system prompt costs on every turn, so it is worth printing.
    total = 0
    for name in ("assemble-delivery-pack", "house-format", "scope-escalation"):
        text = skill_text(name)
        total += len(text)
        checks.add(f"{name}: SKILL.md reads from BizData", len(text) > 5000, f"{len(text):,} bytes")
    checkable = len(self_check_text())
    total += checkable
    checks.add("house-format bundles its self-check", checkable > 3000, f"{checkable:,} bytes")
    checks.add(
        "the system prompt's static half is the size the costing assumed",
        35_000 < total < 50_000,
        f"{total:,} bytes, roughly {total // 4:,} tokens",
    )

    toollog.forget()
    run_id = "bridge-check"

    async with Client(mcp) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}

        checks.add(
            "tools/list publishes exactly the six the Skills call",
            set(tools) == EXPECTED_TOOLS,
            f"{sorted(tools)}",
        )
        checks.add(
            "the read surface is still four",
            len(READ_TOOLS) == 4 and len(RUN_TOOLS) == 2,
            f"{len(READ_TOOLS)} read, {len(RUN_TOOLS)} run",
        )

        # Bedrock's toolSpec wants a JSON Schema object per tool. If a tool published no
        # input schema the bridge at step 1 would have nothing to translate.
        for name, tool in sorted(tools.items()):
            schema = tool.input_schema
            checks.add(
                f"{name}: publishes an input schema with properties",
                bool(schema) and bool(schema.get("properties")),
                f"{len(schema.get('properties', {}))} properties",
            )
            checks.add(
                f"{name}: description is substantial enough to guide a caller",
                bool(tool.description) and len(tool.description) > 200,
                f"{len(tool.description or '')} chars",
            )

        result = await client.call_tool(
            "list_engagements",
            {
                "run_id": run_id,
                "as_of_date": config.PERIOD_END,
                "status": "active",
                "limit": 100,
                "include_portfolio": True,
            },
        )
        checks.add(
            "list_engagements answers over the in-memory client",
            not getattr(result, "is_error", False),
            "ok" if not getattr(result, "is_error", False) else "error",
        )

        payload = result.structured_content or {}
        engagements = payload.get("engagements") or []
        checks.add(
            "the portfolio came back whole in one page",
            len(engagements) == payload.get("total_count"),
            f"{len(engagements)} of {payload.get('total_count')}",
        )
        checks.add(
            "the triage row carries every column the six triggers fire on",
            all(
                key in (engagements[0] if engagements else {})
                for key in (
                    "burn_pct",
                    "health_band",
                    "person_concentration_pct",
                    "end_date",
                    "days_since_last_entry",
                    "margin_pct",
                )
            ),
            "a filter can only fire on what the triage row carries",
        )
        checks.add(
            "include_portfolio returned the block the deck has no other source for",
            bool(payload.get("portfolio", {}).get("clients")),
            f"{len(payload.get('portfolio', {}).get('clients') or [])} clients",
        )

        size = len(json.dumps(payload, default=str).encode())
        checks.add(
            "the triage payload is the size the costing assumed",
            size < 60_000,
            f"{size:,} bytes, roughly {size // 4:,} tokens",
        )

    lines = toollog.recent(run_id)
    checks.add(
        "the call left exactly one tool-call log line, retrievable by run_id",
        len(lines) == 1,
        f"{len(lines)} line(s)",
    )
    if lines:
        checks.add(
            "the log line carries the seven fields the eval reads",
            all(
                key in lines[0]
                for key in (
                    "run_id", "tool", "arguments",
                    "total_count", "returned_count", "latency_ms", "scoring_model_version",
                )
            ),
            f"{sorted(lines[0])}",
        )


def check_provider(checks: Checks, name: str | None) -> None:
    """One round trip, with a tool, on the runner model.

    Asserted through `eval.provider` rather than against a vendor SDK, because what the
    runner needs to be true is that *the seam* answers -- that a tool comes back with an id,
    a name and parsed input, and that usage is reported so a run can be costed rather than
    estimated. Which vendor served it is the thing this indirection exists to stop mattering.
    """
    from eval import provider as provider_mod

    try:
        provider = provider_mod.get(name)
    except Exception as exc:  # noqa: BLE001 - the message is the detail
        checks.add("a provider is configured", False, f"{type(exc).__name__}: {exc}")
        return

    checks.add("a provider is configured", True, provider.name)

    tools = [
        {
            "name": "record_period",
            "description": "Record the review period under discussion.",
            "input_schema": {
                "type": "object",
                "properties": {"period": {"type": "string"}},
                "required": ["period"],
            },
        }
    ]

    try:
        reply = provider.converse(
            model=config.RUNNER,
            system=[{"type": "text", "text": "You record periods. Call the tool."}],
            messages=[{"role": "user", "content": [{"type": "text", "text": "The period is 2026-08."}]}],
            tools=tools,
            max_tokens=2048,
        )
    except Exception as exc:  # noqa: BLE001 - the message is the detail
        checks.add(
            f"{provider.name} answers on {config.RUNNER}",
            False,
            f"{type(exc).__name__}: {str(exc)[:140]}",
        )
        return

    checks.add(f"{provider.name} answers on {config.RUNNER}", True, reply.stop_reason)
    checks.add(
        "tool use comes back in the shape the runner will parse",
        len(reply.tool_uses) == 1
        and bool(reply.tool_uses[0].id)
        and isinstance(reply.tool_uses[0].input, dict),
        json.dumps(reply.tool_uses[0].input) if reply.tool_uses else "no tool_use block",
    )
    checks.add(
        "usage is reported, so the scorecard can cost a run rather than estimate it",
        reply.usage.input_tokens > 0 and reply.usage.output_tokens > 0,
        f"{reply.usage.input_tokens} in, {reply.usage.output_tokens} out, "
        f"${reply.usage.cost(config.RUNNER):.6f}",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--no-reseed", action="store_true")
    parser.add_argument("--no-provider", action="store_true", help="skip the model round trip")
    parser.add_argument("--provider", choices=("anthropic", "bedrock"), default=None)
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args()

    logging.getLogger("bizdata.toolcall").handlers.clear()
    logging.getLogger("bizdata.toolcall").propagate = False

    checks = Checks(SEED)
    asyncio.run(check_bizdata(checks, reseed_first=not args.no_reseed))
    if not args.no_provider:
        check_provider(checks, args.provider)

    return 0 if report(SEED, checks, args.verbose) else 1


if __name__ == "__main__":
    raise SystemExit(main())
