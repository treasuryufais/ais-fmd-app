"""The Gators' games: reading the published calendar, what it is joined with, and the switches on the plan."""

from __future__ import annotations

import html
from datetime import date

import pandas as pd
import pytest

import gators
from ais_fmd.domain import game_schedule

from .test_event_plan import _a_fixed_today, _sample_again, history  # noqa: F401 - fixtures

PAGE = "/events/plan"
SPRING, FALL = (date(2027, 1, 1), date(2027, 5, 31)), (date(2027, 8, 1), date(2027, 12, 31))


def _entry(starts: str, about: str, place: str, more: str = "") -> str:
    return f"BEGIN:VEVENT\r\nDTSTART{starts}\r\nLOCATION:{place}\r\nSUMMARY:{about}\r\nDESCRIPTION:{about}{more}\r\nEND:VEVENT\r\n"


HOME = "Gainesville\\, FL, Tower Hill Arena"
CALENDAR = "BEGIN:VCALENDAR\r\n" + "".join((
    _entry(":20270107T020000Z", "Florida Gators Men's Basketball vs Oklahoma", HOME, "\\nTV: ESPN2\\nRadio: x"),
    _entry(":20270116T180000Z", "Florida Gators Men's Basketball at Alabama", "Tuscaloosa\\, AL"),
    _entry(";VALUE=DATE:20270219", "Florida Gators Baseball vs Queens", "Gainesville\\, Fla., Condron Family Ballpark"),
    _entry(";VALUE=DATE:20270219", "Florida Gators Baseball vs Queens", "Gainesville\\, Fla., Condron Family Ballpark"),
    _entry(";VALUE=DATE:20270604", "Florida Gators Baseball vs NCAA Regionals", ""),
    _entry(";VALUE=DATE:20270220", "Florida Gators Softball vs Queens", "Gainesville\\, Fla."),
    _entry(":20270904T233000Z", "Florida Gators Football vs Texas A&amp\\;M", "Gainesville\\, Fla., Ben Hill Griffin Stadium"),
    _entry(";VALUE=DATE:20271009", "Florida Gators Football at Tennessee", "Knoxville\\, Tenn."),
    _entry(";VALUE=DATE:20271030", "Florida Gators Football vs Georgia", "Tampa\\, Fla."),
    _entry(":nonsense", "Florida Gators Football vs Nobody", "Gainesville\\, Fla."),
)) + "END:VCALENDAR"


@pytest.fixture
def calendar(monkeypatch, tmp_path):
    saved = tmp_path / "gators.ics"
    saved.write_text(CALENDAR, encoding="utf-8")
    monkeypatch.setattr(gators, "SAVED", saved)


def test_reading_the_calendar():
    games = {(g.sport, g.day): g for g in gators.parse(CALENDAR)}
    assert len(games) == 6, "no other sport, no tournament without a place, a doubleheader once, no unreadable date"
    oklahoma = games["basketball", date(2027, 1, 6)]            # 2 AM on the 7th in UTC is 9 PM on the 6th here
    assert (oklahoma.time, oklahoma.venue, oklahoma.place, oklahoma.tv) == ("21:00", "home", "Tower Hill Arena", "ESPN2")
    assert games["basketball", date(2027, 1, 16)].venue == "away" and games["baseball", date(2027, 2, 19)].time is None
    assert games["football", date(2027, 9, 4)].opponent == "Texas A&M" and games["football", date(2027, 9, 4)].time == "19:30"
    assert games["football", date(2027, 10, 30)].venue == "neutral"
    assert [games["football", d].switch for d in (date(2027, 9, 4), date(2027, 10, 9), date(2027, 10, 30))] == ["fh", "fa", "fa"]


def test_ranks_come_from_the_sites_own_list(calendar):
    (own,) = [g for g in game_schedule.basketball_home_games(*SPRING) if g["date"] == date(2027, 1, 6)]
    game = gators.schedule(SPRING, "Spring 2027", None).find("game:2027-01-06")
    assert game.opponent == own["opponent"] and game.rank == own["rank"] and game.time == "21:00"


def test_the_treasurers_football_list_stands_and_the_calendar_fills_it_in(calendar):
    saved = pd.DataFrame([{"game_date": "2027-09-04", "opponent": "Texas A&M", "venue": "home", "sport": "football"},
                          {"game_date": None, "opponent": "Kentucky", "venue": "away", "sport": "football"},
                          {"game_date": None, "opponent": "Tennessee", "venue": "away", "sport": "football"}])
    found = gators.schedule(FALL, "Fall 2027", saved)
    assert [(g.opponent, g.time, g.day) for g in found.of("football")] == [
        ("Texas A&M", "19:30", date(2027, 9, 4)), ("Tennessee", None, date(2027, 10, 9)), ("Georgia", None, date(2027, 10, 30)),
        ("Kentucky", None, None)], "each game once, with the day it was saved without"
    assert found.football_saved and not gators.schedule(FALL, "Fall 2027", None).football_saved
    assert len(gators.schedule(FALL, "Fall 2027", None).of("football")) == 3


def test_when_the_calendar_cannot_be_read_the_sites_own_lists_stand(monkeypatch):
    monkeypatch.setattr(gators.settings, "is_sandbox", lambda: False)
    calls = []

    def down():
        calls.append(1)
        raise OSError("no network")

    monkeypatch.setattr(gators, "_fetch", down)
    gators.forget()
    found = gators.schedule(SPRING, "Spring 2027", None)
    assert not found.live and len(found.games) == len(game_schedule.basketball_home_games(*SPRING))
    gators.schedule(SPRING, "Spring 2027", None)
    assert len(calls) == 1, "not asked again on every page"
    gators.forget()


def test_a_calendar_that_goes_away_keeps_the_last_good_one(monkeypatch):
    monkeypatch.setattr(gators.settings, "is_sandbox", lambda: False)
    monkeypatch.setattr(gators, "_fetch", lambda: CALENDAR)
    gators.forget()
    good = gators.published()
    gators._kept = (0.0, good)
    monkeypatch.setattr(gators, "_fetch", lambda: "<html>Down for maintenance</html>")
    assert gators.published() == good and len(good) == 6
    gators.forget()


# --- On the plan ----------------------------------------------------------------------------


def _open(browser, **asked) -> str:
    return html.unescape(browser.get(PAGE, params={"semester": "Spring 2027", "month": "2027-02"} | asked).text)


def test_each_sport_switches_on_and_off_and_stays_that_way(visit, history, calendar):
    browser = visit("vp")
    first = _open(browser)
    assert "Men's basketball (" in first and "Baseball (1)" in first and "Football home" not in first, "no football in a spring"
    assert "Game: Baseball vs Queens" not in first, "baseball starts off"
    on = _open(browser, sports="mb,bb")
    assert "Game: Baseball vs Queens" in on and "open=game%3Abaseball%3A2027-02-19" in on
    assert "Game: Baseball vs Queens" in _open(browser), "remembered without being in the address"
    none = _open(browser, sports="none", month="2027-01")
    assert 'class="pc-game"' not in none and "No games to show. Switch a sport on above the calendar." in none


def test_football_home_and_away_are_separate(visit, history, calendar):
    browser = visit("treasurer")
    ask = {"semester": "Fall 2027", "month": "2027-10"}
    text = _open(browser, **ask)
    assert "Football home (1)" in text and "Football away (2)" in text and "Game: Football at Tennessee" in text
    assert "Fetch with AI" not in text, "the calendar has it already"
    assert "UF's own schedule comes back by itself" in text
    assert "Game: Football at Tennessee" not in _open(browser, **ask, sports="fh")


def test_an_away_game_opens_filled_in_without_a_place(visit, history, calendar):
    text = _open(visit("vp"), open="game:2027-01-16")
    editor = text[text.index("<dialog"):text.index("</dialog>")]
    assert 'value="Basketball at Alabama"' in editor and "Tuscaloosa" not in editor and "Away game at Alabama" in editor
    assert 'value="13:00"' in editor
