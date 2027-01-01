"""My Committee: whose committee a request is about, what each role is shown, and that the figures are the domain's."""

from __future__ import annotations

import html
import re

import pandas as pd
import pytest

from ais_fmd.auth import Identity, Role
from ais_fmd.config import vp_committees
from ais_fmd.config.categories import BUDGETED_COMMITTEE_IDS, committee_name
from ais_fmd.data import repositories as repo
from ais_fmd.domain import budgets as budget_domain
from ais_fmd.domain import spend_kinds, vp_metrics
from ais_fmd.domain.terms import default_semester_index, ordered_semesters
from routes import committee

from .conftest import OTHER_COMMITTEE, OWN_COMMITTEE, PEOPLE, session_cookie

OWN, OTHER = committee_name(OWN_COMMITTEE), committee_name(OTHER_COMMITTEE)


@pytest.fixture(autouse=True)
def _sample_data():
    import data

    data.backend()      # the sample database exists before a test reads it directly


def _text(page: str) -> str:
    """The page as a reader meets it: no tags, no chart data."""
    page = re.sub(r"<script.*?</script>", " ", page, flags=re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page))


def _position(committee_id: int, semester: str | None = None) -> tuple[dict, str]:
    """A committee's headline figures, straight from the domain, and the term they are for."""
    bundle = repo.load_bundle()
    semester = semester or ordered_semesters(bundle.terms)[default_semester_index(bundle.transactions, bundle.terms)]
    summary = budget_domain.budget_vs_actual(bundle.transactions, bundle.budgets, bundle.terms, semester)
    names = [committee_name(line) for line in vp_committees.budget_ids_for(committee_id)]
    return vp_metrics.rollup(summary, names), semester


def _whole(amount: float) -> str:
    return f"{'-' if amount < 0 else ''}${abs(amount):,.0f}"


# --- Who gets the page, and whose committee it shows -------------------------------------


def test_a_member_has_no_committee_page(visit):
    for route in ("/committee", "/committee/report"):
        refused = visit("member").get(route)
        assert refused.status_code == 403 and "Download committee report" not in refused.text


def test_a_vp_sees_their_own_committee_with_no_way_to_pick_another(visit):
    page = visit("vp").get("/committee").text
    assert f'<div class="field fixed"><span>Committee</span><b>{OWN}</b></div>' in page
    assert 'name="committee"' not in page
    assert "You are seeing only your own committee" not in page      # taken off at Mason's word, 2026-12-23
    assert 'name="semester"' in page


@pytest.mark.parametrize("route", ["/committee", "/committee/report"])
def test_a_vp_naming_another_committee_is_refused_before_anything_is_read(visit, monkeypatch, route):
    read = []
    monkeypatch.setattr(committee.repo, "load_bundle", lambda: read.append("bundle"))
    refused = visit("vp").get(route, params={"committee": OTHER_COMMITTEE})
    assert refused.status_code == 403 and "another committee" in refused.text
    assert read == [], "the refusal comes before the data"
    assert OTHER not in _text(refused.text).split("another committee")[1][:200]


def test_a_vp_page_is_built_from_their_profile_whatever_the_address_says(visit, monkeypatch):
    built = []
    real = committee._body
    monkeypatch.setattr(committee, "_body", lambda who_, bundle, committee_id, semester: built.append(committee_id) or real(who_, bundle, committee_id, semester))
    browser = visit("vp")
    for address in ({}, {"committee": OWN_COMMITTEE}, {"committee": "abc"}, {"committee": ""}, {"committee": "-7"}):
        assert browser.get("/committee", params=address).status_code == 200
    assert built == [OWN_COMMITTEE] * 5


def test_the_figures_on_a_vp_page_are_their_committees_alone(visit):
    page = _text(visit("vp").get("/committee").text)
    position, semester = _position(OWN_COMMITTEE)
    assert f"Budget {_whole(position['budget'])}" in page and f"Spent {_whole(position['spent'])}" in page
    assert re.search(rf"Left now (\w+ )+{re.escape(_whole(position['remaining']))}", page)
    # Another committee's budget is nowhere on it.
    other, _ = _position(OTHER_COMMITTEE, semester)
    assert f"${other['budget']:,.2f}" not in page and _whole(other["budget"]) not in page


def test_an_officer_with_no_committee_gets_no_picker(client):
    import identity as who

    nobody = Identity("new-vp@example.test", Role.OFFICER, None)
    client.cookies.set("fmd_session", session_cookie({who.SESSION_SAMPLE: who.to_session(nobody, "sample")}))
    page = client.get("/committee")
    assert page.status_code == 200
    assert "No committee assigned to your account" in page.text and "Officer Access" in page.text
    assert "<select" not in page.text.split("<main")[1] and "Download committee report" not in page.text
    assert client.get("/committee/report").status_code == 404


@pytest.mark.parametrize("person", ["treasurer", "president", "admin"])
def test_those_who_read_everything_may_pick_any_committee(visit, person):
    browser = visit(person)
    page = browser.get("/committee").text
    for line in BUDGETED_COMMITTEE_IDS:
        assert f'<option value="{line}"' in page
    own = PEOPLE[person].committee_id
    opened_on = own if own in BUDGETED_COMMITTEE_IDS else BUDGETED_COMMITTEE_IDS[0]
    assert f'<option value="{opened_on}" selected>' in page      # the President opens on their own line
    other = browser.get("/committee", params={"committee": OTHER_COMMITTEE}).text
    assert f'<option value="{OTHER_COMMITTEE}" selected>{OTHER}</option>' in other
    position, _ = _position(OTHER_COMMITTEE)
    assert f"Budget {_whole(position['budget'])}" in _text(other)


def test_a_committee_or_semester_that_does_not_exist_falls_back_to_the_usual(visit):
    browser = visit("treasurer")
    usual = browser.get("/committee").text
    for address in ({"committee": 999}, {"committee": "x"}, {"semester": "Winter 1900"}):
        page = browser.get("/committee", params=address)
        assert page.status_code == 200
        assert re.findall(r'<option[^>]*selected[^>]*>[^<]*', page.text) == re.findall(r'<option[^>]*selected[^>]*>[^<]*', usual)


def test_the_pickers_live_in_the_address(visit):
    page = visit("treasurer").get("/committee", params={"committee": OWN_COMMITTEE, "semester": "Spring 2026"}).text
    assert '<option selected>Spring 2026</option>' in page
    assert 'hx-get="/committee" hx-target="#committee-body" hx-select="#committee-body"' in page and 'hx-push-url="true"' in page
    assert f'href="/committee/report?semester=Spring+2026&amp;committee={OWN_COMMITTEE}"' in page
    position, _ = _position(OWN_COMMITTEE, "Spring 2026")
    assert f"Budget {_whole(position['budget'])}" in _text(page) and f"Spent {_whole(position['spent'])}" in _text(page)


# --- What the page says ------------------------------------------------------------------


def test_the_headline_says_where_the_budget_stands(visit):
    page = visit("vp").get("/committee").text
    position, semester = _position(OWN_COMMITTEE)
    status = vp_metrics.status_for(position["percent"], position["spent"])
    assert f'<span class="pill {committee.PILLS[status]}">{status}</span>' in page
    assert f'{position["percent"]:.0f}% of the budget spent' in _text(page)
    # Said once: one card, where there were tiles, a note and a bar with the same figures.
    assert page.count('class="card budgetcard') == 1 and 'class="tiles"' not in page and "vbar" not in page
    assert f'tone-{committee.TONES[status]}' in page
    assert "Includes charges through" in page
    for heading in ("Where the money went", "Spending pace"):
        assert heading in page
    assert page.count('<div class="chart"') == 2          # past terms are a table


def test_a_term_with_no_budget_or_spending_says_so(visit, monkeypatch):
    real = budget_domain.budget_vs_actual
    monkeypatch.setattr(committee.budget_domain, "budget_vs_actual", lambda *a, **k: real(*a, **k).iloc[0:0])
    page = visit("vp").get("/committee").text
    assert f"No budget or spending recorded for {OWN} in" in page
    assert "Ask the treasurer to set an allocation for this term." in page
    assert "Download committee report" not in page and '<div class="chart"' not in page
    assert "Includes charges through" in page           # how fresh the data is still shows


def test_an_overspent_committee_is_told_to_speak_to_the_treasurer(visit):
    bundle = repo.load_bundle()
    for semester in ordered_semesters(bundle.terms):
        for line in BUDGETED_COMMITTEE_IDS:
            position, _ = _position(line, semester)
            if vp_metrics.status_for(position["percent"], position["spent"]) == "over":
                page = _text(visit("treasurer").get("/committee", params={"committee": line, "semester": semester}).text)
                over = f"${abs(position['remaining']):,.2f}"
                assert f"{vp_committees.title_for(line)} is over its allocation by {over}. Speak to the treasurer" in page
                assert re.search(rf"Left now (\w+ )+{re.escape(_whole(position['remaining']))}", page)
                return
    pytest.skip("the sample data has no overspent committee")


def test_the_sections_staging_dropped_are_gone(visit):
    """Staging #74: "Money received", "Across semesters" and "Projected burn" left My Committee."""
    browser = visit("treasurer")
    for line in BUDGETED_COMMITTEE_IDS:
        page = html.unescape(browser.get("/committee", params={"committee": line}).text)
        for gone in ("Money received", "Across semesters", "Projected burn", "how this term compares"):
            assert gone not in page, (line, gone)
        assert "Your committee's budget and where the money went." in page


def test_small_kinds_of_spending_fold_into_one_bar_and_a_table_lists_them_all(visit, monkeypatch):
    browser = visit("treasurer")
    seen = {"folded": 0, "whole": 0}
    for line in BUDGETED_COMMITTEE_IDS:
        page = html.unescape(browser.get("/committee", params={"committee": line}).text)
        if "Where the money went" not in page or "Nothing spent yet" in page:
            continue
        folded = "The small kinds are added together in the last bar." in page
        assert folded == ("kinds of spending</summary>" in page), line
        seen["folded" if folded else "whole"] += 1
    if not seen["folded"]:
        # The sample committees spend on few kinds. With a lower limit, the same page folds.
        monkeypatch.setattr(spend_kinds, "FOLD_TO", 2)
        page = html.unescape(browser.get("/committee", params={"committee": OWN_COMMITTEE}).text)
        if "Nothing spent yet" in page or "No budget or spending recorded" in page:
            pytest.skip("the sample VP's committee has spent nothing")
        assert "The small kinds are added together in the last bar." in page
        fold = page[page.index('<details class="payfold after-cards">'):].split("</details>")[0]
        assert "kinds of spending</summary>" in fold and fold.count("<tr>") >= 4, "a heading row and three kinds or more"


# --- Matching charges is not a VP's job -----------------------------------------------------


@pytest.mark.parametrize("address", ["/committee", "/events/plan?as=sheet", "/events/plan", "/events", "/committee/transactions"])
def test_no_vp_page_asks_them_to_match_charges(visit, address):
    """Mason, 2026-12-26: he uploads and matches charges each week. A VP plans events and watches the budget."""
    page = visit("vp").get(address)
    assert page.status_code == 200
    assert "charges need you" not in page.text and "charge needs you" not in page.text and "/events/charges" not in page.text


# --- Flag updates ------------------------------------------------------


def test_flag_updates_are_listed_and_a_site_without_flags_shows_none(visit, monkeypatch):
    bundle = repo.load_bundle()
    mine = bundle.transactions[bundle.transactions["budget_category"] == OWN_COMMITTEE].head(7)
    now = pd.Timestamp.now(tz="UTC")
    flags = pd.DataFrame({
        "transaction_id": mine["transactionid"].to_numpy(), "status": "open",
        "flagged_at": [now - pd.Timedelta(hours=i) for i in range(len(mine))],
        "resolved_at": None, "resolution_note": None,
    })
    asked = []
    monkeypatch.setattr(committee.repo, "load_flags", lambda lines=None: asked.append(lines) or flags)
    monkeypatch.setattr(committee.repo, "load_flags_moved_into", lambda lines: pd.DataFrame())
    page = visit("vp").get("/committee").text
    assert asked == [(OWN_COMMITTEE,)], "the flags are asked for by this committee's lines"
    # Folded, closed, and under the budget: how the committee is doing on its money comes first.
    assert '<details class="payfold after-cards" id="updates">' in page and "<summary>Updates on flagged charges (7)</summary>" in page
    assert page.index('id="kinds-title"') < page.index('id="updates"')
    assert page.count("<b>Waiting on the treasurer</b>") == committee.MAX_UPDATES
    assert f"Showing the latest {committee.MAX_UPDATES} of 7. Everything is on My Transactions." in page

    def missing(*_):
        raise RuntimeError("no such table: transaction_flags")

    monkeypatch.setattr(committee.repo, "load_flags", missing)
    monkeypatch.setattr(committee.repo, "load_flags_moved_into", missing)
    quiet = visit("vp").get("/committee")
    assert quiet.status_code == 200 and 'id="updates"' not in quiet.text


@pytest.mark.parametrize("person", ["vp", "treasurer"])
def test_reimbursements_are_not_on_the_page_and_are_not_read_for_it(visit, monkeypatch, person):
    """Taken off at Mason's word, 2026-12-23."""
    asked = []
    monkeypatch.setattr(committee.repo, "load_reimbursements", lambda: asked.append(1) or pd.DataFrame())
    page = visit(person).get("/committee").text
    assert "Reimbursements for this committee" not in page and "No requests" not in page and asked == []


# --- The report --------------------------------------------------------------------------


def test_the_report_is_a_file_about_the_committee_decided_on_the_server(visit, monkeypatch):
    made = []
    real = committee.committee_report.build_for_committee

    def build(transactions, budgets, terms, committee_id, semester, **options):
        made.append((committee_id, semester, options["sandbox"]))
        return real(transactions, budgets, terms, committee_id, semester, **options)

    monkeypatch.setattr(committee.committee_report, "build_for_committee", build)
    own = visit("vp").get("/committee/report", params={"semester": "Spring 2026"})
    assert own.status_code == 200 and own.headers["content-type"].startswith("text/html")
    assert own.headers["content-disposition"] == f'attachment; filename="{OWN.lower()}_spring-2026_report.html"'
    assert OWN in own.text and "SANDBOX DATA" in own.text
    chosen = visit("treasurer").get("/committee/report", params={"committee": OTHER_COMMITTEE, "semester": "Spring 2026"})
    assert chosen.status_code == 200 and OTHER in chosen.text
    assert made == [(OWN_COMMITTEE, "Spring 2026", True), (OTHER_COMMITTEE, "Spring 2026", True)]


# --- Between terms: what comes next -------------------------------------------------------------


def _ahead(page: str) -> str:
    return page.split('<section class="card aheadcard"')[1].split("</section>")[0] if "aheadcard" in page else ""


def test_a_vp_between_terms_is_shown_the_next_semesters_events_to_plan(visit, monkeypatch):
    monkeypatch.setattr(committee, "term_over", lambda terms, semester: True)
    monkeypatch.setattr(committee.repo, "load_planned_events", lambda own, semester: pd.DataFrame(columns=["estimated_cost"]))
    page = visit("vp").get("/committee").text
    card = _ahead(page)
    assert '<h2 id="ahead-title">Next: Spring 2027</h2>' in card and "Fall 2026 ended Dec 18." in card
    assert "Plan your events" in card and "budget" not in card.lower(), "the treasurer sets the budget: a VP is not told to ask for one"
    assert 'href="/events/plan?semester=Spring+2027"' in card and "Nothing planned yet." in card
    assert card.count("radio_button_unchecked") == 1 and card.count("(not started)") == 1      # said in words too, not by the mark alone
    assert page.index("aheadcard") < page.index("budgetcard"), "it leads the page: the term on it is over"

    # How far it has got, read for this VP's own committee and the next semester, and nothing wider.
    asked = []
    monkeypatch.setattr(committee.repo, "load_planned_events",
                        lambda own, semester: asked.append(("plan", own, semester)) or pd.DataFrame({"estimated_cost": [120.0, 80.5, None]}))
    card = _ahead(visit("vp").get("/committee").text)
    assert "3 events planned, about $200.50." in card
    assert card.count("check_circle") == 1 and card.count("(started)") == 1
    # Fall's plan is read too, for the past events that still need an attendance number. Never another committee's.
    assert ("plan", (OWN_COMMITTEE,), "Spring 2027") in asked
    assert {own for _, own, _ in asked} == {(OWN_COMMITTEE,)} and {when for _, _, when in asked} <= {"Fall 2026", "Spring 2027"}


def test_the_next_semester_card_is_only_for_a_vp_on_their_latest_term_once_it_is_over(visit, monkeypatch):
    over = {"is": True}
    monkeypatch.setattr(committee, "term_over", lambda terms, semester: over["is"])
    assert _ahead(visit("vp").get("/committee").text)
    # An earlier term has nothing next.
    assert not _ahead(visit("vp").get("/committee", params={"semester": "Spring 2026"}).text)
    # The treasurer and the President look at a committee; planning it is its VP's job.
    assert not _ahead(visit("treasurer").get("/committee", params={"committee": OWN_COMMITTEE}).text)
    assert not _ahead(visit("president").get("/committee", params={"committee": OWN_COMMITTEE}).text)
    # While the term is running, nothing is next yet.
    over["is"] = False
    assert not _ahead(visit("vp").get("/committee").text)


def test_the_next_semester_card_leaves_out_what_this_site_cannot_store(visit, monkeypatch):
    def missing(*_):
        raise RuntimeError("no such table")

    monkeypatch.setattr(committee, "term_over", lambda terms, semester: True)
    monkeypatch.setattr(committee.repo, "load_planned_events", missing)
    assert not _ahead(visit("vp").get("/committee").text)


def test_costs_the_budget_does_not_pay_for_are_listed_apart(visit):
    """Mason, 2026-12-26: formal, merch and Passport stand apart, and money left over joins the budget."""
    import apart
    import data
    from ais_fmd.data import repositories as repo
    from ais_fmd.domain import budgets
    from ais_fmd.domain.terms import ordered_semesters

    data.backend()
    bundle = repo.load_bundle()
    told = extra = 0
    for semester in ordered_semesters(bundle.terms):
        table = apart.table(bundle, (5,), 5, semester)
        page = visit("treasurer").get("/committee", params={"committee": 5, "semester": semester}).text
        assert ("Kept out of the budget" in page) == (table is not None)
        for row in table["rows"] if table else []:
            told += 1
            assert row["say"].replace("'", "&#39;") in page
        row = budgets.budget_vs_actual(bundle.transactions, bundle.budgets, bundle.terms, semester).set_index("Committee_Name").loc["Membership"]
        assert f"${row['Spent']:,.0f}" in page and f"${row['Budget']:,.0f}" in page
        assert ("can be used for other events" in page) == bool(row["Surplus"])
        extra += bool(row["Surplus"])
    assert told, "the sample ledger has no formal or Passport to show"
