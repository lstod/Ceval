"""An append-only JSONL of every score ever recorded.

Append-only because the interesting question is almost always a comparison, and a store that
overwrote would answer "how does it score now" while losing "how did it score before the
change" -- which is the only question this project was built to answer.

One line per (variant, seed, mode, criterion). Cost rides along on every line rather than
living in a separate file, because "the regression variant scored eight percent cheaper and
missed the concentrated engagement on thirteen of fifteen seeds" is a better sentence than
either half alone, and it can only be said if both halves are in the same row.

Reading takes the last line for each key, so re-scoring a stored run supersedes the earlier
score without destroying it. `history()` still has both.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

from eval import config

DEFAULT_PATH = config.CEVAL_ROOT / "scorecard" / "scores.jsonl"


@dataclass
class Row:
    variant: str
    seed: int
    mode: str
    criterion: str
    tier: str
    passed: bool | None
    detail: str = ""
    model: str = ""
    shape: str = "fanout"
    provider: str = ""
    cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    judge_reason: str = ""
    recorded_at: float = field(default_factory=time.time)

    @property
    def key(self) -> tuple[str, int, str, str, str]:
        # Model and shape are part of the key for the same reason they are part of the run
        # path: a Haiku result and a Sonnet result on the same seed are two results, and so
        # are a fan-out result and a serial one.
        return (self.variant, self.seed, self.mode, self.model, self.shape, self.criterion)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def append(rows: Iterable[Row], path: Path = DEFAULT_PATH) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("a") as handle:
        for row in rows:
            handle.write(json.dumps(row.as_dict(), default=str) + "\n")
            count += 1
    return count


def history(path: Path = DEFAULT_PATH) -> list[Row]:
    if not path.exists():
        return []
    out: list[Row] = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        out.append(Row(**json.loads(line)))
    return out


def latest(path: Path = DEFAULT_PATH) -> dict[tuple[str, int, str, str, str, str], Row]:
    """The current score for every key, last write wins."""
    out: dict[tuple[str, int, str, str, str, str], Row] = {}
    for row in history(path):
        out[row.key] = row
    return out


def by_criterion(
    mode: str | None = None,
    path: Path = DEFAULT_PATH,
    model: str | None = None,
    shape: str | None = None,
) -> dict[str, dict[str, list[Row]]]:
    """criterion -> variant -> rows, which is the shape both the table and the chart want."""
    out: dict[str, dict[str, list[Row]]] = {}
    for row in latest(path).values():
        if mode and row.mode != mode:
            continue
        if model and model not in row.model:
            continue
        if shape and row.shape != shape:
            continue
        out.setdefault(row.criterion, {}).setdefault(row.variant, []).append(row)
    return out


def pass_rate(rows: list[Row]) -> tuple[int, int]:
    """Passes and applicable count. Not-applicable rows are excluded from both.

    A triage run has no workbook, so a workbook criterion is not applicable to it. Counting
    that as a failure would make the cheap sweep look worse than the expensive one purely
    because of how it was designed, and the comparison would be meaningless.
    """
    applicable = [r for r in rows if r.passed is not None]
    return sum(1 for r in applicable if r.passed), len(applicable)


def totals(path: Path = DEFAULT_PATH) -> dict[str, dict[str, float]]:
    """Cost per (variant, mode), counted once per run rather than once per criterion."""
    seen: set[tuple[str, int, str]] = set()
    out: dict[str, dict[str, float]] = {}
    for row in latest(path).values():
        key = (row.variant, row.seed, row.mode, row.model, row.shape)
        if key in seen:
            continue
        seen.add(key)
        slug = next((n for n in ("haiku-4-5", "sonnet-4-5", "opus-4-5") if n in row.model), "none")
        bucket = out.setdefault(f"{row.variant}/{row.mode}/{row.shape}/{slug}", {"runs": 0, "cost_usd": 0.0, "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0})
        bucket["runs"] += 1
        bucket["cost_usd"] += row.cost_usd
        bucket["input_tokens"] += row.input_tokens
        bucket["output_tokens"] += row.output_tokens
        bucket["cache_read_tokens"] += row.cache_read_tokens
    return out
