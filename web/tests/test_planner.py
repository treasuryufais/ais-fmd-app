"""Planner: who gets it, that its figures are the shared scenario arithmetic, and what the address may ask for."""

from __future__ import annotations

import dataclasses
import html
import json
import re

import pytest

import data
from ais_fmd.config.categories import BUDGETED_COMMITTEE_IDS, committee_name
from ais_fmd.data import repositories as repo
from ais_fmd.domain import scenarios
from ais_fmd.domain.money import format_currency
from routes import planner as page_module

PAGE = "/planner"
NOW, SPRING = "Fall 2026", "Spring 2026"
MEMBERSHIP, CONSULTING = 5, 7


@pytest.fixture(autouse=True)
def _sample_data():
    data.backend()
    data.forget()


def _baseline(semester: str = NOW) -> scenarios.Baseline:
    bundle = repo.load_bundle()
    return scenarios.build_baseline(bundle.transactions, bundle.budgets, bundle.terms, semester)


def _suggested(semester: str = NOW) -> dict:
    bundle = repo.load_bundle()
    return scenarios.suggest_from_history(bundle.transactions, bundle.budgets, bundle.terms, semester)


def _expected(semester: str = NOW, *, percent: dict[int, int] | None = None, every: int = 100, **asked):
    """What the shared arithmetic makes of a scenario: the projection and the break-even count."""
    baseline, start = _baseline(semester), _suggested(semester)
    active = [cid for cid in BUDGETED_COMMITTEE_IDS if baseline.committee_spend.get(cid, 0.0) > 0]
    scenario = scenarios.Scenario(
        dues_rate=asked.get("rate", start["dues_rate"]), expected_members=asked.get("members", start["expected_members"]),
        committee_multipliers={cid: (percent or {}).get(cid, every) / 100 for cid in active},
        other_income_change=asked.get("income", 0.0), other_expense_change=asked.get("expenses", 0.0),
    )
    return scenarios.project(baseline, scenario), scenarios.break_even_members(baseline, scenario)


def _tiles(text: str) -> dict[str, str]:
    return dict(re.findall(r'class="metric-label">([^<]*)</span>\s*<span class="metric-value">([^<]*)<', text))


def _deltas(text: str) -> list[tuple[str, str]]:
    """Each tile's change as (tone, text), in the order Income, Expenses, Net."""
    return [(tone, re.sub(r"<span class=\"icon\"[^>]*>[^<]*</span>", "", inner))
            for tone, inner in re.findall(r'class="metric-delta ([a-z]*)">(.*?)<span class="sr">', text)]


def _table(text: str, heading: str) -> list[list[str]]:
    """A table's rows (body and foot) as text, found by the heading of its card."""
    region = text[text.index(f">{heading}</h2>"):]
    region = region[:region.index("</table>")]
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", region.split("<tbody>")[1], re.S)
    return [[html.unescape(cell) for cell in re.findall(r"<t[hd][^>]*>([^<]*)</t[hd]>", row)] for row in rows]


def _number(shown: str) -> float:
    return float(shown.replace("$", "").replace(",", ""))


def _fields(text: str) -> dict[str, str]:
    form = text[text.index('<form id="scenario"'):text.index("</form>", text.index('<form id="scenario"'))]
    return {name: value for name, value in re.findall(r'<input class="control num"[^>]* name="([^"]+)"[^>]* value="([^"]*)"', form)}


# --- Who gets the page -------------------------------------------------------------------


@pytest.mark.parametrize("person", ["treasurer", "admin", "president"])
def test_the_treasurer_and_the_president_open_it(visit, person):
    answer = visit(person).get(PAGE)
    assert answer.status_code == 200
    assert "<h1>Scenario Planner</h1>" in answer.text and "Projected outcome" in answer.text


@pytest.mark.parametrize("person", ["member", "vp"])
@pytest.mark.parametrize("address", [PAGE, PAGE + "?base=Fall+2025&rate=40"])
def test_a_member_and_a_vp_are_refused(visit, person, address):
    answer = visit(person).get(address)
    assert answer.status_code == 403
    assert "Projected outcome" not in answer.text and "metric-value" not in answer.text and "Baseline:" not in answer.text


def test_it_is_a_calculator_and_takes_no_post(visit):
    assert visit("treasurer").post(PAGE, data={"rate": "40"}).status_code == 405


# --- The page as it opens ----------------------------------------------------------------


def test_it_opens_on_the_current_term_with_the_figures_history_suggests(visit):
    baseline, start = _baseline(), _suggested()
    projection, break_even = _expected()
    answer = visit("treasurer").get(PAGE)
    assert f"<option selected>{NOW}</option>" in answer.text
    assert (f"Baseline: {format_currency(baseline.income)} in, {format_currency(baseline.expenses)} out, net "
            f"{format_currency(baseline.net)} — {baseline.dues_payers} members paid an average of "
            f"{format_currency(baseline.dues_rate)}. Membership moved {start['growth']:.2f}× against {start['reference']}.") in answer.text
    fields = _fields(answer.text)
    assert fields == {"rate": f"{start['dues_rate']:.2f}", "members": str(start["expected_members"]), "income": "0.00",
                      "all": "100", "expenses": "0.00"} | {f"c{cid}": "" for cid in BUDGETED_COMMITTEE_IDS if baseline.committee_spend.get(cid, 0) > 0}
    assert _tiles(answer.text) == {
        "Income": format_currency(projection.projected_income), "Expenses": format_currency(projection.projected_expenses),
        "Net": format_currency(projection.projected_net), "Break-even members": "—" if break_even is None else f"{break_even:,}",
    }
    assert "Start again from" not in answer.text
    assert "Projections assume next term resembles the baseline in everything not adjusted here." in answer.text


def test_each_committee_that_spent_is_listed_with_what_it_spent(visit):
    baseline = _baseline()
    answer = visit("treasurer").get(PAGE)
    for cid in BUDGETED_COMMITTEE_IDS:
        label = f"<span>{html.escape(committee_name(cid))} ({format_currency(baseline.committee_spend.get(cid, 0.0))})</span>"
        assert (label in answer.text) == (baseline.committee_spend.get(cid, 0.0) > 0)
    assert '<details class="payfold ownfold" >' in answer.text         # shut until a committee has its own figure


def test_the_term_is_chosen_in_the_address(visit):
    baseline, start = _baseline(SPRING), _suggested(SPRING)
    browser = visit("treasurer")
    answer = browser.get(PAGE, params={"base": SPRING})
    assert f"<option selected>{SPRING}</option>" in answer.text
    assert f"Baseline: {format_currency(baseline.income)} in" in answer.text and f"against {start['reference']}." in answer.text
    assert _fields(answer.text)["rate"] == f"{start['dues_rate']:.2f}"
    assert '<input type="hidden" name="base" value="Spring 2026">' in answer.text
    # A term that does not exist falls back to the current one.
    assert f"<option selected>{NOW}</option>" in browser.get(PAGE, params={"base": "Winter 1999"}).text


# --- A scenario --------------------------------------------------------------------------


def test_a_scenario_in_the_address_is_worked_out_by_the_shared_arithmetic(visit):
    asked = {"rate": 40.0, "members": 150, "income": -9000.0, "expenses": 250.0}
    projection, break_even = _expected(percent={MEMBERSHIP: 150, CONSULTING: 0}, **asked)
    answer = visit("treasurer").get(PAGE, params={"base": NOW, "rate": "40", "members": "150", "income": "-9000",
                                                  "expenses": "250", f"c{MEMBERSHIP}": "150", f"c{CONSULTING}": "0"})
    assert _tiles(answer.text) == {
        "Income": format_currency(projection.projected_income), "Expenses": format_currency(projection.projected_expenses),
        "Net": format_currency(projection.projected_net), "Break-even members": "—" if break_even is None else f"{break_even:,}",
    }
    fields = _fields(answer.text)
    assert (fields["rate"], fields["members"], fields["income"], fields["expenses"]) == ("40.00", "150", "-9000.00", "250.00")
    assert (fields[f"c{MEMBERSHIP}"], fields[f"c{CONSULTING}"]) == ("150", "0")
    assert '<details class="payfold ownfold" open>' in answer.text
    assert '<a class="btn small" href="/planner?base=Fall+2026">Start again from Fall 2026</a>' in answer.text

    lines = {row[0]: [_number(cell) for cell in row[1:]] for row in _table(answer.text, "Line by line")}
    comparison = scenarios.comparison_frame(projection)
    assert list(lines) == list(comparison["Line"])
    for record in comparison.to_dict("records"):
        before, after, change = lines[record["Line"]]
        assert (before, after) == (round(record["Baseline"], 2), round(record["Scenario"], 2))
        assert change == round(after - before, 2)                      # the change is the two figures shown, subtracted

    committees = _table(answer.text, "By committee")
    frame = scenarios.committee_frame(projection)
    assert [row[0] for row in committees] == [*frame["Committee"], "Total"]
    body = [[_number(cell) for cell in row[1:]] for row in committees[:-1]]
    assert [row[1] for row in body] == [round(v, 2) for v in frame["Scenario"]]
    assert [_number(cell) for cell in committees[-1][1:]] == [round(sum(column), 2) for column in zip(*body)]


def test_the_change_under_each_figure_says_which_way_is_good(visit):
    answer = visit("treasurer").get(PAGE, params={"rate": "150", "members": "300", "all": "150"})
    projection, _ = _expected(rate=150.0, members=300, every=150)
    assert projection.income_change > 0 and projection.expense_change > 0
    assert _deltas(answer.text) == [
        ("good", format_currency(round(projection.projected_income, 2) - round(projection.baseline.income, 2), signed=True)),
        ("bad", format_currency(round(projection.projected_expenses, 2) - round(projection.baseline.expenses, 2), signed=True)),
        ("good" if projection.net_change > 0 else "bad",
         format_currency(round(projection.projected_net, 2) - round(projection.baseline.net, 2), signed=True)),
    ]
    assert answer.text.count(">arrow_upward<") == 2 + (projection.net_change > 0)
    # Spending less is the good direction for expenses, and no change has no arrow.
    less = visit("treasurer").get(PAGE, params={"all": "50"})
    assert _deltas(less.text)[1][0] == "good"
    assert re.search(r'class="metric-delta ">\$0\.00<span class="sr">', visit("treasurer").get(PAGE).text)


def test_adjust_every_committee_moves_them_all_and_a_committees_own_figure_wins(visit):
    browser = visit("treasurer")
    halved, _ = _expected(every=50)
    answer = browser.get(PAGE, params={"all": "50"})
    assert _tiles(answer.text)["Expenses"] == format_currency(halved.projected_expenses)
    assert halved.projected_expenses < halved.baseline.expenses
    assert f'name="c{MEMBERSHIP}" type="number" min="0" max="200" step="1" value="" placeholder="50"' in answer.text

    mixed, _ = _expected(every=50, percent={MEMBERSHIP: 120})
    answer = browser.get(PAGE, params={"all": "50", f"c{MEMBERSHIP}": "120"})
    assert _tiles(answer.text)["Expenses"] == format_currency(mixed.projected_expenses)
    rows = {row[0]: row for row in _table(answer.text, "By committee")}
    assert _number(rows["Membership"][2]) == round(mixed.baseline.committee_spend[MEMBERSHIP] * 1.2, 2)
    assert _number(rows["Consulting"][2]) == round(mixed.baseline.committee_spend[CONSULTING] * 0.5, 2)


def test_a_deficit_says_how_many_members_would_close_it(visit):
    projection, break_even = _expected(rate=20.0, members=10)
    assert projection.projected_net < 0 and break_even
    answer = visit("treasurer").get(PAGE, params={"rate": "20", "members": "10"})
    assert (f'<p class="notice warn">This scenario runs a deficit of {format_currency(abs(projection.projected_net))}. '
            f"It would take {break_even:,} paying members at $20.00 to break even.</p>") in answer.text
    assert _tiles(answer.text)["Break-even members"] == f"{break_even:,}"
    # With free dues no number of members closes it, so the page does not name one.
    free, never = _expected(rate=0.0, members=10, income=-50_000.0)
    assert never is None and free.projected_net < 0
    answer = visit("treasurer").get(PAGE, params={"rate": "0", "members": "10", "income": "-50000"})
    assert f'<p class="notice warn">This scenario runs a deficit of {format_currency(abs(free.projected_net))}.</p>' in answer.text
    assert _tiles(answer.text)["Break-even members"] == "—"


def test_a_surplus_is_said_plainly(visit):
    projection, _ = _expected(rate=100.0, members=200)
    answer = visit("treasurer").get(PAGE, params={"rate": "100", "members": "200"})
    assert f'<p class="notice good">This scenario finishes with a surplus of {format_currency(projection.projected_net)}.</p>' in answer.text


@pytest.mark.parametrize("asked", [
    {"rate": "abc"}, {"rate": "-5"}, {"rate": "150.01"}, {"rate": "1e2"}, {"rate": "nan"}, {"rate": "٤٠"}, {"rate": ""},
    {"members": "301"}, {"members": "-1"}, {"members": "12.5"}, {"members": "many"},
    {"all": "205"}, {"all": "-10"}, {"all": "x"},
    {"income": "lots"}, {"income": "1000000.01"}, {"expenses": "inf"}, {"expenses": "-1e9"},
    {f"c{MEMBERSHIP}": "201"}, {f"c{MEMBERSHIP}": "half"},
    {"c3": "0"}, {"c99": "0"}, {"cabc": "0"},              # not a committee that spent: there is nothing to scale
])
def test_a_value_the_page_would_not_offer_falls_back_to_its_starting_figure(visit, asked):
    opened = _tiles(visit("treasurer").get(PAGE).text)
    answer = visit("treasurer").get(PAGE, params=asked)
    assert answer.status_code == 200 and _tiles(answer.text) == opened
    start = _suggested()
    fields = _fields(answer.text)
    assert (fields["rate"], fields["members"], fields["all"]) == (f"{start['dues_rate']:.2f}", str(start["expected_members"]), "100")
    assert fields[f"c{MEMBERSHIP}"] == ""


def test_money_may_be_typed_the_way_people_write_it(visit):
    projection, _ = _expected(rate=42.5, income=1250.0)
    answer = visit("treasurer").get(PAGE, params={"rate": "$42.50", "income": "1,250"})
    assert _tiles(answer.text)["Income"] == format_currency(projection.projected_income)


def test_the_chart_carries_the_three_headline_lines_for_both_modes(visit):
    projection, _ = _expected(rate=40.0, members=150)
    answer = visit("treasurer").get(PAGE, params={"rate": "40", "members": "150"})
    figures = re.findall(r'<script type="application/json" data-mode="(light|dark)">(.*?)</script>', answer.text, re.S)
    assert [mode for mode, _ in figures] == ["light", "dark"]
    for _, source in figures:
        figure = json.loads(source)
        assert [trace["name"] for trace in figure["data"]] == ["Baseline", "Scenario"]
        assert list(figure["data"][1]["x"]) == ["Total income", "Total expenses", "Net"]
        assert [round(v, 2) for v in figure["data"][1]["y"]] == [
            round(projection.projected_income, 2), round(projection.projected_expenses, 2), round(projection.projected_net, 2)]


def test_the_form_asks_for_the_outcome_alone_and_keeps_the_address(visit):
    answer = visit("treasurer").get(PAGE)
    assert ('<form id="scenario" method="get" action="/planner" hx-get="/planner" hx-target="#outcome" hx-select="#outcome" '
            'hx-swap="outerHTML" hx-push-url="true"') in answer.text
    assert '<div id="outcome" aria-live="polite">' in answer.text
    assert "<noscript><p class=\"formend\"><button class=\"btn primary\" type=\"submit\">Show the outcome</button></p></noscript>" in answer.text


# --- When there is nothing to project from -----------------------------------------------


def test_with_no_terms_it_says_so(visit, monkeypatch):
    bundle = repo.load_bundle()
    monkeypatch.setattr(repo, "load_bundle", lambda: type(bundle)(**{**bundle.__dict__, "terms": bundle.terms.iloc[0:0]}))
    answer = visit("treasurer").get(PAGE)
    assert answer.status_code == 200 and "No terms defined" in answer.text and "Projected outcome" not in answer.text


def test_a_term_with_no_activity_asks_for_another(visit, monkeypatch):
    quiet = dataclasses.replace(_baseline(), income=0.0, expenses=0.0, net=0.0)
    monkeypatch.setattr(scenarios, "build_baseline", lambda *a, **k: quiet)
    answer = visit("treasurer").get(PAGE, params={"base": SPRING})
    assert answer.status_code == 200
    assert f"<b>No activity recorded in {SPRING}</b>" in answer.text and "Choose a term with transactions to project from." in answer.text
    assert f"<option selected>{SPRING}</option>" in answer.text           # the picker stays, to choose another
    assert "Projected outcome" not in answer.text and 'id="scenario"' not in answer.text


def test_a_term_where_no_committee_spent_has_nothing_to_scale(visit, monkeypatch):
    real = scenarios.build_baseline
    monkeypatch.setattr(scenarios, "build_baseline", lambda *a, **k: dataclasses.replace(real(*a, **k), committee_spend={}))
    answer = visit("treasurer").get(PAGE, params={"all": "50", f"c{MEMBERSHIP}": "0"})
    assert "No committee spending in the baseline term to adjust." in answer.text
    assert 'name="all"' not in answer.text and ">By committee</h2>" not in answer.text
    baseline = _baseline()
    assert _tiles(answer.text)["Expenses"] == format_currency(baseline.expenses)      # all of it is "other expenses" now


def test_one_payer_is_a_member_not_members(visit, monkeypatch):
    real = scenarios.build_baseline
    monkeypatch.setattr(scenarios, "build_baseline", lambda *a, **k: dataclasses.replace(real(*a, **k), dues_payers=1))
    assert "— 1 member paid an average of" in visit("treasurer").get(PAGE).text


def test_a_suggestion_past_what_the_page_offers_starts_at_the_most_it_offers(visit, monkeypatch):
    monkeypatch.setattr(scenarios, "suggest_from_history", lambda *a, **k: {"dues_rate": 180.0, "expected_members": 412, "reference": None, "growth": 1.0})
    answer = visit("treasurer").get(PAGE)
    fields = _fields(answer.text)
    assert (fields["rate"], fields["members"]) == ("150.00", "300")
    assert "Membership moved" not in answer.text                           # no earlier term to compare with
