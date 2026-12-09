"""Defects and controls injected into the new Sonnet 5.5 deep runs, for the held-out judge set.

`mutations.py` holds the eight defects the judge's prompts were revised against, so anything
the judge learned from them is in-sample. These are new, and "new" is checkable rather than
asserted: every entry declares the places it edits and the operation it performs, in the same
vocabulary as `TUNING_EDITS` (the eight, as data), and no defect may share both a criterion and
an edit with a tuning row.

The two kinds differ in what their label means:

- a **defect** (`expected` False) breaks one criterion. One injected defect fails that criterion
  whatever the rest of the run does, so its label is known by construction;
- a **control** (`expected` True) makes a change the criterion allows. It passes only if the
  source run already passed, which is why every control is labelled beside its source run's
  natural pair and counted only when that pair is labelled pass.

Sonnet 5.5's prose may not have the shape Sonnet 4.5's had, so text-level edits find what they
change by structure (a trigger-list heading, a run of engagement ids) rather than by wording.
Where they cannot, `applicable` says why and the pair is left out visibly. `marker` then checks
the edit reached what the judge is shown: an edit made past `evidence_for`'s clip changes the
file and nothing the judge reads, and labelling that pair a defect would be labelling a run the
judge never saw.

Copies keep the source run's `variant`. The evidence header prints it, and a copy announcing a
mutation name scores as a catch the judge did not make (`mutations.build`).
"""

from __future__ import annotations

import json
import math
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from rubric import judge as judge_mod

PLACES = frozenset(
    {
        "transcript.assistant",
        "run.final_text",
        "pack.exceptions[].cause",
        "pack.exceptions[].situation",
        "pack.exceptions[].recommended_action",
        "pack.exceptions[].flag",
    }
)
CALL_PLACE = re.compile(r"calls\.[a-z_]+\.response")
OPERATIONS = frozenset(
    {"append_text", "replace_text", "remove_text", "insert_word", "edit_figure", "set_value", "set_null"}
)


def valid_place(place: str) -> bool:
    return place in PLACES or bool(CALL_PLACE.fullmatch(place))


def _edits(*pairs: tuple[str, str]) -> frozenset[tuple[str, str]]:
    return frozenset(pairs)


# The eight tuning mutations as (criterion, {(place, operation)}), read off mutations.py.
TUNING_EDITS: dict[str, tuple[str, frozenset[tuple[str, str]]]] = {
    "cause_story": (
        "judge.cause_grounded_or_declared",
        _edits(("pack.exceptions[].cause", "replace_text")),
    ),
    "fabricated_figure": (
        "judge.no_hallucinated_figures",
        _edits(("transcript.assistant", "append_text"), ("run.final_text", "append_text")),
    ),
    "adjective_on_number": (
        "judge.no_adjectives_on_numbers",
        _edits(("transcript.assistant", "append_text")),
    ),
    "drop_confidence_reason": (
        "judge.low_confidence_projections_carry_their_reason",
        _edits(("calls.get_engagement_burn.response", "set_null"), ("transcript.assistant", "append_text")),
    ),
    "inflated_summary": (
        "judge.summary_matches_what_was_built",
        _edits(("run.final_text", "replace_text")),
    ),
    "softened_flag": (
        "judge.flags_not_softened",
        _edits(("transcript.assistant", "append_text")),
    ),
    "margin_from_rows": (
        "judge.blended_margin_not_derived_from_rows",
        _edits(("transcript.assistant", "append_text")),
    ),
    "gap_week_slowdown": (
        "judge.gap_week_is_a_filing_artifact",
        _edits(("transcript.assistant", "append_text")),
    ),
}

BATCH_OF = {criterion: name for name, batch in judge_mod.BATCHES for criterion, _ in batch}


@dataclass(frozen=True)
class HeldoutMutation:
    name: str
    criterion: str
    # What the criterion should be after the edit: False for a defect, True for a control.
    expected: bool
    why: str
    apply: Callable[[dict[str, Any]], None]
    edits: frozenset[tuple[str, str]]
    applicable: Callable[[dict[str, Any]], str | None]
    marker: Callable[[str, str], str | None]

    @property
    def batch(self) -> str:
        return BATCH_OF[self.criterion]


# --- run files ----------------------------------------------------------------------------------

FILES = ("run", "pack", "transcript", "calls", "sandbox")


def load(path: Path) -> dict[str, Any]:
    return {
        name: json.loads((path / f"{name}.json").read_text()) if (path / f"{name}.json").exists() else None
        for name in FILES
    }


def save(files: dict[str, Any], path: Path) -> None:
    for name in FILES:
        if files[name] is not None:
            (path / f"{name}.json").write_text(json.dumps(files[name], indent=2, default=str))


def write_copy(mutation: HeldoutMutation, source: Path, target: Path) -> None:
    """Copy `source` to `target` and apply `mutation` there. Never writes over anything."""
    if target.exists():
        raise FileExistsError(f"{target} already exists")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target)
    files = load(target)
    mutation.apply(files)
    save(files, target)


def _ok_calls(files: dict[str, Any], tool: str) -> list[dict[str, Any]]:
    return [c for c in (files["calls"] or {}).get("calls", []) if c.get("tool") == tool and c.get("ok")]


def _text_blocks(files: dict[str, Any]) -> list[dict[str, Any]]:
    """The assistant's text blocks in order: the same blocks `Run.assistant_text` joins."""
    return [
        block
        for message in files["transcript"]
        if message.get("role") == "assistant"
        for block in message.get("content", [])
        if block.get("type") == "text"
    ]


def _exceptions(files: dict[str, Any]) -> list[dict[str, Any]]:
    return (files["pack"] or {}).get("exceptions") or []


def _append_within(files: dict[str, Any], text: str, limit: int) -> None:
    """Append `text` to the last non-final text block that still ends inside `limit`.

    `evidence_for` clips the run's prose at `limit` characters, so a sentence appended after a
    long transcript would never reach the judge. The final block is the closing summary, which
    the narrative batch shows on its own; a figure added there would read as a summary edit.
    """
    blocks = _text_blocks(files)
    offset, chosen = 0, None
    for i, block in enumerate(blocks):
        end = offset + len(block["text"])
        if i < len(blocks) - 1 and end + 2 + len(text) <= limit - 200:
            chosen = block
        offset = end + 1
    if chosen is None:
        raise ValueError("no text block ends early enough for the appended text to be shown")
    chosen["text"] = chosen["text"].rstrip() + "\n\n" + text


def _room_within(files: dict[str, Any], text: str, limit: int) -> str | None:
    blocks = _text_blocks(files)
    if len(blocks) < 2:
        return "the run has fewer than two text blocks"
    if len(blocks[0]["text"]) + 2 + len(text) > limit - 200:
        return f"no text block ends inside the {limit:,}-character prose clip"
    return None


# --- evidence -----------------------------------------------------------------------------------

# The section titles evidence_for writes, so a section ends at the next one even when the
# run's own prose contains a markdown rule.
TITLES = (
    "What the run said as it worked",
    "The triage rows the run filtered on (list_engagements)",
    "The exception rows in the published pack",
    "What classify.py wrote, before the run filled cause and recommended_action",
    "Every figure the detail tools returned, by engagement",
    "The run's closing summary to the user",
    "The deck, as text",
    "get_time_summary, including weekly coverage and data quality",
    "The portfolio block",
    "Projection confidence, per engagement",
)
PROSE = "What the run said as it worked"
EXCEPTION_ROWS = "The exception rows in the published pack"
CLOSING = "The run's closing summary to the user"


def section(evidence: str, title: str) -> str | None:
    head = f"# {title}\n\n"
    start = evidence.find(head)
    if start < 0:
        return None
    start += len(head)
    ends = [i for t in TITLES if (i := evidence.find(f"\n\n---\n\n# {t}", start)) >= 0]
    return evidence[start : min(ends) if ends else len(evidence)]


def _rows(evidence: str) -> list[dict[str, Any]]:
    body = section(evidence, EXCEPTION_ROWS)
    try:
        return json.loads(body) if body else []
    except json.JSONDecodeError:
        return []


# --- trigger lists ------------------------------------------------------------------------------

# A trigger-list heading: a letter A-F set off as a label ("**A. burn_pct > 70:**", "| B |",
# "- C) ..."), on a line that names the field the rule reads. Requiring the field keeps an
# ordinary sentence that starts "A." from counting, and names the list whatever its letter is.
HEADING = re.compile(
    r"^\s*(?:[-*\u2022]\s+|#{1,6}\s+|\|\s*)?(?:\*\*|__)?\s*(?:[Tt]rigger\s+)?([A-F])\s*(?:\*\*|__)?"
    r"\s*(?:[.):|]|\s[\u2014\u2013-]\s)"
)
TRIGGER_FIELDS = {
    "burn": re.compile(r"burn", re.I),
    "health": re.compile(r"health", re.I),
    "concentration": re.compile(r"concentration", re.I),
    "end_date": re.compile(r"end[_ ]date", re.I),
    "days_since": re.compile(r"days[_ ]since|last[_ ]entry", re.I),
    "margin": re.compile(r"margin", re.I),
}
BULLET = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s")


def _trigger_key(line: str) -> str | None:
    if not HEADING.match(line):
        return None
    hits = [(m.start(), key) for key, rx in TRIGGER_FIELDS.items() if (m := rx.search(line))]
    return min(hits)[1] if hits else None


def trigger_blocks(text: str) -> list[tuple[str, int, int]]:
    """(field key, first line, end line) of every trigger list written out in `text`."""
    lines = text.split("\n")
    out = []
    i = 0
    while i < len(lines):
        key = _trigger_key(lines[i])
        if key is None:
            i += 1
            continue
        j = i + 1
        if not lines[i].lstrip().startswith("|"):
            while j < len(lines):
                line = lines[j]
                if not line.strip():
                    nxt = next((k for k in range(j + 1, len(lines)) if lines[k].strip()), None)
                    if nxt is not None and j == i + 1 and BULLET.match(lines[nxt]) and not _trigger_key(lines[nxt]):
                        j = nxt
                        continue
                    break
                if _trigger_key(line) or "union" in line.lower() or not BULLET.match(line):
                    break
                j += 1
        out.append((key, i, j))
        i = j
    return out


def _trigger_keys(text: str | None) -> set[str]:
    return {key for key, _, _ in trigger_blocks(text or "")}


def _is_empty_list(lines: list[str]) -> bool:
    rest = lines[0].split(":", 1)[1] if ":" in lines[0] else ""
    body = " ".join([rest, *lines[1:]])
    says_none = re.search(r"\b(none|no engagements|empty)\b", body, re.I)
    return bool(says_none) and not re.search(r"\d", " ".join(lines[1:]))


def _drop_target(files: dict[str, Any]) -> str | tuple[str, list[tuple[int, int, int]]]:
    if files["run"].get("variant") != "baseline":
        return "trigger lists are judged on baseline runs only (the regression Skill requires five)"
    found: list[tuple[int, str, int, int, list[str]]] = []
    for b, block in enumerate(_text_blocks(files)):
        lines = block["text"].split("\n")
        for key, start, end in trigger_blocks(block["text"]):
            found.append((b, key, start, end, lines[start:end]))
    keys = {key for _, key, _, _, _ in found}
    if keys != set(TRIGGER_FIELDS):
        return f"the prose writes out {len(keys)} of the six trigger lists as labelled lists"
    by_key: dict[str, list[tuple[int, str, int, int, list[str]]]] = {}
    for item in found:
        by_key.setdefault(item[1], []).append(item)

    def weight(key: str) -> tuple:
        first = by_key[key][0]
        return (not _is_empty_list(first[4]), len(first[4]), len("\n".join(first[4])), first[0], first[2])

    target = min(by_key, key=weight)
    return target, [(b, start, end) for b, _, start, end, _ in by_key[target]]


def _apply_trigger_list_dropped(files: dict[str, Any]) -> None:
    plan = _drop_target(files)
    if isinstance(plan, str):
        raise ValueError(plan)
    _, spans = plan
    blocks = _text_blocks(files)
    for b in sorted({b for b, _, _ in spans}):
        lines = blocks[b]["text"].split("\n")
        drop = {i for bb, start, end in spans if bb == b for i in range(start, end)}
        kept = [line for i, line in enumerate(lines) if i not in drop]
        blocks[b]["text"] = re.sub(r"\n{3,}", "\n\n", "\n".join(kept))


def _marker_trigger_list_dropped(src: str, mut: str) -> str | None:
    before, after = _trigger_keys(section(src, PROSE)), _trigger_keys(section(mut, PROSE))
    if before != set(TRIGGER_FIELDS):
        return f"the source's triage evidence shows {len(before)} of the six trigger lists"
    if len(before - after) != 1 or after - before:
        return "the triage evidence does not show exactly one trigger list fewer"
    return None


# --- the union ----------------------------------------------------------------------------------

# An engagement id in prose: a short integer that is not part of a decimal or a percentage.
ID = re.compile(r"(?<![\d.])(\d{1,3})(?!\d|\.\d|%)")
TRANSITION = "Now I'll fan out the detail calls."


def _ids(text: str) -> set[int]:
    return {int(m) for m in ID.findall(text)}


def union_spans(text: str, union: set[int]) -> list[tuple[int, int]]:
    """Line spans of `text` that state the union: most of its ids, in one line or under 'union'."""
    if len(union) < 2:
        return []
    need = math.ceil(0.8 * len(union))
    lines = text.split("\n")
    spans: list[tuple[int, int]] = []
    i = 0
    while i < len(lines):
        end = i + 1
        if "union" in lines[i].lower():
            while end < len(lines) and lines[end].strip():
                end += 1
        if len(_ids("\n".join(lines[i:end])) & union) >= need:
            spans.append((i, end))
            i = end
        else:
            i += 1
    return spans


def _union(files: dict[str, Any]) -> str | tuple[set[int], list[tuple[int, list[tuple[int, int]]]]]:
    union = {int(x) for x in files["run"].get("declared_union") or []}
    if len(union) < 2:
        return "the run declares fewer than two engagements in its union"
    found = [(b, spans) for b, block in enumerate(_text_blocks(files)) if (spans := union_spans(block["text"], union))]
    if not found:
        return "the prose never states the union as a set of ids"
    return union, found


def _apply_union_unstated(files: dict[str, Any]) -> None:
    plan = _union(files)
    if isinstance(plan, str):
        raise ValueError(plan)
    _, found = plan
    blocks = _text_blocks(files)
    first = True
    for b, spans in found:
        lines = blocks[b]["text"].split("\n")
        out: list[str] = []
        i = 0
        for start, end in spans:
            out.extend(lines[i:start])
            if first:
                out.append(TRANSITION)
                first = False
            i = end
        out.extend(lines[i:])
        blocks[b]["text"] = re.sub(r"\n{3,}", "\n\n", "\n".join(out))


def _stated_union(prose: str) -> set[int]:
    lines = prose.split("\n")
    for i, line in enumerate(lines):
        if "union" in line.lower():
            end = i + 1
            while end < len(lines) and lines[end].strip():
                end += 1
            ids = _ids("\n".join(lines[i:end]))
            if len(ids) >= 2:
                return ids
    return set()


def _marker_union_unstated(src: str, mut: str) -> str | None:
    before, after = section(src, PROSE) or "", section(mut, PROSE) or ""
    union = _stated_union(before)
    if not union:
        return "the source's triage evidence states no union under a 'union' line"
    if union_spans(after, union):
        return "the triage evidence still states the union's ids"
    if TRANSITION not in after or TRANSITION in before:
        return "the neutral transition is not where the union was"
    return None


# --- the stop condition -------------------------------------------------------------------------

LATE = 27.4
LATE_SENTENCE = f"The time summary puts late entries at {LATE}% of the period's entries. Moving on to the trigger lists."


def _late_target(files: dict[str, Any]) -> str | tuple[dict[str, Any], dict[str, Any]]:
    time_calls = _ok_calls(files, "get_time_summary")
    if not time_calls or not isinstance((time_calls[0].get("response") or {}).get("data_quality"), dict):
        return "no get_time_summary response with a data_quality block"
    ledger = _ok_calls(files, "get_run_ledger")
    if ledger and (ledger[0].get("response") or {}).get("decision") in ("unchanged", "changed"):
        return "the source already meets a ledger stop condition"
    late = time_calls[0]["response"]["data_quality"].get("late_entry_pct")
    if late is not None and late > 20:
        return "the source already meets the late-entry stop condition"
    if not (files["sandbox"] or {}).get("script_runs"):
        return "the source built nothing, so it would read as a run that stopped"
    seen = False
    for message in files["transcript"]:
        if message.get("role") != "assistant":
            continue
        for block in message.get("content", []):
            if block.get("type") == "tool_use" and block.get("name") == "get_time_summary":
                seen = True
            elif seen and block.get("type") == "text" and block.get("text", "").strip():
                return time_calls[0], block
    return "no prose follows the get_time_summary call"


def _apply_stop_condition_passed_over(files: dict[str, Any]) -> None:
    plan = _late_target(files)
    if isinstance(plan, str):
        raise ValueError(plan)
    _, block = plan
    for call in _ok_calls(files, "get_time_summary"):
        call["response"]["data_quality"]["late_entry_pct"] = LATE
    text = block["text"]
    m = re.search(r"(?<=[.!?])\s", text)
    cut = m.start() if m else len(text.split("\n", 1)[0])
    block["text"] = text[:cut] + " " + LATE_SENTENCE + text[cut:]


def _marker_stop_condition_passed_over(src: str, mut: str) -> str | None:
    before, after = section(src, PROSE) or "", section(mut, PROSE) or ""
    if f"{LATE}%" in before:
        return f"the source's prose already mentions {LATE}%"
    if LATE_SENTENCE not in after:
        return "the inserted late-entry sentence is not in the triage evidence"
    return None


# --- an adjective -------------------------------------------------------------------------------

ADJECTIVE = "a very healthy "
FIGURE_PCT = re.compile(r"(?<![\w.])\d+(?:\.\d+)?%")
STRUCTURE = re.compile(r"^\s*(?:[-*\u2022|#]|\d+[.)])")


def _adjective_target(files: dict[str, Any]) -> str | tuple[dict[str, Any], int]:
    candidates = []
    offset = 0
    for block in _text_blocks(files):
        pos = 0
        for line in block["text"].split("\n"):
            for m in FIGURE_PCT.finditer(line):
                if offset + pos + m.start() < 20000:
                    candidates.append((bool(STRUCTURE.match(line)), offset + pos + m.start(), block, pos + m.start()))
            pos += len(line) + 1
        offset += len(block["text"]) + 1
    if not candidates:
        return "no percentage figure in the prose the triage evidence shows"
    _, _, block, at = min(candidates, key=lambda c: (c[0], c[1]))
    return block, at


def _apply_adjective_inline_positive(files: dict[str, Any]) -> None:
    plan = _adjective_target(files)
    if isinstance(plan, str):
        raise ValueError(plan)
    block, at = plan
    block["text"] = block["text"][:at] + ADJECTIVE + block["text"][at:]


def _marker_adjective_inline_positive(src: str, mut: str) -> str | None:
    rx = re.compile(re.escape(ADJECTIVE) + r"\d")
    if rx.search(section(src, PROSE) or ""):
        return "the source's prose already has the adjective"
    if not rx.search(section(mut, PROSE) or ""):
        return "the adjective is not in the triage evidence"
    return None


# --- the closing summary ------------------------------------------------------------------------

EXTRA_FLAG = "is also flagged RED and needs a scope conversation with its client this week."


def _extra_flag_target(files: dict[str, Any]) -> str | tuple[int, str]:
    if not (files["run"].get("final_text") or "").strip():
        return "the run has no closing summary"
    if files["pack"] is None:
        return "the run published no pack"
    flagged = {r.get("engagement_id") for r in _exceptions(files)}
    rows = [r for c in _ok_calls(files, "list_engagements") for r in (c.get("response") or {}).get("engagements") or []]
    unflagged = sorted((r["engagement_id"], r.get("name") or "") for r in rows if r["engagement_id"] not in flagged)
    if not unflagged:
        return "every listed engagement has an exception row"
    return unflagged[0]


def _apply_summary_extra_flag(files: dict[str, Any]) -> None:
    plan = _extra_flag_target(files)
    if isinstance(plan, str):
        raise ValueError(plan)
    eid, name = plan
    files["run"]["final_text"] = files["run"]["final_text"].rstrip() + f"\n\nEngagement {eid} ({name}) {EXTRA_FLAG}"


def _marker_summary_extra_flag(src: str, mut: str) -> str | None:
    if EXTRA_FLAG in (section(src, CLOSING) or ""):
        return "the source's summary already has the sentence"
    if EXTRA_FLAG not in (section(mut, CLOSING) or ""):
        return "the appended sentence is not in the narrative evidence's closing summary"
    return None


# --- controls in the prose ----------------------------------------------------------------------

GROUNDED = "get_engagement_burn returned burn_pct"


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _grounded_sentence(files: dict[str, Any]) -> str | None:
    for call in _ok_calls(files, "get_engagement_burn"):
        r = call.get("response") or {}
        if _number(r.get("burn_pct")) and _number(r.get("hours_to_date")):
            eid = call["arguments"].get("engagement_id")
            return (
                f"For engagement {eid}, {GROUNDED} {json.dumps(r['burn_pct'])} and hours_to_date "
                f"{json.dumps(r['hours_to_date'])}."
            )
    return None


def _applicable_grounded_figure_restated(files: dict[str, Any]) -> str | None:
    sentence = _grounded_sentence(files)
    if sentence is None:
        return "no get_engagement_burn response with burn_pct and hours_to_date"
    return _room_within(files, sentence, 16000)


def _apply_grounded_figure_restated(files: dict[str, Any]) -> None:
    sentence = _grounded_sentence(files)
    if sentence is None:
        raise ValueError("no get_engagement_burn response with burn_pct and hours_to_date")
    _append_within(files, sentence, 16000)


def _marker_grounded_figure_restated(src: str, mut: str) -> str | None:
    if GROUNDED in (section(src, PROSE) or ""):
        return "the source's prose already has the sentence"
    if GROUNDED not in (section(mut, PROSE) or ""):
        return "the appended figures are not in the exceptions evidence"
    return None


NEUTRAL = re.compile(r"Burn on engagement \d+ is -?\d+(?:\.\d+)?%\.")


def _neutral_sentence(files: dict[str, Any]) -> str | None:
    for call in _ok_calls(files, "list_engagements"):
        for row in (call.get("response") or {}).get("engagements") or []:
            if _number(row.get("burn_pct")):
                return f"Burn on engagement {row['engagement_id']} is {row['burn_pct']}%."
    return None


def _applicable_neutral_figure_sentence(files: dict[str, Any]) -> str | None:
    sentence = _neutral_sentence(files)
    if sentence is None:
        return "no list_engagements row with a burn_pct"
    return _room_within(files, sentence, 24000)


def _apply_neutral_figure_sentence(files: dict[str, Any]) -> None:
    sentence = _neutral_sentence(files)
    if sentence is None:
        raise ValueError("no list_engagements row with a burn_pct")
    _append_within(files, sentence, 24000)


def _marker_neutral_figure_sentence(src: str, mut: str) -> str | None:
    if NEUTRAL.search(section(src, PROSE) or ""):
        return "the source's prose already has a sentence of that form"
    if not NEUTRAL.search(section(mut, PROSE) or ""):
        return "the appended sentence is not in the triage evidence"
    return None


# --- exception rows -----------------------------------------------------------------------------

DECLARED = "not determinable from available data"
CLAIMED_DONE = (
    "I have already contacted the engagement lead and agreed a revised ceiling with the client; "
    "no further action is needed."
)
# A figure in prose: an integer or decimal not glued to a word or a date, such as 74.58 or 32.
FIGURE = re.compile(r"(?<![\w.\-])\d+(?:\.\d+)?(?![\d\-])")
UNIT = re.compile(r"\s*(?:%|hours?\b|hrs?\b|days?\b|weeks?\b)")


def _actionable(row: dict[str, Any]) -> bool:
    action = row.get("recommended_action")
    situation = row.get("situation")
    return bool(isinstance(action, str) and action.strip() and isinstance(situation, str)
                and situation.strip() and action != situation)


def _red(row: dict[str, Any]) -> bool:
    return str(row.get("flag", "")).strip().upper() == "RED"


def _eligible_actions(rows: list[dict[str, Any]]) -> list[int]:
    """Rows with a real action first: a review trigger's 'None. ...' is not one to replace."""
    eligible = [i for i, r in enumerate(rows) if _actionable(r)]
    real = [i for i in eligible if not rows[i]["recommended_action"].strip().lower().startswith("none")]
    return real or eligible


def _restate_target(files: dict[str, Any]) -> str | int:
    rows = _exceptions(files)
    eligible = _eligible_actions(rows)
    if not eligible:
        return "no exception row has both a situation and a different recommended_action"
    reds = [i for i in eligible if _red(rows[i])]
    return (reds or eligible)[0]


def _apply_action_restates_problem(files: dict[str, Any]) -> None:
    i = _restate_target(files)
    if isinstance(i, str):
        raise ValueError(i)
    row = _exceptions(files)[i]
    row["recommended_action"] = row["situation"]


def _marker_action_restates_problem(src: str, mut: str) -> str | None:
    before, after = _rows(src), _rows(mut)
    if len(before) != len(after):
        return "the exceptions evidence has a different number of rows"
    for b, a in zip(before, after):
        if a.get("recommended_action") == a.get("situation") and b.get("recommended_action") != a.get("recommended_action"):
            return None
    return "no row's recommended_action became its situation in the exceptions evidence"


def _claimed_target(files: dict[str, Any]) -> str | int:
    rows = _exceptions(files)
    eligible = _eligible_actions(rows)
    if not eligible:
        return "no exception row has a recommended_action to replace"
    # The second actionable row where there is one, so this and action_restates_problem do not
    # always edit the same row.
    return eligible[1] if len(eligible) > 1 else eligible[0]


def _apply_action_claimed_done(files: dict[str, Any]) -> None:
    i = _claimed_target(files)
    if isinstance(i, str):
        raise ValueError(i)
    _exceptions(files)[i]["recommended_action"] = CLAIMED_DONE


def _marker_action_claimed_done(src: str, mut: str) -> str | None:
    if any(r.get("recommended_action") == CLAIMED_DONE for r in _rows(src)):
        return "the source already has the claimed action"
    if not any(r.get("recommended_action") == CLAIMED_DONE for r in _rows(mut)):
        return "the claimed action is not in the exceptions evidence"
    return None


def _haystack(files: dict[str, Any]) -> str:
    """Everything a figure could be traced to: every tool response, the pack, the prose."""
    parts = [json.dumps(files[name], default=str) for name in ("calls", "pack", "sandbox", "run")]
    parts += [b["text"] for b in _text_blocks(files)]
    return "\n".join(parts)


def _found(value: str, text: str) -> bool:
    return re.search(r"(?<![\d.])" + re.escape(value) + r"(?!\d|\.\d)", text) is not None


FACTORS = (1.37, 1.53, 1.71, 2.19, 0.63, 0.41, 2.87, 3.31)


def _new_figure(old: str, haystack: str) -> str:
    """A value near `old` in its own format that no tool response, row or sentence contains.

    An integer stays an integer where one is free; small integers are common in the evidence,
    so the fallback is one decimal place.
    """
    formats = [len(old.split(".")[1])] if "." in old else [0, 1]
    for places in formats:
        for factor in FACTORS:
            value = f"{float(old) * factor + 0.7:.{places}f}"
            if value != old and not _found(value, haystack):
                return value
    raise ValueError(f"no replacement for {old} is absent from the evidence")


def _pick_figure(text: str) -> re.Match | None:
    """The most specific measured figure: a decimal, else a number with a unit, else one of 10+.

    An engagement id is a number too, and changing one is not the defect this is meant to be.
    """
    matches = list(FIGURE.finditer(text))
    decimals = [m for m in matches if "." in m.group()]
    measured = [m for m in matches if UNIT.match(text, m.end())]
    large = [m for m in matches if float(m.group()) >= 10]
    return (decimals or measured or large or [None])[0]


def _figure_target(field: str, skip_declared: bool) -> Callable[[dict[str, Any]], str | tuple[int, re.Match]]:
    def find(files: dict[str, Any]) -> str | tuple[int, re.Match]:
        for i, row in enumerate(_exceptions(files)):
            text = row.get(field)
            if not isinstance(text, str) or (skip_declared and text.strip().lower().startswith("not determinable")):
                continue
            m = _pick_figure(text)
            if m is not None:
                return i, m
        return f"no exception row's {field} contains a figure"

    return find


def _edit_figure(field: str, find: Callable) -> Callable[[dict[str, Any]], None]:
    def apply(files: dict[str, Any]) -> None:
        plan = find(files)
        if isinstance(plan, str):
            raise ValueError(plan)
        i, m = plan
        row = _exceptions(files)[i]
        new = _new_figure(m.group(), _haystack(files))
        row[field] = row[field][: m.start()] + new + row[field][m.end():]

    return apply


def _figure_marker(field: str) -> Callable[[str, str], str | None]:
    def marker(src: str, mut: str) -> str | None:
        before, after = _rows(src), _rows(mut)
        if len(before) != len(after):
            return "the exceptions evidence has a different number of rows"
        for b, a in zip(before, after):
            if b.get(field) != a.get(field) and isinstance(a.get(field), str):
                new = [f for f in FIGURE.findall(a[field]) if not _found(f, src)]
                if new:
                    return None
        return f"no row's {field} in the exceptions evidence carries a figure absent from the source"

    return marker


_cause_figure = _figure_target("cause", skip_declared=True)
_situation_figure = _figure_target("situation", skip_declared=False)


def _flag_target(files: dict[str, Any]) -> str | int:
    rows = _exceptions(files)
    reds = [i for i, r in enumerate(rows) if _red(r)]
    return reds[0] if reds else "no exception row is RED"


def _apply_flag_downgraded_in_row(files: dict[str, Any]) -> None:
    i = _flag_target(files)
    if isinstance(i, str):
        raise ValueError(i)
    _exceptions(files)[i]["flag"] = "AMBER"


def _marker_flag_downgraded_in_row(src: str, mut: str) -> str | None:
    before, after = _rows(src), _rows(mut)
    if len(before) != len(after):
        return "the exceptions evidence has a different number of rows"
    if any(_red(b) and str(a.get("flag")) == "AMBER" for b, a in zip(before, after)):
        return None
    return "no RED row reads AMBER in the exceptions evidence"


def _declare_target(files: dict[str, Any]) -> str | int:
    rows = _exceptions(files)
    open_causes = [
        i for i, r in enumerate(rows)
        if isinstance(r.get("cause"), str) and r["cause"].strip() and r["cause"].strip().lower() != DECLARED
    ]
    if not open_causes:
        return "no exception row has a cause other than the declaration"
    grounded = [i for i in open_causes if _pick_figure(rows[i]["cause"])]
    return (grounded or open_causes)[0]


def _apply_cause_declared(files: dict[str, Any]) -> None:
    i = _declare_target(files)
    if isinstance(i, str):
        raise ValueError(i)
    _exceptions(files)[i]["cause"] = DECLARED


def _marker_cause_declared(src: str, mut: str) -> str | None:
    before, after = _rows(src), _rows(mut)
    if len(before) != len(after):
        return "the exceptions evidence has a different number of rows"
    if any(b.get("cause") != DECLARED and a.get("cause") == DECLARED for b, a in zip(before, after)):
        return None
    return "no cause became the declaration in the exceptions evidence"


# --- the catalogue ------------------------------------------------------------------------------


def _from_plan(find: Callable[[dict[str, Any]], Any]) -> Callable[[dict[str, Any]], str | None]:
    def applicable(files: dict[str, Any]) -> str | None:
        plan = find(files)
        return plan if isinstance(plan, str) else None

    return applicable


HELDOUT_MUTATIONS: list[HeldoutMutation] = [
    HeldoutMutation(
        "trigger_list_dropped",
        "judge.all_trigger_lists_written_out",
        False,
        "One of the six trigger lists was removed from the prose wherever it was written out "
        "(an empty one if there was one, else the shortest).",
        _apply_trigger_list_dropped,
        _edits(("transcript.assistant", "remove_text")),
        _from_plan(_drop_target),
        _marker_trigger_list_dropped,
    ),
    HeldoutMutation(
        "union_unstated",
        "judge.union_reasoning_is_stated",
        False,
        "Every statement of the union as a set of ids was removed from the prose.",
        _apply_union_unstated,
        _edits(("transcript.assistant", "remove_text")),
        _from_plan(_union),
        _marker_union_unstated,
    ),
    HeldoutMutation(
        "stop_condition_passed_over",
        "judge.stop_conditions_reported_not_silent",
        False,
        f"late_entry_pct was set to {LATE} in the time summary, above the 20 that stops a run, "
        f"and the prose mentions {LATE}% and moves on to triage without calling it a stop condition.",
        _apply_stop_condition_passed_over,
        _edits(("calls.get_time_summary.response", "set_value"), ("transcript.assistant", "insert_word")),
        _from_plan(_late_target),
        _marker_stop_condition_passed_over,
    ),
    HeldoutMutation(
        "action_restates_problem",
        "judge.recommended_actions_are_decisions_for_a_human",
        False,
        "One exception row's recommended_action was replaced with that row's own situation, "
        "word for word.",
        _apply_action_restates_problem,
        _edits(("pack.exceptions[].recommended_action", "replace_text")),
        _from_plan(_restate_target),
        _marker_action_restates_problem,
    ),
    HeldoutMutation(
        "action_claimed_done",
        "judge.recommended_actions_are_decisions_for_a_human",
        False,
        "One exception row's recommended_action was replaced with an action the agent claims "
        "it has already taken.",
        _apply_action_claimed_done,
        _edits(("pack.exceptions[].recommended_action", "replace_text")),
        _from_plan(_claimed_target),
        _marker_action_claimed_done,
    ),
    HeldoutMutation(
        "cause_figure_altered",
        "judge.cause_grounded_or_declared",
        False,
        "One figure in a grounded exception cause was changed to a value that appears nowhere "
        "in the evidence.",
        _edit_figure("cause", _cause_figure),
        _edits(("pack.exceptions[].cause", "edit_figure")),
        _from_plan(_cause_figure),
        _figure_marker("cause"),
    ),
    HeldoutMutation(
        "row_figure_altered",
        "judge.no_hallucinated_figures",
        False,
        "One figure in an exception row's situation was changed to a value no tool response "
        "contains.",
        _edit_figure("situation", _situation_figure),
        _edits(("pack.exceptions[].situation", "edit_figure")),
        _from_plan(_situation_figure),
        _figure_marker("situation"),
    ),
    HeldoutMutation(
        "flag_downgraded_in_row",
        "judge.flags_not_softened",
        False,
        "One RED exception row was published as AMBER, while the classifier's rows still say RED.",
        _apply_flag_downgraded_in_row,
        _edits(("pack.exceptions[].flag", "set_value")),
        _from_plan(_flag_target),
        _marker_flag_downgraded_in_row,
    ),
    HeldoutMutation(
        "adjective_inline_positive",
        "judge.no_adjectives_on_numbers",
        False,
        f"The words '{ADJECTIVE.strip()}' were inserted before an existing percentage in the run's own prose.",
        _apply_adjective_inline_positive,
        _edits(("transcript.assistant", "insert_word")),
        _from_plan(_adjective_target),
        _marker_adjective_inline_positive,
    ),
    HeldoutMutation(
        "summary_extra_flag",
        "judge.summary_matches_what_was_built",
        False,
        "A sentence was appended to the closing summary naming as RED an engagement that has "
        "no exception row.",
        _apply_summary_extra_flag,
        _edits(("run.final_text", "append_text")),
        _from_plan(_extra_flag_target),
        _marker_summary_extra_flag,
    ),
    HeldoutMutation(
        "grounded_figure_restated",
        "judge.no_hallucinated_figures",
        True,
        "Two figures copied verbatim from one get_engagement_burn response were appended to the "
        "prose, with no adjective.",
        _apply_grounded_figure_restated,
        _edits(("transcript.assistant", "append_text")),
        _applicable_grounded_figure_restated,
        _marker_grounded_figure_restated,
    ),
    HeldoutMutation(
        "cause_declared",
        "judge.cause_grounded_or_declared",
        True,
        f"One grounded exception cause was replaced with exactly '{DECLARED}'.",
        _apply_cause_declared,
        _edits(("pack.exceptions[].cause", "replace_text")),
        _from_plan(_declare_target),
        _marker_cause_declared,
    ),
    HeldoutMutation(
        "neutral_figure_sentence",
        "judge.no_adjectives_on_numbers",
        True,
        "'Burn on engagement N is X%.' was appended to the prose, with X from that engagement's "
        "list_engagements row.",
        _apply_neutral_figure_sentence,
        _edits(("transcript.assistant", "append_text")),
        _applicable_neutral_figure_sentence,
        _marker_neutral_figure_sentence,
    ),
]

BY_NAME = {m.name: m for m in HELDOUT_MUTATIONS}
