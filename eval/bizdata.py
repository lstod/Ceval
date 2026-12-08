"""The seam between the two repositories.

Every import of BizData in this project goes through here, so there is one place that knows
where the checkout is and one place to look when it moves. Importing `server.app` from a
sibling directory needs two entries on `sys.path` rather than one, because BizData's own
scripts assume both: the repository root for `server` and `db`, and `scripts/` for the flat
imports its harnesses use between themselves (`from generator import generate`).

What this module deliberately does not do is wrap anything. `anchors_for`, `reseed`,
`Checks`, `report`, `examine` and `BANNED_RE` are re-exported as themselves. A wrapper here
would be a second implementation of a rule BizData already states, and two implementations
of "which engagements should have been examined" is how a harness starts agreeing with
itself instead of with the process.
"""

from __future__ import annotations

import os
import sys
from typing import Any

from eval.config import BIZDATA_ROOT

if not (BIZDATA_ROOT / "server" / "app.py").exists():
    raise RuntimeError(
        f"BizData not found at {BIZDATA_ROOT}. Set BIZDATA_ROOT to the checkout, or put it "
        f"beside Ceval as a sibling directory."
    )

for path in (BIZDATA_ROOT, BIZDATA_ROOT / "scripts"):
    entry = str(path)
    if entry not in sys.path:
        sys.path.insert(0, entry)


# Import order matters here in one respect: `server.app` reads the environment at import
# time to decide whether authentication is on. Ceval never wants it -- the in-memory client
# does not carry a token and there is no Cognito on a laptop -- so anything that sets
# BIZDATA_AUTH must not leak into this process. Since BizData scoped its reads that failure
# is quiet rather than loud: with auth on the caller comes from a token the in-memory client
# never sends, every read returns nothing, and a run scores an empty portfolio. So it is
# refused below, straight after the import that decides it.
#
# BizData scopes every read to a caller and returns nothing without one. With auth off the
# caller is BIZDATA_DEV_PRINCIPAL, and Ceval reads as `ceval-reviewer`, a service principal
# with access to every engagement, because the reviewer it stands in for sees the whole
# portfolio. Assigned outright rather than defaulted: BizData's own harnesses default the
# same variable to `bizdata-checks`, and a run scored under the wrong principal would still
# look like a run.
SERVICE_PRINCIPAL = "ceval-reviewer"
os.environ["BIZDATA_DEV_PRINCIPAL"] = SERVICE_PRINCIPAL
print(f"bizdata: reading as service principal {SERVICE_PRINCIPAL}", file=sys.stderr)

from mcp import Client  # noqa: E402

from server import auth, db, toollog  # noqa: E402
from server.app import mcp  # noqa: E402
from server.tools import READ_TOOLS, RUN_TOOLS, WRITE_TOOLS  # noqa: E402

if auth.enabled():
    raise RuntimeError(
        "BIZDATA_AUTH is on in the Ceval process. The in-memory client carries no token, so "
        "every BizData read would come back empty. Unset it."
    )

# BizData's own harness framework. Reused rather than rewritten: `Checks` collects every
# assertion so a failure reports the other nine too, and `report` prints them in the format
# the other eight check_*.py files already print.
from check_tools import Checks, anchors_for, report, reseed  # noqa: E402

# The six triggers, as BizData implements them, and the 21 banned words. `examine` is the
# ground truth for which engagements the union should contain -- Ceval asks BizData what the
# right answer is rather than deciding for itself.
from check_pack import BANNED, BANNED_RE, TABS, compare_workbooks, examine  # noqa: E402

__all__ = [
    "BANNED",
    "BANNED_RE",
    "Checks",
    "Client",
    "READ_TOOLS",
    "RUN_TOOLS",
    "SERVICE_PRINCIPAL",
    "WRITE_TOOLS",
    "anchors_for",
    "compare_workbooks",
    "examine",
    "mcp",
    "report",
    "require_service_caller",
    "reseed",
    "service_caller",
    "skill_text",
    "toollog",
]

SKILLS = ("assemble-delivery-pack", "house-format", "scope-escalation")


def service_caller() -> tuple[int | None, str | None]:
    """The (person_id, kind) BizData resolves Ceval's principal to in the loaded seed.

    Asked of the database rather than assumed, because a principal missing from
    `principal_map` fails closed to no rows at all, and every score after that would be a
    score of an empty portfolio.
    """
    return db.resolve_caller()


def require_service_caller() -> int:
    """Stop the run unless the loaded seed resolves Ceval's principal to a service caller.

    Called after every reseed by the scripts that score runs. The line it prints is the
    resolved caller, not the requested one, so a log that says Ceval read as -1 is evidence
    rather than intent.
    """
    hint = "Is the BizData checkout, and the seed loaded from it, one that scopes by caller?"
    try:
        person_id, kind = service_caller()
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"BizData could not resolve {SERVICE_PRINCIPAL}: {exc}. {hint}") from exc
    if kind != "service" or person_id != -1:
        raise RuntimeError(
            f"BizData resolves {SERVICE_PRINCIPAL} to person {person_id}, kind {kind}, not the "
            f"service principal -1; a run under it would score an empty portfolio. {hint}"
        )
    print(f"bizdata: {SERVICE_PRINCIPAL} resolved to person {person_id} ({kind})", file=sys.stderr)
    return person_id


def skill_text(name: str) -> str:
    """One Skill's SKILL.md, read from BizData at call time.

    Read rather than cached so that editing a Skill and re-running the harness measures the
    edit. That is the entire mechanism behind the A/B, and caching this would silently score
    the previous version.
    """
    path = BIZDATA_ROOT / "plugin" / "skills" / name / "SKILL.md"
    if not path.exists():
        raise FileNotFoundError(f"no SKILL.md at {path}")
    return path.read_text()


def self_check_text() -> str:
    """The 24-question checklist house-format bundles.

    It goes in the system prompt because a real Cowork run can read it -- it ships inside the
    plugin as an asset. Leaving it out would make the harness easier to pass than the thing
    it is modelling.
    """
    path = BIZDATA_ROOT / "plugin" / "skills" / "house-format" / "assets" / "self-check.md"
    return path.read_text()


def script_path(skill: str, script: str) -> Any:
    """One of the three bundled scripts, by the skill that owns it."""
    path = BIZDATA_ROOT / "plugin" / "skills" / skill / "scripts" / script
    if not path.exists():
        raise FileNotFoundError(f"no {script} at {path}")
    return path


_builder = None


def builder() -> Any:
    """`build_workbook.py` as a module, for the column names it already defines.

    Forty column names restated here would be forty chances to fall out of step with the
    builder, and the rubric would then be scoring a layout the builder does not produce.
    Loading the script as a module is safe -- its `main()` is behind the usual guard -- and
    it means `ENGAGEMENT_COLUMNS`, `BURN_COLUMNS` and `FINANCIAL_COLUMNS` have exactly one
    definition in the world.
    """
    global _builder
    if _builder is None:
        import importlib.util

        path = script_path("assemble-delivery-pack", "build_workbook.py")
        spec = importlib.util.spec_from_file_location("bizdata_build_workbook", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _builder = module
    return _builder
