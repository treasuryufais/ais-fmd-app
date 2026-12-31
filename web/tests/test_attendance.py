"""Events > Attendance: who may save a number, which events are listed, and what happens to the number."""

from __future__ import annotations

import re
from datetime import date

import pandas as pd
import pytest

import attendance
import data
from ais_fmd.auth import Identity, Role
from ais_fmd.data import repositories as repo
from ais_fmd.domain import events as events_domain
from ais_fmd.domain.terms import term_id_for_semester

from .conftest import OTHER_COMMITTEE, OWN_COMMITTEE, PEOPLE

PAGE = "/events/attendance"
FALL, SPRING = "Fall 2026", "Spring 2026"
TODAY = date(2026, 10, 28)
SOCIAL, THEIRS, GBM, LATER, NOTE, LAST = "Halloween Social", "Case Night", "GBM 4", "Sushi Social", "VP Apps Close", "GBM 2"


def _wipe() -> None:
    with data.backend()._connect() as connection:  # noqa: SLF001 - there is no shared call that deletes events
        connection.execute("DELETE FROM events")
        connection.commit()
    data.forget()


@pytest.fixture
def club(monkeypatch) -> dict[str, int]:
    """It is October 28: one event today, one before it with no number, one of another committee's, one to come."""
    monkeypatch.setattr(attendance, "campus_today", lambda: TODAY)
    data.backend()
    data.forget()
    terms = repo.load_bundle().terms

    def row(day, title, committee, semester, **more):
        return events_domain.Event(event_date=day, title=title, committee_id=committee, source="tests",
                                   term_id=term_id_for_semester(terms, semester), **more).as_row()

    stored = repo.sync_events([
        row(TODAY, SOCIAL, OWN_COMMITTEE, FALL, start_time="21:00", location="Salty Dog"),
        row(date(2026, 10, 20), GBM, OWN_COMMITTEE, FALL, start_time="Never"),
        row(date(2026, 9, 29), THEIRS, OTHER_COMMITTEE, FALL),
        row(date(2026, 11, 10), LATER, OWN_COMMITTEE, FALL),
        row(date(2026, 10, 1), NOTE, OWN_COMMITTEE, FALL),
        row(date(2026, 2, 3), LAST, OWN_COMMITTEE, SPRING),
    ], "tests")
    assert not stored.error
    data.forget()
    events = repo.load_events()
    yield dict(zip(events["title"], events["event_id"].astype(int)))
    _wipe()
    data.reseed()


def _came(title: str):
    data.forget()
    events = repo.load_events()
    row = events[events["title"] == title].iloc[0]
    count = None if pd.isna(row["attendance"]) else int(row["attendance"])
    return count, row["attendance_source"] if pd.notna(row["attendance_source"]) else None


def _save(client, event, number, was="", semester=FALL, **more):
    ref = event if isinstance(event, str) else f"e-{event}"
    return client.post(PAGE + "/save", data={"semester": semester, f"came-{ref}": number, f"was-{ref}": was} | more, follow_redirects=False)


# --- Who opens it, and what is listed ----------------------------------------------------


def test_a_vp_sees_only_their_own_events_with_todays_first(club, visit):
    text = visit("vp").get(PAGE).text
    assert SOCIAL in text and GBM in text and THEIRS not in text and NOTE not in text
    assert text.index(SOCIAL) < text.index(GBM)
    assert "Save today&#39;s number" in text or "Save today's number" in text
    assert "9 PM" in text and "Never" not in text
    assert f"came-e-{club[LATER]}" not in text          # it hasn't happened
    assert f"{SPRING} has 1 event with no number" in text


def test_the_treasurer_sees_every_committees_and_can_narrow_it(club, visit):
    client = visit("treasurer")
    assert THEIRS in client.get(PAGE).text
    assert THEIRS not in client.get(PAGE, params={"semester": FALL, "committee": OWN_COMMITTEE}).text


def test_the_president_reads_and_has_nothing_to_type_in(club, visit):
    text = visit("president").get(PAGE).text
    assert THEIRS in text and "came-e-" not in text and "Save numbers" not in text


def test_a_member_is_refused(club, visit):
    assert visit("member").get(PAGE).status_code == 403


def test_a_vp_naming_another_committee_is_refused(club, visit):
    assert visit("vp").get(PAGE, params={"committee": OTHER_COMMITTEE}).status_code == 403


# --- Saving ------------------------------------------------------------------------------


def test_a_vp_saves_todays_count(club, visit):
    client = visit("vp")
    answer = _save(client, club[SOCIAL], "42")
    assert answer.status_code == 303 and answer.headers["location"].startswith(PAGE)
    assert _came(SOCIAL) == (42, "Membership VP")
    assert f"{SOCIAL}: 42 came." in client.get(answer.headers["location"]).text


def test_several_at_once_and_only_the_ones_changed(club, visit):
    client = visit("treasurer")
    refs = {f"came-e-{club[GBM]}": "31", f"was-e-{club[GBM]}": "", f"came-e-{club[THEIRS]}": "", f"was-e-{club[THEIRS]}": ""}
    assert client.post(PAGE + "/save", data={"semester": FALL} | refs, follow_redirects=False).status_code == 303
    assert _came(GBM) == (31, "treasurer") and _came(THEIRS) == (None, None)


def test_a_number_can_be_taken_off_and_nobody_coming_is_a_number(club, visit):
    client = visit("vp")
    _save(client, club[GBM], "0")
    assert _came(GBM)[0] == 0
    _save(client, club[GBM], "", was="0")
    assert _came(GBM) == (None, None)


def test_a_vp_cannot_save_another_committees_event(club, visit):
    answer = _save(visit("vp"), club[THEIRS], "9")
    assert answer.status_code == 403 and "another committee" in answer.text
    assert _came(THEIRS) == (None, None)


def test_naming_another_committee_in_the_form_is_refused(club, visit):
    assert _save(visit("vp"), club[SOCIAL], "9", committee=str(OTHER_COMMITTEE)).status_code == 403
    assert _came(SOCIAL)[0] is None


@pytest.mark.parametrize("person", ["president", "member"])
def test_nobody_else_can_save(club, visit, person):
    assert _save(visit(person), club[SOCIAL], "9").status_code == 403
    assert _came(SOCIAL)[0] is None


def test_an_event_to_come_or_a_note_takes_no_number(club, visit):
    for title in (LATER, NOTE):
        assert _save(visit("treasurer"), club[title], "9").status_code == 409
        assert _came(title)[0] is None


@pytest.mark.parametrize("typed", ["about 30", "-4", "3.5", "20000"])
def test_what_is_not_a_count_is_said_and_kept_in_its_box(club, visit, typed):
    answer = _save(visit("vp"), club[SOCIAL], typed)
    assert answer.status_code == 409 and f'value="{typed}"' in answer.text and "aria-invalid" in answer.text
    assert _came(SOCIAL)[0] is None


def test_a_number_someone_else_saved_meanwhile_is_shown_before_it_is_replaced(club, visit):
    client = visit("vp")
    repo.set_event_attendance(club[SOCIAL], 40, "Membership VP", "other")
    answer = _save(client, club[SOCIAL], "42")
    assert answer.status_code == 409 and "Someone else saved 40" in answer.text and _came(SOCIAL)[0] == 40
    assert re.search(rf'name="was-e-{club[SOCIAL]}" value="40"', answer.text)
    assert _save(client, club[SOCIAL], "42", was="40").status_code == 303
    assert _came(SOCIAL)[0] == 42


def test_a_form_with_nothing_of_this_page_in_it_is_refused(club, visit):
    assert visit("vp").post(PAGE + "/save", data={"semester": FALL}).status_code == 400


# --- An event that is only in the plan ---------------------------------------------------


def _plan(committee: int, title: str, day: date) -> str:
    result, row_id = repo.save_planned_event(committee, FALL, {"title": title, "event_date": day.isoformat(), "location": "Reitz",
                                                               "expected_attendance": 25, "estimated_cost": 80.0}, (committee,), "tests")
    assert not result.error
    data.forget()
    return f"p-{row_id}"


def test_a_planned_event_takes_a_number_and_goes_on_the_calendar(club, visit):
    ref = _plan(OWN_COMMITTEE, "Trivia Night", date(2026, 10, 15))
    client = visit("vp")
    assert "Planned for 25" in client.get(PAGE).text
    assert _save(client, ref, "19").status_code == 303
    assert _came("Trivia Night") == (19, "Membership VP")
    listed = client.get(PAGE).text
    assert listed.count("<b>Trivia Night</b>") == 1 and f"came-{ref}" not in listed      # once, now from the calendar
    assert client.get("/events/plan", params={"semester": FALL, "month": "2026-10"}).text.count('data-item="c:') <= 3


def test_another_committees_planned_event_is_not_a_vps_to_count(club, visit):
    ref = _plan(OTHER_COMMITTEE, "Their Night", date(2026, 10, 15))
    assert "Their Night" not in visit("vp").get(PAGE).text
    assert _save(visit("vp"), ref, "19").status_code == 409
    assert "Their Night" not in set(repo.load_events()["title"])


# --- The ways in -------------------------------------------------------------------------


def test_my_committee_leads_to_todays_event(club, visit):
    text = visit("vp").get("/committee", params={"semester": FALL}).text
    assert f"{SOCIAL}." in text and "Count who comes" in text


def test_an_events_panel_leads_to_its_number(club, visit):
    where = {"semester": FALL, "event": club[GBM]}
    assert f"#e-{club[GBM]}" in visit("vp").get("/events", params=where).text
    assert "Add attendance" not in visit("president").get("/events", params=where).text
    assert "Add attendance" not in visit("vp").get("/events", params=where | {"event": club[THEIRS]}).text


def test_the_day_is_the_campus_day():
    assert isinstance(attendance.campus_today(), date)
    vp = Identity(email="x@ufais.org", role=Role.OFFICER, committee_id=None)
    assert not attendance.may_record(vp) and attendance.may_record(PEOPLE["vp"])


@pytest.mark.parametrize("title,held", [("GBM 1", True), ("VP Apps Close", False), ("No School", False), ("Martin Luther King Jr. holiday", False), ("", False)])
def test_what_counts_as_held(title, held):
    assert attendance.is_held(title) is held
