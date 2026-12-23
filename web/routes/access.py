"""
Settings > Officer Access (`ais_fmd/views/OfficerAccess.py`): who can sign in with Google, and as what.

  GET  /settings           the form and the two lists
  POST /settings           add someone, or change what they have
  POST /settings/remove    take someone off the list

The Treasurer's page (and the Admin's). It only changes things, so the read-only
President has nothing to open here and is refused, as in Streamlit; so is everyone
below Treasurer, and a VP by the page's gate. Both writes go through the shared
repository, which refuses the President again on its own.

This page decides who gets in, so:
- only the three roles the form offers can be given. "admin" and "member" are
  refused even though the table can store them;
- a VP must have a committee, and a committee must be one that has a budget;
- an email never goes in an address: both forms post it;
- someone already signed in feels a change within a minute (`who.listed_now`),
  and on this server at once.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from starlette.exceptions import HTTPException as FormRefused

import access
import data
import identity as who
import render
from ais_fmd.auth import Identity
from ais_fmd.data import repositories as repo
from ais_fmd.data.backend import normalize_email

router = APIRouter()
ROUTE = "/settings"
_gate = who.tab("settings", ROUTE)


def _page(request: Request, identity: Identity, *, form: dict | None = None, problems: dict | None = None,
          failure: tuple[str, str] | None = None, code: int = 200):
    data.backend()
    context = {
        "roles": access.ROLES, "role_help": access.ROLE_HELP, "committees": access.committees(),
        "form": form or {"email": "", "name": "", "role": "officer", "committee": None},
        "problems": problems or {}, "failure": failure,
        # Not "people": every page already has one (the sample site's person switcher), and it would win.
        "listed": access.listed(repo.load_profiles()), "built_in": access.built_in(),
        "google": who.google_configured(), "sample": who.open_mode(), "you": normalize_email(identity.email),
    }
    return render.page(request, "access.html", context, status=code)


@router.get(ROUTE)
def officer_access(request: Request, identity: Identity = Depends(_gate)):
    return _page(request, identity)


async def _fields(request: Request) -> dict[str, str]:
    try:
        form = await request.form(max_fields=8)
    except FormRefused:
        raise who.Refused("That is not a form from this page.", "Nothing was saved.", status=400) from None
    return {name: value.strip() for name, value in form.multi_items() if isinstance(value, str)}


@router.post(ROUTE)
def save(request: Request, fields: dict = Depends(_fields), _page_gate: Identity = Depends(_gate),
         identity: Identity = Depends(who.writer)):
    asked, problems = access.read(fields)
    typed = asked | {"email": fields.get("email", "")[:access.MOST_EMAIL], "name": fields.get("name", "")[:access.MOST_NAME]}
    if problems:
        return _page(request, identity, form=typed, problems=problems, code=422,
                     failure=("Not saved", " ".join(problems.values())))
    data.backend()
    result = repo.upsert_profile(asked["email"], asked["role"], asked["committee"], asked["name"], identity.email)
    if not result.ok:
        return _page(request, identity, form=typed, code=502,
                     failure=("Could not save", f"Nothing was changed. {result.error or ''}".strip()))
    data.forget()
    who.forget_access()
    render.flash(request, "good", f"Saved access for {asked['email']}.")
    return RedirectResponse(ROUTE, status_code=303)


@router.post(ROUTE + "/remove")
def remove(request: Request, fields: dict = Depends(_fields), _page_gate: Identity = Depends(_gate),
           identity: Identity = Depends(who.writer)):
    data.backend()
    email = normalize_email(fields.get("email", ""))
    on_list = {normalize_email(row["email"]) for row in access.listed(repo.load_profiles())}
    if not email or email not in on_list:
        return _page(request, identity, code=409, failure=(
            "Nobody was removed", "That address is not on the list below. It may have been removed already.",
        ))
    result = repo.remove_profile(email)
    if not result.ok:
        return _page(request, identity, code=502,
                     failure=("Could not remove", f"Nothing was changed. {result.error or ''}".strip()))
    data.forget()
    who.forget_access()
    render.flash(request, "good", f"Removed {email}.")
    return RedirectResponse(ROUTE, status_code=303)
