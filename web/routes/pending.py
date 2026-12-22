"""
Every page and hub view that has not been moved yet.

Each gets its real address and its real gate now, so the navigation is complete,
the role tests cover the whole site from the start, and a link written today keeps
working when the page lands. The page itself says it is still in the Streamlit app.

A route moves out of here by being marked `built=True` in nav.py and defined in its
own module; this module skips anything already built.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse

import identity as who
import nav
import render
from ais_fmd.auth import Identity
from ais_fmd.config import vp_committees

router = APIRouter()


# The pages that show one committee, where naming one in the address means something.
_COMMITTEE_PAGES = {"committee", "my-transactions", "my-plan"}


def _add(page: nav.Page, tab: nav.Tab) -> None:
    gate = who.tab(page.key, tab.route)

    # `committee` is read on every pending page so the scope rule is live before
    # the pages are: a VP naming another committee is refused here already.
    async def pending(request: Request, committee: int | None = Query(None), identity: Identity = Depends(gate)):
        lines = who.lines_for(identity, committee)
        return render.page(request, "pending.html", {
            "pending": tab,
            "committee_title": vp_committees.title_for(lines[0]) if lines and page.key in _COMMITTEE_PAGES else "",
        })

    router.add_api_route(tab.route, pending, methods=["GET"], name=f"pending:{tab.route}")


for _page in nav.PAGES + nav.VP_ONLY:
    for _tab in _page.tabs:
        if not _tab.built and _tab.route != "/":
            _add(_page, _tab)


@router.get("/")
async def home(request: Request, identity: Identity = Depends(who.current)):
    """
    Home, or for someone whose navigation has no Home (a VP), their first page:
    the same place the Streamlit app lands them after signing in.
    """
    if "home" not in nav.keys_for(identity):
        return RedirectResponse(nav.landing(identity), status_code=303)
    request.state.page = nav.BY_KEY["home"]
    return render.page(request, "pending.html", {"pending": nav.BY_KEY["home"].tabs[0], "committee_title": ""})
