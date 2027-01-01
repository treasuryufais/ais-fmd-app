"""
Tests for the new site. They run on sample data in a throwaway SQLite file and
never read web/.env, so a filled-in staging key cannot reach them.

Run from the repository root:  python -m pytest web/tests
"""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1]
SESSION_SECRET = "test-only-session-secret-0123456789abcdef"

# Before anything imports the app: boot.py reads these once.
os.environ["AIS_FMD_WEB_ENV_FILE"] = ""
os.environ["AIS_FMD_ENV"] = "sandbox"
os.environ["AIS_FMD_SANDBOX_DB"] = str(Path(tempfile.mkdtemp(prefix="fmd-web-tests-")) / "test.db")
os.environ["WEB_SESSION_SECRET"] = SESSION_SECRET
for _name in ("VERCEL", "AIS_FMD_SANDBOX_LOGIN", "TREASURY_PASSWORD", "TREASURY_OPERATOR_EMAIL",
              "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "SUPABASE_URL", "SUPABASE_SERVICE_KEY"):
    os.environ.pop(_name, None)
sys.path.insert(0, str(WEB))

from fastapi.testclient import TestClient  # noqa: E402

import app as site  # noqa: E402
import gators  # noqa: E402
import identity as who  # noqa: E402
import memo  # noqa: E402
from ais_fmd.auth import Identity, Role  # noqa: E402

# The four roles the pages are written for, plus the Admin the password signs in as.
# The VP is Membership's (budget line 5); 7 is Consulting, somebody else's.
PEOPLE = {
    "member": Identity("member@example.test", Role.MEMBER),
    "vp": Identity("membership@example.test", Role.OFFICER, 5),
    "president": Identity("president@example.test", Role.PRESIDENT, 4),
    "treasurer": Identity("treasurer@example.test", Role.TREASURER),
    "admin": Identity("treasurer", Role.ADMIN),
}
OWN_COMMITTEE, OTHER_COMMITTEE = 5, 7


def uploaded(monkeypatch, *when: str) -> None:
    """The statement uploads on record, as the database stamps them (UTC). None: nothing uploaded yet."""
    import pandas as pd
    import statements
    monkeypatch.setattr(statements.repo, "load_uploaded_files", lambda: pd.DataFrame({"uploaded_at": list(when)}))


def session_cookie(contents: dict) -> str:
    """A session cookie signed the way the site signs its own (Starlette's format)."""
    import itsdangerous

    payload = base64.b64encode(json.dumps(contents).encode())
    return itsdangerous.TimestampSigner(SESSION_SECRET).sign(payload).decode()


# Tests swap a page's parts out between two visits without touching the data, so nothing a page worked
# out is kept from one visit to the next. The tests of the keeping itself turn it back on (test_pages.py).
memo.KEEP_SECONDS = 0

# The sample site reads a saved copy of the Gators calendar when somebody has put one there. Tests bring their own.
gators.SAVED = Path(tempfile.gettempdir()) / "no-saved-gators-calendar.ics"


@pytest.fixture(autouse=True)
def _clean_slate():
    who._failures.clear()
    who.forget_access()
    memo.forget()
    yield
    who._failures.clear()
    who.forget_access()


@pytest.fixture
def client():
    """A browser on the machine running the site, with nobody chosen yet."""
    with TestClient(site.app, base_url="http://localhost", follow_redirects=False) as browser:
        yield browser


@pytest.fixture
def visit(client):
    """`visit("vp")` returns a browser viewing the open sample site as that person."""

    def as_person(name: str) -> TestClient:
        client.cookies.set("fmd_session", session_cookie({who.SESSION_SAMPLE: who.to_session(PEOPLE[name], "sample")}))
        return client

    return as_person


@pytest.fixture
def gated(monkeypatch, client):
    """The real sign-in gate, on sample data, with a treasury password set."""
    monkeypatch.setenv("AIS_FMD_SANDBOX_LOGIN", "1")
    monkeypatch.setenv("TREASURY_PASSWORD", "correct horse battery staple")
    return client


ROLE_WORDS = {Role.MEMBER: "member", Role.OFFICER: "officer", Role.PRESIDENT: "president", Role.TREASURER: "treasurer"}


@pytest.fixture
def signed_in(gated, monkeypatch):
    """
    `signed_in("vp")` returns a browser signed in through the gate as that person.

    A Google sign-in is checked against the access list on every request, so the
    four people are on it here, as they would have to be to have signed in.
    """
    listed = {
        person.email: {"role": ROLE_WORDS[person.role], "committee_id": person.committee_id}
        for name, person in PEOPLE.items() if name != "admin"
    }
    monkeypatch.setattr(who, "_listed", lambda email: listed.get(email.strip().lower()))

    def as_person(name: str) -> TestClient:
        # The Admin is whoever typed the treasury password; everyone else came through Google.
        via = "password" if name == "admin" else "google"
        gated.cookies.set("fmd_session", session_cookie({who.SESSION_IDENTITY: who.to_session(PEOPLE[name], via)}))
        return gated

    return as_person


@pytest.fixture
def in_december(monkeypatch) -> date:
    """Hold My Plan and Events > Plan on a day Fall 2026 still has: what they offer and count goes by today's date."""
    import eventplan
    from routes import my_plan

    day, real = date(2026, 12, 10), eventplan.open_book

    class Held(date):
        @classmethod
        def today(cls) -> date:
            return day

    monkeypatch.setattr(my_plan, "date", Held)
    monkeypatch.setattr(eventplan, "open_book",
                        lambda identity, asked, session=None, today=None: real(identity, asked, session, today or day))
    return day
