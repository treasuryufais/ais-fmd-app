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


@pytest.fixture(autouse=True)
def _a_vp_let_in(request, monkeypatch):
    """
    A VP has no Charges page (Mason, 2026-12-26): matching is the treasurer's weekly job. What a VP could
    reach if that door were ever opened again is still held to their own committee, here and in the shared
    repository, and most of this file is about those locks. So its tests open the door first, all but the
    one that checks it is shut.
    """
    if request.node.originalname == "test_a_vp_has_no_charges_page":
        return
    import nav

    real, tab = nav.tabs_for, next(t for t in nav.BY_KEY["events"].tabs if t.route == PAGE)
    monkeypatch.setattr(nav, "tabs_for", lambda identity, page: real(identity, page) + (
        [tab] if page.key == "events" and identity.committee_scoped else []))


def test_a_vp_has_no_charges_page(visit, club):
    browser, charge = visit("vp"), _charge(GROVE)
    before = _links()
    refused = browser.get(PAGE)
    assert refused.status_code == 403 and "Charges is not part of a VP&#39;s pages." in refused.text and "data-charge" not in refused.text
    for action in ("confirm", "link", "reject", "dispute", "file", "unfile", "event", "undo", "table", "unlink"):
        assert _post(browser, action, charge=charge, event=club[PIZZA_NIGHT], note="Not ours at all.").status_code == 403, action
    assert _links() == before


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


# --- "Not this event" in one click ---------------------------------------------------------


def _turned_down() -> list[tuple[int, int, str]]:
    """Every pair somebody said no to, and every charge filed as needing no event (event 0)."""
    data.forget()
    return sorted((int(r.transaction_id), int(r.event_id), "" if pd.isna(r.reason) else str(r.reason))
                  for r in repo.load_link_rejections().itertuples())


@pytest.mark.parametrize("person", ACTORS)
def test_a_suggestion_turned_down_is_not_offered_again(visit, club, person):
    charge = _charge(SALOON)
    browser = visit(person)
    answer = _post(browser, "reject", charge=charge, **{"from": "panel"})
    assert answer.status_code == 303 and answer.headers["location"] == f"{HERE}&charge={charge}", "the same charge stays open"
    panel = _panel(browser.get(answer.headers["location"]).text)
    assert f"<span>Not {HALLOWEEN}. It won't be offered for this charge again.</span>" in panel
    # The next-best event takes its place; the one turned down is gone from the panel.
    assert f"<b>{HALLOWEEN}</b>" not in panel and f">Possible match</small><b>{PIZZA_NIGHT}</b>" in panel
    assert "It won't be offered" not in _panel(browser.get(f"{HERE}&charge={charge}").text), "said once"
    assert _turned_down() == [(charge, club[HALLOWEEN], "")] and _links() == {}
    assert _model(person).charges[charge].event_id == club[PIZZA_NIGHT]
    # Turned down as well, nothing is left to offer, and the charge is still in the review.
    assert _post(browser, "reject", charge=charge, **{"from": "panel"}).status_code == 303
    panel = _panel(browser.get(f"{HERE}&charge={charge}").text)
    assert "No event matched. What was it?" in panel and "rv-match" not in panel
    mine = _model(person).charges[charge]
    assert mine.state == cl.UNLINKED and mine.rejected_event_id is None and charge in cl.review_queue(_model(person))


def test_a_vp_must_say_why_a_stored_link_is_wrong_and_the_treasurer_need_not(visit, club):
    charge = _charge(PIZZA)
    _guess(charge, club[PIZZA_NIGHT])
    _refused(_post(visit("vp"), "reject", charge=charge), 403, "Say why this charge isn't for that event.")
    assert _links() == {charge: (club[PIZZA_NIGHT], "inferred")} and _turned_down() == []
    browser = _now(visit, "treasurer")
    assert _post(browser, "reject", charge=charge).status_code == 303
    assert _links() == {} and _turned_down() == [(charge, club[PIZZA_NIGHT], "")]


def test_only_a_guess_or_a_suggestion_can_be_turned_down_in_one_click(visit, club):
    browser = visit("treasurer")
    settled = _charge(PIZZA)
    _settled(settled, club[PIZZA_NIGHT])
    for charge in (settled, _charge(GROVE)):                        # confirmed; on no event
        _refused(_post(browser, "reject", charge=charge), 409, "The page has changed since you opened it.")
    assert _turned_down() == [] and _links() == {settled: (club[PIZZA_NIGHT], "confirmed")}


# --- "No event needed" ---------------------------------------------------------------------


def _stored(charge: int) -> tuple:
    """What the books hold for a purchase: filing it must leave every one of these alone."""
    data.forget()
    money = repo.load_bundle().transactions
    row = money[money["transactionid"] == charge].iloc[0]
    return tuple(str(row[column]) for column in ("budget_category", "purpose", "amount", "details"))


@pytest.mark.parametrize("person", ACTORS)
def test_filing_a_charge_as_needing_no_event_and_taking_it_back(visit, club, person):
    charge, before = _charge(GROVE), _stored(_charge(GROVE))
    browser = visit(person)
    answer = _post(browser, "file", charge=charge, label="General spending", note="  paper   goods for the semester ")
    assert answer.headers.get("location") == f"{HERE}#charge-{charge}"
    text = _said(browser, answer)
    assert "The Grove saved as general spending." in text and "Undo last change" in text
    assert _turned_down() == [(charge, events_domain.NO_EVENT, "General spending: paper goods for the semester")]
    assert _stored(charge) == before, "only the label and the note are saved"
    mine = _model(person).charges[charge]
    assert (mine.state, mine.filed_label, mine.filed_note) == (cl.FILED, "General spending", "paper goods for the semester")
    # It counts as done: its own part of the month's money, out of the review, and its box says so.
    assert _boxes(text)[charge] == "filed" and "paper goods for the semester" in _map(text)
    assert f"No event needed <b>${mine.amount:,.0f}</b> <small>(1 charge)</small>" in text
    assert charge not in cl.review_queue(_model(person))
    assert charge not in _boxes(browser.get(PAGE + "?month=2026-10").text)
    assert charge in _boxes(browser.get(PAGE + "?month=2026-10&show=confirmed").text)
    panel = _panel(browser.get(f"{HERE}&charge={charge}").text)
    assert "<small>No event needed</small><b>General spending</b><span>paper goods for the semester</span>" in panel
    assert 'action="/events/charges/unfile"' in panel and "Put back in review</button>" in panel
    assert "Undone." in _said(browser, _post(browser, "undo"))
    assert _turned_down() == [] and _model(person).charges[charge].state == cl.UNLINKED


@pytest.mark.parametrize("label, note, words", [
    ("", "", "Choose what kind of spending this was."),
    ("Bribe", "", "Choose what kind of spending this was."),
    ("Other", "   ", "Add a short note saying what this was."),
    ("Payback", "x" * (cl.NOTE_MAX + 1), f"Keep the note under {cl.NOTE_MAX} characters."),
])
def test_a_filing_that_cannot_be_saved_says_why_and_keeps_what_was_typed(visit, club, label, note, words):
    charge = _charge(GROVE)
    answer = _post(visit("vp"), "file", charge=charge, label=label, note=note)
    assert answer.status_code == 422
    panel = _panel(answer.text)
    assert f'<p class="notice error" role="alert">{words}</p>' in panel
    assert '<details class="payfold rv-fold" name="rv-more" open>' in panel
    if label in cl.NO_EVENT_LABELS:
        assert f'name="label" value="{label}" required checked>' in panel
    if note.strip():
        assert f'value="{note}"' in panel
    assert _turned_down() == []


def test_money_sent_to_a_person_starts_on_payback(visit, club, monkeypatch):
    monkeypatch.setattr(chargemap.cl, "likely_label", lambda details: cl.PAYBACK)
    panel = _panel(visit("vp").get(f"{HERE}&charge={_charge(GROVE)}").text)
    assert '<input type="radio" name="label" value="Payback" required checked>' in panel


def test_a_vp_cannot_file_a_confirmed_charge(visit, club):
    charge = _charge(PIZZA)
    _settled(charge, club[PIZZA_NIGHT])
    _refused(_post(visit("vp"), "file", charge=charge, label="Payback"), 403, "That link is confirmed, so only the treasurer can move it.")
    assert _turned_down() == [] and _links() == {charge: (club[PIZZA_NIGHT], "confirmed")}


@pytest.mark.parametrize("person", ACTORS)
def test_putting_a_filed_charge_back_in_review(visit, club, person):
    charge = _charge(GROVE)
    browser = visit(person)
    _refused(_post(browser, "unfile", charge=charge), 409, "The page has changed since you opened it.")     # not filed yet
    assert _post(browser, "file", charge=charge, label="Impromptu social").status_code == 303
    answer = _post(browser, "unfile", charge=charge, **{"from": "panel"})
    assert answer.status_code == 303 and answer.headers["location"] == f"{HERE}&charge={charge}"
    panel = _panel(browser.get(answer.headers["location"]).text)
    assert "<span>The Grove is back in review.</span>" in panel and "No event matched. What was it?" in panel
    assert _turned_down() == [] and charge in cl.review_queue(_model(person))
    _refused(_post(browser, "undo"), 409, "There is nothing to undo.")


def test_the_president_sees_a_filed_charge_and_changes_nothing(visit, club):
    charge = _charge(GROVE)
    assert _post(visit("treasurer"), "file", charge=charge, label="Other", note="Supplies run").status_code == 303
    browser = _now(visit, "president")
    panel = _panel(browser.get(f"{HERE}&charge={charge}").text)
    assert "<b>Other</b><span>Supplies run</span>" in panel and "<form" not in panel
    for action, more in (("unfile", {}), ("file", {"label": "Payback"}), ("reject", {}), ("event", {"event": club[HALLOWEEN]})):
        _refused(_post(browser, action, charge=_charge(SALOON) if action != "unfile" else charge, **more), 403, "Read-only access.")
    assert _turned_down() == [(charge, events_domain.NO_EVENT, "Other: Supplies run")] and _links() == {}


# --- A VP and another committee's charges and events, on the new answers -------------------


def test_a_vp_is_refused_another_committees_charge_on_every_new_answer(visit, club):
    theirs = _charge(THEIR_PIZZA)
    browser = visit("vp")
    for action, more in (("reject", {}), ("file", {"label": "General spending"}), ("unfile", {})):
        _refused(_post(browser, action, charge=theirs, **more), 403, "That charge is not yours to change.")
    # Nor onto their own event, nor any charge onto another committee's event.
    _refused(_post(browser, "event", event=club[PIZZA_NIGHT], charge=[theirs]), 403, "That charge is not yours to change.")
    _refused(_post(browser, "event", event=club[WORKSHOP], charge=[_charge(PIZZA)]), 403,
             "You can only link charges to your own committee's events.")
    assert _turned_down() == [] and _links() == {}


def test_the_backend_refuses_a_vp_another_committees_charge_whatever_the_route_thinks(visit, club, monkeypatch):
    theirs = _charge(THEIR_PIZZA)
    _loosen(monkeypatch)
    browser = visit("vp")
    _refused(_post(browser, "reject", charge=theirs), 403, "That charge is not on your committee's budget lines.")
    _refused(_post(browser, "file", charge=theirs, label="General spending"), 403, "That charge is not on your committee's budget lines.")
    _refused(_post(browser, "event", event=club[WORKSHOP], charge=[theirs]), 403, "a VP can link only their c")
    assert _turned_down() == [] and _links() == {}


def test_the_backend_refuses_the_president_the_new_answers_whatever_the_route_thinks(visit, club, monkeypatch):
    _loosen(monkeypatch, "president")
    browser = visit("president")
    _refused(_post(browser, "reject", charge=_charge(SALOON)), 403, repo.READ_ONLY_MESSAGE)
    _refused(_post(browser, "file", charge=_charge(GROVE), label="Payback"), 403, repo.READ_ONLY_MESSAGE)
    _refused(_post(browser, "event", event=club[HALLOWEEN], charge=[_charge(SALOON)]), 403, repo.READ_ONLY_MESSAGE)
    assert _turned_down() == [] and _links() == {}


# --- The review: one charge after another --------------------------------------------------


@pytest.mark.parametrize("person", ["vp", "treasurer"])
def test_an_answer_in_the_panel_brings_up_the_next_charge(visit, club, person):
    queue = cl.review_queue(_model(person))
    first, second = queue[0], queue[1]
    assert first == _charge(SALOON) or _model(person).charges[first].state == cl.SUGGESTED, "the clearest matches come first"
    browser = visit(person)
    panel = _panel(browser.get(f"{HERE}&charge={first}").text)
    assert f'<span class="rv-count">{len(queue)} left in October</span>' in panel
    assert f'href="{HERE}&charge={second}" data-opens-panel>Skip</a>' in panel
    assert '<input type="hidden" name="from" value="panel">' in panel
    mine = _model(person).charges[first]
    answer = _post(browser, "link", charge=first, event=mine.event_id, **{"from": "panel"})
    assert answer.status_code == 303 and answer.headers["location"] == f"{HERE}&charge={second}"
    panel = _panel(browser.get(answer.headers["location"]).text)
    assert f'href="{HERE}&charge={first}" data-opens-panel>Go back</a>' in panel and 'class="rv-last"' in panel
    assert f'<span class="rv-count">{len(queue) - 1} left in October</span>' in panel
    assert 'class="rv-last"' not in _panel(browser.get(f"{HERE}&charge={second}").text), "said once"
    assert _links()[first][1] == "confirmed"


def test_the_same_answer_given_on_the_map_stays_on_the_map(visit, club):
    charge = _charge(SALOON)
    answer = _post(visit("vp"), "link", charge=charge, event=club[HALLOWEEN])
    assert answer.headers.get("location") == f"{HERE}#charge-{charge}"


@pytest.mark.parametrize("person", ["vp", "treasurer"])
def test_the_last_charge_answered_says_the_month_is_done(visit, club, person, monkeypatch):
    charge = _charge(GROVE)
    monkeypatch.setattr(cl, "review_queue", lambda model: [charge] if model.charges[charge].state == cl.UNLINKED else [])
    browser = visit(person)
    panel = _panel(browser.get(f"{HERE}&charge={charge}").text)
    assert "1 left in October" in panel and ">Skip</a>" not in panel
    answer = _post(browser, "file", charge=charge, label="General spending", **{"from": "panel"})
    assert answer.status_code == 303 and answer.headers["location"] == f"{HERE}&done=1"
    panel = _panel(browser.get(answer.headers["location"]).text)
    whose = " for Membership" if person == "vp" else ""
    assert "All done</h2>" in panel and f"Every charge in October is settled{whose}." in panel
    assert f'href="{HERE}" data-closes>Back to the map</a>' in panel and "<form" not in panel


def test_a_charge_waiting_on_the_treasurer_is_left_out_of_a_vps_review(visit, club):
    charge = _charge(PIZZA)
    _guess(charge, club[PIZZA_NIGHT])
    browser = visit("vp")
    assert _post(browser, "dispute", charge=charge, note="These were the Tuesday meeting snacks.").status_code == 303
    assert charge not in cl.review_queue(_model("vp"))
    assert "left in October" not in _panel(browser.get(f"{HERE}&charge={charge}").text)


# --- One event, opened: what did it cost? --------------------------------------------------


@pytest.mark.parametrize("person", OPENERS)
def test_an_events_panel_lists_what_it_cost_and_what_may_belong_to_it(visit, club, person):
    paid, open_ = _charge(PIZZA), _charge(SALOON)
    _settled(paid, club[PIZZA_NIGHT])
    browser = visit(person)
    card = _card(browser.get(HERE).text, club[HALLOWEEN])
    assert f'href="/events/charges?month=2026-10&amp;show=all&amp;event={club[HALLOWEEN]}"' in card and "data-opens-panel" in card
    panel = _panel(browser.get(f"{HERE}&event={club[HALLOWEEN]}").text)
    assert "What did this event cost?</h2>" in panel and f"<b>{HALLOWEEN}</b><span>Wed Oct 28, Salty Dog Saloon</span>" in panel
    tick = f'<input type="checkbox" name="charge" value="{open_}" checked {"disabled" if person == "president" else ""}>'
    assert tick in panel and f"<b>${_amount(SALOON):,.2f}</b><span>Salty Dog Saloon, Wed Oct 28</span>" in panel
    assert ("Confirm the ticked charges</button>" in panel) == (person != "president")
    assert f'value="{_charge(THEIR_PIZZA)}"' not in panel and f'value="{paid}"' not in panel
    assert "Open it on the calendar</a>" in panel
    # What is already confirmed is listed with its total.
    panel = _panel(browser.get(f"{HERE}&event={club[PIZZA_NIGHT]}").text)
    assert f"Confirmed, ${_amount(PIZZA):,.2f}</p>" in panel
    assert f"<li><span>Piesanos Stone Fired</span><b>${_amount(PIZZA):,.2f}</b></li>" in panel
    assert ">Next event</a>" in panel


def test_a_vp_sees_another_committees_event_without_its_charges(visit, club):
    _settled(_charge(THEIR_PIZZA), club[WORKSHOP])
    panel = _panel(visit("vp").get(f"{HERE}&event={club[WORKSHOP]}").text)
    assert f"<b>{WORKSHOP}</b>" in panel and "Only this event's committee and the treasurer can see its charges." in panel
    assert "Piesanos" not in panel and "$" not in panel and "<form" not in panel and 'type="checkbox"' not in panel
    as_treasurer = _panel(_now(visit, "treasurer").get(f"{HERE}&event={club[WORKSHOP]}").text)
    assert "<li><span>Piesanos Stone Fired</span>" in as_treasurer


def test_an_event_outside_the_month_opens_nothing(visit, club):
    for event in (club[FAR_AWAY], 999999):
        panel = _panel(visit("treasurer").get(f"{HERE}&event={event}").text)
        assert "This event isn't in the month you're looking at." in panel and "<form" not in panel


@pytest.mark.parametrize("person", ACTORS)
def test_confirming_an_events_ticked_charges(visit, club, person):
    guessed, suggested = _charge(GROVE), _charge(SALOON)
    _guess(guessed, club[HALLOWEEN], 0.7)
    browser = visit(person)
    again = f"{HERE}&event={club[HALLOWEEN]}"
    offered = re.findall(r'name="charge" value="(\d+)"', _panel(browser.get(again).text))
    assert {guessed, suggested} <= {int(i) for i in offered}
    answer = _post(browser, "event", event=club[HALLOWEEN], charge=[guessed, suggested])
    assert answer.status_code == 303 and answer.headers["location"] == again, "the event stays open, for the next one"
    panel = _panel(browser.get(again).text)
    assert f"<span>2 charges confirmed for {HALLOWEEN}.</span>" in panel
    assert f"Confirmed, ${_amount(GROVE) + _amount(SALOON):,.2f}</p>" in panel
    assert _links() == {guessed: (club[HALLOWEEN], "confirmed"), suggested: (club[HALLOWEEN], "confirmed")}
    actors = {repo.load_link_history(i).iloc[0]["actor"] for i in (guessed, suggested)}
    assert actors == {PEOPLE[person].email}
    assert "charges confirmed for" not in _panel(browser.get(again).text), "said once"


def test_an_events_panel_takes_only_the_charges_it_offered(visit, club):
    browser = visit("treasurer")
    answer = _post(browser, "event", event=club[HALLOWEEN])
    assert answer.status_code == 303 and "Tick at least one charge first." in html.unescape(browser.get(answer.headers["location"]).text)
    settled = _charge(PIZZA)
    _settled(settled, club[PIZZA_NIGHT])
    for charge in (settled, 999999):                                   # another event's confirmed cost; no such charge
        answer = _post(browser, "event", event=club[HALLOWEEN], charge=[_charge(SALOON), charge])
        assert answer.status_code in (403, 409), answer.status_code
    _refused(_post(browser, "event", event=club[FAR_AWAY], charge=[_charge(SALOON)]), 409, "The page has changed since you opened it.")
    assert _links() == {settled: (club[PIZZA_NIGHT], "confirmed")}


# --- The ways in from other pages ----------------------------------------------------------


def test_the_charge_and_month_in_a_link_from_another_page_open_its_panel(visit, club):
    charge = _charge(PIZZA)
    _guess(charge, club[PIZZA_NIGHT])
    answer = visit("treasurer").get(f"{PAGE}?month=2026-10&charge={charge}")
    assert answer.status_code == 200 and "<b>Piesanos Stone Fired</b>" in _panel(answer.text)
    assert f'data-closed="{PAGE}?month=2026-10"' in answer.text


# --- Speed ---------------------------------------------------------------------------------


def test_the_months_picture_and_the_calendars_matching_are_kept_until_the_data_changes(visit, club, monkeypatch):
    """
    Building the month and scoring charges against events are the slow parts of Charges and of the calendar. Their
    answers are kept while the data is the same (memo.py), separately for the treasurer and for each VP's scope.
    """
    import clubevents
    import memo

    charge = _charge(PIZZA)
    monkeypatch.setattr(memo, "KEEP_SECONDS", 120.0)
    built = []
    real_build = cl.build
    monkeypatch.setattr(cl, "build", lambda *a, **k: built.append(k.get("money_ids")) or real_build(*a, **k))

    first = visit("treasurer").get(HERE).text
    assert visit("treasurer").get(HERE).text == first and built == [None], "the second visit built nothing"
    visit("president").get(HERE)
    assert built == [None], "the President reads the same picture the Treasurer does"
    # A VP's month is their own: built from their own lines, and never the one kept for the treasurer.
    theirs = visit("vp").get(HERE).text
    assert len(built) == 2 and built[1] == set(chargemap.scope_of(PEOPLE["vp"]).lines)
    assert theirs != first and visit("vp").get(HERE).text == theirs and len(built) == 2
    # Another month is another picture.
    visit("treasurer").get(PAGE + "?month=2026-11&show=all")
    assert len(built) == 3
    # A link stored changes the data, so the month is built again and shows it.
    _guess(charge, club[PIZZA_NIGHT])
    assert visit("treasurer").get(HERE).text != first and len(built) == 4

    scored = []
    real_score = events_domain.suggest_links
    monkeypatch.setattr(clubevents.events_domain, "suggest_links", lambda money, *a, **k: scored.append(len(money)) or real_score(money, *a, **k))
    calendar_page = "/events?semester=Fall+2026"
    whole = visit("treasurer").get(calendar_page).text
    assert visit("treasurer").get(calendar_page).text == whole and len(scored) == 1
    visit("vp").get(calendar_page)
    assert len(scored) == 1, "a VP's calendar has no matches on it, so none are worked out"


# --- The month as a table, for the treasurer ------------------------------------------------------

TABLE = PAGE + "?month=2026-10&look=table"


def _table(text: str) -> dict[int, dict]:
    """The rows of the table: charge -> whether it is ticked, the event picked, and every event offered."""
    found = {}
    for row in re.findall(r'<tr>\s*<td data-label="Link">.*?</tr>', text, re.S):
        picked = re.search(r'<option value="(\d+)" selected>', row)
        found[int(re.search(r'name="row" value="(\d+)"', row).group(1))] = {
            "ticked": "checked" in row, "event": int(picked.group(1)) if picked else None,
            "offered": {int(e) for e in re.findall(r'<option value="(\d+)"', row)}, "text": html.unescape(row)}
    return found


def _send_table(browser, rows: dict[int, int | None], ticked=(), back: str = TABLE, **kwargs):
    fields = {"back": back, "row": [str(r) for r in rows], "link": [str(t) for t in ticked]}
    return browser.post(PAGE + "/table", data=fields | {f"event-{c}": "" if e is None else str(e) for c, e in rows.items()}, **kwargs)


@pytest.mark.parametrize("person", WRITERS)
def test_the_treasurer_sees_the_month_as_a_table_of_likely_events(visit, club, person):
    answer = visit(person).get(TABLE)
    assert answer.status_code == 200 and 'class="matchtable"' in answer.text and 'class="cm"' not in answer.text
    rows, full = _table(answer.text), _model("treasurer")
    assert set(rows) == {c.id for c in full.charges.values() if c.state in (cl.INFERRED, cl.SUGGESTED, cl.UNLINKED)}
    saloon, grove = rows[_charge(SALOON)], rows[_charge(GROVE)]
    assert saloon["event"] == club[HALLOWEEN] and "Salty Dog Saloon" in saloon["text"]
    # No likely event: none is picked, there is nothing to tick yet, and the month's events are there to pick from.
    assert grove["event"] is None and not grove["ticked"] and "disabled" in grove["text"] and club[HALLOWEEN] in grove["offered"]
    assert 'aria-current="page">Table</a>' in answer.text


@pytest.mark.parametrize("person", ["vp", "president"])
def test_only_the_treasurer_gets_the_table(visit, club, person):
    answer = visit(person).get(TABLE)
    assert answer.status_code == 200 and "matchtable" not in answer.text and ">Table</a>" not in answer.text


@pytest.mark.parametrize("person", ["member", "vp", "president"])
def test_nobody_else_links_through_the_table(visit, club, person):
    saloon = _charge(SALOON)
    assert _send_table(visit(person), {saloon: club[HALLOWEEN]}, ticked=[saloon]).status_code == 403
    assert _links() == {}


def test_the_ticked_rows_are_linked_and_a_stored_guess_is_confirmed(visit, club):
    saloon, pizza, grove, chipotle = (_charge(w) for w in (SALOON, PIZZA, GROVE, CHIPOTLE))
    _guess(pizza, club[PIZZA_NIGHT])
    browser = visit("treasurer")
    answer = _send_table(browser, {saloon: club[HALLOWEEN], pizza: club[PIZZA_NIGHT], grove: None, chipotle: None}, ticked=[saloon, pizza])
    assert answer.status_code == 303 and answer.headers["location"] == TABLE + "#matches"
    assert _links() == {saloon: (club[HALLOWEEN], "confirmed"), pizza: (club[PIZZA_NIGHT], "confirmed")}
    after = browser.get(answer.headers["location"]).text
    assert "Linked 2 charges." in after and not {saloon, pizza} & set(_table(after))


def test_picking_an_event_in_the_table_links_without_a_tick(visit, club):
    saloon, grove = _charge(SALOON), _charge(GROVE)
    _send_table(visit("treasurer"), {saloon: club[SUSHI_SOCIAL], grove: club[HALLOWEEN]})
    assert _links() == {saloon: (club[SUSHI_SOCIAL], "confirmed"), grove: (club[HALLOWEEN], "confirmed")}


def test_a_table_with_nothing_chosen_changes_nothing(visit, club):
    browser = visit("treasurer")
    answer = _send_table(browser, {_charge(SALOON): club[HALLOWEEN], _charge(GROVE): None})
    assert "Nothing was linked." in browser.get(answer.headers["location"]).text and _links() == {}


def test_a_table_row_the_page_did_not_offer_stops_the_whole_form(visit, club):
    browser, saloon, pizza = visit("treasurer"), _charge(SALOON), _charge(PIZZA)
    assert _send_table(browser, {saloon: club[HALLOWEEN], pizza: club[FAR_AWAY]}, ticked=[saloon, pizza]).status_code == 409
    assert _send_table(browser, {saloon: club[HALLOWEEN], 999999: club[HALLOWEEN]}, ticked=[saloon, 999999]).status_code == 403
    assert browser.post(PAGE + "/table", data={"back": TABLE, "row": "x"}).status_code == 400
    assert _send_table(browser, {saloon: club[HALLOWEEN]}, ticked=[saloon], headers={"Origin": "https://elsewhere.example"}).status_code == 403
    assert _links() == {}
    # Settled since the page was opened: it is no longer in the table, so the old form is out of date.
    _send_table(browser, {saloon: club[HALLOWEEN]}, ticked=[saloon])
    assert _send_table(browser, {saloon: club[SUSHI_SOCIAL]}, ticked=[saloon]).status_code == 409
    assert _links() == {saloon: (club[HALLOWEEN], "confirmed")}
