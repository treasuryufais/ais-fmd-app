"""
Who can open what. The expectations are written out by hand, not read from nav.py,
so a mistake in the navigation table shows up here as a failure.
"""

from __future__ import annotations

import pytest

from .conftest import OTHER_COMMITTEE, OWN_COMMITTEE

OPEN = ["/", "/dues", "/transactions", "/transactions/table", "/events", "/assistant", "/assistant/help", "/alerts", "/reconciliation"]
OFFICER_UP = ["/committee", "/events/plan", "/events/charges"]
TREASURER_UP = [
    "/dues/roster", "/transactions/import", "/transactions/review", "/planner", "/treasury",
    "/alerts/data-quality", "/settings", "/settings/audit",
]
VP_OWN = ["/committee/transactions", "/committee/plan"]
EVERY_ROUTE = OPEN + OFFICER_UP + TREASURER_UP + VP_OWN

ALLOWED = {
    "member": set(OPEN),
    # A VP: their own three pages (the planner is half of My Plan), the club calendar, and the Assistant without Help.
    "vp": {"/committee", *VP_OWN, "/events", "/events/plan", "/assistant"},
    # Officer Access only changes things, so the read-only President has nothing to open there.
    "president": set(OPEN + OFFICER_UP + TREASURER_UP) - {"/settings"},
    "treasurer": set(OPEN + OFFICER_UP + TREASURER_UP),
    "admin": set(OPEN + OFFICER_UP + TREASURER_UP),
}


@pytest.mark.parametrize("person", sorted(ALLOWED))
@pytest.mark.parametrize("route", EVERY_ROUTE)
def test_each_role_reaches_exactly_its_pages(visit, person, route):
    response = visit(person).get(route)
    if person == "vp" and route == "/":
        # No Home for a VP: they land on My Committee, as in the Streamlit app.
        assert (response.status_code, response.headers["location"]) == (303, "/committee")
    elif route in ALLOWED[person]:
        assert response.status_code == 200, f"{person} should open {route}"
    else:
        assert response.status_code == 403, f"{person} should be refused {route}"


@pytest.mark.parametrize("route", ["/committee", "/committee/transactions", "/committee/plan"])
def test_a_vp_asking_for_another_committee_is_refused(visit, route):
    browser = visit("vp")
    assert browser.get(route, params={"committee": OWN_COMMITTEE}).status_code == 200
    refused = browser.get(route, params={"committee": OTHER_COMMITTEE})
    assert refused.status_code == 403
    assert "another committee" in refused.text


def test_the_president_and_treasurer_may_name_any_committee(visit):
    for person in ("president", "treasurer"):
        assert visit(person).get("/committee", params={"committee": OTHER_COMMITTEE}).status_code == 200


def test_a_vp_is_refused_the_org_wide_ledger_even_as_a_fragment(visit):
    browser = visit("vp")
    for route in ("/transactions", "/transactions/table"):
        response = browser.get(route, headers={"HX-Request": "true"})
        assert response.status_code == 403
        assert "transactionid" not in response.text and "<table" not in response.text


def test_a_refusal_says_why_and_keeps_the_navigation(visit):
    response = visit("member").get("/treasury")
    assert response.status_code == 403
    assert "Treasurer access required." in response.text
    assert "You are signed in as Member." in response.text
    assert 'aria-label="Main"' in response.text


def test_the_navigation_links_only_to_pages_the_person_may_open(visit):
    page = visit("vp").get("/committee").text
    assert 'href="/committee/transactions"' in page and 'href="/events/plan"' in page
    for hidden in ('href="/events/charges"', 'href="/treasury"', 'href="/transactions"', 'href="/dues"', 'href="/settings"', 'href="/"'):
        assert hidden not in page


def test_an_unknown_address_is_a_404_page(visit):
    response = visit("treasurer").get("/nope")
    assert response.status_code == 404
    assert "no page at this address" in response.text
    assert "<h1>Not found</h1>" in response.text


def test_a_wrong_address_keeps_your_own_navigation_and_shows_a_stranger_none(signed_in, gated):
    """No route runs for a 404, so the page finds out who is asking by itself."""
    stranger = gated.get("/nope")
    assert stranger.status_code == 404
    assert 'href="/login"' in stranger.text
    assert "<nav" not in stranger.text and 'href="/committee' not in stranger.text and 'href="/transactions"' not in stranger.text

    vp = signed_in("vp").get("/nope")
    assert vp.status_code == 404
    assert 'href="/events/plan"' in vp.text and "Go to My Committee" in vp.text
    assert 'href="/treasury"' not in vp.text


# --- The open sample site is for this machine only ---------------------------------------


def test_sample_mode_is_refused_from_another_machine(client):
    from fastapi.testclient import TestClient

    import app as site

    with TestClient(site.app, base_url="http://fmd.example.com", follow_redirects=False) as elsewhere:
        for route in ("/", "/transactions", "/treasury", "/events/plan"):
            response = elsewhere.get(route)
            assert response.status_code == 403
            assert "not configured" in response.text
            assert "<table" not in response.text


def test_sample_mode_is_refused_on_the_host_whatever_the_address_says(client, monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    assert client.get("/transactions").status_code == 403


# --- The profile menu ---------------------------------------------------------------------


def test_the_sample_site_starts_as_the_treasurer_and_can_switch(client):
    assert "Treasurer" in client.get("/treasury").text
    switched = client.post("/profile/as", data={"person": "Membership VP"})
    assert (switched.status_code, switched.headers["location"]) == (303, "/committee")
    assert client.get("/treasury").status_code == 403
    assert client.get("/committee").status_code == 200


def test_switching_to_nobody_changes_nothing(client):
    client.post("/profile/as", data={"person": "Somebody Made Up"})
    assert client.get("/treasury").status_code == 200


def test_appearance_is_remembered_and_applied(client):
    assert "data-theme" not in client.get("/transactions").text.split("<head>")[0]
    client.post("/profile/appearance", data={"appearance": "dark"})
    assert 'data-theme="dark"' in client.get("/transactions").text.split("<head>")[0]
    client.post("/profile/appearance", data={"appearance": "sideways"})
    assert 'data-theme="dark"' in client.get("/transactions").text.split("<head>")[0]


def test_a_form_posted_from_another_site_is_refused(client):
    response = client.post("/profile/as", data={"person": "Membership VP"}, headers={"Origin": "https://evil.example"})
    assert response.status_code == 403
    response = client.post("/profile/as", data={"person": "Membership VP"}, headers={"Sec-Fetch-Site": "cross-site"})
    assert response.status_code == 403
    assert client.get("/treasury").status_code == 200  # still the treasurer
