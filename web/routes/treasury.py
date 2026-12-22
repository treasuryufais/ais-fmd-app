"""
Treasury (`ais_fmd/views/Treasury.py`): budgets, terms, and exporting the books.

  GET  /treasury                       Budgets for a term (?term=FA26)
  POST /treasury/budgets               save a term's allocations
  GET  /treasury/terms                 every term (its forms are still to move)
  GET  /treasury/export                the six tables, each a CSV
  GET  /treasury/export/{name}.csv     one of them

The Treasurer's page (and the Admin's). The President reads all of it, exports
included, and changes nothing. A Member is refused by the page's role and a VP
by its gate. Saving goes through the shared repository, which refuses the
President again on its own and writes one audit entry per allocation changed.
"""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response
from starlette.exceptions import HTTPException as FormRefused

import data
import identity as who
import render
import treasury
from ais_fmd.auth import Identity
from ais_fmd.config.categories import BUDGETED_COMMITTEE_IDS
from ais_fmd.data import repositories as repo

router = APIRouter()
ROUTE = "/treasury"
_gate = who.page("treasury")


def _views(current: str) -> list[dict]:
    return [{"label": label, "href": f"{ROUTE}/{key}" if key else ROUTE, "current": key == current} for key, label in treasury.VIEWS]


def _common(identity: Identity, view: str) -> dict:
    return {"views": _views(view), "view": view, "can_save": identity.can_write, "read_only": identity.read_only}


def _budgets(request: Request, identity: Identity, asked: str | None, *, typed: dict | None = None,
             problems: dict | None = None, failure: tuple[str, str] | None = None, code: int = 200):
    data.backend()
    terms = repo.load_terms()
    if terms.empty:
        return render.page(request, "treasury.html", _common(identity, "") | {"no_terms": True}, status=code)
    ids = treasury.term_ids(terms)
    term = asked if asked in ids else ids[0]
    context = _common(identity, "") | {"b": treasury.budgets(terms, term, typed), "problems": problems or {}, "failure": failure}
    return render.page(request, "treasury.html", context, status=code)


@router.get(ROUTE)
def budgets(request: Request, identity: Identity = Depends(_gate)):
    return _budgets(request, identity, request.query_params.get("term"))


async def _fields(request: Request) -> dict[str, str]:
    try:
        form = await request.form(max_fields=len(BUDGETED_COMMITTEE_IDS) + 4)
    except FormRefused:
        raise who.Refused("That is not a form from this page.", "Nothing was saved.", status=400) from None
    return {name: value.strip() for name, value in form.multi_items() if isinstance(value, str)}


@router.post(ROUTE + "/budgets")
def save_budgets(request: Request, fields: dict = Depends(_fields), _page_gate: Identity = Depends(_gate),
                 identity: Identity = Depends(who.writer)):
    data.backend()
    terms = repo.load_terms()
    term = fields.get("term", "")
    if terms.empty or term not in treasury.term_ids(terms):
        raise who.Refused("That is not one of the terms.", "Nothing was saved. Choose the term on the page first.", status=422)
    amounts, typed, problems = treasury.read_budgets(fields)
    if problems:
        return _budgets(request, identity, term, typed=typed, problems=problems, code=422,
                        failure=("Not saved", "Nothing was changed. Fix the amounts marked below and save again."))
    result = repo.upsert_budgets(term, amounts, identity.email)
    if result.error:
        return _budgets(request, identity, term, typed=typed, code=502,
                        failure=("Could not save budgets", f"Nothing was changed. {result.error}"))
    data.forget()
    render.flash(request, "good", f"Saved. {result.updated} allocation(s) changed, {result.unchanged} already matched.")
    return RedirectResponse(f"{ROUTE}?{urlencode({'term': term})}", status_code=303)


@router.get(ROUTE + "/terms")
def terms(request: Request, identity: Identity = Depends(_gate)):
    data.backend()
    return render.page(request, "treasury.html", _common(identity, "terms") | {"terms": treasury.terms_table(repo.load_terms())})


@router.get(ROUTE + "/export")
def export(request: Request, identity: Identity = Depends(_gate)):
    data.backend()
    tables = [{"name": name, "rows": len(frame), "href": f"{ROUTE}/export/{name}.csv"} for name, frame in treasury.exports().items()]
    return render.page(request, "treasury.html", _common(identity, "export") | {"tables": tables, "source": data.SOURCE})


@router.get(ROUTE + "/export/{name}.csv")
def export_file(name: str, identity: Identity = Depends(_gate)):
    if name not in treasury.EXPORTS:
        raise who.Refused("There is no such export.", "The Export view lists the six there are.", status=404)
    data.backend()
    body = treasury.exports()[name].to_csv(index=False).encode("utf-8")
    return Response(body, media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="{name}.csv"', "Cache-Control": "no-store",
    })
