"""The events as a spreadsheet to keep: the club's own layout, each event once, and nobody else's plan in a VP's copy."""

from __future__ import annotations

import io

import openpyxl
import pandas as pd
import pytest

import data
import schedulebook
from ais_fmd.config.categories import committee_name
from ais_fmd.data import repositories as repo
from ais_fmd.domain import events as events_domain
from ais_fmd.domain import plan_costs, plan_details

from .conftest import OTHER_COMMITTEE, OWN_COMMITTEE
from .test_event_plan import _a_fixed_today, _sample_again, history  # noqa: F401 - fixtures

SHEET = "/events/schedule.xlsx"
SEMESTER = "Fall 2026"
FIELDS = ["event_id", "external_key", "term_id", "event_date", "title", "start_time", "end_time", "location", "owner", "audience",
          "status", "committee_id", "attendance", "description"]


def _club(number: int, day: str, title: str, committee: int = OWN_COMMITTEE, **more) -> dict:
    return dict.fromkeys(FIELDS) | {"event_id": number, "external_key": f"{day}|{title.lower()}", "term_id": "FA26", "event_date": day,
                                    "title": title, "committee_id": committee} | more


def _idea(day: str | None, title: str, committee: int = OWN_COMMITTEE, **more) -> dict:
    return {"event_date": day, "title": title, "committee_id": committee, "semester": SEMESTER, "suggestion_key": None, "note": None,
            "estimated_cost": None, "expected_attendance": None, "start_time": None, "end_time": None, "location": None} | more


@pytest.fixture
def term(monkeypatch):
    """Four club events and four plans in Fall 2026, two of which are the same event as one on the calendar."""
    data.backend()
    events = pd.DataFrame([
        _club(1, "2026-10-13", "Bowling Night", start_time="19:00", end_time="21:30", location="The lanes", status="On Calendar",
              attendance=31, audience="General Body", owner="A VP", description="Shoes included"),
        _club(2, "2026-10-14", "Case Night", OTHER_COMMITTEE), _club(3, "2026-10-20", "=HYPERLINK(\"x\")"), _club(4, "2026-09-01", "Kickoff"),
    ])
    plans = pd.DataFrame([
        _idea("2026-10-13", "Bowling", suggestion_key=plan_costs.club_key(1), estimated_cost=320.5, expected_attendance=40, note="Two lanes"),
        _idea("2026-09-01", "Kickoff", estimated_cost=60),
        _idea("2026-11-03", "Movie Night", estimated_cost=90, start_time="20:00", location="Reitz"),
        _idea("2026-11-04", "Their secret dinner", OTHER_COMMITTEE, estimated_cost=700), _idea(None, "No day yet"),
    ])
    asked = []

    def load(own=None, semester=None):
        asked.append(own)
        return plans if own is None else plans[plans["committee_id"].isin(own)]

    monkeypatch.setattr(repo, "load_events", lambda term_id=None: events)
    monkeypatch.setattr(repo, "load_planned_events", load)
    monkeypatch.setattr(repo, "load_shared_plans", lambda semester=None: plan_details.shared(pd.DataFrame([
        _idea("2026-11-12", "Their trivia", OTHER_COMMITTEE, planned_event_id=9, stage="final", owner="Ana", note="Their note",
              estimated_cost=640, expected_attendance=77, location="Hub", start_time="18:00"),
        _idea("2026-11-04", "Their secret dinner", OTHER_COMMITTEE, planned_event_id=8, stage="idea"),
        _idea("2026-11-05", "My own, sent", planned_event_id=7, stage="final")])))
    return asked


def _rows(content: bytes) -> dict[str, dict]:
    sheet = openpyxl.load_workbook(io.BytesIO(content))[SEMESTER]
    names = [c.value for c in sheet[2]]
    return {row[2]: dict(zip(names, row)) for row in sheet.iter_rows(min_row=3, values_only=True) if row[2]}


def test_it_is_laid_out_like_the_clubs_own_sheet(visit, term):
    answer = visit("treasurer").get(SHEET, params={"semester": SEMESTER})
    assert answer.status_code == 200 and 'filename="AIS Event Schedule 20' in answer.headers["content-disposition"]
    book = openpyxl.load_workbook(io.BytesIO(answer.content))
    sheet = book[SEMESTER]
    assert sheet["B1"].value == "Fall 2026 AIS Event Schedule" and book.active.title == SEMESTER
    assert [c.value for c in sheet[2]][:5] == [None, "Week/Date", "Event Title", "Notes", "Progress"]
    assert [sheet.cell(n, 2).value for n in range(3, 8)] == ["Week of Aug 30", "Tue, Sep 1", "Week of Oct 11", "Tue, Oct 13", "Wed, Oct 14"]
    bowling = _rows(answer.content)["Bowling Night"]
    assert (bowling["Start Time"], bowling["End Time"], bowling["Attendance"], bowling["Progress"]) == ("7:00 PM", "9:30 PM", 31, "On Calendar")
    assert (bowling["Estimated Cost"], bowling["Attendance Estimate"], bowling["Notes"]) == (320.5, 40, "Two lanes")


def test_each_event_is_there_once_and_a_title_is_never_a_formula(visit, term):
    content = visit("treasurer").get(SHEET).content
    rows = _rows(content)
    assert set(rows) == {"Kickoff", "Bowling Night", "Case Night", '=HYPERLINK("x")', "Movie Night", "Their secret dinner"}
    assert rows["Kickoff"]["Estimated Cost"] == 60 and rows["Movie Night"]["Progress"] == schedulebook.PLANNED
    sheet = openpyxl.load_workbook(io.BytesIO(content))[SEMESTER]
    assert [c.data_type for c in sheet["C"] if str(c.value).startswith("=")] == ["s"]


def test_the_site_can_read_it_back(visit, term):
    terms = repo.load_bundle().terms
    found = events_domain.parse_schedule_workbook(visit("treasurer").get(SHEET).content, "backup.xlsx", terms)
    by_title = {e.title: e for e in found.events}
    bowling = by_title["Bowling Night"]
    assert len(found.events) == 6 and SEMESTER in found.sheets_read and not found.skipped_outside_term
    assert (bowling.event_date.isoformat(), bowling.attendance, bowling.location, bowling.status) == ("2026-10-13", 31, "The lanes", "On Calendar")


def test_a_vps_copy_has_their_own_plan_and_the_club_calendar(visit, term):
    rows = _rows(visit("vp").get(SHEET).content)
    assert "Movie Night" in rows and "Case Night" in rows and "Their secret dinner" not in rows
    assert term == [(OWN_COMMITTEE,)] and rows["Case Night"]["Committee"] == committee_name(OTHER_COMMITTEE)
    sent = rows["Their trivia"]
    assert (sent["Progress"], sent["Location"], sent["Start Time"], sent["Committee"]) == ("Finalized", "Hub", "6:00 PM", committee_name(OTHER_COMMITTEE))
    assert not any(sent[kept] for kept in ("Owner", "Notes", "Estimated Cost", "Attendance Estimate")), "what stays with that committee"
    assert "My own, sent" not in rows, "their own comes from their own plan"


def test_a_member_gets_the_club_calendar_without_any_plan(visit, term):
    rows = _rows(visit("member").get(SHEET).content)
    assert term == [] and "Movie Night" not in rows and rows["Bowling Night"]["Estimated Cost"] is None


@pytest.mark.parametrize("person", ["vp", "treasurer", "president"])
@pytest.mark.parametrize("page", ["/events/plan", "/events"])
def test_the_plan_and_the_calendar_offer_it(visit, history, person, page):
    assert 'href="/events/schedule.xlsx?semester=' in visit(person).get(page).text


def test_with_no_events_it_says_so(visit, monkeypatch):
    data.backend()
    monkeypatch.setattr(repo, "load_events", lambda term_id=None: pd.DataFrame(columns=FIELDS))
    monkeypatch.setattr(repo, "load_planned_events", lambda *_: pd.DataFrame())
    answer = visit("treasurer").get(SHEET)
    assert answer.status_code == 404 and "There are no events to download." in answer.text

