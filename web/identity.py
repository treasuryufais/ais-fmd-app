"""
Who is asking, checked on every request.

The Streamlit app answers this once per browser session in `auth.login_gate`. Here
each request is separate, so the identity lives in a signed session cookie and is
rebuilt, and checked against the page being asked for, every time.

The shape is the shared one (`ais_fmd.auth.Identity`, `Role`), and so are the two
ways in:

  1. Google sign-in. The verified email is looked up with the shared
     `auth._identity_for_google_user`: `officer_roster.json` first, then the
     `profiles` table. No row means refused, never a silent downgrade.
  2. The shared treasury password, which signs in as ADMIN.

With sample data and no login switch, the site is open and the person is chosen
from the profile menu, but only when the browser is on the machine running it.

Routes use three dependencies:

  Depends(current)         any signed-in person
  Depends(page("dues"))    a page in that person's navigation (nav.py)
  Depends(tab("dues", "/dues/roster"))   one view inside a hub page

and `lines_for(identity, committee)` wherever a committee is named in a request.
"""

from __future__ import annotations

import hmac
import os
import secrets
import time
from collections import defaultdict, deque
from urllib.parse import urlsplit

from fastapi import Depends, Request

import boot  # noqa: F401
import nav
import streamlit_standin
from ais_fmd import auth, settings
from ais_fmd.auth import Identity, Role
from ais_fmd.config import vp_committees

SESSION_IDENTITY = "identity"   # who signed in (gate mode)
SESSION_SAMPLE = "as"           # who the open sample site is being viewed as
SESSION_VIEW = "view"           # the view a signed-in treasurer has borrowed: its label, never an identity
SESSION_HOURS = 12


# --- Refusals ------------------------------------------------------------------------


class SignInNeeded(Exception):
    """No identity in the session. The handler in app.py sends the browser to /login."""


class NotServed(Exception):
    """Sample mode reached from another machine. Refused outright, as Streamlit does."""


class Refused(Exception):
    """Signed in, but not allowed. Rendered as a 403 page with the reason."""

    def __init__(self, headline: str, detail: str = "", status: int = 403):
        super().__init__(headline)
        self.headline = headline
        self.detail = detail
        self.status = status


# --- Which mode ----------------------------------------------------------------------


def open_mode() -> bool:
    """Sample data without the login gate: the person is picked from the profile menu."""
    return auth._sandbox_open()  # noqa: SLF001 - the shared definition of "open sandbox"


_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def served_locally(request: Request) -> bool:
    """
    True when the browser reached this server through a loopback address.

    Sample mode is what a deployment with missing settings resolves to, and it
    fabricates a Treasurer. So it is only ever served to the machine it runs on;
    a host is never local, whatever its Host header says.
    """
    if os.environ.get("VERCEL"):
        return False
    host = (request.url.hostname or "").lower()
    return host in _LOCAL_HOSTS or host.endswith(".localhost")


# --- The session cookie --------------------------------------------------------------


def session_secret() -> str | None:
    value = os.environ.get("WEB_SESSION_SECRET", "").strip()
    return value if len(value) >= 32 else None


_PROCESS_KEY = secrets.token_urlsafe(48)


def signing_key() -> str:
    """
    What signs the session cookie, and anything else the site hands a browser to
    bring back (a statement between upload and save). Without WEB_SESSION_SECRET
    it is random per process: fine for the open sample site, useless anywhere a
    second process answers the next request.
    """
    return session_secret() or _PROCESS_KEY


def to_session(identity: Identity, via: str) -> dict:
    return {
        "email": identity.email,
        "role": identity.role.name,
        "committee_id": identity.committee_id,
        "via": via,
    }


def from_session(raw: object) -> Identity | None:
    """The identity a session holds, or None if it is missing or not one we wrote."""
    if not isinstance(raw, dict):
        return None
    try:
        committee = raw.get("committee_id")
        return Identity(
            email=str(raw["email"]),
            role=Role[str(raw["role"])],
            committee_id=None if committee is None else int(committee),
        )
    except (KeyError, TypeError, ValueError):
        return None


# --- The request's identity ----------------------------------------------------------


async def current(request: Request) -> Identity:
    """
    The person making this request, or an exception that ends it.

    `async` on purpose: it also hands the identity to shared code through the
    Streamlit stand-in's session_state, which is a context variable, and one set
    from a threadpool dependency would not reach the route.
    """
    if open_mode():
        if not served_locally(request):
            raise NotServed
        identity = from_session(request.session.get(SESSION_SAMPLE)) or auth._default_identity()  # noqa: SLF001
    else:
        held = request.session.get(SESSION_IDENTITY)
        identity = from_session(held)
        if identity is not None and held.get("via") == "google":
            # The cookie says who they were when they signed in. The access list says who they are now.
            identity = listed_now(identity)
            if identity is None:
                request.session.pop(SESSION_IDENTITY, None)
        if identity is None:
            raise SignInNeeded
    request.state.real = identity
    identity = _borrowed(request, identity)
    streamlit_standin.start_request()[auth.SESSION_KEY] = identity
    request.state.identity = identity
    # Signed in: fetch the tables most pages read at once, before the page asks for them one by one (data.read_ahead).
    import data

    if data.SOURCE != "sample":
        from starlette.concurrency import run_in_threadpool

        await run_in_threadpool(data.read_ahead)
    return identity


async def real(request: Request) -> Identity:
    """Who actually signed in, whoever's view they are looking at."""
    await current(request)
    return request.state.real


# --- See the app as someone else -----------------------------------------------------
#
# The treasurer can open the site the way a VP or the President sees it, without a
# second account (the Streamlit app's `auth.view_as_people`). It only ever takes
# access away. The session holds the label of the view and nothing else; on every
# request the label is looked up again against who is really signed in, so it means
# nothing in the session of someone who is not a Treasurer or Admin right now.

MY_OWN_VIEW = auth.MY_OWN_VIEW


def view_people(real: Identity | None) -> list[tuple[str, Role, int | None]]:
    """The views this person may borrow: none unless they run treasury. The open sample site has its own switcher."""
    if real is None or not real.can_write or open_mode():
        return []
    return [person for person in auth.sandbox_people() if person[1] in (Role.PRESIDENT, Role.OFFICER)]


def view_person(real: Identity | None, label: object) -> Identity | None:
    """That view as an identity. Their own email stays, so anything saved is recorded as done by them."""
    for name, role, committee_id in view_people(real):
        if name == label:
            return Identity(email=real.email, role=role, committee_id=committee_id)
    return None


def _borrowed(request: Request, real: Identity) -> Identity:
    label = request.session.get(SESSION_VIEW)
    if label is None:
        return real
    chosen = view_person(real, label)
    if chosen is None:
        request.session.pop(SESSION_VIEW, None)      # not theirs to borrow, or no longer
        return real
    request.state.viewing = str(label)
    return chosen


def _role_refusal(identity: Identity, required: Role) -> Refused:
    return Refused(
        f"{required.label} access required.",
        f"You are signed in as {identity.role.label}. {auth.ROLE_DESCRIPTIONS[required]}",
    )


def page(key: str):
    """Gate a route to the people whose navigation holds this page."""
    entry = nav.BY_KEY[key]

    async def gate(request: Request, identity: Identity = Depends(current)) -> Identity:
        request.state.page = entry
        if key in nav.keys_for(identity):
            return identity
        if not identity.can(entry.role):
            raise _role_refusal(identity, entry.role)
        # Everything left is a VP asking for a page that shows every committee,
        # or anyone else asking for a VP's own page.
        if identity.committee_scoped:
            raise Refused(
                f"{entry.title} shows every committee.",
                "A VP sees their own committee's pages: My Committee, My Transactions, "
                "My Plan, Events and the Assistant.",
            )
        raise Refused(
            f"{entry.title} is a VP's page.",
            "It shows one VP's own committee. My Committee and Transactions hold the same "
            "figures for everyone else.",
        )

    return gate


def tab(key: str, route: str):
    """Gate one view inside a hub page: the page's gate, then the view's own role."""
    entry = nav.BY_KEY[key]
    view = next(t for t in entry.tabs if t.route == route)
    page_gate = page(key)

    async def gate(request: Request, identity: Identity = Depends(page_gate)) -> Identity:
        request.state.tab = view
        if view not in nav.tabs_for(identity, entry):
            if not identity.can(view.role):
                raise _role_refusal(identity, view.role)
            if view.writers_only and identity.read_only:
                raise Refused(
                    "Read-only access.",
                    f"You are signed in as {identity.role.label}. {view.label} only changes settings, so there is nothing here to view.",
                )
            raise Refused(f"{view.label} is not part of a VP's pages.")
        return identity

    return gate


def planner(route: str):
    """The event planner's gate: it is a view of My Plan for a VP, and of Events for everyone else."""
    gates = {key: (page(key), tab(key, route)) for key in ("my-plan", "events")}

    async def gate(request: Request, identity: Identity = Depends(current)) -> Identity:
        may_open, may_view = gates["my-plan" if identity.committee_scoped else "events"]
        return await may_view(request, await may_open(request, identity))

    return gate


async def writer(identity: Identity = Depends(current)) -> Identity:
    """For routes that change data: the Treasurer or Admin, never the read-only President."""
    if identity.can_write:
        return identity
    if identity.read_only:
        raise Refused("Read-only access.", f"You are signed in as {identity.role.label}, who can see everything and change nothing.")
    raise _role_refusal(identity, Role.TREASURER)


# --- Committee scope -----------------------------------------------------------------


def lines_for(identity: Identity, requested: int | None = None) -> tuple[int, ...]:
    """
    The budget lines this request may read.

    A VP gets the lines their own committee owns, and a request that names any
    other line is refused here, on the server, whatever the page showed them.
    Everyone above a VP may name any committee; with none named they get the one
    on their profile (the President's own line), which may be nothing.
    """
    own = vp_committees.budget_ids_for(identity.committee_id)
    if identity.committee_scoped:
        if requested is not None and int(requested) not in own:
            raise Refused(
                "That is another committee's page.",
                f"You are signed in as the {vp_committees.title_for(identity.committee_id)} VP "
                "and can open your own committee only."
                if identity.committee_id is not None
                else "Your profile has no committee on it yet. Ask the treasurer to set one under Officer Access.",
            )
        return own
    if requested is not None:
        return vp_committees.budget_ids_for(int(requested))
    return own


# --- Requests that change something must come from this site ---------------------------


async def same_origin(request: Request) -> None:
    """
    Refuse a form post made by another website with this person's cookie.

    The session cookie is SameSite=Lax, which already keeps it off cross-site
    posts; this is the second lock. Browsers say where a request came from in
    Sec-Fetch-Site and Origin, and a page cannot forge either.
    """
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    site = request.headers.get("sec-fetch-site")
    origin = request.headers.get("origin")
    foreign_site = site is not None and site not in ("same-origin", "none")
    foreign_origin = origin is not None and urlsplit(origin).netloc != request.headers.get("host")
    if foreign_site or foreign_origin:
        raise Refused("That request came from another site.", "Open the page here and try again.")


# --- Signing in ----------------------------------------------------------------------

MAX_LOGIN_ATTEMPTS = auth.MAX_LOGIN_ATTEMPTS
_ATTEMPT_WINDOW_SECONDS = 15 * 60
_failures: dict[str, deque[float]] = defaultdict(deque)


def configured_password() -> str | None:
    value = os.environ.get("TREASURY_PASSWORD", "").strip()
    return value or None


def operator_email() -> str:
    return os.environ.get("TREASURY_OPERATOR_EMAIL", "").strip() or "treasurer"


def _client(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    return forwarded or (request.client.host if request.client else "unknown")


def too_many_attempts(request: Request) -> bool:
    """
    Ten wrong passwords from one address locks that address out for 15 minutes.

    Kept in memory, so it is per server instance: a brake on guessing, not a
    guarantee. The password itself has to be long enough to make guessing futile.
    """
    recent = _failures[_client(request)]
    cutoff = time.time() - _ATTEMPT_WINDOW_SECONDS
    while recent and recent[0] < cutoff:
        recent.popleft()
    return len(recent) >= MAX_LOGIN_ATTEMPTS


def check_password(request: Request, supplied: str) -> Identity | None:
    """The ADMIN identity for the right password, else None and one more strike."""
    expected = configured_password()
    # Constant-time, and trimmed like the stored value: a pasted password often
    # carries a trailing space or newline.
    if expected is not None and hmac.compare_digest(supplied.strip().encode(), expected.encode()):
        _failures.pop(_client(request), None)
        return Identity(email=operator_email(), role=Role.ADMIN)
    _failures[_client(request)].append(time.time())
    return None


def google_configured() -> bool:
    return bool(os.environ.get("GOOGLE_CLIENT_ID", "").strip()) and bool(os.environ.get("GOOGLE_CLIENT_SECRET", "").strip())


def _listed(email: str) -> dict | None:
    """officer_roster.json first, then anyone added under Officer Access. Raises if the list cannot be read."""
    listed = auth._roster_profile(email)  # noqa: SLF001
    if listed is not None:
        return listed
    import data

    return data.backend().fetch_profile(email)


def profile_lookup(email: str) -> dict | None:
    """Who signs in as what: the same two lists, read at sign-in."""
    listed = auth._roster_profile(email)  # noqa: SLF001  (an unreadable roster file is an error, not "not listed")
    if listed is not None:
        return listed
    import data

    try:
        return data.backend().fetch_profile(email)
    except Exception:  # noqa: BLE001 - no `profiles` table yet means "not listed", not a crash
        return None


# A Google sign-in is kept in a cookie for SESSION_HOURS. Without this, someone removed
# under Officer Access would stay in, with the role they had, until that cookie ran out.
RECHECK_SECONDS = 60
_checked: dict[str, tuple[float, Identity | None]] = {}


def forget_access() -> None:
    """Officer Access calls this after a change, so the change is felt on the next page."""
    _checked.clear()


def listed_now(identity: Identity) -> Identity | None:
    """
    A Google-signed-in person as the access list has them now: the same, a different
    role or committee, or None once they are off the list.

    Looked up at most once a minute per person and per server process. If the list
    cannot be read, the cookie's identity stands for this request and nothing is
    remembered: with the database away there is nothing to read or change either.
    """
    key = identity.email.strip().lower()
    seen = _checked.get(key)
    now = time.monotonic()
    if seen is not None and now - seen[0] < RECHECK_SECONDS:
        return seen[1]
    try:
        profile = _listed(identity.email)
    except Exception:  # noqa: BLE001
        return identity
    fresh = auth._identity_for_google_user({"email": identity.email}, fetch_profile=lambda _email: profile)  # noqa: SLF001
    _checked[key] = (now, fresh)
    return fresh


def identity_for_google(claims: dict) -> Identity | None:
    """A signed-in Google account, resolved by the shared rule, or None on a miss."""
    return auth._identity_for_google_user(claims, fetch_profile=profile_lookup)  # noqa: SLF001


# --- The open sample site's people ---------------------------------------------------


def sample_people() -> list[str]:
    return [label for label, _role, _committee in auth.sandbox_people()]


def sample_person(label: str) -> Identity | None:
    for name, role, committee_id in auth.sandbox_people():
        if name == label:
            return Identity(email=auth._default_identity().email, role=role, committee_id=committee_id)  # noqa: SLF001
    return None


def person_label(identity: Identity) -> str | None:
    return auth.person_label(identity)


def environment() -> str:
    return settings.environment_label()
