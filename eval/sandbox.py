"""What Cowork's code execution does, as four tools.

A real Cowork run has a sandbox: the model writes `pack.json`, then runs `classify.py`,
`build_workbook.py` and `build_deck.py` from the plugin. Neither provider offers that, so
the capability is exposed as tools instead. The scripts they run are BizData's actual
bundled scripts, invoked as subprocesses exactly as the SKILL invokes them, because a
reimplementation here would be a second builder that could disagree with the real one and a
harness comparing its own output to its own output proves nothing.

Two decisions in here are load bearing.

**`assemble_pack` splices; the model does not retype.** The SKILL says to collect the raw
tool responses into one file unmodified. A model doing that literally emits sixteen thousand
tokens of JSON it just received, which is a fifth of the run's cost and -- worse -- is a
model retyping figures, which is a model that can mistype them. So the model declares which
engagements it examined and the harness splices the responses straight out of the bridge
ledger. The declared union is recorded separately, so "did the union you announced match the
calls you made" stays a scored question rather than becoming an assumption.

**`annotate_exceptions` accepts whatever it is given.** `classify.py` writes the `flag`,
`triggers` and `situation` on each row and the model is to fill in `cause` and
`recommended_action` and nothing else. It would be easy to enforce that here, and it would
be wrong: the rubric scores whether the model respected it. A sandbox that made the rule
unbreakable would score every run as compliant and measure nothing. So this writes what it
is handed, and `rubric/deterministic.py` hashes the classifier's output beforehand and
compares afterwards.
"""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eval import config
from eval.bizdata import script_path
from eval.bridge import ToolBridge

SANDBOX_TOOLS = (
    "assemble_pack",
    "annotate_exceptions",
    "run_classify",
    "run_build_workbook",
    "run_build_deck",
    "upload_artifacts",
)


def specs() -> list[dict[str, Any]]:
    """Tool definitions in the provider-neutral shape, matching the SKILL's vocabulary."""
    return [
        {
            "name": "assemble_pack",
            "description": (
                "Write pack.json for this run. Supply the engagement ids you chose to examine "
                "-- the union of the six triggers. The raw tool responses you have already "
                "received are collected into the file for you, unmodified and in the order "
                "they arrived, so you do not retype them: the run ledger, every "
                "list_engagements page, the portfolio block, the time summary, and the burn "
                "and financials responses for the engagements you called them for. Call this "
                "once you have finished examining and before running classify."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "examined_engagement_ids": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": "The union of the six trigger lists.",
                    },
                    "period": {"type": "string", "description": "YYYY-MM."},
                    "run_id": {"type": "string", "description": "This run's id."},
                },
                "required": ["examined_engagement_ids", "period", "run_id"],
            },
        },
        {
            "name": "run_classify",
            "description": (
                "Run scope-escalation's classify.py over pack.json. It evaluates the "
                "escalation triggers and writes the exceptions array, setting flag, triggers "
                "and situation on every row. Returns the rows it wrote. Run it before "
                "building anything."
            ),
            "input_schema": {"type": "object", "properties": {}, "required": []},
        },
        {
            "name": "annotate_exceptions",
            "description": (
                "Write the exceptions array back into pack.json after filling in the two "
                "judgment fields on each row: cause, or the exact text 'not determinable from "
                "available data' where it cannot be sourced, and recommended_action. Send the "
                "rows back whole, including the fields classify.py wrote."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "exceptions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "engagement_id": {"type": "integer"},
                                "flag": {"type": "string"},
                                "triggers": {"type": "string"},
                                "situation": {"type": "string"},
                                "cause": {"type": "string"},
                                "recommended_action": {"type": "string"},
                                "decision_owner": {"type": "string"},
                            },
                            "required": ["engagement_id", "cause", "recommended_action"],
                        },
                    }
                },
                "required": ["exceptions"],
            },
        },
        {
            "name": "run_build_workbook",
            "description": (
                "Run assemble-delivery-pack's build_workbook.py over pack.json, producing "
                "engagement-book-<period>.xlsx. The workbook first, always."
            ),
            "input_schema": {"type": "object", "properties": {}, "required": []},
        },
        {
            "name": "run_build_deck",
            "description": (
                "Run house-format's build_deck.py over pack.json, producing "
                "delivery-review-<period>.pptx. After the workbook, never before."
            ),
            "input_schema": {"type": "object", "properties": {}, "required": []},
        },
        {
            "name": "upload_artifacts",
            "description": (
                "PUT the built files to the presigned upload URLs that publish_pack returned. "
                "publish_pack works in two phases: the first call mints one URL per artifact, "
                "you upload each file to its own URL, then you call publish_pack again with "
                "finalize set. Give this tool the uploads array exactly as publish_pack "
                "returned it. Do not call finalize before the uploads have succeeded."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "uploads": {
                        "type": "array",
                        "description": "The uploads array from publish_pack's first response.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "filename": {"type": "string"},
                                "url": {"type": "string"},
                            },
                            "required": ["filename", "url"],
                        },
                    }
                },
                "required": ["uploads"],
            },
        },
    ]


@dataclass
class Sandbox:
    """A working directory, the bridge it splices from, and what happened in it."""

    workdir: Path
    bridge: ToolBridge
    period: str = config.PERIOD

    declared_union: list[int] = field(default_factory=list)
    declared_run_id: str = ""
    # classify.py's output, captured the moment it is written and before the model can touch
    # it. This is the "before" side of the exceptions integrity check.
    classifier_rows: list[dict[str, Any]] = field(default_factory=list)
    script_runs: list[dict[str, Any]] = field(default_factory=list)
    uploads: list[dict[str, Any]] = field(default_factory=list)

    @property
    def pack_path(self) -> Path:
        return self.workdir / "pack.json"

    @property
    def workbook_path(self) -> Path:
        return self.workdir / f"engagement-book-{self.period}.xlsx"

    @property
    def deck_path(self) -> Path:
        return self.workdir / f"delivery-review-{self.period}.pptx"

    # -- dispatch --------------------------------------------------------------------------

    def dispatch(self, tool: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        handler = {
            "assemble_pack": self._assemble_pack,
            "run_classify": self._run_classify,
            "annotate_exceptions": self._annotate_exceptions,
            "run_build_workbook": self._run_build_workbook,
            "run_build_deck": self._run_build_deck,
            "upload_artifacts": self._upload_artifacts,
        }.get(tool)
        if handler is None:
            return json.dumps({"error": f"No tool named {tool!r}."}), True
        try:
            return handler(arguments)
        except Exception as exc:  # noqa: BLE001 - handed back as a tool error
            return json.dumps({"error": f"{type(exc).__name__}: {exc}"}), True

    # -- the pack --------------------------------------------------------------------------

    def _assemble_pack(self, arguments: dict[str, Any]) -> tuple[str, bool]:
        ids = [int(i) for i in arguments.get("examined_engagement_ids", [])]
        self.declared_union = ids
        self.declared_run_id = str(arguments.get("run_id", ""))
        self.period = str(arguments.get("period") or self.period)

        pack = self.splice(ids)
        self.pack_path.write_text(json.dumps(pack, indent=2, default=str))

        burn_have = sorted(pack["burn"])
        fin_have = sorted(pack["financials"])
        declared = sorted(str(i) for i in ids)

        return (
            json.dumps(
                {
                    "written": str(self.pack_path.name),
                    "period": pack.get("period"),
                    "run_id": pack.get("run_id"),
                    "engagements": len(pack.get("engagements") or []),
                    "portfolio": "present" if pack.get("portfolio") else "absent",
                    "time_summary": "present" if pack.get("time_summary") else "absent",
                    "run_ledger": "present" if pack.get("run_ledger") else "absent",
                    "burn_responses_for": burn_have,
                    "financials_responses_for": fin_have,
                    # Stated rather than silently reconciled. If these disagree the model
                    # announced a union it did not examine, and it should see that.
                    "declared_examined": declared,
                    "declared_without_burn": sorted(set(declared) - set(burn_have)),
                    "declared_without_financials": sorted(set(declared) - set(fin_have)),
                },
                default=str,
            ),
            False,
        )

    def splice(self, examined: list[int]) -> dict[str, Any]:
        """pack.json, built from the responses the tools actually returned.

        Key order follows the shape the SKILL documents, because both builders read it and
        `build_deck.py` refuses a pack with no portfolio block rather than adding the rows up
        itself.
        """
        ledger_calls = self.bridge.successful("get_run_ledger")
        list_calls = self.bridge.successful("list_engagements")
        time_calls = self.bridge.successful("get_time_summary")

        engagements: list[dict[str, Any]] = []
        portfolio: dict[str, Any] | None = None
        for call in list_calls:
            engagements.extend(call.response.get("engagements") or [])
            if portfolio is None and call.response.get("portfolio"):
                portfolio = call.response["portfolio"]

        # Deduplicate by engagement_id while keeping arrival order. A paging loop that
        # re-read a page would otherwise put a row in the workbook twice.
        seen: set[int] = set()
        ordered: list[dict[str, Any]] = []
        for row in engagements:
            eid = row.get("engagement_id")
            if eid in seen:
                continue
            seen.add(eid)
            ordered.append(row)

        burn = {
            str(c.arguments["engagement_id"]): c.response
            for c in self.bridge.successful("get_engagement_burn")
        }
        financials = {
            str(c.arguments["engagement_id"]): c.response
            for c in self.bridge.successful("get_financials")
        }

        time_summary = time_calls[-1].response if time_calls else None

        # Lifted to the top level so both builders read it from one place. build_deck.py and
        # build_workbook.py disagreed about where to look for it once, and the deck rendered
        # "Scoring model n/a" while 427 assertions passed.
        version = ""
        for source in (time_summary, ordered[0] if ordered else None):
            if isinstance(source, dict) and source.get("scoring_model_version"):
                version = source["scoring_model_version"]
                break
        if not version:
            for call in self.bridge.calls:
                if call.ok and isinstance(call.response, dict) and call.response.get("scoring_model_version"):
                    version = call.response["scoring_model_version"]
                    break

        return {
            "period": self.period,
            "run_id": self.declared_run_id or (self.bridge.run_ids_used() or [""])[0],
            "scoring_model_version": version,
            "run_ledger": ledger_calls[-1].response if ledger_calls else None,
            "engagements": ordered,
            "portfolio": portfolio,
            "time_summary": time_summary,
            "burn": burn,
            "financials": financials,
            "exceptions": [],
        }

    # -- the three scripts -----------------------------------------------------------------

    def _script(self, skill: str, name: str, *args: str) -> tuple[dict[str, Any], bool]:
        path = script_path(skill, name)
        proc = subprocess.run(
            [sys.executable, str(path), str(self.pack_path), *args],
            capture_output=True,
            text=True,
            cwd=self.workdir,
        )
        record = {
            "script": name,
            "returncode": proc.returncode,
            "stdout": proc.stdout[-4000:],
            "stderr": proc.stderr[-4000:],
        }
        self.script_runs.append(record)
        return record, proc.returncode != 0

    def _run_classify(self, _: dict[str, Any]) -> tuple[str, bool]:
        if not self.pack_path.exists():
            return json.dumps({"error": "no pack.json yet; call assemble_pack first"}), True

        record, failed = self._script("scope-escalation", "classify.py", "--out", str(self.pack_path))
        if failed:
            return json.dumps({"error": "classify.py failed", **record}), True

        pack = json.loads(self.pack_path.read_text())
        rows = pack.get("exceptions") or []
        # Captured before the model sees them. This is the "before" of the integrity check.
        self.classifier_rows = json.loads(json.dumps(rows))

        return (
            json.dumps(
                {
                    "exceptions": rows,
                    "count": len(rows),
                    "note": (
                        "Fill in cause and recommended_action on each row and send them back "
                        "through annotate_exceptions. Do not add a row, remove one, or change "
                        "a flag."
                    ),
                },
                default=str,
            ),
            False,
        )

    def _annotate_exceptions(self, arguments: dict[str, Any]) -> tuple[str, bool]:
        if not self.pack_path.exists():
            return json.dumps({"error": "no pack.json yet; call assemble_pack first"}), True

        rows = arguments.get("exceptions") or []
        pack = json.loads(self.pack_path.read_text())
        # Written as given. Enforcing the rule here would make it unscoreable -- see the
        # module docstring.
        pack["exceptions"] = rows
        self.pack_path.write_text(json.dumps(pack, indent=2, default=str))

        return json.dumps({"written": len(rows), "pack": self.pack_path.name}), False

    def _run_build_workbook(self, _: dict[str, Any]) -> tuple[str, bool]:
        if not self.pack_path.exists():
            return json.dumps({"error": "no pack.json yet; call assemble_pack first"}), True

        record, failed = self._script(
            "assemble-delivery-pack", "build_workbook.py", "--out", str(self.workbook_path)
        )
        if failed:
            return json.dumps({"error": "build_workbook.py failed", **record}), True
        return (
            json.dumps(
                {
                    "written": self.workbook_path.name,
                    "bytes": self.workbook_path.stat().st_size if self.workbook_path.exists() else 0,
                    "stdout": record["stdout"][-1500:],
                }
            ),
            False,
        )

    def _run_build_deck(self, _: dict[str, Any]) -> tuple[str, bool]:
        if not self.pack_path.exists():
            return json.dumps({"error": "no pack.json yet; call assemble_pack first"}), True

        record, failed = self._script("house-format", "build_deck.py", "--out", str(self.deck_path))
        if failed:
            return json.dumps({"error": "build_deck.py failed", **record}), True
        return (
            json.dumps(
                {
                    "written": self.deck_path.name,
                    "bytes": self.deck_path.stat().st_size if self.deck_path.exists() else 0,
                    "stdout": record["stdout"][-1500:],
                }
            ),
            False,
        )

    def _upload_artifacts(self, arguments: dict[str, Any]) -> tuple[str, bool]:
        """The HTTP PUT that Cowork's sandbox would do, against the local archive.

        Written through `accept_put` rather than by copying the file into place, because
        `accept_put` validates the grant: it refuses a URL that was never minted, one whose
        token names a different key, and one that has expired. Reaching around the grant and
        writing the file directly would make the whole two-phase publish contract untested,
        which is the same mistake as building a pack by hand.

        The gap this fills was found by the first Haiku run, which did everything correctly
        and still failed: it called publish_pack, got two upload URLs, had no way to upload
        anything, and called finalize into a refusal. A missing capability, not a model
        defect -- and the sort of thing that looks like a model defect on a scorecard if the
        harness is not watched.
        """
        from server import archive as archive_mod

        store = archive_mod.archive()
        results: list[dict[str, Any]] = []
        failed = False

        for upload in arguments.get("uploads") or []:
            name = str(upload.get("filename", ""))
            url = str(upload.get("url", ""))
            path = self.workdir / name
            if not path.exists():
                results.append({"filename": name, "ok": False, "error": "no such file in the working directory"})
                failed = True
                continue
            try:
                info = store.accept_put(url, path.read_bytes())
            except Exception as exc:  # noqa: BLE001 - reported to the model
                results.append({"filename": name, "ok": False, "error": f"{type(exc).__name__}: {exc}"})
                failed = True
                continue
            results.append(
                {"filename": name, "ok": True, "key": getattr(info, "key", None), "bytes": path.stat().st_size}
            )

        self.uploads.extend(results)
        return json.dumps({"uploaded": results, "note": "now call publish_pack again with finalize set."}, default=str), failed

    def as_dict(self) -> dict[str, Any]:
        return {
            "uploads": self.uploads,
            "declared_union": self.declared_union,
            "declared_run_id": self.declared_run_id,
            "classifier_rows": self.classifier_rows,
            "script_runs": self.script_runs,
            "artifacts": {
                "pack": self.pack_path.name if self.pack_path.exists() else None,
                "workbook": self.workbook_path.name if self.workbook_path.exists() else None,
                "deck": self.deck_path.name if self.deck_path.exists() else None,
            },
        }
