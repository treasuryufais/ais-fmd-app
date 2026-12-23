"""
Treasury (`ais_fmd/views/Treasury.py`): budgets, terms, and exporting the books.

  GET  /treasury                       Budgets for a term (?term=FA26)
  POST /treasury/budgets               save a term's allocations
  GET  /treasury/terms                 every term, one term's settings (?term=FA26), and
                                       the sponsorship history (?history=table)
  POST /treasury/terms/rates           the dues rates a term charged
  POST /treasury/terms/prices          when its dues price goes up, and when a payment is late
  POST /treasury/terms/goal            its sponsorship goal
  POST /treasury/terms/lock            close or reopen it
  POST /treasury/terms/sponsors        who a semester's sponsorship payments were from
  POST /treasury/terms/add             a new term
  GET  /treasury/export                the six tables, each a CSV
  GET  /treasury/export/{name}.csv     one of them

The Treasurer's page (and the Admin's). The President reads all of it, exports
included, and changes nothing. A Member is refused by the page's role and a VP
by its gate. Saving goes through the shared repository, which refuses the
President again on its own and writes one audit entry per allocation changed.
Every write on the Terms view is audited by the shared repository too.
"""

from __future__ import annotations

from decimal import Decimal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response
from starlette.exceptions import HTTPException as FormRefused

import charts as draw
import data
import identity as who
import render
import treasury
from ais_fmd.auth import Identity
from ais_fmd.config.categories import BUDGETED_COMMITTEE_IDS
from ais_fmd.data import repositories as repo
from ais_fmd.ui import charts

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
    # The hidden buffer. The boxes hold real budgets; a VP is shown each one less this share.
    # Where the database has no table for it, the form has no such box and budgets save as typed.
    kept, percent = treasury.buffer(term), Decimal(0)
    if kept["available"]:
        percent, typed["buffer"], wrong = treasury.read_buffer(fields)
        if wrong:
            problems["buffer"] = wrong
    if problems:
        return _budgets(request, identity, term, typed=typed, problems=problems, code=422,
                        failure=("Not saved", "Nothing was changed. Fix the amounts marked below and save again."))
    shown, held = treasury.split(amounts, percent)
    result = repo.upsert_budgets(term, shown, identity.email)
    if result.error:
        return _budgets(request, identity, term, typed=typed, code=502,
                        failure=("Could not save budgets", f"Nothing was changed. {result.error}"))
    if kept["available"] and (percent or kept["rows"]):     # nothing is written for a buffer never used
        buffered = repo.save_budget_buffers(term, float(percent), held, identity.email)
        if buffered.error:
            data.forget()
            return _budgets(request, identity, term, typed=typed, code=502, failure=(
                "The buffer was not saved",
                f"The budgets VPs see were saved {percent:g}% under the figures below, but what was held back "
                f"could not be recorded, so this page would show them as the real budgets. Save again. {buffered.error}"))
    data.forget()
    said = f"Saved. {result.updated} allocation(s) changed, {result.unchanged} already matched."
    if percent:
        said += f" VPs see {percent:g}% less than the figures here."
    render.flash(request, "good", said)
    return RedirectResponse(f"{ROUTE}?{urlencode({'term': term})}", status_code=303)


# --- Terms -------------------------------------------------------------------------------

TERMS = ROUTE + "/terms"
MOST_SPONSOR_FIELDS = 600


def _terms(request: Request, identity: Identity, asked: str | None, *, form: str = "", typed: dict | None = None,
           problems: dict | None = None, failure: tuple[str, str] | None = None, code: int = 200):
    """The Terms view. `form` names the form a refused post came from, so its boxes keep what was typed."""
    data.backend()
    terms = repo.load_terms()
    # A refused save of sponsor names is answered at the form's own address, which has no
    # ?history=table: the table is where its message and its boxes are.
    shown = "table" if form == "sponsors" else request.query_params.get("history")
    shown = shown if shown in treasury.HISTORY else treasury.HISTORY[0]
    context = _common(identity, "terms") | {
        "rows": treasury.terms_table(terms), "form": form, "typed": typed or {}, "problems": problems or {},
        "failure": failure, "history_view": shown, "s": None, "plotly_src": draw.PLOTLY_SRC,
    }
    if not terms.empty:
        ids = treasury.term_ids(terms)
        term = asked if asked in ids else ids[0]
        frame = treasury.history(terms)
        names = dict(zip(terms["TermID"], terms["Semester"]))
        context |= {
            "s": treasury.settings(terms, term),
            "choices": [(tid, f"{tid} — {names[tid]}") for tid in ids],
            "history": treasury.history_rows(frame),
            "chart_figure": draw.draw(lambda t: charts.sponsorship_trend_bars(frame.iloc[::-1])) if shown == "chart" else None,
            "groups": treasury.payment_groups(terms, frame, typed if form == "sponsors" else None) if shown == "table" else [],
            "opened": (typed or {}).get("semester") if form == "sponsors" else request.query_params.get("payments"),
        }
    return render.page(request, "treasury.html", context, status=code)


@router.get(TERMS)
def terms(request: Request, identity: Identity = Depends(_gate)):
    return _terms(request, identity, request.query_params.get("term"))


def _term(fields: dict) -> str:
    """The term a post is about, which must be one the site has."""
    data.backend()
    terms = repo.load_terms()
    term = fields.get("term", "")
    if terms.empty or term not in treasury.term_ids(terms):
        raise who.Refused("That is not one of the terms.", "Nothing was saved. Choose the term on the page first.", status=422)
    return term


def _done(request: Request, identity: Identity, term: str, result, part: str, saved: str, same: str, failed: str, **again):
    """After a write: back to the page with what happened, or the page again saying why not."""
    if result.error:
        return _terms(request, identity, term, code=502, failure=(failed, f"Nothing was changed. {result.error}"), **again)
    data.forget()
    if result.updated:
        render.flash(request, "good", saved)
    else:
        render.flash(request, "info", same)
    return RedirectResponse(f"{TERMS}?{urlencode({'term': term})}#{part}", status_code=303)


_NOT_SAVED = ("Not saved", "Nothing was changed. Fix what is marked below and save again.")


@router.post(TERMS + "/rates")
def save_rates(request: Request, fields: dict = Depends(_fields), _page_gate: Identity = Depends(_gate),
               identity: Identity = Depends(who.writer)):
    term = _term(fields)
    rates, confirmed, problems = treasury.read_rates(fields)
    typed = {"rates": fields.get("rates", ""), "confirmed": confirmed}
    if problems:
        return _terms(request, identity, term, form="rates", typed=typed, problems=problems, failure=_NOT_SAVED, code=422)
    result = repo.set_term_dues_rates(term, rates, confirmed, identity.email)
    return _done(request, identity, term, result, "rates", f"Saved dues rates for {term}.", f"{term} already had those rates.",
                 "Could not save the rates", form="rates", typed=typed)


@router.post(TERMS + "/prices")
def save_prices(request: Request, fields: dict = Depends(_fields), _page_gate: Identity = Depends(_gate),
                identity: Identity = Depends(who.writer)):
    term = _term(fields)
    typed = {name: fields.get(name, "") for name in ("early", "late", "increase", "cutoff")}
    asked, problems = treasury.read_prices(fields, treasury.settings(repo.load_terms(), term))
    if problems:
        return _terms(request, identity, term, form="prices", typed=typed, problems=problems, failure=_NOT_SAVED, code=422)
    result = repo.set_term_dues_schedule(term, *asked, identity.email)
    return _done(request, identity, term, result, "prices", f"Saved dues price dates for {term}.", f"{term} already had those dates.",
                 "Could not save the price dates", form="prices", typed=typed)


@router.post(TERMS + "/goal")
def save_goal(request: Request, fields: dict = Depends(_fields), _page_gate: Identity = Depends(_gate),
              identity: Identity = Depends(who.writer)):
    term = _term(fields)
    typed = {"goal": fields.get("goal", "")}
    goal, problems = treasury.read_goal(fields)
    if problems:
        return _terms(request, identity, term, form="goal", typed=typed, problems=problems, failure=_NOT_SAVED, code=422)
    result = repo.set_term_sponsorship_goal(term, goal, identity.email)
    return _done(request, identity, term, result, "goal", f"Saved the sponsorship expected in {term}.", f"{term} already had that amount.",
                 "Could not save the sponsorship amount", form="goal", typed=typed)


@router.post(TERMS + "/lock")
def lock(request: Request, fields: dict = Depends(_fields), _page_gate: Identity = Depends(_gate),
         identity: Identity = Depends(who.writer)):
    term = _term(fields)
    to = fields.get("to", "")
    if to not in ("closed", "open"):
        raise who.Refused("That is not a form from this page.", "Nothing was changed.", status=422)
    # The post names the state wanted, never "the other one": sent twice, it does not undo itself.
    result = repo.set_term_lock(term, to == "closed", identity.email)
    return _done(request, identity, term, result, "lock", f"{term} is now {to}.", f"{term} was already {to}.",
                 "Could not change the term")


async def _sponsor_fields(request: Request) -> dict[str, str]:
    try:
        form = await request.form(max_fields=MOST_SPONSOR_FIELDS)
    except FormRefused:
        raise who.Refused("That is not a form from this page.", "Nothing was saved.", status=400) from None
    return {name: value.strip() for name, value in form.multi_items() if isinstance(value, str)}


@router.post(TERMS + "/sponsors")
def save_sponsors(request: Request, fields: dict = Depends(_sponsor_fields), _page_gate: Identity = Depends(_gate),
                  identity: Identity = Depends(who.writer)):
    data.backend()
    terms = repo.load_terms()
    semester = fields.get("semester", "")
    row = None if terms.empty else terms[terms["Semester"] == semester]
    if row is None or row.empty:
        raise who.Refused("That is not one of the terms.", "Nothing was saved.", status=422)
    term = str(row.iloc[0]["TermID"])
    changes, problems, stray = treasury.read_sponsors(fields, treasury.payments(terms, semester))
    if stray:
        raise who.Refused("That is not one of this semester's sponsorship payments.",
                          "Nothing was saved. Reload the page and try again.", status=422)
    again = {"form": "sponsors", "typed": {"semester": semester} | {k: v for k, v in fields.items() if k.startswith("sponsor-")}}
    if problems:
        return _terms(request, identity, term, problems=problems, failure=_NOT_SAVED, code=422, **again)
    if treasury.settings(terms, term)["locked"]:
        return _terms(request, identity, term, code=409, **again,
                      failure=("This term is closed", f"Nothing was changed. Reopen {term} before editing its payments."))
    back = f"{TERMS}?{urlencode({'term': term, 'history': 'table', 'payments': semester})}#payments"
    if not changes:
        render.flash(request, "info", "No sponsor names were changed.")
        return RedirectResponse(back, status_code=303)
    saved, errors = 0, []
    for transaction_id, name in changes:
        result = repo.set_transaction_sponsor_name(transaction_id, name, identity.email)
        if result.error:
            errors.append(result.error)
        else:
            saved += result.updated
    data.forget()
    if errors:
        return _terms(request, identity, term, code=502, **again, failure=(
            "Some sponsor names could not be saved", f"{saved} saved, {len(errors)} not. {errors[0]}"))
    render.flash(request, "good", f"Saved {saved} sponsor name{'' if saved == 1 else 's'}.")
    return RedirectResponse(back, status_code=303)


@router.post(TERMS + "/add")
def add_term(request: Request, fields: dict = Depends(_fields), _page_gate: Identity = Depends(_gate),
             identity: Identity = Depends(who.writer)):
    data.backend()
    terms = repo.load_terms()
    typed = {name: fields.get(name, "") for name in ("id", "semester", "start", "end")}
    asked, problems = treasury.read_term(fields, terms)
    current = request.query_params.get("term")
    if problems:
        return _terms(request, identity, current, form="add", typed=typed, problems=problems, failure=_NOT_SAVED, code=422)
    result = repo.insert_term(*asked, identity.email)
    if result.error:
        return _terms(request, identity, current, form="add", typed=typed, code=502,
                      failure=("Could not add the term", f"Nothing was changed. {result.error}"))
    data.forget()
    render.flash(request, "good", f"Added {asked[0]}.")
    return RedirectResponse(f"{TERMS}?{urlencode({'term': asked[0]})}", status_code=303)


@router.get(ROUTE + "/export")
def export(request: Request, identity: Identity = Depends(_gate)):
    data.backend()
    tables = [{"name": name, "rows": len(frame), "href": f"{ROUTE}/export/{name}.csv"} for name, frame in treasury.exports().items()]
    return render.page(request, "treasury.html", _common(identity, "export") | {"tables": tables})


@router.get(ROUTE + "/export/{name}.csv")
def export_file(name: str, identity: Identity = Depends(_gate)):
    if name not in treasury.EXPORTS:
        raise who.Refused("There is no such export.", "The Export view lists the six there are.", status=404)
    data.backend()
    body = treasury.exports()[name].to_csv(index=False).encode("utf-8")
    return Response(body, media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="{name}.csv"', "Cache-Control": "no-store",
    })
