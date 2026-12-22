"""
Settings > Officer Access: who may open it, what can be granted, what is refused,
and that a change reaches someone who is already signed in.
"""

from __future__ import annotations

import html
import re

import pytest

import access
import data
import identity as who
from ais_fmd.data import repositories as repo
from ais_fmd.data.backend import UpdateResult
from .conftest import PEOPLE, session_cookie
from routes import access as page

PAGE = "/settings"
TREASURER = "treasurer@example.test"
GOOD = {"email": "new.vp@example.test", "name": "Sam Example", "role": "officer", "committee": "9"}


@pytest.fixture(autouse=True)
def _sample_data():
    data.backend()
    data.forget()


def _clear() -> None:
    """Reseeding leaves the access list alone, so it is emptied by hand."""
    for email in list(data.backend().fetch_profiles()["email"]) if not data.backend().fetch_profiles().empty else []:
        data.backend().remove_profile(email)
    data.forget()


@pytest.fixture
def fresh_list():
    _clear()
    yield
    _clear()


@pytest.fixture
def never_written(monkeypatch):
    calls: list[tuple] = []

    def upsert(email, role, committee_id, display_name, actor):
        calls.append(("save", email, role, committee_id, display_name, actor))
        return UpdateResult(updated=1)

    def remove(email):
        calls.append(("remove", email))
        return UpdateResult(updated=1)

    monkeypatch.setattr(repo, "upsert_profile", upsert)
    monkeypatch.setattr(repo, "remove_profile", remove)
    return calls


def _text(body: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", body)))


def _emails(body: str) -> list[str]:
    table = body.split('<table class="people">')[1].split("</table>")[0] if '<table class="people">' in body else ""
    return [html.unescape(e).strip() for e in re.findall(r'<th scope="row">([^<\s]+)', table)]


# --- Who gets it -------------------------------------------------------------------------


@pytest.mark.parametrize("person", ["member", "vp", "president"])
def test_everyone_but_the_treasurer_and_admin_is_refused_everything(visit, never_written, person):
    browser = visit(person)
    assert browser.get(PAGE).status_code == 403
    assert browser.post(PAGE, data=GOOD).status_code == 403
    assert browser.post(PAGE + "/remove", data={"email": "membership@ufais.org"}).status_code == 403
    assert never_written == []


def test_the_president_is_told_why(visit):
    answer = visit("president").get(PAGE)
    assert "Read-only access." in answer.text and "Officer Access only changes settings, so there is nothing here to view." in _text(answer.text)
    assert "new.vp@example.test" not in answer.text and "ufais.org" not in answer.text, "the list is not shown either"
    audit = visit("president").get("/settings/audit")
    assert audit.status_code == 200 and 'href="/settings"' not in audit.text, "and it is not among the President's views"


def test_with_both_gates_taken_away_the_data_layer_still_refuses_the_president(visit, fresh_list):
    import app as site

    site.app.dependency_overrides[who.writer] = who.current
    site.app.dependency_overrides[page._gate] = who.current
    try:
        browser = visit("president")
        saved = browser.post(PAGE, data=GOOD)
        assert saved.status_code == 502 and "Could not save" in saved.text and "read-only" in saved.text
    finally:
        site.app.dependency_overrides.clear()
    assert data.backend().fetch_profiles().empty


@pytest.mark.parametrize("person", ["treasurer", "admin"])
def test_the_treasurer_and_the_admin_get_the_page(visit, person):
    body = visit(person).get(PAGE)
    assert body.status_code == 200 and "Add or update someone" in body.text and 'action="/settings"' in body.text
    assert 'href="/settings"' in visit(person).get("/transactions").text, "Settings opens here for them"


def test_a_post_from_another_site_is_refused(visit, never_written):
    browser = visit("treasurer")
    for headers in ({"Origin": "https://elsewhere.example"}, {"Sec-Fetch-Site": "cross-site"}):
        assert browser.post(PAGE, data=GOOD, headers=headers).status_code == 403
        assert browser.post(PAGE + "/remove", data={"email": "a@example.test"}, headers=headers).status_code == 403
    assert never_written == []


# --- What the page shows -----------------------------------------------------------------


def test_an_empty_list_says_who_still_gets_in(visit, fresh_list):
    body = _text(visit("treasurer").get(PAGE).text)
    assert "Nobody has been given individual access yet" in body
    assert "Only the officer mailboxes below and the shared treasury password get in." in body


def test_the_officer_mailboxes_written_into_the_app_are_shown_and_cannot_be_removed(visit):
    body = visit("treasurer").get(PAGE).text
    text = _text(body)
    assert "Officer mailboxes" in text and "They cannot be changed or removed here" in text
    for row in access.built_in():
        assert row["email"] in body
    assert {row["email"]: row["role"] for row in access.built_in()}["treasury@ufais.org"] == "Admin"
    assert "membership@ufais.org" not in _emails(body), "not in the list that has Remove buttons"


def test_the_form_offers_three_roles_and_the_budgeted_committees(visit):
    body = visit("treasurer").get(PAGE).text
    roles = re.findall(r'<option value="(\w+)"[^>]*>', body.split('name="role"')[1].split("</select>")[0])
    assert roles == ["officer", "treasurer", "president"]
    offered = re.findall(r'<option value="(\d+)"', body.split('name="committee"')[1].split("</select>")[0])
    assert [int(c) for c in offered] == [cid for cid, _label in access.committees()] and "8" not in offered


def test_the_note_about_google_follows_the_deployment(gated, monkeypatch):
    gated.cookies.set("fmd_session", session_cookie({who.SESSION_IDENTITY: who.to_session(PEOPLE["admin"], "password")}))
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    assert "Google sign-in isn't configured on this deployment yet" in html.unescape(gated.get(PAGE).text)
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "x")
    body = html.unescape(gated.get(PAGE).text)
    assert "Google sign-in isn't configured" not in body and "open sample site" not in body


# --- Saving ------------------------------------------------------------------------------


def test_saving_records_what_was_asked_under_the_writers_name(visit, never_written):
    browser = visit("treasurer")
    answer = browser.post(PAGE, data={"email": "  New.VP@Example.TEST ", "name": "  Sam   Example ", "role": "officer", "committee": "9"})
    assert answer.status_code == 303 and answer.headers["location"] == PAGE
    assert never_written == [("save", "new.vp@example.test", "officer", 9, "Sam Example", TREASURER)]
    assert "Saved access for new.vp@example.test." in browser.get(PAGE).text
    assert "Saved access" not in browser.get(PAGE).text, "said once"


@pytest.mark.parametrize("fields, kept", [
    ({"role": "treasurer", "committee": ""}, ("treasurer", None)),
    ({"role": "president", "committee": "4"}, ("president", 4)),
    ({"role": "treasurer", "committee": "2"}, ("treasurer", 2)),
])
def test_a_treasurer_or_president_may_have_a_committee_or_none(visit, never_written, fields, kept):
    assert visit("treasurer").post(PAGE, data=GOOD | fields).status_code == 303
    assert (never_written[0][2], never_written[0][3]) == kept


@pytest.mark.parametrize("change, said", [
    ({"email": ""}, "Enter a valid email address."),
    ({"email": "no-at-sign"}, "Enter a valid email address."),
    ({"email": "two@@example.test"}, "Enter a valid email address."),
    ({"email": "spa ce@example.test"}, "Enter a valid email address."),
    ({"email": "a@nodot"}, "Enter a valid email address."),
    ({"email": "a@example.test, b@example.test"}, "Enter a valid email address."),
    ({"email": "<b>@example.test"}, "Enter a valid email address."),
    ({"email": "a" * 250 + "@example.test"}, "Enter a valid email address."),
    ({"role": "admin"}, "Choose VP, Treasurer or President."),
    ({"role": "member"}, "Choose VP, Treasurer or President."),
    ({"role": "ADMIN"}, "Choose VP, Treasurer or President."),
    ({"role": ""}, "Choose VP, Treasurer or President."),
    ({"committee": ""}, "A VP needs a committee. Pick one."),
    ({"committee": "8"}, "That is not one of the committees."),
    ({"committee": "999"}, "That is not one of the committees."),
    ({"committee": "9 or 1=1"}, "That is not one of the committees."),
    ({"committee": "-5"}, "That is not one of the committees."),
    ({"name": "n" * 121}, "Keep the name under 120 characters."),
])
def test_anything_the_form_does_not_offer_saves_nothing(visit, never_written, change, said):
    answer = visit("treasurer").post(PAGE, data=GOOD | change)
    assert answer.status_code == 422 and "Not saved" in answer.text and said in _text(answer.text)
    assert never_written == []


def test_what_was_typed_comes_back_with_the_problem(visit, never_written):
    body = visit("treasurer").post(PAGE, data=GOOD | {"committee": "", "name": 'Sam "Q" <i>'}).text
    assert 'value="new.vp@example.test"' in body and 'value="Sam &#34;Q&#34; &lt;i&gt;"' in body
    assert '<option value="officer" selected>' in body and 'aria-invalid="true"' in body and "<i>" not in body.split("<main")[1].split("<script")[0].replace("<i style", "")


def test_a_save_that_fails_says_so(visit, monkeypatch):
    monkeypatch.setattr(repo, "upsert_profile", lambda *a: UpdateResult(error="database is locked"))
    answer = visit("treasurer").post(PAGE, data=GOOD)
    assert answer.status_code == 502 and "Could not save" in answer.text and "Nothing was changed. database is locked" in answer.text
    assert 'value="new.vp@example.test"' in answer.text


def test_too_many_fields_is_refused(visit, never_written):
    answer = visit("treasurer").post(PAGE, data=GOOD | {f"extra{i}": "x" for i in range(12)})
    assert answer.status_code == 400 and never_written == []


def test_a_real_save_lists_the_person_and_a_second_changes_them(visit, fresh_list):
    browser = visit("treasurer")
    assert browser.post(PAGE, data=GOOD | {"name": "<b>Sam</b>"}).status_code == 303
    body = browser.get(PAGE).text
    assert _emails(body) == ["new.vp@example.test"] and "&lt;b&gt;Sam&lt;/b&gt;" in body and "<b>Sam</b>" not in body
    assert "9 - Marketing" in body and "1 person." in _text(body)
    stored = data.backend().fetch_profile("NEW.VP@example.test")
    assert (stored["role"], stored["committee_id"], stored["created_by"]) == ("officer", 9, TREASURER)

    assert browser.post(PAGE, data=GOOD | {"email": "New.VP@example.test", "role": "president", "committee": "", "name": ""}).status_code == 303
    again = browser.get(PAGE).text
    assert _emails(again) == ["new.vp@example.test"], "changed, not added twice"
    stored = data.backend().fetch_profile("new.vp@example.test")
    assert (stored["role"], stored["committee_id"], stored["display_name"]) == ("president", None, None)


def test_an_address_that_is_also_an_officer_mailbox_says_which_one_counts(visit, fresh_list):
    browser = visit("treasurer")
    assert browser.post(PAGE, data=GOOD | {"email": "membership@ufais.org", "role": "treasurer", "committee": ""}).status_code == 303
    assert "Also one of the officer mailboxes below, which is what counts." in browser.get(PAGE).text
    assert who.profile_lookup("membership@ufais.org")["role"] == "vp", "the mailbox's own entry still decides"


def test_no_email_is_put_in_an_address(visit, fresh_list):
    browser = visit("treasurer")
    browser.post(PAGE, data=GOOD)
    body = browser.get(PAGE).text
    for address in re.findall(r'(?:href|action|hx-get|hx-post)="([^"]+)"', body):
        assert "example.test" not in address and "new.vp" not in address and "ufais.org" not in address, address


# --- Removing ----------------------------------------------------------------------------


def test_removing_takes_someone_off_the_list(visit, fresh_list):
    browser = visit("treasurer")
    browser.post(PAGE, data=GOOD)
    browser.post(PAGE, data=GOOD | {"email": "other@example.test"})
    answer = browser.post(PAGE + "/remove", data={"email": " NEW.VP@example.test "})
    assert answer.status_code == 303 and answer.headers["location"] == PAGE
    body = browser.get(PAGE).text
    assert "Removed new.vp@example.test." in body and _emails(body) == ["other@example.test"]
    assert data.backend().fetch_profile("new.vp@example.test") is None


@pytest.mark.parametrize("email", ["", "nobody@example.test", "membership@ufais.org", "%", "_ther@example.test"])
def test_only_someone_on_the_list_can_be_removed(visit, fresh_list, email):
    browser = visit("treasurer")
    browser.post(PAGE, data=GOOD | {"email": "other@example.test"})
    answer = browser.post(PAGE + "/remove", data={"email": email})
    assert answer.status_code == 409 and "Nobody was removed" in answer.text
    assert _emails(browser.get(PAGE).text) == ["other@example.test"]


def test_a_removal_that_fails_says_so(visit, fresh_list, monkeypatch):
    browser = visit("treasurer")
    browser.post(PAGE, data=GOOD)
    monkeypatch.setattr(repo, "remove_profile", lambda email: UpdateResult(error="database is locked"))
    answer = browser.post(PAGE + "/remove", data={"email": GOOD["email"]})
    assert answer.status_code == 502 and "Could not remove" in answer.text and _emails(answer.text) == [GOOD["email"]]


# --- A change reaches someone already signed in ------------------------------------------


def _google_session(browser, email: str, role: str = "OFFICER", committee: int | None = 9):
    browser.cookies.set("fmd_session", session_cookie({who.SESSION_IDENTITY: {"email": email, "role": role, "committee_id": committee, "via": "google"}}))
    return browser


def test_someone_removed_is_signed_out_on_their_next_page(gated, fresh_list):
    import app as site
    from fastapi.testclient import TestClient

    gated.cookies.set("fmd_session", session_cookie({who.SESSION_IDENTITY: who.to_session(PEOPLE["admin"], "password")}))
    assert gated.post(PAGE, data=GOOD).status_code == 303
    with TestClient(site.app, base_url="http://localhost", follow_redirects=False) as theirs:
        _google_session(theirs, GOOD["email"])
        assert theirs.get("/committee").status_code == 200
        assert gated.post(PAGE + "/remove", data={"email": GOOD["email"]}).status_code == 303
        turned_away = theirs.get("/committee")
        assert (turned_away.status_code, turned_away.headers["location"]) == (303, "/login?next=%2Fcommittee")
        assert theirs.post("/events/plan/undo", data={"back": "/events/plan"}).status_code == 303


def test_a_changed_role_is_the_role_they_have_from_then_on(gated, fresh_list):
    import app as site
    from fastapi.testclient import TestClient

    gated.cookies.set("fmd_session", session_cookie({who.SESSION_IDENTITY: who.to_session(PEOPLE["admin"], "password")}))
    assert gated.post(PAGE, data=GOOD | {"role": "treasurer", "committee": ""}).status_code == 303
    with TestClient(site.app, base_url="http://localhost", follow_redirects=False) as theirs:
        _google_session(theirs, GOOD["email"], role="TREASURER", committee=None)
        assert theirs.get("/treasury").status_code == 200
        # Made a VP of Marketing: the cookie still says Treasurer, the list says otherwise.
        assert gated.post(PAGE, data=GOOD).status_code == 303
        assert theirs.get("/treasury").status_code == 403 and theirs.get(PAGE).status_code == 403
        assert theirs.get("/committee").status_code == 200
        assert theirs.get("/committee?committee=7").status_code == 403, "and only their own committee"


def test_a_cookie_cannot_claim_more_than_the_list_gives(gated, fresh_list):
    data.backend().upsert_profile(GOOD["email"], "officer", 9, "", "test")
    _google_session(gated, GOOD["email"], role="ADMIN", committee=None)
    assert gated.get("/treasury").status_code == 403 and gated.get("/committee").status_code == 200


def test_the_list_is_asked_at_most_once_a_minute_for_each_person(gated, monkeypatch):
    asked: list[str] = []

    def listed(email):
        asked.append(email)
        return {"role": "officer", "committee_id": 5}

    monkeypatch.setattr(who, "_listed", listed)
    _google_session(gated, "someone@example.test", committee=5)
    for _ in range(3):
        assert gated.get("/committee").status_code == 200
    assert asked == ["someone@example.test"]
    who.forget_access()
    gated.get("/committee")
    assert len(asked) == 2

    clock = [who.time.monotonic() + who.RECHECK_SECONDS + 1]
    monkeypatch.setattr(who.time, "monotonic", lambda: clock[0])
    gated.get("/committee")
    assert len(asked) == 3, "and again once the minute is up"


def test_a_list_that_cannot_be_read_keeps_the_session_and_remembers_nothing(gated, monkeypatch):
    calls = []

    def broken(email):
        calls.append(email)
        raise OSError("database away")

    monkeypatch.setattr(who, "_listed", broken)
    _google_session(gated, "someone@example.test", committee=5)
    assert gated.get("/committee").status_code == 200 and gated.get("/committee").status_code == 200
    assert len(calls) == 2 and who._checked == {}


def test_the_password_session_is_not_checked_against_the_list(gated, monkeypatch):
    monkeypatch.setattr(who, "_listed", lambda email: (_ for _ in ()).throw(AssertionError("not asked")))
    gated.cookies.set("fmd_session", session_cookie({who.SESSION_IDENTITY: who.to_session(PEOPLE["admin"], "password")}))
    assert gated.get("/treasury").status_code == 200


def test_the_open_sample_site_is_not_checked_against_the_list(visit, monkeypatch):
    monkeypatch.setattr(who, "_listed", lambda email: (_ for _ in ()).throw(AssertionError("not asked")))
    assert visit("vp").get("/committee").status_code == 200
