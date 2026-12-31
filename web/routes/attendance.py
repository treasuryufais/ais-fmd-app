"""
Events > Attendance: who came, typed or counted on a phone (attendance.py).

  GET  /events/attendance        ?semester= &committee=<id>
  POST /events/attendance/save   one number or several: `came-<event>` is what was typed, `was-<event>` what the page showed

  Treasurer, Admin   any event
  VP                 their own committee's; another committee's is refused here, whatever the page showed
  President, Member  nothing (a Member has no tab)

Each number is checked against the events this person's own page lists, read again from the stored rows, so a request
can only name an event that has been held and is theirs. If someone else saved a different number while the page was
open, nothing of that event is saved over until the person has seen it.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from starlette.datastructures import FormData
from starlette.exceptions import HTTPException as FormRefused

import attendance
import data
import identity as who
import render
from ais_fmd.auth import Identity
from ais_fmd.data import repositories as repo

router = APIRouter()
ROUTE = attendance.ROUTE
_gate = who.tab("events", ROUTE)

MOST_FIELDS = 1000

_BAD_FORM = who.Refused("That is not a form from this page.", "Nothing was changed.", status=400)
_OTHER_EVENT = who.Refused("That is another committee's event.", "Nothing was changed. A VP adds attendance for their own committee's events.")
_CHANGED = who.Refused(
    "That event is not on this list.",
    "Nothing was changed. It may not have started yet, or it was moved or taken off. Open the page again and try once more.", status=409)


def _whole(value: object) -> int | None:
    text = str(value or "").strip()
    return int(text) if text.isascii() and text.isdigit() and len(text) <= 9 else None


def _asked(params, identity: Identity) -> attendance.Asked:
    committee = _whole(params.get("committee"))
    if committee is not None:
        who.lines_for(identity, committee)      # a VP naming another committee is refused
    return attendance.Asked(semester=str(params.get("semester") or "")[:40], committee=committee)


def _page(request: Request, identity: Identity, asked: attendance.Asked, *, typed: dict[str, str] | None = None,
          problems: dict[str, str] | None = None, code: int = 200):
    data.backend()
    if identity.committee_scoped and identity.committee_id is None:
        return render.page(request, "attendance.html", {"state": "unassigned"})
    attendance.reread()
    sheet = attendance.open_sheet(identity, asked)
    return render.page(request, "attendance.html", {
        "state": "sheet", "s": sheet, "most": attendance.MOST, "typed": typed or {}, "problems": problems or {},
        "elsewhere_href": sheet.asked.href(semester=sheet.elsewhere[0]) if sheet.elsewhere else "",
    }, status=code)


@router.get(ROUTE)
def page(request: Request, identity: Identity = Depends(_gate)):
    return _page(request, identity, _asked(request.query_params, identity))


async def _form(request: Request) -> FormData:
    try:
        return await request.form(max_files=0, max_fields=MOST_FIELDS)
    except FormRefused:
        raise _BAD_FORM from None


def _read(raw: object) -> tuple[int | None, str]:
    """What was typed, as a number (None: left empty), or why it can't be one."""
    text = str(raw or "").strip().replace(",", "")
    if not text:
        return None, ""
    number = _whole(text)
    if number is None:
        return None, "Type a whole number."
    if number > attendance.MOST:
        return None, f"{number:,} is more than {attendance.MOST:,}. Check the number."
    return number, ""


def _said(count: int | None) -> str:
    return "nothing" if count is None else f"{count:,}"


@router.post(ROUTE + "/save")
def save(request: Request, form: FormData = Depends(_form), identity: Identity = Depends(_gate)):
    if not attendance.may_record(identity):
        if identity.read_only:
            raise who.Refused("Read-only access.", f"You are signed in as {identity.role.label}, who can see everything and change nothing.")
        raise who.Refused("Attendance is for the treasurer and the VPs.", "Nothing was changed.")
    data.backend()
    asked = _asked(form, identity)
    attendance.reread()
    sheet = attendance.open_sheet(identity, asked)

    refs = [name.removeprefix("came-") for name in form if name.startswith("came-")]
    if not refs:
        raise _BAD_FORM
    changes: list[tuple[attendance.Held, int | None]] = []
    typed: dict[str, str] = {}
    problems: dict[str, str] = {}
    for ref in refs:
        held = sheet.find(ref)
        if held is None:
            number = _whole(ref.removeprefix("e-"))
            events = repo.load_events()
            hit = events[events["event_id"] == number] if number is not None and not events.empty else events.iloc[0:0]
            theirs = not hit.empty and identity.committee_scoped and not attendance.is_mine(identity, hit.iloc[0]["committee_id"])
            raise _OTHER_EVENT if theirs else _CHANGED
        raw = str(form.get(f"came-{ref}") or "")[:20]
        was, number = _whole(form.get(f"was-{ref}")), None
        number, problem = _read(raw)
        if not problem and number == was:
            continue                     # left as it was
        if not problem and held.came not in (was, number):
            problem = f"Someone else saved {_said(held.came)} while this was open. Save again to use yours."
        if problem:
            typed[ref], problems[ref] = raw, problem
        elif number != held.came:
            changes.append((held, number))
    if problems:
        # Nothing is saved until every number can be: what was typed stays in its box.
        typed |= {held.ref: "" if number is None else str(number) for held, number in changes}
        return _page(request, identity, asked, typed=typed, problems=problems, code=409)
    here = sheet.asked.href()
    if not changes:
        render.flash(request, "info", "No numbers were changed.")
        return RedirectResponse(here, status_code=303)

    done = 0
    for held, number in changes:
        if held.planned_only:
            row = attendance.as_event(held, repo.load_bundle().terms, sheet.semester)
            result = repo.sync_events([row | {"attendance": number, "attendance_source": attendance.source_of(identity)}], identity.email)
        else:
            result = repo.set_event_attendance(held.number, number, attendance.source_of(identity), identity.email)
        if result.error or not (result.updated or result.unchanged):
            data.forget()
            if result.error == repo.READ_ONLY_MESSAGE:
                raise who.Refused("Read-only access.", result.error)
            already = f"{done} saved before it stopped. " if done else ""
            raise who.Refused(f"{held.title} could not be saved.", already + (result.error or "It is no longer on the calendar."), status=502)
        done += 1
    data.forget()
    attendance.reread()
    held, number = changes[0]
    message = (f"{done} events saved." if done > 1 else f"{held.title}: number taken off." if number is None
               else f"{held.title}: {number:,} came." + (" It's on the club calendar now." if held.planned_only else ""))
    render.flash(request, "good", message)
    return RedirectResponse(here, status_code=303)
