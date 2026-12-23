"""My Plan: a VP's budget for their own committee, its three saves, and who may reach any of it."""

from __future__ import annotations

import html
import re
from datetime import date, timedelta

import pandas as pd
import pytest

import app as site
import data
import identity as who
from ais_fmd.auth import Identity, Role
from ais_fmd.config.categories import PURPOSES
from ais_fmd.data import repositories as repo
from ais_fmd.data.backend import UpdateResult
from ais_fmd.domain import budgets as budget_domain
from ais_fmd.domain import committee_plan as plan
from ais_fmd.domain import vp_metrics
from ais_fmd.domain.money import format_currency
from ais_fmd.domain.terms import date_range_for_semester
from routes import my_plan as page_module

from .conftest import OTHER_COMMITTEE, OWN_COMMITTEE, session_cookie

PAGE = "/committee/plan"
LINES, FILL, REQUEST = PAGE + "/lines", PAGE + "/fill", PAGE + "/request"
VP = "membership@example.test"
NOW, NEXT, LAST_SPRING = "Fall 2026", "Spring 2027", "Spring 2026"
REASON = "Two more socials than last spring and a bigger end-of-term dinner."
EVERYONE_ELSE = ["member", "president", "treasurer", "admin"]
SHEET = '<table class="plansheet"'
POSTS = {
    LINES: {"view": "this", "purpose-0": "Merch", "amount-0": "120"},
    FILL: {"view": "this", "basis": LAST_SPRING, "use": "Meeting Food"},
    REQUEST: {"amount": "2500", "reason": REASON},
}


@pytest.fixture(autouse=True)
def _sample_data():
    data.backend()
    data.forget()


@pytest.fixture(autouse=True)
def _in_term(monkeypatch):
    """
    Which view a bare address opens on goes by the date: this semester while it runs, the next one
    once it is over. These tests are about the views themselves, so the term is held as still running;
    the tests of the opening view say which they mean.
    """
    monkeypatch.setattr(page_module, "term_over", lambda terms, semester: False)


@pytest.fixture
def fresh_sample():
    """For a test that really writes: the sample data is put back afterwards."""
    yield
    data.reseed()


def _lines(semester: str = NOW, committee: int = OWN_COMMITTEE) -> dict[str, tuple[float, str | None]]:
    data.forget()
    saved = repo.load_plan_lines((committee,), semester)
    return {r["purpose"]: (float(r["amount"]), None if pd.isna(r["note"]) else r["note"]) for r in saved.to_dict("records")}


def _requests(semester: str = NEXT, committee: int = OWN_COMMITTEE) -> list[dict]:
    data.forget()
    return repo.load_budget_requests((committee,), semester).to_dict("records")


def _nothing_stored() -> bool:
    data.forget()
    return repo.load_plan_lines(None, None).empty and repo.load_budget_requests(None, None).empty


def _spent(semester: str) -> dict[str, float]:
    bundle = repo.load_bundle()
    charges = bundle.transactions[bundle.transactions["budget_category"] == OWN_COMMITTEE]
    start, end = date_range_for_semester(bundle.terms, semester)
    by = plan.spending_by_purpose(charges, start, end)
    return dict(zip(by["Purpose"], by["Amount"].astype(float)))


def _position(semester: str) -> dict:
    bundle = repo.load_bundle()
    return vp_metrics.rollup(budget_domain.budget_vs_actual(bundle.transactions, bundle.budgets, bundle.terms, semester), ["Membership"])


def _tiles(text: str) -> dict[str, str]:
    return dict(re.findall(r'class="metric-label">([^<]*)</span><span class="metric-value">([^<]*)<', text))


def _sheet(text: str) -> list[dict]:
    """The plan form's rows as the page drew them: what is in each box, and the two filled-in figures."""
    body = re.search(r'<table class="plansheet".*?<tbody>(.*?)</tbody>', text, re.S).group(1)
    rows = []
    for row in re.findall(r"<tr>(.*?)</tr>", body, re.S):
        box = dict(re.findall(r'name="(purpose|amount|note)-\d+" value="([^"]*)"', row))
        figures = re.findall(r'<td class="num[^"]*" data-label="[^"]*">([^<]*)</td>', row)
        rows.append({"purpose": html.unescape(box["purpose"]), "amount": box["amount"], "note": html.unescape(box["note"]),
                     "figures": figures, "remove": 'checked' in row})
    return rows


def _whole(amount: float) -> str:
    return f"${amount:,.0f}"


def _switch(visit, person: str):
    """The same browser as someone else: the cookie the last answer set is dropped first."""
    visit(person).cookies.clear()
    return visit(person)


# --- Who gets the page -------------------------------------------------------------------


def test_a_vp_opens_their_own_committees_plan(visit):
    answer = visit("vp").get(PAGE)
    assert answer.status_code == 200
    assert "<b>Committee</b><br>Membership" in answer.text
    assert "Your plan is your own estimate. It doesn't move or reserve any money." in answer.text
    assert f'<a href="/committee/plan?view=this" aria-current="page">This semester · {NOW}</a>' in answer.text
    assert f'<a href="/committee/plan?view=next" >Next semester · {NEXT}</a>' in answer.text


@pytest.mark.parametrize("person", EVERYONE_ELSE)
@pytest.mark.parametrize("address", [PAGE, PAGE + "?view=next"])
def test_nobody_but_a_vp_reads_it(visit, person, address):
    answer = visit(person).get(address)
    assert answer.status_code == 403
    assert SHEET not in answer.text and "metric-value" not in answer.text


@pytest.mark.parametrize("person", EVERYONE_ELSE)
@pytest.mark.parametrize("route", sorted(POSTS))
def test_nobody_but_a_vp_saves_through_it(visit, person, route):
    assert visit(person).post(route, data=POSTS[route]).status_code == 403
    assert _nothing_stored()


@pytest.mark.parametrize("route", sorted(POSTS))
@pytest.mark.parametrize("headers", [{"Origin": "https://elsewhere.example"}, {"Sec-Fetch-Site": "cross-site"}])
def test_a_save_sent_from_another_site_is_refused(visit, route, headers):
    assert visit("vp").post(route, data=POSTS[route], headers=headers).status_code == 403
    assert _nothing_stored()


def test_a_vp_naming_another_committee_is_refused_everywhere(visit):
    browser = visit("vp")
    for address in (PAGE, PAGE + "?view=next"):
        refused = browser.get(address, params={"committee": OTHER_COMMITTEE})
        assert refused.status_code == 403 and "another committee" in refused.text
    for route, fields in POSTS.items():
        refused = browser.post(route, params={"committee": OTHER_COMMITTEE}, data=fields)
        assert refused.status_code == 403 and "another committee" in refused.text
    assert _nothing_stored()


def test_a_vp_with_no_committee_is_told_to_ask_the_treasurer(client):
    nobody = Identity("new-vp@example.test", Role.OFFICER, None)
    client.cookies.set("fmd_session", session_cookie({who.SESSION_SAMPLE: who.to_session(nobody, "sample")}))
    answer = client.get(PAGE)
    assert answer.status_code == 200
    assert "No committee assigned to your account" in answer.text and SHEET not in answer.text
    for route, fields in POSTS.items():
        assert client.post(route, data=fields).status_code == 409
    assert _nothing_stored()


def test_with_no_terms_it_says_the_treasurer_sets_them_up(visit, monkeypatch):
    bundle = repo.load_bundle()
    monkeypatch.setattr(repo, "load_bundle", lambda: type(bundle)(**{**bundle.__dict__, "terms": bundle.terms.iloc[0:0]}))
    answer = visit("vp").get(PAGE)
    assert answer.status_code == 200 and "No terms defined yet" in answer.text
    assert "The treasurer sets terms up on the Treasury page." in answer.text


# --- This semester -----------------------------------------------------------------------


def test_this_semester_projects_the_budget_from_what_is_spent(visit):
    position = _position(NOW)
    room = position["budget"] - position["spent"]
    answer = visit("vp").get(PAGE)
    assert _tiles(answer.text) == {
        "Budget": _whole(position["budget"]), "Spent so far": _whole(position["spent"]),
        "Planned events ahead": "$0", "Room for extras": _whole(room),
    }
    assert 'class="card tile tone-ok"' in answer.text
    assert f"If your 0 planned events cost what you estimated, Membership ends {NOW} having spent about {_whole(position['spent'])}, leaving <b>{_whole(room)} for extras</b>" in answer.text
    assert f'class="pbar c{OWN_COMMITTEE}"' in answer.text
    assert f'class="pbar-spent" style="width: {position["spent"] / position["budget"] * 100:.2f}%"' in answer.text
    assert "pbar-mark" not in answer.text
    assert "Spent is what the bank has reported." in answer.text
    assert f"No events planned for {NOW} yet. The planner suggests them from what Membership did before." in answer.text
    assert '<a class="btn" href="/events/plan">' in answer.text
    assert "Other spending, by category" in answer.text


def test_planned_events_ahead_count_against_the_budget_and_passed_ones_do_not(visit, monkeypatch):
    position = _position(NOW)
    ahead, passed = date.today() + timedelta(days=9), date.today() - timedelta(days=9)
    events = pd.DataFrame({
        "event_date": [str(ahead), str(passed), None], "title": ["End of Term Dinner", "Tabling day", "Something undated"],
        "estimated_cost": [900.0, 50.0, 100.0], "expected_attendance": [40, None, 12],
    })
    monkeypatch.setattr(repo, "load_planned_events", lambda own, semester: events if semester == NOW else events.iloc[0:0])
    answer = visit("vp").get(PAGE)
    tiles = _tiles(answer.text)
    assert tiles["Planned events ahead"] == "$1,000"
    assert tiles["Room for extras"] == _whole(position["budget"] - position["spent"] - 1000)
    assert "If your 2 planned events cost what you estimated" in answer.text
    assert "1 planned event(s) have passed and no longer count." in answer.text
    assert "<b>3 events planned</b>, about $1,050.00." in answer.text
    assert f'data-label="Date">{ahead:%a} {ahead:%b} {ahead.day}</td><td class="wrap" data-label="Event">End of Term Dinner</td><td class="num" data-label="People">40</td><td class="num" data-label="Est. cost">$900.00</td>' in answer.text
    # The undated one is listed last, with no date and no head count shown as a number it isn't.
    assert answer.text.index("Something undated") > answer.text.index("End of Term Dinner") > answer.text.index("Tabling day")


def test_events_that_cost_more_than_the_budget_are_called_out(visit, monkeypatch):
    position = _position(NOW)
    events = pd.DataFrame({"event_date": [str(date.today() + timedelta(days=3))], "title": ["Formal"],
                           "estimated_cost": [9000.0], "expected_attendance": [80]})
    monkeypatch.setattr(repo, "load_planned_events", lambda own, semester: events)
    answer = visit("vp").get(PAGE)
    over = position["spent"] + 9000 - position["budget"]
    assert _tiles(answer.text)["Over the budget"] == _whole(over)
    assert 'class="card tile tone-over"' in answer.text and 'class="pbar-mark"' in answer.text
    assert f"What&#39;s been spent plus your 1 planned event comes to {_whole(position['spent'] + 9000)}, {_whole(over)} over Membership&#39;s budget." in answer.text
    assert "for extras</b>" not in answer.text


def test_with_no_budget_there_is_nothing_to_project_against(visit, monkeypatch):
    monkeypatch.setattr(page_module, "_position", lambda s, semester: {"budget": 0.0, "spent": 310.0})
    answer = visit("vp").get(PAGE)
    assert _tiles(answer.text)["Budget"] == "$0" and _tiles(answer.text)["Room for extras"] == "—"
    assert f"Membership has no budget for {NOW}, so there&#39;s nothing to project against." in answer.text
    assert "pbar-track" not in answer.text


def test_the_sheet_lists_every_category_with_spending_and_three_empty_rows(visit):
    spent = _spent(NOW)
    answer = visit("vp").get(PAGE)
    rows = _sheet(answer.text)
    assert [r["purpose"] for r in rows] == [*spent, "", "", ""]
    for row in rows[: len(spent)]:
        assert row["amount"] == "0.00"
        assert row["figures"] == [format_currency(spent[row["purpose"]]), format_currency(-spent[row["purpose"]])]
    assert [r["amount"] for r in rows[len(spent):]] == ["", "", ""]
    assert f'<th scope="row">Total</th><td class="num" data-label="Planned">$0.00</td><td class="num" data-label="Spent">{format_currency(sum(spent.values()))}</td>' in answer.text
    for purpose in PURPOSES:
        assert f'<option value="{html.escape(purpose)}"></option>' in answer.text
    assert "Nothing planned yet." in answer.text         # the donut, drawn empty
    assert "category plan" not in answer.text


def test_a_site_that_cannot_store_plans_or_events_says_so(visit, monkeypatch):
    def missing(*_a, **_k):
        raise RuntimeError("no such table")

    browser = visit("vp")
    monkeypatch.setattr(repo, "load_planned_events", missing)
    no_events = browser.get(PAGE)
    assert "Event plans can't be saved on this site yet." in no_events.text
    assert "Other spending, by category" not in no_events.text and SHEET in no_events.text
    monkeypatch.setattr(repo, "load_plan_lines", missing)
    for address in (PAGE, PAGE + "?view=next"):
        nothing = browser.get(address)
        assert nothing.status_code == 200
        assert "Plans can&#39;t be saved on this site yet." in nothing.text and SHEET not in nothing.text
    assert browser.post(FILL, data=POSTS[FILL]).status_code == 409


# --- Saving the plan ---------------------------------------------------------------------


def _rows(*rows: tuple, **more: str) -> dict[str, str]:
    """Form fields for rows of (category, planned, note, remove)."""
    fields = {"view": "this"} | more
    for at, row in enumerate(rows):
        purpose, amount, note, remove = (*row, "", "", "")[:4]
        fields |= {f"purpose-{at}": purpose, f"amount-{at}": amount, f"note-{at}": note}
        if remove:
            fields[f"remove-{at}"] = "1"
    return fields


def test_a_plan_is_saved_for_this_semester_and_read_back(visit, fresh_sample):
    spent = _spent(NOW)
    audit_before = len(repo.load_audit(5000))
    browser = visit("vp")
    answer = browser.post(LINES, data=_rows(
        ("Social Events", "1,400", "Two socials and the dinner"), ("meeting  food", "$1200.50"),
        ("Formal", "0.00"), ("Tabling supplies", "75"), ("", ""),
    ))
    assert (answer.status_code, answer.headers["location"]) == (303, "/committee/plan?view=this#plan")
    assert _lines() == {"Social Events": (1400.0, "Two socials and the dinner"), "Meeting Food": (1200.5, None),
                        "Tabling supplies": (75.0, None)}
    assert _lines(NEXT) == {}
    log = repo.load_audit(5000)
    assert len(log) == audit_before + 1
    entry = log[log["action"] == "plan"].iloc[0]
    assert (entry["actor"], entry["field"], entry["new_value"]) == (VP, f"committee {OWN_COMMITTEE} / {NOW}", "3 line(s)")

    after = browser.get(answer.headers["location"])
    assert f"Saved 3 categories ($2,675.50) for {NOW}." in after.text
    rows = {r["purpose"]: r for r in _sheet(after.text)}
    assert rows["Social Events"]["amount"] == "1400.00" and rows["Social Events"]["note"] == "Two socials and the dinner"
    assert rows["Social Events"]["figures"] == [format_currency(spent["Social Events"]), format_currency(1400 - spent["Social Events"])]
    assert rows["Tabling supplies"]["figures"] == ["$0.00", "$75.00"]
    assert "Formal" not in rows and set(spent) <= set(rows)    # a category money went to is always listed
    assert "Bank charges are only ever tagged with the listed categories" in after.text
    assert '<option value="Tabling supplies"></option>' in after.text
    position = _position(NOW)
    assert f"The category plan fits, with {format_currency(position['budget'] - 2675.5)} of the budget not given to a category." in after.text


def test_a_plan_bigger_than_the_budget_is_called_out(visit, fresh_sample):
    position = _position(NOW)
    browser = visit("vp")
    browser.post(LINES, data=_rows(("Social Events", f"{position['budget'] + 250:.2f}")))
    assert f"The category plan is $250.00 more than Membership&#39;s budget. Trim it, or talk to the treasurer." in browser.get(PAGE).text
    browser.post(LINES, data=_rows(("Social Events", f"{position['budget'] - 100:.2f}")))
    assert "Tight: $100.00 of the budget is left unplanned by category." in browser.get(PAGE).text


def test_next_semesters_plan_is_saved_apart_and_the_slider_is_kept(visit, fresh_sample):
    answer = visit("vp").post(LINES, data=_rows(("Merch", "300"), view="next", scale="120"))
    assert (answer.status_code, answer.headers["location"]) == (303, "/committee/plan?view=next&scale=120#plan")
    assert _lines(NEXT) == {"Merch": (300.0, None)} and _lines(NOW) == {}
    page = visit("vp").get(answer.headers["location"])
    assert f"Saved 1 category ($300.00) for {NEXT}." in page.text and "Planned so far: $300.00." in page.text


def test_the_semester_a_save_goes_to_is_never_read_from_the_form(visit, fresh_sample):
    answer = visit("vp").post(LINES, data=_rows(("Merch", "300"), semester="Fall 2024", view="Fall 2024", committee=str(OTHER_COMMITTEE)))
    assert answer.status_code == 303
    assert _lines(NOW) == {"Merch": (300.0, None)}
    assert _lines("Fall 2024") == {} and _lines(NOW, OTHER_COMMITTEE) == {}


def test_removing_clearing_or_zeroing_a_row_drops_it(visit, fresh_sample):
    browser = visit("vp")
    browser.post(LINES, data=_rows(("Merch", "300"), ("Formal", "900"), ("Marketing", "40"), ("Misc.", "15")))
    assert set(_lines()) == {"Merch", "Formal", "Marketing", "Misc."}
    answer = browser.post(LINES, data=_rows(("Merch", "300", "", "1"), ("Formal", ""), ("Marketing", "0"), ("Misc.", "15")))
    assert answer.status_code == 303 and _lines() == {"Misc.": (15.0, None)}
    emptied = browser.post(LINES, data=_rows(("Misc.", "15", "", "1")))
    assert emptied.status_code == 303 and _lines() == {}
    assert f"Saved 0 categories ($0.00) for {NOW}." in browser.get(PAGE).text


@pytest.mark.parametrize("rows, says", [
    ((("Merch", "lots"),), "Merch: enter the planned amount as a number, such as 150 or 150.00."),
    ((("Merch", "-20"),), "Merch: enter the planned amount as a number"),
    ((("Merch", "12.345"),), "Merch: enter the planned amount as a number"),
    ((("Merch", "1e3"),), "Merch: enter the planned amount as a number"),
    ((("Merch", "nan"),), "Merch: enter the planned amount as a number"),
    ((("Merch", "٣٠٠"),), "Merch: enter the planned amount as a number"),
    ((("", "abc"),), "Row 2: enter the planned amount as a number"),
    ((("Merch", "100000.01"),), "Merch: that amount looks too large."),
    ((("Merch", "100"), ("merch", "50")), "Merch is listed twice. Put it on one line."),
    ((("Formal", ""), ("Merch", "0"), ("", "40")), "Row 4: pick a category."),
    ((("x" * 41, "40"),), "Row 2: keep the category name under 40 characters."),
])
def test_a_plan_that_will_not_do_is_refused_whole_and_kept_as_typed(visit, rows, says):
    answer = visit("vp").post(LINES, data=_rows(("Social Events", "500", "kept"), *rows))
    assert answer.status_code == 422
    assert "Not saved" in answer.text and html.escape(says) in answer.text
    assert _nothing_stored()
    drawn = _sheet(answer.text)
    assert (drawn[0]["purpose"], drawn[0]["amount"], drawn[0]["note"]) == ("Social Events", "500", "kept")
    assert [(r["purpose"], r["amount"]) for r in drawn[1:]] == [(" ".join(p.split()), a) for p, a, *_ in rows]


def test_a_refused_row_ticked_remove_stays_ticked(visit):
    answer = visit("vp").post(LINES, data=_rows(("Merch", "300", "", "1"), ("Formal", "many")))
    assert answer.status_code == 422
    assert [r["remove"] for r in _sheet(answer.text)] == [True, False]


def test_a_form_with_too_many_rows_or_fields_is_refused(visit):
    browser = visit("vp")
    many = _rows(*[(f"Thing {n}", "5") for n in range(page_module.MOST_ROWS + 1)])
    assert browser.post(LINES, data=many).status_code == 400
    assert browser.post(REQUEST, data=POSTS[REQUEST] | {f"extra{n}": "x" for n in range(9)}).status_code == 400
    assert _nothing_stored()


def test_with_the_route_naming_another_committee_the_backend_still_refuses(visit, monkeypatch):
    monkeypatch.setattr(page_module, "_target", lambda identity: OTHER_COMMITTEE)
    browser = visit("vp")
    plan_answer = browser.post(LINES, data=POSTS[LINES])
    assert plan_answer.status_code == 403 and "You can only plan for your own committee." in plan_answer.text
    fill_answer = browser.post(FILL, data=POSTS[FILL])
    assert fill_answer.status_code == 403 and "You can only plan for your own committee." in fill_answer.text
    request_answer = browser.post(REQUEST, data=POSTS[REQUEST])
    assert request_answer.status_code == 403 and "You can only send a request for your own committee." in request_answer.text
    assert _nothing_stored()


@pytest.mark.parametrize("route", sorted(POSTS))
def test_with_the_page_gate_gone_the_data_layer_still_refuses_the_president(visit, monkeypatch, route):
    # The President's own line may have spent nothing last spring; the fill needs something to copy.
    monkeypatch.setattr(page_module, "_spent_in", lambda s, semester: pd.DataFrame({"Purpose": ["Meeting Food"], "Amount": [61.0]}))
    site.app.dependency_overrides[page_module._gate] = who.current
    try:
        answer = visit("president").post(route, data=POSTS[route])
    finally:
        site.app.dependency_overrides.pop(page_module._gate, None)
    assert answer.status_code == 403 and "read-only access, so nothing was changed" in answer.text
    assert _nothing_stored()


def test_a_plan_that_fails_to_save_says_so_and_keeps_what_was_typed(visit, monkeypatch):
    monkeypatch.setattr(repo, "replace_plan_lines", lambda *a, **k: UpdateResult(error="The database did not answer."))
    answer = visit("vp").post(LINES, data=_rows(("Merch", "300", "hoodies")))
    assert answer.status_code == 502 and "The database did not answer." in answer.text
    assert (_sheet(answer.text)[0]["purpose"], _sheet(answer.text)[0]["note"]) == ("Merch", "hoodies")


# --- Filling in from past spending -------------------------------------------------------


def test_it_offers_last_semester_and_the_same_season_last_year(visit):
    browser = visit("vp")
    this = browser.get(PAGE)
    assert '<details class="payfold fillbox" id="fill" >' in this.text
    assert f">Last semester ({LAST_SPRING})</a>" in this.text and ">Last Fall (Fall 2025)</a>" in this.text
    coming = browser.get(PAGE, params={"view": "next"})
    assert f">Last semester ({NOW})</a>" in coming.text and f">Last Spring ({LAST_SPRING})</a>" in coming.text


def test_choosing_a_semester_shows_what_each_category_would_be_set_to(visit):
    spent = _spent("Fall 2025")
    answer = visit("vp").get(PAGE, params={"basis": "Fall 2025"})
    assert '<details class="payfold fillbox" id="fill" open>' in answer.text
    assert "What Membership spent in Fall 2025, by category, rounded up to $5." in answer.text
    for category, amount in spent.items():
        assert (f'name="use" value="{html.escape(category)}" checked aria-label="Use {html.escape(category)}"></td>\n'
                f'          <td data-label="Category">{html.escape(category)}</td>\n'
                f'          <td class="num" data-label="Spent then">{format_currency(amount)}</td>\n'
                f'          <td class="num" data-label="Plan">{format_currency(plan.round_up(amount))}</td>') in answer.text
    assert f'<td class="num" data-label="Plan">{format_currency(sum(plan.round_up(a) for a in spent.values()))}</td></tr></tfoot>' in answer.text
    # A semester that is not one of the two on offer shows the first of them.
    other = visit("vp").get(PAGE, params={"basis": "Fall 2024"})
    assert f"What Membership spent in {LAST_SPRING}, by category" in other.text


def test_filling_in_sets_those_amounts_and_keeps_the_rest_of_the_plan(visit, fresh_sample):
    spent = _spent(LAST_SPRING)
    browser = visit("vp")
    browser.post(LINES, data=_rows(("Merch", "300", "hoodies"), ("Meeting Food", "10", "keep this note")))
    answer = browser.post(FILL, data={"view": "this", "basis": LAST_SPRING, "use": list(spent)})
    assert (answer.status_code, answer.headers["location"]) == (303, "/committee/plan?view=this#plan")
    assert _lines() == {"Merch": (300.0, "hoodies")} | {c: (plan.round_up(a), "keep this note" if c == "Meeting Food" else None)
                                                         for c, a in spent.items()}
    assert f"Filled in all categories from {LAST_SPRING}. Change any you like." in browser.get(PAGE).text


@pytest.mark.parametrize("count", [1, 2])
def test_filling_in_only_the_ticked_categories(visit, fresh_sample, count):
    spent = _spent(LAST_SPRING)
    ticked = ["Meeting Food", *[c for c in spent if c != "Meeting Food"]][:count]
    what = "all categories" if count == len(spent) else "Meeting Food" if count == 1 else "2 categories"
    browser = visit("vp")
    answer = browser.post(FILL, data={"view": "next", "scale": "85", "basis": LAST_SPRING, "use": [*ticked, "Not a category"]})
    assert (answer.status_code, answer.headers["location"]) == (303, "/committee/plan?view=next&scale=85#plan")
    assert _lines(NEXT) == {c: (plan.round_up(spent[c]), None) for c in ticked} and _lines(NOW) == {}
    assert f"Filled in {what} from {LAST_SPRING}." in browser.get(answer.headers["location"]).text


@pytest.mark.parametrize("fields, says", [
    ({"basis": LAST_SPRING}, "Tick at least one category to fill in."),
    ({"basis": LAST_SPRING, "use": "Not a category"}, "Tick at least one category to fill in."),
    ({"basis": "Fall 2024", "use": "Meeting Food"}, "Choose which semester to copy from."),
    ({"use": "Meeting Food"}, "Choose which semester to copy from."),
])
def test_a_fill_that_will_not_do_is_refused(visit, fields, says):
    answer = visit("vp").post(FILL, data={"view": "this"} | fields)
    assert answer.status_code == 422 and says in answer.text
    assert '<details class="payfold fillbox" id="fill" open>' in answer.text
    assert _nothing_stored()


def test_a_semester_with_no_spending_has_nothing_to_copy(visit, monkeypatch):
    monkeypatch.setattr(page_module, "_spent_in", lambda s, semester: pd.DataFrame(columns=["Purpose", "Amount"]))
    browser = visit("vp")
    page = browser.get(PAGE, params={"basis": LAST_SPRING})
    assert f"Membership has no spending recorded in {LAST_SPRING}, so there&#39;s nothing to copy." in page.text
    assert 'action="/committee/plan/fill"' not in page.text
    assert browser.post(FILL, data=POSTS[FILL]).status_code == 422 and _nothing_stored()


# --- Next semester -----------------------------------------------------------------------


def _typical() -> dict:
    spent = [_position(name)["spent"] for name in ("Spring 2025", LAST_SPRING)]
    return {"low": min(spent), "high": max(spent), "typical": round(sum(spent) / 2, 2)}


def test_next_semester_starts_from_what_the_same_season_cost_before(visit):
    figures, spent = _typical(), _spent(LAST_SPRING)
    answer = visit("vp").get(PAGE, params={"view": "next"})
    assert "What past Spring terms cost" in answer.text
    for name in ("Spring 2025", LAST_SPRING):
        position = _position(name)
        assert (f'<td data-label="Term">{name}</td><td class="num" data-label="Budget">{format_currency(position["budget"])}</td>'
                f'<td class="num" data-label="Spent">{format_currency(position["spent"])}</td>') in answer.text
    assert (f"A typical Spring cost {format_currency(figures['typical'])} (lowest {format_currency(figures['low'])}, "
            f"highest {format_currency(figures['high'])}, across 2 term(s)).") in answer.text
    assert f"Rough estimate of what {NEXT} will cost: {format_currency(figures['typical'])}." in answer.text
    assert 'type="range" name="scale" min="50" max="200" step="5" value="100"' in answer.text
    assert f"Plan for {NEXT}" in answer.text and '<th scope="col" class="num">Last Spring</th>' in answer.text
    assert 'data-label="Left"' not in answer.text
    rows = _sheet(answer.text)
    assert [(r["purpose"], r["figures"]) for r in rows[: len(spent)]] == [(c, [format_currency(a)]) for c, a in spent.items()]
    assert "Planned so far" not in answer.text
    assert f"{plan.default_request(0.0, figures['typical']):.2f}" in re.search(r'name="amount" value="([^"]*)"', answer.text).group(1)
    assert ">Send to the treasurer</button>" in answer.text


@pytest.mark.parametrize("asked, used", [("150", 150), ("50", 50), ("200", 200), ("151", 100), ("45", 100), ("205", 100), ("abc", 100), ("1e2", 100), ("", 100)])
def test_the_slider_scales_the_estimate_and_takes_only_its_own_steps(visit, asked, used):
    estimate = plan.scaled_estimate(_typical()["typical"], used)
    answer = visit("vp").get(PAGE, params={"view": "next", "scale": asked})
    assert f"Rough estimate of what {NEXT} will cost: {format_currency(estimate)}." in answer.text
    assert f'step="5" value="{used}"' in answer.text and f"<output>{used}%</output>" in answer.text


def test_events_planned_for_next_semester_are_set_against_the_estimate(visit, monkeypatch):
    estimate = _typical()["typical"]
    events = pd.DataFrame({"event_date": ["2027-02-03"], "title": ["Welcome Back Social"], "estimated_cost": [400.0], "expected_attendance": [60]})
    monkeypatch.setattr(repo, "load_planned_events", lambda own, semester: events if semester == NEXT else events.iloc[0:0])
    answer = visit("vp").get(PAGE, params={"view": "next"})
    assert (f"<b>1 event planned</b>, about $400.00, leaving {format_currency(estimate - 400)} of the rough "
            f"{format_currency(estimate)} estimate for extras.") in answer.text
    assert 'data-label="Date">Wed Feb 3</td>' in answer.text


def test_with_no_earlier_term_of_that_season_there_is_no_suggestion(visit, monkeypatch):
    monkeypatch.setattr(page_module, "_season_history", lambda s: pd.DataFrame(columns=["Term", "Budget", "Spent"]))
    answer = visit("vp").get(PAGE, params={"view": "next"})
    assert "No earlier Spring term to go on, so there's no suggestion." in answer.text
    assert 'type="range"' not in answer.text
    assert '<th scope="col" class="num">Last time</th>' in answer.text
    assert 'name="amount" value="0.00"' in answer.text


def test_a_semester_not_named_like_one_has_no_next(visit, monkeypatch):
    monkeypatch.setattr(plan, "next_semester_name", lambda name: None)
    browser = visit("vp")
    answer = browser.get(PAGE, params={"view": "next"})
    assert answer.status_code == 200 and "Can't tell which semester comes next" in answer.text
    assert browser.post(REQUEST, data=POSTS[REQUEST]).status_code == 409
    assert browser.post(LINES, data=POSTS[LINES] | {"view": "next"}).status_code == 409
    assert _nothing_stored()


# --- The budget request ------------------------------------------------------------------


def test_a_budget_request_is_stored_and_can_be_updated(visit, fresh_sample):
    audit_before = len(repo.load_audit(5000))
    browser = visit("vp")
    answer = browser.post(REQUEST, data={"amount": "$4,400", "reason": f"  {REASON}  ", "scale": "120"})
    assert (answer.status_code, answer.headers["location"]) == (303, "/committee/plan?view=next&scale=120#request")
    stored = _requests()
    assert len(stored) == 1
    assert (float(stored[0]["amount"]), stored[0]["reason"], stored[0]["requested_by"]) == (4400.0, REASON, VP)
    log = repo.load_audit(5000)
    assert len(log) == audit_before + 1
    entry = log[log["action"] == "budget request"].iloc[0]
    assert (entry["actor"], entry["field"]) == (VP, f"committee {OWN_COMMITTEE} / {NEXT}")

    page = browser.get(answer.headers["location"])
    assert f"Budget request for {NEXT} sent to the treasurer." in page.text
    assert f"for $4,400.00: {html.escape(REASON)}" in page.text
    assert 'name="amount" value="4400.00"' in page.text and f">{html.escape(REASON)}</textarea>" in page.text
    assert ">Update request</button>" in page.text

    again = browser.post(REQUEST, data={"amount": "5000.50", "reason": "The formal moved to spring, so it now sits in this term."})
    assert again.status_code == 303
    stored = _requests()
    assert len(stored) == 1 and float(stored[0]["amount"]) == 5000.5 and stored[0]["reason"].startswith("The formal moved")
    assert _requests(NOW) == [] and _lines(NEXT) == {}


@pytest.mark.parametrize("amount, reason, says", [
    ("", REASON, "Ask for an amount above $0."),
    ("0", REASON, "Ask for an amount above $0."),
    ("plenty", REASON, "Enter the amount as a number, such as 2500 or 2500.00."),
    ("-50", REASON, "Enter the amount as a number"),
    ("1e4", REASON, "Enter the amount as a number"),
    ("100000.01", REASON, "That amount looks too large."),
    ("2500", "socials", "Say in a sentence what the money is for."),
    ("2500", "   ", "Say in a sentence what the money is for."),
    ("2500", "x" * 501, "Keep the reason under 500 characters."),
])
def test_a_request_that_will_not_do_is_refused_and_kept(visit, amount, reason, says):
    answer = visit("vp").post(REQUEST, data={"amount": amount, "reason": reason, "scale": "150"})
    assert answer.status_code == 422
    assert "Not saved" in answer.text and html.escape(says) in answer.text
    assert f'name="amount" value="{amount}"' in answer.text and f">{reason.strip()}</textarea>" in answer.text
    assert 'name="scale" value="150"' in answer.text        # the page comes back on the same estimate
    assert _nothing_stored()


def test_a_site_that_cannot_store_requests_says_so(visit, monkeypatch):
    def missing(*_a, **_k):
        raise RuntimeError("no such table")

    monkeypatch.setattr(repo, "load_budget_requests", missing)
    browser = visit("vp")
    page = browser.get(PAGE, params={"view": "next"})
    assert "Budget requests can't be sent from this site yet." in page.text and 'action="/committee/plan/request"' not in page.text
    answer = browser.post(REQUEST, data=POSTS[REQUEST])
    assert answer.status_code == 409


def test_a_request_that_fails_to_send_says_so(visit, monkeypatch):
    monkeypatch.setattr(repo, "save_budget_request", lambda *a, **k: UpdateResult(error="The database did not answer."))
    answer = visit("vp").post(REQUEST, data=POSTS[REQUEST])
    assert answer.status_code == 502 and "The database did not answer." in answer.text
    assert f">{html.escape(REASON)}</textarea>" in answer.text


def test_the_charges_banner_leads_to_events_charges(visit, monkeypatch):
    monkeypatch.setattr(page_module, "nudge", lambda identity, committee, transactions: {
        "lead": "2 charges need you.", "rest": "The app matched them to an event; confirm or correct the match ($80.00).", "href": "/events/charges"})
    answer = visit("vp").get(PAGE)
    assert "<b>2 charges need you.</b>" in answer.text and 'href="/events/charges"' in answer.text


# --- Which view the page opens on --------------------------------------------------------------


def test_once_the_term_is_over_the_page_opens_on_next_semester(visit, monkeypatch):
    """Between terms the plan to work on is the next semester's. This semester stays one click away."""
    asked = []
    monkeypatch.setattr(page_module, "term_over", lambda terms, semester: asked.append(semester) or True)
    opened = visit("vp").get(PAGE)
    assert opened.status_code == 200 and asked == [NOW]
    assert f'<a href="/committee/plan?view=this" >This semester · {NOW}</a>' in opened.text
    assert f'<a href="/committee/plan?view=next" aria-current="page">Next semester · {NEXT}</a>' in opened.text
    assert opened.text == visit("vp").get(PAGE + "?view=next").text, "the same page as asking for it by name"
    # Asked for by name, this semester still opens, and so does anything that is not a view at all.
    this = visit("vp").get(PAGE + "?view=this").text
    assert f'<a href="/committee/plan?view=this" aria-current="page">This semester · {NOW}</a>' in this
    assert visit("vp").get(PAGE + "?view=nonsense").text == opened.text


def test_while_the_term_runs_the_page_opens_on_it(visit):
    opened = visit("vp").get(PAGE).text
    assert f'<a href="/committee/plan?view=this" aria-current="page">This semester · {NOW}</a>' in opened
    assert opened == visit("vp").get(PAGE + "?view=this").text


def test_the_term_is_over_the_day_after_its_last_day(monkeypatch):
    from routes import committee

    terms = repo.load_bundle().terms
    start, end = date_range_for_semester(terms, NOW)
    real = committee.pace.term_clock
    for day, over in ((pd.Timestamp(end) - pd.Timedelta(days=3), False), (pd.Timestamp(end) + pd.Timedelta(days=1), True)):
        monkeypatch.setattr(committee.pace, "term_clock", lambda t, s, day=day: real(t, s, as_of=day))
        assert committee.term_over(terms, NOW) is over, day
    assert committee.term_over(terms, None) is False and committee.term_over(terms, "Spring 2099") is False
