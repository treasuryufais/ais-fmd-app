"""My Plan: a VP's planned events against their budget, as a calendar and as a spreadsheet, and who may reach any of it."""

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
from ais_fmd.data import repositories as repo
from ais_fmd.data.backend import UpdateResult
from ais_fmd.domain import budgets as budget_domain
from ais_fmd.domain import committee_plan as plan
from ais_fmd.domain import event_ideas, plan_costs, vp_metrics
from ais_fmd.domain.money import format_currency
from ais_fmd.domain.terms import date_range_for_semester
from routes import my_plan as page_module

from .conftest import OTHER_COMMITTEE, OWN_COMMITTEE, session_cookie, uploaded

PAGE = "/committee/plan"
SAVE = PAGE + "/sheet"
VP = "membership@example.test"
NOW, NEXT, LAST_SPRING = "Fall 2026", "Spring 2027", "Spring 2026"
EVERYONE_ELSE = ["member", "president", "treasurer", "admin"]
SHEET = '<table class="plansheet"'
NEXT_SHEET = PAGE + "?view=next"
CELLS = ("title", "day", "people", "cost", "note")
ONE = {"view": "next", "title-0": "Bowling Night", "day-0": "2027-02-12", "cost-0": "320"}


def _wipe() -> None:
    """A reseed leaves the planned events alone, so the tests empty the table themselves."""
    with data.backend()._connect() as connection:  # noqa: SLF001 - there is no shared call that empties it
        connection.execute("DELETE FROM planned_events")
        connection.commit()
    data.forget()


@pytest.fixture(autouse=True)
def _sample_data():
    data.backend()
    _wipe()
    yield
    _wipe()


@pytest.fixture(autouse=True)
def _in_term(monkeypatch):
    """
    Which view a bare address opens on goes by the date: this semester while it runs, the next one
    once it is over. These tests are about the views themselves, so the term is held as still running;
    the tests of the opening view say which they mean.
    """
    monkeypatch.setattr(page_module, "term_over", lambda terms, semester: False)


def _plan(semester: str = NEXT, committee: int = OWN_COMMITTEE) -> list[dict]:
    data.forget()
    frame = repo.load_planned_events((committee,), semester)
    return [] if frame.empty else frame.sort_values(["event_date", "planned_event_id"]).to_dict("records")


def _nothing_stored() -> bool:
    data.forget()
    return all(not _plan(semester, committee) for semester in (NOW, NEXT) for committee in (OWN_COMMITTEE, OTHER_COMMITTEE))


def _planned(title: str, day: str | None, cost: float, committee: int = OWN_COMMITTEE, semester: str = NEXT, **more) -> int:
    result, planned_id = repo.save_planned_event(
        committee, semester, {"title": title, "event_date": day, "estimated_cost": cost, "source": "manual"} | more, (committee,), "tests")
    assert not result.error
    data.forget()
    return int(planned_id)


def _position(semester: str) -> dict:
    bundle = repo.load_bundle()
    return vp_metrics.rollup(budget_domain.budget_vs_actual(bundle.transactions, bundle.budgets, bundle.terms, semester), ["Membership"])


def _whole(amount: float) -> str:
    return f"${amount:,.0f}"


def _money(text: str) -> dict[str, str]:
    """The card's figures by name."""
    card = text.split("plan-money", 1)[1].split("</section>")[0]
    left = re.search(r'metric-label">([^<]*)</span><span class="budgetleft-value[^"]*">([^<]*)<', card)
    figures = re.findall(r"<dt>(?:<i[^>]*></i>)?([^<]*?)\s*(?:<details.*?</details>)?</dt><dd>([^<]*)</dd>", card, re.S)
    return {left.group(1): left.group(2)} | dict(figures)


def _sheet(text: str) -> tuple[str, list[dict]]:
    """The spreadsheet as it was drawn: its fingerprint, and what is in each row's cells."""
    form = text[text.index('id="sheet"'):].split("</form>")[0]
    rows = []
    for row in re.findall(r"<tr>\s*(<td.*?)</tr>", form.split("<tbody>")[1].split("</tbody>")[0], re.S):
        cells = {}
        for box in re.findall(r"<input[^>]*>", row):
            name = re.search(r'name="(\w+)-\d+"', box).group(1)
            value = re.search(r' value="([^"]*)"', box).group(1)
            cells[name] = "checked" in box if name == "remove" else html.unescape(value)
        rows.append(cells)
    return re.search(r'name="seen" value="(\w+)"', form).group(1), rows


def _save(browser, change=lambda rows: None, address: str = NEXT_SHEET, view: str = "next", **more):
    """Open the spreadsheet, let `change` type into its rows, and send it as the page would."""
    seen, rows = _sheet(browser.get(address).text)
    change(rows)
    fields = {"view": view, "seen": seen}
    for at, row in enumerate(rows):
        fields |= {f"{name}-{at}": value for name, value in row.items() if name != "remove"}
        if row.get("remove"):
            fields[f"remove-{at}"] = "1"
    return browser.post(SAVE, data=fields | more)


def _type(*new: dict):
    """Type these into the rows that are empty."""
    def change(rows: list[dict]) -> None:
        empty = [r for r in rows if not r["id"] and not r["title"]]
        for row, cells in zip(empty, new, strict=False):
            row.update(cells)
    return change


# --- Who gets the page -------------------------------------------------------------------


@pytest.mark.parametrize("show", ["", "calendar", "sheet"])
def test_a_vp_opens_their_own_committees_plan(visit, show):
    """One spreadsheet, whatever an old address asks for: the calendar is the planner, in the tab beside it."""
    answer = visit("vp").get(PAGE, params={"show": show})
    assert answer.status_code == 200
    assert "<b>Committee</b><br>Membership" in answer.text
    assert "Your plan is your own estimate. It doesn't move or reserve any money." in answer.text
    assert f'<a href="/committee/plan?view=this" aria-current="page">This semester · {NOW}</a>' in answer.text
    assert f'<a href="/committee/plan?view=next" >Next semester · {NEXT}</a>' in answer.text
    assert SHEET in answer.text and 'class="pc-grid"' not in answer.text
    tabs = answer.text.split('class="subtabs"')[1].split("</nav>")[0]
    assert re.findall(r'href="([^"]+)"[^>]*>([^<]+)<', tabs) == [("/events/plan", "Planner"), ("/committee/plan", "Spreadsheet")]
    assert re.search(r'aria-current="page">([^<]+)<', tabs).group(1) == "Spreadsheet"
    planner = visit("vp").get("/events/plan")
    assert planner.status_code == 200 and "<h1>My Plan</h1>" in planner.text and 'href="/committee/plan"' in planner.text


@pytest.mark.parametrize("person", EVERYONE_ELSE)
@pytest.mark.parametrize("address", [PAGE, PAGE + "?view=next", NEXT_SHEET])
def test_nobody_but_a_vp_reads_it(visit, person, address):
    answer = visit(person).get(address)
    assert answer.status_code == 403
    assert SHEET not in answer.text and "plan-money" not in answer.text


@pytest.mark.parametrize("person", EVERYONE_ELSE)
def test_nobody_but_a_vp_saves_through_it(visit, person):
    assert visit(person).post(SAVE, data=ONE).status_code == 403
    assert _nothing_stored()


@pytest.mark.parametrize("headers", [{"Origin": "https://elsewhere.example"}, {"Sec-Fetch-Site": "cross-site"}])
def test_a_save_sent_from_another_site_is_refused(visit, headers):
    assert visit("vp").post(SAVE, data=ONE, headers=headers).status_code == 403
    assert _nothing_stored()


def test_a_vp_naming_another_committee_is_refused_everywhere(visit):
    browser = visit("vp")
    for address in (PAGE, NEXT_SHEET):
        refused = browser.get(address + ("&" if "?" in address else "?") + f"committee={OTHER_COMMITTEE}")
        assert refused.status_code == 403 and "another committee" in refused.text
    refused = browser.post(SAVE, params={"committee": OTHER_COMMITTEE}, data=ONE)
    assert refused.status_code == 403 and "another committee" in refused.text
    assert _nothing_stored()


def test_a_vp_with_no_committee_is_told_to_ask_the_treasurer(client):
    nobody = Identity("new-vp@example.test", Role.OFFICER, None)
    client.cookies.set("fmd_session", session_cookie({who.SESSION_SAMPLE: who.to_session(nobody, "sample")}))
    answer = client.get(PAGE)
    assert answer.status_code == 200
    assert "No committee assigned to your account" in answer.text and SHEET not in answer.text
    assert client.post(SAVE, data=ONE).status_code == 409
    assert _nothing_stored()


def test_with_no_terms_it_says_the_treasurer_sets_them_up(visit, monkeypatch):
    bundle = repo.load_bundle()
    monkeypatch.setattr(repo, "load_bundle", lambda: type(bundle)(**{**bundle.__dict__, "terms": bundle.terms.iloc[0:0]}))
    answer = visit("vp").get(PAGE)
    assert answer.status_code == 200 and "No terms defined yet" in answer.text
    assert "The treasurer sets terms up on the Treasury page." in answer.text


@pytest.mark.parametrize("old", ["/lines", "/fill"])
def test_the_category_plans_addresses_are_gone(visit, old):
    """The plan is the events now. What was saved by category stays stored, and nothing on this page reads or writes it."""
    assert visit("vp").post(PAGE + old, data={"view": "this", "purpose-0": "Merch", "amount-0": "120"}).status_code in (404, 405)
    page = visit("vp").get(PAGE + "?view=next").text
    for gone in ("by category", 'type="range"', "Fill in from past spending", "Last Spring</th>"):
        assert gone not in page


# --- The budget against the plan ---------------------------------------------------------


def test_this_semesters_card_is_budget_less_spent_less_what_is_planned(visit, monkeypatch):
    uploaded(monkeypatch, f"{date.today() - timedelta(days=1)} 17:00:00")
    position = _position(NOW)
    _planned("End of Term Dinner", str(date.today() + timedelta(days=2)), 900.0, semester=NOW)
    _planned("Tabling day", str(date.today() - timedelta(days=9)), 50.0, semester=NOW)
    answer = visit("vp").get(PAGE)
    assert _money(answer.text) == {
        "Left after your plan": _whole(position["budget"] - position["spent"] - 900), "Budget": _whole(position["budget"]),
        "Spent": _whole(position["spent"]), "Planned events": "$900",
    }
    assert "1 of your events has passed and is in the statements." in answer.text, "it is in Spent by then, so it is not counted twice"
    assert "waitline" not in answer.text and "sheetwait" not in answer.text
    assert f'class="sw spent" style="width: {position["spent"] / position["budget"] * 100:.2f}%"' in answer.text
    assert "2 events</b>, about <b>$950.00</b>" in answer.text


def test_a_past_event_stays_planned_until_the_next_statement_upload(visit, monkeypatch):
    """Mason, 2026-12-23: he uploads at the start of each week, and the change from planned to spent waits for it."""
    day = date.today() - timedelta(days=2)
    _planned("Bowling Night", str(day), 320.0, semester=NOW)
    _planned("Beach Day", str(date.today() + timedelta(days=1)), 900.0, semester=NOW)
    browser, position = visit("vp"), _position(NOW)
    for before in ([], [f"{day - timedelta(days=4)} 17:00:00"], [f"{day} 17:00:00"]):
        uploaded(monkeypatch, *before)
        data.forget()
        page = browser.get(PAGE + "?view=this").text
        assert _money(page)["Planned events"] == "$1,220"
        assert _money(page)["Left after your plan"] == _whole(position["budget"] - position["spent"] - 1220)
        assert "1 past event ($320) is waiting for the treasurer&#39;s transaction log, so it still counts as planned." in page
        assert page.count('id="wait-0">Waiting for transaction log<') == 1 == page.count("sheetwait"), "on Bowling Night alone"
    # The upload after it: the estimate drops out, and nothing waits any more.
    uploaded(monkeypatch, f"{day + timedelta(days=1)} 17:00:00")
    data.forget()
    page = browser.get(PAGE + "?view=this").text
    assert _money(page)["Planned events"] == "$900" and "waitline" not in page and "sheetwait" not in page


def test_events_that_cost_more_than_the_budget_are_called_out(visit):
    position = _position(NOW)
    _planned("Beach Day", str(date.today() + timedelta(days=1)), 9000.0, semester=NOW)
    answer = visit("vp").get(PAGE)
    over = position["spent"] + 9000 - position["budget"]
    assert _money(answer.text)["Over the budget"] == _whole(over)
    assert "budgetcard plan-money tone-over" in answer.text and 'class="mark"' in answer.text
    assert (f"Your spending and planned events come to {_whole(position['spent'] + 9000)}, {_whole(over)} over Membership's budget. "
            "Trim an event or its cost, or talk to the treasurer.") in html.unescape(answer.text)


def test_formal_and_passport_are_planned_apart_from_the_budget(visit):
    """Mason, 2026-12-26: what tickets or the ISOM department pay for never counts against the budget."""
    soon = str(date.today() + timedelta(days=1))
    _planned("Bowling Night", soon, 320.0, semester=NOW)
    _planned("Spring Formal", soon, 9000.0, semester=NOW)
    _planned("Passport: Pumpkins", soon, 150.0, semester=NOW)
    browser, position = visit("vp"), _position(NOW)
    page = browser.get(PAGE + "?view=this").text
    assert _money(page)["Planned events"] == "$320"
    assert _money(page)["Left after your plan"] == _whole(position["budget"] - position["spent"] - 320)
    assert "$9,150.00 of that is kept out of the budget." in page
    planner = browser.get(f"/events/plan?semester={NOW.replace(' ', '+')}").text
    for shown in (page, planner):
        table = shown.split('class="card apart"')[1].split("</section>")[0]
        assert "$9,000.00" in table and "$150.00" in table and "ISOM department" in table
    assert planner.count("not from the budget") >= 2 and "Kept out of the budget" in planner


def test_with_no_budget_there_is_nothing_to_set_the_plan_against(visit, monkeypatch):
    monkeypatch.setattr(page_module, "_budget", lambda s, semester: (0.0, 310.0, None, False))
    answer = visit("vp").get(PAGE)
    assert _money(answer.text)["Budget"] == "$0" and _money(answer.text)["Left after your plan"] == "—"
    assert f"Membership has no budget for {NOW} yet, so there is nothing to set the plan against." in answer.text
    assert 'class="budgetbar"' not in answer.text


@pytest.mark.parametrize("address", [PAGE, NEXT_SHEET])
def test_a_site_that_cannot_store_events_says_so(visit, monkeypatch, address):
    def missing(*_a, **_k):
        raise RuntimeError("no such table")

    browser = visit("vp")
    monkeypatch.setattr(repo, "load_planned_events", missing)
    page = browser.get(address)
    assert page.status_code == 200 and "Event plans can&#39;t be saved on this site yet." in page.text and SHEET not in page.text
    assert browser.post(SAVE, data=ONE).status_code == 409


# --- The two tabs show the same events ----------------------------------------------------


def test_the_calendar_and_the_spreadsheet_show_the_same_events(visit):
    bowling = _planned("Bowling Night", "2027-02-12", 320.0, expected_attendance=40, note="Lanes for two hours")
    _planned("Someday", None, 100.0)
    _planned("Consulting only", "2027-02-13", 77.0, committee=OTHER_COMMITTEE)
    browser = visit("vp")
    month = browser.get("/events/plan?semester=Spring+2027&month=2027-02").text
    assert "February 2027" in month and "Bowling Night" in month and "$320" in month and f'data-id="p:{bowling}"' in month
    _, rows = _sheet(browser.get(NEXT_SHEET).text)
    assert rows[0] == {"id": str(bowling), "title": "Bowling Night", "day": "2027-02-12", "people": "40", "cost": "320.00",
                       "note": "Lanes for two hours", "remove": False}
    assert rows[1]["title"] == "Someday" and rows[1]["day"] == "" and len(rows) == 2 + page_module.BLANK_ROWS
    assert "Consulting only" not in month


def test_the_charts_are_of_this_plan_and_this_semester(visit, monkeypatch):
    """Planned against spent for the semester on the page, never another one, and the ring from what the events cost."""
    drawn = {}
    monkeypatch.setattr(page_module.plan_charts, "plan_vs_actual", lambda sheet, **k: drawn.update(bars=sheet, says=k) or _figure())
    monkeypatch.setattr(page_module.plan_charts, "plan_donut", lambda slices: drawn.update(ring=slices) or _figure())
    today = str(date.today())
    _planned("GBM #1", today, 60.0, semester=NOW, kind="GBM")
    _planned("GBM #2", today, 40.0, semester=NOW, kind="GBM")
    _planned("Formal", None, 900.0, semester=NOW, kind="Formal")
    _planned("Next term's", "2027-02-02", 5000.0)
    text = visit("vp").get(PAGE).text
    bars = drawn["bars"].set_index("Category")
    assert drawn["says"]["actual_label"] == "Spent" and f"{NOW}: planned and spent" in text
    assert bars.loc[f"{date.today():%B}", "Planned"] == 100.0 and bars.loc["No date yet", "Planned"] == 900.0
    assert round(bars["Spent"].sum(), 2) == round(_position(NOW)["spent"], 2)
    assert dict(zip(drawn["ring"]["Category"], drawn["ring"]["Planned"])) == {"Formal": 900.0, "GBM": 100.0}


def _figure():
    import plotly.graph_objects as go
    return go.Figure(go.Bar(x=[1.0], y=["a"], text=["$0"]))


def test_next_semester_keeps_what_the_same_season_cost_before_as_a_reference(visit):
    spent = [_position(name)["spent"] for name in ("Spring 2025", LAST_SPRING)]
    text = visit("vp").get(PAGE + "?view=next").text
    assert '<details class="payfold after-cards" id="past">' in text and "What past Spring terms cost" in text
    assert (f"A typical Spring cost {format_currency(round(sum(spent) / 2, 2))} (lowest {format_currency(min(spent))}, "
            f"highest {format_currency(max(spent))}, across 2 terms).") in text
    assert "What past" not in visit("vp").get(PAGE + "?view=this").text


# --- Saving the spreadsheet --------------------------------------------------------------


def test_rows_typed_into_the_spreadsheet_become_planned_events(visit):
    browser = visit("vp")
    answer = _save(browser, _type(
        {"title": "  Bowling   Night ", "day": "2027-02-12", "people": "40", "cost": "$1,320.50", "note": "Lanes"},
        {"title": "GBM #1"}))
    assert (answer.status_code, answer.headers["location"]) == (303, "/committee/plan?view=next#events")
    bowling, gbm = sorted(_plan(), key=lambda r: r["title"])
    assert (bowling["title"], str(bowling["event_date"])[:10], float(bowling["estimated_cost"]), int(bowling["expected_attendance"]),
            bowling["note"], bowling["source"]) == ("Bowling Night", "2027-02-12", 1320.5, 40, "Lanes", "manual")
    assert gbm["title"] == "GBM #1" and gbm["kind"] == "GBM" and pd.isna(gbm["event_date"])
    assert _plan(NOW) == [] and _plan(committee=OTHER_COMMITTEE) == []
    assert f"Saved the plan for {NEXT}: added 2 events." in browser.get(NEXT_SHEET).text
    # The planner shows the same two, since they are the same rows.
    assert "Bowling Night" in browser.get("/events/plan?semester=Spring+2027&month=2027-02").text


def test_only_the_rows_that_changed_are_written(visit, monkeypatch):
    _planned("Bowling Night", "2027-02-12", 320.0)
    _planned("Formal", "2027-04-09", 1450.0)
    _planned("Study Night", "2027-03-03", 20.0)
    written, removed = [], []
    save, delete = repo.save_planned_event, repo.delete_planned_event
    monkeypatch.setattr(repo, "save_planned_event", lambda c, s, event, own, by: written.append((c, s, event["title"], own, by)) or save(c, s, event, own, by))
    monkeypatch.setattr(repo, "delete_planned_event", lambda i, own, by: removed.append((own, by)) or delete(i, own, by))

    def change(rows):
        rows[0]["cost"], rows[1]["remove"] = "400", True         # Bowling Night, then Study Night: in date order
    browser = visit("vp")
    assert _save(browser, change).status_code == 303
    assert [(r["title"], float(r["estimated_cost"])) for r in _plan()] == [("Bowling Night", 400.0), ("Formal", 1450.0)]
    assert len(written) == 1 and written[0][:4] == (OWN_COMMITTEE, NEXT, "Bowling Night", (OWN_COMMITTEE,)) and len(removed) == 1
    assert "changed 1 event, removed 1 event." in browser.get(NEXT_SHEET).text
    assert _save(browser).status_code == 303 and len(written) == 1
    assert "Nothing was changed, so nothing was saved." in browser.get(NEXT_SHEET).text


def test_an_event_priced_by_its_items_keeps_them(visit):
    """The spreadsheet has no room for a list of items, so it shows their total and never writes over them."""
    items = [{"name": "Pizza", "each": 15.0, "count": 10}, {"name": "Cups", "each": 8.0, "count": 1}]
    clean = plan_costs.clean_items(items)
    total = plan_costs.total(clean)
    _planned("GBM #1", "2027-01-19", total, cost_items=clean)
    browser = visit("vp")
    page = browser.get(NEXT_SHEET).text
    _, rows = _sheet(page)
    assert "cost" not in rows[0] and "2 items</a>" in page and f"{format_currency(total)}" in page

    def change(rows):
        rows[0] |= {"title": "GBM #1 - Kickoff", "cost": "1"}      # a cost sent anyway is not taken
    assert _save(browser, change).status_code == 303
    (after,) = _plan()
    assert after["title"] == "GBM #1 - Kickoff" and float(after["estimated_cost"]) == total and len(after["cost_items"]) == 2


@pytest.mark.parametrize("cells, says", [
    ({"title": "Bowling", "cost": "lots"}, "Bowling: enter the cost as a number from 0 to 50,000"),
    ({"title": "Bowling", "cost": "-20"}, "Bowling: enter the cost as a number"),
    ({"title": "Bowling", "cost": "nan"}, "Bowling: enter the cost as a number"),
    ({"title": "Bowling", "cost": "50000.01"}, "Bowling: enter the cost as a number"),
    ({"title": "Bowling", "people": "some"}, "Bowling: people has to be a whole number, up to 5,000."),
    ({"title": "Bowling", "people": "5001"}, "Bowling: people has to be a whole number"),
    ({"title": "Bowling", "day": "soon"}, "Bowling: enter the date as a day in the semester."),
    ({"title": "Bowling", "day": "2026-10-01"}, "Bowling"),
    ({"title": "x" * 121}, "120"),
    ({"title": "Bowling", "note": "n" * 201}, "Bowling: keep the note under 200 characters."),
    ({"cost": "40"}, "Row 2: give the event a name."),
])
def test_a_spreadsheet_that_will_not_do_is_refused_whole_and_kept_as_typed(visit, cells, says):
    answer = _save(visit("vp"), _type({"title": "Fine", "cost": "12"}, cells))
    assert answer.status_code == 422
    assert "Not saved" in answer.text and says in html.unescape(answer.text)
    assert _nothing_stored()
    _, drawn = _sheet(answer.text)
    assert (drawn[0]["title"], drawn[0]["cost"]) == ("Fine", "12")
    assert {name: drawn[1][name] for name in cells} == cells


def test_a_planned_event_with_its_name_cleared_is_asked_about_not_dropped(visit):
    _planned("Bowling Night", "2027-02-12", 320.0)
    answer = _save(visit("vp"), lambda rows: rows[0].update(title="", day="", cost="", people="", note=""))
    assert answer.status_code == 422 and "or tick Remove to take it off." in answer.text
    assert [r["title"] for r in _plan()] == ["Bowling Night"]


def test_a_plan_changed_somewhere_else_is_not_written_over(visit):
    bowling = _planned("Bowling Night", "2027-02-12", 320.0)
    browser = visit("vp")

    def change(rows):
        rows[0]["cost"] = "10"
        repo.save_planned_event(OWN_COMMITTEE, NEXT, {"planned_event_id": bowling, "title": "Bowling Night", "event_date": "2027-02-12",
                                                      "estimated_cost": 500.0}, (OWN_COMMITTEE,), "tests")
        data.forget()
    answer = _save(browser, change)
    assert answer.status_code == 409 and "changed somewhere else" in answer.text and 'value="10"' in answer.text
    assert float(_plan()[0]["estimated_cost"]) == 500.0


def test_a_row_naming_another_committees_event_never_touches_it(visit):
    theirs = _planned("Case Night", "2027-02-12", 320.0, committee=OTHER_COMMITTEE)
    browser = visit("vp")
    answer = _save(browser, lambda rows: rows[0].update(id=str(theirs), title="Mine now", remove=False))
    assert answer.status_code == 303 and [r["title"] for r in _plan()] == ["Mine now"], "it is a new event of their own"
    _save(browser, lambda rows: rows[1].update(id=str(theirs), title="Gone", remove=True))
    assert [r["title"] for r in _plan(committee=OTHER_COMMITTEE)] == ["Case Night"]


def test_the_semester_a_save_goes_to_is_never_read_from_the_form(visit):
    browser = visit("vp")
    answer = _save(browser, _type({"title": "Bowling"}), address=PAGE + "?view=this", view="Fall 2024",
                   semester="Fall 2024", committee=str(OTHER_COMMITTEE))
    assert answer.status_code == 303
    assert [r["title"] for r in _plan(NOW)] == ["Bowling"] and _plan("Fall 2024") == [] and _plan(NOW, OTHER_COMMITTEE) == []


def test_a_form_with_too_many_rows_is_refused(visit):
    fields = {"view": "next", "seen": "x"} | {f"title-{n}": f"Event {n}" for n in range(page_module.MOST_ROWS + 1)}
    assert visit("vp").post(SAVE, data=fields).status_code == 400
    assert _nothing_stored()


def test_with_the_route_naming_another_committee_the_backend_still_refuses(visit, monkeypatch):
    monkeypatch.setattr(page_module, "_target", lambda identity: OTHER_COMMITTEE)
    answer = _save(visit("vp"), _type({"title": "Bowling"}))
    assert answer.status_code == 403 and "Nothing was changed." in answer.text
    assert _nothing_stored()


def test_with_the_page_gate_gone_the_data_layer_still_refuses_the_president(visit):
    site.app.dependency_overrides[page_module._gate] = who.current
    try:
        answer = _save(visit("president"), _type({"title": "Bowling"}))
    finally:
        site.app.dependency_overrides.pop(page_module._gate, None)
    assert answer.status_code == 403 and "read-only access, so nothing was changed" in answer.text
    assert _nothing_stored()


def test_a_save_that_fails_says_so(visit, monkeypatch):
    monkeypatch.setattr(repo, "save_planned_event", lambda *a, **k: (UpdateResult(error="The database did not answer."), None))
    answer = _save(visit("vp"), _type({"title": "Bowling"}))
    assert answer.status_code == 502 and "The database did not answer." in answer.text


def test_a_semester_not_named_like_one_has_no_next(visit, monkeypatch):
    monkeypatch.setattr(plan, "next_semester_name", lambda name: None)
    browser = visit("vp")
    answer = browser.get(PAGE, params={"view": "next"})
    assert answer.status_code == 200 and "Can't tell which semester comes next" in answer.text
    assert browser.post(SAVE, data=ONE).status_code == 409
    assert _nothing_stored()


def test_the_limits_on_the_page_are_the_planners(visit):
    page = visit("vp").get(NEXT_SHEET).text
    assert f'maxlength="{event_ideas.MAX_TITLE}"' in page and f'maxlength="{event_ideas.MAX_NOTE}"' in page
    first, last = event_ideas.guess_window(NEXT)
    assert f'min="{first}" max="{last}"' in page


# --- Nobody asks for a budget here -------------------------------------------------------


@pytest.mark.parametrize("person", ["vp", *EVERYONE_ELSE])
def test_there_is_no_way_to_ask_for_a_budget(visit, person):
    """The treasurer sets every budget and a VP keeps to it (Mason, 2026-12-23). The old address takes nothing from anyone."""
    answer = visit(person).post(PAGE + "/request", data={"amount": "2500", "reason": "Two more socials than last spring."})
    assert answer.status_code in (404, 405)


@pytest.mark.parametrize("address", ["/committee", "/committee/transactions", PAGE + "?view=this", PAGE + "?view=next", "/events/plan", "/assistant"])
def test_no_vp_page_offers_or_mentions_a_request(visit, address):
    page = visit("vp").get(address)
    assert page.status_code == 200
    for words in ("budget request", "request a budget", "ask for your budget", "send to the treasurer", "/plan/request"):
        assert words not in page.text.lower(), f"{address} says {words!r}"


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
    import freshterm

    terms = repo.load_bundle().terms
    start, end = date_range_for_semester(terms, NOW)
    real = freshterm.pace.term_clock
    for day, over in ((pd.Timestamp(end) - pd.Timedelta(days=3), False), (pd.Timestamp(end) + pd.Timedelta(days=1), True)):
        monkeypatch.setattr(freshterm.pace, "term_clock", lambda t, s, day=day: real(t, s, as_of=day))
        assert freshterm.term_over(terms, NOW) is over, day
    assert freshterm.term_over(terms, None) is False and freshterm.term_over(terms, "Spring 2099") is False
