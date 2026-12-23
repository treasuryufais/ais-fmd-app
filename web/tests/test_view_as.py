"""
"See the app as": a signed-in Treasurer or Admin opens the site the way a VP or the
President sees it. It only takes access away, nobody else can use it, and what is
saved there is recorded as the person who really signed in.
"""

from __future__ import annotations

import html

import pytest

import identity as who
import nav
from ais_fmd.auth import Identity, Role

from .conftest import OTHER_COMMITTEE, OWN_COMMITTEE, PEOPLE, session_cookie

VIEW = "/profile/view"
VP_VIEW, PRESIDENT_VIEW = "Membership VP", "President"
STRIP = "You're seeing the app as the <b>{}</b>. Anything you save is real and recorded as you."


def _menu(browser, path: str = "/events") -> str:
    """The profile menu as this person gets it."""
    text = html.unescape(browser.get(path).text)
    return text[text.index('<details class="profile">'):].split("</details>")[0]


def _borrow(browser, label: str):
    answer = browser.post(VIEW, data={"person": label})
    assert answer.status_code == 303, html.unescape(answer.text)[:300]
    return answer


# --- Who is offered it ---------------------------------------------------------------------


@pytest.mark.parametrize("person", ["treasurer", "admin"])
def test_the_treasurer_is_offered_the_president_and_each_vp(signed_in, person):
    menu = _menu(signed_in(person))
    assert "See the app as</span>" in menu and 'action="/profile/view"' in menu
    assert '<option value="" selected>Myself</option>' in menu
    assert f"<option >{PRESIDENT_VIEW}</option>" in menu and f"<option >{VP_VIEW}</option>" in menu
    assert "<option >Treasurer</option>" not in menu, "their own view is Myself; nothing above it is offered"


@pytest.mark.parametrize("person", ["member", "vp", "president"])
def test_nobody_else_is_offered_it_or_may_use_it(signed_in, person):
    browser = signed_in(person)
    assert "See the app as" not in _menu(browser)
    for label in (PRESIDENT_VIEW, VP_VIEW, "Treasurer"):
        answer = browser.post(VIEW, data={"person": label})
        assert answer.status_code == 403 and "That view isn't yours to open." in html.unescape(answer.text)
    assert "seeing the app as" not in browser.get("/events").text
    assert browser.get("/treasury").status_code == (200 if person == "president" else 403)


def test_a_view_named_in_someone_elses_session_means_nothing(gated, signed_in):
    """The session holds a label only; it is looked up against who really signed in, on every request."""
    signed_in("vp")
    gated.cookies.set("fmd_session", session_cookie({
        who.SESSION_IDENTITY: who.to_session(PEOPLE["vp"], "google"), who.SESSION_VIEW: PRESIDENT_VIEW}))
    assert gated.get("/treasury").status_code == 403
    assert "seeing the app as" not in gated.get("/events").text


@pytest.mark.parametrize("label", ["Treasurer", "Admin", "Nobody VP", "membership vp"])
def test_the_treasurer_can_borrow_only_a_view_on_the_list(signed_in, label):
    browser = signed_in("treasurer")
    assert browser.post(VIEW, data={"person": label}).status_code == 403
    assert "seeing the app as" not in browser.get("/events").text


# --- In a borrowed view --------------------------------------------------------------------


@pytest.mark.parametrize("person", ["treasurer", "admin"])
def test_a_vps_view_is_a_vps_access_and_says_so_on_every_page(signed_in, person):
    browser = signed_in(person)
    vp = Identity(PEOPLE[person].email, Role.OFFICER, OWN_COMMITTEE)
    assert _borrow(browser, VP_VIEW).headers["location"] == nav.landing(vp) == "/committee"
    for path in ("/committee", "/events", "/events/charges"):
        answer = browser.get(path)
        assert answer.status_code == 200 and STRIP.format(VP_VIEW) in html.unescape(answer.text)
        assert 'name="person" value="">Back to my view</button>' in answer.text
    menu = _menu(browser)
    assert f"<option selected>{VP_VIEW}</option>" in menu and '<option value="" >Myself</option>' in menu
    # Everything a VP is refused, they are refused: the treasurer's pages, another committee, a treasurer's write.
    refused = browser.get("/treasury")
    assert refused.status_code == 403 and STRIP.format(VP_VIEW) in html.unescape(refused.text), "the way back is on the refusal too"
    assert browser.get(f"/committee?committee={OTHER_COMMITTEE}").status_code == 403
    assert browser.get(f"/events/charges?committee={OTHER_COMMITTEE}").status_code == 403
    assert browser.post("/transactions/import/balance", data={"balance": "100"}).status_code == 403


def test_the_presidents_view_reads_everything_and_changes_nothing(signed_in):
    browser = signed_in("treasurer")
    assert _borrow(browser, PRESIDENT_VIEW).headers["location"] == "/"
    answer = browser.get("/treasury")
    assert answer.status_code == 200 and STRIP.format(PRESIDENT_VIEW) in html.unescape(answer.text)
    assert browser.post("/transactions/import/balance", data={"balance": "100"}).status_code == 403


def test_what_is_saved_in_a_borrowed_view_is_recorded_as_the_real_person(gated):
    treasurer = PEOPLE["treasurer"]
    assert who.view_person(treasurer, VP_VIEW) == Identity(treasurer.email, Role.OFFICER, OWN_COMMITTEE)
    assert who.view_person(treasurer, PRESIDENT_VIEW).email == treasurer.email
    assert who.view_person(PEOPLE["vp"], PRESIDENT_VIEW) is None and who.view_person(None, PRESIDENT_VIEW) is None
    assert {role for _label, role, _committee in who.view_people(treasurer)} == {Role.PRESIDENT, Role.OFFICER}


# --- Back, and out -------------------------------------------------------------------------


@pytest.mark.parametrize("word", ["", "Myself"])
def test_back_to_my_view(signed_in, word):
    browser = signed_in("treasurer")
    _borrow(browser, VP_VIEW)
    assert browser.get("/treasury").status_code == 403
    answer = browser.post(VIEW, data={"person": word})
    assert answer.status_code == 303 and answer.headers["location"] == "/"
    answer = browser.get("/treasury")
    assert answer.status_code == 200 and "seeing the app as" not in answer.text


def test_one_view_can_be_swapped_for_another_without_going_back(signed_in):
    browser = signed_in("treasurer")
    _borrow(browser, VP_VIEW)
    assert _borrow(browser, PRESIDENT_VIEW).headers["location"] == "/"
    assert STRIP.format(PRESIDENT_VIEW) in html.unescape(browser.get("/events").text)


def test_a_treasurer_who_stops_being_one_loses_the_view_at_once(signed_in, monkeypatch):
    browser = signed_in("treasurer")
    _borrow(browser, PRESIDENT_VIEW)
    assert browser.get("/treasury").status_code == 200
    # The access list now says they are a VP. The President's view is no longer theirs to borrow.
    email = PEOPLE["treasurer"].email
    monkeypatch.setattr(who, "_listed", lambda asked: {"role": "officer", "committee_id": OWN_COMMITTEE} if asked == email else None)
    who.forget_access()
    answer = browser.get("/treasury")
    assert answer.status_code == 403 and "seeing the app as" not in answer.text
    assert browser.post(VIEW, data={"person": PRESIDENT_VIEW}).status_code == 403


def test_signing_in_again_starts_in_ones_own_view(signed_in):
    browser = signed_in("admin")
    _borrow(browser, VP_VIEW)
    browser.post("/logout")
    browser.post("/login", data={"password": "correct horse battery staple"})
    answer = browser.get("/treasury")
    assert answer.status_code == 200 and "seeing the app as" not in answer.text


# --- The open sample site has its own switcher ---------------------------------------------


def test_the_open_sample_site_does_not_offer_it(visit):
    browser = visit("treasurer")
    menu = _menu(browser)
    assert "See the app as" not in menu and "Signed in as</span>" in menu
    assert browser.post(VIEW, data={"person": PRESIDENT_VIEW}).status_code == 403
    assert browser.get("/treasury").status_code == 200
