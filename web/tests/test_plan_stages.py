"""
Who runs a planned event, how far along it is, what has been asked for, and sending it to the calendar
(Mason, January 2027, after the meeting with the membership VPs).

What every VP sees of another committee's event is its name, date, time, place, committee and stage. Its cost, its
notes, its owner and how many people are expected stay with that committee and the treasurer.
"""

from __future__ import annotations

import html
import re

import pandas as pd
import pytest

import clubevents
import data
import eventplan
import sentplans
from ais_fmd.data import repositories as repo

from .conftest import OTHER_COMMITTEE, OWN_COMMITTEE
from .test_my_plan import NEXT, NEXT_SHEET, SAVE, _plan, _planned, _save, _sheet, _type, _wipe

HERE = "/events/plan?semester=Spring+2027&month=2027-02"
SEND = "/events/plan/send"
FEB = "/events?semester=Spring+2027&month=2027-02"
STORED = ("owner", "stage", "room_requested", "marketing_requested")


@pytest.fixture(autouse=True)
def _sample_data():
    data.backend()
    _wipe()
    yield
    _wipe()


@pytest.fixture
def secret() -> int:
    """Another committee's event, sent, with everything filled in that is not for every VP."""
    return _planned("Case Workshop", "2027-02-16", 777.0, committee=OTHER_COMMITTEE, note="Ask the dean first", owner="Zed Quill", expected_attendance=333,
                    start_time="18:00", end_time="19:30", location="Hough Hall", stage="calendar", room_requested=True)


def _words(text: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())


def _form(browser, ref: str) -> dict:
    """The event's form as it was drawn."""
    form = browser.get(f"{HERE}&open={ref}").text.split('id="editform"', 1)[1].split("</form>")[0]
    out = {}
    for box in re.findall(r"<input[^>]*>", form):
        name, value = re.search(r'name="(\w+)"', box), re.search(r' value="([^"]*)"', box)
        if name and not name.group(1).startswith("item_") and (not re.search(r'type="(radio|checkbox)"', box) or " checked" in box):
            out[name.group(1)] = html.unescape(value.group(1)) if value else ""
    return out | {"note": ""}


def _stored(title: str, committee: int = OWN_COMMITTEE) -> tuple:
    return next(tuple(r[k] for k in STORED) for r in _plan(committee=committee) if r["title"] == title)


# --- The event's own form ----------------------------------------------------------------


def test_the_form_keeps_who_how_far_and_what_was_asked_for(visit):
    pid = _planned("Bowling", "2027-02-12", 320.0)
    browser = visit("vp")
    drawn = _form(browser, f"p:{pid}")
    assert (drawn["owner"], drawn["stage"]) == ("", "idea") and "room" not in drawn and "marketing" not in drawn
    answer = browser.post(SAVE.replace("sheet", "save"), data=drawn | {"owner": "  Ana   R ", "stage": "final", "room": "1"})
    assert answer.status_code == 303 and _stored("Bowling") == ("Ana R", "final", True, False)
    page = browser.get(HERE).text
    assert "Saved Bowling. Other VPs can see it in Events." in page
    assert 'class="pc-chip is-planned st-final"' in page and 'aria-label="Finalized: Bowling, Fri Feb 12, $320, room requested, owner Ana R' in page
    assert '<option value="Ana R">' in page, "the next event can pick them"
    again = _form(browser, f"p:{pid}")
    assert (again["owner"], again["stage"], again["room"]) == ("Ana R", "final", "1")
    # Emptied and unticked, they are gone.
    assert browser.post("/events/plan/save", data={k: v for k, v in again.items() if k != "room"} | {"owner": "", "stage": "idea"}).status_code == 303
    assert _stored("Bowling") == ("", "idea", False, False)


def test_undo_puts_back_who_and_how_far(visit):
    pid = _planned("Bowling", "2027-02-12", 320.0, owner="Ana", stage="idea", marketing_requested=True)
    browser = visit("vp")
    drawn = _form(browser, f"p:{pid}")
    browser.post("/events/plan/save", data={k: v for k, v in drawn.items() if k != "marketing"} | {"owner": "Ben", "stage": "calendar"})
    assert _stored("Bowling") == ("Ben", "calendar", False, False)
    browser.post("/events/plan/undo", data={"back": HERE})
    assert _stored("Bowling") == ("Ana", "idea", False, True)


def test_a_form_left_open_from_before_stages_leaves_them_alone(visit):
    pid = _planned("Bowling", "2027-02-12", 320.0, owner="Ana", stage="final", room_requested=True)
    browser = visit("vp")
    drawn = {k: v for k, v in _form(browser, f"p:{pid}").items() if k not in ("owner", "stage", "room", "marketing")}
    assert browser.post("/events/plan/save", data=drawn | {"title": "Bowling Night"}).status_code == 303
    assert _stored("Bowling Night") == ("Ana", "final", True, False)


@pytest.mark.parametrize("bad, status", [({"stage": "someday"}, 400), ({"stage": ""}, 400), ({"owner": "x" * 61}, 422)])
def test_what_the_form_refuses(visit, bad, status):
    pid = _planned("Bowling", "2027-02-12", 320.0)
    browser = visit("vp")
    assert browser.post("/events/plan/save", data=_form(browser, f"p:{pid}") | bad).status_code == status
    assert _stored("Bowling") == ("", "idea", False, False)


# --- The spreadsheet ---------------------------------------------------------------------


def test_the_spreadsheet_keeps_them_too(visit):
    browser = visit("vp")
    answer = _save(browser, _type({"title": "Bowling", "day": "2027-02-12", "owner": "Ana", "stage": "calendar", "marketing": "1"}, {"title": "Picnic"}))
    assert answer.status_code == 303
    assert _stored("Bowling") == ("Ana", "calendar", False, True) and _stored("Picnic") == ("", "idea", False, False)
    assert "added 2 events. 1 event is on the Events calendar for every VP." in browser.get(NEXT_SHEET).text
    rows = _sheet(browser.get(NEXT_SHEET).text)
    assert (rows[0]["owner"], rows[0]["stage"], rows[0]["room"], rows[0]["marketing"]) == ("Ana", "calendar", "", "1")
    _save(browser, lambda rows: rows[0].update(marketing="", stage="final"))
    assert _stored("Bowling") == ("Ana", "final", False, False)


def test_sending_from_the_spreadsheet_saves_what_was_typed_with_it(visit):
    _planned("Bowling", "2027-02-12", 320.0)
    _planned("Trivia", "2027-02-19", 50.0)
    browser = visit("vp")

    def change(rows):
        rows[0].update(pick=True, cost="400")
        rows[1].update(owner="Ben")
    assert _save(browser, change, send="1").status_code == 303
    assert _stored("Bowling")[1] == "calendar" and _stored("Trivia") == ("Ben", "idea", False, False)
    assert {r["title"]: float(r["estimated_cost"]) for r in _plan()} == {"Bowling": 400.0, "Trivia": 50.0}
    # Saved without pressing Send, a tick does nothing.
    _save(browser, lambda rows: rows[1].update(pick=True))
    assert _stored("Trivia")[1] == "idea"


def test_an_event_with_no_date_cannot_go_on_the_calendar(visit):
    _planned("Someday", None, 10.0)
    browser = visit("vp")
    answer = _save(browser, lambda rows: rows[0].update(pick=True), send="1")
    assert answer.status_code == 422 and "give it a date before it goes on the calendar" in answer.text
    [row] = _plan()
    answer = browser.post(SEND, data={"back": HERE, "pick": str(row["planned_event_id"])})
    assert answer.status_code == 303 and "Give Someday a date before it goes on the calendar" in browser.get(HERE).text
    assert _stored("Someday")[1] == "idea"


def test_two_vps_edits_to_an_owner_and_a_stage_both_stay(visit):
    """One sets the owner while the other has the sheet open and sets the stage."""
    pid = _planned("Bowling", "2027-02-12", 320.0)
    browser = visit("vp")

    def change(rows):
        repo.save_planned_event(OWN_COMMITTEE, NEXT, {"planned_event_id": pid, "owner": "Ben"}, (OWN_COMMITTEE,), "ben@example.test")
        rows[0]["stage"] = "final"
    assert _save(browser, change).status_code == 303
    assert _stored("Bowling") == ("Ben", "final", False, False)


# --- Sending from the list ---------------------------------------------------------------


@pytest.mark.parametrize("person", ["vp", "treasurer", "admin"])
def test_ticked_events_are_sent_and_undo_takes_them_back(visit, person):
    a, b = _planned("Bowling", "2027-02-12", 320.0, owner="Ana"), _planned("Trivia", "2027-02-19", 50.0)
    back = HERE if person == "vp" else f"{HERE}&committee={OWN_COMMITTEE}"
    browser = visit(person)
    assert f'name="pick" value="{a}"' in browser.get(back).text
    answer = browser.post(SEND, data={"back": back, "pick": [str(a), str(b)]})
    assert answer.status_code == 303 and answer.headers["location"].endswith("#yourplan")
    assert _stored("Bowling") == ("Ana", "calendar", False, False) and _stored("Trivia")[1] == "calendar"
    page = browser.get(back).text
    assert "2 events are on the Events calendar for every VP." in page and f'name="pick" value="{a}"' not in page
    browser.post("/events/plan/undo", data={"back": back})
    assert _stored("Bowling") == ("Ana", "idea", False, False) and _stored("Trivia")[1] == "idea"


def test_only_someone_who_edits_this_plan_can_send_from_it(visit, secret):
    mine = _planned("Bowling", "2027-02-12", 320.0)
    theirs = _planned("Their idea", "2027-02-20", 5.0, committee=OTHER_COMMITTEE)
    for person in ("president", "member"):
        assert visit(person).post(SEND, data={"back": f"{HERE}&committee={OWN_COMMITTEE}", "pick": str(mine)}).status_code == 403
        assert 'name="pick"' not in visit(person).get(f"{HERE}&committee={OWN_COMMITTEE}").text
    vp = visit("vp")
    assert vp.post(SEND, data={"back": f"{HERE}&committee={OTHER_COMMITTEE}", "pick": str(theirs)}).status_code == 403
    assert vp.post(SEND, data={"back": HERE, "pick": [str(mine), str(theirs)]}).status_code == 409
    assert vp.post(SEND, data={"back": HERE, "pick": "all"}).status_code == 400
    assert _stored("Bowling")[1] == "idea" and _stored("Their idea", OTHER_COMMITTEE)[1] == "idea"


# --- What every VP sees ------------------------------------------------------------------


@pytest.mark.parametrize("view", ["", "&view=list"])
def test_a_sent_event_is_on_every_vps_calendar_without_what_stays_with_its_committee(visit, secret, view):
    _planned("Still an idea", "2027-02-17", 5.0, committee=OTHER_COMMITTEE)
    browser = visit("vp")
    page = browser.get(FEB + view).text
    opened = browser.get(f"{FEB}{view}&plan={secret}").text
    assert "Case Workshop" in page and "Not final yet" in page
    panel = _words(opened.split('id="eventpanel"', 1)[1].split("</dialog>")[0])
    assert "Tuesday, Feb 16, 6:00 PM to 7:30 PM" in panel and "Hough Hall" in panel and "On calendar. Details may still change." in panel
    for text in (page, opened, browser.get(HERE).text):
        for kept in ("777", "Ask the dean", "Zed", "333", "Still an idea", f"open=p%3A{secret}"):
            assert kept not in text, kept


def test_finalized_says_so(visit):
    pid = _planned("Case Workshop", "2027-02-16", 777.0, committee=OTHER_COMMITTEE, stage="final")
    page = visit("vp").get(f"{FEB}&plan={pid}").text
    assert "Finalized" in page and "Not final yet" not in page


def test_a_member_does_not_see_plans_and_a_made_up_one_says_so(visit, secret):
    member = visit("member")
    assert "Case Workshop" not in member.get(FEB).text and "Case Workshop" not in member.get(f"{FEB}&plan={secret}").text
    assert "no longer on the calendar" in visit("vp").get(f"{FEB}&plan=999999").text


def test_only_its_own_committee_and_the_treasurer_can_open_it_in_the_plan(visit, secret):
    mine = _planned("Bowling", "2027-02-12", 320.0, stage="calendar")
    assert f"open=p%3A{mine}" in visit("vp").get(f"{FEB}&plan={mine}").text
    assert f"committee={OTHER_COMMITTEE}&amp;open=p%3A{secret}" in visit("treasurer").get(f"{FEB}&plan={secret}").text


def test_a_vps_own_committee_filter_leaves_the_others_out(visit, secret):
    _planned("Bowling", "2027-02-12", 320.0, stage="calendar")
    page = visit("vp").get(FEB + "&show=mine").text
    assert "Bowling" in page and "Case Workshop" not in page


def test_an_event_on_the_club_calendar_already_is_not_shown_twice(visit, secret, monkeypatch):
    real = repo.load_events()
    row = dict.fromkeys(real.columns) | {
        "event_id": 990001, "event_date": "2027-02-16", "title": "Case Workshop", "committee_id": OTHER_COMMITTEE, "source": "test",
        "external_key": clubevents.events_domain.Event(event_date=clubevents.date(2027, 2, 16), title="Case Workshop").key,
        "term_id": None}
    monkeypatch.setattr(repo, "load_events", lambda term_id=None: pd.DataFrame([row]))
    assert sentplans.load(repo.load_events()) == []
    monkeypatch.setattr(repo, "load_events", lambda term_id=None: real)
    assert [s.id for s in sentplans.load(real)] == [secret]


def test_the_plan_shows_what_others_sent_as_theirs(visit, secret):
    page = visit("vp").get(HERE).text
    chip = page.split(f'data-id="x:{secret}"', 1)[1].split("</div>")[0]
    assert "6 PM, Consulting" in _words(chip) or "6 PM" in chip
    assert f"plan={secret}" in chip and 'draggable="true"' not in chip and "data-opens-panel" not in chip
    assert "Case Workshop" not in page.split('id="yourplan"', 1)[1], "it isn't in this committee's own list or total"


def test_an_idea_made_from_a_club_calendar_event_counts_as_on_the_calendar(visit):
    from ais_fmd.domain import plan_costs
    pid = _planned("Bowling", "2027-02-12", 320.0, suggestion_key=plan_costs.club_key(1))
    page = visit("vp").get(f"{HERE}&open=p:{pid}").text
    assert 'st-calendar"' in page and 'value="calendar" checked' in page and '<input type="radio" name="stage" value="idea"' not in page
    assert eventplan.plan_details.stage_of({"suggestion_key": plan_costs.club_key(1), "stage": "idea"}) == "calendar"
