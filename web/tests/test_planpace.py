"""The plan on the spend pace: what counts in it, that it moves as plans change, and whose plan each person's chart uses."""

from __future__ import annotations

import html
import json
import re
from datetime import date, datetime

import pandas as pd
import pytest

import data
import planpace
from ais_fmd.data import repositories as repo

from .conftest import OTHER_COMMITTEE, OWN_COMMITTEE

START, END = date(2026, 8, 20), date(2026, 12, 18)
TODAY, OPENS = date(2026, 10, 10), date(2026, 10, 5)


def _plan(*rows) -> pd.DataFrame:
    return pd.DataFrame([{"event_date": d, "title": t, "kind": k, "estimated_cost": c, "committee_id": who} for d, t, k, c, who in rows])


def test_an_event_counts_from_the_plan_or_from_the_books_and_never_both():
    plan = planpace.read(_plan(
        ("2026-10-01", "In the books already", "Social", 90, 5),       # before the last upload: its charges are in Spent
        ("2026-10-08", "Held, not uploaded yet", "Social", 100, 5),
        ("2026-11-02", "To come", "GBM", 250, 7),
        ("2026-11-20", "Semi-formal", "Formal", 4000, 5),               # members pay for it
        ("2026-11-21", "No cost typed", "Social", None, 5),
    ), TODAY, OPENS)
    assert plan.total == 350 and plan.unpriced == 1 and plan.committees == {5, 7}
    assert plan.line(1000, TODAY, START, END) == [(TODAY, 1000), (TODAY, 1100), (date(2026, 11, 2), 1350), (END, 1350)]


def test_before_the_term_starts_the_line_starts_with_it():
    plan = planpace.read(_plan(("2026-09-01", "First", "GBM", 80, 5)), date(2026, 8, 1), date(2026, 7, 30))
    assert plan.line(0, date(2026, 8, 1), START, END) == [(START, 0), (date(2026, 9, 1), 80), (END, 80)]


def test_the_words():
    plan = planpace.Plan(((date(2026, 11, 2), 250.0),), 2, frozenset({5}))
    text = planpace.says(plan, 1000, 2000, budgeted=[5, 7])
    assert "Planned events add $250.00, so the term ends near $1,250.00, $750.00 under the $2,000.00 budget." in text
    assert "2 planned events have no cost yet." in text and "has no plan yet, so it isn't in this." in text
    assert "$250.00 over the $1,000.00 budget" in planpace.says(plan, 1000, 1000)
    assert planpace.says(planpace.Plan((), 0, frozenset()), 10, 100) == "No planned costs are left to add, so there is no projection."
    assert planpace.says(None, 10, 100) == ""


# --- On the pages --------------------------------------------------------------------------


class _October(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 10, 10, 12, tzinfo=tz)


@pytest.fixture
def october(monkeypatch):
    """The middle of Fall 2026, with statements uploaded October 5 and a plan that can be changed."""
    import routes.home as home

    now = pd.Timestamp("2026-10-10")
    monkeypatch.setattr(home, "datetime", _October)
    monkeypatch.setattr(pd.Timestamp, "today", classmethod(lambda cls, tz=None: now))
    monkeypatch.setattr(planpace.statements, "open_from", lambda today: OPENS)
    plans = {OWN_COMMITTEE: [("2026-11-02", "Ours", "GBM", 250, OWN_COMMITTEE)], OTHER_COMMITTEE: [("2026-11-09", "Theirs", "GBM", 700, OTHER_COMMITTEE)]}
    asked = []

    def load(own=None, semester=None):
        asked.append(own)
        rows = [r for who, mine in plans.items() for r in mine if (own is None or who in own) and semester == "Fall 2026"]
        return _plan(*rows)

    monkeypatch.setattr(repo, "load_planned_events", load)
    data.backend()
    data.forget()
    yield plans, asked
    data.forget()


def _traces(text: str, title: str) -> dict[str, dict]:
    card = text[text.index(f">{title}</h2>"):]
    figure = json.loads(re.search(r'data-mode="light">(.*?)</script>', card, re.S).group(1).replace("<\\/", "</"))
    return {t["name"]: t for t in figure["data"] if t.get("name")}


@pytest.mark.parametrize("person", ["treasurer", "president", "member"])
def test_home_adds_every_committees_plan_and_moves_when_a_cost_is_added(visit, october, person):
    plans, _ = october
    page = visit(person).get("/", params={"semester": "Fall 2026"}).text
    line = _traces(page, "Spend pace")[planpace.PLAN]
    assert line["line"]["shape"] == "hv" and "Planned events add $950.00" in html.unescape(page)
    plans[OWN_COMMITTEE].append(("2026-11-20", "Added", "Social", 50, OWN_COMMITTEE))
    data.forget()
    assert "Planned events add $1,000.00" in html.unescape(visit(person).get("/", params={"semester": "Fall 2026"}).text)


def test_a_vps_chart_has_their_own_plan_only(visit, october):
    _, asked = october
    page = html.unescape(visit("vp").get("/committee", params={"semester": "Fall 2026"}).text)
    assert "Planned events add $250.00" in page and planpace.PLAN in _traces(page, "Spending pace")
    assert "700" not in page[page.index(">Spending pace</h2>"):][:1500]
    assert set(asked) == {(OWN_COMMITTEE,)}, "only their own lines are ever asked for"


def test_a_term_that_is_over_has_no_plan_line(visit, october):
    page = visit("treasurer").get("/", params={"semester": "Spring 2026"}).text
    assert planpace.PLAN not in _traces(page, "Spend pace") and "no projection" not in page


def test_the_chart_stands_without_a_plan_it_cannot_read(visit, october, monkeypatch):
    def missing(*_):
        raise RuntimeError("no such table")

    monkeypatch.setattr(repo, "load_planned_events", missing)
    data.forget()
    page = visit("treasurer").get("/", params={"semester": "Fall 2026"})
    assert page.status_code == 200 and "Budget pace" in _traces(page.text, "Spend pace")
