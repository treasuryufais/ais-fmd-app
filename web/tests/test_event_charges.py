"""
Events > Charges: the month's map, the review that walks its charges one at a time, an event's
possible charges, and who may confirm, link, turn down, file, question or unlink.
"""

from __future__ import annotations

import html
import re
from datetime import date

import pandas as pd
import pytest

import chargemap
import data
import identity as who
from ais_fmd.auth import Identity, Role
from ais_fmd.data import repositories as repo
from ais_fmd.domain import charge_links as cl
from ais_fmd.domain import events as events_domain
from ais_fmd.domain.terms import term_id_for_semester

from .conftest import OTHER_COMMITTEE, OWN_COMMITTEE, PEOPLE, session_cookie

PAGE = "/events/charges"
OCTOBER, NOVEMBER = (2026, 10), (2026, 11)
HERE = PAGE + "?month=2026-10&show=all"
OPENERS, EVERYONE = ["vp", "president", "treasurer", "admin"], ["member", "vp", "president", "treasurer", "admin"]
WRITERS = ["treasurer", "admin"]
ACTORS = ["vp", "treasurer", "admin"]

# Sample purchases the made-up events below are built around: (what the page calls it, its budget line).
SALOON = ("Salty Dog Saloon", OWN_COMMITTEE)             # Oct 28, the Halloween Social's bar tab: suggested for it
PIZZA = ("Piesanos Stone Fired", OWN_COMMITTEE)          # Oct 27, the night of GBM 4: suggested for it
GROVE = ("The Grove", OWN_COMMITTEE)                     # Oct 19, near no event: on none
CHIPOTLE = ("Chipotle", OWN_COMMITTEE)                   # Oct 6, on none
THEIR_PIZZA = ("Piesanos Stone Fired", OTHER_COMMITTEE)  # Consulting's, the night before their workshop: suggested for it
THEIR_ZOOM = ("Zoom.us", OTHER_COMMITTEE)                # Consulting's, on none
SUSHI = ("Hana Sushi", OWN_COMMITTEE)                    # November 10 and 17

HALLOWEEN, PIZZA_NIGHT, SUSHI_SOCIAL = "Halloween Social", "GBM 4 - Pizza Night", "Sushi Social"
CASE_NIGHT, WORKSHOP, FAR_AWAY = "Case Night Dinner", "Consulting Workshop", "Spring Kickoff"


def _wipe() -> None:
    """A reseed leaves these tables alone, so the tests empty them themselves."""
    with data.backend()._connect() as connection:  # noqa: SLF001 - there is no shared call that deletes events
        for table in ("event_link_rejections", "event_links", "events"):
            connection.execute(f"DELETE FROM {table}")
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
    """Membership's and Consulting's events around the end of October; the answer is each event's id by its title."""
    terms = repo.load_bundle().terms
    fall, spring = term_id_for_semester(terms, "Fall 2026"), term_id_for_semester(terms, "Spring 2026")
    assert fall and spring
    stored = repo.sync_events([
        _row(date(2026, 9, 29), CASE_NIGHT, OTHER_COMMITTEE, fall, location="Las Carretas", attendance=18),
        _row(date(2026, 10, 27), PIZZA_NIGHT, OWN_COMMITTEE, fall, location="Hough Hall 140", attendance=55),
        _row(date(2026, 10, 27), WORKSHOP, OTHER_COMMITTEE, fall, location="Hough Hall 120", attendance=12),
        _row(date(2026, 10, 28), HALLOWEEN, OWN_COMMITTEE, fall, location="Salty Dog Saloon", attendance=40),
        _row(date(2026, 11, 10), SUSHI_SOCIAL, OWN_COMMITTEE, fall, location="Hana Sushi", attendance=26),
        _row(date(2026, 2, 3), FAR_AWAY, OWN_COMMITTEE, spring),
    ], "tests")
    assert not stored.error and stored.updated == 6
    data.forget()
    events = repo.load_events()
    return dict(zip(events["title"], events["event_id"].astype(int)))


def _model(person: str, month: tuple[int, int] = OCTOBER) -> cl.ViewModel:
    """The whole month as this person's page is built from it."""
    data.forget()
    return chargemap.view(chargemap.open_book(PEOPLE[person]), chargemap.Asked(month=month, show="all"))["full"]


def _charge(which: tuple[str, int]) -> int:
    """October's one purchase with this name on this budget line."""
    label, line = which
    found = [c.id for c in _model("treasurer").charges.values() if c.label == label and c.committee_id == line]
    assert len(found) == 1, (which, found)
    return found[0]


def _amount(which: tuple[str, int]) -> float:
    return _model("treasurer").charges[_charge(which)].amount


def _links() -> dict[int, tuple[int, str]]:
    data.forget()
    links = repo.load_event_links()
    return {int(r.transaction_id): (int(r.event_id), str(r.status)) for r in links.itertuples()}


def _guess(charge: int, event: int, confidence: float = 0.7) -> None:
    """A link the rules inferred, as seeding history stores it: 0.85 and up is a strong match, under 0.5 a weak guess."""
    result = repo.record_inferred_links(
        [{"transaction_id": charge, "event_id": event, "confidence": confidence, "reason": "Same day; already categorized to Membership."}],
        "tests")
    assert result.updated == 1 and not result.error
    data.forget()


def _settled(charge: int, event: int) -> None:
    """A link the treasurer confirmed."""
    result = repo.link_transactions_to_events([(charge, event)], "tests", None)
    assert result.updated == 1 and not result.error and not result.failed
    data.forget()


def _map(text: str) -> str:
    """The map itself; the narrow-screen list after it repeats every charge and event."""
    return text.split('<div class="cm-list">')[0]


def _boxes(text: str) -> dict[int, str]:
    """Each charge on the map and how sure its link is."""
    return {int(i): tier for i, tier in re.findall(r'class="cm-charge cc c\d+ \w+(?: sel)?" data-charge="(\d+)" data-tier="(\w+)"', text)}


def _cards(text: str) -> dict[int, bool]:
    """Each event on the map, and whether a charge may be dropped on it."""
    return {int(i): bool(drop) for i, drop in re.findall(r'class="cm-event cc c\d+" data-event="(\d+)"( data-drop)?', _map(text))}


def _card(text: str, event: int) -> str:
    return re.search(rf'<div class="cm-event cc c\d+" data-event="{event}".*?</div>\s*</div>', _map(text), re.S).group(0)


def _panel(text: str) -> str:
    found = re.search(r"<dialog.*?</dialog>", text, re.S)
    return html.unescape(found.group(0)) if found else ""


def _post(browser, action: str, back: str = HERE, **fields):
    sent = {"back": back} | {k: [str(x) for x in v] if isinstance(v, (list, tuple)) else str(v) for k, v in fields.items()}
    return browser.post(f"{PAGE}/{action}", data=sent)


def _now(visit, person: str):
    """Someone else at the same browser: the last person's session, which the site set again as it answered, goes first."""
    visit(person).cookies.clear()
    return visit(person)


def _said(browser, answer) -> str:
    """The page a write sent the browser on to."""
    assert answer.status_code == 303, html.unescape(answer.text)[:400]
    return html.unescape(browser.get(answer.headers["location"]).text)


def _refused(answer, status: int, words: str) -> None:
    assert answer.status_code == status, (answer.status_code, html.unescape(answer.text)[:300])
    assert words in html.unescape(answer.text)


def _loosen(monkeypatch, person: str = "vp") -> None:
    """
    The route's own checks, as if a mistake there let this person through: the page's
    picture of every committee and leave to act, while the repository is still handed
    their own budget lines (and still knows a President changes nothing).
    """
    lines = frozenset({OWN_COMMITTEE}) if person == "vp" else frozenset()
    loose = chargemap.Scope(scoped=False, lines=lines, title="Membership", is_treasurer=False, can_act=True)
    monkeypatch.setattr(chargemap, "scope_of", lambda identity: loose)


class _Clock(date):
    """A fixed today for the page's choice of month."""

    @classmethod
    def today(cls):
        return cls(2026, 11, 3)


# --- Opening the page ----------------------------------------------------------------------


@pytest.mark.parametrize("person", OPENERS)
def test_officers_and_up_open_the_map(visit, club, person):
    answer = visit(person).get(HERE)
    assert answer.status_code == 200
    assert _charge(SALOON) in _boxes(answer.text) and club[HALLOWEEN] in _cards(answer.text)
    assert 'aria-current="page">Charges</a>' in answer.text


def test_a_member_is_refused(visit, club):
    browser = visit("member")
    assert browser.get(HERE).status_code == 403
    for action in ("confirm", "link", "dispute", "unlink", "undo", "reject", "file", "unfile", "event"):
        assert _post(browser, action, charge=_charge(SALOON), event=club[HALLOWEEN], note="Not ours at all.", label="Payback").status_code == 403
    assert _links() == {}


@pytest.mark.parametrize("person", OPENERS)
def test_with_no_events_the_page_says_where_they_come_from(visit, person):
    answer = visit(person).get(PAGE)
    assert answer.status_code == 200
    assert "<b>No events yet</b>" in answer.text and 'href="/events"' in answer.text
    assert 'class="cm"' not in answer.text


def test_a_vp_with_no_committee_is_told_to_ask_the_treasurer(client, club):
    nobody = Identity("new-vp@example.test", Role.OFFICER, None)
    client.cookies.set("fmd_session", session_cookie({who.SESSION_SAMPLE: who.to_session(nobody, "sample")}))
    answer = client.get(HERE)
    assert answer.status_code == 200
    assert "No committee assigned to your account" in answer.text
    assert HALLOWEEN not in answer.text and "data-charge" not in answer.text


@pytest.mark.parametrize("person", OPENERS)
def test_the_heading_says_whose_charges_and_who_only_looks(visit, club, person):
    text = html.unescape(visit(person).get(HERE).text)
    if person == "vp":
        assert "Membership's charges next to the events they paid for." in text
    else:
        assert "Every charge next to the event it paid for" in text
    assert ("View only</span>" in text) == (person == "president")
    assert ("view-only access, so there is nothing to change" in text) == (person == "president")
    assert ("Drag a charge onto an event to link it." in text) == (person != "president")


# --- A VP's own committee ------------------------------------------------------------------


def test_a_vp_sees_only_their_own_committees_charges(visit, club):
    theirs, ours = _charge(THEIR_PIZZA), _charge(SALOON)
    everyone = _boxes(visit("treasurer").get(HERE).text)
    assert theirs in everyone and ours in everyone
    answer = _now(visit, "vp").get(HERE)
    shown = _boxes(answer.text)
    assert ours in shown and theirs not in shown
    assert f'data-charge="{theirs}"' not in answer.text and f'data-charge="{_charge(THEIR_ZOOM)}"' not in answer.text
    assert {c.committee_id for c in _model("vp").charges.values()} == {OWN_COMMITTEE}


def test_a_vp_sees_another_committees_event_without_its_money_and_cannot_drop_on_it(visit, club):
    _settled(_charge(THEIR_PIZZA), club[WORKSHOP])
    as_treasurer = visit("treasurer").get(HERE).text
    assert _cards(as_treasurer) == {club[PIZZA_NIGHT]: True, club[WORKSHOP]: True, club[HALLOWEEN]: True}
    assert "$127 confirmed" in _card(as_treasurer, club[WORKSHOP])
    as_vp = _now(visit, "vp").get(HERE).text
    assert _cards(as_vp) == {club[PIZZA_NIGHT]: True, club[WORKSHOP]: False, club[HALLOWEEN]: True}
    card = _card(as_vp, club[WORKSHOP])
    assert "Money visible to Consulting and the treasurer" in card and "$" not in card


def test_a_president_can_drop_nothing_and_confirm_nothing(visit, club):
    _guess(_charge(PIZZA), club[PIZZA_NIGHT])
    text = visit("president").get(HERE).text
    assert set(_cards(text).values()) == {False}
    assert 'draggable="true"' not in text and "cm-ok" not in text and 'id="dropform"' not in text and 'id="bulk"' not in text


def test_a_vp_naming_another_committee_is_refused(visit, club):
    browser = visit("vp")
    _refused(browser.get(f"{HERE}&committee={OTHER_COMMITTEE}"), 403, "That is another committee's page.")
    assert browser.get(f"{HERE}&committee={OWN_COMMITTEE}").status_code == 200
    # ... and in the address a form says it was sent from.
    _refused(_post(browser, "confirm", back=f"{HERE}&committee={OTHER_COMMITTEE}", charge=_charge(SALOON)), 403,
             "That is another committee's page.")


@pytest.mark.parametrize("person", ["president", "treasurer", "admin"])
def test_the_rest_narrow_the_map_to_one_committee(visit, club, person):
    answer = visit(person).get(f"{HERE}&committee={OTHER_COMMITTEE}")
    assert answer.status_code == 200
    shown = _boxes(answer.text)
    assert _charge(THEIR_PIZZA) in shown and _charge(SALOON) not in shown
    assert f'<option value="{OTHER_COMMITTEE}" selected>Consulting</option>' in answer.text
    assert "chargetable" not in answer.text               # the by-committee table is for all committees at once


def test_a_committee_nobody_spent_for_is_not_a_choice(visit, club):
    answer = visit("treasurer").get(f"{HERE}&committee=999")
    assert answer.status_code == 200 and _charge(SALOON) in _boxes(answer.text)
    assert '<option value="" selected' not in answer.text and "All committees</option>" in answer.text


# --- Month, filter, and the month in numbers -----------------------------------------------


def test_the_month_is_in_the_address(visit, club):
    browser = visit("treasurer")
    october, november = browser.get(HERE).text, browser.get(PAGE + "?month=2026-11&show=all").text
    assert club[HALLOWEEN] in _cards(october) and club[SUSHI_SOCIAL] not in _cards(october)
    assert club[SUSHI_SOCIAL] in _cards(november) and club[HALLOWEEN] not in _cards(november)
    assert '<option value="2026-11" selected>November 2026</option>' in november
    assert 'href="/events/charges?month=2026-10&amp;show=all" title="Previous month"' in november
    assert 'href="/events/charges?month=2026-12&amp;show=all" title="Next month"' in november


def test_with_no_month_named_it_is_this_month_or_the_last_with_charges(visit, club, monkeypatch):
    monkeypatch.setattr(chargemap, "date", _Clock)
    browser = visit("treasurer")
    assert '<option value="2026-11" selected>' in browser.get(PAGE).text
    for nonsense in ("2026-13", "soon", "1999-01", "2026-1"):
        assert '<option value="2026-11" selected>' in browser.get(f"{PAGE}?month={nonsense}").text


def test_show_keeps_what_needs_review_by_default(visit, club):
    confirmed, guessed, loose = _charge(SALOON), _charge(PIZZA), _charge(GROVE)
    _settled(confirmed, club[HALLOWEEN])
    _guess(guessed, club[PIZZA_NIGHT])
    browser = visit("treasurer")
    review = _boxes(browser.get(PAGE + "?month=2026-10").text)
    assert guessed in review and loose in review and confirmed not in review
    assert set(_boxes(browser.get(PAGE + "?month=2026-10&show=confirmed").text)) == {confirmed}
    everything = _boxes(browser.get(HERE).text)
    assert {confirmed, guessed, loose} <= set(everything)
    assert everything[confirmed] == "confirmed" and everything[guessed] == "probable" and everything[loose] == "none"
    assert _boxes(browser.get(PAGE + "?month=2026-10&show=nonsense").text) == review
    # Events stay whatever the filter.
    assert club[HALLOWEEN] in _cards(browser.get(PAGE + "?month=2026-10").text)


def test_how_sure_a_guess_is_decides_its_word(visit, club):
    _guess(_charge(SALOON), club[HALLOWEEN], 0.92)
    _guess(_charge(PIZZA), club[PIZZA_NIGHT], 0.7)
    _guess(_charge(GROVE), club[PIZZA_NIGHT], 0.3)
    text = html.unescape(visit("treasurer").get(HERE).text)
    shown = _boxes(text)
    assert (shown[_charge(SALOON)], shown[_charge(PIZZA)], shown[_charge(GROVE)]) == ("strong", "probable", "weak")
    # The key shows the lines that are on screen, and no others.
    key = re.search(r'<ul class="cm-legend".*?</ul>', text, re.S).group(0)
    assert "≈ Strong match" in key and "≈ Probable" in key and "? Weak guess" in key
    assert "Confirmed" not in key and "Not on an event" not in key
    assert text.count('class="cm-q"') == 2                 # the weak guess's "?", on the map and in the list


@pytest.mark.parametrize("person", ["vp", "treasurer", "president"])
def test_the_review_card_counts_the_month(visit, club, person):
    _settled(_charge(SALOON), club[HALLOWEEN])
    full = _model(person)
    done, open_ = cl.progress(full), [c for c in full.charges.values() if c.state in (cl.INFERRED, cl.SUGGESTED, cl.UNLINKED)]
    text = html.unescape(visit(person).get(HERE).text)
    card = text[text.index('id="review"'):].split("</section>")[0]
    assert f"{cl.plural(len(open_), 'charge')} to review</h2>" in card
    assert f"<p>{done['done']} of {done['total']} done in October. ${sum(c.amount for c in open_):,.0f} still to match.</p>" in card
    picture = cl.money_picture(full)
    assert f"Confirmed <b>${picture['confirmed'][0]:,.0f}</b> <small>(1 charge)</small>" in card
    assert f"Not on an event <b>${picture['none'][0]:,.0f}</b>" in card
    assert "No event needed" not in card and "Not yet confirmed" not in card, "a part with nothing in it is left out"
    # Whoever can answer is given the way in, at the clearest match first.
    start = f'href="{HERE}&charge={cl.review_queue(full)[0]}" data-opens-panel>Start reviewing</a>'
    assert (start in card) == (person != "president")


def test_a_month_with_everything_settled_says_it_is_done(visit, club, monkeypatch):
    monkeypatch.setattr(chargemap.cl, "review_queue", lambda model: [])
    card = html.unescape(visit("treasurer").get(HERE).text)
    card = card[card.index('id="review"'):].split("</section>")[0]
    assert "October is done</h2>" in card and "Start reviewing" not in card


def test_the_treasurer_gets_a_row_per_committee_that_narrows_the_map(visit, club):
    _guess(_charge(PIZZA), club[PIZZA_NIGHT])
    text = visit("treasurer").get(HERE).text
    table = text[text.index('class="grid plain chargetable"'):].split("</table>")[0]
    assert f'<a href="/events/charges?month=2026-10&amp;committee={OWN_COMMITTEE}&amp;show=all">Membership</a>' in table
    assert f'<a href="/events/charges?month=2026-10&amp;committee={OTHER_COMMITTEE}&amp;show=all">Consulting</a>' in table
    rows = {r["name"]: r for r in cl.committee_table(_model("treasurer"), date.today())}
    assert f'data-label="Not yet confirmed">${rows["Membership"]["unconfirmed"]:,.0f}</td>' in table
    assert ">Total</th>" in table
    assert "chargetable" not in _now(visit, "vp").get(HERE).text


def test_a_month_with_nothing_says_so(visit, club, monkeypatch):
    monkeypatch.setattr(chargemap, "date", type("Later", (date,), {"today": classmethod(lambda cls: cls(2031, 3, 5))}))
    answer = visit("treasurer").get(PAGE + "?month=2031-03")
    assert answer.status_code == 200
    assert "<b>Nothing in March</b>" in answer.text and 'class="cm"' not in answer.text


def test_the_narrow_layout_lists_each_event_with_its_charges(visit, club):
    _settled(_charge(SALOON), club[HALLOWEEN])
    text = visit("vp").get(HERE).text
    listed = text[text.index('<div class="cm-list">'):]
    halloween = listed[listed.index(HALLOWEEN):].split('<div class="cm-group">')[0]
    assert f'id="charge-{_charge(SALOON)}"' in halloween and "Salty Dog Saloon" in halloween
    assert "No charges on this event." in listed and "Not on an event<small>" in listed
    assert f'id="charge-{_charge(GROVE)}"' in listed.split("Not on an event<small>")[1]


# --- One charge, opened --------------------------------------------------------------------


def test_a_charges_panel_asks_one_question(visit, club):
    charge = _charge(SALOON)
    _guess(charge, club[HALLOWEEN], 0.9)
    panel = _panel(visit("treasurer").get(f"{HERE}&charge={charge}").text)
    assert "Which event was this for?</h2>" in panel
    assert f"<strong>${_amount(SALOON):,.2f}</strong><b>Salty Dog Saloon</b><span>Wed Oct 28, " in panel
    assert f'<small title="match score 0.90">Strong match</small><b>{HALLOWEEN}</b>' in panel
    assert "<span>Wed Oct 28. Paid the same day as the event, already in Membership.</span>" in panel
    assert "<summary>Details</summary>" in panel and "Bank text" in panel


@pytest.mark.parametrize("person", OPENERS)
def test_what_the_panel_offers_for_a_guessed_link(visit, club, person):
    charge = _charge(PIZZA)
    _guess(charge, club[PIZZA_NIGHT])
    panel = _panel(visit(person).get(f"{HERE}&charge={charge}").text)
    assert ('action="/events/charges/confirm"' in panel and "Yes, confirm</button>" in panel) == (person in ACTORS)
    # A VP's no to a stored link needs a reason; the treasurer's is one click.
    assert ("Not this event</a>" in panel) == (person == "vp")
    assert ('action="/events/charges/reject"' in panel) == (person in WRITERS)
    assert "Unlink</a>" not in panel, "unlinking is for a link somebody confirmed"
    assert ("Link to this event</button>" in panel and 'action="/events/charges/file"' in panel) == (person in ACTORS)
    assert ("View only: the treasurer and the committee's VP confirm links." in panel) == (person == "president")
    if person == "president":
        assert "<form" not in panel


@pytest.mark.parametrize("person", ACTORS)
def test_what_the_panel_offers_for_a_confirmed_link(visit, club, person):
    charge = _charge(PIZZA)
    _settled(charge, club[PIZZA_NIGHT])
    panel = _panel(visit(person).get(f"{HERE}&charge={charge}").text)
    assert f"<small>Confirmed for</small><b>{PIZZA_NIGHT}</b>" in panel
    assert 'action="/events/charges/confirm"' not in panel and 'action="/events/charges/reject"' not in panel
    if person == "vp":
        assert "Not this event</a>" in panel
        assert 'action="/events/charges/link"' not in panel and 'action="/events/charges/file"' not in panel
        assert 'Only the treasurer can move a confirmed link. If it\'s wrong, choose "Not this event".' in panel
    else:
        assert "Unlink</a>" in panel and "Link to this event</button>" in panel and "Not this event" not in panel


@pytest.mark.parametrize("person", ACTORS)
def test_a_suggestion_gets_yes_and_no_and_an_unlinked_charge_gets_the_other_answers(visit, club, person):
    browser = visit(person)
    panel = _panel(browser.get(f"{HERE}&charge={_charge(SALOON)}").text)
    assert f">Possible match</small><b>{HALLOWEEN}</b>" in panel
    yes = re.search(r'<form method="post" action="/events/charges/link" class="inline">(.*?)</form>', panel, re.S).group(1)
    assert f'name="event" value="{club[HALLOWEEN]}"' in yes and "Yes, confirm</button>" in yes
    assert 'action="/events/charges/reject"' in panel, "anyone who may answer can turn a suggestion down"
    assert f'<option value="{club[HALLOWEEN]}"' not in panel          # the suggested event has its own button
    panel = _panel(browser.get(f"{HERE}&charge={_charge(GROVE)}").text)
    assert "No event matched. What was it?" in panel and "rv-match" not in panel
    # With nothing to go on, the kinds of spending are open, on the likeliest one.
    assert '<details class="payfold rv-fold" name="rv-more" open>' in panel
    assert '<input type="radio" name="label" value="General spending" required checked>' in panel
    assert [kind for kind in cl.NO_EVENT_LABELS if f'name="label" value="{kind}"' in panel] == list(cl.NO_EVENT_LABELS)
    assert f'<option value="{club[PIZZA_NIGHT]}">Tue Oct 27 · {PIZZA_NIGHT}</option>' in panel
    # A VP is offered their own committee's events only; nobody is offered one more than a month away.
    assert (f'<option value="{club[WORKSHOP]}"' in panel) == (person != "vp")
    assert f'<option value="{club[FAR_AWAY]}"' not in panel
    assert ("(your committee's)" in panel) == (person == "vp")


def test_a_suggestion_can_be_confirmed_from_its_box(visit, club):
    charge = _charge(SALOON)
    text = visit("vp").get(HERE).text
    box = re.search(rf'<div class="cm-charge[^>]*data-charge="{charge}".*?</form>', text, re.S).group(0)
    assert 'action="/events/charges/link"' in box and f'name="event" value="{club[HALLOWEEN]}"' in box
    assert 'action="/events/charges/link" class="cm-okform"' not in _now(visit, "president").get(HERE).text


def test_a_charge_outside_the_month_or_the_committee_opens_nothing(visit, club):
    browser = visit("vp")
    for charge in (_charge(THEIR_PIZZA), 999999):
        answer = browser.get(f"{HERE}&charge={charge}")
        assert answer.status_code == 200
        panel = _panel(answer.text)
        assert "This charge isn't in the month you're looking at." in panel
        assert "Piesanos" not in panel and "<form" not in panel


def test_the_second_steps_are_for_whoever_may_take_them(visit, club):
    charge = _charge(PIZZA)
    _guess(charge, club[PIZZA_NIGHT])
    browser = visit("vp")
    panel = _panel(browser.get(f"{HERE}&charge={charge}&step=dispute").text)
    assert "Why isn't this charge for that event?" in panel and "Send to the treasurer</button>" in panel
    assert 'action="/events/charges/unlink"' not in _panel(browser.get(f"{HERE}&charge={charge}&step=unlink").text)
    browser = _now(visit, "treasurer")
    panel = _panel(browser.get(f"{HERE}&charge={charge}&step=unlink").text)
    assert "Reason (optional)" in panel and 'action="/events/charges/unlink"' in panel
    assert 'action="/events/charges/dispute"' not in _panel(browser.get(f"{HERE}&charge={charge}&step=dispute").text)
    browser = _now(visit, "president")
    for step in ("dispute", "unlink"):
        assert "<form" not in _panel(browser.get(f"{HERE}&charge={charge}&step={step}").text)


# --- Confirm -------------------------------------------------------------------------------


@pytest.mark.parametrize("person", ACTORS)
def test_confirming_a_guess(visit, club, person):
    charge = _charge(PIZZA)
    _guess(charge, club[PIZZA_NIGHT])
    browser = visit(person)
    answer = _post(browser, "confirm", charge=charge)
    assert answer.status_code == 303 and answer.headers["location"] == f"{HERE}#charge-{charge}"
    assert f"Confirmed. {PIZZA_NIGHT} now has 1 confirmed cost." in _said(browser, answer)
    assert _links() == {charge: (club[PIZZA_NIGHT], "confirmed")}
    history = repo.load_link_history(charge)
    assert history.iloc[0]["actor"] == PEOPLE[person].email and "confirmed" in history.iloc[0]["new_value"]


def test_the_panel_then_shows_who_confirmed_it(visit, club):
    charge = _charge(PIZZA)
    _guess(charge, club[PIZZA_NIGHT])
    browser = visit("treasurer")
    assert _post(browser, "confirm", charge=charge).status_code == 303
    panel = _panel(browser.get(f"{HERE}&charge={charge}").text)
    assert f"<li>Confirmed: {PIZZA_NIGHT} (2026-10-27) by {PEOPLE['treasurer'].email} on " in panel


@pytest.mark.parametrize("person", ["member", "president"])
def test_those_who_only_look_confirm_nothing(visit, club, person):
    charge = _charge(PIZZA)
    _guess(charge, club[PIZZA_NIGHT])
    assert _post(visit(person), "confirm", charge=charge).status_code == 403
    assert _links() == {charge: (club[PIZZA_NIGHT], "inferred")}


def test_a_vp_cannot_confirm_another_committees_link(visit, club):
    theirs = _charge(THEIR_PIZZA)
    _guess(theirs, club[WORKSHOP])
    _refused(_post(visit("vp"), "confirm", charge=theirs), 403, "That charge is not yours to change.")
    assert _links() == {theirs: (club[WORKSHOP], "inferred")}


def test_the_backend_refuses_a_vp_another_committees_link_whatever_the_route_thinks(visit, club, monkeypatch):
    theirs = _charge(THEIR_PIZZA)
    _guess(theirs, club[WORKSHOP])
    _loosen(monkeypatch)
    _refused(_post(visit("vp"), "confirm", charge=theirs), 403, "That charge wasn't yours to confirm, so it was left alone.")
    assert _links() == {theirs: (club[WORKSHOP], "inferred")}


def test_the_backend_refuses_the_president_whatever_the_route_thinks(visit, club, monkeypatch):
    charge = _charge(PIZZA)
    _guess(charge, club[PIZZA_NIGHT])
    _loosen(monkeypatch, "president")
    browser = visit("president")
    _refused(_post(browser, "confirm", charge=charge), 403, repo.READ_ONLY_MESSAGE)
    _refused(_post(browser, "link", charge=_charge(GROVE), event=club[PIZZA_NIGHT]), 403, repo.READ_ONLY_MESSAGE)
    assert _links() == {charge: (club[PIZZA_NIGHT], "inferred")}


def test_only_a_guessed_link_can_be_confirmed(visit, club):
    browser = visit("treasurer")
    _refused(_post(browser, "confirm", charge=_charge(GROVE)), 409, "The page has changed since you opened it.")       # on no event
    _refused(_post(browser, "confirm", charge=_charge(SALOON)), 409, "The page has changed since you opened it.")      # only suggested
    _settled(_charge(PIZZA), club[PIZZA_NIGHT])
    _refused(_post(browser, "confirm", charge=_charge(PIZZA)), 409, "The page has changed since you opened it.")       # already confirmed
    assert _links() == {_charge(PIZZA): (club[PIZZA_NIGHT], "confirmed")}


def test_a_weeks_strong_matches_are_confirmed_together(visit, club):
    strong, also, weak = _charge(SALOON), _charge(PIZZA), _charge(GROVE)
    _guess(strong, club[HALLOWEEN], 0.9)
    _guess(also, club[PIZZA_NIGHT], 0.88)
    _guess(weak, club[PIZZA_NIGHT], 0.3)
    browser = visit("treasurer")
    text = html.unescape(browser.get(HERE).text)
    assert "✓ Confirm this week's strong matches (2)" in text
    answer = _post(browser, "confirm", charge=[strong, also])
    assert f"Confirmed 2 links · ${_amount(SALOON) + _amount(PIZZA):,.0f}." in _said(browser, answer)
    assert _links() == {strong: (club[HALLOWEEN], "confirmed"), also: (club[PIZZA_NIGHT], "confirmed"), weak: (club[PIZZA_NIGHT], "inferred")}


def test_several_at_once_never_include_a_weak_guess(visit, club):
    strong, weak = _charge(SALOON), _charge(GROVE)
    _guess(strong, club[HALLOWEEN], 0.9)
    _guess(weak, club[PIZZA_NIGHT], 0.3)
    browser = visit("treasurer")
    _refused(_post(browser, "confirm", charge=[strong, weak]), 409, "The page has changed since you opened it.")
    assert _links()[strong] == (club[HALLOWEEN], "inferred")
    # One at a time, a weak guess can be confirmed.
    assert _post(browser, "confirm", charge=weak).status_code == 303
    assert _links()[weak] == (club[PIZZA_NIGHT], "confirmed")


@pytest.mark.parametrize("person", ACTORS)
def test_the_bulk_confirm_asks_first(visit, club, person):
    strong, probable, weak = _charge(SALOON), _charge(PIZZA), _charge(GROVE)
    _guess(strong, club[HALLOWEEN], 0.9)
    _guess(probable, club[PIZZA_NIGHT], 0.7)
    _guess(weak, club[PIZZA_NIGHT], 0.3)
    total = _amount(SALOON) + _amount(PIZZA)
    browser = visit(person)
    text = html.unescape(browser.get(HERE).text)
    assert f'title="Confirm every strong and probable match at once: ${total:,.0f}. It asks first.">Confirm 2 likely</a>' in text
    assert "Yes, confirm them" not in text
    asking = html.unescape(browser.get(HERE + "&bulk=1").text)
    assert f"<b>Confirm 2 links worth ${total:,.0f} in October?</b> Membership 2 (${total:,.0f}). 1 weak guess left for you to check." in asking
    assert "Confirmed links count as what each event cost." in asking and "Yes, confirm them</button>" in asking
    assert 'href="/events/charges?month=2026-10&show=all#review">Cancel</a>' in asking
    sent = re.findall(r'name="charge" value="(\d+)"', asking[asking.index('id="review"'):].split("</section>")[0])
    assert sorted(int(i) for i in sent) == sorted([strong, probable])
    answer = _post(browser, "confirm", charge=sent)
    assert f"Confirmed 2 links · ${total:,.0f}." in _said(browser, answer)
    assert _links()[weak] == (club[PIZZA_NIGHT], "inferred") and _links()[strong][1] == _links()[probable][1] == "confirmed"


def test_with_nothing_to_bulk_confirm_there_is_no_button(visit, club):
    text = html.unescape(visit("treasurer").get(HERE + "&bulk=1").text)
    assert "likely</a>" not in text and "Yes, confirm them" not in text and "Start reviewing</a>" in text


def test_a_vps_bulk_confirm_is_their_own_committees(visit, club):
    ours, theirs = _charge(PIZZA), _charge(THEIR_PIZZA)
    _guess(ours, club[PIZZA_NIGHT])
    _guess(theirs, club[WORKSHOP])
    browser = visit("vp")
    assert ">Confirm 1 likely</a>" in html.unescape(browser.get(HERE).text)
    _refused(_post(browser, "confirm", charge=[ours, theirs]), 403, "That charge is not yours to change.")
    assert _links() == {ours: (club[PIZZA_NIGHT], "inferred"), theirs: (club[WORKSHOP], "inferred")}


def test_a_partly_refused_bulk_confirm_says_what_was_left(visit, club, monkeypatch):
    ours, theirs = _charge(PIZZA), _charge(THEIR_PIZZA)
    _guess(ours, club[PIZZA_NIGHT])
    _guess(theirs, club[WORKSHOP])
    _loosen(monkeypatch)
    browser = visit("vp")
    answer = _post(browser, "confirm", charge=[ours, theirs])
    assert "Confirmed 1 link. 1 charge weren't yours to confirm, so they were left alone." in _said(browser, answer)
    assert _links() == {ours: (club[PIZZA_NIGHT], "confirmed"), theirs: (club[WORKSHOP], "inferred")}


# --- Link, move, undo ----------------------------------------------------------------------


@pytest.mark.parametrize("person", ACTORS)
def test_linking_a_charge_to_an_event_and_taking_it_back(visit, club, person):
    charge = _charge(GROVE)
    browser = visit(person)
    answer = _post(browser, "link", charge=charge, event=club[PIZZA_NIGHT])
    assert answer.headers.get("location") == f"{HERE}#charge-{charge}"
    text = _said(browser, answer)
    assert f"Linked The Grove to Tue Oct 27 · {PIZZA_NIGHT}." in text
    assert f"Last change: linking The Grove to {PIZZA_NIGHT}." in text and "Undo last change" in text
    assert _links() == {charge: (club[PIZZA_NIGHT], "confirmed")}
    assert "Undone." in _said(browser, _post(browser, "undo"))
    assert _links() == {}
    _refused(_post(browser, "undo"), 409, "There is nothing to undo.")


def test_accepting_a_suggestion(visit, club):
    charge = _charge(SALOON)
    browser = visit("vp")
    assert f"Linked Salty Dog Saloon to Wed Oct 28 · {HALLOWEEN}." in _said(browser, _post(browser, "link", charge=charge, event=club[HALLOWEEN]))
    assert _links() == {charge: (club[HALLOWEEN], "confirmed")}


def test_the_treasurer_moves_a_confirmed_link_and_undo_puts_it_back(visit, club):
    charge = _charge(PIZZA)
    _settled(charge, club[PIZZA_NIGHT])
    browser = visit("treasurer")
    text = _said(browser, _post(browser, "link", charge=charge, event=club[HALLOWEEN]))
    assert f"Last change: moving Piesanos Stone Fired to {HALLOWEEN}." in text
    assert _links() == {charge: (club[HALLOWEEN], "confirmed")}
    assert "Undone." in _said(browser, _post(browser, "undo"))
    assert _links() == {charge: (club[PIZZA_NIGHT], "confirmed")}


def test_moving_a_guess_leaves_nothing_to_undo(visit, club):
    charge = _charge(PIZZA)
    _guess(charge, club[PIZZA_NIGHT])
    browser = visit("vp")
    text = _said(browser, _post(browser, "link", charge=charge, event=club[HALLOWEEN]))
    assert "Undo last change" not in text and _links() == {charge: (club[HALLOWEEN], "confirmed")}


def test_an_undo_is_only_for_whoever_made_the_change(visit, club):
    charge = _charge(GROVE)
    browser = visit("treasurer")
    assert _post(browser, "link", charge=charge, event=club[PIZZA_NIGHT]).status_code == 303
    assert "Undo last change" in browser.get(HERE).text            # the message is shown, the undo stays
    # The same browser, now someone else, with the first person's session contents.
    session = who.to_session(PEOPLE["vp"], "sample")
    browser.cookies.clear()
    browser.cookies.set("fmd_session", session_cookie({who.SESSION_SAMPLE: session, chargemap.UNDO: {
        "tid": charge, "event_id": None, "by": PEOPLE["treasurer"].email, "text": "linking The Grove"}}))
    assert "Undo last change" not in browser.get(HERE).text
    _refused(_post(browser, "undo"), 409, "There is nothing to undo.")
    assert _links() == {charge: (club[PIZZA_NIGHT], "confirmed")}


def test_a_vp_cannot_link_to_another_committees_event(visit, club):
    _refused(_post(visit("vp"), "link", charge=_charge(GROVE), event=club[WORKSHOP]), 403,
             "You can only link charges to your own committee's events.")
    assert _links() == {}


def test_a_vp_cannot_link_another_committees_charge(visit, club):
    _refused(_post(visit("vp"), "link", charge=_charge(THEIR_ZOOM), event=club[PIZZA_NIGHT]), 403, "That charge is not yours to change.")
    assert _links() == {}


def test_a_vp_cannot_move_a_confirmed_link(visit, club):
    charge = _charge(PIZZA)
    _settled(charge, club[PIZZA_NIGHT])
    _refused(_post(visit("vp"), "link", charge=charge, event=club[HALLOWEEN]), 403,
             "That link is confirmed, so only the treasurer can move it.")
    assert _links() == {charge: (club[PIZZA_NIGHT], "confirmed")}


@pytest.mark.parametrize("which", ["their charge", "their event"])
def test_the_backend_refuses_a_vps_link_outside_their_committee_whatever_the_route_thinks(visit, club, monkeypatch, which):
    _loosen(monkeypatch)
    charge, event = (_charge(THEIR_ZOOM), club[PIZZA_NIGHT]) if which == "their charge" else (_charge(GROVE), club[WORKSHOP])
    _refused(_post(visit("vp"), "link", charge=charge, event=event), 403, "That charge could not be changed.")
    assert _links() == {}


@pytest.mark.parametrize("person", ["member", "president"])
def test_those_who_only_look_link_nothing(visit, club, person):
    browser = visit(person)
    assert _post(browser, "link", charge=_charge(GROVE), event=club[PIZZA_NIGHT]).status_code == 403
    assert _post(browser, "undo").status_code == 403
    assert _links() == {}


def test_only_an_event_the_page_offered_is_linked(visit, club):
    browser = visit("treasurer")
    charge = _charge(GROVE)
    _refused(_post(browser, "link", charge=charge, event=999999), 409, "The page has changed since you opened it.")
    _refused(_post(browser, "link", charge=charge, event=club[FAR_AWAY]), 409, "The page has changed since you opened it.")
    assert _links() == {}
    # In another month's view the charge is not there to change.
    _refused(_post(browser, "link", back=PAGE + "?month=2026-11", charge=charge, event=club[PIZZA_NIGHT]), 409,
             "The page has changed since you opened it.")
    assert _links() == {}


def test_linking_to_the_event_it_is_already_on_changes_nothing(visit, club):
    charge = _charge(PIZZA)
    _settled(charge, club[PIZZA_NIGHT])
    browser = visit("treasurer")
    assert f"Piesanos Stone Fired is already on {PIZZA_NIGHT}." in _said(browser, _post(browser, "link", charge=charge, event=club[PIZZA_NIGHT]))
    assert len(repo.load_link_history(charge)) == 1


@pytest.mark.parametrize("back", ["https://elsewhere.example/events/charges?month=2026-10", "//elsewhere.example/x", "/transactions?month=2026-10"])
def test_a_form_never_sends_the_browser_off_this_page(visit, club, monkeypatch, back):
    monkeypatch.setattr(chargemap, "date", type("Then", (date,), {"today": classmethod(lambda cls: cls(2026, 10, 30))}))
    browser = visit("treasurer")
    answer = _post(browser, "link", back=back, charge=_charge(GROVE), event=club[PIZZA_NIGHT])
    assert answer.status_code == 303 and answer.headers["location"] == f"{PAGE}?month=2026-10#charge-{_charge(GROVE)}"


@pytest.mark.parametrize("fields", [{}, {"charge": "x", "event": "2"}, {"charge": "12"}, {"charge": "-3", "event": "2"}, {"charge": "1" * 12, "event": "2"}])
def test_a_form_that_is_not_this_pages_is_refused(visit, club, fields):
    browser = visit("treasurer")
    _refused(_post(browser, "link", **fields), 400, "That is not a form from this page.")
    if "event" not in fields:
        _refused(_post(browser, "confirm", **{k: v for k, v in fields.items() if k != "charge" or not v.isdigit()}), 400,
                 "That is not a form from this page.")


# --- "Not this event" ----------------------------------------------------------------------


@pytest.mark.parametrize("state", ["guessed", "confirmed"])
def test_a_vp_says_not_this_event(visit, club, state):
    charge = _charge(PIZZA)
    (_guess if state == "guessed" else _settled)(charge, club[PIZZA_NIGHT])
    browser = visit("vp")
    answer = _post(browser, "dispute", charge=charge, note="  These were the Tuesday   meeting snacks. ")
    text = _said(browser, answer)
    assert "Sent to the treasurer with your reason." in text
    assert f"Not {PIZZA_NIGHT}: sent to the treasurer today" in text
    assert _links() == {}
    rejected = repo.load_link_rejections()
    assert [(int(r.transaction_id), int(r.event_id), r.reason) for r in rejected.itertuples()] == [
        (charge, club[PIZZA_NIGHT], "These were the Tuesday meeting snacks.")]
    flags = repo.load_flags()
    mine = flags[flags["transaction_id"] == charge]
    assert len(mine) == 1 and "These were the Tuesday meeting snacks." in mine.iloc[0]["note"]
    # The pair is not suggested again, and the panel says where it went.
    assert _model("vp").charges[charge].event_id != club[PIZZA_NIGHT]
    assert f"Not {PIZZA_NIGHT}: sent to the treasurer today." in _panel(browser.get(f"{HERE}&charge={charge}").text)


@pytest.mark.parametrize("note", ["", "no", "x" * 501])
def test_a_reason_is_needed(visit, club, note):
    charge = _charge(PIZZA)
    _guess(charge, club[PIZZA_NIGHT])
    answer = _post(visit("vp"), "dispute", charge=charge, note=note)
    assert answer.status_code == 422
    panel = _panel(answer.text)
    assert 'role="alert"' in panel and "Why isn't this charge for that event?" in panel
    assert (note[:40] in panel) if note else True
    assert _links() == {charge: (club[PIZZA_NIGHT], "inferred")} and repo.load_link_rejections().empty


@pytest.mark.parametrize("person", ["member", "president", "treasurer", "admin"])
def test_not_this_event_is_a_vps(visit, club, person):
    charge = _charge(PIZZA)
    _guess(charge, club[PIZZA_NIGHT])
    assert _post(visit(person), "dispute", charge=charge, note="Not for the pizza night.").status_code == 403
    assert _links() == {charge: (club[PIZZA_NIGHT], "inferred")} and repo.load_link_rejections().empty


def test_a_vp_cannot_question_another_committees_link(visit, club):
    theirs = _charge(THEIR_PIZZA)
    _settled(theirs, club[WORKSHOP])
    _refused(_post(visit("vp"), "dispute", charge=theirs, note="Not for their workshop."), 403, "That charge is not yours to change.")
    assert _links() == {theirs: (club[WORKSHOP], "confirmed")} and repo.load_link_rejections().empty


def test_the_backend_refuses_a_vps_question_about_another_committees_link(visit, club, monkeypatch):
    import routes.event_charges as page

    theirs = _charge(THEIR_PIZZA)
    _settled(theirs, club[WORKSHOP])
    everything = _model("treasurer")
    # As if the route's own lookup had found the other committee's charge in the VP's month.
    monkeypatch.setattr(page, "_charge", lambda book, seen, charge_id: everything.charges[charge_id])
    _refused(_post(visit("vp"), "dispute", charge=theirs, note="Not for their workshop."), 403,
             "That charge is not linked to one of your committee's events.")
    assert _links() == {theirs: (club[WORKSHOP], "confirmed")} and repo.load_link_rejections().empty


def test_only_a_linked_charge_can_be_questioned(visit, club):
    browser = visit("vp")
    for charge in (_charge(GROVE), _charge(SALOON)):                 # on no event, and only suggested
        _refused(_post(browser, "dispute", charge=charge, note="Not for that event."), 409, "The page has changed since you opened it.")
    assert repo.load_link_rejections().empty


# --- Unlink --------------------------------------------------------------------------------


@pytest.mark.parametrize("person", WRITERS)
@pytest.mark.parametrize("reason", ["", "Booked to the wrong night."])
def test_the_treasurer_unlinks_with_or_without_a_reason(visit, club, person, reason):
    charge = _charge(PIZZA)
    _settled(charge, club[PIZZA_NIGHT])
    browser = visit(person)
    answer = _post(browser, "unlink", charge=charge, reason=reason)
    assert "Unlinked." in _said(browser, answer)
    assert _links() == {}
    last = repo.load_link_history(charge).iloc[0]
    assert last["actor"] == PEOPLE[person].email and last["old_value"] == PIZZA_NIGHT
    assert (last["new_value"] == f"unlinked: {reason}") if reason else pd.isna(last["new_value"])


@pytest.mark.parametrize("person", ["member", "vp", "president"])
def test_only_the_treasurer_unlinks(visit, club, person):
    charge = _charge(PIZZA)
    _settled(charge, club[PIZZA_NIGHT])
    words = "Read-only access." if person == "president" else "access required"
    _refused(_post(visit(person), "unlink", charge=charge, reason="No."), 403, words)
    assert _links() == {charge: (club[PIZZA_NIGHT], "confirmed")}


def test_a_long_reason_is_sent_back_with_what_was_typed(visit, club):
    charge = _charge(PIZZA)
    _settled(charge, club[PIZZA_NIGHT])
    answer = _post(visit("treasurer"), "unlink", charge=charge, reason="because " * 40)
    assert answer.status_code == 422
    panel = _panel(answer.text)
    assert "Keep the reason under 200 characters" in panel and "because because" in panel
    assert _links() == {charge: (club[PIZZA_NIGHT], "confirmed")}


def test_only_a_linked_charge_can_be_unlinked(visit, club):
    browser = visit("treasurer")
    _refused(_post(browser, "unlink", charge=_charge(GROVE)), 409, "The page has changed since you opened it.")
    _refused(_post(browser, "unlink", charge=999999), 403, "That charge is not yours to change.")


# --- The ways in from other pages ----------------------------------------------------------


def test_the_charge_and_month_in_a_link_from_another_page_open_its_panel(visit, club):
    charge = _charge(PIZZA)
    _guess(charge, club[PIZZA_NIGHT])
    answer = visit("treasurer").get(f"{PAGE}?month=2026-10&charge={charge}")
    assert answer.status_code == 200 and "<b>Piesanos Stone Fired</b>" in _panel(answer.text)
    assert f'data-closed="{PAGE}?month=2026-10"' in answer.text
