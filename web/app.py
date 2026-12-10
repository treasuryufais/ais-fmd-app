"""
The new site: FastAPI + Jinja templates + HTMX (see docs/web-rewrite.md).

Started from the prototype that won the comparison on 2026-12-10. So far:

  /            Transactions, rendered here
  /table       the table alone, swapped in by HTMX when a filter changes
  /plan        Events > Plan, the semester planner (in memory, never saved)

Run from the repository root:
  .venv/bin/uvicorn app:app --app-dir web --port 8000 --reload --reload-dir web
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

import data
import planner

app = FastAPI(title="UF AIS Financial Management")
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
# Today's look, copied from ais_fmd/ui/theme.py.
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")


def money(value: float, signed: bool = False) -> str:
    text = f"${abs(value):,.2f}"
    if signed and value:
        return ("+" if value > 0 else "−") + text
    return text


def short_date(iso: str) -> str:
    from datetime import date

    d = date.fromisoformat(iso)
    return f"{d:%b} {d.day}"


def by_month(rows: list[dict]) -> list[tuple[str, list[dict]]]:
    """Rows grouped by month, newest first, keeping the order they arrived in."""
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(row["month"], []).append(row)
    return list(groups.items())


def long_date(iso: str) -> str:
    from datetime import date

    d = date.fromisoformat(iso)
    return f"{d:%A, %B} {d.day}, {d.year}"


templates.env.filters["long_date"] = long_date
templates.env.filters["whole"] = lambda v: ("-" if v < 0 else "") + f"${abs(v):,.0f}"
templates.env.filters["by_month"] = by_month
templates.env.filters["money"] = money
templates.env.filters["dollar"] = lambda v: ("-" if v < 0 else "") + f"${abs(v):,.2f}"
templates.env.filters["short_date"] = short_date


def _params(request: Request) -> dict:
    p = request.query_params
    page = p.get("page", "1")
    return {
        "semester": p.get("semester"),
        "status": p.get("status", "all") if p.get("status") in data.STATUSES else "all",
        "kind": p.get("kind", "all") if p.get("kind") in data.KINDS else "all",
        "q": p.get("q", ""),
        "page": int(page) if page.isdigit() else 1,
    }


@app.get("/", response_class=HTMLResponse)
def page(request: Request):
    result = data.query(**_params(request))
    raw = request.query_params.get("raw") == "1"
    return templates.TemplateResponse(request, "page.html", {"r": result, "raw": raw})


@app.get("/table", response_class=HTMLResponse)
def table(request: Request):
    result = data.query(**_params(request))
    raw = request.query_params.get("raw") == "1"
    response = templates.TemplateResponse(request, "_table.html", {"r": result, "raw": raw})
    # Filters live in the address bar, so a filtered view can be shared or refreshed.
    query = request.url.query
    response.headers["HX-Push-Url"] = "/?" + query if query else "/"
    return response


# --- Planner -----------------------------------------------------------------------

from datetime import date as _date  # noqa: E402


def _month(value: str | None) -> _date | None:
    try:
        return _date.fromisoformat(value) if value else None
    except ValueError:
        return None


@app.get("/plan", response_class=HTMLResponse)
def plan_page(request: Request):
    view = planner.PLANS["htmx"].view(_month(request.query_params.get("month")))
    return templates.TemplateResponse(request, "plan.html", {"v": view})


@app.get("/plan/view", response_class=HTMLResponse)
def plan_view(request: Request):
    view = planner.PLANS["htmx"].view(_month(request.query_params.get("month")))
    return templates.TemplateResponse(request, "_planner.html", {"v": view})


@app.post("/plan/act", response_class=HTMLResponse)
async def plan_act(request: Request):
    form = dict(await request.form())
    planner.act("htmx", form)
    view = planner.PLANS["htmx"].view(_month(form.get("month")))
    return templates.TemplateResponse(request, "_planner.html", {"v": view})
