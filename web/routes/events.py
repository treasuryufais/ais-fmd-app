"""
Events > Plan: the semester planner prototype (phase 3 makes it real).

  GET  /events/plan         the page
  GET  /events/plan/view    one month, swapped in by HTMX
  POST /events/plan/act     add, move, skip, undo

Still on made-up history, and the plan lives in memory and is never saved. Open to
the same people as the Streamlit tab (Officer and up), VPs included: nothing on it
is real money yet, so there is no committee to scope.
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Request

import identity as who
import render
from ais_fmd.auth import Identity

router = APIRouter()
_gate = who.tab("events", "/events/plan")


def _planner():
    # Imported on first use: it reads the terms table when it loads.
    import planner

    return planner


def _month(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


@router.get("/events/plan")
def plan_page(request: Request, _: Identity = Depends(_gate)):
    view = _planner().PLANS["htmx"].view(_month(request.query_params.get("month")))
    return render.page(request, "plan.html", {"v": view})


@router.get("/events/plan/view")
def plan_view(request: Request, _: Identity = Depends(_gate)):
    view = _planner().PLANS["htmx"].view(_month(request.query_params.get("month")))
    return render.page(request, "_planner.html", {"v": view})


@router.post("/events/plan/act")
async def plan_act(request: Request, _: Identity = Depends(_gate)):
    form = dict(await request.form())
    try:
        _planner().act("htmx", form)
    except (KeyError, ValueError) as problem:
        raise who.Refused("That change could not be read.", str(problem), status=400) from problem
    view = _planner().PLANS["htmx"].view(_month(form.get("month")))
    return render.page(request, "_planner.html", {"v": view})
