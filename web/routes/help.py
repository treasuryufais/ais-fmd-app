"""
Assistant > Help (`ais_fmd/views/Runbook.py`): how to operate the system, written
for whoever inherits it.

  GET /assistant/help    the page; HTMX asks for it again and swaps the section

Everyone but a VP, as in Streamlit, where a VP's Assistant has no Help. Read-only.
The section showing lives in the address (`?section=close`). A page the text names
is a link only where the reader can open it.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from fastapi import APIRouter, Depends, Request

import data
import identity as who
import nav
import render
from ais_fmd import settings
from ais_fmd.auth import Identity
from ais_fmd.data import repositories as repo
from ais_fmd.domain.terms import ordered_semesters

router = APIRouter()
_gate = who.tab("assistant", "/assistant/help")

SECTIONS = {
    "monthly": "Monthly routine",
    "close": "Closing a term",
    "problems": "When something breaks",
    "reference": "Reference",
}
FIRST = "monthly"
# The pages the text sends a reader to: (page, the view inside it, anything added to the address).
PLACES = {
    "import": ("transactions", "/transactions/import", ""),
    "review": ("transactions", "/transactions/review", ""),
    "reconciliation": ("reconciliation", None, ""),
    "alerts": ("alerts", "/alerts", ""),
    "pack": ("alerts", "/alerts", "?view=pack"),
    "quality": ("alerts", "/alerts/data-quality", ""),
    "treasury": ("treasury", None, ""),
}


def _places(identity: Identity) -> dict[str, str | None]:
    """Where each named page is for this reader, or None where it is not theirs to open."""
    out = {}
    for name, (page, route, more) in PLACES.items():
        href = nav.way_to(identity, page, route)
        # Someone sent to a different view of the hub than the one named gets no link: it would mislead.
        out[name] = href + more if href and (route is None or href == route) else None
    return out


def _awaiting(transactions: pd.DataFrame) -> int:
    if transactions.empty:
        return 0
    return int((transactions["budget_category"].isna() | transactions["purpose"].isna()).sum())


def _latest(files: pd.DataFrame) -> dict | None:
    if files.empty:
        return None
    latest = files.iloc[0]
    rows = latest.get("row_count", 0)
    return {
        "name": str(latest["file_name"]),
        "rows": 0 if rows is None or pd.isna(rows) else int(rows),
        "when": str(latest.get("uploaded_at") or "unknown date"),
    }


def _terms(terms: pd.DataFrame) -> list[dict]:
    closed = terms["locked"].fillna(0).astype(int) if "locked" in terms.columns else pd.Series(0, index=terms.index)
    return [
        {"term": row["TermID"], "semester": row["Semester"], "start": row["start_date"], "end": row["end_date"],
         "status": "closed" if is_closed == 1 else "open"}
        for (_, row), is_closed in zip(terms.iterrows(), closed)
    ]


def _sandbox_file() -> str:
    """The sample database's place in the project. Never a path outside it: this page is for every member."""
    path = Path(settings.sandbox_db_path())
    try:
        return str(path.resolve().relative_to(settings.PROJECT_ROOT.resolve()))
    except ValueError:
        return path.name


@router.get("/assistant/help")
def runbook(request: Request, identity: Identity = Depends(_gate)):
    data.backend()  # sample mode: makes sure the sample database exists before the first read
    bundle = repo.load_bundle()
    locked = repo.locked_semesters()
    semesters = ordered_semesters(bundle.terms)
    asked = request.query_params.get("section", "")
    section = asked if asked in SECTIONS else FIRST

    return render.page(request, "help.html", {
        "state": [
            ("Transactions", f"{len(bundle.transactions):,}"),
            ("Terms defined", f"{len(semesters)}"),
            ("Closed terms", f"{len(locked)}"),
            ("Awaiting review", f"{_awaiting(bundle.transactions):,}"),
        ],
        "latest": _latest(repo.load_uploaded_files()),
        "sections": [
            {"key": key, "label": label, "current": key == section,
             "href": "/assistant/help" + ("" if key == FIRST else f"?section={key}")}
            for key, label in SECTIONS.items()
        ],
        "section": section,
        "go": _places(identity),
        "locked": sorted(locked),
        "sample": data.SOURCE == "sample",
        "sandbox_file": _sandbox_file() if data.SOURCE == "sample" else "",
        "terms": _terms(bundle.terms) if semesters else [],
    })
