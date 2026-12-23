"""
Signing in and out, and the profile menu's controls.

  GET  /login                  the two ways in (Google, the treasury password)
  POST /login                  the treasury password
  GET  /auth/google            off to Google
  GET  /auth/google/callback   back from Google
  POST /logout
  POST /profile/appearance     system, light or dark
  POST /profile/transparency   follow the device's setting, or show the glass anyway
  POST /profile/as             the open sample site only: view it as someone else
  POST /profile/view           a signed-in treasurer: see the site as a VP or the President, and back
  POST /profile/reseed         the open sample site only: regenerate the sample data
"""

from __future__ import annotations

import os

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

import identity as who
import nav
import render
from ais_fmd.auth import Identity

router = APIRouter()

GOOGLE_METADATA = "https://accounts.google.com/.well-known/openid-configuration"


def _safe_next(value: str | None) -> str | None:
    """A path on this site, or nothing. Never somewhere else on the internet."""
    if value and value.startswith("/") and not value.startswith("//") and "\\" not in value:
        return value
    return None


def _after_sign_in(identity: Identity, wanted: str | None) -> RedirectResponse:
    return RedirectResponse(_safe_next(wanted) or nav.landing(identity), status_code=303)


def _login_page(request: Request, *, status: int = 200, **flags):
    context = {
        "google": who.google_configured(),
        "password_set": who.configured_password() is not None,
        "session_set": who.session_secret() is not None,
        "locked": who.too_many_attempts(request),
        "next": _safe_next(request.query_params.get("next")) or "",
    }
    context.update(flags)
    return render.page(request, "login.html", context, status)


@router.get("/login")
def login(request: Request):
    if who.open_mode():
        return RedirectResponse("/", status_code=303)
    signed_in = who.from_session(request.session.get(who.SESSION_IDENTITY))
    if signed_in is not None:
        return _after_sign_in(signed_in, request.query_params.get("next"))
    return _login_page(request)


@router.post("/login")
def login_with_password(request: Request, password: str = Form(""), next: str = Form("")):
    if who.open_mode():
        return RedirectResponse("/", status_code=303)
    # Fail closed: with no password or no cookie secret configured, nobody gets in.
    if who.configured_password() is None or who.session_secret() is None:
        return _login_page(request, status=503)
    if who.too_many_attempts(request):
        return _login_page(request, status=429)
    identity = who.check_password(request, password)
    if identity is None:
        return _login_page(request, status=401, wrong_password=True, next=_safe_next(next) or "")
    request.session.clear()
    request.session[who.SESSION_IDENTITY] = who.to_session(identity, "password")
    return _after_sign_in(identity, next)


# --- Google --------------------------------------------------------------------------


def google_client():
    """Authlib's client for Google, built when first needed so tests can replace it."""
    from authlib.integrations.starlette_client import OAuth

    oauth = OAuth()
    oauth.register(
        "google",
        client_id=os.environ["GOOGLE_CLIENT_ID"].strip(),
        client_secret=os.environ["GOOGLE_CLIENT_SECRET"].strip(),
        server_metadata_url=GOOGLE_METADATA,
        client_kwargs={"scope": "openid email"},
    )
    return oauth.google


def _callback_url(request: Request) -> str:
    url = str(request.url_for("google_callback"))
    # Behind the host's proxy the app sees http; Google must be sent back over https.
    if not who.served_locally(request) and url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    return url


@router.get("/auth/google")
async def google_start(request: Request):
    if who.open_mode() or not who.google_configured() or who.session_secret() is None:
        return RedirectResponse("/login", status_code=303)
    request.session["next"] = _safe_next(request.query_params.get("next")) or ""
    return await google_client().authorize_redirect(request, _callback_url(request))


@router.get("/auth/google/callback", name="google_callback")
async def google_callback(request: Request):
    if who.open_mode() or not who.google_configured() or who.session_secret() is None:
        return RedirectResponse("/login", status_code=303)
    wanted = request.session.pop("next", "")
    try:
        token = await google_client().authorize_access_token(request)
        claims = dict(token.get("userinfo") or {})
    except Exception:  # noqa: BLE001 - cancelled at Google, a stale tab, a clock skew: all "try again"
        return _login_page(request, status=400, google_failed=True)
    try:
        identity = who.identity_for_google(claims)
    except Exception:  # noqa: BLE001 - fail closed, and say what actually happened
        return _login_page(request, status=503, lookup_failed=True)
    if identity is None:
        # Signed in to Google, but not on the access list: refused, not downgraded.
        # The password form stays, so a treasurer whose own address is mistyped
        # in `profiles` still has a way in.
        return _login_page(request, status=403, denied_email=str(claims.get("email") or "unknown address"))
    request.session.clear()
    request.session[who.SESSION_IDENTITY] = who.to_session(identity, "google")
    return _after_sign_in(identity, wanted)


@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# --- The profile menu ----------------------------------------------------------------


def _back(request: Request, fallback: str = "/") -> str:
    """The page the form was on, if it was one of ours."""
    referer = request.headers.get("referer", "")
    host = request.headers.get("host", "")
    marker = f"://{host}/"
    if host and marker in referer:
        return _safe_next("/" + referer.split(marker, 1)[1]) or fallback
    return fallback


@router.post("/profile/appearance")
def set_appearance(request: Request, appearance: str = Form("system")):
    response = RedirectResponse(_back(request), status_code=303)
    if appearance in render.APPEARANCES:
        response.set_cookie(render.APPEARANCE_COOKIE, appearance, max_age=365 * 24 * 3600, samesite="lax")
    return response


@router.post("/profile/transparency")
def set_transparency(request: Request, glass: str = Form("device")):
    """
    The panes are glass, and solid where the device asks for less transparency (an
    accessibility setting). Someone on such a device may ask to see the glass
    anyway; that is theirs to choose, for this browser only.
    """
    response = RedirectResponse(_back(request), status_code=303)
    if glass == "clear":
        response.set_cookie(render.GLASS_COOKIE, "clear", max_age=365 * 24 * 3600, samesite="lax")
    elif glass == "device":
        response.delete_cookie(render.GLASS_COOKIE)
    return response


@router.post("/profile/as")
def view_as(request: Request, person: str = Form(""), email: str = Form(""), _: Identity = Depends(who.current)):
    """
    The open sample site's role switcher. `current` has already refused anyone not
    on this machine; outside the open sample site the identity never comes from
    the browser, so this does nothing there.
    """
    if not who.open_mode():
        raise who.Refused("Only the sample site can switch people.", "Here, who you are comes from signing in.")
    chosen = who.sample_person(person) if person else None
    if chosen is None and email:
        # A fake profile from the sample access list, through the same lookup
        # Google sign-in uses, so the page is exactly what that person would see.
        chosen = who.identity_for_google({"email": email, "email_verified": True})
    if chosen is None:
        return RedirectResponse(_back(request), status_code=303)
    request.session[who.SESSION_SAMPLE] = who.to_session(chosen, "sample")
    # Their landing page, not the page the last person was on: they may not have it.
    return RedirectResponse(nav.landing(chosen), status_code=303)


@router.post("/profile/view")
def see_as(request: Request, person: str = Form(""), me: Identity = Depends(who.real)):
    """
    A signed-in Treasurer or Admin opens the site the way a VP or the President
    sees it, or goes back to their own view. `me` is who really signed in, whatever
    view they are in. The choice is one of the labels offered to them, checked here
    and again on every request; it is kept in the signed session, never the address.
    """
    if who.open_mode():
        raise who.Refused("The sample site has its own switcher.", 'Use "Signed in as" in the profile menu.')
    if person in ("", who.MY_OWN_VIEW):
        request.session.pop(who.SESSION_VIEW, None)
        return RedirectResponse(nav.landing(me), status_code=303)
    chosen = who.view_person(me, person)
    if chosen is None:
        raise who.Refused("That view isn't yours to open.",
                          "Only the treasurer can see the app as someone else. Nothing was changed.")
    request.session[who.SESSION_VIEW] = person
    # Their landing page, not the page the treasurer was on: that view may not have it.
    return RedirectResponse(nav.landing(chosen), status_code=303)


@router.post("/profile/reseed")
def reseed(request: Request, _: Identity = Depends(who.current)):
    if not who.open_mode():
        raise who.Refused("Only the sample data can be reset.")
    import data

    data.reseed()
    return RedirectResponse(_back(request), status_code=303)
