"""
Events > Charges (`ais_fmd/views/EventCharges.py`): a month of charges drawn beside
the events they paid for.

  GET  /events/charges            ?month=2026-10 &committee=<id> &show=review|confirmed|all
                                  &look=table                           the treasurer: the open charges as a table to tick
                                  &charge=<id> [&step=dispute|unlink]   that charge's panel: which event was this for?
                                  &event=<id>                           that event's panel: what did it cost?
                                  &done=1                               the review ran out of charges
                                  &bulk=1                               the bulk confirm, asking
  POST /events/charges/confirm    confirm one guessed link, a week's strong matches, or the bulk set
  POST /events/charges/link       link a charge to an event, or move it (the panel, a box, or a drag on the map)
  POST /events/charges/table      the treasurer: link the rows ticked in the table, each to its event
  POST /events/charges/reject     "Not this event" in one click: a suggestion, or the treasurer's no to a guess
  POST /events/charges/dispute    a VP's "Not this event" to a stored link: it goes, the charge goes to the treasurer
  POST /events/charges/file       "No event needed": a label and a note, nothing else about the charge changes
  POST /events/charges/unfile     put a filed charge back in review
  POST /events/charges/event      an event's ticked charges: confirm the guessed ones, link the rest
  POST /events/charges/unlink     the treasurer takes a charge off its event
  POST /events/charges/undo       take back the last link, move or filing

The treasurer's weekly job: they upload the statement, then say here what each charge was for. The President may
look. A VP has no Charges page (`nav`, Mason, 2026-12-26): theirs is to plan events and stay under budget. The rules
for a VP below are kept as a second lock behind that. Who may change what:

  Treasurer, Admin   everything but a VP's "Not this event" with a reason, which is a VP's way of asking them
  VP                 their own committee's charges: confirm a guess, turn a suggestion down, say
                     "Not this event" to a stored link, file one as needing no event, and link one
                     nobody has confirmed to their own committee's event
  President          nothing ("View only")

An answer given in a charge's panel brings up the next charge of the review in its
place (`cl.next_to_review`), with the answer said once above it; one given on the
map, or to a charge outside the review, returns to the map.

Every write is checked three times: the role, here; the request against the month's
picture as this person sees it, built again from the stored rows
(`chargemap.view`), so a charge or an event the page did not offer is refused
before anything is written; and the shared repository, which is handed a VP's own
budget lines and refuses anything outside them.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from starlette.datastructures import FormData, QueryParams
from starlette.exceptions import HTTPException as FormRefused

import chargemap
import data
import identity as who
import render
from ais_fmd.auth import Identity
from ais_fmd.data import repositories as repo
from ais_fmd.domain import charge_links as cl
from ais_fmd.domain import events as events_domain
from ais_fmd.domain import flags as flags_domain

router = APIRouter()
ROUTE = chargemap.ROUTE
_gate = who.tab("events", ROUTE)

MOST_FIELDS = 2500      # the table sends three fields a charge

_BAD_FORM = who.Refused("That is not a form from this page.", "Nothing was changed.", status=400)
_NOT_YOURS = who.Refused("That charge is not yours to change.", "Nothing was changed. A VP sees and changes only their own committee's charges.")
_OTHER_EVENT = who.Refused("You can only link charges to your own committee's events.", "Nothing was changed.")
_CHANGED = who.Refused(
    "The page has changed since you opened it.",
    "Nothing was changed. That charge or event is no longer offered there. Open the page again and try once more.", status=409)
_CONFIRMED = who.Refused("That link is confirmed, so only the treasurer can move it.",
                         'Nothing was changed. Say "Not this event" if it is wrong.')


def _nothing_to_change(identity: Identity) -> who.Refused:
    if identity.read_only:
        return who.Refused("Read-only access.", f"You are signed in as {identity.role.label}, who can see everything and change nothing.")
    return who.Refused("Confirming links is for the treasurer and the VPs.", "Nothing was changed.")


# --- The page ----------------------------------------------------------------------------


def _last(request: Request, identity: Identity, asked: chargemap.Asked, seen: dict) -> dict | None:
    """The answer just given in the panel, shown once: above the charge it led to, with a way back to its own."""
    slot = request.session.pop(chargemap.LAST, None)
    if not isinstance(slot, dict) or slot.get("by") != identity.email:
        return None
    if asked.event is not None and slot.get("event") == asked.event:
        return {"text": str(slot.get("text") or ""), "back": ""}
    if asked.charge is None or slot.get("next") != asked.charge:
        return None
    back = slot.get("tid")
    return {"text": str(slot.get("text") or ""),
            "back": asked.at(back) if back != asked.charge and back in seen["full"].charges else ""}


def _undo(request: Request, identity: Identity, seen: dict) -> dict | None:
    """The last link or move, if this person made it and its charge is still in view."""
    slot = request.session.get(chargemap.UNDO)
    if not isinstance(slot, dict) or slot.get("by") != identity.email or slot.get("tid") not in seen["full"].charges:
        return None
    return slot


def _page(request: Request, identity: Identity, asked: chargemap.Asked, *, typed: dict | None = None,
          problem: str = "", code: int = 200):
    data.backend()
    scope = chargemap.scope_of(identity)
    if scope.scoped and identity.committee_id is None:
        return render.page(request, "charges.html", {"state": "unassigned", "scope": scope})
    book = chargemap.open_book(identity)
    seen = chargemap.view(book, asked)
    if seen["state"] != "map":
        return render.page(request, "charges.html", {"state": seen["state"], "scope": scope}, status=code)
    asked = seen["asked"]
    panel = event = None
    if asked.charge is not None:
        panel = chargemap.panel(book, seen, asked)
    elif asked.event is not None:
        event = chargemap.event_panel(book, seen, asked)
    elif asked.done:
        panel = chargemap.finished(seen)
    last = _last(request, identity, asked, seen)
    return render.page(request, "charges.html", {
        "state": "map", "scope": scope, "v": seen, "asked": asked, "panel": panel, "event": event, "last": last,
        "typed": typed or {}, "problem": problem,
        "here": asked.href(), "closed": asked.closed(), "undo": _undo(request, identity, seen) if scope.can_act else None,
        "dispute_href": asked.href(step="dispute"), "unlink_href": asked.href(step="unlink"), "panel_href": asked.href(step=""),
    }, status=code)


@router.get(ROUTE)
def charges(request: Request, identity: Identity = Depends(_gate)):
    return _page(request, identity, chargemap.read(request.query_params, identity))


# --- Forms -------------------------------------------------------------------------------


async def _form(request: Request) -> FormData:
    try:
        return await request.form(max_files=0, max_fields=MOST_FIELDS)
    except FormRefused:
        raise _BAD_FORM from None


def _whole(value: object) -> int:
    text = value.strip() if isinstance(value, str) else ""
    if not (text.isascii() and text.isdigit() and len(text) <= 9):
        raise _BAD_FORM
    return int(text)


def _seen(form: FormData, identity: Identity) -> tuple[chargemap.Asked, chargemap.Book, dict]:
    """
    The month the form was sent from, as this person sees it now. Only this page's own
    address is read from `back`, and it is read as a visit would be.
    """
    data.backend()
    parts = urlsplit(str(form.get("back") or ""))
    own = not parts.scheme and not parts.netloc and parts.path == ROUTE
    asked = chargemap.read(QueryParams(parts.query), identity) if own else chargemap.Asked()
    book = chargemap.open_book(identity)
    seen = chargemap.view(book, asked)
    if seen["state"] != "map":
        raise _CHANGED
    return seen["asked"], book, seen


def _charge(book: chargemap.Book, seen: dict, charge_id: int) -> cl.ChargeItem:
    charge = seen["full"].charges.get(charge_id)
    if charge is None:
        # Not a purchase this person can see at all (another committee's, or none), or just not in this month.
        raise _CHANGED if book.has_charge(charge_id) else _NOT_YOURS
    return charge


def _settle(result) -> None:
    """Raise for a write that did not go through. A refusal is a 403; anything else is the backend's own failure."""
    if not (result.error or result.failed):
        return
    if result.failed or result.error == repo.READ_ONLY_MESSAGE:
        raise who.Refused("That charge could not be changed.", result.error or "It is not yours to change. Nothing was changed.")
    raise who.Refused("The change could not be saved.", f"Nothing was changed. {result.error}", status=502)


def _back(request: Request, asked: chargemap.Asked, kind: str, message: str, charge_id: int | None = None):
    """Back to the map with the panel closed, at the charge that was changed."""
    data.forget()
    render.flash(request, kind, message)
    return RedirectResponse(asked.closed() + (f"#charge-{charge_id}" if charge_id is not None else ""), status_code=303)


def _answered(request: Request, identity: Identity, form: FormData, asked: chargemap.Asked, seen: dict, charge: cl.ChargeItem,
              said: str, on_map: str | None = None):
    """
    A charge was answered. In the panel, during the review, the next charge comes up in
    its place and `said` is shown once above it; with none left the panel says so.
    Answered on the map, or outside the review (a confirmed link being changed), it
    returns to the map with `on_map`.
    """
    queue = seen["queue"]
    if form.get("from") != "panel" or charge.id not in queue:
        return _back(request, asked, "good", on_map or said, charge.id)
    data.forget()
    following = cl.next_to_review(queue, charge.id)
    if following is None:
        request.session.pop(chargemap.LAST, None)
        return RedirectResponse(asked.href(charge=None, step="", event=None, bulk=False, done=True), status_code=303)
    request.session[chargemap.LAST] = {"tid": charge.id, "text": said[:200], "by": identity.email, "next": following}
    return RedirectResponse(asked.at(following), status_code=303)


def _stays(request: Request, identity: Identity, asked: chargemap.Asked, charge: cl.ChargeItem, said: str):
    """The charge's panel stays open on the same charge, with what was just done said once above it."""
    data.forget()
    request.session[chargemap.LAST] = {"tid": charge.id, "text": said[:200], "by": identity.email, "next": charge.id}
    return RedirectResponse(asked.at(charge.id), status_code=303)


def _turned_down(result) -> None:
    """Raise for a "not this event" or a filing that did not go through: the backend's refusals are in words."""
    if not result.error:
        return
    refused = result.error.startswith(("That charge", "That link")) or result.error == repo.READ_ONLY_MESSAGE
    raise who.Refused("That charge could not be changed.", f"Nothing was changed. {result.error}", status=403 if refused else 502)


# --- Confirm -----------------------------------------------------------------------------


@router.post(ROUTE + "/confirm")
def confirm(request: Request, form: FormData = Depends(_form), identity: Identity = Depends(_gate)):
    scope = chargemap.scope_of(identity)
    if not scope.can_act:
        raise _nothing_to_change(identity)
    asked, book, seen = _seen(form, identity)
    full = seen["full"]
    ids = list(dict.fromkeys(_whole(value) for value in form.getlist("charge")))
    if not ids:
        raise _BAD_FORM
    found = [_charge(book, seen, charge_id) for charge_id in ids]
    if len(ids) == 1:
        if not chargemap.may_confirm(scope, found[0]):
            raise _CHANGED
    elif not set(ids) <= set(cl.bulk_ids(full, scope.my_ids)):
        raise _CHANGED               # several at once: strong and probable matches only, never a weak guess
    amount = sum(charge.amount for charge in found)
    first = found[0] if len(found) == 1 else None
    count = cl.confirmed_cost_count(full, first.event_id) if first is not None else None

    result = repo.confirm_event_links(ids, scope.link_scope, identity.email)
    if result.error:
        _settle(result)
    request.session.pop(chargemap.UNDO, None)     # confirming can't be undone here; an older undo would now mislead
    if result.failed:
        if not result.updated:
            raise who.Refused("That charge wasn't yours to confirm, so it was left alone." if len(result.failed) == 1 else
                              f"{cl.plural(len(result.failed), 'charge')} weren't yours to confirm, so they were left alone.",
                              "Nothing was changed.")
        return _back(request, asked, "warn", f"Confirmed {cl.plural(result.updated, 'link')}. "
                     f"{cl.plural(len(result.failed), 'charge')} weren't yours to confirm, so they were left alone.")
    if first is not None:
        title = book.event_title(first.event_id)
        message = "Confirmed." if count is None else f"Confirmed. {title} now has {cl.plural(count, 'confirmed cost')}."
        return _answered(request, identity, form, asked, seen, first, f"{first.label} confirmed for {title}.", message)
    return _back(request, asked, "good", f"Confirmed {cl.plural(result.updated, 'link')} · ${amount:,.0f}.")


# --- Link, or move -----------------------------------------------------------------------


@router.post(ROUTE + "/link")
def link(request: Request, form: FormData = Depends(_form), identity: Identity = Depends(_gate)):
    scope = chargemap.scope_of(identity)
    if not scope.can_act:
        raise _nothing_to_change(identity)
    charge_id, event_id = _whole(form.get("charge")), _whole(form.get("event"))
    asked, book, seen = _seen(form, identity)
    charge = _charge(book, seen, charge_id)
    if not chargemap.may_move(scope, charge):
        raise _CONFIRMED
    if book.event(event_id) is None:
        raise _CHANGED
    if not book.money_ok(event_id):
        raise _OTHER_EVENT
    if event_id == charge.event_id and charge.state != cl.SUGGESTED:
        return _back(request, asked, "info", f"{charge.label} is already on {book.event_title(event_id)}.", charge.id)
    if event_id not in chargemap.targets(book, seen["full"], charge):
        raise _CHANGED
    result = repo.link_transactions_to_events([(charge.id, event_id)], identity.email, scope.link_scope)
    _settle(result)
    # One undo slot, only for what existing calls can reverse exactly.
    if charge.tier in (cl.T_NONE, cl.T_SUGGESTION):
        request.session[chargemap.UNDO] = {"tid": charge.id, "event_id": None, "by": identity.email,
                                           "text": f"linking {charge.label} to {book.event_title(event_id)}"[:200]}
    elif charge.tier == cl.T_CONFIRMED and charge.event_id is not None:
        request.session[chargemap.UNDO] = {"tid": charge.id, "event_id": charge.event_id, "by": identity.email,
                                           "text": f"moving {charge.label} to {book.event_title(event_id)}"[:200]}
    else:
        request.session.pop(chargemap.UNDO, None)
    return _answered(request, identity, form, asked, seen, charge, f"{charge.label} linked to {book.event_title(event_id)}.",
                     f"Linked {charge.label} to {book.event_name(event_id)}.")


@router.post(ROUTE + "/undo")
def undo(request: Request, form: FormData = Depends(_form), identity: Identity = Depends(_gate)):
    scope = chargemap.scope_of(identity)
    if not scope.can_act:
        raise _nothing_to_change(identity)
    asked, book, seen = _seen(form, identity)
    slot = _undo(request, identity, seen)
    request.session.pop(chargemap.UNDO, None)
    if slot is None:
        raise who.Refused("There is nothing to undo.", "Nothing was changed.", status=409)
    if slot.get("filed"):
        result = repo.clear_event_rejection(int(slot["tid"]), events_domain.NO_EVENT, identity.email, scope.link_scope)
    elif slot.get("event_id") is None:
        result = repo.unlink_transaction_from_event(int(slot["tid"]), identity.email)
    else:
        result = repo.link_transactions_to_events([(int(slot["tid"]), int(slot["event_id"]))], identity.email, scope.link_scope)
    failed = getattr(result, "failed", None)
    if result.error or failed:
        raise who.Refused("That couldn't be undone.", result.error or "Nothing was changed.",
                          status=403 if failed or result.error == repo.READ_ONLY_MESSAGE else 502)
    return _back(request, asked, "good", "Undone.", int(slot["tid"]))


# --- "Not this event", and unlink --------------------------------------------------------


@router.post(ROUTE + "/dispute")
def dispute(request: Request, form: FormData = Depends(_form), identity: Identity = Depends(_gate)):
    scope = chargemap.scope_of(identity)
    if not scope.can_act:
        raise _nothing_to_change(identity)
    if not scope.scoped:
        raise who.Refused('"Not this event" is how a VP asks the treasurer.', "Nothing was changed. As treasurer, unlink the charge or move it.")
    asked, book, seen = _seen(form, identity)
    charge = _charge(book, seen, _whole(form.get("charge")))
    if charge.state not in (cl.INFERRED, cl.CONFIRMED) or charge.event_id is None:
        raise _CHANGED
    typed = str(form.get("note") or "")[:2000]
    note, problem = flags_domain.clean_note(typed)
    if problem:
        again = chargemap.Asked(**{**asked.__dict__, "charge": charge.id, "step": "dispute"})
        return _page(request, identity, again, typed={"note": typed}, problem=problem, code=422)
    result = repo.dispute_event_link(charge.id, tuple(sorted(scope.lines)), note, identity.email)
    if result.error:
        refused = result.error.startswith("That charge is not linked") or result.error == repo.READ_ONLY_MESSAGE
        raise who.Refused("That could not be sent.", f"Nothing was changed. {result.error}", status=403 if refused else 502)
    request.session.pop(chargemap.UNDO, None)
    return _answered(request, identity, form, asked, seen, charge, f"{charge.label} sent to the treasurer.",
                     "Sent to the treasurer with your reason.")


@router.post(ROUTE + "/reject")
def reject(request: Request, form: FormData = Depends(_form), identity: Identity = Depends(_gate)):
    """
    "Not this event" in one click. The pair is remembered so the rules never offer it
    again, a guessed link to that event goes, and the charge stays open for the next
    best match or another answer.
    """
    scope = chargemap.scope_of(identity)
    if not scope.can_act:
        raise _nothing_to_change(identity)
    asked, book, seen = _seen(form, identity)
    charge = _charge(book, seen, _whole(form.get("charge")))
    if charge.event_id is None or charge.state not in (cl.INFERRED, cl.SUGGESTED):
        raise _CHANGED
    if not chargemap.may_reject(scope, charge):
        # A VP's no to a link that is stored goes to the treasurer, and needs a reason.
        raise who.Refused("Say why this charge isn't for that event.",
                          'Nothing was changed. Choose "Not this event" on the charge and give the treasurer a reason.')
    title = book.event_title(charge.event_id)
    _turned_down(repo.reject_event_match(charge.id, int(charge.event_id), identity.email, scope.link_scope))
    request.session.pop(chargemap.UNDO, None)
    return _stays(request, identity, asked, charge, f"Not {title}. It won't be offered for this charge again.")


# --- "No event needed" ---------------------------------------------------------------------


@router.post(ROUTE + "/file")
def file(request: Request, form: FormData = Depends(_form), identity: Identity = Depends(_gate)):
    """
    A charge that was for no event: general spending, an impromptu social, a payback.
    Only the label and the note are stored; its committee, purpose and amount stay as they are.
    """
    scope = chargemap.scope_of(identity)
    if not scope.can_act:
        raise _nothing_to_change(identity)
    asked, book, seen = _seen(form, identity)
    charge = _charge(book, seen, _whole(form.get("charge")))
    if not chargemap.may_move(scope, charge):
        raise _CONFIRMED
    label, typed = str(form.get("label") or ""), str(form.get("note") or "")[:2000]
    reason, problem = cl.no_event_reason(label, typed)
    if not problem and len(" ".join(typed.split())) > cl.NOTE_MAX:
        problem = f"Keep the note under {cl.NOTE_MAX} characters."
    if problem:
        again = chargemap.Asked(**{**asked.__dict__, "charge": charge.id, "step": ""})
        return _page(request, identity, again, typed={"label": label, "note": typed, "form": "file"}, problem=problem, code=422)
    _turned_down(repo.reject_event_match(charge.id, events_domain.NO_EVENT, identity.email, scope.link_scope, reason))
    said = f"{charge.label} saved as {label.lower()}"
    request.session[chargemap.UNDO] = {"tid": charge.id, "event_id": None, "filed": True, "by": identity.email, "text": said[:200]}
    return _answered(request, identity, form, asked, seen, charge, said + ".")


@router.post(ROUTE + "/unfile")
def unfile(request: Request, form: FormData = Depends(_form), identity: Identity = Depends(_gate)):
    scope = chargemap.scope_of(identity)
    if not scope.can_act:
        raise _nothing_to_change(identity)
    asked, book, seen = _seen(form, identity)
    charge = _charge(book, seen, _whole(form.get("charge")))
    if charge.state != cl.FILED:
        raise _CHANGED
    _turned_down(repo.clear_event_rejection(charge.id, events_domain.NO_EVENT, identity.email, scope.link_scope))
    request.session.pop(chargemap.UNDO, None)
    return _stays(request, identity, asked, charge, f"{charge.label} is back in review.")


# --- Several charges at once ---------------------------------------------------------------


def _link_all(request: Request, identity: Identity, scope: chargemap.Scope, guessed: list[int], fresh: list[tuple[int, int]]) -> list:
    """Confirm the links already stored as guesses, and link the rest to the event each was given."""
    results = []
    if guessed:
        results.append(repo.confirm_event_links(guessed, scope.link_scope, identity.email))
    if fresh:
        results.append(repo.link_transactions_to_events(fresh, identity.email, scope.link_scope))
    if any(result.updated for result in results):
        data.forget()
    for result in results:
        if result.error:
            _settle(result)
    request.session.pop(chargemap.UNDO, None)
    return results


@router.post(ROUTE + "/table")
def table(request: Request, form: FormData = Depends(_form), _page_gate: Identity = Depends(_gate),
          identity: Identity = Depends(who.writer)):
    """
    The table's rows. One counts if it is ticked, or if its event was changed from the guess, as on
    Events > Calendar. Each must be an open charge of the month, and its event one the row offered.
    """
    scope = chargemap.scope_of(identity)
    asked, book, seen = _seen(form, identity)
    open_ids = {charge.id for charge in chargemap.to_link(seen["full"])}
    ticked = {_whole(value) for value in form.getlist("link")}
    guessed: list[int] = []
    fresh: list[tuple[int, int]] = []
    for charge_id in dict.fromkeys(_whole(value) for value in form.getlist("row")):
        charge = _charge(book, seen, charge_id)
        if charge_id not in open_ids:
            raise _CHANGED
        sent = form.get(f"event-{charge_id}")
        if not sent:
            continue                 # no event picked for a charge that had no guess
        event_id, guess = _whole(sent), charge.event_id if charge.state in (cl.INFERRED, cl.SUGGESTED) else None
        if charge_id not in ticked and event_id == guess:
            continue
        if event_id not in chargemap.table_events(book, charge):
            raise _CHANGED
        if charge.state == cl.INFERRED and event_id == guess:
            guessed.append(charge_id)
        else:
            fresh.append((charge_id, event_id))
    back = asked.closed() + "#matches"
    if not guessed and not fresh:
        render.flash(request, "warn", "Nothing was linked. Tick the charges to link, or pick an event for one.")
        return RedirectResponse(back, status_code=303)
    results = _link_all(request, identity, scope, guessed, fresh)
    updated, failed = sum(r.updated for r in results), sum(len(r.failed) for r in results)
    if failed:
        render.flash(request, "warn", f"Linked {cl.plural(updated, 'charge')}. {cl.plural(failed, 'charge')} could not be linked.")
    else:
        render.flash(request, "good", f"Linked {cl.plural(updated, 'charge')}.")
    return RedirectResponse(back, status_code=303)


# --- An event's charges --------------------------------------------------------------------


@router.post(ROUTE + "/event")
def event_charges(request: Request, form: FormData = Depends(_form), identity: Identity = Depends(_gate)):
    """
    The charges ticked on an event's panel. Each must be one the panel offers this
    person for this event, worked out again here: a guess stored for the event is
    confirmed, any other is linked to it.
    """
    scope = chargemap.scope_of(identity)
    if not scope.can_act:
        raise _nothing_to_change(identity)
    event_id = _whole(form.get("event"))
    ids = list(dict.fromkeys(_whole(value) for value in form.getlist("charge")))
    asked, book, seen = _seen(form, identity)
    if event_id not in seen["full"].events or book.event(event_id) is None:
        raise _CHANGED
    if not book.money_ok(event_id):
        raise _OTHER_EVENT
    again = asked.href(event=event_id, charge=None, step="", done=False, bulk=False)
    if not ids:
        render.flash(request, "warn", "Tick at least one charge first.")
        return RedirectResponse(again, status_code=303)
    _, offered = chargemap.event_offer(book, event_id)
    by_id = {charge.id: charge for charge in offered}
    for charge_id in ids:
        if charge_id not in by_id:
            raise _CHANGED if book.has_charge(charge_id) else _NOT_YOURS
    guessed = [i for i in ids if by_id[i].state == cl.INFERRED and by_id[i].event_id == event_id]
    fresh = [(i, event_id) for i in ids if i not in guessed]
    results = _link_all(request, identity, scope, guessed, fresh)
    if any(result.failed for result in results):
        if not any(result.updated for result in results):
            raise who.Refused("Those charges weren't yours to link, so they were left alone.", "Nothing was changed.")
        render.flash(request, "warn", "Some of those charges weren't yours to link, so they were left alone.")
    else:
        # Said once, inside the event's panel, which stays open for the next event.
        request.session[chargemap.LAST] = {"by": identity.email, "event": event_id,
                                           "text": f"{cl.plural(len(ids), 'charge')} confirmed for {book.event_title(event_id)}."[:200]}
    return RedirectResponse(again, status_code=303)


@router.post(ROUTE + "/unlink")
def unlink(request: Request, form: FormData = Depends(_form), _page_gate: Identity = Depends(_gate),
           identity: Identity = Depends(who.writer)):
    asked, book, seen = _seen(form, identity)
    charge = _charge(book, seen, _whole(form.get("charge")))
    if charge.state not in (cl.INFERRED, cl.CONFIRMED):
        raise _CHANGED
    reason = " ".join(str(form.get("reason") or "").split())
    if len(reason) > chargemap.MOST_REASON:
        again = chargemap.Asked(**{**asked.__dict__, "charge": charge.id, "step": "unlink"})
        return _page(request, identity, again, typed={"reason": reason[:2000]}, code=422,
                     problem=f"Keep the reason under {chargemap.MOST_REASON} characters (this is {len(reason)}).")
    result = (repo.unlink_transaction_from_event(charge.id, identity.email, reason=reason) if reason
              else repo.unlink_transaction_from_event(charge.id, identity.email))
    _settle(result)
    request.session.pop(chargemap.UNDO, None)
    return _back(request, asked, "good", "Unlinked.", charge.id)
