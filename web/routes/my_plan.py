"""
The address My Plan's spreadsheet had. It is a view of Events > Plan now (`event_plan.py`), so a bookmark goes there.

  GET  /committee/plan          ?view=this|next
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

import data
import eventplan
import identity as who
from ais_fmd.auth import Identity
from ais_fmd.data import repositories as repo
from ais_fmd.domain import committee_plan as plan
from freshterm import opens_on

router = APIRouter()
ROUTE = "/committee/plan"
_gate = who.planner(eventplan.ROUTE)


@router.get(ROUTE)
def my_plan(request: Request, identity: Identity = Depends(_gate)):
    asked = eventplan.read(request.query_params, identity)      # refuses a VP naming another committee
    view, semester = request.query_params.get("view"), asked.semester
    if view in ("this", "next") and not semester:
        data.backend()
        current = opens_on(identity, repo.load_bundle())
        semester = (plan.next_semester_name(current) if view == "next" else current) or ""
    return RedirectResponse(eventplan.Asked(semester=semester, committee=asked.committee, sheet=True).href(), status_code=303)
