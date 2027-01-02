"""
Membership and Consulting each have two VPs, who may both have the plan open (Mason, 2026-12-26).

Neither may lose the other's work without being told. Changes to different events, or to different
cells of one event, both stay. The same cell changed twice is asked about. And each save goes by the
plan as it is stored, not by what this copy of the site read a minute ago: the host may run several.
"""

from __future__ import annotations

import html
import re

import pytest

import data
import eventplan
import identity as who
import plansheet
from ais_fmd.auth import Identity, Role
from ais_fmd.data import repositories as repo

from .conftest import OWN_COMMITTEE, session_cookie
from .test_my_plan import NEXT, NEXT_SHEET, SAVE, _plan, _planned, _sheet, _wipe

ANA = Identity(email="ana@example.test", role=Role.OFFICER, committee_id=OWN_COMMITTEE)
BEN = Identity(email="ben@example.test", role=Role.OFFICER, committee_id=OWN_COMMITTEE)
PLANNER = "/events/plan"
BACK = eventplan.Asked(semester=NEXT).href()


@pytest.fixture(autouse=True)
def _sample_data():
    data.backend()
    _wipe()
    yield
    _wipe()


@pytest.fixture
def ana(client):
    client.cookies.set("fmd_session", session_cookie({who.SESSION_SAMPLE: who.to_session(ANA, "sample")}))
    return client


def _ben(event: int | None = None, **changes) -> int:
    """
    The other VP saves, through another copy of the site: this one is not told, so whatever it
    remembers of the plan stays as it was.
    """
    sent = changes if event is None else {"planned_event_id": event} | changes
    result, planned_id = data.backend().save_planned_event(OWN_COMMITTEE, NEXT, sent, (OWN_COMMITTEE,), BEN.email)
    assert not result.error, result.error
    return int(planned_id or event)


def _ben_removes(event: int) -> None:
    assert not data.backend().delete_planned_event(event, (OWN_COMMITTEE,), BEN.email).error


def _fields(text: str) -> dict:
    """The spreadsheet as Ana's browser would send it back."""
    rows = _sheet(text)
    out = {"back": NEXT_SHEET}
    for at, row in enumerate(rows):
        boxes = ("remove", "pick", *plansheet.TICKS)
        out |= {f"{name}-{at}": value for name, value in row.items() if name not in boxes}
        out |= {f"{name}-{at}": "1" for name in boxes if row.get(name)}
    return out


def _editor(text: str) -> dict:
    """The planner's editor as it was drawn, ready to send."""
    form = html.unescape(text[text.index('id="editform"'):].split("</form>")[0])
    out = dict(re.findall(r'<input[^>]*name="(back|ref|seen|title|day|start|end|place|people|rough)"[^>]*value="([^"]*)"', form))
    return out | {"note": re.search(r'name="note"[^>]*>([^<]*)<', form).group(1)}


def _costs() -> dict[str, float]:
    return {str(r["title"]): float(r["estimated_cost"]) for r in _plan()}


# --- The spreadsheet -----------------------------------------------------------------------


def test_changes_to_two_events_both_stay(ana):
    bowling, trivia = _planned("Bowling", "2027-02-12", 320.0), _planned("Trivia", "2027-03-05", 100.0)
    sent = _fields(ana.get(NEXT_SHEET).text)
    _ben(trivia, estimated_cost=150.0)
    _ben(title="Picnic", event_date="2027-04-02", estimated_cost=80.0, source="manual")
    assert ana.post(SAVE, data=sent | {"cost-0": "400"}).status_code == 303
    assert _costs() == {"Bowling": 400.0, "Trivia": 150.0, "Picnic": 80.0} and bowling


def test_changes_to_two_cells_of_one_event_both_stay(ana):
    bowling = _planned("Bowling", "2027-02-12", 320.0)
    sent = _fields(ana.get(NEXT_SHEET).text)
    _ben(bowling, event_date="2027-02-19")
    assert ana.post(SAVE, data=sent | {"cost-0": "400"}).status_code == 303
    [row] = _plan()
    assert str(row["event_date"])[:10] == "2027-02-19" and float(row["estimated_cost"]) == 400.0


def test_a_place_the_other_added_stays_and_one_both_gave_is_asked_about(ana):
    bowling = _planned("Bowling", "2027-02-12", 320.0)
    sent = _fields(ana.get(NEXT_SHEET).text)
    _ben(bowling, location="Reitz Union", start_time="19:00")
    asked = ana.post(SAVE, data=sent | {"place-0": "Palomino"})
    assert asked.status_code == 409 and "ben@example.test changed the location to Reitz Union after you opened this page" in html.unescape(asked.text)
    assert ana.post(SAVE, data=_fields(asked.text)).status_code == 303
    [row] = _plan()
    assert (row["location"], row["start_time"]) == ("Palomino", "19:00")


def test_the_same_cell_changed_by_both_is_asked_about_and_the_second_save_goes_through(ana):
    bowling, _ = _planned("Bowling", "2027-02-12", 320.0), _planned("Trivia", "2027-03-05", 100.0)
    sent = _fields(ana.get(NEXT_SHEET).text)
    _ben(bowling, estimated_cost=500.0)
    _ben(title="Picnic", event_date="2027-04-02", estimated_cost=80.0, source="manual")
    asked = ana.post(SAVE, data=sent | {"cost-0": "400", "cost-1": "120"})
    text = html.unescape(asked.text)
    assert asked.status_code == 409 and "ben@example.test changed the cost to $500.00 after you opened this page" in text
    assert _costs() == {"Bowling": 500.0, "Trivia": 100.0, "Picnic": 80.0}, "nothing is saved until she has seen it"
    again = _fields(asked.text)
    assert (again["cost-0"], again["cost-1"]) == ("400", "120") and "Picnic" in again.values()
    assert ana.post(SAVE, data=again).status_code == 303
    assert _costs() == {"Bowling": 400.0, "Trivia": 120.0, "Picnic": 80.0}


def test_an_event_the_other_removed_does_not_come_back_by_itself(ana):
    bowling, _ = _planned("Bowling", "2027-02-12", 320.0), _planned("Trivia", "2027-03-05", 100.0)
    sent = _fields(ana.get(NEXT_SHEET).text)
    _ben_removes(bowling)
    assert ana.post(SAVE, data=sent | {"cost-1": "120"}).status_code == 303
    assert _costs() == {"Trivia": 120.0}


def test_an_event_removed_while_it_was_being_changed_is_asked_about(ana):
    bowling = _planned("Bowling", "2027-02-12", 320.0)
    sent = _fields(ana.get(NEXT_SHEET).text)
    _ben_removes(bowling)
    asked = ana.post(SAVE, data=sent | {"cost-0": "400"})
    assert asked.status_code == 409 and "Bowling was taken off the plan after you opened this page" in asked.text and _plan() == []
    assert ana.post(SAVE, data=_fields(asked.text)).status_code == 303 and _costs() == {"Bowling": 400.0}


def test_removing_an_event_the_other_just_changed_is_asked_about(ana):
    bowling = _planned("Bowling", "2027-02-12", 320.0)
    sent = _fields(ana.get(NEXT_SHEET).text)
    _ben(bowling, estimated_cost=500.0)
    asked = ana.post(SAVE, data=sent | {"remove-0": "1"})
    assert asked.status_code == 409 and _costs() == {"Bowling": 500.0}
    assert ana.post(SAVE, data=_fields(asked.text)).status_code == 303 and _plan() == []


# --- The planner ---------------------------------------------------------------------------


def test_an_edit_over_the_others_is_asked_about_and_the_second_save_goes_through(ana):
    bowling = _planned("Bowling", "2027-02-12", 320.0)
    sent = _editor(ana.get(BACK + f"&open=p:{bowling}").text)
    _ben(bowling, estimated_cost=500.0, event_date="2027-02-19")
    asked = ana.post(PLANNER + "/save", data=sent | {"title": "Bowling night"})
    text = html.unescape(asked.text)
    assert asked.status_code == 409 and "ben@example.test changed this event after you opened it" in text
    assert "It now says Bowling, Fri Feb 19, $500.00." in text and _costs() == {"Bowling": 500.0}
    again = _editor(asked.text)
    assert again["title"] == "Bowling night", "what she typed is still there"
    assert ana.post(PLANNER + "/save", data=again).status_code == 303 and _costs() == {"Bowling night": 320.0}


def test_an_edit_nobody_else_touched_saves_at_once(ana):
    bowling = _planned("Bowling", "2027-02-12", 320.0)
    sent = _editor(ana.get(BACK + f"&open=p:{bowling}").text)
    _ben(title="Picnic", event_date="2027-04-02", estimated_cost=80.0, source="manual")
    assert ana.post(PLANNER + "/save", data=sent | {"rough": "350"}).status_code == 303
    assert _costs() == {"Bowling": 350.0, "Picnic": 80.0}


def test_undo_does_not_take_back_what_the_other_did_since(ana):
    bowling = _planned("Bowling", "2027-02-12", 320.0)
    assert ana.post(PLANNER + "/move", data={"back": BACK, "id": f"p:{bowling}", "date": "2027-02-15"}).status_code == 303
    _ben(bowling, event_date="2027-02-19")
    answer = ana.post(PLANNER + "/undo", data={"back": BACK})
    assert "ben@example.test has changed Bowling since, so it was left as it is." in html.unescape(ana.get(answer.headers["location"]).text)
    assert str(_plan()[0]["event_date"])[:10] == "2027-02-19"


def test_what_the_other_skipped_stays_skipped(ana):
    ana.get(BACK)
    held = {"budget_share": 0.7, "dismissed_keys": ["one"]}
    assert not data.backend().save_event_plan_settings(OWN_COMMITTEE, NEXT, held, (OWN_COMMITTEE,), BEN.email).error
    try:
        book = eventplan.open_book(ANA, eventplan.Asked(semester=NEXT), {})
        assert book.dismissed == {"one"} and book.saved_share == 0.7
    finally:
        repo.save_event_plan_settings(OWN_COMMITTEE, NEXT, {"budget_share": 0.8, "dismissed_keys": []}, (OWN_COMMITTEE,), "tests")


@pytest.mark.parametrize("address", [NEXT_SHEET, BACK])
def test_opening_the_page_again_shows_what_the_other_saved(ana, monkeypatch, address):
    import memo

    monkeypatch.setattr(memo, "KEEP_SECONDS", 120.0)
    assert "Picnic" not in ana.get(address).text
    _ben(title="Picnic", event_date=str(eventplan.open_book(ANA, eventplan.Asked(semester=NEXT), {}).window[0]), estimated_cost=80.0, source="manual")
    assert "Picnic" in ana.get(address).text
