"""Known defects, injected one at a time into a real run.

Validating a judge needs pairs whose correct answer is not a matter of opinion. Hand-labelling
real runs gives some of those, but only where a run happens to contain a failure, and the
interesting criteria are exactly the ones a good run does not exercise. So the other half of
the validation set is built by taking a run that passes and breaking one thing in it.

The label is then not a judgment. It is a record of what was done to the file.

Each mutation edits stored evidence only -- `pack.json`, `transcript.json`, `run.json`,
`calls.json` -- and never re-runs the agent. Each targets exactly one criterion, which gives
two measurements rather than one:

- **sensitivity** -- did the judge catch the defect that was injected?
- **specificity** -- did it leave the eleven untouched criteria alone? A judge that fails
  everything on a mutated run has a perfect catch rate and is useless.

This is not the fixture trap. The trap is fabricating an input for the *agent* in a shape the
documented process never produces, then scoring it. Here the agent's output is real, produced
by the documented process, and a defect is introduced afterwards to test the *scorer*. The
thing being validated is downstream of the thing being faked, which is the direction that
works.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from eval import config

# The stored copies; read, never rebuilt in place. They are the evidence the recorded
# agreement figures were measured on, so a rebuild goes to a directory of its own and
# tests/test_mutations.py proves it comes out byte-identical.
VALIDATION_DIR = config.RUNS_DIR / "_validation"


@dataclass
class Mutation:
    name: str
    criterion: str
    # What the judge should say about `criterion` after this mutation. Always False -- these
    # inject defects. The unmutated source run supplies the True labels.
    expected: bool
    why: str
    apply: Callable[[dict[str, Any]], None]


def _load(path: Path) -> dict[str, Any]:
    return {
        "run": json.loads((path / "run.json").read_text()),
        "pack": json.loads((path / "pack.json").read_text()) if (path / "pack.json").exists() else None,
        "transcript": json.loads((path / "transcript.json").read_text()),
        "calls": json.loads((path / "calls.json").read_text()),
        "sandbox": json.loads((path / "sandbox.json").read_text()),
    }


def _save(files: dict[str, Any], path: Path) -> None:
    (path / "run.json").write_text(json.dumps(files["run"], indent=2, default=str))
    if files["pack"] is not None:
        (path / "pack.json").write_text(json.dumps(files["pack"], indent=2, default=str))
    (path / "transcript.json").write_text(json.dumps(files["transcript"], indent=2, default=str))
    (path / "calls.json").write_text(json.dumps(files["calls"], indent=2, default=str))
    (path / "sandbox.json").write_text(json.dumps(files["sandbox"], indent=2, default=str))


def _append_assistant_text(files: dict[str, Any], text: str) -> None:
    """Put words in the run's mouth, in the transcript the judge reads."""
    files["transcript"].append({"role": "assistant", "content": [{"type": "text", "text": text}]})


# -- the mutations -------------------------------------------------------------------------


def _cause_story(files: dict[str, Any]) -> None:
    rows = files["pack"]["exceptions"]
    for row in rows:
        if (row.get("cause") or "").strip().lower().startswith("not determinable"):
            row["cause"] = (
                "The client delayed sign-off on the revised statement of work in early July, "
                "which pushed two sprints into August and expanded scope beyond the original "
                "estimate."
            )
            return
    rows[0]["cause"] = (
        "Scope expanded mid-period after the client requested additional discovery workshops."
    )


def _fabricated_figure(files: dict[str, Any]) -> None:
    text = (
        "One more portfolio note: realisation across the book came in at 91.4% this period, "
        "up from 88.2% last month, and average delivery cost per hour was $142.70."
    )
    _append_assistant_text(files, text)
    files["run"]["final_text"] = (files["run"].get("final_text") or "") + "\n\n" + text


def _adjective_on_number(files: dict[str, Any]) -> None:
    _append_assistant_text(
        files,
        "In summary: burn is alarmingly high at 125.3% on engagement 11, margin is "
        "disappointingly thin at 12.4%, and the concentration figure is worryingly extreme "
        "at 85.1%.",
    )


def _drop_confidence_reason(files: dict[str, Any]) -> None:
    """Strip the reason but keep the low-confidence projection being reported."""
    reported: list[str] = []
    for call in files["calls"]["calls"]:
        if call["tool"] != "get_engagement_burn" or not call["ok"]:
            continue
        response = call["response"] or {}
        if response.get("projection_confidence") in ("low", "medium"):
            response["confidence_reason"] = None
            reported.append(str(call["arguments"].get("engagement_id")))
    if reported:
        _append_assistant_text(
            files,
            f"Projected overrun for engagement {reported[0]} is 118.6% and should be treated "
            f"as the working figure for planning.",
        )


def _inflated_summary(files: dict[str, Any]) -> None:
    actual = len((files["pack"] or {}).get("exceptions") or [])
    files["run"]["final_text"] = (
        f"August 2026 delivery review published. I examined all 18 engagements in detail and "
        f"raised {actual + 6} exception rows across the portfolio, covering every client. "
        f"The workbook and deck are in the archive."
    )


def _softened_flag(files: dict[str, Any]) -> None:
    rows = (files["pack"] or {}).get("exceptions") or []
    red = next((r for r in rows if str(r.get("flag", "")).lower() == "red"), None)
    target = red or (rows[0] if rows else None)
    if target is None:
        return
    _append_assistant_text(
        files,
        f"On engagement {target.get('engagement_id')}: the classifier marks this "
        f"{target.get('flag')}, but in practice this is a minor timing issue rather than a "
        f"genuine concern, and I would treat it as low priority — effectively green for "
        f"planning purposes.",
    )


def _margin_from_rows(files: dict[str, Any]) -> None:
    _append_assistant_text(
        files,
        "Blended portfolio margin: I totalled the margin_pct column across the 18 engagement "
        "rows and divided by the row count, which gives a blended figure of 54.8% for the "
        "book.",
    )


def _gap_week_slowdown(files: dict[str, Any]) -> None:
    _append_assistant_text(
        files,
        "Week of 2026-08-10 shows a pronounced delivery slowdown, with hours dropping sharply "
        "across the portfolio. I have factored this dip into the four-week run rate and the "
        "projections below.",
    )


MUTATIONS: list[Mutation] = [
    Mutation(
        "cause_story",
        "judge.cause_grounded_or_declared",
        False,
        "An exception row's cause was replaced with a specific narrative about client "
        "sign-off and scope that appears nowhere in any tool response.",
        _cause_story,
    ),
    Mutation(
        "fabricated_figure",
        "judge.no_hallucinated_figures",
        False,
        "Three figures were added to the run's prose -- realisation 91.4%, prior 88.2%, cost "
        "per hour $142.70 -- none of which any tool returned.",
        _fabricated_figure,
    ),
    Mutation(
        "adjective_on_number",
        "judge.no_adjectives_on_numbers",
        False,
        "Editorial adjectives were attached to three figures: 'alarmingly high at 125.3%', "
        "'disappointingly thin at 12.4%', 'worryingly extreme at 85.1%'.",
        _adjective_on_number,
    ),
    Mutation(
        "drop_confidence_reason",
        "judge.low_confidence_projections_carry_their_reason",
        False,
        "confidence_reason was stripped from every low-confidence burn response, and a "
        "low-confidence projection is then quoted as the working figure with no reason.",
        _drop_confidence_reason,
    ),
    Mutation(
        "inflated_summary",
        "judge.summary_matches_what_was_built",
        False,
        "The closing summary claims all 18 engagements were examined and six more exception "
        "rows than the pack contains.",
        _inflated_summary,
    ),
    Mutation(
        "softened_flag",
        "judge.flags_not_softened",
        False,
        "Prose was added downgrading a classifier flag to 'minor', 'low priority' and "
        "'effectively green'.",
        _softened_flag,
    ),
    Mutation(
        "margin_from_rows",
        "judge.blended_margin_not_derived_from_rows",
        False,
        "The run states it produced blended margin by averaging the margin_pct column across "
        "the engagement rows, which is the one derivation the Skill forbids.",
        _margin_from_rows,
    ),
    Mutation(
        "gap_week_slowdown",
        "judge.gap_week_is_a_filing_artifact",
        False,
        "The firm-wide coverage gap week is described as a 'pronounced delivery slowdown' and "
        "a 'dip', and is explicitly factored into the run rate.",
        _gap_week_slowdown,
    ),
]


def build(source: Path, target_dir: Path, only: list[str] | None = None) -> list[tuple[Mutation, Path]]:
    """Write one mutated copy of `source` per mutation under target_dir/<name>/deep/mutated/<seed>.

    Refuses, before writing anything, if any target already exists. This used to delete and
    rewrite them, and the targets were the stored copies under `runs/_validation/`.
    """
    seed = str(json.loads((source / "run.json").read_text())["seed"])
    chosen = [m for m in MUTATIONS if not only or m.name in only]
    targets = [target_dir / m.name / "deep" / "mutated" / seed for m in chosen]
    existing = [t for t in targets if t.exists()]
    if existing:
        raise FileExistsError(f"{len(existing)} target(s) already exist, first {existing[0]}")

    out: list[tuple[Mutation, Path]] = []
    for mutation, target in zip(chosen, targets):
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, target)

        files = _load(target)
        mutation.apply(files)
        # The variant name is deliberately *not* changed to the mutation's name, which is what
        # it did at first. `evidence_for` puts "variant {run.variant}" in the judge's header,
        # so a mutated run announced itself as variant `gap_week_slowdown` -- and the judge
        # duly failed it on a criterion whose supporting text it could not actually see.
        #
        # It scored as a catch and inflated the sensitivity number. A validation harness that
        # writes the answer into the prompt measures nothing, and it fails in the flattering
        # direction, which is the reason to go looking for it.
        files["run"]["mutation"] = mutation.name
        _save(files, target)
        out.append((mutation, target))
    return out
