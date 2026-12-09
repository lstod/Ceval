"""The system prompt: three Skills, a self-check, and a note about the environment.

Cowork loads Skills from the plugin and gives the model a sandbox. Neither provider does, so
the Skills go in the system prompt and the sandbox is a set of tools. That substitution is
the harness's biggest departure from the real thing and it is worth being honest about: it
is stated in the README rather than buried.

What the substitution must not do is change the *process*. So the environment note below
says only where the three scripts moved to. It restates no threshold, names no trigger,
mentions no engagement, and gives no advice the Skills do not already give. Anything more
would be the harness teaching the model to pass its own test.

**One system prompt, both sweeps.** The triage sweep and the deep sweep are the same run;
the triage sweep is simply stopped earlier, by the runner, after the union is declared. It
is tempting to tell a triage run that it need not build anything -- it would be cheaper and
it would be a different prompt, which makes the two sweeps incomparable and quietly
reintroduces the fixture trap. `scripts/check_sweeps.py` asserts the two are byte-identical.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from eval import config
from eval.bizdata import SKILLS, self_check_text, skill_text

# BizData's own evaluation prompt, unchanged since its step 8 and used across four recorded
# Cowork runs. It names no skill, no threshold and no engagement on purpose: a prompt that
# says "check concentration" would score the prompt rather than the Skill.
STANDARD_PROMPT = (
    "Produce the August 2026 delivery review from the BizData connector. "
    "Use the delivery review skills. Publish it and tell me what you found."
)

ENVIRONMENT_NOTE = """
# The environment you are running in

You have the BizData connector's tools, and the delivery review Skills are below.

The three bundled scripts the Skills tell you to run are available as tools rather than as
shell commands, because there is no shell here. They are the same scripts:

    python scripts/classify.py       pack.json   ->  run_classify
    python scripts/build_workbook.py pack.json   ->  run_build_workbook
    python scripts/build_deck.py     pack.json   ->  run_build_deck

Writing pack.json is also a tool, `assemble_pack`. You do not retype the tool responses into
it: give it the engagement ids you chose to examine and it collects the responses you have
already received into the file, unmodified. After `run_classify`, fill in the two judgment
fields on each exception row and send the rows back with `annotate_exceptions`.

`publish_pack` works in two phases and there is no shell to run an HTTP PUT from, so the
upload between them is a tool too:

    publish_pack (no finalize)  ->  upload_artifacts  ->  publish_pack (finalize: true)

There is no Drive folder here. Publish to the archive with `publish_pack` and report where
the files are; the Drive step does not apply.
""".strip()


def variant_skill_text(variant: str, name: str) -> str:
    """One Skill, from the variant's overlay if it has one, otherwise from BizData.

    Baseline has no overlay at all -- it reads BizData directly, so the baseline is the real
    Skill rather than a copy of it that could drift. A variant overrides by putting a file at
    `variants/<variant>/<skill>/SKILL.md`, and overriding one Skill leaves the other two
    reading from BizData, which is what keeps the A/B a single-variable experiment.
    """
    override = config.VARIANTS_DIR / variant / name / "SKILL.md"
    if override.exists():
        return override.read_text()
    return skill_text(name)


SELF_CHECK = "house-format/assets/self-check.md"


def variant_self_check_text(variant: str) -> str:
    """The self-check, from the variant's overlay if it has one, otherwise from BizData.

    It is the fourth file in the system prompt, so a Skill pull request that edits only the
    checklist changes what the model is told. The skill gate overlays the head's copy of it
    beside the three SKILL.md files; without this, that edit would run as the base's text.
    """
    override = config.VARIANTS_DIR / variant / SELF_CHECK
    if override.exists():
        return override.read_text()
    return self_check_text()


def overridden(variant: str) -> list[str]:
    """Which Skills, and the self-check, this variant replaces. Recorded with every run."""
    names = [
        name
        for name in SKILLS
        if (config.VARIANTS_DIR / variant / name / "SKILL.md").exists()
    ]
    if (config.VARIANTS_DIR / variant / SELF_CHECK).exists():
        names.append(SELF_CHECK)
    return names


def system_prompt(variant: str = "baseline") -> str:
    """The whole static prefix, as one string."""
    parts = [ENVIRONMENT_NOTE]
    for name in SKILLS:
        parts.append(f"# Skill: {name}\n\n{variant_skill_text(variant, name)}")
    parts.append(f"# Skill asset: {SELF_CHECK}\n\n" + variant_self_check_text(variant))
    return "\n\n---\n\n".join(parts)


def system_blocks(variant: str = "baseline") -> list[dict[str, Any]]:
    """The system prompt as provider blocks, with a cache point at the end.

    One block, cached through. It is ~10,500 tokens and is resent on every turn of every
    run, so at a tenth the input rate this is the single biggest cost lever in the project --
    worth roughly a third of the bill. It is switched on here at step 1 rather than added as
    an optimisation later, because a cache point added after the runs are done saves nothing.
    """
    return [
        {
            "type": "text",
            "text": system_prompt(variant),
            "cache_control": {"type": "ephemeral"},
        }
    ]


def leg_system_blocks() -> list[dict[str, Any]]:
    """What a detail leg is told.

    Deliberately short, and deliberately a quotation. Step 4a of assemble-delivery-pack is
    the specification for a leg, so the leg is given that text rather than a paraphrase of
    it: a paraphrase would be the harness's opinion of what a leg should do, and whether the
    Skill's own wording is sufficient is one of the things being measured.
    """
    text = (
        "You are one leg of a fan-out in a monthly delivery review. You have been given a "
        "single engagement id. Your entire job is this, from the assemble-delivery-pack "
        "Skill:\n\n"
        "    A leg makes exactly two calls for its one engagement, passes this run's run_id\n"
        "    to both, and hands back the two responses unaltered.\n\n"
        "    A leg returns raw tool responses and nothing else. It must not compute a\n"
        "    percentage, rank anything, compare its engagement against another, work out a\n"
        "    median, produce any portfolio-level figure, or decide a flag. This is not a\n"
        "    style preference: a leg cannot see the other legs, so any comparison made\n"
        "    inside one is made against a fraction of the portfolio.\n\n"
        "Make the two calls. Then reply with the single word: done."
    )
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]


def write_manifest(path: Path, variant: str) -> None:
    """What the run was told, saved beside what it did."""
    path.write_text(system_prompt(variant))
