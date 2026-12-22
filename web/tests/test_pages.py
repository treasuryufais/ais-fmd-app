"""The pages that exist so far: Transactions, the planner prototype, and the shell around them."""

from __future__ import annotations

import re

import pytest


def _matching(fragment: str) -> int:
    """The number in "654 of 967 transactions match."."""
    return int(re.search(r"([\d,]+) of [\d,]+ transactions match", fragment).group(1).replace(",", ""))


def test_transactions_lists_the_sample_ledger(visit):
    page = visit("treasurer").get("/transactions")
    assert page.status_code == 200
    assert "<h1>Transactions</h1>" in page.text
    assert "transactions match." in page.text and "<table" in page.text
    # The hub's three views, the current one marked.
    assert 'href="/transactions/import"' in page.text and 'href="/transactions/review"' in page.text
    assert '<a href="/transactions" aria-current="page">All transactions</a>' in page.text


def test_only_someone_who_can_save_gets_the_edit_controls(visit):
    assert 'name="committee"' in visit("treasurer").get("/transactions").text
    for reader in ("member", "president"):
        page = visit(reader).get("/transactions").text
        assert "<table" in page
        assert 'name="committee"' not in page and 'name="purpose"' not in page and "Save 0 changes" not in page


def test_a_member_sees_no_view_switcher_on_transactions(visit):
    page = visit("member").get("/transactions").text
    assert 'class="subtabs"' not in page and "/transactions/import" not in page


def test_filters_narrow_the_table_and_stay_in_the_address(visit):
    browser = visit("treasurer")
    everything = browser.get("/transactions/table", params={"semester": "All"})
    income = browser.get("/transactions/table", params={"semester": "All", "kind": "in"})
    assert everything.headers["HX-Push-Url"] == "/transactions?semester=All"
    assert income.headers["HX-Push-Url"] == "/transactions?semester=All&kind=in"
    assert "<html" not in income.text
    assert _matching(income.text) < _matching(everything.text)
    nothing = browser.get("/transactions/table", params={"q": "no merchant is called this"})
    assert "Nothing matches these filters" in nothing.text


def test_a_nonsense_filter_falls_back_instead_of_failing(visit):
    assert visit("treasurer").get("/transactions", params={"status": "??", "kind": "sideways", "page": "x"}).status_code == 200


def test_the_planner_prototype_opens_and_takes_a_change(visit):
    browser = visit("vp")
    page = browser.get("/events/plan")
    assert page.status_code == 200 and 'id="planner"' in page.text
    assert 'hx-post="/events/plan/act"' in page.text
    added = browser.post("/events/plan/act", data={"type": "new", "title": "Bowling night", "date": "2027-02-10", "cost": "120", "month": "2027-02-01"})
    assert added.status_code == 200 and "Bowling night" in added.text
    undone = browser.post("/events/plan/act", data={"type": "undo", "month": "2027-02-01"})
    assert "Bowling night" not in undone.text


def test_a_malformed_planner_change_is_a_400_not_a_crash(visit):
    assert visit("vp").post("/events/plan/act", data={"type": "move", "ref": "x", "date": "not a date"}).status_code == 400


def test_a_member_cannot_change_the_plan(visit):
    assert visit("member").post("/events/plan/act", data={"type": "undo"}).status_code == 403


@pytest.mark.parametrize("route, label", [("/dues/roster", "Roster"), ("/planner", "Planner"), ("/settings/audit", "Audit Log")])
def test_a_page_not_moved_yet_says_so(visit, route, label):
    page = visit("treasurer").get(route)
    assert page.status_code == 200
    assert f"{label} has not been moved to the new site yet." in page.text


def test_the_profile_menu_holds_the_admin_pages_for_those_who_have_them(visit):
    treasurer = visit("treasurer").get("/transactions").text
    assert 'href="/settings"' in treasurer and 'href="/reconciliation"' in treasurer
    member = visit("member").get("/transactions").text
    assert 'href="/reconciliation"' in member and 'href="/settings"' not in member


def test_static_files_are_served_from_the_site_itself(client):
    assert client.get("/static/fmd.css").status_code == 200
    assert "htmx" in client.get("/static/htmx.min.js").text
    page = client.get("/transactions").text
    assert "/static/htmx.min.js" in page and "cdn.jsdelivr.net" not in page


def test_reseeding_the_sample_data_keeps_the_site_working(client):
    assert client.post("/profile/reseed", headers={"Referer": "http://localhost/transactions"}).headers["location"] == "/transactions"
    assert "<table" in client.get("/transactions").text
