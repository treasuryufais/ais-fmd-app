"""Events > Calendar: the calendar, an event's panel, linking purchases, syncing a schedule, and who may do which."""

from __future__ import annotations

import html
import io
import re
from datetime import date, datetime, time

import pandas as pd
import pytest
from openpyxl import Workbook

import clubevents
import data
import identity as who
from ais_fmd.auth import Identity, Role
from ais_fmd.data import repositories as repo
from ais_fmd.data.backend import UpdateResult
from ais_fmd.domain import events as events_domain
from ais_fmd.domain.money import format_currency
from ais_fmd.domain.terms import term_id_for_semester

from .conftest import OTHER_COMMITTEE, OWN_COMMITTEE, PEOPLE, session_cookie

PAGE = "/events"
FALL, SPRING = "Fall 2026", "Spring 2026"       # the sample has no term after Fall 2026
HERE = PAGE + "?semester=Fall+2026&month=2026-10"
LIST = PAGE + "?semester=Fall+2026&view=list"
EVERYONE = ["member", "vp", "president", "treasurer", "admin"]
WRITERS, NOT_WRITERS = ["treasurer", "admin"], ["member", "vp", "president"]
LOOKERS = ["member", "president"]
SYNC_FORM = 'action="/events/sync#sync"'

# Sample purchases the made-up events below are built around: (what the page calls it, the day it posted, its line).
SALOON = ("Salty Dog Saloon", "2026-10-28", OWN_COMMITTEE)            # the Halloween Social's bar tab
SUSHI = ("Hana Sushi", "2026-11-11", OWN_COMMITTEE)                   # the day after the Sushi Social
PIZZA = ("Piesanos Stone Fired", "2026-10-27", OWN_COMMITTEE)         # the night of GBM 4: food for a food event, a sure match
PANDA = ("Panda Express", "2026-09-29", OWN_COMMITTEE)                # the day of Consulting's dinner, and nothing else: a weak one
FAR = ("Publix Super Mar", "2026-08-20", OWN_COMMITTEE)               # near no event at all
CARRETAS = ("Las Carretas Mexic", "2026-09-29", OTHER_COMMITTEE)      # Consulting's dinner
THEIR_PIZZA = ("Piesanos Stone Fired", "2026-10-27", OTHER_COMMITTEE)  # Consulting's, the same night as GBM 4

HALLOWEEN, PIZZA_NIGHT, SUSHI_SOCIAL = "Halloween Social", "GBM 4 - Pizza Night", "Sushi Social"
CASE_NIGHT, DEADLINE, KICKOFF = "Case Night Dinner", "VP Apps Close", "GBM 2 - Froyo"


def _wipe() -> None:
    """A reseed leaves the events table alone, so the tests empty it themselves."""
    with data.backend()._connect() as connection:  # noqa: SLF001 - there is no shared call that deletes events
        connection.execute("DELETE FROM event_links")
        connection.execute("DELETE FROM event_link_rejections")
        connection.execute("DELETE FROM events")
        connection.commit()
    data.forget()


@pytest.fixture(autouse=True)
def _sample_data():
    data.backend()
    data.forget()
    yield
    _wipe()
    data.reseed()


def _row(day: date, title: str, committee: int | None, term: str | None, **more) -> dict:
    return events_domain.Event(event_date=day, title=title, committee_id=committee, term_id=term,
                               source="upload: schedule.xlsx", **more).as_row()


@pytest.fixture
def club() -> dict[str, int]:
    """Five Fall events and one from the Spring before; the answer is each event's id by its title."""
    terms = repo.load_bundle().terms
    fall, spring = term_id_for_semester(terms, FALL), term_id_for_semester(terms, SPRING)
    assert fall and spring
    stored = repo.sync_events([
        _row(date(2026, 9, 29), CASE_NIGHT, OTHER_COMMITTEE, fall, location="Las Carretas", attendance=18, start_time="18:00",
             owner="Consulting"),
        _row(date(2026, 10, 27), PIZZA_NIGHT, OWN_COMMITTEE, fall, location="Hough Hall 140", attendance=55, start_time="18:00",
             end_time="19:00", description="Piesanos pizza."),
        _row(date(2026, 10, 28), HALLOWEEN, OWN_COMMITTEE, fall, location="Salty Dog Saloon", attendance=40, start_time="21:00",
             end_time="Never", owner="Membership", audience="All members", status="Done"),
        _row(date(2026, 11, 10), SUSHI_SOCIAL, OWN_COMMITTEE, fall, location="Hana Sushi", attendance=26, start_time="19:00"),
        _row(date(2026, 12, 10), DEADLINE, OWN_COMMITTEE, fall),
        _row(date(2026, 2, 3), KICKOFF, OWN_COMMITTEE, spring, location="Hough Hall 140", status="Done"),
    ], "tests")
    assert not stored.error and stored.updated == 6
    data.forget()
    events = repo.load_events()
    return dict(zip(events["title"], events["event_id"].astype(int)))


def _charge(which: tuple[str, str, int]) -> int:
    label, day, line = which
    money = repo.load_bundle().transactions
    hit = money[(pd.to_datetime(money["transaction_date"]).dt.strftime("%Y-%m-%d") == day)
                & (money["details"].map(events_domain.purchase_label) == label)
                & (pd.to_numeric(money["budget_category"], errors="coerce") == line)]
    assert len(hit) == 1, (which, len(hit))
    return int(hit["transactionid"].iloc[0])


def _spent(which: tuple[str, str, int]) -> float:
    money = repo.load_bundle().transactions
    return -float(money.loc[money["transactionid"] == _charge(which), "amount"].iloc[0])


def _links() -> dict[int, tuple[int, str]]:
    data.forget()
    links = repo.load_event_links()
    return {int(r.transaction_id): (int(r.event_id), str(r.status)) for r in links.itertuples()}


def _view(person: str, **asked) -> dict:
    """What the page's own model offers this person for the Fall."""
    data.forget()
    return clubevents.term_view(clubevents.open_book(PEOPLE[person]), clubevents.Asked(semester=FALL, **asked))


def _view_panel(event_id: int) -> dict:
    """One event's panel as the treasurer is given it."""
    data.forget()
    return clubevents.panel(clubevents.open_book(PEOPLE["treasurer"]), event_id)


def _guess(charge: int, event: int, confidence: float = 0.62) -> None:
    """A link the rules inferred, as seeding history stores it."""
    result = repo.record_inferred_links(
        [{"transaction_id": charge, "event_id": event, "confidence": confidence, "reason": "Same day; pizza for a GBM."}], "tests")
    assert result.updated == 1 and not result.error
    data.forget()


def _chips(text: str) -> set[str]:
    return {html.unescape(t) for t in re.findall(r'class="cal-ev[^"]*"[^>]*>\s*<b>([^<]+)</b>', text)}


def _listed(text: str) -> list[str]:
    return [html.unescape(t) for t in re.findall(r'data-label="Event"><a href="[^"]+" data-event>([^<]+)</a>', text)]


def _panel(text: str) -> str:
    found = re.search(r"<dialog.*?</dialog>", text, re.S)
    return found.group(0) if found else ""


def _matching(text: str) -> str:
    return text[text.index('<section id="matches"'):].split("</section>")[0]


def _tile(text: str, label: str) -> str:
    found = re.search(rf'metric-label">{re.escape(label)}</span><span class="metric-value">([^<]*)</span>', text)
    assert found, label
    return html.unescape(found.group(1))


def _bulk(browser, rows, ticked=(), events=None, back: str = HERE, **kwargs):
    fields = {"back": back, "row": [str(r) for r in rows], "link": [str(t) for t in ticked]}
    fields |= {f"event-{charge}": str(event) for charge, event in (events or {}).items()}
    return browser.post(PAGE + "/link", data=fields, **kwargs)


def _act(browser, action: str, event: int, charge: int, back: str | None = None, **more):
    fields = {"back": back or f"{HERE}&event={event}", "event": str(event), "charge": str(charge)}
    return browser.post(f"{PAGE}/event/{action}", data=fields | {k: str(v) for k, v in more.items()})


def _now(visit, person: str):
    """Someone else at the same browser: the last person's session, which the site set again as it answered, goes first."""
    visit(person).cookies.clear()
    return visit(person)


def _said(browser, answer) -> str:
    """The page a write sent the browser on to."""
    assert answer.status_code == 303, answer.text[:300]
    return browser.get(answer.headers["location"]).text


# --- Opening the page ----------------------------------------------------------------------


@pytest.mark.parametrize("person", EVERYONE)
def test_everyone_opens_the_calendar(visit, club, person):
    answer = visit(person).get(HERE)
    assert answer.status_code == 200
    assert _chips(answer.text) == {PIZZA_NIGHT, HALLOWEEN}
    # Matching purchases is the treasurer's job, so a VP is not shown any of it.
    assert ("Purchases that may belong to an event" in answer.text) == (person != "vp")
    assert ("Purchases to match" in answer.text) == (person != "vp")


@pytest.mark.parametrize("person", EVERYONE)
def test_only_the_treasurer_is_offered_the_sync_form(visit, club, person):
    answer = visit(person).get(HERE)
    assert (SYNC_FORM in answer.text) == (person in WRITERS)
    # Where the events come from is one folded line, whoever is reading.
    assert '<details class="payfold eventsync" id="sync">' in answer.text and "Google Calendar isn't connected." in answer.text


@pytest.mark.parametrize("person", EVERYONE)
def test_with_no_events_the_page_says_where_they_come_from(visit, person):
    answer = visit(person).get(PAGE)
    assert answer.status_code == 200
    assert "Nothing yet. Upload an event schedule workbook or an .ics file." in answer.text
    assert 'class="cal"' not in answer.text and 'id="matches"' not in answer.text
    assert (SYNC_FORM in answer.text) == (person in WRITERS)
    assert '<details class="payfold eventsync" id="sync" open>' in answer.text


def test_events_in_no_known_term_are_counted_but_there_is_no_semester_to_show(visit):
    assert not repo.sync_events([_row(date(2031, 6, 3), "Summer Social", OWN_COMMITTEE, None)], "tests").error
    answer = visit("treasurer").get(PAGE)
    assert answer.status_code == 200
    assert "None of the 1 synced events falls in a term this site knows" in answer.text
    assert 'class="cal"' not in answer.text and SYNC_FORM in answer.text


def test_a_vp_with_no_committee_is_told_to_ask_the_treasurer(client, club):
    nobody = Identity("new-vp@example.test", Role.OFFICER, None)
    client.cookies.set("fmd_session", session_cookie({who.SESSION_SAMPLE: who.to_session(nobody, "sample")}))
    answer = client.get(HERE)
    assert answer.status_code == 200
    assert "No committee assigned to your account" in answer.text
    assert HALLOWEEN not in answer.text


def test_the_heading_tells_a_vp_whose_money_they_see(visit, club):
    assert "what Membership's events cost" in html.unescape(visit("vp").get(HERE).text)
    assert "what each event cost" in visit("treasurer").get(HERE).text


# --- Which events ----------------------------------------------------------------------------


def test_the_semester_picker_lists_semesters_that_have_events(visit, club):
    answer = visit("treasurer").get(PAGE + "?semester=Spring+2026")
    assert _chips(answer.text) == {KICKOFF}
    picker = answer.text.split('name="semester"')[1].split("</select>")[0]
    assert re.findall(r"<option[^>]*>([^<]+)</option>", picker) == [SPRING, FALL]
    assert "<option selected>Spring 2026</option>" in picker


def test_a_semester_with_no_events_falls_back_to_one_that_has(visit, club):
    answer = visit("treasurer").get(PAGE + "?semester=Fall+1999&view=list")
    assert answer.status_code == 200 and _listed(answer.text)


class _Clock(date):
    now = date(2026, 11, 5)

    @classmethod
    def today(cls):
        return cls.now


@pytest.mark.parametrize(("today", "semester", "month"), [
    (date(2026, 11, 5), FALL, {SUSHI_SOCIAL}),          # mid-term: this term, this month
    (date(2027, 3, 1), FALL, {DEADLINE}),               # after the last event: the last semester, its last month
    (date(2026, 8, 1), SPRING, {KICKOFF}),              # before the Fall's first event: the term that has had one
    (date(2025, 12, 1), FALL, {CASE_NIGHT}),            # before any event at all: the last semester, its first month
])
def test_the_page_opens_on_the_semester_and_month_in_progress(visit, club, monkeypatch, today, semester, month):
    monkeypatch.setattr(_Clock, "now", today)
    monkeypatch.setattr(clubevents, "date", _Clock)
    answer = visit("treasurer").get(PAGE)
    assert f"<option selected>{semester}</option>" in answer.text
    assert _chips(answer.text) == month


def test_held_and_to_come_are_counted_from_today(visit, club, monkeypatch):
    monkeypatch.setattr(clubevents, "date", _Clock)
    answer = visit("treasurer").get(HERE)
    assert _tile(answer.text, "Events") == "5" and "3 so far, 2 to come" in answer.text
    assert _tile(answer.text, "Average attendance") == "38"      # 18, 55 and 40: the three held so far
    assert "3 events with a count" in answer.text


def test_a_month_shows_that_months_events_and_a_bad_month_is_ignored(visit, club):
    browser = visit("treasurer")
    assert _chips(browser.get(PAGE + "?semester=Fall+2026&month=2026-11").text) == {SUSHI_SOCIAL}
    assert _chips(browser.get(PAGE + "?semester=Fall+2026&month=2026-09").text) == {CASE_NIGHT}
    answer = browser.get(PAGE + "?semester=Fall+2026&month=nonsense")
    assert answer.status_code == 200 and _chips(answer.text)
    tabs = re.findall(r'href="/events\?semester=Fall\+2026&amp;month=(2026-\d\d)"', answer.text)
    assert sorted(set(tabs)) == ["2026-09", "2026-10", "2026-11", "2026-12"]


def test_an_event_chip_says_when_who_came_and_is_a_link_to_its_panel(visit, club):
    text = visit("treasurer").get(HERE).text
    chip = text.split(f"<b>{HALLOWEEN}</b>")[0].rsplit("<a ", 1)[1] + text.split(f"<b>{HALLOWEEN}</b>")[1].split("</a>")[0]
    assert f'href="/events?semester=Fall+2026&amp;month=2026-10&amp;event={club[HALLOWEEN]}"' in chip
    assert f"c{OWN_COMMITTEE}" in chip and "9:00 PM" in chip and "40 came" in chip
    assert 'title="Halloween Social · Salty Dog Saloon · Membership"' in chip


def test_a_deadline_with_no_place_or_time_is_drawn_as_a_note(visit, club):
    text = visit("treasurer").get(PAGE + "?semester=Fall+2026&month=2026-12").text
    assert re.search(rf'class="cal-ev c{OWN_COMMITTEE}[^"]* note"[^>]*>\s*<b>{DEADLINE}</b>', text)


def test_the_treasurer_narrows_the_calendar_to_one_committee(visit, club):
    browser = visit("treasurer")
    assert _listed(browser.get(LIST + f"&committee={OTHER_COMMITTEE}").text) == [CASE_NIGHT]
    assert CASE_NIGHT not in _listed(browser.get(LIST + f"&committee={OWN_COMMITTEE}").text)
    assert len(_listed(browser.get(LIST + "&committee=999").text)) == 5       # no such committee here: all of them
    picker = browser.get(LIST).text.split('name="committee"')[1].split("</select>")[0]
    assert re.findall(r">([^<]+)</option>", picker) == ["All committees", "Consulting", "Membership"]


def test_a_vp_sees_every_clubs_event_and_may_narrow_to_their_own(visit, club):
    browser = visit("vp")
    assert CASE_NIGHT in _listed(browser.get(LIST).text)
    mine = browser.get(LIST + "&show=mine")
    assert CASE_NIGHT not in _listed(mine.text) and len(_listed(mine.text)) == 4
    assert 'name="committee"' not in mine.text and '<option value="mine" selected>Membership events</option>' in mine.text


def test_a_vp_naming_their_own_committee_gets_their_own_events(visit, club):
    answer = visit("vp").get(LIST + f"&committee={OWN_COMMITTEE}")
    assert answer.status_code == 200 and CASE_NIGHT not in _listed(answer.text)


@pytest.mark.parametrize("address", [PAGE, HERE, LIST, HERE + "&event=1"])
def test_a_vp_naming_another_committee_is_refused(visit, club, address):
    joiner = "&" if "?" in address else "?"
    answer = visit("vp").get(f"{address}{joiner}committee={OTHER_COMMITTEE}")
    assert answer.status_code == 403
    assert HALLOWEEN not in answer.text and CASE_NIGHT not in answer.text


# --- The list ----------------------------------------------------------------------------------


def test_the_list_is_a_table_in_date_order_with_a_total(visit, club):
    browser = visit("treasurer")
    answer = browser.get(LIST)
    assert _listed(answer.text) == [CASE_NIGHT, PIZZA_NIGHT, HALLOWEEN, SUSHI_SOCIAL, DEADLINE]
    assert 'class="cal"' not in answer.text
    foot = answer.text.split("<tfoot>")[1].split("</tfoot>")[0]
    assert ">139<" in foot and "$0.00" in foot                 # 18 + 55 + 40 + 26 came; nothing linked yet
    assert f'href="/events?semester=Fall+2026&amp;view=list&amp;event={club[HALLOWEEN]}"' in answer.text


def test_the_list_sorts_on_the_server_and_keeps_the_order_in_the_address(visit, club):
    browser = visit("treasurer")
    by_crowd = browser.get(LIST + "&sort=-attendance")
    assert _listed(by_crowd.text)[:4] == [PIZZA_NIGHT, HALLOWEEN, SUSHI_SOCIAL, CASE_NIGHT]
    assert _listed(browser.get(LIST + "&sort=title").text)[0] == CASE_NIGHT
    assert _listed(browser.get(LIST + "&sort=nonsense").text) == _listed(browser.get(LIST).text)
    assert "view=list&amp;sort=-attendance&amp;event=" in by_crowd.text


def test_spending_shows_on_the_list_once_a_purchase_is_linked(visit, club):
    browser = visit("treasurer")
    _said(browser, _act(browser, "link", club[HALLOWEEN], _charge(SALOON)))
    row = browser.get(LIST).text.split(f">{HALLOWEEN}</a>")[1].split("</tr>")[0]
    assert format_currency(_spent(SALOON)) in row and format_currency(_spent(SALOON) / 40) in row


# --- Purchases that may belong to an event ------------------------------------------------------


def test_the_fixture_purchases_are_suggested_for_the_events_built_around_them(club):
    suggested = _view("treasurer")["suggested"]
    assert suggested[_charge(SALOON)] == club[HALLOWEEN]
    assert suggested[_charge(SUSHI)] == club[SUSHI_SOCIAL]
    assert suggested[_charge(PIZZA)] == club[PIZZA_NIGHT]
    assert suggested[_charge(CARRETAS)] == club[CASE_NIGHT]
    assert _charge(FAR) not in suggested


def test_a_match_turned_down_on_charges_is_not_offered_again_anywhere(visit, club):
    saloon, sushi = _charge(SALOON), _charge(SUSHI)
    assert data.suggested_events({saloon, sushi}) == {saloon: club[HALLOWEEN], sushi: club[SUSHI_SOCIAL]}
    # "Not this event" on one, and the other filed as needing no event at all (event 0).
    assert repo.reject_event_match(saloon, club[HALLOWEEN], "treasurer@example.test").updated == 1
    assert repo.reject_event_match(sushi, events_domain.NO_EVENT, "treasurer@example.test", None, "Payback").updated == 1
    suggested = _view("treasurer")["suggested"]
    assert saloon not in suggested and sushi not in suggested and suggested[_charge(PIZZA)] == club[PIZZA_NIGHT]
    assert data.suggested_events({saloon, sushi}) == {}, "Transactions offers neither as an event match"
    panel = _view_panel(club[HALLOWEEN])
    assert saloon not in {row["charge"] for row in panel["check"]} | panel["suggested"]
    text = _matching(visit("treasurer").get(HERE).text)
    assert f'value="{saloon}"' not in text and f'value="{_charge(PIZZA)}"' in text


def test_the_treasurer_is_shown_likely_matches_with_the_sure_ones_ticked(visit, club):
    view = _view("treasurer")
    text = _matching(visit("treasurer").get(HERE).text)
    shown = [int(c) for c in re.findall(r'name="row" value="(\d+)"', text)]
    assert shown == [row["charge"] for row in view["matches"]["rows"]] and _charge(SALOON) in shown
    ticked = {int(c) for c in re.findall(r'name="link" value="(\d+)" checked', text)}
    assert ticked == {row["charge"] for row in view["matches"]["rows"] if row["confidence"] == "High"}
    assert {_charge(SALOON), _charge(PIZZA)} <= ticked and _charge(PANDA) not in shown     # a weak match is not offered unasked
    assert f'<option value="{club[HALLOWEEN]}" selected>Oct 28 · {HALLOWEEN}</option>' in text
    assert "Same day" in text and ">Link the ticked purchases</button>" in text
    assert f'<span class="pill over">{view["to_review"]}</span>' in text


def test_the_confidence_levels_are_in_the_address(visit, club):
    browser = visit("treasurer")
    usual = _matching(browser.get(HERE).text)
    assert 'href="/events?semester=Fall+2026&amp;month=2026-10&amp;conf=Medium#matches"' in usual     # High, switched off
    only_high = _matching(browser.get(HERE + "&conf=High").text)
    assert f'value="{_charge(SALOON)}"' in only_high and f'value="{_charge(PANDA)}"' not in only_high
    low = _matching(browser.get(HERE + "&conf=Low").text)
    assert f'value="{_charge(PANDA)}"' in low and f'value="{_charge(SALOON)}"' not in low
    none = _matching(browser.get(HERE + "&conf=none").text)
    assert "Nothing to match" in none and 'name="row"' not in none
    assert len(re.findall('name="row"', _matching(browser.get(HERE + "&conf=High,Medium,Low").text))) >= len(
        re.findall('name="row"', usual))


@pytest.mark.parametrize("person", LOOKERS)
def test_someone_who_cannot_link_sees_the_matches_and_no_way_to_accept_them(visit, club, person):
    text = _matching(visit(person).get(HERE).text)
    assert "Salty Dog Saloon" in text and f"Oct 28 · {HALLOWEEN}" in text
    assert 'name="link"' not in text and "<select" not in text and 'type="submit"' not in text


@pytest.mark.parametrize("person", WRITERS)
def test_the_treasurer_links_the_ticked_purchases(visit, club, person):
    browser = visit(person)
    saloon, sushi, pizza = _charge(SALOON), _charge(SUSHI), _charge(PIZZA)
    answer = _bulk(browser, [saloon, sushi, pizza], ticked=[saloon, sushi])
    assert answer.status_code == 303 and answer.headers["location"] == HERE + "#matches"
    assert _links() == {saloon: (club[HALLOWEEN], "confirmed"), sushi: (club[SUSHI_SOCIAL], "confirmed")}
    after = browser.get(HERE).text
    assert "Linked 2 purchase(s)." in after
    assert _tile(after, "Spending linked") == format_currency(_spent(SALOON) + _spent(SUSHI)) and "across 2 events" in after
    assert f'name="row" value="{saloon}"' not in after and f'name="row" value="{pizza}"' in after


def test_picking_another_event_counts_as_accepting_the_match(visit, club):
    browser = visit("treasurer")
    pizza = _charge(PIZZA)
    answer = _bulk(browser, [_charge(SALOON), pizza], events={_charge(SALOON): club[HALLOWEEN], pizza: club[SUSHI_SOCIAL]})
    assert "Linked 1 purchase(s)." in _said(browser, answer)
    assert _links() == {pizza: (club[SUSHI_SOCIAL], "confirmed")}


def test_nothing_ticked_links_nothing_and_says_so(visit, club):
    browser = visit("treasurer")
    answer = _bulk(browser, [_charge(SALOON), _charge(PIZZA)])
    assert "Nothing was linked." in _said(browser, answer)
    assert _links() == {}


def test_the_view_the_form_was_sent_from_is_kept(visit, club):
    browser = visit("treasurer")
    back = PAGE + f"?semester=Fall+2026&committee={OWN_COMMITTEE}&view=list&conf=High&event={club[HALLOWEEN]}"
    answer = _bulk(browser, [_charge(SALOON)], ticked=[_charge(SALOON)], back=back)
    assert answer.headers["location"] == PAGE + f"?semester=Fall+2026&committee={OWN_COMMITTEE}&view=list&conf=High#matches"


@pytest.mark.parametrize("back", ["https://elsewhere.example/events", "//elsewhere.example/events", "/treasury", "", "events"])
def test_a_link_never_sends_the_browser_anywhere_but_this_page(visit, club, back):
    answer = _bulk(visit("treasurer"), [_charge(SALOON)], ticked=[_charge(SALOON)], back=back)
    assert answer.status_code == 303 and answer.headers["location"] == PAGE + "#matches"


@pytest.mark.parametrize("which", [SALOON, CARRETAS])
def test_a_vp_cannot_link_a_purchase_not_even_their_own(visit, club, which):
    """Mason, 2026-12-23: linking charges to events is the treasurer's job. Refused in the route, not only left off the page."""
    answer = _bulk(visit("vp"), [_charge(which)], ticked=[_charge(which)])
    assert answer.status_code == 403 and "Linking purchases to events is the treasurer's job." in html.unescape(answer.text)
    assert _links() == {}


def test_one_refused_row_stops_the_whole_form(visit, club):
    answer = _bulk(visit("treasurer"), [_charge(SALOON), _charge(FAR)], ticked=[_charge(SALOON), _charge(FAR)])
    assert answer.status_code == 409
    assert _links() == {}


def test_with_the_route_checks_gone_the_backend_still_refuses_a_vp_another_committees_purchase(visit, club, monkeypatch):
    # The page's own checks are switched off: it now believes this VP sees every purchase and every event.
    loose = clubevents.Scope(scoped=False, lines=frozenset({OWN_COMMITTEE}), title="Membership", can_edit=False, can_add=True)
    monkeypatch.setattr(clubevents, "scope_of", lambda identity: loose)
    answer = _bulk(visit("vp"), [_charge(CARRETAS)], ticked=[_charge(CARRETAS)])
    assert answer.status_code == 403 and "That purchase could not be linked." in answer.text
    saloon = _charge(SALOON)
    other_event = _bulk(visit("vp"), [saloon], ticked=[saloon], events={saloon: club[CASE_NIGHT]})
    assert other_event.status_code == 403 and "That purchase could not be linked." in other_event.text
    assert _links() == {}


def test_a_batch_the_backend_only_partly_takes_says_what_was_stored(visit, club, monkeypatch):
    loose = clubevents.Scope(scoped=False, lines=frozenset({OWN_COMMITTEE}), title="Membership", can_edit=False, can_add=True)
    monkeypatch.setattr(clubevents, "scope_of", lambda identity: loose)
    browser = visit("vp")
    answer = _bulk(browser, [_charge(SALOON), _charge(CARRETAS)], ticked=[_charge(SALOON), _charge(CARRETAS)])
    assert "Linked 1 purchase(s). 1 could not be linked" in _said(browser, answer)
    assert _links() == {_charge(SALOON): (club[HALLOWEEN], "confirmed")}


@pytest.mark.parametrize(("person", "words"), [("president", "Read-only access."), ("member", "Linking purchases to events is the treasurer&#39;s job.")])
def test_a_president_or_member_cannot_link(visit, club, person, words):
    answer = _bulk(visit(person), [_charge(SALOON)], ticked=[_charge(SALOON)])
    assert answer.status_code == 403 and words in answer.text
    assert _links() == {}


def test_with_the_route_check_gone_the_backend_still_refuses_the_president(visit, club, monkeypatch):
    anyone = clubevents.Scope(scoped=False, lines=frozenset(), title="", can_edit=True, can_add=True)
    monkeypatch.setattr(clubevents, "scope_of", lambda identity: anyone)
    browser = visit("president")
    answer = _bulk(browser, [_charge(SALOON)], ticked=[_charge(SALOON)])
    assert answer.status_code == 403 and repo.READ_ONLY_MESSAGE in answer.text
    for action in ("link", "unlink"):
        refused = _act(browser, action, club[HALLOWEEN], _charge(SALOON))
        assert refused.status_code in (403, 409)
    assert _links() == {}


def test_a_purchase_the_page_did_not_offer_is_refused(visit, club):
    browser = visit("treasurer")
    far = _bulk(browser, [_charge(FAR)], ticked=[_charge(FAR)])
    assert far.status_code == 409 and "The page has changed since you opened it." in far.text
    nothing = _bulk(browser, [99_999_999], ticked=[99_999_999])
    assert nothing.status_code == 403 and "not yours to link" in nothing.text
    saloon = _charge(SALOON)
    no_event = _bulk(browser, [saloon], ticked=[saloon], events={saloon: 99_999_999})
    assert no_event.status_code == 409
    other_term = _bulk(browser, [saloon], ticked=[saloon], events={saloon: club[KICKOFF]})
    assert other_term.status_code == 409
    assert _links() == {}


@pytest.mark.parametrize("fields", [
    {"row": ["abc"]}, {"row": ["-5"]}, {"row": ["1e3"]}, {"row": ["9" * 12]},
])
def test_a_row_that_is_not_a_number_is_refused(visit, club, fields):
    answer = visit("treasurer").post(PAGE + "/link", data={"back": HERE} | fields)
    assert answer.status_code == 400 and "That is not a form from this page." in answer.text
    assert _links() == {}


def test_an_event_that_is_not_a_number_is_refused(visit, club):
    saloon = _charge(SALOON)
    answer = visit("treasurer").post(PAGE + "/link", data={"back": HERE, "row": [str(saloon)], f"event-{saloon}": "the first"})
    assert answer.status_code == 400
    assert _links() == {}


def test_a_form_with_too_many_fields_is_refused(visit, club):
    answer = visit("treasurer").post(PAGE + "/link", data={"back": HERE, "row": [str(_charge(SALOON))] * 2600})
    assert answer.status_code == 400
    assert _links() == {}


@pytest.mark.parametrize("headers", [{"Origin": "https://elsewhere.example"}, {"Sec-Fetch-Site": "cross-site"}])
def test_a_link_sent_from_another_site_is_refused(visit, club, headers):
    answer = _bulk(visit("treasurer"), [_charge(SALOON)], ticked=[_charge(SALOON)], headers=headers)
    assert answer.status_code == 403
    assert _links() == {}


def test_a_link_that_fails_to_save_says_so(visit, club, monkeypatch):
    monkeypatch.setattr(repo, "link_transactions_to_events", lambda *a, **k: UpdateResult(error="The database did not answer."))
    answer = _bulk(visit("treasurer"), [_charge(SALOON)], ticked=[_charge(SALOON)])
    assert answer.status_code == 502 and "The database did not answer." in answer.text


# --- One event's panel ---------------------------------------------------------------------------


def test_an_events_panel_opens_over_the_calendar(visit, club):
    answer = visit("treasurer").get(f"{HERE}&event={club[HALLOWEEN]}")
    panel = _panel(answer.text)
    assert f">{HALLOWEEN}</h2>" in panel and "<dd>Wednesday, Oct 28, 9:00 PM</dd>" in panel
    for label, value in (("Where", "Salty Dog Saloon"), ("Who came", "40 people (from the schedule)"), ("Run by", "Membership"),
                         ("For", "All members"), ("Progress", "Done")):
        assert f"<dt>{label}</dt><dd>{value}</dd>" in panel
    assert "Never" not in panel                                      # the sheet's "Never" is not an end time
    assert "$0.00 confirmed" in panel and "No charges confirmed yet." in panel
    assert f'data-closed="{HERE.replace("&", "&amp;")}"' in panel and "data-changed" not in panel
    assert _chips(answer.text) == {PIZZA_NIGHT, HALLOWEEN}             # the calendar is still drawn behind it


def test_the_panel_offers_the_treasurer_the_suggested_purchase_and_others_nearby(visit, club):
    panel = _panel(visit("treasurer").get(f"{HERE}&event={club[HALLOWEEN]}").text)
    assert "for this event?" in panel and 'aria-label="Yes, ' in panel and "Salty Dog Saloon" in panel
    offered = {int(c) for c in re.findall(r'<option value="(\d+)">', panel.split('name="charge" required')[1])}
    assert {_charge(SALOON), _charge(PIZZA), _charge(THEIR_PIZZA), _charge(SUSHI)} <= offered
    assert _charge(FAR) not in offered and _charge(CARRETAS) not in offered       # outside ten days before, thirty after
    assert "Purchases from Oct 18 to Nov 27" in panel


def test_an_event_that_is_gone_says_so(visit, club):
    answer = visit("treasurer").get(HERE + "&event=99999999")
    assert answer.status_code == 200 and "This event is no longer on the calendar." in _panel(answer.text)
    assert _panel(visit("treasurer").get(HERE + "&event=abc").text) == ""


def test_a_vp_sees_no_money_on_another_committees_event(visit, club):
    treasurer = visit("treasurer")
    _said(treasurer, _act(treasurer, "link", club[CASE_NIGHT], _charge(CARRETAS), back=f"{PAGE}?semester=Fall+2026&month=2026-09"))
    there = f"{PAGE}?semester=Fall+2026&month=2026-09&event={club[CASE_NIGHT]}"
    cost = format_currency(_spent(CARRETAS))
    assert cost in _panel(treasurer.get(there).text)
    answer = _now(visit, "vp").get(there)
    panel = _panel(answer.text)
    assert "What this event cost is visible to the Consulting VP and the treasurer." in panel
    assert cost not in answer.text and "Las Carretas Mexic" not in answer.text and "<form" not in panel
    assert "$124" not in answer.text and "$123" not in answer.text          # nor on its chip
    assert _tile(answer.text, "Your spending linked") == "$0.00"


def test_a_vp_sees_only_their_own_purchases_on_their_own_event(visit, club):
    treasurer = visit("treasurer")
    for which in (PIZZA, THEIR_PIZZA):
        _said(treasurer, _act(treasurer, "link", club[PIZZA_NIGHT], _charge(which)))
    both = _panel(treasurer.get(f"{HERE}&event={club[PIZZA_NIGHT]}").text)
    assert format_currency(_spent(PIZZA) + _spent(THEIR_PIZZA)) + " confirmed" in both
    panel = _panel(_now(visit, "vp").get(f"{HERE}&event={club[PIZZA_NIGHT]}").text)
    assert format_currency(_spent(PIZZA)) + " confirmed" in panel
    assert format_currency(_spent(THEIR_PIZZA)) not in panel


def test_a_vps_panel_shows_what_their_event_cost_and_no_forms(visit, club):
    _guess(_charge(PIZZA), club[PIZZA_NIGHT])
    browser = visit("vp")
    panel = _panel(browser.get(f"{HERE}&event={club[PIZZA_NIGHT]}").text)
    assert "Might be for this event" in panel and "The treasurer confirms these." in panel and "Inferred" not in panel
    assert "<form" not in panel and "Add a charge" not in panel and "/events/charges/pair" not in panel
    assert "Might be for this event" not in _panel(browser.get(f"{HERE}&event={club[HALLOWEEN]}").text)


def test_the_treasurers_panel_asks_about_a_guess_and_lets_a_confirmed_charge_be_changed(visit, club):
    _guess(_charge(PIZZA), club[PIZZA_NIGHT])
    browser = visit("treasurer")
    panel = _panel(browser.get(f"{HERE}&event={club[PIZZA_NIGHT]}").text)
    for action in ("confirm", "refuse", "link"):
        assert f'action="/events/event/{action}"' in panel
    assert f'href="/events/charges/pair?charge={_charge(PIZZA)}"' in panel
    assert 'action="/events/event/move"' not in panel                  # one question at a time until it is answered
    panel = _panel(_said(browser, _act(browser, "confirm", club[PIZZA_NIGHT], _charge(PIZZA))))
    for action in ("move", "unlink"):
        assert f'action="/events/event/{action}"' in panel
    targets = {int(t) for t in re.findall(r'<option value="(\d+)">', panel.split('name="target"')[1].split("</select>")[0])}
    assert targets == {club[HALLOWEEN], club[SUSHI_SOCIAL], club[CASE_NIGHT]}          # within a month of the purchase


@pytest.mark.parametrize("person", LOOKERS)
def test_someone_who_cannot_link_sees_the_panel_and_no_forms(visit, club, person):
    _guess(_charge(PIZZA), club[PIZZA_NIGHT])
    panel = _panel(visit(person).get(f"{HERE}&event={club[HALLOWEEN]}").text)
    assert "Might be for this event" in panel and "The treasurer confirms these." in panel
    assert "<form" not in panel and "Add a charge" not in panel
    assert "<form" not in _panel(visit(person).get(f"{HERE}&event={club[PIZZA_NIGHT]}").text)


@pytest.mark.parametrize("person", WRITERS)
def test_the_treasurer_links_moves_and_unlinks_from_the_panel(visit, club, person):
    browser = visit(person)
    saloon, halloween, sushi = _charge(SALOON), club[HALLOWEEN], club[SUSHI_SOCIAL]
    linked = _act(browser, "link", halloween, saloon)
    assert linked.status_code == 303 and linked.headers["location"] == f"{HERE}&event={halloween}"
    after = browser.get(linked.headers["location"]).text
    assert "Linked." in _panel(after) and "data-changed" in _panel(after)
    assert f"{format_currency(_spent(SALOON))} confirmed, {format_currency(_spent(SALOON) / 40)} per person" in _panel(after)
    assert _links() == {saloon: (halloween, "confirmed")}

    assert f"Moved to Nov 10 · {SUSHI_SOCIAL}." in _panel(_said(browser, _act(browser, "move", halloween, saloon, target=sushi)))
    assert _links() == {saloon: (sushi, "confirmed")}

    assert "Unlinked." in _panel(_said(browser, _act(browser, "unlink", sushi, saloon)))
    assert _links() == {}


def test_linking_from_the_panel_takes_a_purchase_off_another_event(visit, club):
    browser = visit("treasurer")
    _said(browser, _act(browser, "link", club[HALLOWEEN], _charge(SALOON)))
    panel = _panel(browser.get(f"{HERE}&event={club[PIZZA_NIGHT]}").text)
    assert f"(now on Oct 28 · {HALLOWEEN})" in panel
    _said(browser, _act(browser, "link", club[PIZZA_NIGHT], _charge(SALOON)))
    assert _links() == {_charge(SALOON): (club[PIZZA_NIGHT], "confirmed")}


@pytest.mark.parametrize("person", WRITERS)
def test_a_guess_is_confirmed_from_the_panel(visit, club, person):
    pizza = _charge(PIZZA)
    _guess(pizza, club[PIZZA_NIGHT])
    browser = visit(person)
    before = browser.get(HERE).text
    assert f"{format_currency(_spent(PIZZA))} not yet confirmed" in before and "across 0 events" in before
    assert "Confirmed." in _panel(_said(browser, _act(browser, "confirm", club[PIZZA_NIGHT], pizza)))
    assert _links() == {pizza: (club[PIZZA_NIGHT], "confirmed")}
    assert "not yet confirmed" not in browser.get(HERE).text


@pytest.mark.parametrize("action", ["link", "confirm"])
@pytest.mark.parametrize(("event", "which"), [(PIZZA_NIGHT, PIZZA), (PIZZA_NIGHT, THEIR_PIZZA), (CASE_NIGHT, SALOON)])
def test_a_vp_changes_nothing_from_a_panel_on_their_own_event_or_anyone_elses(visit, club, action, event, which):
    if action == "confirm":
        _guess(_charge(which), club[event])
    before = _links()
    answer = _act(visit("vp"), action, club[event], _charge(which))
    assert answer.status_code == 403 and "the treasurer's job" in html.unescape(answer.text)
    assert _links() == before


@pytest.mark.parametrize("action", ["move", "unlink"])
def test_moving_and_unlinking_are_the_treasurers(visit, club, action):
    treasurer = visit("treasurer")
    _said(treasurer, _act(treasurer, "link", club[HALLOWEEN], _charge(SALOON)))
    for person in NOT_WRITERS:
        answer = _act(_now(visit, person), action, club[HALLOWEEN], _charge(SALOON), target=club[PIZZA_NIGHT])
        assert answer.status_code == 403, person
    assert _links() == {_charge(SALOON): (club[HALLOWEEN], "confirmed")}


@pytest.mark.parametrize("person", LOOKERS)
@pytest.mark.parametrize("action", ["link", "confirm"])
def test_a_president_or_member_changes_nothing_from_a_panel(visit, club, person, action):
    _guess(_charge(PIZZA), club[PIZZA_NIGHT])
    before = _links()
    answer = _act(visit(person), action, club[PIZZA_NIGHT], _charge(PIZZA))
    assert answer.status_code == 403
    assert _links() == before


def test_with_the_route_checks_gone_the_backend_still_refuses_a_vp_from_a_panel(visit, club, monkeypatch):
    theirs = _charge(THEIR_PIZZA)
    _guess(theirs, club[PIZZA_NIGHT])
    before = _links()
    loose = clubevents.Scope(scoped=False, lines=frozenset({OWN_COMMITTEE}), title="Membership", can_edit=False, can_add=True)
    monkeypatch.setattr(clubevents, "scope_of", lambda identity: loose)
    browser = visit("vp")
    confirmed = _act(browser, "confirm", club[PIZZA_NIGHT], theirs)
    assert confirmed.status_code == 403 and "yours to confirm" in html.unescape(confirmed.text)
    linked = _act(browser, "link", club[CASE_NIGHT], _charge(SALOON), back=f"{PAGE}?semester=Fall+2026&month=2026-09")
    assert linked.status_code == 403 and "That purchase could not be linked." in linked.text
    assert _links() == before


def test_a_panel_request_the_panel_did_not_offer_is_refused(visit, club):
    browser = visit("treasurer")
    saloon, halloween = _charge(SALOON), club[HALLOWEEN]
    assert _act(browser, "link", halloween, _charge(FAR)).status_code == 409           # too far from the event to be offered
    assert _act(browser, "confirm", halloween, saloon).status_code == 409             # not linked, so nothing to confirm
    assert _act(browser, "unlink", halloween, saloon).status_code == 409
    assert _act(browser, "move", halloween, saloon, target=club[PIZZA_NIGHT]).status_code == 409
    assert _act(browser, "link", halloween, 99_999_999).status_code == 403
    gone = _act(browser, "link", 99_999_999, saloon)
    assert gone.status_code == 404 and "no longer on the calendar" in gone.text
    _said(browser, _act(browser, "link", halloween, saloon))
    assert _act(browser, "move", halloween, saloon, target=club[DEADLINE]).status_code == 409   # more than a month away
    assert _act(browser, "move", halloween, saloon, target=halloween).status_code == 409
    assert _act(browser, "confirm", halloween, saloon).status_code == 409             # already confirmed
    assert _links() == {saloon: (halloween, "confirmed")}


@pytest.mark.parametrize("fields", [
    {"event": "abc", "charge": "1"}, {"event": "1", "charge": ""}, {"event": "1"}, {"charge": "1"}, {"event": "1", "charge": "-2"},
])
@pytest.mark.parametrize("action", ["link", "confirm", "move", "unlink"])
def test_a_panel_form_without_its_numbers_is_refused(visit, club, action, fields):
    answer = visit("treasurer").post(f"{PAGE}/event/{action}", data={"back": HERE, "target": "1"} | fields)
    assert answer.status_code == 400
    assert _links() == {}


def test_a_panel_write_never_sends_the_browser_off_this_page(visit, club):
    answer = _act(visit("treasurer"), "link", club[HALLOWEEN], _charge(SALOON), back="https://elsewhere.example/events?event=1")
    assert answer.status_code == 303 and answer.headers["location"] == f"{PAGE}?event={club[HALLOWEEN]}"


def test_a_panel_write_that_fails_to_save_says_so(visit, club, monkeypatch):
    monkeypatch.setattr(repo, "unlink_transaction_from_event", lambda *a, **k: UpdateResult(error="The database did not answer."))
    browser = visit("treasurer")
    _said(browser, _act(browser, "link", club[HALLOWEEN], _charge(SALOON)))
    answer = _act(browser, "unlink", club[HALLOWEEN], _charge(SALOON))
    assert answer.status_code == 502 and "The database did not answer." in answer.text


# --- "No": a charge that was not for the event ------------------------------------------------------


@pytest.fixture
def tailgate(club) -> int:
    """A Saturday-morning style event on the day of the bar tab: over by 11:30, held nowhere near the bar."""
    fall = term_id_for_semester(repo.load_bundle().terms, FALL)
    stored = repo.sync_events([_row(date(2026, 10, 28), "Morning Tailgate", OWN_COMMITTEE, fall, location="The lawn",
                                    start_time="09:00", end_time="11:30")], "tests")
    assert not stored.error
    data.forget()
    events = repo.load_events()
    return int(events.loc[events["title"] == "Morning Tailgate", "event_id"].iloc[0])


def _groups(panel: str) -> dict[str, str]:
    return {name: part for name, part in re.findall(r'aria-labelledby="ev-(\w+)">(.*?)</section>', panel, re.S)}


def test_a_bar_tab_is_never_a_guess_for_an_event_that_was_over_in_the_morning(visit, club, tailgate):
    assert _charge(SALOON) not in _view_panel(tailgate)["suggested"]
    _guess(_charge(SALOON), tailgate)                                  # one stored before the rule
    groups = _groups(_panel(visit("treasurer").get(f"{HERE}&event={tailgate}").text))
    assert "check" not in groups and "Salty Dog Saloon" in groups["doubt"]
    assert "A bar tab, and this event was over by 11:30 AM" in groups["doubt"]
    assert "a night out not on the calendar" in groups["doubt"]
    assert _links() == {_charge(SALOON): (tailgate, "inferred")}, "looking changes nothing"


def test_the_panel_says_the_day_it_was_bought_and_the_day_it_posted_when_they_differ():
    row = {"transactionid": 1, "amount": -47.25, "transaction_date": "2026-11-23",
           "details": "PURCHASE AUTHORIZED ON 11/21 SOME PIZZA PLACE GAINESVILLE FL"}
    event = pd.Series({"event_date": "2026-11-21", "title": "Tailgate", "location": "The lawn", "start_time": "09:00", "end_time": "11:30"})
    said = clubevents._charge_row(pd.Series(row), event)
    assert said["when"] == "Bought Sat, Nov 21, the same day" and said["posted"] == "Mon, Nov 23"
    same = clubevents._charge_row(pd.Series(row | {"transaction_date": "2026-11-21"}), event)
    assert same["posted"] == ""


@pytest.mark.parametrize("person", WRITERS)
def test_no_takes_a_guess_off_and_never_offers_it_again(visit, club, person):
    pizza, night = _charge(PIZZA), club[PIZZA_NIGHT]
    _guess(pizza, night)
    browser = visit(person)
    assert "Took 1 charge off this event." in _panel(_said(browser, _act(browser, "refuse", night, pizza)))
    assert _links() == {}
    panel = _view_panel(night)
    assert pizza not in panel["suggested"] | panel["inferred"] and pizza in panel["candidates"]      # still there to add by hand


def test_several_bar_tabs_are_saved_as_a_night_out_at_once(visit, club, tailgate):
    _guess(_charge(SALOON), tailgate)
    before = repo.load_bundle().transactions.set_index("transactionid").loc[_charge(SALOON), ["budget_category", "purpose", "amount"]].tolist()
    browser = visit("treasurer")
    assert "Saved 1 charge as an impromptu social." in _panel(_said(browser, _act(browser, "refuse", tailgate, _charge(SALOON), social="1")))
    assert _links() == {}
    filed = repo.load_link_rejections()
    assert filed[["transaction_id", "event_id", "reason"]].values.tolist() == [[_charge(SALOON), 0, "Impromptu social"]]
    after = repo.load_bundle().transactions.set_index("transactionid").loc[_charge(SALOON), ["budget_category", "purpose", "amount"]].tolist()
    assert after == before


@pytest.mark.parametrize("person", NOT_WRITERS)
@pytest.mark.parametrize("more", [{}, {"social": "1"}])
def test_saying_no_is_the_treasurers(visit, club, person, more):
    _guess(_charge(PIZZA), club[PIZZA_NIGHT])
    before = _links()
    assert _act(visit(person), "refuse", club[PIZZA_NIGHT], _charge(PIZZA), **more).status_code == 403
    assert _links() == before and repo.load_link_rejections().empty


def test_no_is_only_for_a_guess_the_panel_shows(visit, club):
    browser = visit("treasurer")
    night, pizza = club[PIZZA_NIGHT], _charge(PIZZA)
    assert _act(browser, "refuse", night, _charge(FAR)).status_code == 409
    _said(browser, _act(browser, "link", night, pizza))
    assert _act(browser, "refuse", night, pizza).status_code == 409                # confirmed: that is Change, not No
    assert _links() == {pizza: (night, "confirmed")}


# --- Syncing events from a file ----------------------------------------------------------------

HEAD = ["Week Date", "Event Title", "Start Time", "End Time", "Location", "Owner", "Audience", "Progress", "Attendance", "Event Description"]
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ICS = b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
DTSTART;VALUE=DATE:20261105
SUMMARY:Board Game Night
LOCATION:Reitz Union
END:VEVENT
END:VCALENDAR
"""


def _workbook(rows=None, sheet: str = FALL) -> bytes:
    rows = rows if rows is not None else [
        (datetime(2026, 10, 28), HALLOWEEN, time(21, 0), None, "Salty Dog Saloon", "Membership", "All members", "Done", 40, None),
        (datetime(2026, 11, 3), "Consulting Case Night", time(18, 0), time(20, 0), "Stuzin 102", "Consulting", "Consulting", "Done", 18, None),
        (datetime(2025, 3, 3), "A row from the wrong year", None, None, None, None, None, None, None, None),
    ]
    book = Workbook()
    page = book.active
    page.title = sheet
    page.append([f"AIS Event Schedule: {sheet}"])
    page.append(HEAD)
    for row in rows:
        page.append(list(row))
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _send(browser, content: bytes | None = None, name: str = "AIS Event Schedule.xlsx", kind: str = XLSX, **kwargs):
    return browser.post(PAGE + "/sync", files={"schedule": (name, _workbook() if content is None else content, kind)}, **kwargs)


def _sealed(text: str) -> str:
    return html.unescape(re.search(r'name="staged" value="([^"]+)"', text).group(1))


def _stored() -> list[str]:
    data.forget()
    return sorted(repo.load_events()["title"])


@pytest.mark.parametrize("person", WRITERS)
def test_the_treasurer_reads_a_schedule_and_nothing_is_stored_until_they_say(visit, person):
    browser = visit(person)
    read = _send(browser)
    assert read.status_code == 200
    assert "AIS Event Schedule.xlsx" in read.text
    assert "2 events in Fall 2026: 2 new, 0 already here (updated)." in read.text
    assert "Fall 2026: skipped 1 rows dated outside that semester." in read.text
    assert _stored() == []

    saved = browser.post(PAGE + "/sync/save", data={"staged": _sealed(read.text)})
    assert saved.status_code == 303 and saved.headers["location"] == PAGE
    assert _stored() == ["Consulting Case Night", HALLOWEEN]
    after = browser.get(PAGE + "?semester=Fall+2026&month=2026-10").text
    assert "Synced: 2 new, 0 updated." in after and _chips(after) == {HALLOWEEN}
    assert "<b>AIS Event Schedule.xlsx</b>" in after and "2 events from 1 file." in after


def test_syncing_the_same_schedule_again_updates_what_is_there(visit):
    browser = visit("treasurer")
    browser.post(PAGE + "/sync/save", data={"staged": _sealed(_send(browser).text)})
    changed = _workbook([
        (datetime(2026, 10, 28), HALLOWEEN, time(21, 0), None, "The Social at Midtown", "Membership", "All members", "Done", 44, None),
        (datetime(2026, 11, 17), "GBM 6", time(18, 0), None, "Hough Hall 140", "Membership", "All members", "Planned", None, None),
    ])
    again = _send(browser, changed)
    assert "2 events in Fall 2026: 1 new, 1 already here (updated)." in again.text
    done = browser.post(PAGE + "/sync/save", data={"staged": _sealed(again.text)})
    assert "Synced: 1 new, 1 updated." in _said(browser, done)
    assert _stored() == ["Consulting Case Night", "GBM 6", HALLOWEEN]
    events = repo.load_events()
    assert events.loc[events["title"] == HALLOWEEN, "location"].iloc[0] == "The Social at Midtown"


def test_a_calendar_export_is_read_too(visit):
    browser = visit("treasurer")
    read = _send(browser, ICS, name="basic.ics", kind="text/calendar")
    assert read.status_code == 200 and "1 new, 0 already here (updated)." in read.text
    browser.post(PAGE + "/sync/save", data={"staged": _sealed(read.text)})
    assert _stored() == ["Board Game Night"]


def test_a_sheet_for_a_term_the_site_does_not_know_is_explained(visit):
    read = _send(visit("treasurer"), _workbook(sheet="Summer 2031", rows=[
        (datetime(2031, 6, 3), "Summer Social", None, None, None, None, None, None, None, None)]))
    assert read.status_code == 200 and "no Summer 2031 term yet" in read.text


@pytest.mark.parametrize(("name", "content", "words"), [
    ("notes.txt", b"Halloween Social, Oct 28", "Choose an event schedule workbook (.xlsx) or a calendar export (.ics)."),
    ("schedule.xlsx", b"this is not a workbook", "Could not read the file"),
    ("schedule.xls", b"\xd0\xcf\x11\xe0", "Could not read the file"),
])
def test_a_file_that_cannot_be_read_is_explained(visit, name, content, words):
    answer = _send(visit("treasurer"), content, name=name)
    assert answer.status_code == 422 and words in answer.text
    assert 'name="staged"' not in answer.text and _stored() == []


def test_sending_no_file_is_explained(visit):
    answer = visit("treasurer").post(PAGE + "/sync", data={"other": "x"})
    assert answer.status_code == 422 and "No file was chosen" in answer.text


def test_a_file_that_is_too_large_is_refused(visit):
    answer = _send(visit("treasurer"), b"x" * (clubevents.MOST_BYTES + 1))
    assert answer.status_code == 413 and "That file is too large." in answer.text
    assert _stored() == []


def test_a_schedule_with_too_many_events_is_refused(visit, monkeypatch):
    monkeypatch.setattr(clubevents, "MOST_EVENTS", 1)
    answer = _send(visit("treasurer"))
    assert answer.status_code == 422 and "That file has too many events" in answer.text


def test_a_file_name_is_shown_safely(visit):
    answer = _send(visit("treasurer"), name='..\\..\\<b onmouseover="x">.xlsx')
    assert answer.status_code == 200
    assert "<b onmouseover" not in answer.text and "&lt;b onmouseover" in answer.text


@pytest.mark.parametrize("person", NOT_WRITERS)
def test_nobody_else_can_read_or_store_a_schedule(visit, person):
    sealed = clubevents.seal(clubevents.stage("s.xlsx", _workbook(), clubevents.open_book(PEOPLE[person]), PEOPLE[person].email))
    browser = visit(person)
    assert _send(browser).status_code == 403
    assert browser.post(PAGE + "/sync/save", data={"staged": sealed}).status_code == 403
    assert _stored() == []


def test_the_events_to_store_must_be_the_ones_this_site_read_for_this_person(visit, monkeypatch):
    browser = visit("treasurer")
    sealed = _sealed(_send(browser).text)
    for forged in ("", "nonsense", sealed[:-4] + "AAAA", sealed + "x"):
        answer = browser.post(PAGE + "/sync/save", data={"staged": forged})
        assert answer.status_code == 409 and "That file has to be read again." in answer.text
    someone_else = clubevents.seal(clubevents.stage("s.xlsx", _workbook(), clubevents.open_book(PEOPLE["treasurer"]), "other@example.test"))
    assert browser.post(PAGE + "/sync/save", data={"staged": someone_else}).status_code == 409
    monkeypatch.setattr(clubevents, "HOURS", -1)                 # read too long ago
    assert browser.post(PAGE + "/sync/save", data={"staged": sealed}).status_code == 409
    assert _stored() == []


def test_a_schedule_with_no_events_cannot_be_stored(visit):
    browser = visit("treasurer")
    read = _send(browser, _workbook(rows=[]))
    assert read.status_code == 200 and "0 events" in read.text
    assert re.search(r'<button class="btn primary" type="submit" disabled>Sync these events</button>', read.text)
    assert browser.post(PAGE + "/sync/save", data={"staged": _sealed(read.text)}).status_code == 422


def test_a_sync_that_fails_to_save_says_so(visit, monkeypatch):
    browser = visit("treasurer")
    sealed = _sealed(_send(browser).text)
    monkeypatch.setattr(repo, "sync_events", lambda *a, **k: UpdateResult(error="The database did not answer."))
    answer = browser.post(PAGE + "/sync/save", data={"staged": sealed})
    assert answer.status_code == 502 and "The database did not answer." in answer.text


@pytest.mark.parametrize("address", ["/sync", "/sync/save", "/link", "/event/link", "/event/confirm", "/event/move", "/event/unlink"])
def test_the_write_addresses_take_only_a_form(visit, address):
    assert visit("treasurer").get(PAGE + address).status_code == 405
