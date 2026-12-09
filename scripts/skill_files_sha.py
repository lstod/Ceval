#!/usr/bin/env python3
"""The identity of what a Skill pull request can change in the prompt: four files' bytes.

    scripts/skill_files_sha.py --repo ../BizData --ref HEAD^1          the base commit's files
    scripts/skill_files_sha.py --dir ../BizData                         a checkout, from disk
    scripts/skill_files_sha.py --dir variants/pr-head                   a Ceval overlay
    scripts/skill_files_sha.py --repo bizdata --ref HEAD --write-overlay ceval/variants/pr-head

The system prompt is an environment note, which is fixed for one Ceval commit, then the three
SKILL.md files and house-format's self-check. Equal bytes in those four files therefore mean an
equal prompt, and the skill gate uses this hash to decide whether a pull request changed what
the model is told at all.

Standard library only, and that is the point of the file. Hashing `eval.skills.system_prompt()`
instead would import `eval.bizdata`, which imports the BizData tree's `server.app` and harness
scripts -- so on a pull request, the head's own Python would get to compute the hash that
decides whether the head is measured. Reading bytes through `git show` runs nothing from the
tree it reads.
"""

from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from pathlib import Path

PREFIX = "plugin/skills/"

# The order is part of the hash. Ceval's eval.bizdata.SKILLS names the same three Skills, and
# tests/test_skill_files_sha.py holds the two lists together.
FILES = (
    "plugin/skills/assemble-delivery-pack/SKILL.md",
    "plugin/skills/house-format/SKILL.md",
    "plugin/skills/scope-escalation/SKILL.md",
    "plugin/skills/house-format/assets/self-check.md",
)

MISSING = 3


class Missing(Exception):
    pass


def from_repo(repo: str, ref: str) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for path in FILES:
        done = subprocess.run(
            ["git", "-C", repo, "show", f"{ref}:{path}"], capture_output=True
        )
        if done.returncode != 0:
            raise Missing(
                f"{path} is missing at {ref}: {done.stderr.decode(errors='replace').strip()}"
            )
        out[path] = done.stdout
    return out


def from_dir(root: Path) -> dict[str, bytes]:
    # A BizData checkout keeps the Skills under plugin/skills/; a Ceval overlay keeps them at
    # its top level, as eval/skills.py reads them.
    bizdata = (root / "plugin" / "skills").is_dir()
    out: dict[str, bytes] = {}
    for path in FILES:
        on_disk = root / (path if bizdata else path[len(PREFIX):])
        if not on_disk.is_file():
            raise Missing(f"{path} is missing under {root.name or root}")
        out[path] = on_disk.read_bytes()
    return out


def files_sha(files: dict[str, bytes]) -> str:
    listing = "".join(f"{path}\n{hashlib.sha256(files[path]).hexdigest()}\n" for path in FILES)
    return hashlib.sha256(listing.encode("utf-8")).hexdigest()


def write_overlay(files: dict[str, bytes], dest: Path) -> None:
    # Refused rather than merged: a leftover overlay from another label or an earlier run
    # would put files in the variant that the pull request never had.
    if dest.exists():
        raise FileExistsError(f"refusing to write an overlay into {dest}: it already exists")
    for path in FILES:
        target = dest / path[len(PREFIX):]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(files[path])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--repo", help="a git repository, read with git show")
    source.add_argument("--dir", help="a BizData checkout or a Ceval overlay, read from disk")
    parser.add_argument("--ref", help="the commit to read, with --repo")
    parser.add_argument("--write-overlay", metavar="DEST", help="with --repo: write the four files as a Ceval overlay")
    args = parser.parse_args(argv)

    if args.repo and not args.ref:
        parser.error("--repo needs --ref")
    if args.dir and (args.ref or args.write_overlay):
        parser.error("--ref and --write-overlay go with --repo")

    try:
        files = from_repo(args.repo, args.ref) if args.repo else from_dir(Path(args.dir))
        if args.write_overlay:
            write_overlay(files, Path(args.write_overlay))
    except (Missing, FileExistsError) as exc:
        print(f"skill_files_sha: {exc}", file=sys.stderr)
        return MISSING

    print(files_sha(files))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
