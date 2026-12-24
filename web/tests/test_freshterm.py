"""Between terms a VP's pages open on the next semester, before anything is charged to it (Mason, 2026-12-24)."""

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

from .conftest import OTHER_COMMITTEE, OWN_COMMITTEE, PEOPLE

FALL, SPRING = "Fall 2026", "Spring 2027"
PAGES = ("/committee", "/committee/transactions", "/events")
VP_PAGES = PAGES + ("/committee/plan",)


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
    now = {"day": end + pd.Timedelta(days=6)}
    monkeypatch.setattr(freshterm, "today", lambda: now["day"])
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
    # Well into the spring with no statement uploaded yet, it is still the spring.
    spring("2027-02-01")
    assert freshterm.opens_on(vp, ready) == SPRING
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
    from routes import committee
    monkeypatch.setattr(committee, "nudge", lambda *_: {"lead": "2 charges need you.", "rest": "", "href": "/events/charges"})
    monkeypatch.setattr(committee, "_updates", lambda *_: {"rows": [], "more": "", "count": 3})
    page = visit("vp").get("/committee").text
    assert _chosen(page) == SPRING
    assert "Start here: Spring 2027" in page and "Spring 2027 starts Jan 1. Nothing is spent yet." in page
    assert 'href="/events/plan?semester=Spring+2027"' in page
    assert "Rough budget" in page and re.search(r"<dt>Spent</dt><dd>\$0</dd>", page)
    assert "charges need you" not in page and "Updates on flagged charges" not in page
    # The fall is one pick away, with everything that was left on it.
    fall = visit("vp").get("/committee", params={"semester": FALL}).text
    assert _chosen(fall) == FALL and "Next: Spring 2027" in fall and "2 charges need you." in fall and "Updates on flagged charges (3)" in fall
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


def test_my_plan_makes_the_spring_this_semester(visit, spring):
    page = visit("vp").get("/committee/plan").text
    assert re.search(r'view=this" aria-current="page">This semester · Spring 2027<', page) and "Next semester · Fall 2027" in page
    assert "Events for Spring 2027" in page and FALL not in page.split('class="versionnote')[0].split("<main")[1]


def test_events_open_on_the_springs_first_month(visit, spring, monkeypatch):
    days = {"Fall Formal": ("2026-11-20", "FA26"), "Spring Kickoff": ("2027-01-20", "SP27"), "Banquet": ("2027-04-20", "SP27")}
    events = pd.DataFrame([events_domain.Event(event_date=pd.Timestamp(day).date(), title=title, committee_id=OWN_COMMITTEE, term_id=term,
                                               source="t").as_row() | {"event_id": n, "synced_at": "2026-12-01"} for n, (title, (day, term)) in enumerate(days.items(), 1)])
    monkeypatch.setattr(repo, "load_events", lambda *_: events)
    page = visit("vp").get("/events").text
    assert _chosen(page) == SPRING and "January 2027" in page and "Spring Kickoff" in page and "Banquet" not in page
    assert _chosen(visit("treasurer").get("/events").text) in (FALL, SPRING)


@pytest.mark.parametrize("person", ["treasurer", "president"])
def test_everyone_else_still_opens_on_the_term_with_charges(visit, spring, person):
    page = visit(person).get("/committee", params={"committee": OTHER_COMMITTEE}).text
    assert _chosen(page) == FALL and "aheadcard" not in page
