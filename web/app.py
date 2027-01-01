"""
The new site: FastAPI + Jinja templates + HTMX (see docs/web-rewrite.md).

Run from the repository root:
  .venv/bin/uvicorn app:app --app-dir web --port 8000 --reload --reload-dir web

Where things are:
  boot.py        import path, web/.env, the Streamlit stand-in (imported first)
  identity.py    who is asking: the session, the two ways to sign in, the gates
  nav.py         every page, its address, and who may open it
  render.py      templates and what each one is handed
  data.py        reads through ais_fmd, with the guard against the live database
  routes/        one module per page; pending.py holds the pages not moved yet
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))

import boot  # noqa: E402, F401  (must come before anything that imports ais_fmd)

from fastapi import Depends, FastAPI, Request  # noqa: E402
from fastapi.responses import RedirectResponse, Response  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from starlette.middleware.sessions import SessionMiddleware  # noqa: E402

import identity as who  # noqa: E402
import render  # noqa: E402
from routes import access, account, alerts, assistant, attendance, audit, committee, dues, event_calendar, event_charges, event_pair, event_plan, help, home, importer, my_plan, my_transactions, pending, planner, quality, reconciliation, review, roster, transactions, treasury  # noqa: E402

app = FastAPI(
    title="UF AIS Financial Management",
    # No public API description: every route is a page for a signed-in person.
    docs_url=None, redoc_url=None, openapi_url=None,
    dependencies=[Depends(who.same_origin)],
)

# The cookie that holds who is signed in. It is signed, not encrypted: it carries
# an email, a role and a committee, never a secret. Without WEB_SESSION_SECRET the
# key is random per process, which is fine for the open sample site and useless
# anywhere else, so sign-in is refused there until one is set (routes/account.py).
app.add_middleware(
    SessionMiddleware,
    secret_key=who.signing_key(),
    session_cookie="fmd_session",
    max_age=who.SESSION_HOURS * 3600,
    same_site="lax",
    https_only=bool(os.environ.get("VERCEL")),
)

class _Stamped(StaticFiles):
    """
    Static files. One asked for by its stamped address (`?v=<fingerprint>`, render._static)
    never changes at that address, so the browser is told to keep it: without this
    every page asks again for the stylesheet and each script. `private` because the
    session middleware re-sends a signed-in person's cookie on every answer, this one
    included, and no shared cache should hold that.
    """

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304) and b"v=" in scope.get("query_string", b""):
            response.headers["Cache-Control"] = "private, max-age=31536000, immutable"
        return response


app.mount("/static", _Stamped(directory=Path(__file__).parent / "static"), name="static")

app.include_router(account.router)
app.include_router(home.router)
app.include_router(roster.router)
app.include_router(dues.router)
app.include_router(committee.router)
app.include_router(alerts.router)
app.include_router(access.router)
app.include_router(audit.router)
app.include_router(help.router)
app.include_router(quality.router)
app.include_router(reconciliation.router)
app.include_router(review.router)
app.include_router(importer.router)
app.include_router(transactions.router)
app.include_router(treasury.router)
app.include_router(my_transactions.router)
app.include_router(my_plan.router)
app.include_router(planner.router)
app.include_router(event_calendar.router)
app.include_router(event_charges.router)
app.include_router(event_pair.router)
app.include_router(attendance.router)
app.include_router(event_plan.router)
app.include_router(assistant.router)
app.include_router(pending.router)


def _htmx(request: Request) -> bool:
    return request.headers.get("hx-request") == "true"


@app.exception_handler(who.SignInNeeded)
async def _sign_in(request: Request, _: who.SignInNeeded):
    if _htmx(request):
        # A fragment request from a page whose session ran out: send the whole
        # page to sign-in rather than swapping the form into a table.
        return Response(status_code=401, headers={"HX-Redirect": "/login"})
    wanted = request.url.path + ("?" + request.url.query if request.url.query else "")
    target = "/login" if wanted == "/" else "/login?next=" + quote(wanted, safe="")
    return RedirectResponse(target, status_code=303)


@app.exception_handler(who.NotServed)
async def _not_served(request: Request, _: who.NotServed):
    return render.page(request, "not_served.html", status=403)


@app.exception_handler(who.Refused)
async def _refused(request: Request, refusal: who.Refused):
    return render.page(
        request, "refused.html",
        {"headline": refusal.headline, "detail": refusal.detail}, refusal.status,
    )


@app.exception_handler(404)
async def _not_found(request: Request, _):
    # No route ran, so nothing has said who is asking. Find out: someone signed in keeps
    # their navigation and a way back; anyone else is shown only the way to sign in.
    try:
        await who.current(request)
    except (who.SignInNeeded, who.NotServed):
        pass
    return render.page(
        request, "refused.html",
        {"headline": "There is no page at this address.", "detail": "", "missing": True}, 404,
    )
