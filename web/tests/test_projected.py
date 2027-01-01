"""Events > Calendar: what each committee put down as an event's cost, and who may see it."""

from __future__ import annotations

import html
import re

import pytest

from ais_fmd.data import repositories as repo

from .conftest import OTHER_COMMITTEE, OWN_COMMITTEE
from .test_event_calendar import _sample_data, _wipe, club  # noqa: F401 - the club calendar the page is drawn from
from .test_my_plan import _planned
from .test_my_plan import _wipe as _wipe_plans

NOW = "Fall 2026"


@pytest.fixture(autouse=True)
def _plans(_sample_data):  # noqa: F811
    _wipe_plans()
    yield
    _wipe_plans()


def _event(event_id: int) -> dict:
    events = repo.load_events()
    return events[events["event_id"] == event_id].iloc[0].to_dict()


def _own(club) -> dict:  # noqa: F811
    """An event of the VP's own committee on the club calendar."""
    return next(e for e in map(_event, club.values()) if e["committee_id"] == OWN_COMMITTEE and e["term_id"] == "FA26")


def _table(text: str) -> dict[str, list[str]]:
    """Projected costs, by event: every cell in words."""
    if 'id="projected"' not in text:
        return {}
    body = text.split('id="projected"', 1)[1].split("<tbody>")[1].split("</tbody>")[0]
    rows = [[html.unescape(" ".join(re.sub(r"<[^>]+>", " ", cell).split())) for cell in re.findall(r"<td.*?</td>", row, re.S)]
            for row in re.findall(r"<tr>.*?</tr>", body, re.S)]
    return {row[1]: row for row in rows}


def _facts(text: str) -> dict[str, str]:
    return dict(re.findall(r"<dt>([^<]*)</dt><dd>([^<]*)</dd>", text.split('class="eventfacts"', 1)[1].split("</dl>")[0]))


@pytest.fixture
def plans(club) -> dict:  # noqa: F811
    own = _own(club)
    day = str(own["event_date"])[:10]
    _planned("Renamed in the plan", day, 320.0, semester=NOW, suggestion_key=f"club:{own['event_id']}", expected_attendance=40)
    _planned("Trivia Night", "2026-11-05", 75.5, semester=NOW)
    _planned("No figure yet", None, 0.0, semester=NOW)
    _planned("Case Night", "2026-11-06", 210.0, committee=OTHER_COMMITTEE, semester=NOW)
    return own


@pytest.mark.parametrize("person", ["treasurer", "admin", "president"])
def test_everyones_projected_costs_are_on_the_events_tab(visit, plans, person):
    page = visit(person).get("/events", params={"semester": NOW}).text
    rows = _table(page)
    assert list(rows)[-1] == "No figure yet" and set(rows) == {"Renamed in the plan", "Trivia Night", "No figure yet", "Case Night"}
    assert "$320.00" in rows["Renamed in the plan"] and "40" in rows["Renamed in the plan"] and rows["Renamed in the plan"][-1] == "See the event"
    assert "$75.50" in rows["Trivia Night"] and rows["Trivia Night"][-1] == "Not on it" and "No cost yet" in rows["No figure yet"]
    tile = page.split("Projected cost</span>", 1)[1].split("</div>")[0]
    assert "$605.50" in tile and "4 planned events, 1 with no cost yet" in tile


def test_the_committee_picked_narrows_them_even_when_it_has_nothing_on_the_calendar(visit, plans):
    page = visit("treasurer").get("/events", params={"semester": NOW, "committee": OTHER_COMMITTEE}).text
    assert set(_table(page)) == {"Case Night"} and f"committee={OTHER_COMMITTEE}" in page.split('id="projected"')[1]


def test_a_vp_sees_their_own_and_never_anothers(visit, plans):
    page = visit("vp").get("/events", params={"semester": NOW}).text
    assert set(_table(page)) == {"Renamed in the plan", "Trivia Night", "No figure yet"}
    assert "Case Night" not in page and "$210" not in page and "$395.50" in page


def test_a_member_sees_none(visit, plans):
    for view in ("", "list"):
        page = visit("member").get("/events", params={"semester": NOW, "view": view}).text
        assert "rojected" not in page.split("<main")[1].split('class="version"')[0] and "Trivia Night" not in page
    opened = visit("member").get("/events", params={"semester": NOW, "event": plans["event_id"]}).text
    assert "Projected cost" not in _facts(opened)


def test_it_is_on_the_event_the_chip_and_the_list(visit, plans):
    browser, month = visit("treasurer"), str(plans["event_date"])[:7]
    opened = browser.get("/events", params={"semester": NOW, "month": month, "event": plans["event_id"]}).text
    assert _facts(opened)["Projected cost"] == "$320.00" and "$320 projected" in opened
    listed = browser.get("/events", params={"semester": NOW, "view": "list", "sort": "-projected"}).text.split('id="eventlist"')[1].split("</table>")[0]
    assert 'data-label="Projected">$320.00</td>' in listed.split("<tbody>")[1].split("</tr>")[0], "the largest first"


def test_the_same_day_and_title_is_one_event_only_for_the_same_committee(visit, club):  # noqa: F811
    own = _own(club)
    day = str(own["event_date"])[:10]
    _planned(own["title"], day, 90.0, semester=NOW)
    _planned(own["title"], day, 55.0, committee=OTHER_COMMITTEE, semester=NOW)
    opened = visit("treasurer").get("/events", params={"semester": NOW, "event": own["event_id"]}).text
    assert _facts(opened)["Projected cost"] == "$90.00"


def test_a_site_with_no_plans_still_has_its_calendar(visit, club, monkeypatch):  # noqa: F811
    def missing(*_a, **_k):
        raise RuntimeError("no such table")

    monkeypatch.setattr(repo, "load_planned_events", missing)
    page = visit("treasurer").get("/events", params={"semester": NOW})
    assert page.status_code == 200 and 'id="projected"' not in page.text and "No events in the plan yet" in page.text
