"""The pages move on to the next semester before anything is charged to it: a VP's in the break, everyone's on its first day."""

from __future__ import annotations

import dataclasses
import re

import pandas as pd
import pytest

import data
import freshterm
from ais_fmd.data import repositories as repo
from ais_fmd.domain import events as events_domain
from ais_fmd.domain import flags as flags_domain
from routes import committee

from .conftest import OTHER_COMMITTEE, OWN_COMMITTEE, PEOPLE

FALL, SPRING = "Fall 2026", "Spring 2027"
PAGES = ("/committee", "/committee/transactions", "/events")
VP_PAGES = PAGES + ("/events/plan?as=sheet",)


@pytest.fixture
def spring(monkeypatch):
    """The treasurer has set Spring 2027 up, Fall 2026 is over, and nothing has been charged since. `spring(day)` moves today."""
    data.backend()
    data.forget()
    bundle = repo.load_bundle()
    terms = bundle.terms
    end = pd.Timestamp(terms.loc[terms["Semester"] == FALL, "end_date"].iloc[0])
    row = terms[terms["Semester"] == FALL].assign(TermID="SP27", Semester=SPRING, start_date=pd.Timestamp("2027-01-01"),
                                                 end_date=pd.Timestamp("2027-05-08"))
    ready = dataclasses.replace(bundle, terms=pd.concat([terms, row], ignore_index=True))
    monkeypatch.setattr(repo, "load_bundle", lambda: ready)
    monkeypatch.setattr(repo, "load_terms", lambda: ready.terms)
    now = {"day": end + pd.Timedelta(days=6)}
    monkeypatch.setattr(freshterm, "today", lambda: now["day"])
    monkeypatch.setattr(committee, "today", lambda: now["day"])
    real = freshterm.pace.term_clock
    monkeypatch.setattr(freshterm.pace, "term_clock", lambda t, name, as_of=None: real(t, name, as_of=as_of or now["day"]))

    def move(day, bundle=None):
        now["day"] = pd.Timestamp(day)
        if bundle is not None:
            monkeypatch.setattr(repo, "load_bundle", lambda: bundle)
        data.forget()
        return ready
    data.forget()
    yield move
    data.forget()


def _chosen(page: str) -> str:
    return re.search(r'<select class="control" name="semester"[^>]*>.*?<option[^>]*selected[^>]*>([^<]*)<', page, re.S).group(1)


def test_the_rule(spring):
    ready = spring("2026-12-24")
    vp, treasurer = PEOPLE["vp"], PEOPLE["treasurer"]
    assert freshterm.opens_on(vp, ready) == SPRING and freshterm.is_fresh(vp, ready, SPRING) and not freshterm.is_fresh(vp, ready, FALL)
    for name in ("treasurer", "president", "admin"):
        assert freshterm.opens_on(PEOPLE[name], ready) == FALL and not freshterm.is_fresh(PEOPLE[name], ready, SPRING), name
    # From the spring's first day it is the spring for everyone, and still is weeks on with no statement uploaded.
    for day in ("2027-01-01", "2027-02-01"):
        spring(day)
        for name in ("vp", "treasurer", "president", "admin"):
            assert freshterm.opens_on(PEOPLE[name], ready) == SPRING and freshterm.is_fresh(PEOPLE[name], ready, SPRING), (day, name)
    # While the fall runs, the fall.
    spring("2026-11-01")
    assert freshterm.opens_on(vp, ready) == FALL and not freshterm.is_fresh(vp, ready, SPRING)
    # The next term is not set up: stay where the charges are.
    spring("2026-12-24")
    alone = dataclasses.replace(ready, terms=ready.terms[ready.terms["Semester"] != SPRING])
    assert freshterm.opens_on(vp, alone) == FALL
    # The first charge of the spring: it is simply the current term, for everyone.
    charge = ready.transactions.head(1).assign(transaction_date=pd.Timestamp("2027-01-12"), transactionid=999999)
    begun = dataclasses.replace(ready, transactions=pd.concat([ready.transactions, charge], ignore_index=True))
    assert freshterm.opens_on(vp, begun) == SPRING == freshterm.opens_on(treasurer, begun)
    assert not freshterm.is_fresh(vp, begun, SPRING)


def test_closing_the_fall_changes_nothing_a_vp_opens_on(spring):
    ready = spring("2026-12-24")
    for locked in (0, 1):
        closed = dataclasses.replace(ready, terms=ready.terms.assign(locked=[locked if s == FALL else 0 for s in ready.terms["Semester"]]))
        assert freshterm.opens_on(PEOPLE["vp"], closed) == SPRING


def test_my_committee_opens_clean_on_the_spring(visit, spring, monkeypatch):
    monkeypatch.setattr(committee, "_updates", lambda *_: {"rows": [], "more": "", "count": 3})
    page = visit("vp").get("/committee").text
    assert _chosen(page) == SPRING
    assert "Start here: Spring 2027" in page and "Spring 2027 starts Jan 1. Nothing is spent yet." in page
    assert 'href="/events/plan?semester=Spring+2027"' in page
    assert "Rough budget" in page and re.search(r"<dt>Spent</dt><dd>\$0</dd>", page)
    assert "Updates on flagged charges" not in page
    # The fall is one pick away, with everything that was left on it.
    fall = visit("vp").get("/committee", params={"semester": FALL}).text
    assert _chosen(fall) == FALL and "Next: Spring 2027" in fall and "Updates on flagged charges (3)" in fall
    report = visit("vp").get("/committee/report")
    assert "Spring_2027" in report.headers["content-disposition"] or "spring" in report.headers["content-disposition"].lower()


def test_my_transactions_opens_empty_and_says_why(visit, spring, monkeypatch):
    lines = (OWN_COMMITTEE,)
    bundle = spring("2026-12-24")
    mine = bundle.transactions[bundle.transactions["budget_category"].isin(lines)]
    flag = pd.DataFrame([{"flag_id": 1, "transaction_id": int(mine["transactionid"].iloc[0]), "status": flags_domain.OPEN, "note": "Not ours",
                          "flagged_at": "2026-12-01", "resolution_note": None}])
    monkeypatch.setattr(repo, "load_flags", lambda *_: flag)
    page = visit("vp").get("/committee/transactions").text
    assert _chosen(page) == SPRING and "No charges in Spring 2027 yet" in page and "Your flagged charges" not in page
    before = visit("vp").get("/committee/transactions", params={"semester": FALL}).text
    assert _chosen(before) == FALL and "No charges in" not in before and "Your flagged charges" in before


def test_my_plans_old_address_makes_the_spring_this_semester(visit, spring):
    """A bookmark of the spreadsheet: "this semester" is the one the rest of the VP's pages are on."""
    for view, semester in (("this", "Spring+2027"), ("next", "Fall+2027")):
        assert f"semester={semester}&as=sheet" in visit("vp").get("/committee/plan", params={"view": view}).headers["location"]


def test_events_open_on_the_springs_first_month(visit, spring, monkeypatch):
    days = {"Fall Formal": ("2026-11-20", "FA26"), "Spring Kickoff": ("2027-01-20", "SP27"), "Banquet": ("2027-04-20", "SP27")}
    events = pd.DataFrame([events_domain.Event(event_date=pd.Timestamp(day).date(), title=title, committee_id=OWN_COMMITTEE, term_id=term,
                                               source="t").as_row() | {"event_id": n, "synced_at": "2026-12-01"} for n, (title, (day, term)) in enumerate(days.items(), 1)])
    monkeypatch.setattr(repo, "load_events", lambda *_: events)
    page = visit("vp").get("/events").text
    assert _chosen(page) == SPRING and "January 2027" in page and "Spring Kickoff" in page and "Banquet" not in page
    assert _chosen(visit("treasurer").get("/events").text) in (FALL, SPRING)


@pytest.mark.parametrize("person", ["treasurer", "president"])
def test_everyone_else_stays_on_the_term_with_charges_until_the_next_one_starts(visit, spring, person):
    page = visit(person).get("/committee", params={"committee": OTHER_COMMITTEE}).text
    assert _chosen(page) == FALL and "aheadcard" not in page


EVERY_PAGE = ("/", "/dues", "/dues/roster", "/transactions", "/alerts", "/committee", "/events/attendance")


@pytest.mark.parametrize("person", ["treasurer", "president", "admin"])
def test_on_the_springs_first_day_every_page_opens_on_it(visit, spring, person):
    """Mason, 2027-01-01: "it's now the first so it should be defaulting to spring"."""
    spring("2027-01-01")
    for address in EVERY_PAGE:
        reply = visit(person).get(address)
        if reply.status_code == 403:          # not every role has every page
            continue
        assert reply.status_code == 200 and _chosen(reply.text) == SPRING, address
        fall = visit(person).get(address, params={"semester": FALL})
        assert fall.status_code == 200 and _chosen(fall.text) == FALL, address


def test_an_empty_first_day_says_so_and_home_still_asks_for_the_budgets(visit, spring):
    spring("2027-01-01")
    assert "No charges in Spring 2027 yet" in visit("treasurer").get("/transactions").text
    home = visit("treasurer").get("/").text
    assert re.search(r"(No budgets set|without a budget) for Spring 2027", home)
    assert re.search(r"(No budgets set|without a budget) for Spring 2027", visit("treasurer").get("/", params={"semester": FALL}).text)
    assert "No budgets set" not in visit("president").get("/").text
