"""
Events > Charges (`ais_fmd/views/EventCharges.py`): a month of charges drawn beside
the events they paid for.

  GET  /events/charges            ?month=2026-10 &committee=<id> &show=review|confirmed|all
                                  &charge=<id> [&step=dispute|unlink] [&to=<event>]   that charge's panel, open
                                  &bulk=1                                              the bulk confirm, asking
  POST /events/charges/confirm    confirm one guessed link, a week's strong matches, or the bulk set
  POST /events/charges/link       link a charge to an event, or move it (the panel, or a drag on the map)
  POST /events/charges/dispute    a VP's "Not this event": the link goes, the charge goes to the treasurer
  POST /events/charges/unlink     the treasurer takes a charge off its event
  POST /events/charges/undo       take back the last link or move

Officers and up open the page (a Member does not, as on Streamlit). Who may change what:

  Treasurer, Admin   everything but "Not this event", which is a VP's way of asking them
  VP                 their own committee's charges: confirm a guess, say "Not this event",
                     link one nobody has confirmed to their own committee's event
  President          nothing ("View only")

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
from ais_fmd.domain import flags as flags_domain

router = APIRouter()
ROUTE = chargemap.ROUTE
_gate = who.tab("events", ROUTE)

MOST_FIELDS = 800       # a bulk confirm names every charge it was shown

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
    panel = chargemap.panel(book, seen, asked) if asked.charge is not None else None
    return render.page(request, "charges.html", {
        "state": "map", "scope": scope, "v": seen, "asked": asked, "panel": panel, "typed": typed or {}, "problem": problem,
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
        message = "Confirmed." if count is None else f"Confirmed. {book.event_title(first.event_id)} now has {cl.plural(count, 'confirmed cost')}."
        return _back(request, asked, "good", message, first.id)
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
    return _back(request, asked, "good", f"Linked {charge.label} to {book.event_name(event_id)}.", charge.id)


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
    if slot.get("event_id") is None:
        result = repo.unlink_transaction_from_event(int(slot["tid"]), identity.email)
    else:
        result = repo.link_transactions_to_events([(int(slot["tid"]), int(slot["event_id"]))], identity.email, scope.link_scope)
    if result.error or result.failed:
        raise who.Refused("That couldn't be undone.", result.error or "Nothing was changed.",
                          status=403 if result.failed or result.error == repo.READ_ONLY_MESSAGE else 502)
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
    return _back(request, asked, "good", "Sent to the treasurer with your reason.", charge.id)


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
