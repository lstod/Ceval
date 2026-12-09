"""Shared by tests/test_heldout_*.py: a temporary repository for heldout.ROOT, and the CLI."""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import re
import subprocess
from pathlib import Path

CEVAL = Path(__file__).resolve().parents[3]
FIXTURES = Path(__file__).resolve().parent

# The real first freeze's commit. heldout.FIRST_FREEZE_COMMIT is patched to temp commits, so the
# judge files are always copied from this one.
REAL_FIRST_FREEZE = "31fadc360710fe8f68a975d943ffb20921d91c50"
JUDGE_COPIES = ("rubric/judge.py", "eval/provider.py", "rubric/deterministic.py")
PRIOR_RUN = "runs/triage/fanout/sonnet-4-5/9001/notes.json"


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()


def real_bytes(rel: str, commit: str = REAL_FIRST_FREEZE) -> bytes:
    """`rel` as committed at `commit` in the real repository, byte for byte."""
    return subprocess.run(["git", "show", f"{commit}:{rel}"], cwd=CEVAL, capture_output=True, check=True).stdout


def init_repo(root: Path, judge: bool = False) -> Path:
    """An empty repository with one commit on `main`, authored as nobody in particular.

    With `judge`, that commit also holds the judge files as the real first freeze committed them,
    so the temp first freeze hashes to the real first sha once heldout.JUDGE_ROOT points here, and
    `PRIOR_RUN`, a file under runs/ that exists before any branch.
    """
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "test")
    git(root, "config", "user.email", "test@example.invalid")
    git(root, "config", "commit.gpgsign", "false")
    (root / ".keep").write_text("")
    paths = [".keep"]
    if judge:
        for rel in JUDGE_COPIES:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_bytes(real_bytes(rel))
        (root / PRIOR_RUN).parent.mkdir(parents=True, exist_ok=True)
        (root / PRIOR_RUN).write_text("{}\n")
        paths += [*JUDGE_COPIES, PRIOR_RUN]
    commit(root, "root", *paths)
    return root


def commit(root: Path, message: str, *paths: str, date: str | None = None) -> str:
    """Commit exactly `paths`; `date` (e.g. "2026-12-09T00:00:00Z") pins both git dates."""
    git(root, "add", "--", *paths)
    env = dict(os.environ)
    if date:
        env["GIT_COMMITTER_DATE"] = date
        env["GIT_AUTHOR_DATE"] = date
    subprocess.run(
        ["git", "commit", "-q", "-m", message, "--", *paths],
        cwd=root, capture_output=True, text=True, check=True, env=env,
    )
    return git(root, "rev-parse", "HEAD")


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


def in_sample(root: Path, no_verdict: int = 0) -> None:
    write_json(
        root / "rubric" / "validation" / "agreement-sonnet-5-5.json",
        {"summary": {"judge_model": "claude-sonnet-5-5", "no_verdict": no_verdict}, "rows": []},
    )


# Stored Sonnet 4.5 deep runs standing in for the Sonnet 5.5 sources, read-only: each is copied.
STAND_INS = {
    ("baseline", 9016): "runs/baseline/deep/fanout/sonnet-4-5/9002",
    ("regression", 9016): "runs/regression/deep/fanout/sonnet-4-5/9002",
    ("baseline", 9017): "runs/baseline/deep/fanout/sonnet-4-5/9003",
    ("regression", 9017): "runs/regression/deep/fanout/sonnet-4-5/9003",
}


def add_sources(root: Path, seeds=(9016, 9017)) -> list[str]:
    """Copy the stand-ins in as `sonnet-5-5` runs of `seeds`, rewriting seed and model only."""
    import shutil

    added = []
    for (variant, seed), src in STAND_INS.items():
        if seed not in seeds:
            continue
        rel = f"runs/{variant}/deep/fanout/sonnet-5-5/{seed}"
        shutil.copytree(CEVAL / src, root / rel)
        meta = json.loads((root / rel / "run.json").read_text())
        meta.update(seed=seed, model="claude-sonnet-5-5")
        write_json(root / rel / "run.json", meta)
        added.append(rel)
    return added


def stage(root: Path, *, build: bool = False, commit_build: bool = True, build_date: str | None = None,
          labelled: bool = False, labels=None) -> Path:
    """A repository at `root` taken through freeze, the marked sources and the dry run, each
    committed, then optionally the build and both labellers' attempts on every chunk.

    `main` holds the judge files as first frozen (root commit) and the in-sample result; everything
    after it is on a `judge-heldout` branch, so `git merge-base main HEAD` is that commit, as on the
    real branch.

    `labels(labeller, chunk, ids)` gives a chunk's label rows; every case passes by default.
    The caller has pointed heldout.ROOT at `root`. Build is dated 2026-12-09T09:00:30Z when
    labelled, before the fixture transcripts' 10:05 UTC start.
    """
    from rubric.validation import heldout

    init_repo(root, judge=True)
    in_sample(root)
    commit(root, "in-sample result", heldout.IN_SAMPLE)
    git(root, "checkout", "-q", "-b", "judge-heldout")
    heldout.freeze()
    commit(root, "freeze", heldout.FREEZE)
    add_sources(root)
    heldout.mark([9016, 9017])
    commit(root, "runs", "runs")
    heldout.dryrun()
    commit(root, "dry run", heldout.DRYRUN)
    if build or labelled:
        heldout.build()
        if commit_build or labelled:
            commit(root, "build", heldout.SET, heldout.SHA, heldout.BUILD, heldout.COPIES, heldout.BLIND,
                   date=build_date or (BUILD_DATE if labelled else None))
    if labelled:
        for labeller in heldout.LABELLERS:
            for n, ids in heldout.read_chunks().items():
                rows = labels(labeller, int(n), ids) if labels else None
                session(root.parent / "sessions", labeller, int(n), labels=rows)
        commit(root, "labels", heldout.LABELS)
    return root


BUILD_DATE = "2026-12-09T09:00:30Z"


TRANSCRIPTS = FIXTURES / "transcripts"
FIXTURE_TIME = "Wednesday, Dec 9, 2026, 3:05 AM (UTC-7)"


def _fill(value, subs: dict[str, str]):
    if isinstance(value, str):
        for key, text in subs.items():
            value = value.replace(key, text)
        return value
    if isinstance(value, list):
        return [_fill(v, subs) for v in value]
    if isinstance(value, dict):
        return {k: _fill(v, subs) for k, v in value.items()}
    return value


def transcript(fixture: str, where: Path, stem: str, allowed: Path, prompt: str, timestamp: str | None = None) -> Path:
    """A fixture transcript filled in for `allowed`, at `where/agent-transcripts/orch/subagents/<stem>.jsonl`.

    `{PROMPT}` becomes `prompt` with its `{DIR}` filled; `{HOME}` is the home directory, filled
    here so no fixture holds one.
    """
    lines = (TRANSCRIPTS / f"{fixture}.jsonl").read_text().splitlines()
    records = [json.loads(line) for line in lines if line.strip()]
    first = {"{PROMPT}": prompt.replace("{DIR}", str(allowed)).strip(), FIXTURE_TIME: timestamp or FIXTURE_TIME}
    then = {"{DIR}": str(allowed), "{HOME}": str(Path.home())}
    records = [_fill(_fill(r, first), then) for r in records]
    out = where / "agent-transcripts" / "orch" / "subagents" / f"{stem}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(r) + "\n" for r in records))
    return out


def session(where: Path, labeller: str, chunk: int, *, labels=None, passed=True, fixture: str = "clean",
            stem: str | None = None, model: str = "test-model", timestamp: str | None = None) -> dict:
    """One labeller attempt end to end: kit, labels, transcript, audit. `labels=False` writes none.

    `where` is outside the repository; heldout.ROOT points at a built, committed repository.
    """
    import uuid

    from rubric.validation import heldout

    stem = stem or f"{labeller}-{chunk}-{uuid.uuid4().hex[:8]}"
    allowed = where / f"kit-{stem}"
    heldout.kit(chunk, allowed)
    allowed = allowed.resolve()
    if labels is None:
        labels = [{"id": i, "passed": passed, "note": "q"} for i in heldout.read_chunks()[str(chunk)]]
    if labels is not False:
        (allowed / "labels.jsonl").write_text("".join(json.dumps(r) + "\n" for r in labels))
    prompt = (heldout.path(heldout.BLIND) / heldout.PROMPT).read_text()
    t = transcript(fixture, where, stem, allowed, prompt, timestamp)
    return heldout.audit(t, allowed, labeller, chunk, model)


def first_freeze_commit(root: Path, mp) -> None:
    """Patch heldout.FIRST_FREEZE_COMMIT, through `mp`, to the one commit adding the freeze file, or
    forty zeros if that does not resolve."""
    from rubric.validation import heldout

    added = git(root, "log", "--diff-filter=A", "--format=%H", "--", heldout.FREEZE).split()
    mp.setattr(heldout, "FIRST_FREEZE_COMMIT", added[0] if len(added) == 1 else "0" * 40)


SCORED_AT = "2030-01-01T00:00:00Z"
SCORED_AT_2 = "2030-06-01T00:00:00Z"
# A `verdicts` string json.loads rejects, shaped like h-025's: a stray `)` after the first object.
GARBLED = (
    '[{"criterion": "judge.x", "passed": true, "reason": "met", "quotation": "a span"}),'
    '{"criterion": "judge.y", "passed": true, "reason": "met", "quotation": "a span"}]'
)


class Fake:
    """A provider that passes every criterion in its prompt, except on the call numbers in `fails`
    (from 1), which fail every one. `send` is how the verdicts travel: "list", "string" (the list
    as JSON text), "garbled" (`GARBLED`) or "text" (no tool use at all); `sends` overrides it for
    given call numbers. With `fail_after=N`, call N+1 raises as a provider error would."""

    name = "fake"

    def __init__(self, send: str = "list", sends: dict[int, str] | None = None, fail_after: int | None = None,
                 fails=()):
        self.send, self.sends, self.fail_after, self.fails = send, sends or {}, fail_after, set(fails)
        self.calls = 0

    def converse(self, *, model, system, messages, tools=None, max_tokens=4096, temperature=0.0, force_tool=None):
        from eval import provider

        self.calls += 1
        if self.fail_after is not None and self.calls > self.fail_after:
            raise RuntimeError("the provider failed")
        prompt = messages[0]["content"][0]["text"]
        criteria = re.findall(r"^## (judge\.\S+)$", prompt, re.M)
        verdicts = [{"criterion": c, "passed": self.calls not in self.fails, "reason": "met", "quotation": "a span"}
                    for c in criteria]
        usage = provider.Usage(input_tokens=1000, output_tokens=100)
        send = self.sends.get(self.calls, self.send)
        if send == "text":
            return provider.Reply(text="no tool use", tool_uses=[], usage=usage)
        value = {"list": verdicts, "string": json.dumps(verdicts), "garbled": GARBLED}[send]
        return provider.Reply(text="", tool_uses=[provider.ToolUse(id="t", name="score", input={"verdicts": value})],
                              usage=usage)


def finish_first(root: Path) -> None:
    """Score the first freeze with a `Fake`, then agree, committing each, on a labelled staged
    repository at heldout.ROOT. No docs: callers that need them write their own."""
    import pytest

    from eval import provider
    from rubric.validation import heldout

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(provider, "get", lambda name=None: Fake())
        mp.setattr(heldout, "utc_now", lambda: SCORED_AT)
        heldout.score()
    commit(root, "judge", heldout.JUDGE_LOG)
    heldout.agree()
    commit(root, "agreement", heldout.AGREEMENT)


def fixed_judge() -> bytes:
    """This checkout's rubric/judge.py: the first freeze's bytes but for the reply-reading statement."""
    return (CEVAL / "rubric" / "judge.py").read_bytes()


def stage_second(root: Path, mp, *, freeze: bool = True) -> str:
    """Take a repository whose first freeze is finished on `judge-heldout` (heldout.ROOT and
    heldout.JUDGE_ROOT point at it) to a second freeze, as on the real branch: `main` moves to a
    merge of `judge-heldout` built with commit-tree, the anchors are patched through `mp`, a
    `judge-verdicts-string` branch commits the parse fix alone, then, with `freeze`, `freeze
    --second` is run and its file committed alone. Returns the fix commit."""
    from rubric.validation import heldout

    tip = git(root, "rev-parse", "judge-heldout")
    merge = git(root, "commit-tree", f"{tip}^{{tree}}", "-p", "main", "-p", tip, "-m", "merge judge-heldout")
    git(root, "branch", "-f", "main", merge)
    git(root, "checkout", "-q", "-b", "judge-verdicts-string", "main")
    _anchors(root, merge, mp)
    (root / "rubric" / "judge.py").write_bytes(fixed_judge())
    fix = commit(root, "the parse fix", "rubric/judge.py")
    if freeze:
        heldout.freeze_second()
        commit(root, "second freeze", heldout.FREEZE_2)
    return fix


def finish_second(root: Path, fake: Fake | None = None) -> None:
    """Score the second freeze with `fake` (a list-sending `Fake` by default), re-running `score
    --freeze 2` while a crashed call waits for its re-sample, commit both second logs together, then
    agree --freeze 2 and commit its file alone, on a repository `stage_second` left frozen."""
    import pytest

    from eval import provider
    from rubric.validation import heldout

    fake = fake or Fake()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(provider, "get", lambda name=None: fake)
        mp.setattr(heldout, "utc_now", lambda: SCORED_AT_2)
        for _ in range(3):
            if not heldout.score(None, heldout.SECOND)["pending"]:
                break
    logs = [heldout.JUDGE_LOG_2] + ([heldout.CRASHES_2] if (root / heldout.CRASHES_2).exists() else [])
    commit(root, "second judge", *logs)
    heldout.agree(heldout.SECOND)
    commit(root, "second agreement", heldout.AGREEMENT_2)


def second_anchors(root: Path, mp) -> None:
    """Patch the anchors, through `mp`, for a copy of a repository `stage_second` built: its `main`
    is the first merge."""
    _anchors(root, git(root, "rev-parse", "main"), mp)


def _anchors(root: Path, merge: str, mp) -> None:
    """Patch heldout's four first-freeze anchors, through `mp`, to `merge` and the commits around it."""
    from rubric.validation import heldout

    tip = git(root, "rev-parse", f"{merge}^2")
    mp.setattr(heldout, "FIRST_BASE", git(root, "merge-base", f"{merge}^1", tip))
    mp.setattr(heldout, "FIRST_TIP", tip)
    mp.setattr(heldout, "FIRST_MERGE", merge)
    first_freeze_commit(root, mp)


def merge_first(root: Path, mp) -> str:
    """Merge `judge-heldout` into `main` with a merge commit, as the real first freeze was published,
    leave `main` checked out, and patch the anchors to this repository through `mp`."""
    git(root, "checkout", "-q", "main")
    git(root, "merge", "-q", "--no-ff", "-m", "merge judge-heldout", "judge-heldout")
    merge = git(root, "rev-parse", "HEAD")
    _anchors(root, merge, mp)
    return merge


@contextlib.contextmanager
def _first_merged():
    """On a temp repository checked out on `judge-heldout` with a `main`, `verify` runs on a first
    merge built without touching the working tree, with the anchors pointing at it; afterwards HEAD,
    the branches and the anchors are as they were."""
    import pytest

    from rubric.validation import heldout

    root = Path(heldout.ROOT)
    branch = subprocess.run(["git", "symbolic-ref", "-q", "--short", "HEAD"], cwd=root, capture_output=True, text=True)
    has_main = subprocess.run(["git", "rev-parse", "-q", "--verify", "refs/heads/main"], cwd=root, capture_output=True)
    if root.resolve() == CEVAL.resolve() or branch.stdout.strip() != "judge-heldout" or has_main.returncode != 0:
        yield
        return
    tip = git(root, "rev-parse", "HEAD")
    merge = git(root, "commit-tree", f"{tip}^{{tree}}", "-p", "main", "-p", tip, "-m", "merge judge-heldout")
    git(root, "branch", "first-merged", merge)
    git(root, "symbolic-ref", "HEAD", "refs/heads/first-merged")
    try:
        with pytest.MonkeyPatch.context() as mp:
            _anchors(root, merge, mp)
            yield
    finally:
        git(root, "symbolic-ref", "HEAD", "refs/heads/judge-heldout")
        git(root, "branch", "-D", "-q", "first-merged")


def cli():
    """scripts/heldout.py as a module, so tests call main(argv) and read its exit code. `verify` on a
    temp repository still on `judge-heldout` runs on its first merge (`_first_merged`)."""
    spec = importlib.util.spec_from_file_location("_heldout_cli", CEVAL / "scripts" / "heldout.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    main = module.main

    def wrapped(argv: list[str] | None = None) -> int:
        if argv and argv[0] == "verify":
            with _first_merged():
                return main(argv)
        return main(argv)

    module.main = wrapped
    return module
