"""
Events > Calendar (`ais_fmd/views/Events.py`): the club calendar next to the money.

  GET  /events                 ?semester= &committee=<id> | show=mine &view=list &month=2026-10
                               &conf=High,Medium &sort= &event=<id>   (event: that event's panel, open)
                               &plan=<id>   (an event a committee sent from its plan, open)
  POST /events/sync            read a schedule workbook or calendar file; nothing is stored yet
  POST /events/sync/save       store the events that were read
  POST /events/link            link the ticked purchases in "Purchases that may belong to an event"
  POST /events/event/link      add one purchase to the open event
  POST /events/event/confirm   confirm a link the rules inferred
  POST /events/event/move      move a purchase to another event
  POST /events/event/unlink    take a purchase off its event

Everyone opens the page. Who may change what:

  Treasurer, Admin   everything
  VP                 nothing: they see the calendar and what their own events cost. Matching purchases to
                     events is the treasurer's job, so the matching table is not on a VP's page either
  President, Member  nothing

Every write is checked three times. The role, here. Then the request against what
the page would have offered this person, worked out again from the stored rows
(`clubevents.term_view`, `clubevents.panel`): a purchase or an event the page did
not offer is refused before anything is written. Then the shared repository, which
is handed the budget lines this person may link and refuses any pair outside them.
"""

from __future__ import annotations

from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pandas as pd
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response
from starlette.datastructures import FormData, QueryParams, UploadFile
from starlette.exceptions import HTTPException as FormRefused

import attendance
import clubevents
import data
import identity as who
import nav
import render
import schedulebook
from ais_fmd.auth import Identity
from ais_fmd.config import vp_committees
from ais_fmd.data import repositories as repo
from ais_fmd.domain import charge_links
from ais_fmd.domain import events as events_domain

router = APIRouter()
ROUTE = clubevents.ROUTE
SHEET, PLAN = "/events/schedule.xlsx", "/events/plan"
CAMPUS = ZoneInfo("America/New_York")
_gate = who.tab("events", ROUTE)

MOST_FIELDS = 2500      # the matching table sends three fields a row

_TOO_BIG = who.Refused("That file is too large.", "Nothing was read. The most this page takes is 2 MB.", status=413)
_STALE = who.Refused(
    "That file has to be read again.",
    "Nothing was synced. The page it was read on is too old, or was read by someone else. Choose the file again.", status=409)
_NOT_YOURS = who.Refused("That purchase is not yours to link.", "Nothing was changed.")
_OTHER_EVENT = who.Refused("That is another committee's event.", "Nothing was changed.")
_CHANGED = who.Refused(
    "The page has changed since you opened it.",
    "Nothing was changed. That purchase or event is no longer offered there. Open the page again and try once more.", status=409)


def _nothing_to_change(identity: Identity) -> who.Refused:
    if identity.read_only:
        return who.Refused("Read-only access.", f"You are signed in as {identity.role.label}, who can see everything and change nothing.")
    return who.Refused("Linking purchases to events is the treasurer's job.", "Nothing was changed.")


# --- The page ----------------------------------------------------------------------------


def _page(request: Request, identity: Identity, asked: clubevents.Asked, *, staged: dict | None = None,
          problem: clubevents.Unreadable | None = None, code: int = 200):
    data.backend()
    scope = clubevents.scope_of(identity)
    if scope.scoped and identity.committee_id is None:
        return render.page(request, "events.html", {"state": "unassigned", "scope": scope})
    book = clubevents.open_book(identity)
    context = {
        "state": "calendar", "scope": scope, "sync": clubevents.sync_status(book), "problem": problem,
        "staged": staged, "sealed": clubevents.seal(staged) if staged else "",
    }
    if book.events.empty and not book.sent:
        return render.page(request, "events.html", context | {"state": "empty"}, status=code)
    view = clubevents.term_view(book, asked)
    if not view["semesters"]:
        return render.page(request, "events.html", context | {"state": "no-term"}, status=code)
    asked = view["asked"]
    panel = clubevents.panel(book, asked.event) if asked.event is not None else None
    if panel is None and asked.plan is not None:
        panel = clubevents.sent_panel(book, asked.plan)
    elif panel and not panel["missing"]:
        event = book.event(asked.event)
        named = dict(zip(book.terms["TermID"], book.terms["Semester"]))
        panel["came_href"] = attendance.link_for(identity, event, str(named.get(event["term_id"]) or ""))
        panel["came"] = pd.notna(event["attendance"])
    return render.page(request, "events.html", context | {
        "v": view, "asked": asked, "panel": panel,
        "here": asked.href(), "closed": asked.href(event=None, plan=None),
        "month_href": asked.href(view="month", event=None, plan=None), "list_href": asked.href(view="list", event=None, plan=None),
    }, status=code)


@router.get(ROUTE)
def events(request: Request, identity: Identity = Depends(_gate)):
    return _page(request, identity, clubevents.read(request.query_params, identity))


@router.get(SHEET)
def schedule_sheet(request: Request, identity: Identity = Depends(_gate)):
    """The events as a spreadsheet to keep: the club calendar, with the plans this person may open (schedulebook.py)."""
    data.backend()
    if identity.committee_scoped and identity.committee_id is None:
        raise who.Refused("No committee assigned to your account.", "Ask the treasurer to add your email under Officer Access.")
    own = tuple(vp_committees.budget_ids_for(identity.committee_id)) if identity.committee_scoped else None
    plans = own is not None or any(t.route == PLAN for t in nav.tabs_for(identity, nav.BY_KEY["events"]))
    made = schedulebook.build(own, plans=plans, opens_on=str(request.query_params.get("semester") or ""))
    if made is None:
        raise who.Refused("There are no events to download.", "Sync a schedule or add events to a plan first.", status=404)
    name = f"{schedulebook.NAME} {datetime.now(CAMPUS):%Y-%m-%d}.xlsx"
    return Response(made, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


# --- Forms -------------------------------------------------------------------------------


async def _form(request: Request) -> FormData:
    try:
        return await request.form(max_files=0, max_fields=MOST_FIELDS)
    except FormRefused:
        raise who.Refused("That is not a form from this page.", "Nothing was changed.", status=400) from None


def _number(form: FormData, name: str) -> int:
    value = form.get(name)
    text = value.strip() if isinstance(value, str) else ""
    if not (text.isascii() and text.isdigit() and len(text) <= 9):
        raise who.Refused("That is not a form from this page.", "Nothing was changed.", status=400)
    return int(text)


def _asked(form: FormData, identity: Identity) -> clubevents.Asked:
    """The view the form was sent from: only this page's own address is read, and it is read as a visit would be."""
    parts = urlsplit(str(form.get("back") or ""))
    if parts.scheme or parts.netloc or parts.path != ROUTE:
        return clubevents.Asked()
    return clubevents.read(QueryParams(parts.query), identity)


def _settle(result, identity: Identity) -> None:
    """Raise for a write that did not go through. A refusal is a 403; anything else is the backend's own failure."""
    if not (result.error or result.failed):
        return
    if result.failed or result.error == repo.READ_ONLY_MESSAGE:
        raise who.Refused("That purchase could not be linked.", result.error or "It is not yours to link, or is already confirmed on an event.")
    raise who.Refused("The change could not be saved.", f"Nothing was changed. {result.error}", status=502)


# --- Syncing events from a file ----------------------------------------------------------


async def _sent(request: Request) -> tuple[str, bytes]:
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > clubevents.MOST_BYTES + 64 * 1024:
        raise _TOO_BIG
    try:
        form = await request.form(max_files=1, max_fields=2)
    except FormRefused:
        raise who.Refused("That is not an upload from this page.", "Choose one file and send it from the page.", status=400) from None
    sent = form.get("schedule")
    if not isinstance(sent, UploadFile) or not sent.filename:
        return "", b""
    content = await sent.read(clubevents.MOST_BYTES + 1)
    if len(content) > clubevents.MOST_BYTES:
        raise _TOO_BIG
    return clubevents.name_of(sent.filename), content


@router.post(ROUTE + "/sync")
def sync_read(request: Request, sent: tuple[str, bytes] = Depends(_sent), _page_gate: Identity = Depends(_gate),
              identity: Identity = Depends(who.writer)):
    name, content = sent
    data.backend()
    if not name:
        nothing = clubevents.Unreadable("No file was chosen", "Choose the schedule workbook or calendar file, then press Read this file.")
        return _page(request, identity, clubevents.Asked(), problem=nothing, code=422)
    try:
        staged = clubevents.stage(name, content, clubevents.open_book(identity), identity.email)
    except clubevents.Unreadable as problem:
        return _page(request, identity, clubevents.Asked(), problem=problem, code=422)
    return _page(request, identity, clubevents.Asked(), staged=staged)


@router.post(ROUTE + "/sync/save")
def sync_save(request: Request, form: FormData = Depends(_form), _page_gate: Identity = Depends(_gate),
              identity: Identity = Depends(who.writer)):
    staged = clubevents.unseal(form.get("staged"), identity.email)
    if staged is None:
        raise _STALE
    if not staged["events"]:
        raise who.Refused("That file had no events to sync.", "Nothing was changed.", status=422)
    data.backend()
    result = repo.sync_events(staged["events"], identity.email)
    if result.error:
        _settle(result, identity)
    data.forget()
    render.flash(request, "good", f"Synced: {result.updated} new, {result.unchanged} updated.")
    return RedirectResponse(ROUTE, status_code=303)


# --- Linking purchases from the matching table -------------------------------------------


@router.post(ROUTE + "/link")
def link(request: Request, form: FormData = Depends(_form), identity: Identity = Depends(_gate)):
    scope = clubevents.scope_of(identity)
    if not scope.can_add:
        raise _nothing_to_change(identity)
    data.backend()
    asked = _asked(form, identity)
    book = clubevents.open_book(identity)
    view = clubevents.term_view(book, asked)
    suggested, choices = view["suggested"], set(view["choices"])
    ticked = {value for value in form.getlist("link") if isinstance(value, str)}
    pairs: list[tuple[int, int]] = []
    for raw in form.getlist("row"):
        if not (isinstance(raw, str) and raw.isascii() and raw.isdigit() and len(raw) <= 9):
            raise who.Refused("That is not a form from this page.", "Nothing was changed.", status=400)
        charge = int(raw)
        if book.purchase(charge) is None:
            raise _NOT_YOURS                 # not a purchase this person can see: another committee's, or none at all
        if charge not in suggested:
            raise _CHANGED
        event = _number(form, f"event-{charge}") if f"event-{charge}" in form else suggested[charge]
        if event not in choices:
            row = book.event(event)
            raise _OTHER_EVENT if row is not None and not scope.is_mine(row["committee_id"]) else _CHANGED
        # As on the Streamlit page: a row counts if it is ticked, or if its event was changed from the guess.
        if raw in ticked or event != suggested[charge]:
            pairs.append((charge, event))
    back = asked.href(event=None, plan=None)
    if not pairs:
        render.flash(request, "warn", "Nothing was linked. Tick the purchases to link, or pick the right event for one.")
        return RedirectResponse(back + "#matches", status_code=303)
    result = repo.link_transactions_to_events(pairs, identity.email, scope.link_scope)
    if result.updated:
        data.forget()
    if result.updated and result.failed:
        # Some went through before the backend refused the rest: say both, since the first are stored.
        render.flash(request, "warn", f"Linked {result.updated} purchase(s). {len(result.failed)} could not be linked: "
                                      "not yours to link, or already confirmed on an event.")
        return RedirectResponse(back + "#matches", status_code=303)
    _settle(result, identity)
    render.flash(request, "good", f"Linked {result.updated} purchase(s).")
    return RedirectResponse(back + "#matches", status_code=303)


# --- One event's panel -------------------------------------------------------------------


def _open_panel(form: FormData, identity: Identity) -> tuple[clubevents.Asked, clubevents.Book, dict, int]:
    """The event a panel form names, as this person sees it, and the purchase the form is about."""
    data.backend()
    asked = _asked(form, identity)
    book = clubevents.open_book(identity)
    event_id, charge = _number(form, "event"), _number(form, "charge")
    panel = clubevents.panel(book, event_id)
    if panel["missing"]:
        raise who.Refused("This event is no longer on the calendar.", "Nothing was changed.", status=404)
    if not panel["mine"]:
        raise _OTHER_EVENT
    return clubevents.Asked(**{**asked.__dict__, "event": event_id}), book, panel, charge


def _done(request: Request, asked: clubevents.Asked, message: str):
    data.forget()
    render.flash(request, "good", message)
    return RedirectResponse(asked.href(), status_code=303)


@router.post(ROUTE + "/event/link")
def panel_link(request: Request, form: FormData = Depends(_form), identity: Identity = Depends(_gate)):
    scope = clubevents.scope_of(identity)
    if not scope.can_add:
        raise _nothing_to_change(identity)
    asked, book, panel, charge = _open_panel(form, identity)
    if book.purchase(charge) is None:
        raise _NOT_YOURS
    if charge not in panel["suggested"] | panel["candidates"]:
        raise _CHANGED
    result = repo.link_transactions_to_events([(charge, panel["id"])], identity.email, scope.link_scope)
    _settle(result, identity)
    return _done(request, asked, "Linked.")


@router.post(ROUTE + "/event/confirm")
def panel_confirm(request: Request, form: FormData = Depends(_form), identity: Identity = Depends(_gate)):
    scope = clubevents.scope_of(identity)
    if not scope.can_add:
        raise _nothing_to_change(identity)
    asked, book, panel, charge = _open_panel(form, identity)
    if book.purchase(charge) is None:
        raise _NOT_YOURS
    if charge not in panel["inferred"]:
        raise _CHANGED
    result = repo.confirm_event_links([charge], scope.link_scope, identity.email)
    if result.failed and not result.error:
        raise who.Refused("That purchase isn't yours to confirm.", "Nothing was changed.")
    _settle(result, identity)
    return _done(request, asked, "Confirmed.")


@router.post(ROUTE + "/event/refuse")
def panel_refuse(request: Request, form: FormData = Depends(_form), _page_gate: Identity = Depends(_gate),
                 identity: Identity = Depends(who.writer)):
    """
    "No": these charges were not for this event. The pair is remembered, so it is never offered again, and the charge
    goes back to Pair charges. With `social`, each is saved as a night out the calendar doesn't have: nothing is left to ask.
    """
    asked, _book, panel, _first = _open_panel(form, identity)
    charges = list(dict.fromkeys(int(c) for c in form.getlist("charge") if isinstance(c, str) and c.isascii() and c.isdigit() and len(c) <= 9))
    if not set(charges) <= panel["inferred"] | panel["suggested"]:
        raise _CHANGED
    social = bool(form.get("social"))
    for charge in charges:
        result = (repo.reject_event_match(charge, events_domain.NO_EVENT, identity.email, None, charge_links.IMPROMPTU) if social
                  else repo.reject_event_match(charge, panel["id"], identity.email))
        _settle(result, identity)
    many = f"{len(charges)} charges" if len(charges) > 1 else "1 charge"
    return _done(request, asked, f"Saved {many} as an impromptu social." if social else f"Took {many} off this event.")


@router.post(ROUTE + "/event/move")
def panel_move(request: Request, form: FormData = Depends(_form), _page_gate: Identity = Depends(_gate),
               identity: Identity = Depends(who.writer)):
    asked, book, panel, charge = _open_panel(form, identity)
    target = _number(form, "target")
    if charge not in panel["linked"] or target not in panel["targets"].get(charge, set()):
        raise _CHANGED
    result = repo.link_transactions_to_events([(charge, target)], identity.email, None)
    _settle(result, identity)
    return _done(request, asked, f"Moved to {book.event_name(target)}.")


@router.post(ROUTE + "/event/unlink")
def panel_unlink(request: Request, form: FormData = Depends(_form), _page_gate: Identity = Depends(_gate),
                 identity: Identity = Depends(who.writer)):
    asked, _book, panel, charge = _open_panel(form, identity)
    if charge not in panel["linked"]:
        raise _CHANGED
    result = repo.unlink_transaction_from_event(charge, identity.email)
    _settle(result, identity)
    return _done(request, asked, "Unlinked.")
