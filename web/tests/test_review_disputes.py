"""
Needs attention > Disputed by VPs: what the treasurer is shown for each open flag,
and that a verdict is applied only by a writer, only to a flag that is still open,
and only with a committee or event this page offers for it.
"""

from __future__ import annotations

import html
import re

import pandas as pd
import pytest

import data
import disputes
from ais_fmd.data import repositories as repo
from ais_fmd.data.backend import TransactionChange, UpdateResult
from routes import review

PAGE = "/transactions/review"
LIST = PAGE + "?view=disputes"
VP = "membership.vp@example.test"
TREASURER = "treasurer@example.test"


@pytest.fixture(autouse=True)
def _sample_data():
    data.backend()
    data.forget()


@pytest.fixture
def flagged():
    """
    Three open flags on Membership's charges, made the way the app makes them: a
    disputed event link, a plain "not ours", and one whose charge has moved since.
    One more is already closed. The sample data is put back afterwards.
    """
    transactions = repo.load_transactions()
    mine = transactions[(transactions["budget_category"] == 5) & (transactions["amount"] < 0)]
    linked, plain, moved, closed = [int(i) for i in mine.sort_values("transaction_date", ascending=False)["transactionid"].head(4)]
    day = pd.Timestamp(transactions.set_index("transactionid").loc[linked, "transaction_date"])
    assert repo.sync_events([
        {"external_key": "test:social", "event_date": f"{day:%Y-%m-%d}", "title": "Winter Social", "committee_id": 5, "status": "confirmed"},
        {"external_key": "test:dinner", "event_date": f"{day + pd.Timedelta(days=5):%Y-%m-%d}", "title": "End of Term Dinner", "committee_id": 5, "status": "confirmed"},
        {"external_key": "test:far", "event_date": f"{day + pd.Timedelta(days=90):%Y-%m-%d}", "title": "Spring Kickoff", "committee_id": 5, "status": "confirmed"},
        {"external_key": "test:theirs", "event_date": f"{day:%Y-%m-%d}", "title": "Case Night", "committee_id": 7, "status": "confirmed"},
    ], TREASURER).ok
    events = repo.load_events().set_index("title")["event_id"].astype(int).to_dict()
    assert repo.link_transactions_to_events([(linked, events["Winter Social"])], TREASURER, None).ok
    assert repo.dispute_event_link(linked, (5,), "That was the board's own night out.", VP).updated
    assert repo.create_flag(plain, (5,), "This was Consulting's <b>client</b> thank-you, not ours.", VP).updated
    assert repo.create_flag(moved, (5,), "Please move this to Professional Development.", VP).updated
    assert repo.update_transactions([TransactionChange(transaction_id=moved, purpose="Food & Drink", budget_category=10)], TREASURER).ok
    assert repo.create_flag(closed, (5,), "Not sure about this one.", VP).updated
    flags = repo.load_flags(None).set_index("transaction_id")["flag_id"].astype(int).to_dict()
    assert repo.resolve_flag(flags[closed], "dismissed", TREASURER, "It is yours.").updated
    data.forget()
    yield {"link": flags[linked], "plain": flags[plain], "moved": flags[moved], "closed": flags[closed],
           "charges": {"link": linked, "plain": plain, "moved": moved}, "events": events}
    data.reseed()


@pytest.fixture
def applied(monkeypatch):
    """Stands in for the three write paths: what would have been applied, and by whom."""
    calls = []
    monkeypatch.setattr(review.repo, "resolve_flag", lambda *a, **k: calls.append(("resolve_flag", a, k)) or UpdateResult(updated=1))
    monkeypatch.setattr(review.repo, "move_flagged_charge", lambda *a, **k: calls.append(("move_flagged_charge", a, k)) or UpdateResult(updated=1))
    monkeypatch.setattr(review.repo, "resolve_event_dispute", lambda *a, **k: calls.append(("resolve_event_dispute", a, k)) or UpdateResult(updated=1))
    return calls


def _flash(browser) -> tuple[str, str]:
    page = browser.get(LIST).text
    found = re.search(r'<p class="notice (\w+) flash" role="status">(.*?)</p>', page, re.S)
    return (found.group(1), html.unescape(found.group(2))) if found else ("", "")


def _decide(browser, flag, fields: dict, **more):
    """Send the bar's form with one row chosen: each field carries its flag's id."""
    return browser.post(f"{PAGE}/flags", data={f"{name}-{flag}": value for name, value in fields.items()}, **more)


def _card(page: str, flag: int) -> str:
    """One flag's card, as sent."""
    return page.split(f'id="flag-{flag}"', 1)[1].split("</li>", 1)[0]


# --- Reading -----------------------------------------------------------------------------


def test_with_no_flags_the_list_says_so(visit):
    page = visit("treasurer").get(LIST).text
    assert "No VP has an open flag. Nothing to review here." in page and "Recently closed" not in page


def test_a_deployment_that_cannot_store_flags_says_so(visit, monkeypatch):
    def missing(*_a, **_k):
        raise RuntimeError("no such table: transaction_flags")

    monkeypatch.setattr(repo, "load_flags", missing)
    assert "Flags can't be stored on this deployment yet." in visit("treasurer").get(LIST).text


def test_with_a_dispute_open_the_page_opens_on_the_disputes(visit, flagged):
    browser = visit("treasurer")
    page = browser.get(PAGE).text
    assert '<b class="n">3</b><b>Disputed by VPs</b>' in page
    assert re.search(r'view=disputes"\s+aria-current="page"', page) and f'id="flag-{flagged["plain"]}"' in page
    # Asked for by name, the uncategorized list still opens.
    assert re.search(r'view=uncategorized[^"]*"\s+aria-current="page"', browser.get(PAGE + "?view=uncategorized").text)


def test_a_disputed_link_shows_the_event_the_vps_words_and_the_events_on_offer(visit, flagged):
    card = _card(visit("treasurer").get(LIST).text, flagged["link"])
    assert "Disputed event link" in card and "It was linked to Winter Social (" in card
    assert "<blockquote>That was the board&#39;s own night out.</blockquote>" in card, "the VP's own words, without the lead-in"
    assert f"{VP} · today" in card
    offered = re.findall(r'<option value="(\d+)"', card)
    assert offered == [str(flagged["events"]["End of Term Dinner"])], "this committee's other events within 30 days, and no others"
    for verdict in ("restore", "relink", "leave"):
        assert f'name="verdict-{flagged["link"]}" value="{verdict}"' in card
    assert f'/events/charges?month=' in card and f'charge={flagged["charges"]["link"]}' in card


def test_a_committee_flag_shows_where_the_charge_is_booked_and_where_it_could_go(visit, flagged):
    card = _card(visit("treasurer").get(LIST).text, flagged["plain"])
    assert "Booked to Membership" in card and f"Flagged by {VP}" in card
    assert "&lt;b&gt;client&lt;/b&gt;" in card and "<b>client</b>" not in card, "a VP's note is shown as text"
    assert [v for v in re.findall(r'name="verdict-\d+" value="(\w+)"', card)] == ["keep", "move", "fixed"]
    for label in ("Keep it where it is", "Move it to another committee", "Just close the flag"):
        assert f"<span>{label}</span>" in card
    assert "checked" not in card, "no verdict is chosen for the treasurer"
    destinations = re.findall(r'<option value="(\d+)"', card)
    assert "5" not in destinations and "7" in destinations and len(destinations) > 5


def test_a_charge_that_moved_since_it_was_flagged_cannot_be_moved_again(visit, flagged):
    card = _card(visit("treasurer").get(LIST).text, flagged["moved"])
    assert "it was in Membership and is now in Professional Development" in card
    assert re.findall(r'name="verdict-\d+" value="(\w+)"', card) == ["keep", "fixed"] and 'name="destination-' not in card


def test_the_last_closed_flags_are_listed(visit, flagged):
    page = visit("treasurer").get(LIST).text
    closed = page.split("Recently closed", 1)[1]
    assert "Treasurer kept it as booked" in closed and "Not sure about this one." in closed and "It is yours." in closed


def test_the_president_reads_the_flags_and_gets_no_way_to_decide_them(visit, flagged):
    page = visit("president").get(LIST).text
    assert f'id="flag-{flagged["plain"]}"' in page and "read-only for you" in page
    main = page.split("<main", 1)[1]
    assert 'method="post"' not in main and 'name="verdict-' not in main and "Apply decision" not in main
    assert "Keep the rest where they are" not in main


@pytest.mark.parametrize("person", ["member", "vp"])
def test_a_member_and_a_vp_cannot_read_other_committees_flags(visit, flagged, person):
    assert visit(person).get(LIST).status_code == 403


# --- Who may decide ----------------------------------------------------------------------


@pytest.mark.parametrize("person", ["member", "vp", "president"])
def test_nobody_but_a_writer_can_apply_a_verdict(visit, flagged, applied, person):
    refused = _decide(visit(person), flagged['plain'], {"verdict": "move", "destination": "7"})
    assert refused.status_code == 403 and applied == []


def test_a_verdict_from_another_site_is_refused(visit, flagged, applied):
    for headers in ({"Origin": "https://elsewhere.example"}, {"Sec-Fetch-Site": "cross-site"}):
        assert _decide(visit("treasurer"), flagged['plain'], {"verdict": "keep"}, headers=headers).status_code == 403
    assert applied == []


def test_with_the_routes_gate_taken_away_the_data_layer_still_refuses_the_president(visit, flagged):
    import app as site
    import identity as who

    site.app.dependency_overrides[who.writer] = who.current
    try:
        answer = _decide(visit("president"), flagged['plain'], {"verdict": "move", "destination": "7"})
        assert answer.status_code == 502 and "Could not apply that decision." in answer.text and "read-only" in answer.text
    finally:
        site.app.dependency_overrides.clear()
    data.forget()
    assert disputes.find(disputes.view(repo.load_transactions()), flagged["plain"])["current"] == 5, "the charge has not moved"


# --- What a verdict applies --------------------------------------------------------------


def test_keep_closes_the_flag_as_kept(visit, flagged, applied):
    browser = visit("treasurer")
    done = _decide(browser, flagged['plain'], {"verdict": "keep", "reply": "  The receipt names your chair.  "})
    assert done.status_code == 303 and done.headers["location"] == LIST
    assert applied == [("resolve_flag", (flagged["plain"], "dismissed", TREASURER, "The receipt names your chair."), {})]
    assert _flash(browser) == ("good", "Flag closed. The charge stays with Membership.")


def test_fixed_elsewhere_closes_the_flag_as_resolved(visit, flagged, applied):
    browser = visit("treasurer")
    _decide(browser, flagged['moved'], {"verdict": "fixed"})
    assert applied == [("resolve_flag", (flagged["moved"], "resolved", TREASURER, ""), {})]
    assert _flash(browser) == ("good", "Flag marked resolved.")


def test_move_sends_the_charge_to_the_committee_chosen(visit, flagged, applied):
    browser = visit("admin")
    _decide(browser, flagged['plain'], {"verdict": "move", "destination": "7", "reply": "Agreed."})
    assert applied == [("move_flagged_charge", (flagged["plain"], 7, "treasurer", "Agreed."), {})]
    assert _flash(browser) == ("good", "Moved to Consulting. The flag is closed and every total has updated.")


@pytest.mark.parametrize("verdict, event, said", [
    ("restore", None, "Link restored to Winter Social ("),
    ("relink", "End of Term Dinner", "Linked to the other event. The dispute is closed."),
    ("leave", None, "Left unlinked. The dispute is closed and that match will not be suggested again."),
])
def test_each_verdict_on_a_disputed_link(visit, flagged, applied, verdict, event, said):
    event_id = flagged["events"][event] if event else None
    browser = visit("treasurer")
    # An event sent with a verdict that does not use one is not passed on.
    _decide(browser, flagged['link'], {"verdict": verdict, "event": str(event_id or flagged["events"]["End of Term Dinner"]), "reply": "Noted."})
    assert applied == [("resolve_event_dispute", (flagged["link"], verdict, TREASURER), {"event_id": event_id, "note": "Noted."})]
    assert _flash(browser)[1].startswith(said)


# --- What is refused ---------------------------------------------------------------------


@pytest.mark.parametrize("which, sent, field, said", [
    ("plain", {"verdict": "restore"}, "verdict", "Choose a decision."),
    ("plain", {"verdict": "move"}, "destination", "Choose the committee to move it to."),
    ("plain", {"verdict": "move", "destination": "5"}, "destination", "Choose the committee to move it to."),
    ("plain", {"verdict": "move", "destination": "999"}, "destination", "Choose the committee to move it to."),
    ("plain", {"verdict": "move", "destination": "7; drop"}, "destination", "Choose the committee to move it to."),
    ("moved", {"verdict": "move", "destination": "7"}, "verdict", "cannot be moved again from here"),
    ("link", {"verdict": "keep"}, "verdict", "Choose what to do with the link."),
    ("link", {"verdict": "relink"}, "event", "Choose one of the events listed."),
    ("link", {"verdict": "relink", "event": "Winter Social"}, "event", "Choose one of the events listed."),
    ("link", {"verdict": "relink", "event": "Spring Kickoff"}, "event", "Choose one of the events listed."),
    ("link", {"verdict": "relink", "event": "Case Night"}, "event", "Choose one of the events listed."),
    ("plain", {"verdict": "keep", "reply": "x" * 501}, "reply", "Keep the reply under 500 characters (this is 501)."),
])
def test_a_verdict_the_page_could_not_have_offered_changes_nothing(visit, flagged, applied, which, sent, field, said):
    flag = flagged[which]
    if sent.get("event") in flagged["events"]:
        sent = {**sent, "event": str(flagged["events"][sent["event"]])}
    answer = _decide(visit("treasurer"), flag, {"reply": "typed already", **sent})
    assert answer.status_code == 422 and applied == []
    card = _card(answer.text, flag)
    assert f'id="err-{field}-{flag}"' in card and said in html.unescape(card)
    if field != "reply":
        assert 'value="typed already"' in card, "what was typed is still there"
    assert answer.text.count('class="fielderr"') == 1, "only this flag's card says anything"


def test_a_flag_that_is_closed_or_was_never_there_changes_nothing(visit, flagged, applied):
    browser = visit("treasurer")
    for flag in (flagged["closed"], 99999):
        done = _decide(browser, flag, {"verdict": "keep"})
        assert done.status_code == 303 and applied == []
        assert _flash(browser) == ("warn", "That flag is no longer open, so nothing was changed.")
    # A field that names no flag is not a choice.
    assert browser.post(f"{PAGE}/flags", data={"verdict-not-a-number": "keep"}).status_code == 303 and applied == []
    assert _flash(browser) == ("warn", "Choose an answer on at least one row first. Nothing was changed.")


def test_a_flag_someone_else_closed_first_is_said(visit, flagged, monkeypatch):
    monkeypatch.setattr(review.repo, "resolve_flag", lambda *a, **k: UpdateResult(unchanged=1))
    browser = visit("treasurer")
    _decide(browser, flagged['plain'], {"verdict": "keep"})
    assert _flash(browser) == ("warn", "That flag was already closed, so nothing was changed.")


def test_a_failure_is_said_on_the_card_with_the_choice_kept(visit, flagged, monkeypatch):
    closed = "That charge falls in Fall 2026, which is closed. Reopen the term before moving it."
    monkeypatch.setattr(review.repo, "move_flagged_charge", lambda *a, **k: UpdateResult(error=closed))
    answer = _decide(visit("treasurer"), flagged['plain'], {"verdict": "move", "destination": "7", "reply": "Moving it"})
    assert answer.status_code == 502
    card = _card(answer.text, flagged["plain"])
    assert "Could not apply that decision." in card and closed in card
    assert re.search(r'value="move"\s+checked', card) and re.search(r'<option value="7"\s+selected', card) and 'value="Moving it"' in card


# --- Several at once ---------------------------------------------------------------------


def test_the_treasurer_chooses_on_every_row_and_applies_once(visit, flagged):
    page = visit("treasurer").get(LIST).text
    main = page.split("<main", 1)[1]
    assert main.count('<form id="decide"') == 1 and 'action="/transactions/review/flags"' in main
    assert main.count('method="post"') == 1, "one form for every row, sent by the bar"
    assert "Choose an answer for each, then apply them all together." in main
    assert ">Apply decisions</button>" in main and '<button class="btn plain" type="reset">Clear</button>' in main
    assert "Keep the rest where they are" in main, "two committee flags, so the shortcut is offered"
    assert "Leave the rest unlinked" not in main, "one disputed link, so there is no rest"
    assert 'batch.js' in page


def test_no_choice_changes_nothing(visit, flagged, applied):
    browser = visit("treasurer")
    done = browser.post(f"{PAGE}/flags", data={f"reply-{flagged['plain']}": "typed, but no decision"})
    assert done.status_code == 303 and applied == []
    assert _flash(browser) == ("warn", "Choose an answer on at least one row first. Nothing was changed.")


def test_several_decisions_are_applied_together_and_the_rows_left_alone_stay(visit, flagged, applied):
    browser = visit("treasurer")
    done = browser.post(f"{PAGE}/flags", data={
        f"verdict-{flagged['plain']}": "move", f"destination-{flagged['plain']}": "7", f"reply-{flagged['plain']}": "Agreed.",
        f"verdict-{flagged['link']}": "leave",
        f"reply-{flagged['moved']}": "no decision on this one",
    })
    assert done.status_code == 303 and done.headers["location"] == LIST
    assert sorted(call[0] for call in applied) == ["move_flagged_charge", "resolve_event_dispute"]
    assert _flash(browser) == ("good", "Applied 2 decisions.")


def test_one_row_missing_a_detail_and_nothing_is_saved(visit, flagged, applied):
    answer = visit("treasurer").post(f"{PAGE}/flags", data={
        f"verdict-{flagged['plain']}": "move",                       # no committee to move it to
        f"verdict-{flagged['moved']}": "keep", f"reply-{flagged['moved']}": "Stays.",
    })
    assert answer.status_code == 422 and applied == []
    assert f'id="err-destination-{flagged["plain"]}"' in _card(answer.text, flagged["plain"])
    kept = _card(answer.text, flagged["moved"])
    assert re.search(r'value="keep"\s+checked', kept) and 'value="Stays."' in kept, "the other row keeps its choice"
    assert answer.text.count('class="fielderr"') == 1


def test_a_refusal_stays_on_its_row_and_the_rest_go_through(visit, flagged, monkeypatch):
    closed = "That charge falls in Fall 2026, which is closed. Reopen the term before moving it."
    kept = []
    monkeypatch.setattr(review.repo, "move_flagged_charge", lambda *a, **k: UpdateResult(error=closed))
    monkeypatch.setattr(review.repo, "resolve_flag", lambda *a, **k: kept.append(a) or UpdateResult(updated=1))
    answer = visit("treasurer").post(f"{PAGE}/flags", data={
        f"verdict-{flagged['plain']}": "move", f"destination-{flagged['plain']}": "7",
        f"verdict-{flagged['moved']}": "fixed",
    })
    assert answer.status_code == 502 and [call[0] for call in kept] == [flagged["moved"]]
    assert '<p class="notice good" role="status">Flag marked resolved.</p>' in answer.text
    assert closed in _card(answer.text, flagged["plain"])


# --- Really writing ----------------------------------------------------------------------


def test_a_real_move_changes_the_booking_closes_the_flag_and_is_audited(visit, flagged):
    charge, flag = flagged["charges"]["plain"], flagged["plain"]
    before = len(repo.load_audit(2000))
    browser = visit("treasurer")
    _decide(browser, flag, {"verdict": "move", "destination": "7", "reply": "Agreed."})
    assert _flash(browser)[0] == "good"
    assert data.shown_bookings({charge})[charge][0] == 7, "every list reads the new booking"
    flags = repo.load_flags(None).set_index("flag_id")
    assert flags.loc[flag, "status"] == "resolved" and flags.loc[flag, "resolved_by"] == TREASURER and "Agreed." in flags.loc[flag, "resolution_note"]
    log = repo.load_audit(2000)
    mine = log[log["transaction_id"] == charge].head(len(log) - before)
    assert set(mine["action"]) == {"update", "flag_resolved"} and set(mine["actor"]) == {TREASURER}
    page = browser.get(LIST).text
    assert f'id="flag-{flag}"' not in page and '<b class="n">2</b><b>Disputed by VPs</b>' in page


def test_a_real_relink_links_the_charge_to_the_other_event(visit, flagged):
    charge, dinner = flagged["charges"]["link"], flagged["events"]["End of Term Dinner"]
    browser = visit("treasurer")
    _decide(browser, flagged['link'], {"verdict": "relink", "event": str(dinner), "reply": "It was the dinner."})
    assert _flash(browser) == ("good", "Linked to the other event. The dispute is closed.")
    links = repo.load_event_links()
    assert links[links["transaction_id"] == charge]["event_id"].astype(int).tolist() == [dinner]
    assert repo.load_flags(None).set_index("flag_id").loc[flagged["link"], "status"] == "resolved"
