"""The plan as a spreadsheet (Events > Plan, `as=sheet`): the same page as the calendar, and how it saves. My Plan's old address goes to it."""

from __future__ import annotations

import html
import json
import re
from datetime import timedelta

import pandas as pd
import pytest

import app as site
import data
import eventplan
import identity as who
import plancharts
import plansheet as page_module
from ais_fmd.auth import Identity, Role
from ais_fmd.data import repositories as repo
from ais_fmd.data.backend import UpdateResult
from ais_fmd.domain import budgets as budget_domain
from ais_fmd.domain import committee_plan as plan
from ais_fmd.domain import event_ideas, plan_costs, vp_metrics
from ais_fmd.domain.money import format_currency
from ais_fmd.domain.terms import date_range_for_semester

from .conftest import OTHER_COMMITTEE, OWN_COMMITTEE, session_cookie, uploaded

OLD = "/committee/plan"
PAGE = "/events/plan?semester=Fall+2026&as=sheet"
SAVE = "/events/plan/sheet"
VP = "membership@example.test"
NOW, NEXT, LAST_SPRING = "Fall 2026", "Spring 2027", "Spring 2026"
SHEET = '<table class="plansheet"'
NEXT_SHEET = "/events/plan?semester=Spring+2027&as=sheet"
CELLS = ("title", "day", "people", "cost", "note")
ONE = {"back": NEXT_SHEET, "title-0": "Bowling Night", "day-0": "2027-02-12", "cost-0": "320"}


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
def _in_term(in_december):
    """A day both semesters are still offered on."""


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
    """The budget card's figures by name."""
    card = text.split('<section class="card planfit', 1)[1].split("</section>")[0]
    figures = re.findall(r"<dt>(?:<i[^>]*></i>)?([^<]*)(.*?)</dt>\s*<dd>([^<]*)</dd>", card, re.S)
    return {name.strip().replace("Left after your plan", "Left"): amount for name, _, amount in figures}


def _sheet(text: str) -> list[dict]:
    """The spreadsheet as it was drawn: what is in each row's cells, and what it says they were."""
    form = text[text.index('id="sheet"'):].split("</form>")[0]
    rows = []
    for row in re.findall(r"<tr(?: data-away)?>\s*(<td.*?)</tr>", form.split("<tbody>")[1].split("</tbody>")[0], re.S):
        cells = {}
        for box in re.findall(r"<input[^>]*>", row):
            name = re.search(r'name="(\w+)-\d+"', box).group(1)
            value = re.search(r' value="([^"]*)"', box).group(1)
            ticked = " checked" in box
            cells[name] = ticked if name in ("remove", "pick") else ("1" if ticked else "") if name in page_module.TICKS else html.unescape(value)
        for name, options in re.findall(r'<select[^>]*name="(\w+)-\d+"[^>]*>(.*?)</select>', row, re.S):
            cells[name] = re.search(r'value="(\w+)" selected', options).group(1)
        rows.append(cells)
    return rows


def _save(browser, change=lambda rows: None, address: str = NEXT_SHEET, back: str = "", **more):
    """Open the spreadsheet, let `change` type into its rows, and send it as the page would."""
    rows = _sheet(browser.get(address).text)
    change(rows)
    fields = {"back": back or address}
    for at, row in enumerate(rows):
        # As a browser does, a box that isn't ticked sends nothing.
        boxes = ("remove", "pick", *page_module.TICKS)
        fields |= {f"{name}-{at}": value for name, value in row.items() if name not in boxes}
        fields |= {f"{name}-{at}": "1" for name in boxes if row.get(name)}
    return browser.post(SAVE, data=fields | more)


def _type(*new: dict):
    """Type these into the rows that are empty."""
    def change(rows: list[dict]) -> None:
        empty = [r for r in rows if not r["id"] and not r["title"]]
        for row, cells in zip(empty, new, strict=False):
            row.update(cells)
    return change


# --- Who gets the page -------------------------------------------------------------------


def _around(text: str) -> str:
    """The page without what the two views are meant to differ in: the calendar or the sheet, and which one the links keep."""
    main = text.split("<main", 1)[1].split("</main>")[0]
    top, rest = main.split('<div class="viewbar"', 1)
    below = rest.split('<div class="pair uneven plancharts">', 1)[1]
    return re.sub(r'(&amp;|&|\?)as=sheet|<input type="hidden" name="as" value="sheet">|\s+', " ", top + below).replace("  ", " ")


@pytest.mark.parametrize("person", ["vp", "treasurer", "president"])
def test_the_two_views_are_one_page(visit, person):
    """Mason, December 2026: the switch changes only how the plan is edited. The budget, the buttons and the charts stay as they are."""
    _planned("Bowling Night", "2027-02-12", 320.0)
    browser, committee = visit(person), "" if person == "vp" else f"&committee={OWN_COMMITTEE}"
    calendar = browser.get(f"/events/plan?semester=Spring+2027{committee}").text
    sheet = browser.get(f"/events/plan?semester=Spring+2027{committee}&as=sheet").text
    squeeze = lambda text: re.sub(r"\s+", "", _around(text))  # noqa: E731
    assert squeeze(calendar) == squeeze(sheet)
    assert 'class="pc-grid"' in calendar and SHEET not in calendar and SHEET in sheet and 'class="pc-grid"' not in sheet
    for text, on in ((calendar, "Calendar"), (sheet, "Spreadsheet")):
        switch = text.split("viewswitch", 1)[1].split("</nav>")[0]
        links = re.findall(r'<a href="([^"]+)"( aria-current="page")?>.*?</span>([^<]+)</a>', switch)
        assert [name for _, _, name in links] == ["Calendar", "Spreadsheet"] and [name for _, current, name in links if current] == [on]
        assert all("semester=Spring+2027" in html.unescape(href) for href, _, _ in links), "the semester is kept"
        assert 'class="subtabs"' not in text if person == "vp" else True
        assert "doesn&#39;t move or reserve any money" in text or "doesn't move or reserve any money" in text


@pytest.mark.parametrize("person", ["vp", "treasurer", "admin"])
def test_the_vp_and_the_treasurer_type_in_it(visit, person):
    page = visit(person).get(NEXT_SHEET + ("" if person == "vp" else f"&committee={OWN_COMMITTEE}"))
    assert page.status_code == 200 and "Save plan</button>" in page.text and 'name="title-0"' in page.text


def test_the_president_reads_it_and_changes_nothing(visit):
    _planned("Bowling Night", "2027-02-12", 320.0)
    browser, address = visit("president"), NEXT_SHEET + f"&committee={OWN_COMMITTEE}"
    page = browser.get(address).text
    form = page[page.index('id="sheet"'):].split("</form>")[0]
    assert "Bowling Night" in form and "<fieldset class=\"editfields\" disabled>" in form
    assert "Save plan" not in form and "remove-0" not in form and "data-add-row" not in form
    assert browser.post(SAVE, data=ONE | {"back": address}).status_code == 403
    assert len(_plan()) == 1


def test_a_member_never_sees_it(visit):
    for answer in (visit("member").get(NEXT_SHEET), visit("member").get(OLD), visit("member").post(SAVE, data=ONE)):
        assert answer.status_code == 403 and SHEET not in answer.text
    assert _nothing_stored()


def test_the_treasurer_saves_the_committee_they_picked(visit):
    address = NEXT_SHEET + f"&committee={OTHER_COMMITTEE}"
    answer = _save(visit("treasurer"), _type({"title": "Case Night", "cost": "40"}), address=address)
    assert answer.status_code == 303 and f"committee={OTHER_COMMITTEE}" in answer.headers["location"]
    assert [r["title"] for r in _plan(committee=OTHER_COMMITTEE)] == ["Case Night"] and _plan() == []


@pytest.mark.parametrize("old, semester", [("", ""), ("?view=next", "Spring+2027"), ("?view=this", "Fall+2026"), ("?view=junk", "")])
def test_the_old_address_goes_to_it(visit, old, semester):
    answer = visit("vp").get(OLD + old)
    assert answer.status_code == 303
    assert answer.headers["location"] == "/events/plan?" + (f"semester={semester}&" if semester else "") + "as=sheet"
    assert visit("vp").get(OLD, params={"committee": OTHER_COMMITTEE}).status_code == 403


@pytest.mark.parametrize("headers", [{"Origin": "https://elsewhere.example"}, {"Sec-Fetch-Site": "cross-site"}])
def test_a_save_sent_from_another_site_is_refused(visit, headers):
    assert visit("vp").post(SAVE, data=ONE, headers=headers).status_code == 403
    assert _nothing_stored()


def test_a_vp_naming_another_committee_is_refused_everywhere(visit):
    browser = visit("vp")
    for address in (PAGE, NEXT_SHEET):
        refused = browser.get(address + f"&committee={OTHER_COMMITTEE}")
        assert refused.status_code == 403 and "another committee" in refused.text
    refused = browser.post(SAVE, data=ONE | {"back": NEXT_SHEET + f"&committee={OTHER_COMMITTEE}"})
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


@pytest.mark.parametrize("old", ["/lines", "/fill"])
def test_the_category_plans_addresses_are_gone(visit, old):
    """The plan is the events now. What was saved by category stays stored, and nothing on this page reads or writes it."""
    assert visit("vp").post(OLD + old, data={"view": "this", "purpose-0": "Merch", "amount-0": "120"}).status_code in (404, 405)
    page = visit("vp").get(NEXT_SHEET).text
    for gone in ("by category", "Fill in from past spending", "Last Spring</th>"):
        assert gone not in page


# --- The budget against the plan ---------------------------------------------------------


def test_this_semesters_card_is_budget_less_spent_less_what_is_planned(visit, monkeypatch, in_december):
    uploaded(monkeypatch, f"{in_december - timedelta(days=1)} 17:00:00")
    position = _position(NOW)
    _planned("End of Term Dinner", str(in_december + timedelta(days=2)), 900.0, semester=NOW)
    _planned("Tabling day", str(in_december - timedelta(days=9)), 50.0, semester=NOW)
    page = visit("vp").get(PAGE).text
    assert _money(page) == {"Budget": _whole(position["budget"]), "Spent": _whole(position["spent"]), "Planned": "$900",
                            "Left": _whole(position["budget"] - position["spent"] - 900)}, "a past event in the statements is in Spent, not twice"
    assert "waiting for the treasurer" not in page and "sheetwait" not in page
    assert "Your plan · 2 events, $950.00" in page


def test_a_past_event_stays_planned_until_the_next_statement_upload(visit, monkeypatch, in_december):
    """Mason, 2026-12-23: he uploads at the start of each week, and the change from planned to spent waits for it."""
    day = in_december - timedelta(days=2)
    _planned("Bowling Night", str(day), 320.0, semester=NOW)
    _planned("Beach Day", str(in_december + timedelta(days=1)), 900.0, semester=NOW)
    browser, position = visit("vp"), _position(NOW)
    for before in ([], [f"{day - timedelta(days=4)} 17:00:00"], [f"{day} 17:00:00"]):
        uploaded(monkeypatch, *before)
        data.forget()
        page = browser.get(PAGE).text
        assert _money(page)["Planned"] == "$1,220" and _money(page)["Left"] == _whole(position["budget"] - position["spent"] - 1220)
        assert "1 past event ($320) is waiting for the treasurer&#39;s transaction log, so it still counts as planned." in page
        assert page.count('id="wait-0">Waiting for transaction log<') == 1 == page.count("sheetwait"), "on Bowling Night alone"
    # The upload after it: the estimate drops out, and nothing waits any more.
    uploaded(monkeypatch, f"{day + timedelta(days=1)} 17:00:00")
    data.forget()
    page = browser.get(PAGE).text
    assert _money(page)["Planned"] == "$900" and "waiting for the treasurer" not in page and "sheetwait" not in page


def test_events_that_cost_more_than_the_budget_are_called_out(visit, in_december):
    position = _position(NOW)
    _planned("Beach Day", str(in_december + timedelta(days=1)), 9000.0, semester=NOW)
    page = visit("vp").get(PAGE).text
    assert _money(page)["Over budget"] == _whole(position["spent"] + 9000 - position["budget"])
    assert "Your plan costs more than the budget. Move, trim or remove something." in page


def test_formal_and_passport_are_planned_apart_from_the_budget(visit, in_december):
    """Mason, 2026-12-26: what tickets or the ISOM department pay for never counts against the budget."""
    soon = str(in_december + timedelta(days=1))
    _planned("Bowling Night", soon, 320.0, semester=NOW)
    _planned("Spring Formal", soon, 9000.0, semester=NOW)
    _planned("Passport: Pumpkins", soon, 150.0, semester=NOW)
    browser, position = visit("vp"), _position(NOW)
    page = browser.get(PAGE).text
    assert _money(page)["Planned"] == "$320"
    assert _money(page)["Left"] == _whole(position["budget"] - position["spent"] - 320)
    planner = browser.get(f"/events/plan?semester={NOW.replace(' ', '+')}").text
    for shown in (page, planner):
        table = shown.split('class="card apart"')[1].split("</section>")[0]
        assert "$9,000.00" in table and "$150.00" in table and "ISOM department" in table
    assert planner.count("not from the budget") >= 2 and "Kept out of the budget" in planner


@pytest.mark.parametrize("address", [PAGE, NEXT_SHEET])
def test_a_site_that_cannot_store_events_says_so(visit, monkeypatch, address):
    def missing(*_a, **_k):
        raise RuntimeError("no such table")

    browser = visit("vp")
    monkeypatch.setattr(repo, "load_planned_events", missing)
    page = browser.get(address)
    assert page.status_code == 200 and SHEET not in page.text and "be saved" in page.text
    assert browser.post(SAVE, data=ONE).status_code == 409


# --- The two tabs show the same events ----------------------------------------------------


def test_the_calendar_and_the_spreadsheet_show_the_same_events(visit):
    bowling = _planned("Bowling Night", "2027-02-12", 320.0, expected_attendance=40, note="Lanes for two hours",
                       start_time="19:00", end_time="21:30", location="Reitz Union")
    _planned("Someday", None, 100.0)
    _planned("Consulting only", "2027-02-13", 77.0, committee=OTHER_COMMITTEE)
    browser = visit("vp")
    month = browser.get("/events/plan?semester=Spring+2027&month=2027-02").text
    assert "February 2027" in month and "Bowling Night" in month and "$320" in month and f'data-id="p:{bowling}"' in month
    rows = _sheet(browser.get(NEXT_SHEET).text)
    assert rows[0].pop("was") and rows[0] == {"id": str(bowling), "title": "Bowling Night", "day": "2027-02-12", "start": "19:00", "end": "21:30",
                       "place": "Reitz Union", "people": "40", "cost": "320.00", "note": "Lanes for two hours", "remove": False,
                       "pick": False, "owner": "", "stage": "idea", "room": "", "marketing": ""}
    assert rows[1]["title"] == "Someday" and rows[1]["day"] == "" and len(rows) == 2 + page_module.BLANK_ROWS
    assert "Consulting only" not in month
    listed = re.sub(r"<[^>]+>", " ", month.split('id="yourplan"', 1)[1].split("</section>")[0])
    assert all(said in listed for said in ("7:00 PM to 9:30 PM", "Reitz Union", "Lanes for two hours")), "the list under the calendar says them too"


def test_the_spreadsheet_says_what_the_calendar_says_about_an_event_and_its_total(visit):
    """Both views are one plan: where an event came from, what the budget doesn't pay for, and the same three totals."""
    _planned("Bowling Night", "2027-02-12", 320.0, expected_attendance=40)
    _planned("Spring Formal", "2027-04-10", 9000.0, expected_attendance=1200, source="suggested")
    _planned("Someday", None, 0.0)
    browser = visit("vp")
    said = {}
    for view, address in (("calendar", NEXT_SHEET.replace("&as=sheet", "").replace("as=sheet&", "")), ("sheet", NEXT_SHEET)):
        plan = browser.get(address).text.split('id="yourplan"', 1)[1].split("</section>")[0]
        foot = plan.split("<tfoot>")[1].split("</tfoot>")[0]
        said[view] = " ".join(re.sub(r"<[^>]+>", " ", foot).split())
        assert "rom suggestions" in plan and "not from the budget" in plan and "No cost yet" in plan, view
    assert said["calendar"] == said["sheet"] == "From the budget $320.00 Kept out of the budget $9,000.00 Total 1,240 $9,320.00"
    assert plan.count("<tr data-away>") == 1, "the page's own sum knows which event is kept out"


def test_the_charts_are_of_this_plan_and_this_semester(visit, monkeypatch, in_december):
    """Planned against spent for the semester on the page, never another one, and the ring from what the events cost."""
    drawn = {}
    monkeypatch.setattr(plancharts.plan_charts, "plan_vs_actual", lambda sheet, **k: drawn.update(bars=sheet, says=k) or _figure())
    monkeypatch.setattr(plancharts.plan_charts, "plan_donut", lambda slices: drawn.update(ring=slices) or _figure())
    today = str(in_december)
    _planned("GBM #1", today, 60.0, semester=NOW, kind="GBM")
    _planned("GBM #2", today, 40.0, semester=NOW, kind="GBM")
    _planned("Formal", None, 900.0, semester=NOW, kind="Formal")
    _planned("Next term's", "2027-02-02", 5000.0)
    text = visit("vp").get(PAGE).text
    bars = drawn["bars"].set_index("Category")
    assert drawn["says"]["actual_label"] == "Spent" and f"{NOW}: planned and spent" in text
    assert bars.loc[f"{in_december:%B}", "Planned"] == 100.0 and bars.loc["No date yet", "Planned"] == 900.0
    assert round(bars["Spent"].sum(), 2) == round(_position(NOW)["spent"], 2)
    assert dict(zip(drawn["ring"]["Category"], drawn["ring"]["Planned"])) == {"Formal": 900.0, "GBM": 100.0}


def _figure():
    import plotly.graph_objects as go
    return go.Figure(go.Bar(x=[1.0], y=["a"], text=["$0"]))


def test_next_semester_keeps_what_the_same_season_cost_before_as_a_reference(visit):
    spent = [_position(name)["spent"] for name in ("Spring 2025", LAST_SPRING)]
    text = visit("vp").get(NEXT_SHEET).text
    assert '<details class="payfold after-cards" id="past">' in text and "What past Spring terms cost" in text
    assert (f"A typical Spring cost {format_currency(round(sum(spent) / 2, 2))} (lowest {format_currency(min(spent))}, "
            f"highest {format_currency(max(spent))}, across 2 terms).") in text


# --- Saving the spreadsheet --------------------------------------------------------------


def test_rows_typed_into_the_spreadsheet_become_planned_events(visit):
    browser = visit("vp")
    answer = _save(browser, _type(
        {"title": "  Bowling   Night ", "day": "2027-02-12", "people": "40", "cost": "$1,320.50", "note": "Lanes"},
        {"title": "GBM #1"}))
    assert (answer.status_code, answer.headers["location"]) == (303, "/events/plan?semester=Spring+2027&as=sheet#view")
    bowling, gbm = sorted(_plan(), key=lambda r: r["title"])
    assert (bowling["title"], str(bowling["event_date"])[:10], float(bowling["estimated_cost"]), int(bowling["expected_attendance"]),
            bowling["note"], bowling["source"]) == ("Bowling Night", "2027-02-12", 1320.5, 40, "Lanes", "manual")
    assert gbm["title"] == "GBM #1" and gbm["kind"] == "GBM" and pd.isna(gbm["event_date"])
    assert _plan(NOW) == [] and _plan(committee=OTHER_COMMITTEE) == []
    assert f"Saved the plan for {NEXT}: added 2 events." in browser.get(NEXT_SHEET).text
    # The planner shows the same two, since they are the same rows.
    assert "Bowling Night" in browser.get("/events/plan?semester=Spring+2027&month=2027-02").text


def test_times_and_a_place_typed_into_the_spreadsheet_are_kept_and_open_in_the_events_own_form(visit):
    browser = visit("vp")
    assert _save(browser, _type({"title": "Bowling", "day": "2027-02-12", "start": "7pm", "end": "21:30", "place": " Reitz   Union "})).status_code == 303
    [row] = _plan()
    assert (row["start_time"], row["end_time"], row["location"]) == ("19:00", "21:30", "Reitz Union")
    form = browser.get(f"/events/plan?semester=Spring+2027&open=p:{int(row['planned_event_id'])}").text
    assert 'name="start" value="19:00"' in form and 'name="end" value="21:30"' in form and 'name="place" maxlength="120" value="Reitz Union"' in form
    _save(browser, lambda rows: rows[0].update(start="", place="Level 1"))
    [row] = _plan()
    assert not row["start_time"] and (row["end_time"], row["location"]) == ("21:30", "Level 1")


@pytest.mark.parametrize("groups", [page_module.LATER, page_module.LATER[1:]], ids=["before times and places", "before owners and stages"])
def test_a_sheet_left_open_from_before_some_columns_does_not_clear_them(visit, groups):
    """It sends neither the cells nor what they held, so only what it does send is its to change."""
    told = {"start_time": "19:00", "end_time": "21:30", "location": "Reitz Union", "owner": "Ana", "stage": "final", "room_requested": True,
            "marketing_requested": True}
    _planned("Bowling", "2027-02-12", 320.0, **told)
    browser, gone = visit("vp"), [cell for group in groups for cell in group]

    def change(rows):
        for row in rows:
            for cell in gone:
                del row[cell]
            if row["was"]:
                row["was"] = json.dumps(json.loads(row["was"])[:-len(gone)])
        rows[0]["cost"] = "400"
    assert _save(browser, change).status_code == 303
    [row] = _plan()
    assert float(row["estimated_cost"]) == 400.0 and {k: row[k] for k in told} == told


@pytest.mark.parametrize("typed, kept", [("18:30", "18:30"), ("6:30 PM", "18:30"), ("7pm", "19:00"), ("12 a.m.", "00:00"), ("12:05 PM", "12:05"),
                                         ("9:00", "09:00"), ("", None)])
def test_a_time_is_read_however_it_is_written(typed, kept):
    assert eventplan.clock(typed) == (kept, True)


@pytest.mark.parametrize("typed", ["7", "25:00", "13 PM", "0:30 am", "18:60", "Never"])
def test_what_is_not_a_time_is_refused(typed):
    assert eventplan.clock(typed) == (None, False)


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
    rows = _sheet(page)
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
    ({"title": "Bowling", "start": "25:00"}, "Bowling: enter the times like 6:30 PM or 18:30, or leave them empty."),
    ({"title": "Bowling", "end": "late"}, "Bowling: enter the times like"),
    ({"title": "Bowling", "place": "p" * 121}, "Bowling: keep the location under 120 characters."),
    ({"place": "Reitz"}, "Row 2: give the event a name."),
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
    drawn = _sheet(answer.text)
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
    assert answer.status_code == 409 and "tests changed the cost to $500.00 after you opened this page" in answer.text and 'value="10"' in answer.text
    assert float(_plan()[0]["estimated_cost"]) == 500.0


def test_a_row_naming_another_committees_event_never_touches_it(visit):
    theirs = _planned("Case Night", "2027-02-12", 320.0, committee=OTHER_COMMITTEE)
    browser = visit("vp")
    answer = _save(browser, lambda rows: rows[0].update(id=str(theirs), title="Mine now", remove=False))
    assert answer.status_code == 303 and [r["title"] for r in _plan()] == ["Mine now"], "it is a new event of their own"
    _save(browser, lambda rows: rows[1].update(id=str(theirs), title="Gone", remove=True))
    assert [r["title"] for r in _plan(committee=OTHER_COMMITTEE)] == ["Case Night"]


@pytest.mark.parametrize("back", ["/events/plan?semester=Fall+2024&as=sheet", "/events/plan?semester=junk&as=sheet", "/committee/plan?semester=Spring+2027",
                                  "https://elsewhere.example/events/plan?semester=Spring+2027", ""])
def test_a_save_for_a_semester_nobody_can_plan_is_refused(visit, back):
    """Never saved into another semester instead: the one that was open when it was typed, or nothing."""
    answer = visit("vp").post(SAVE, data=ONE | {"back": back})
    assert answer.status_code == 409 and _nothing_stored() and _plan("Fall 2024") == []


def test_a_form_with_too_many_rows_is_refused(visit):
    fields = {"back": NEXT_SHEET} | {f"title-{n}": f"Event {n}" for n in range(page_module.MOST_ROWS + 1)}
    assert visit("vp").post(SAVE, data=fields).status_code == 400
    assert _nothing_stored()


def test_with_the_route_naming_another_committee_the_backend_still_refuses(visit, monkeypatch):
    real = eventplan.open_book

    def elsewhere(identity, asked, session=None, today=None):
        book = real(identity, asked, session, today)
        book.committee_id = OTHER_COMMITTEE
        return book

    monkeypatch.setattr(eventplan, "open_book", elsewhere)
    answer = visit("vp").post(SAVE, data=ONE)
    assert answer.status_code == 403 and "Nothing was changed." in answer.text
    assert _nothing_stored()


def test_a_save_that_fails_says_so(visit, monkeypatch):
    monkeypatch.setattr(repo, "save_planned_event", lambda *a, **k: (UpdateResult(error="The database did not answer."), None))
    answer = _save(visit("vp"), _type({"title": "Bowling"}))
    assert answer.status_code == 502 and "The database did not answer." in answer.text


def test_the_limits_on_the_page_are_the_planners(visit):
    page = visit("vp").get(NEXT_SHEET).text
    assert f'maxlength="{event_ideas.MAX_TITLE}"' in page and f'maxlength="{event_ideas.MAX_NOTE}"' in page
    first, last = event_ideas.guess_window(NEXT)
    assert f'min="{first}" max="{last}"' in page


# --- Nobody asks for a budget here -------------------------------------------------------


@pytest.mark.parametrize("person", ["vp", "member", "president", "treasurer", "admin"])
def test_there_is_no_way_to_ask_for_a_budget(visit, person):
    """The treasurer sets every budget and a VP keeps to it (Mason, 2026-12-23). The old address takes nothing from anyone."""
    answer = visit(person).post(OLD + "/request", data={"amount": "2500", "reason": "Two more socials than last spring."})
    assert answer.status_code in (404, 405)


@pytest.mark.parametrize("address", ["/committee", "/committee/transactions", PAGE, NEXT_SHEET, "/events/plan", "/assistant"])
def test_no_vp_page_offers_or_mentions_a_request(visit, address):
    page = visit("vp").get(address)
    assert page.status_code == 200
    for words in ("budget request", "request a budget", "ask for your budget", "send to the treasurer", "/plan/request"):
        assert words not in page.text.lower(), f"{address} says {words!r}"


# --- Which view the page opens on --------------------------------------------------------------


def test_the_term_is_over_the_day_after_its_last_day(monkeypatch):
    import freshterm

    terms = repo.load_bundle().terms
    start, end = date_range_for_semester(terms, NOW)
    real = freshterm.pace.term_clock
    for day, over in ((pd.Timestamp(end) - pd.Timedelta(days=3), False), (pd.Timestamp(end) + pd.Timedelta(days=1), True)):
        monkeypatch.setattr(freshterm.pace, "term_clock", lambda t, s, day=day: real(t, s, as_of=day))
        assert freshterm.term_over(terms, NOW) is over, day
    assert freshterm.term_over(terms, None) is False and freshterm.term_over(terms, "Spring 2099") is False
