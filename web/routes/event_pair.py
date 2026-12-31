"""
Events > Charges > Pair one at a time (`pairing.py`).

  GET  /events/charges/pair            ?semester=<name> &charge=<id> &bulk=1
  POST /events/charges/pair/answer     one charge: the event it was for, or a kind of spending that needed none
  POST /events/charges/pair/confirm    the strong matches ticked in the list, after it was shown

The treasurer's (and an admin's) job, like the rest of Charges; the President can look at the month's
map but has nothing to do here. An answer is checked against the page as it stands now: the charge,
the events it was offered, and that nobody settled it differently in the meantime.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from starlette.datastructures import FormData

import chargemap
import data
import identity as who
import pairing
import render
from ais_fmd.auth import Identity
from ais_fmd.data import repositories as repo
from ais_fmd.domain import charge_links as cl
from ais_fmd.domain import events as events_domain
from routes.event_charges import _CHANGED, _form, _settle, _turned_down, _whole

router = APIRouter()
ROUTE = pairing.ROUTE
_gate = who.tab("events", chargemap.ROUTE)
LAST = "pair_last"        # the answer just given, said once above the next charge with a way back to it


def _open(identity: Identity, asked: pairing.Asked) -> tuple[chargemap.Book, pairing.Pile | None]:
    data.backend()
    book = chargemap.open_book(identity)
    return book, pairing.open_pile(book, repo.load_bundle().terms, asked)


def _page(request: Request, identity: Identity, asked: pairing.Asked, *, problem: str = "", typed: dict | None = None, code: int = 200):
    book, pile = _open(identity, asked)
    if pile is None:
        return render.page(request, "pair.html", {"state": "no-events"}, status=code)
    asked = pile.asked
    at = asked.charge if asked.charge in pile.full.charges else (pile.queue[0] if pile.queue else None)
    ids = pairing.strong(book, pile)
    last = request.session.pop(LAST, None)
    if not isinstance(last, dict) or last.get("by") != identity.email:
        last = None
    return render.page(request, "pair.html", {
        "state": "pair", "asked": asked, "semesters": pile.semesters, "since": pile.since, "m": pairing.meter(pile),
        "c": pairing.card(book, pile, at) if at is not None else None, "strong": len(ids),
        "bulk": pairing.bulk_rows(book, pile, ids) if asked.bulk and ids else None,
        "bulk_href": asked.href(bulk=True, charge=None), "closed": asked.href(bulk=False, charge=None),
        "last": {"text": str(last.get("text") or ""), "back": asked.href(charge=last["tid"], bulk=False) if last.get("tid") in pile.full.charges else ""} if last else None,
        "problem": problem, "typed": typed or {},
    }, status=code)


@router.get(ROUTE)
def pair(request: Request, _page_gate: Identity = Depends(_gate), identity: Identity = Depends(who.writer)):
    return _page(request, identity, pairing.read(request.query_params))


@router.post(ROUTE + "/answer")
def answer(request: Request, form: FormData = Depends(_form), _page_gate: Identity = Depends(_gate),
           identity: Identity = Depends(who.writer)):
    asked = pairing.read(form)
    book, pile = _open(identity, asked)
    charge = pile.full.charges.get(_whole(form.get("charge"))) if pile else None
    if charge is None:
        raise _CHANGED
    asked = pile.asked
    if str(form.get("was") or "") != pairing.state_of(charge):
        render.flash(request, "warn", f"{charge.label} was changed since you opened it, so your answer was not saved. This is how it stands now.")
        return RedirectResponse(asked.href(charge=charge.id, bulk=False), status_code=303)

    if form.get("event"):
        event_id = _whole(form.get("event"))
        if event_id not in pairing.offered(book, charge):
            raise _CHANGED
        if event_id == charge.event_id and charge.state == cl.INFERRED:
            _settle(repo.confirm_event_links([charge.id], None, identity.email))
        elif not (event_id == charge.event_id and charge.state == cl.CONFIRMED):
            _settle(repo.link_transactions_to_events([(charge.id, event_id)], identity.email, None))
        said = f"{charge.label}, ${charge.amount:,.2f}, matched to {book.event_title(event_id)}."
    elif "label" in form:
        label, typed = str(form.get("label") or ""), str(form.get("note") or "")[:2000]
        reason, problem = cl.no_event_reason(label, typed)
        if not problem and len(" ".join(typed.split())) > cl.NOTE_MAX:
            problem = f"Keep the note under {cl.NOTE_MAX} characters."
        if problem:
            again = pairing.Asked(semester=asked.semester, charge=charge.id)
            return _page(request, identity, again, problem=problem, typed={"label": label, "note": typed}, code=422)
        _turned_down(repo.reject_event_match(charge.id, events_domain.NO_EVENT, identity.email, None, reason))
        said = f"{charge.label}, ${charge.amount:,.2f}, saved as {label.lower()}."
    else:
        render.flash(request, "warn", "Pick an event first.")
        return RedirectResponse(asked.href(charge=charge.id, bulk=False), status_code=303)

    data.forget()
    request.session[LAST] = {"tid": charge.id, "text": said[:240], "by": identity.email}
    # The next open charge, in the order it would have come; the pile without the one just answered.
    following = cl.next_to_review(pile.queue, charge.id)
    return RedirectResponse(asked.href(charge=following if following != charge.id else None, bulk=False), status_code=303)


@router.post(ROUTE + "/confirm")
def confirm(request: Request, form: FormData = Depends(_form), _page_gate: Identity = Depends(_gate),
            identity: Identity = Depends(who.writer)):
    asked = pairing.read(form)
    book, pile = _open(identity, asked)
    ids = list(dict.fromkeys(_whole(value) for value in form.getlist("charge")))
    if pile is None:
        raise _CHANGED
    asked = pile.asked
    if not ids:
        render.flash(request, "warn", "Nothing was confirmed. Tick at least one match.")
        return RedirectResponse(asked.href(bulk=True, charge=None), status_code=303)
    allowed = set(pairing.strong(book, pile))
    for charge_id in ids:
        # The event each row showed goes along: a match that has since become another one is not confirmed unseen.
        if charge_id not in allowed or str(form.get(f"event-{charge_id}") or "") != str(pile.full.charges[charge_id].event_id):
            raise _CHANGED
    result = repo.confirm_event_links(ids, None, identity.email)
    _settle(result)
    data.forget()
    render.flash(request, "good", f"Confirmed {cl.plural(len(ids), 'match', 'matches')}.")
    return RedirectResponse(asked.href(bulk=False, charge=None), status_code=303)
