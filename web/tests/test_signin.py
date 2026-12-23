"""The sign-in gate: Google for the people on the access list, the treasury password, nothing else."""

from __future__ import annotations

import pytest

import identity as who
from routes import account


def test_nobody_gets_a_page_without_signing_in(gated):
    for route in ("/", "/transactions", "/treasury", "/committee?committee=5", "/events/plan"):
        response = gated.get(route)
        assert response.status_code == 303
        assert response.headers["location"].startswith("/login")
    assert gated.get("/transactions").headers["location"] == "/login?next=%2Ftransactions"
    assert gated.post("/events/plan/undo", data={"back": "/events/plan"}).status_code == 303


def test_a_fragment_request_is_sent_to_sign_in_as_a_whole_page(gated):
    response = gated.get("/transactions/table", headers={"HX-Request": "true"})
    assert response.status_code == 401
    assert response.headers["HX-Redirect"] == "/login"


def test_the_right_password_signs_in_as_admin(gated):
    response = gated.post("/login", data={"password": " correct horse battery staple\n"})
    assert (response.status_code, response.headers["location"]) == (303, "/")
    page = gated.get("/treasury")
    assert page.status_code == 200
    assert "Sign out" in page.text and "Reset &amp; reseed" not in page.text


def test_sign_in_returns_to_the_page_that_was_asked_for(gated):
    response = gated.post("/login", data={"password": "correct horse battery staple", "next": "/transactions?status=needs"})
    assert response.headers["location"] == "/transactions?status=needs"


@pytest.mark.parametrize("elsewhere", ["//evil.example/x", "https://evil.example", "/\\evil.example"])
def test_sign_in_never_redirects_off_the_site(gated, elsewhere):
    response = gated.post("/login", data={"password": "correct horse battery staple", "next": elsewhere})
    assert response.headers["location"] == "/"


def test_a_wrong_password_is_refused(gated):
    response = gated.post("/login", data={"password": "guess"})
    assert response.status_code == 401
    assert "Incorrect password." in response.text
    assert gated.get("/treasury").status_code == 303


def test_ten_wrong_passwords_lock_the_form(gated):
    for _ in range(who.MAX_LOGIN_ATTEMPTS):
        assert gated.post("/login", data={"password": "guess"}).status_code == 401
    locked = gated.post("/login", data={"password": "correct horse battery staple"})
    assert locked.status_code == 429
    assert "Too many attempts" in locked.text
    assert gated.get("/treasury").status_code == 303


def test_no_password_configured_means_nobody_gets_in(gated, monkeypatch):
    monkeypatch.delenv("TREASURY_PASSWORD")
    assert "No treasury password is set" in gated.get("/login").text
    for attempt in ("", "anything"):
        assert gated.post("/login", data={"password": attempt}).status_code == 503
    assert gated.get("/treasury").status_code == 303


def test_no_cookie_secret_configured_means_nobody_gets_in(gated, monkeypatch):
    monkeypatch.setenv("WEB_SESSION_SECRET", "too-short")
    assert "WEB_SESSION_SECRET" in gated.get("/login").text
    assert gated.post("/login", data={"password": "correct horse battery staple"}).status_code == 503
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "secret")
    assert gated.get("/auth/google").headers["location"] == "/login"


def test_signing_out_ends_the_session(gated):
    gated.post("/login", data={"password": "correct horse battery staple"})
    assert gated.get("/treasury").status_code == 200
    assert gated.post("/logout").headers["location"] == "/login"
    assert gated.get("/treasury").status_code == 303


def test_a_cookie_the_site_did_not_sign_is_ignored(gated):
    gated.cookies.set("fmd_session", "eyJpZGVudGl0eSI6IHsicm9sZSI6ICJBRE1JTiJ9fQ==.forged.signature")
    assert gated.get("/treasury").status_code == 303


def test_a_signed_session_with_a_made_up_role_is_ignored(gated):
    from .conftest import session_cookie

    gated.cookies.set("fmd_session", session_cookie({who.SESSION_IDENTITY: {"email": "x@example.test", "role": "OWNER"}}))
    assert gated.get("/treasury").status_code == 303


def test_the_sample_site_switcher_does_nothing_behind_the_gate(signed_in):
    browser = signed_in("member")
    assert browser.post("/profile/as", data={"person": "Treasurer"}).status_code == 403
    assert browser.post("/profile/reseed").status_code == 403
    assert browser.get("/treasury").status_code == 403


@pytest.mark.parametrize("person, landing", [("member", "/"), ("vp", "/committee"), ("president", "/"), ("treasurer", "/")])
def test_each_role_signed_in_through_the_gate(signed_in, person, landing):
    browser = signed_in(person)
    assert browser.get("/login").headers["location"] == landing
    assert browser.get("/events").status_code == 200
    assert browser.get("/treasury").status_code == (200 if person in ("president", "treasurer") else 403)


# --- Google ---------------------------------------------------------------------------------


class _Google:
    """Stands in for Authlib's client: Google answers with whatever the test says."""

    def __init__(self, claims=None, fails=False):
        self.claims, self.fails = claims, fails

    async def authorize_redirect(self, request, redirect_uri):
        from fastapi.responses import RedirectResponse

        return RedirectResponse("https://accounts.google.example/auth?redirect_uri=" + redirect_uri, status_code=302)

    async def authorize_access_token(self, request):
        if self.fails:
            raise RuntimeError("state mismatch")
        return {"userinfo": self.claims}


@pytest.fixture
def google(gated, monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "client-secret")

    def answer(claims=None, fails=False):
        monkeypatch.setattr(account, "google_client", lambda: _Google(claims, fails))
        return gated

    return answer


def test_the_google_button_shows_only_when_google_is_set_up(gated, monkeypatch):
    assert "Sign in with Google" not in gated.get("/login").text
    assert gated.get("/auth/google").headers["location"] == "/login"
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "client-secret")
    assert "Sign in with Google" in gated.get("/login").text


def test_google_is_sent_the_callback_address(google):
    browser = google()
    response = browser.get("/auth/google?next=/committee")
    assert response.status_code == 302
    assert response.headers["location"].endswith("redirect_uri=http://localhost/auth/google/callback")


def test_a_vp_on_the_roster_signs_in_scoped_to_their_committee(google):
    browser = google({"email": "Membership@ufais.org", "email_verified": True})
    response = browser.get("/auth/google/callback")
    assert (response.status_code, response.headers["location"]) == (303, "/committee")
    assert browser.get("/committee").status_code == 200
    assert browser.get("/committee", params={"committee": 7}).status_code == 403
    assert browser.get("/transactions").status_code == 403
    assert browser.get("/treasury").status_code == 403


def test_the_president_on_the_roster_signs_in_read_only(google):
    browser = google({"email": "president@ufais.org", "email_verified": True})
    assert browser.get("/auth/google/callback").headers["location"] == "/"
    page = browser.get("/transactions").text
    assert "President" in page
    assert 'name="committee-' not in page and 'id="save"' not in page


def test_an_address_not_on_the_list_is_refused_not_downgraded(google):
    browser = google({"email": "stranger@gmail.com", "email_verified": True})
    response = browser.get("/auth/google/callback")
    assert response.status_code == 403
    assert "stranger@gmail.com" in response.text and "is not set up for access" in response.text
    assert 'name="password"' in response.text  # the treasurer's way in is still there
    assert browser.get("/").status_code == 303


def test_an_unverified_google_address_is_refused(google):
    browser = google({"email": "membership@ufais.org", "email_verified": False})
    assert browser.get("/auth/google/callback").status_code == 403
    assert browser.get("/committee").status_code == 303


def test_a_failed_trip_to_google_signs_nobody_in(google):
    browser = google(fails=True)
    response = browser.get("/auth/google/callback")
    assert response.status_code == 400
    assert "did not finish" in response.text
    assert browser.get("/").status_code == 303


def test_an_access_list_that_cannot_be_read_fails_closed(google, monkeypatch):
    browser = google({"email": "membership@ufais.org", "email_verified": True})

    def broken(email):
        raise OSError("roster unreadable")

    monkeypatch.setattr(who.auth, "_roster_profile", broken)
    response = browser.get("/auth/google/callback")
    assert response.status_code == 503
    assert "could not be checked" in response.text
    assert browser.get("/").status_code == 303


def test_signing_in_with_google_replaces_whoever_was_signed_in(google):
    browser = google({"email": "membership@ufais.org", "email_verified": True})
    browser.post("/login", data={"password": "correct horse battery staple"})
    assert browser.get("/treasury").status_code == 200
    browser.post("/logout")
    browser.get("/auth/google/callback")
    assert browser.get("/treasury").status_code == 403
