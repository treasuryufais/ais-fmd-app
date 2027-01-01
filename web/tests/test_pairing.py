"""
Events > Charges > Pair one at a time: when a purchase can have been for an event, what one charge is
offered, and that an answer is the treasurer's, about the page as it stands, and never written over.
"""

from __future__ import annotations

import html
import re
from datetime import date

import pytest

import data
import pairing
import timing
from ais_fmd.data import repositories as repo
from ais_fmd.domain import charge_links as cl

from .test_event_charges import (  # noqa: F401 - `club` and `_sample_data` are fixtures
    CASE_NIGHT, CHIPOTLE, GROVE, HALLOWEEN, PIZZA, PIZZA_NIGHT, SALOON, SUSHI_SOCIAL, _charge, _guess, _links, _now, _refused, _said,
    _sample_data, _settled, club)

PAGE = "/events/charges/pair"
EVENT = date(2026, 10, 15)


def _on(details: str, day: int, printed: bool = True) -> timing.Fit:
    spent = date(2026, 10, day)
    return timing.fit((f"PURCHASE AUTHORIZED ON 10/{day:02d} " if printed else "") + details, spent, EVENT)


@pytest.mark.parametrize("details, day, printed, ok", [
    ("LITTLE CAESARS PIZZA", 15, True, True), ("LITTLE CAESARS PIZZA", 14, True, True),        # the day of, or the day before
    ("LITTLE CAESARS PIZZA", 13, True, False), ("LITTLE CAESARS PIZZA", 16, True, False),      # you can't buy the food after
    ("PUBLIX 1560", 12, True, True), ("PUBLIX 1560", 11, True, False), ("PUBLIX 1560", 16, True, False),
    ("SPLITZ BOWLING", 15, True, True), ("SPLITZ BOWLING", 16, True, False),
    ("SPLITZ BOWLING", 16, False, True), ("SPLITZ BOWLING", 18, False, True), ("SPLITZ BOWLING", 19, False, False),  # posts late
    ("SALTY DOG SALOON", 15, True, True), ("SALTY DOG SALOON", 16, True, True),                # a tab closed past midnight
    ("SALTY DOG SALOON", 14, True, False), ("SALTY DOG SALOON", 17, True, False),
    ("ZELLE TO SOMEBODY", 27, False, True), ("ZELLE TO SOMEBODY", 10, False, False),           # paid back after, not before
    ("STICKER MULE", 3, True, True), ("SOME SHOP", 8, True, True), ("SOME SHOP", 7, True, False), ("SOME SHOP", 16, True, False),
])
def test_when_a_purchase_can_have_been_for_an_event(details, day, printed, ok):
    assert _on(details, day, printed).ok is ok


def test_the_nearer_day_counts_for_more_and_the_words_say_which_day_it_was():
    assert _on("LITTLE CAESARS PIZZA", 15).weight > _on("LITTLE CAESARS PIZZA", 14).weight
    assert _on("SPLITZ BOWLING", 15, False).weight > _on("SPLITZ BOWLING", 16, False).weight > _on("SPLITZ BOWLING", 17, False).weight
    assert _on("LITTLE CAESARS PIZZA", 14).says == "Bought the day before"
    assert _on("SPLITZ BOWLING", 16, False).says == "Posted the day after"
    assert _on("ZELLE TO SOMEBODY", 20, False).says == "Paid back 5 days after"
    assert _on("LITTLE CAESARS PIZZA", 15).says == "Bought the same day"


@pytest.mark.parametrize("start, end, over", [
    ("09:00", "11:30", "11:30"), ("09:00", None, "09:00"), ("13:00", "16:30", "16:30"),
    ("15:00", "22:00", None), ("19:00", None, None), ("16:00", None, None), ("21:00", "02:00", None),
    ("7:00", "9:00", None), (None, None, None), ("TBD", "Never", None), ("21:00", "Never", None),          # a bare hour could be either half
])
def test_when_a_daytime_event_was_over(start, end, over):
    found = timing.over_by(start, end)
    assert (f"{found:%H:%M}" if found else None) == over


def test_a_bar_tab_is_not_for_a_morning_event_unless_it_was_held_there():
    morning = {"event_date": "2026-10-15", "title": "Morning Tailgate", "location": "The lawn", "start_time": "09:00", "end_time": "11:30"}
    tab, food = "PURCHASE AUTHORIZED ON 10/15 SALTY DOG SALOON", "PURCHASE AUTHORIZED ON 10/15 LITTLE CAESARS PIZZA"
    assert not timing.fit_event(tab, EVENT, morning).ok and timing.fit_event(food, EVENT, morning).ok
    assert timing.fit_event(tab, EVENT, morning | {"location": "Salty Dog Saloon"}).ok
    assert timing.fit_event(tab, EVENT, morning | {"start_time": "19:00", "end_time": None}).ok


# --- The page ------------------------------------------------------------------------------


def _shown(browser, charge: int, **more) -> str:
    answer = browser.get(PAGE, params={"charge": charge} | more)
    assert answer.status_code == 200
    return html.unescape(answer.text)


def _was(text: str) -> str:
    return re.search(r'name="was" value="([^"]*)"', text).group(1)


def _picks(text: str) -> list[int]:
    return [int(i) for i in re.findall(r'<button class="cand[^>]* value="(\d+)"', text)]


def _answer(browser, charge: int, **fields):
    text = _shown(browser, charge)
    return browser.post(PAGE + "/answer", data={"charge": charge, "was": _was(text), "semester": ""} | fields)


@pytest.mark.parametrize("person, words", [("member", ""), ("vp", "Charges is not part of a VP's pages."), ("president", "Read-only access.")])
def test_only_the_treasurer_pairs(visit, club, person, words):
    charge, before = _charge(PIZZA), _links()
    browser = visit(person)
    sent = {"charge": charge, "event": club[PIZZA_NIGHT], "was": "suggested:1"}
    for answer in (browser.get(PAGE), browser.post(PAGE + "/answer", data=sent), browser.post(PAGE + "/confirm", data={"charge": charge})):
        _refused(answer, 403, words)
    assert _links() == before
    assert "Pair one at a time" not in browser.get("/events/charges").text


@pytest.mark.parametrize("person", ["treasurer", "admin"])
def test_the_page_shows_one_charge_and_the_month_view_leads_to_it(visit, club, person):
    browser = visit(person)
    assert f'href="{PAGE}"' in browser.get("/events/charges?month=2026-10").text
    text = _shown(browser, _charge(PIZZA))
    assert text.count("pairamt") == 1 and '<h2 class="big" id="charge-title">Piesanos Stone Fired</h2>' in text
    assert _picks(text)[0] == club[PIZZA_NIGHT] and "Best match" in text


def test_with_no_events_it_says_where_they_come_from(visit):
    assert "No events yet" in visit("treasurer").get(PAGE).text


def test_a_charge_is_never_offered_an_event_that_was_over_when_it_was_bought(visit, club):
    """It is still under "Another event", marked as over, since the treasurer may know better."""
    charge = _charge(SALOON)                       # bought October 28
    assert _picks(_shown(visit("treasurer"), charge))[0] == club[HALLOWEEN]
    pizza = _shown(visit("treasurer"), _charge(CHIPOTLE))      # food bought October 6, a week after the case night
    over = re.search(r'<optgroup label="Already over by then">(.*?)</optgroup>', pizza, re.S).group(1)
    assert f'value="{club[CASE_NIGHT]}"' in over and club[CASE_NIGHT] not in _picks(pizza)


def test_a_charge_with_a_real_match_comes_before_one_whose_guess_is_on_the_wrong_day(visit, club):
    pizza, grove = _charge(PIZZA), _charge(GROVE)
    _guess(grove, club[PIZZA_NIGHT], 0.95)         # a bar tab eight days before the event it was guessed for
    _guess(pizza, club[PIZZA_NIGHT], 0.6)
    assert f'name="charge" value="{pizza}"' in visit("treasurer").get(PAGE).text


def test_picking_an_event_links_it_as_confirmed_and_brings_up_the_next(visit, club):
    browser, charge = visit("treasurer"), _charge(PIZZA)
    answer = _answer(browser, charge, event=club[PIZZA_NIGHT])
    text = _said(browser, answer)
    assert _links()[charge] == (club[PIZZA_NIGHT], "confirmed")
    assert f"matched to {PIZZA_NIGHT}." in text and f'href="{PAGE}?charge={charge}">Change it' in text
    assert f'name="charge" value="{charge}"' not in text, "an answered charge does not come round again"
    assert "matched to" not in html.unescape(browser.get(PAGE).text), "said once"


def test_the_pile_gets_smaller_by_each_answer_and_no_charge_comes_twice(visit, club):
    browser = visit("treasurer")
    seen, where = [], PAGE
    for _ in range(4):
        text = html.unescape(browser.get(where).text)
        charge = int(re.search(r'name="charge" value="(\d+)"', text).group(1))
        assert charge not in seen
        seen.append(charge)
        where = browser.post(PAGE + "/answer", data={"charge": charge, "was": _was(text), "label": cl.GENERAL}).headers["location"]
    assert re.search(r">4 of \d+ settled<", browser.get(where).text)


def test_a_guess_the_site_stored_is_confirmed(visit, club):
    charge = _charge(PIZZA)
    _guess(charge, club[PIZZA_NIGHT])
    assert _answer(visit("treasurer"), charge, event=club[PIZZA_NIGHT]).status_code == 303
    assert _links()[charge] == (club[PIZZA_NIGHT], "confirmed")


def test_not_for_an_event(visit, club):
    browser, charge = visit("treasurer"), _charge(GROVE)
    wrong = _answer(browser, charge, label=cl.OTHER, note="")
    assert wrong.status_code == 422 and "Add a short note saying what this was." in wrong.text
    text = _said(browser, _answer(browser, charge, label=cl.IMPROMPTU, note="after practice"))
    assert "saved as impromptu social." in text and charge not in _links()
    assert "Saved as impromptu social. Pick an event to change that." in _shown(browser, charge)


def test_a_settled_charge_can_be_changed(visit, club):
    browser, charge = visit("treasurer"), _charge(PIZZA)
    _settled(charge, club[HALLOWEEN])
    assert f"Matched to {HALLOWEEN}. Pick another event to move it." in _shown(browser, charge)
    assert _answer(browser, charge, event=club[PIZZA_NIGHT]).status_code == 303
    assert _links()[charge] == (club[PIZZA_NIGHT], "confirmed")


def test_an_answer_to_a_charge_somebody_settled_meanwhile_is_not_written_over_theirs(visit, club):
    browser, charge = visit("treasurer"), _charge(PIZZA)
    stale = _was(_shown(browser, charge))
    _settled(charge, club[HALLOWEEN])
    text = _said(browser, browser.post(PAGE + "/answer", data={"charge": charge, "was": stale, "event": club[PIZZA_NIGHT]}))
    assert "was changed since you opened it, so your answer was not saved" in text
    assert _links()[charge] == (club[HALLOWEEN], "confirmed")


def test_only_an_event_the_page_offered_is_taken(visit, club):
    browser, charge, before = visit("treasurer"), _charge(CHIPOTLE), _links()
    _refused(_answer(browser, charge, event=999_999), 409, "The page has changed since you opened it.")
    _refused(browser.post(PAGE + "/answer", data={"charge": 999_999, "was": "", "event": club[PIZZA_NIGHT]}), 409, "The page has changed")
    assert _links() == before


def _posted_as(charge: int, details: str, day: str) -> None:
    with data.backend()._connect() as connection:  # noqa: SLF001 - the bank's own text and day have no call that changes them
        changed = connection.execute("UPDATE transactions SET details = ?, transaction_date = ? WHERE transactionid = ?", (details, day, charge))
        assert changed.rowcount == 1
        connection.commit()
    data.forget()


@pytest.mark.parametrize("details, day, taken", [
    ("ZELLE TO SOMEBODY ON 11/17 CLIENT TRIP", "2026-11-17", True),         # 49 days after: someone filed the form late
    ("ZELLE TO SOMEBODY ON 12/29 CLIENT TRIP", "2026-12-29", False),        # 91 days: too long ago
    ("PURCHASE AUTHORIZED ON 11/17 LITTLE CAESARS PIZZA", "2026-11-17", False),     # a shop is paid on the day
])
def test_a_person_can_be_paid_back_up_to_three_months_later(visit, club, details, day, taken):
    browser, charge = visit("treasurer"), _charge(GROVE)
    _posted_as(charge, details, day)
    before, text = _links(), _shown(browser, charge)
    late = text.partition('<optgroup label="More than a month before">')[2].partition("</optgroup>")[0]
    assert (f'value="{club[CASE_NIGHT]}"' in late) is taken
    assert club[CASE_NIGHT] not in _picks(text)          # there to be picked, never the site's own guess
    answer = _answer(browser, charge, event=club[CASE_NIGHT])
    if taken:
        assert answer.status_code == 303 and _links()[charge] == (club[CASE_NIGHT], "confirmed")
        assert f"Matched to {CASE_NIGHT}" in _shown(browser, charge)
    else:
        _refused(answer, 409, "The page has changed")
        assert _links() == before


def test_a_semester_narrows_the_pile(visit, club):
    browser = visit("treasurer")
    every = browser.get(PAGE).text
    fall = browser.get(PAGE, params={"semester": "Fall 2026"}).text
    count = lambda text: int(re.search(r"of (\d+) settled", text).group(1))
    assert count(fall) < count(every) and '<option value="">Since Spring 2026</option>' in every
    assert count(browser.get(PAGE, params={"semester": "Not a term"}).text) == count(every)


# --- The strong matches at once --------------------------------------------------------------


def test_strong_matches_are_listed_before_they_are_confirmed(visit, club):
    browser, pizza, saloon, grove = visit("treasurer"), _charge(PIZZA), _charge(SALOON), _charge(GROVE)
    _guess(pizza, club[PIZZA_NIGHT], 0.9)
    _guess(saloon, club[HALLOWEEN], 0.9)
    _guess(grove, club[PIZZA_NIGHT], 0.9)          # sure of itself, but bought eight days before: a bar is that night
    text = html.unescape(browser.get(PAGE, params={"bulk": "1"}).text)
    assert "Check 2 strong matches at once" in html.unescape(browser.get(PAGE).text)
    ticked = [int(i) for i in re.findall(r'type="checkbox" name="charge" value="(\d+)" checked', text)]
    assert sorted(ticked) == sorted([pizza, saloon])
    assert {i: s for i, (_, s) in _links().items()} == {pizza: "inferred", saloon: "inferred", grove: "inferred"}, "looking confirms nothing"

    sent = {"charge": [str(pizza)], f"event-{pizza}": club[PIZZA_NIGHT], f"event-{saloon}": club[HALLOWEEN]}
    assert "Confirmed 1 match." in _said(browser, browser.post(PAGE + "/confirm", data=sent))
    assert _links()[pizza][1] == "confirmed" and _links()[saloon][1] == "inferred", "an unticked one waits"


def test_a_weak_match_or_one_that_moved_is_not_confirmed_in_bulk(visit, club):
    browser, pizza, grove = visit("treasurer"), _charge(PIZZA), _charge(GROVE)
    _guess(pizza, club[PIZZA_NIGHT], 0.9)
    _guess(grove, club[PIZZA_NIGHT], 0.6)
    before = _links()
    for sent in ({"charge": str(grove), f"event-{grove}": club[PIZZA_NIGHT]}, {"charge": str(pizza), f"event-{pizza}": club[SUSHI_SOCIAL]}):
        _refused(browser.post(PAGE + "/confirm", data=sent), 409, "The page has changed since you opened it.")
    assert _links() == before
    assert "Tick at least one match." in _said(browser, browser.post(PAGE + "/confirm", data={}))
