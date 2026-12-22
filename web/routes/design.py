"""
Phase 7: the design directions, for Mason to choose between (`web/looks.py`).

  GET  /design           the directions side by side: what each one is, and links
                         that open Home, Transactions and Events > Plan in it
  POST /design/look      look=<a direction, or nothing for today's look> &to=<a page here>
                         remembers the choice in this browser and goes to that page.
                         &clear=yes|no: on a device that asks for less transparency Glass is
                         solid; "yes" shows it as glass in this browser anyway, "no" goes back

Anyone signed in may look: a direction is a stylesheet for their own browser and
nothing else. It reads no data and changes none; the choice is a cookie, like
Appearance. No page links here, so nobody meets it by accident.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

import identity as who
import looks
import nav
import render
from ais_fmd.auth import Identity

router = APIRouter()

# The three pages a direction is shown on. A VP has neither Home nor the Transactions list, so
# theirs are the pages that stand in for them; each person gets the first of each group they may open.
PLACES = (
    (("Home", "home", "/"), ("My Committee", "committee", None)),
    (("Transactions", "transactions", "/transactions"), ("My Transactions", "my-transactions", None)),
    (("Events > Plan", "events", "/events/plan"),),
)


def places_for(identity: Identity) -> list[tuple[str, str]]:
    found = []
    for group in PLACES:
        for label, key, route in group:
            way = nav.way_to(identity, key, route)
            if way and (route is None or way == route):
                found.append((label, way))
                break
    return found


def _local(value: str) -> str:
    """A path on this site, or the directions page. Never somewhere else on the internet."""
    ok = value.startswith("/") and not value.startswith("//") and "\\" not in value
    return value if ok else "/design"


@router.get("/design")
def directions(request: Request, identity: Identity = Depends(who.current)):
    # Only pages this person may open: a Member has no Events > Plan.
    return render.page(request, "design.html", {"directions": list(looks.LOOKS.values()), "places": places_for(identity)})


@router.post("/design/look")
def choose(look: str = Form(""), to: str = Form("/design"), clear: str = Form(""), _: Identity = Depends(who.current)):
    response = RedirectResponse(_local(to), status_code=303)
    if look in looks.LOOKS:
        response.set_cookie(looks.COOKIE, look, max_age=30 * 24 * 3600, samesite="lax")
    else:
        response.delete_cookie(looks.COOKIE)
    if clear == "yes":
        response.set_cookie(looks.CLEAR_COOKIE, "clear", max_age=30 * 24 * 3600, samesite="lax")
    elif clear == "no":
        response.delete_cookie(looks.CLEAR_COOKIE)
    return response
