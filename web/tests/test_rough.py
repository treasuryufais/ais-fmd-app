"""The rough budget: what a committee's pages plan against until the treasurer sets the real one."""

from __future__ import annotations

import html
import re

import pandas as pd
import pytest

import data
import rough
from ais_fmd.config import vp_committees
from ais_fmd.data import repositories as repo
from routes import committee

from .conftest import OTHER_COMMITTEE, OWN_COMMITTEE

NOW, SPRING = "Fall 2026", "Spring 2027"
SAYS = "Expect it to change."


@pytest.fixture(autouse=True)
def _sample_data():
    data.backend()
    data.forget()


def _amount(bundle, semester: str, committee_id: int = OWN_COMMITTEE) -> float:
    term = bundle.terms.loc[bundle.terms["Semester"] == semester, "TermID"].iloc[0]
    b = bundle.budgets
    return float(b.loc[(b["termid"] == term) & (b["committeeid"] == committee_id), "budget_amount"].sum())


@pytest.fixture
def running(monkeypatch):
    """Fall 2026 is still going, whatever day the tests run."""
    real = rough.pace.term_clock

    class Going:
        finished = False

    monkeypatch.setattr(rough.pace, "term_clock", lambda terms, semester, *a, **k: Going() if semester == NOW else real(terms, semester, *a, **k))


@pytest.fixture
def unset(monkeypatch, running):
    """The sample VP's committee has no Fall 2026 budget. Every other committee and term keeps its own."""
    real = repo.load_budgets()
    term = repo.load_terms().set_index("Semester").loc[NOW, "TermID"]
    without = real[~((real["termid"] == term) & (real["committeeid"] == OWN_COMMITTEE))]
    monkeypatch.setattr(repo, "load_budgets", lambda: without)
    return without


def _text(page: str) -> str:
    page = re.sub(r"<script.*?</script>", " ", page, flags=re.S)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", page)))


# --- Which figure ---------------------------------------------------------------------------


def _terms(*names: str) -> pd.DataFrame:
    starts = {"Spring": "01-10", "Summer": "05-15", "Fall": "08-20"}
    return pd.DataFrame([{"TermID": n, "Semester": n, "start_date": pd.Timestamp(f"{n.split()[1]}-{starts[n.split()[0]]}"),
                          "end_date": pd.Timestamp(f"{n.split()[1]}-{starts[n.split()[0]]}") + pd.Timedelta(days=100)} for n in names])


@pytest.mark.parametrize("had, expected", [
    ({"Spring 2026": 900.0, "Fall 2026": 500.0}, ("Spring 2026", 900.0)),    # the same season a year before
    ({"Spring 2024": 900.0, "Fall 2026": 500.0}, ("Fall 2026", 500.0)),      # none then: the latest, not an old spring
    ({"Spring 2024": 900.0}, ("Spring 2024", 900.0)),                        # all there is
    ({}, None),
])
def test_which_term_the_figure_is_from(had, expected):
    terms = _terms("Spring 2024", "Spring 2025", "Spring 2026", "Fall 2026", "Spring 2027")
    assert rough.latest(terms, SPRING, lambda name: had.get(name, 0.0)) == expected


def test_a_set_budget_is_left_alone(running):
    bundle = repo.load_bundle()
    same, guess = rough.fill(bundle, OWN_COMMITTEE, NOW)
    assert same is bundle and guess is None


def test_only_the_missing_committee_and_term_are_filled_and_the_data_is_not_touched(unset):
    bundle = repo.load_bundle()
    before = bundle.budgets.copy()
    filled, guess = rough.fill(bundle, OWN_COMMITTEE, NOW)
    assert guess is not None and _amount(filled, NOW) == guess.amount == _amount(bundle, guess.source) > 0
    assert len(filled.budgets) == len(before) + 1 and _amount(filled, NOW, OTHER_COMMITTEE) == _amount(bundle, NOW, OTHER_COMMITTEE)
    pd.testing.assert_frame_equal(bundle.budgets, before)


def test_a_budget_saved_as_zero_counts_as_not_set(running, monkeypatch):
    real = repo.load_budgets().copy()
    term = repo.load_terms().set_index("Semester").loc[NOW, "TermID"]
    real.loc[(real["termid"] == term) & (real["committeeid"] == OWN_COMMITTEE), "budget_amount"] = 0.0
    monkeypatch.setattr(repo, "load_budgets", lambda: real)
    filled, guess = rough.fill(repo.load_bundle(), OWN_COMMITTEE, NOW)
    assert guess is not None and _amount(filled, NOW) == guess.amount


def test_a_term_that_is_over_never_gets_one(unset, monkeypatch):
    class Over:
        finished = True

    monkeypatch.setattr(rough.pace, "term_clock", lambda *a, **k: Over())
    bundle = repo.load_bundle()
    assert rough.fill(bundle, OWN_COMMITTEE, NOW) == (bundle, None)


# --- What a VP is shown ------------------------------------------------------------------------


def test_my_committee_calls_it_rough_everywhere(visit, unset):
    _, guess = rough.fill(repo.load_bundle(), OWN_COMMITTEE, NOW)
    text = _text(visit("vp").get("/committee", params={"semester": NOW}).text)
    title = vp_committees.title_for(OWN_COMMITTEE)
    assert f"The treasurer hasn't set {title}'s {NOW} budget yet, so this is what {title} had in {guess.source}. {SAYS}" in text
    assert f"Rough budget ${guess.amount:,.0f}" in text and "of the rough budget spent" in text
    assert "of the budget spent" not in text and "Budget $0" not in text and "unbudgeted" not in text


def test_the_report_says_so_too(visit, unset):
    _, guess = rough.fill(repo.load_bundle(), OWN_COMMITTEE, NOW)
    text = _text(visit("vp").get("/committee/report", params={"semester": NOW}).text)
    assert "Rough budget: The treasurer hasn't set" in text and f"${guess.amount:,.2f}" in text


def test_the_spreadsheet_projects_against_it(visit, unset, in_december):
    _, guess = rough.fill(repo.load_bundle(), OWN_COMMITTEE, NOW)
    text = _text(visit("vp").get("/events/plan", params={"semester": NOW, "as": "sheet"}).text)
    assert SAYS in text and f"Rough budget ${guess.amount:,.0f}" in text and "nothing to project against" not in text


def test_events_plan_uses_the_same_figure(visit, unset, in_december):
    _, guess = rough.fill(repo.load_bundle(), OWN_COMMITTEE, NOW)
    page = visit("vp").get("/events/plan", params={"semester": NOW})
    text = _text(page.text)
    assert f"Your rough budget for {NOW}" in text and SAYS in text and f"Rough budget ${guess.amount:,.0f}" in text


@pytest.mark.parametrize("path", ["/committee", f"/events/plan?semester={NOW}&as=sheet", f"/events/plan?semester={NOW}"])
def test_once_the_budget_is_set_nothing_says_rough(visit, running, in_december, path):
    text = _text(visit("vp").get(path).text)
    assert "ough budget" not in text and SAYS not in text


def test_a_term_with_no_charges_yet_shows_the_rough_budget(visit, monkeypatch, running):
    """Spring 2027 before it starts: the VP picks it and sees the rough figure, not an empty page."""
    terms = repo.load_terms()
    if SPRING not in set(terms["Semester"]):
        row = terms[terms["Semester"] == NOW].assign(TermID="SP27", Semester=SPRING, start_date="2027-01-01",
                                                     end_date="2027-05-08")
        with_spring = pd.concat([terms, row], ignore_index=True)
        monkeypatch.setattr(repo, "load_terms", lambda: with_spring)

    class Ahead:
        finished = False

    monkeypatch.setattr(rough.pace, "term_clock", lambda *a, **k: Ahead())
    bundle = repo.load_bundle()
    text = _text(visit("vp").get("/committee", params={"semester": SPRING}).text)
    _, guess = rough.fill(bundle, OWN_COMMITTEE, SPRING)
    assert guess.source == "Spring 2026" and f"Rough budget ${guess.amount:,.0f}" in text and "Nothing spent yet" in text


def test_a_vp_still_cannot_reach_another_committee(visit, unset):
    refused = visit("vp").get("/committee", params={"committee": OTHER_COMMITTEE, "semester": NOW})
    assert refused.status_code == 403 and SAYS not in refused.text


def test_the_treasurer_still_sees_the_budget_as_not_set(visit, unset):
    """The figure is worked out for the committee's pages. It is not a budget, so Treasury > Budgets must not show one."""
    title = committee.committee_name(OWN_COMMITTEE)
    page = visit("treasurer").get("/treasury").text
    assert title in page and "ough budget" not in page
