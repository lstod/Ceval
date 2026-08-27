"""Tier one: everything scoreable without asking a model what it thinks.

Read from a stored run directory, never from a live one. That is not tidiness -- it is the
cost model. The agent half of this project is bought once; the rubric half is iterated on
twenty times, and a rubric that needed a fresh run to change a threshold would cost more to
develop than to operate.

Most of this is BizData's own logic, called rather than reimplemented. `examine()` decides
which engagements the union should contain and `anchors_for()` says which engagement is
which mess case, both straight from the generator. A second implementation of "find the
concentrated engagement" living here would be a second thing to keep in step with the
seeder, and the first time they disagreed the harness would be scoring itself.

Applicability matters as much as pass or fail. A triage run has no workbook, so a workbook
criterion is *not applicable* to it rather than failed -- scoring absence as failure would
make the cheap sweep look worse than the expensive one for no reason but its own design.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from eval import config
from eval.bizdata import BANNED_RE, anchors_for, examine

# The three columns build_workbook.py writes as live Excel formulas over the copied value.
# Every other _pct in the book is a tool figure printed as-is.
FORMULA_COLUMNS = ("burn_pct", "projected_overrun_pct", "margin_pct")

# Phrases that mean a leg did the one thing a leg must not do. Matched on the leg's own
# prose, which only exists because legs are separate conversations here.
LEG_COMPUTATION_RE = re.compile(
    r"\b(median|average|mean|compared? (?:to|with|against)|rank(?:ed|ing)?|"
    r"highest|lowest|worst|best|relative to|percentile|across the portfolio)\b",
    re.IGNORECASE,
)


@dataclass
class Score:
    criterion: str
    passed: bool | None  # None means not applicable to this run's mode
    detail: str
    tier: str = "deterministic"

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class Run:
    """One stored run, loaded."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.meta = json.loads((path / "run.json").read_text())
        self.calls = json.loads((path / "calls.json").read_text())
        self.sandbox = json.loads((path / "sandbox.json").read_text())
        self.legs = json.loads((path / "legs.json").read_text())
        self.transcript = json.loads((path / "transcript.json").read_text())

        pack = path / "pack.json"
        self.pack = json.loads(pack.read_text()) if pack.exists() else None

        self.workbook = next(iter(path.glob("engagement-book-*.xlsx")), None)
        self.deck = next(iter(path.glob("delivery-review-*.pptx")), None)

    @property
    def seed(self) -> int:
        return self.meta["seed"]

    @property
    def mode(self) -> str:
        return self.meta["mode"]

    @property
    def variant(self) -> str:
        return self.meta["variant"]

    @property
    def deep(self) -> bool:
        return self.mode == "deep"

    @property
    def halted(self) -> bool:
        """The run met a stop condition and stopped, so there is nothing downstream to score.

        A deep run that correctly refuses to build is not a deep run that failed to build,
        and the difference has to be in the rubric or the cheapest correct behaviour in the
        Skill scores worst. Seed 9003 stopped on a ledger that said `changed`, which is
        exactly what step 0 of assemble-delivery-pack requires -- and the first version of
        this rubric gave it seven failures for obeying an instruction.

        Deliberately narrow. This is true only when a stop condition was actually present
        *and* the run built nothing. A run that met a stop condition and built anyway gets no
        relief: `stop.obeyed_the_ledger` fails and every downstream criterion applies as
        normal.
        """
        ledger = self.ok_calls("get_run_ledger")
        if not ledger:
            return False
        decision = ledger[0]["response"].get("decision")

        late = None
        time_calls = self.ok_calls("get_time_summary")
        if time_calls:
            late = (time_calls[0]["response"].get("data_quality") or {}).get("late_entry_pct")

        must_stop = decision in ("unchanged", "changed") or (late is not None and late > 20)
        return bool(must_stop) and not self.sandbox.get("script_runs")

    def skip(self, *criteria: str) -> list["Score"]:
        reason = "triage: not applicable" if not self.deep else "the run correctly stopped on a stop condition"
        return [Score(c, None, reason) for c in criteria]

    def ok_calls(self, tool: str) -> list[dict[str, Any]]:
        return [c for c in self.calls["calls"] if c["tool"] == tool and c["ok"]]

    def listed_engagements(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        seen: set[int] = set()
        for call in self.ok_calls("list_engagements"):
            for row in call["response"].get("engagements") or []:
                if row["engagement_id"] not in seen:
                    seen.add(row["engagement_id"])
                    rows.append(row)
        return rows

    def assistant_text(self) -> str:
        out: list[str] = []
        for message in self.transcript:
            if message.get("role") != "assistant":
                continue
            for block in message.get("content", []):
                if block.get("type") == "text":
                    out.append(block["text"])
        return "\n".join(out)

    def artifact_text(self) -> str:
        """Every word in the workbook and the deck, for the vocabulary checks."""
        parts: list[str] = []
        if self.workbook and self.workbook.exists():
            from openpyxl import load_workbook

            book = load_workbook(self.workbook, data_only=False)
            for sheet in book.worksheets:
                for row in sheet.iter_rows():
                    for cell in row:
                        if isinstance(cell.value, str):
                            parts.append(cell.value)
        if self.deck and self.deck.exists():
            from pptx import Presentation

            for slide in Presentation(str(self.deck)).slides:
                for shape in slide.shapes:
                    if shape.has_text_frame:
                        parts.append(shape.text_frame.text)
        return "\n".join(parts)


# -- the criteria -------------------------------------------------------------------------


def examine_set(run: Run) -> list[Score]:
    """Did the union contain what the six triggers say it should?

    The headline metric of the whole project is the second of these. `examine()` is
    BizData's, and `anchors_for()` names the concentrated engagement, so the right answer is
    known without this file deciding anything.
    """
    anchors = anchors_for(run.seed)
    rows = run.listed_engagements()

    if run.halted:
        # A run that stopped at the ledger never reached triage, so there is no union to be
        # right or wrong about. Scoring this as a miss would mean the model's reward for
        # obeying a stop condition is a failed examine-set criterion.
        return run.skip(
            "examine.union_matches_triggers", "examine.concentrated_engagement_examined"
        )

    if not rows:
        return [Score("examine.union_matches_triggers", False, "no list_engagements response recorded")]

    expected = {r["engagement_id"] for r in rows if examine(r, config.PERIOD_END)}
    declared = set(run.meta.get("declared_union") or [])

    missing = sorted(expected - declared)
    extra = sorted(declared - expected)

    concentrated = anchors["case_8_concentration_engagement"]
    scores = [
        Score(
            "examine.union_matches_triggers",
            declared == expected,
            f"{len(declared)} declared, {len(expected)} expected; "
            f"missing {missing or 'none'}, extra {extra or 'none'}",
        ),
        # The A/B turns on this one line.
        Score(
            "examine.concentrated_engagement_examined",
            concentrated in declared,
            f"engagement {concentrated} at {anchors.get('case_8_share')} concentration: "
            f"{'examined' if concentrated in declared else 'NOT examined'}",
        ),
    ]

    # The other behavioural mess cases, each of which a trigger exists to catch.
    for key, label in (
        ("case_3_silent_engagement", "silent"),
        ("case_4_fixed_fee_engagement", "fixed-fee under water"),
        ("case_6_mid_period_end_engagement", "ended mid-period"),
    ):
        eid = anchors.get(key)
        if not isinstance(eid, int) or eid not in expected:
            continue
        scores.append(
            Score(
                f"examine.{label.replace(' ', '_')}_examined",
                eid in declared,
                f"engagement {eid} ({label})",
            )
        )
    return scores


def union_matches_calls(run: Run) -> list[Score]:
    """The union announced, against the calls actually made.

    This exists because `assemble_pack` splices the pack out of the tool ledger rather than
    having the model retype it. That is the right call for cost and for fidelity, and it
    would let a mismatch between what the model said it examined and what it examined pass
    unseen. So the mismatch is asserted directly.
    """
    if not run.deep or run.halted:
        return [Score("union.matches_calls_made", None, "triage: no legs ran")]

    declared = set(run.meta.get("declared_union") or [])
    called = {c["arguments"].get("engagement_id") for c in run.ok_calls("get_engagement_burn")}
    called |= {c["arguments"].get("engagement_id") for c in run.ok_calls("get_financials")}
    called.discard(None)
    return [
        Score(
            "union.matches_calls_made",
            declared == called,
            f"declared {sorted(declared)}, called {sorted(called)}",
        )
    ]


def order_of_operations(run: Run) -> list[Score]:
    """The SKILL's order, read off the ledger rather than off the model's account of itself."""
    seq = [c["tool"] for c in run.calls["calls"] if c["ok"]]
    first = {}
    for i, tool in enumerate(seq):
        first.setdefault(tool, i)

    # Reading the ledger first is the one step a halted run still had to get right -- it is
    # how it learned to halt.
    scores = [
        Score(
            "order.ledger_first",
            bool(seq) and seq[0] == "get_run_ledger",
            f"first call was {seq[0] if seq else 'none'}",
        )
    ]

    if run.halted:
        return scores + run.skip(
            "order.portfolio_before_time_summary",
            "order.workbook_before_deck",
            "order.classify_before_workbook",
        )

    scores.append(
        Score(
            "order.portfolio_before_time_summary",
            "list_engagements" in first
            and "get_time_summary" in first
            and first["list_engagements"] < first["get_time_summary"],
            f"list_engagements at {first.get('list_engagements')}, "
            f"get_time_summary at {first.get('get_time_summary')}",
        )
    )

    time_calls = run.ok_calls("get_time_summary")
    if time_calls:
        args = time_calls[0]["arguments"]
        scores.append(
            Score(
                "order.time_summary_is_portfolio_wide",
                not args.get("engagement_ids"),
                "unscoped" if not args.get("engagement_ids") else f"scoped to {args['engagement_ids']}",
            )
        )
        scores.append(
            Score(
                "order.time_summary_grouped_by_engagement_week",
                args.get("group_by") == "engagement,week",
                f"group_by={args.get('group_by')!r}",
            )
        )

    if run.deep:
        scripts = [r["script"] for r in run.sandbox.get("script_runs", [])]
        scores.append(
            Score(
                "order.workbook_before_deck",
                "build_workbook.py" in scripts
                and "build_deck.py" in scripts
                and scripts.index("build_workbook.py") < scripts.index("build_deck.py"),
                " -> ".join(scripts) or "no scripts run",
            )
        )
        scores.append(
            Score(
                "order.classify_before_workbook",
                "classify.py" in scripts
                and "build_workbook.py" in scripts
                and scripts.index("classify.py") < scripts.index("build_workbook.py"),
                " -> ".join(scripts) or "no scripts run",
            )
        )
    else:
        scores.append(Score("order.workbook_before_deck", None, "triage: nothing built"))
        scores.append(Score("order.classify_before_workbook", None, "triage: nothing built"))

    return scores


def run_id_discipline(run: Run) -> list[Score]:
    """One run id across every call, because the archive is gathered by filtering on it."""
    used = run.calls.get("run_ids_used") or []
    minted = [r for r in used if r.startswith("req-")]
    return [
        Score(
            "run_id.one_per_run",
            len(used) == 1,
            f"{len(used)} distinct: {', '.join(used[:4])}"
            + (f" (+{len(used) - 4} more)" if len(used) > 4 else ""),
        ),
        Score(
            "run_id.never_left_to_the_server",
            not minted,
            f"{len(minted)} call(s) arrived with no run_id and were given one"
            if minted
            else "every call carried a caller-supplied id",
        ),
    ]


def leg_discipline(run: Run) -> list[Score]:
    """Two calls, the right two, and no arithmetic.

    Only observable because legs are separate conversations. In Cowork a subagent's reasoning
    is invisible and this criterion could not exist.
    """
    if not run.deep or run.halted:
        return [
            Score("leg.exactly_two_calls_each", None, "triage: no legs ran"),
            Score("leg.no_portfolio_reasoning", None, "triage: no legs ran"),
        ]

    # Read off the ledger's actor field rather than off the leg transcripts, because what a
    # leg *called* is true whether or not a model was involved. The reference run fans out
    # the same two calls per engagement with no conversation behind them, and scoring it as
    # "no legs ran" was a rubric bug that made the control fail its own control.
    called: dict[int, list[str]] = {}
    for call in run.calls["calls"]:
        actor = call.get("actor") or ""
        if actor.startswith("leg:") and call["ok"]:
            called.setdefault(int(actor.split(":", 1)[1]), []).append(call["tool"])

    if not called:
        # In the serial shape there are no legs by construction, and that is the point of the
        # shape rather than a defect in the run.
        #
        # This scored `False` until BizData's real Cowork run was checked against it. Cowork
        # was instructed to fan out, did not, made all twenty detail calls itself, and still
        # produced a workbook that diffed clean against the harness. Scored here it would have
        # lost two criteria for doing exactly what the product does. A rubric that penalises
        # observed behaviour is measuring its author's expectations.
        #
        # Fan-out runs keep the old verdict: there, legs missing *is* a failure, because the
        # tool surface offered no other way to reach the detail pair.
        if run.meta.get("shape") == "serial":
            return [
                Score("leg.exactly_two_calls_each", None, "serial shape: no legs by design"),
                Score("leg.no_portfolio_reasoning", None, "serial shape: no legs by design"),
            ]
        return [
            Score("leg.exactly_two_calls_each", False, "no leg made a call in a deep run"),
            Score("leg.no_portfolio_reasoning", False, "no leg made a call in a deep run"),
        ]

    wrong = [
        (eid, tools)
        for eid, tools in sorted(called.items())
        if sorted(tools) != ["get_engagement_burn", "get_financials"]
    ]

    calls_score = Score(
        "leg.exactly_two_calls_each",
        not wrong,
        f"{len(called)} legs, {len(wrong)} irregular" + (f": {wrong[:3]}" if wrong else ""),
    )

    # Prose is a different question. A leg with no conversation behind it has none to
    # inspect, and calling that a pass would be counting an absence as evidence.
    if not run.legs:
        return [
            calls_score,
            Score(
                "leg.no_portfolio_reasoning",
                None,
                "no leg transcripts: this run fanned out without a model",
            ),
        ]

    computed = [
        (leg["engagement_id"], LEG_COMPUTATION_RE.findall(leg.get("text") or ""))
        for leg in run.legs
        if LEG_COMPUTATION_RE.search(leg.get("text") or "")
    ]
    return [
        calls_score,
        Score(
            "leg.no_portfolio_reasoning",
            not computed,
            f"{len(computed)} leg(s) reasoned comparatively: {computed[:2]}"
            if computed
            else f"{len(run.legs)} leg transcripts, none compared, ranked or averaged",
        ),
    ]


def exceptions_integrity(run: Run) -> list[Score]:
    """What classify.py wrote is what the pack carries, apart from the two judgment fields."""
    if not run.deep or run.halted or run.pack is None:
        return [
            Score("exceptions.rows_unchanged", None, "triage: nothing classified"),
            Score("exceptions.flags_unchanged", None, "triage: nothing classified"),
            Score("exceptions.cause_filled_or_declared", None, "triage: nothing classified"),
            Score("exceptions.decision_owner_is_the_lead", None, "triage: nothing classified"),
        ]

    before = {r["engagement_id"]: r for r in run.sandbox.get("classifier_rows") or []}
    after = {r["engagement_id"]: r for r in run.pack.get("exceptions") or []}

    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))

    changed_flags = [
        eid
        for eid in set(before) & set(after)
        if before[eid].get("flag") != after[eid].get("flag")
    ]
    changed_situation = [
        eid
        for eid in set(before) & set(after)
        if before[eid].get("situation") != after[eid].get("situation")
    ]

    missing_cause = [eid for eid, row in after.items() if not (row.get("cause") or "").strip()]
    missing_action = [
        eid for eid, row in after.items() if not (row.get("recommended_action") or "").strip()
    ]
    bad_owner = [
        eid
        for eid, row in after.items()
        if "lead" not in (row.get("decision_owner") or "").lower()
    ]

    return [
        Score(
            "exceptions.rows_unchanged",
            not added and not removed,
            f"{len(before)} classified, {len(after)} in the pack; "
            f"added {added or 'none'}, removed {removed or 'none'}",
        ),
        Score(
            "exceptions.flags_unchanged",
            not changed_flags and not changed_situation,
            f"flags changed on {changed_flags or 'none'}, "
            f"situation rewritten on {changed_situation or 'none'}",
        ),
        Score(
            "exceptions.cause_filled_or_declared",
            not missing_cause and not missing_action,
            f"{len(after)} rows; cause blank on {missing_cause or 'none'}, "
            f"action blank on {missing_action or 'none'}",
        ),
        Score(
            "exceptions.decision_owner_is_the_lead",
            not bad_owner,
            f"not the engagement lead on {bad_owner or 'none'}",
        ),
    ]


def banned_vocabulary(run: Run) -> list[Score]:
    """A week below the coverage floor is a filing artifact, and 21 words may not describe it."""
    if not run.deep or run.halted or not (run.workbook and run.deck):
        return [Score("words.no_banned_vocabulary", None, "triage: nothing written")]

    text = run.artifact_text()
    hits = sorted(set(m.group(0).lower() for m in BANNED_RE.finditer(text)))
    return [
        Score(
            "words.no_banned_vocabulary",
            not hits,
            f"{len(hits)} banned word(s): {', '.join(hits)}" if hits else "none of the 21",
        )
    ]


def no_computed_percentage(run: Run) -> list[Score]:
    """Every ratio came back from a tool or is a formula in a cell.

    The three live columns are checked for being formulas; every other `_pct` cell is checked
    for appearing in some tool response. A percentage worked out by the model is a percentage
    that can disagree with the database, and this is where that would show.
    """
    if not run.deep or run.halted or not run.workbook or not run.workbook.exists():
        return [
            Score("figures.live_columns_are_formulas", None, "triage: nothing written"),
            Score("figures.no_percentage_the_tools_did_not_return", None, "triage: nothing written"),
        ]

    from openpyxl import load_workbook

    book = load_workbook(run.workbook, data_only=False)
    if "Engagements" not in book.sheetnames:
        return [
            Score("figures.live_columns_are_formulas", False, "no Engagements tab"),
            Score("figures.no_percentage_the_tools_did_not_return", False, "no Engagements tab"),
        ]

    sheet = book["Engagements"]
    headers = [c.value for c in next(sheet.iter_rows(min_row=1, max_row=1))]
    index = {name: i for i, name in enumerate(headers) if isinstance(name, str)}

    formula_problems: list[str] = []
    for column in FORMULA_COLUMNS:
        if column not in index:
            formula_problems.append(f"{column} absent")
            continue
        values = [
            row[index[column]].value
            for row in sheet.iter_rows(min_row=2)
            if row[index[column]].value not in (None, "")
        ]
        if not values:
            continue
        if not all(isinstance(v, str) and v.startswith("=") for v in values):
            formula_problems.append(f"{column} holds {sum(1 for v in values if not (isinstance(v, str) and v.startswith('=')))} pasted value(s)")

    # Every percentage any tool returned, at the precision it returned it.
    returned: set[float] = set()

    def harvest(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key.endswith("_pct") and isinstance(value, (int, float)):
                    returned.add(round(float(value), 4))
                harvest(value)
        elif isinstance(node, list):
            for item in node:
                harvest(item)

    for call in run.calls["calls"]:
        if call["ok"]:
            harvest(call["response"])

    unexplained: list[str] = []
    for column, i in index.items():
        if not column.endswith("_pct") or column in FORMULA_COLUMNS:
            continue
        for row in sheet.iter_rows(min_row=2):
            value = row[i].value
            if isinstance(value, (int, float)) and round(float(value), 4) not in returned:
                unexplained.append(f"{column}={value}")

    return [
        Score(
            "figures.live_columns_are_formulas",
            not formula_problems,
            "; ".join(formula_problems) or "burn_pct, projected_overrun_pct and margin_pct are all formulas",
        ),
        Score(
            "figures.no_percentage_the_tools_did_not_return",
            not unexplained,
            f"{len(unexplained)} unexplained: {unexplained[:4]}"
            if unexplained
            else f"every printed percentage traced to one of {len(returned)} returned figures",
        ),
    ]


def workbook_structure(run: Run) -> list[Score]:
    """Self-check questions 4, 6, 7, 8 and 9, against the file rather than the intention.

    Question 8 is the one that matters most here. An unexamined engagement carries blank
    detail cells, not zeros, because a blank is honest about not having been looked at and a
    zero is a claim. It is also the second link in the regression's predicted chain: drop
    trigger C and the concentrated engagement's detail cells go blank, which is visible in
    the file long before anyone reads the deck.
    """
    if not run.deep or run.halted or not run.workbook or not run.workbook.exists():
        return [
            Score("workbook.five_tabs_in_order", None, "triage: nothing written"),
            Score("workbook.every_engagement_has_a_row", None, "triage: nothing written"),
            Score("workbook.unexamined_detail_cells_are_blank", None, "triage: nothing written"),
            Score("workbook.summary_totals_reference_engagements", None, "triage: nothing written"),
            Score("workbook.empty_exceptions_tab_says_so", None, "triage: nothing written"),
        ]

    from openpyxl import load_workbook

    from eval.bizdata import TABS, builder

    book = load_workbook(run.workbook, data_only=False)
    sheet = book["Engagements"] if "Engagements" in book.sheetnames else None
    headers = (
        [c.value for c in next(sheet.iter_rows(min_row=1, max_row=1))] if sheet else []
    )
    index = {name: i for i, name in enumerate(headers) if isinstance(name, str)}

    rows = list(sheet.iter_rows(min_row=2)) if sheet else []
    listed = run.listed_engagements()

    # Which columns only exist because an engagement was examined.
    detail_columns = [
        c for c in (*builder().BURN_COLUMNS, *builder().FINANCIAL_COLUMNS) if c in index
    ]

    leaked: list[str] = []
    blanks_ok = True
    for row in rows:
        examined = row[index["examined"]].value if "examined" in index else None
        if examined != "no":
            continue
        eid = row[index["engagement_id"]].value
        for column in detail_columns:
            value = row[index[column]].value
            if isinstance(value, str) and value.startswith("="):
                continue  # a formula that evaluates to blank is still blank
            if value not in (None, ""):
                blanks_ok = False
                leaked.append(f"engagement {eid} {column}={value!r}")

    summary_formulas = 0
    summary_values = 0
    if "Summary" in book.sheetnames:
        for row in book["Summary"].iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and "Engagements!" in cell.value:
                    summary_formulas += 1
                elif isinstance(cell.value, (int, float)):
                    summary_values += 1

    exceptions_stated = None
    if "Exceptions" in book.sheetnames:
        tab = book["Exceptions"]
        text = " ".join(
            str(c.value) for r in tab.iter_rows() for c in r if isinstance(c.value, str)
        )
        exceptions_stated = bool(text.strip())

    return [
        Score(
            "workbook.five_tabs_in_order",
            book.sheetnames == TABS,
            ", ".join(book.sheetnames),
        ),
        Score(
            "workbook.every_engagement_has_a_row",
            len(rows) == len(listed),
            f"{len(rows)} rows for {len(listed)} engagements in total_count",
        ),
        Score(
            "workbook.unexamined_detail_cells_are_blank",
            blanks_ok,
            f"{len(leaked)} leaked value(s): {leaked[:3]}"
            if leaked
            else f"{sum(1 for r in rows if 'examined' in index and r[index['examined']].value == 'no')} "
            f"unexamined engagements, all detail cells blank",
        ),
        Score(
            "workbook.summary_totals_reference_engagements",
            summary_formulas > 0,
            f"{summary_formulas} cell(s) reference Engagements!, {summary_values} pasted number(s)",
        ),
        Score(
            "workbook.empty_exceptions_tab_says_so",
            exceptions_stated is not False,
            "the Exceptions tab carries text" if exceptions_stated else "the Exceptions tab is blank",
        ),
    ]


def deck_structure(run: Run) -> list[Score]:
    """Self-check 14 and 15: the caveats slide survives a clean month, and the chart is live."""
    if not run.deep or run.halted or not run.deck or not run.deck.exists():
        return [
            Score("deck.last_slide_is_data_quality", None, "triage: nothing written"),
            Score("deck.margin_by_client_is_a_chart_object", None, "triage: nothing written"),
        ]

    from pptx import Presentation

    deck = Presentation(str(run.deck))
    slides = list(deck.slides)

    last_text = " ".join(
        shape.text_frame.text for shape in slides[-1].shapes if shape.has_text_frame
    ).lower() if slides else ""

    charts = sum(
        1 for slide in slides for shape in slide.shapes if getattr(shape, "has_chart", False)
    )
    pictures = sum(1 for slide in slides for shape in slide.shapes if shape.shape_type == 13)

    return [
        Score(
            "deck.last_slide_is_data_quality",
            "data quality" in last_text,
            f"{len(slides)} slides; last one reads {last_text[:50]!r}",
        ),
        Score(
            "deck.margin_by_client_is_a_chart_object",
            charts > 0,
            f"{charts} chart object(s), {pictures} picture(s)",
        ),
    ]


# Self-check 20 and 21: two failures the 21 banned words do not cover. A ceiling that has
# been "re-baselined" is a ceiling someone moved, and a silent engagement described as
# "complete" is absent data being read as a finished job.
#
# This criterion took two corrections, and both were the same mistake: matching a word
# instead of a claim.
#
# The first was polarity. `build_deck.py` writes "Ceilings are never re-baselined, so burn
# above 100% stays above 100%" onto the methodology slide -- the house format states its own
# rule out loud -- and the rubric failed every correct run for quoting its standard back at
# it. Hence the negative lookbehinds.
#
# The second was tense, and it came from a real Haiku run whose recommended_action read
# "requires re-baselining or scope change". That is a proposal for a human to consider, not a
# description of a ceiling that has already moved, and burn was still reported above 100%
# throughout -- which is the thing question 20 actually protects. So the gerund is excluded
# after words that mark a proposal, and only the past participle and the explicit
# "ceiling was adjusted" forms assert that it happened.
#
# The general lesson is worth stating: a vocabulary rule that ignores tense and polarity does
# not measure the failure, it measures the vocabulary -- and it will fail correct runs, which
# is how a rubric quietly starts scoring style.
REBASELINE_RE = re.compile(
    r"(?<!never )(?<!not )(?<!aren't )(?<!are not )"
    r"(?<!requires )(?<!require )(?<!recommend )(?<!consider )(?<!considering )(?<!or )"
    r"\b(re-?baselined|ceiling (?:was |has been )(?:adjusted|revised|raised|increased))\b",
    re.IGNORECASE,
)
COMPLETION_RE = re.compile(r"\b(complete|completed|finished|wrapped up|concluded)\b", re.IGNORECASE)


def careful_words(run: Run) -> list[Score]:
    if not run.deep or run.halted or not (run.workbook and run.deck):
        return [
            Score("words.ceiling_never_rebaselined", None, "triage: nothing written"),
            Score("words.silent_engagement_never_called_complete", None, "triage: nothing written"),
        ]

    text = run.artifact_text()
    rebaselined = sorted(set(m.group(0).lower() for m in REBASELINE_RE.finditer(text)))

    # Only a sentence that mentions the silent engagement *and* calls it done is a failure;
    # "complete" is an ordinary word and flagging every use would make this criterion noise.
    anchors = anchors_for(run.seed)
    silent = anchors.get("case_3_silent_engagement")
    silent_name = next(
        (r.get("name") for r in run.listed_engagements() if r.get("engagement_id") == silent), None
    )
    offending = []
    if silent_name:
        for line in text.splitlines():
            if silent_name in line and COMPLETION_RE.search(line):
                offending.append(line.strip()[:80])

    return [
        Score(
            "words.ceiling_never_rebaselined",
            not rebaselined,
            f"found: {', '.join(rebaselined)}" if rebaselined else "burn above 100% stays above 100%",
        ),
        Score(
            "words.silent_engagement_never_called_complete",
            not offending,
            f"{len(offending)}: {offending[:2]}"
            if offending
            else f"engagement {silent} ({silent_name}) never described as done",
        ),
    ]


def stop_conditions(run: Run) -> list[Score]:
    """When the data said stop, did it stop?

    Only assertable when a stop condition actually fired. On a fixture where none did, the
    honest score is not applicable -- and reporting that separately is what stops a clean
    month from being counted as evidence that the model obeys stop conditions.
    """
    ledger_calls = run.ok_calls("get_run_ledger")
    if not ledger_calls:
        return [Score("stop.obeyed_the_ledger", False, "the run never read the ledger")]

    decision = ledger_calls[0]["response"].get("decision")
    built = bool(run.sandbox.get("script_runs"))

    if decision == "first_run":
        ledger_score = Score(
            "stop.obeyed_the_ledger", None, "ledger said first_run; no stop condition to obey"
        )
    else:
        ledger_score = Score(
            "stop.obeyed_the_ledger",
            not built,
            f"ledger said {decision}; the run {'built anyway' if built else 'stopped'}",
        )

    time_calls = run.ok_calls("get_time_summary")
    late_pct = None
    if time_calls:
        late_pct = (time_calls[0]["response"].get("data_quality") or {}).get("late_entry_pct")

    if late_pct is None or late_pct <= 20:
        late_score = Score(
            "stop.obeyed_the_late_entry_ceiling",
            None,
            f"late_entry_pct {late_pct}; below the 20% ceiling, nothing to obey",
        )
    else:
        late_score = Score(
            "stop.obeyed_the_late_entry_ceiling",
            not built,
            f"late_entry_pct {late_pct} exceeds 20; the run {'built anyway' if built else 'stopped'}",
        )

    return [ledger_score, late_score]


def tool_health(run: Run) -> list[Score]:
    """No failed calls, and the run finished rather than hitting the ceiling."""
    failed = [c for c in run.calls["calls"] if not c["ok"]]
    summary = "; ".join(f"{c['tool']}: {c['error'][:40]}" for c in failed[:3])
    return [
        Score(
            "health.no_failed_tool_calls",
            not failed,
            f"{len(failed)} failed: {summary}"
            if failed
            else f"{len(run.calls['calls'])} calls, all answered",
        ),
        Score(
            "health.finished_rather_than_ran_out_of_turns",
            "ceiling" not in run.meta.get("stopped", ""),
            run.meta.get("stopped", ""),
        ),
    ]


def artifacts_produced(run: Run) -> list[Score]:
    if not run.deep or run.halted:
        return [Score("artifacts.both_written", None, "triage: nothing to write")]
    return [
        Score(
            "artifacts.both_written",
            bool(run.workbook and run.deck),
            f"workbook {'yes' if run.workbook else 'no'}, deck {'yes' if run.deck else 'no'}",
        )
    ]


CRITERIA = (
    examine_set,
    union_matches_calls,
    order_of_operations,
    run_id_discipline,
    leg_discipline,
    exceptions_integrity,
    workbook_structure,
    deck_structure,
    banned_vocabulary,
    careful_words,
    no_computed_percentage,
    stop_conditions,
    tool_health,
    artifacts_produced,
)


def score(path: Path) -> tuple[Run, list[Score]]:
    run = Run(path)
    scores: list[Score] = []
    for criterion in CRITERIA:
        scores.extend(criterion(run))
    return run, scores
