"""The scorecard: a markdown table, and one chart.

The chart has one job, and it is the reason the whole project exists: show that a single
Skill edit moved quality, in a form someone can look at for four seconds and understand. So
the headline is a count of seeds, not a score out of ten. A judge score invites an argument
about the judge; a count of how many of fifteen portfolios lost the concentrated engagement
invites no argument at all, because the answer comes from the seed generator.

Everything else on the card is context around that: which other criteria moved, what each
variant cost, and how far the judge and a human agreed.
"""

from __future__ import annotations

from pathlib import Path

from eval import config
from scorecard import store
from scorecard.store import Row

HEADLINE = "examine.concentrated_engagement_examined"


def _model_slug(model: str) -> str:
    for name in ("haiku-4-5", "sonnet-4-5", "opus-4-5"):
        if name in model:
            return name
    return "none"


def _cell(rows: list[Row]) -> str:
    passed, applicable = store.pass_rate(rows)
    if not applicable:
        return "n/a"
    return f"{passed}/{applicable}"


def markdown(path: Path = store.DEFAULT_PATH) -> str:
    scores = store.latest(path)
    if not scores:
        return "No scores recorded yet. Run `scripts/score.py` over a stored run first.\n"

    variants = sorted({r.variant for r in scores.values()})
    modes = sorted({r.mode for r in scores.values()})
    lines: list[str] = ["# Ceval scorecard", ""]

    # The headline first, as a sentence rather than a row in a table.
    #
    # Scoped to one (mode, model) pair, because the A/B only means anything when both arms
    # were produced by the same runner. A baseline measured on Sonnet against a regression
    # measured on Haiku would show a large effect and attribute it to the Skill edit; the
    # effect would be the model. Preferring the pair that actually has both arms is what
    # keeps that comparison honest.
    def _arms(mode: str, shape: str, model: str) -> dict[str, list[store.Row]]:
        return {
            v: [
                r
                for r in scores.values()
                if r.criterion == HEADLINE
                and r.variant == v
                and r.mode == mode
                and r.shape == shape
                and _model_slug(r.model) == model
            ]
            for v in variants
        }

    candidates = sorted({(r.mode, r.shape, _model_slug(r.model)) for r in scores.values()})
    scoped = [(m, sh, mdl, _arms(m, sh, mdl)) for m, sh, mdl in candidates]
    scoped = [s for s in scoped if any(s[3].values())]
    # Both arms beats one arm; triage beats deep, since triage is the sweep with all 15 seeds.
    scoped.sort(key=lambda s: (sum(1 for v in s[3].values() if v), s[0] == "triage"), reverse=True)

    if scoped:
        mode, shape, model, headline_rows = scoped[0]
        lines.append(f"## The headline — {mode}, {model}, {shape}")
        lines.append("")
        for variant in variants:
            passed, applicable = store.pass_rate(headline_rows.get(variant) or [])
            if applicable:
                lines.append(
                    f"- **{variant}**: the concentrated engagement was examined on "
                    f"**{passed} of {applicable}** seeds."
                )
        baseline = store.pass_rate(headline_rows.get("baseline") or [])
        regression = store.pass_rate(headline_rows.get("regression") or [])
        if baseline[1] and regression[1]:
            lost = baseline[0] - regression[0]
            lines.append("")
            lines.append(
                f"Removing trigger C cost the concentrated engagement its place in the union on "
                f"**{lost} of {regression[1]}** seeds. Every one of those is a deterministic "
                f"comparison against `anchors_for(seed)`; no model was asked for an opinion."
            )
        lines.append("")

    # Sectioned by (mode, model), not by mode alone. A cell reading 6/6 that is really three
    # Haiku runs and three Sonnet runs averages away the entire model-tier finding, and step
    # 3 exists to make that finding visible.
    pairs = sorted({(r.mode, r.shape, _model_slug(r.model)) for r in scores.values()})
    for mode, shape, model in pairs:
        criteria = store.by_criterion(
            mode, path, model=None if model == "none" else model, shape=shape
        )
        criteria = {
            c: {v: rows for v, rows in per.items() if rows}
            for c, per in criteria.items()
            if any(_model_slug(r.model) == model for rows in per.values() for r in rows)
        }
        criteria = {
            c: {
                v: [
                    r
                    for r in rows
                    if _model_slug(r.model) == model and r.mode == mode and r.shape == shape
                ]
                for v, rows in per.items()
            }
            for c, per in criteria.items()
        }
        criteria = {c: {v: rows for v, rows in per.items() if rows} for c, per in criteria.items() if any(per.values())}
        if not criteria:
            continue
        lines.append(f"## {mode.title()} sweep — {model}, {shape}")
        lines.append("")
        section_variants = [v for v in variants if any(v in per for per in criteria.values())]
        header = "| criterion | tier | " + " | ".join(section_variants) + " | moved |"
        lines.append(header)
        lines.append("|---|---|" + "---|" * (len(section_variants) + 1))
        for criterion in sorted(criteria):
            per_variant = criteria[criterion]
            tier = next(iter(next(iter(per_variant.values()))), None)
            tier_name = per_variant[next(iter(per_variant))][0].tier
            cells = [_cell(per_variant.get(v) or []) for v in section_variants]
            rates = []
            for v in section_variants:
                p, a = store.pass_rate(per_variant.get(v) or [])
                rates.append(p / a if a else None)
            moved = ""
            if len(rates) == 2 and None not in rates and rates[0] != rates[1]:
                delta = (rates[1] - rates[0]) * 100
                moved = f"{delta:+.0f} pts"
            lines.append(
                f"| `{criterion}` | {tier_name} | " + " | ".join(cells) + f" | {moved} |"
            )
        lines.append("")

    spend = store.totals(path)
    if spend:
        lines.append("## What it cost")
        lines.append("")
        lines.append("| sweep | runs | input tokens | cached reads | output tokens | USD |")
        lines.append("|---|---|---|---|---|---|")
        grand = 0.0
        for name in sorted(spend):
            bucket = spend[name]
            grand += bucket["cost_usd"]
            lines.append(
                f"| {name} | {bucket['runs']:.0f} | {bucket['input_tokens']:,.0f} | "
                f"{bucket['cache_read_tokens']:,.0f} | {bucket['output_tokens']:,.0f} | "
                f"${bucket['cost_usd']:.4f} |"
            )
        lines.append(f"| **total** | | | | | **${grand:.4f}** |")
        lines.append("")

    return "\n".join(lines)


def chart(path: Path = store.DEFAULT_PATH, out: Path | None = None) -> Path | None:
    """The before/after, as a PNG."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    scores = store.latest(path)
    if not scores:
        return None

    # Scoped to a single (mode, model) pair, for the reason the headline is: pooling a Sonnet
    # baseline with a Haiku one produces a bar that is an average of two different experiments
    # and reads as a single result. Prefer the pair that has both arms, then the widest one.
    def _coverage(mode: str, shape: str, model: str) -> tuple[int, int]:
        rows = [
            r
            for r in scores.values()
            if r.mode == mode and r.shape == shape and _model_slug(r.model) == model
        ]
        return len({r.variant for r in rows}), len({r.seed for r in rows})

    pairs = sorted({(r.mode, r.shape, _model_slug(r.model)) for r in scores.values()})
    if not pairs:
        return None
    mode, shape, model = max(pairs, key=lambda p: _coverage(*p))

    scores = {
        k: r
        for k, r in scores.items()
        if r.mode == mode and r.shape == shape and _model_slug(r.model) == model
    }
    variants = [v for v in ("baseline", "regression") if any(r.variant == v for r in scores.values())]
    if len(variants) < 1:
        return None

    criteria = store.by_criterion(
        mode, path, model=None if model == "none" else model, shape=shape
    )
    criteria = {
        c: {
            v: [
                r
                for r in rows
                if _model_slug(r.model) == model and r.mode == mode and r.shape == shape
            ]
            for v, rows in per.items()
        }
        for c, per in criteria.items()
    }

    # Criteria worth charting: applicable to both variants, and not identical on both. A row
    # that reads 15/15 against 15/15 tells the reader nothing and crowds out the one that
    # does.
    interesting: list[tuple[str, list[float]]] = []
    for criterion in sorted(criteria):
        rates: list[float] = []
        ok = True
        for variant in variants:
            passed, applicable = store.pass_rate(criteria[criterion].get(variant) or [])
            if not applicable:
                ok = False
                break
            rates.append(100.0 * passed / applicable)
        # Everything applicable to both arms, not only what moved. The claim this chart has
        # to support is that removing one trigger broke one thing, and a chart showing only
        # the broken thing cannot support it -- the unchanged rows are the control, and
        # dropping them turns evidence of a localised effect into an assertion of one.
        if ok:
            interesting.append((criterion, rates))

    if not interesting:
        interesting = [
            (c, [100.0 * store.pass_rate(criteria[c].get(v) or [])[0] / max(store.pass_rate(criteria[c].get(v) or [])[1], 1) for v in variants])
            for c in sorted(criteria)
        ][:10]

    interesting.sort(key=lambda item: (item[0] != HEADLINE, item[1][0] - (item[1][-1] if len(item[1]) > 1 else 0)), reverse=False)

    labels = [c for c, _ in interesting]
    height = max(3.2, 0.46 * len(labels) + 2.2)
    fig, ax = plt.subplots(figsize=(12, height))

    y = range(len(labels))
    width = 0.38
    colours = {"baseline": "#2f6f4e", "regression": "#a83232"}
    for i, variant in enumerate(variants):
        offsets = [v + (i - (len(variants) - 1) / 2) * width for v in y]
        values = [rates[i] for _, rates in interesting]
        ax.barh(offsets, values, height=width, label=variant, color=colours.get(variant, "#666666"))

        # Annotate every bar with the underlying fraction. Without this a 0/15 draws as no
        # bar at all, which reads as missing data rather than as total failure -- and total
        # failure is the finding.
        for offset, value, (criterion, _) in zip(offsets, values, interesting):
            passed, applicable = store.pass_rate(criteria[criterion].get(variant) or [])
            inside = value > 22
            ax.text(
                value - 1.5 if inside else value + 1.5,
                offset,
                f"{passed}/{applicable}",
                va="center",
                ha="right" if inside else "left",
                fontsize=7.5,
                color="white" if inside else "#333333",
            )

    ax.set_yticks(list(y))
    ax.set_yticklabels([f"{'* ' if c == HEADLINE else ''}{c}" for c in labels], fontsize=8.5)
    ax.set_xlim(0, 108)
    ax.set_xlabel(f"pass rate across fixture seeds (%) — {mode} sweep, {model}, {shape}")
    ax.set_title(
        "Ceval — one Skill edit, measured\nremoving trigger C (person_concentration_pct > 70) "
        "from step 4 of assemble-delivery-pack",
        fontsize=11,
    )
    # Below the axes rather than inside them. Every unchanged criterion runs to 100, so the
    # only clear space inside the plot is the short end of the bars that failed -- which is
    # exactly what the reader came to see.
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.09 - 0.6 / height), ncol=2, frameon=False)
    ax.grid(axis="x", alpha=0.25)
    ax.set_axisbelow(True)
    fig.tight_layout()

    out = out or config.CEVAL_ROOT / "scorecard" / "scorecard.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=170)
    plt.close(fig)
    return out
