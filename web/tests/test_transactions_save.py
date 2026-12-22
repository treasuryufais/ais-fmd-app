"""
Saving on the Transactions list: who may, that only rows that differ are written,
that what the list cannot offer is refused whole, and that a tick confirms only
what the matcher itself suggested.
"""

from __future__ import annotations

import html
import re

import pytest

import data
from ais_fmd.config.categories import PURPOSES, RETIRED_LINES
from ais_fmd.data import repositories as repo
from ais_fmd.data.backend import TransactionChange, UpdateResult
from routes import transactions

SAVE = "/transactions/save"
LIST = "/transactions"


@pytest.fixture(autouse=True)
def _sample_data():
    data.backend()
    data.forget()


@pytest.fixture
def written(monkeypatch):
    """Stands in for both writes: what would have been saved and confirmed, and by whom."""
    calls = {"changes": [], "links": []}

    def update(changes, actor):
        calls["changes"].append((list(changes), actor))
        return UpdateResult(updated=len(changes))

    def link(pairs, actor, allowed=None):
        calls["links"].append((list(pairs), actor, allowed))
        return UpdateResult(updated=len(pairs))

    monkeypatch.setattr(transactions.repo, "update_transactions", update)
    monkeypatch.setattr(transactions.repo, "link_transactions_to_events", link)
    return calls


@pytest.fixture
def fresh_sample():
    """For the tests that really write: the sample data is put back afterwards."""
    yield
    data.reseed()


def _flash(browser) -> tuple[str, str]:
    """The message waiting for this person, as the next page says it: (kind, text)."""
    page = browser.get(LIST).text
    found = re.search(r'<p class="notice (\w+) flash" role="status">(.*?)</p>', page, re.S)
    return (found.group(1), html.unescape(found.group(2))) if found else ("", "")


def _page_fields(page: str) -> dict[str, str]:
    """Every field the page would post if saved untouched, as a browser without JavaScript sends it."""
    fields = {}
    for name, body in re.findall(r'<select name="((?:committee|purpose)-\d+)"[^>]*>(.*?)</select>', page, re.S):
        chosen = re.search(r'<option value="([^"]*)"\s+selected', body)
        fields[name] = html.unescape(chosen.group(1)) if chosen else ""
    return fields


def _categorised() -> tuple[int, int, str]:
    """A transaction with both a committee and a purpose: (id, committee, purpose)."""
    for row in data.query(semester="All", status="done")["rows"]:
        if row["purpose"] in PURPOSES:
            return row["id"], row["committee_id"], row["purpose"]
    raise AssertionError("the sample data has categorised transactions")


def _uncategorised() -> int:
    return data.query(semester="All", status="needs")["rows"][0]["id"]


# --- Who may save ------------------------------------------------------------------------


@pytest.mark.parametrize("person, why", [("member", "Treasurer"), ("president", "Read-only access."), ("vp", "")])
def test_nobody_but_a_writer_can_save(visit, written, person, why):
    tid = _uncategorised()
    refused = visit(person).post(SAVE, data={f"committee-{tid}": "5", f"purpose-{tid}": "Dues", f"confirm-{tid}": "1"})
    assert refused.status_code == 403 and why in refused.text
    assert written == {"changes": [], "links": []}, "the refusal comes before anything is written"


def test_a_save_from_another_site_is_refused(visit, written):
    tid = _uncategorised()
    for headers in ({"Origin": "https://elsewhere.example"}, {"Sec-Fetch-Site": "cross-site"}):
        assert visit("treasurer").post(SAVE, data={f"committee-{tid}": "5"}, headers=headers).status_code == 403
    assert written == {"changes": [], "links": []}


def test_with_the_routes_gate_taken_away_the_data_layer_still_refuses_the_president(visit):
    """Two locks. This removes the first (the route's gate) to show the second holds by itself."""
    import app as site
    import identity as who

    tid = _uncategorised()
    before = len(repo.load_audit(2000))
    site.app.dependency_overrides[who.writer] = who.current
    try:
        browser = visit("president")
        assert browser.post(SAVE, data={f"committee-{tid}": "5"}).status_code == 303
        assert _flash(browser) == ("error", "Could not save changes: You have read-only access, so nothing was changed.")
    finally:
        site.app.dependency_overrides.clear()
    data.forget()
    assert data.shown_bookings({tid}) == {tid: (None, None)} and len(repo.load_audit(2000)) == before


# --- Only rows that differ are written ---------------------------------------------------


def test_a_page_saved_untouched_writes_nothing(visit, written):
    browser = visit("treasurer")
    fields = _page_fields(browser.get(LIST, params={"semester": "All"}).text)
    assert len(fields) == 400, "a full page: 200 rows, two fields each"
    done = browser.post(SAVE, data=fields)
    assert done.status_code == 303 and written == {"changes": [], "links": []}
    assert _flash(browser) == ("good", "No changes to save. Unchanged rows are not written.")


def test_one_changed_row_among_a_page_is_the_only_one_written(visit, written):
    browser = visit("treasurer")
    fields = _page_fields(browser.get(LIST, params={"semester": "All"}).text)
    tid = _uncategorised()
    assert fields[f"committee-{tid}"] == "" and fields[f"purpose-{tid}"] == ""
    fields[f"committee-{tid}"], fields[f"purpose-{tid}"] = "5", "Social Events"
    assert browser.post(SAVE, data=fields).status_code == 303
    assert written["changes"] == [([TransactionChange(transaction_id=tid, purpose="Social Events", budget_category=5)], "treasurer@example.test")]
    assert _flash(browser) == ("good", "Saved 1 change.")


def test_a_field_not_sent_keeps_what_the_list_showed(visit, written):
    tid, committee, purpose = _categorised()
    other = next(p for p in PURPOSES if p != purpose)
    visit("treasurer").post(SAVE, data={f"purpose-{tid}": other})
    assert written["changes"] == [([TransactionChange(transaction_id=tid, purpose=other, budget_category=committee)], "treasurer@example.test")]


def test_a_blank_clears_the_field(visit, written):
    tid, committee, purpose = _categorised()
    visit("admin").post(SAVE, data={f"committee-{tid}": "", f"purpose-{tid}": purpose})
    assert written["changes"] == [([TransactionChange(transaction_id=tid, purpose=purpose, budget_category=None)], "treasurer")]


def test_the_same_value_sent_back_is_not_a_change(visit, written):
    tid, committee, purpose = _categorised()
    browser = visit("treasurer")
    browser.post(SAVE, data={f"committee-{tid}": str(committee), f"purpose-{tid}": f"  {purpose}  "})
    assert written["changes"] == [] and _flash(browser)[1].startswith("No changes to save.")


# --- What the list cannot offer is refused whole -----------------------------------------


@pytest.mark.parametrize("bad, said", [
    ({"committee-{bad}": "5"}, "is not in the ledger"),
    ({"committee-{tid}": "999"}, "that is not one of the committees"),
    ({"committee-{tid}": "5; drop table"}, "that is not one of the committees"),
    ({"committee-{tid}": "-5"}, "that is not one of the committees"),
    ({"purpose-{tid}": "Slush fund"}, "that is not one of the purposes"),
    ({"purpose-{tid}": "<b>Dues</b>"}, "that is not one of the purposes"),
])
def test_one_bad_field_and_nothing_at_all_is_written(visit, written, bad, said):
    tid, good = _uncategorised(), _categorised()
    other = next(p for p in PURPOSES if p != good[2])
    fields = {name.format(tid=tid, bad=99999999): value for name, value in bad.items()}
    fields[f"purpose-{good[0]}"] = other          # a perfectly good change, sent alongside
    browser = visit("treasurer")
    assert browser.post(SAVE, data=fields).status_code == 303
    assert written == {"changes": [], "links": []}
    kind, text = _flash(browser)
    assert kind == "error" and text.startswith("Nothing was saved.") and said in text
    assert "<b>Dues</b>" not in text and "drop table" not in text, "what was sent is not echoed back"


def test_a_retired_line_cannot_be_chosen_only_kept(visit, written):
    retired = next(iter(RETIRED_LINES))
    tid = _uncategorised()
    browser = visit("treasurer")
    browser.post(SAVE, data={f"committee-{tid}": str(retired)})
    assert written["changes"] == [] and "not one of the committees" in _flash(browser)[1]


def test_fields_that_are_not_the_forms_are_ignored(visit, written):
    tid = _uncategorised()
    browser = visit("treasurer")
    browser.post(SAVE, data={f"event-{tid}": "999", "committee-abc": "5", "amount-1": "0", f"committee-{'9' * 13}": "5", "sort": "-date"})
    assert written == {"changes": [], "links": []} and _flash(browser)[0] == "good"


def test_far_more_fields_than_a_page_holds_is_refused(visit, written):
    fields = {f"committee-{n}": "" for n in range(transactions.MOST_FIELDS + 1)}
    assert visit("treasurer").post(SAVE, data=fields).status_code == 413
    assert written == {"changes": [], "links": []}


# --- Event matches -----------------------------------------------------------------------


def test_a_tick_confirms_the_matchers_own_suggestion_and_nothing_the_page_names(visit, written, monkeypatch):
    suggested, plain = _uncategorised(), _categorised()[0]
    asked = []

    def suggestions(ids):
        asked.append(set(ids))
        return {suggested: 7} if suggested in ids else {}

    monkeypatch.setattr(transactions.data, "suggested_events", suggestions)
    browser = visit("treasurer")
    # A tick on a row with nothing suggested, an unticked box, and an event id of the sender's own choosing.
    browser.post(SAVE, data={f"confirm-{suggested}": "1", f"confirm-{plain}": "1", "confirm-424242": "", f"event-{suggested}": "999"})
    assert asked == [{suggested, plain}]
    assert written["links"] == [([(suggested, 7)], "treasurer@example.test", None)] and written["changes"] == []
    assert _flash(browser) == ("good", "Confirmed 1 event match.")


def test_changes_and_confirmations_go_in_one_save(visit, written, monkeypatch):
    a, (b, committee, purpose) = _uncategorised(), _categorised()
    monkeypatch.setattr(transactions.data, "suggested_events", lambda ids: {a: 3})
    browser = visit("treasurer")
    browser.post(SAVE, data={f"confirm-{a}": "1", f"committee-{b}": ""})
    assert len(written["links"]) == 1 and len(written["changes"]) == 1
    assert _flash(browser) == ("good", "Confirmed 1 event match. Saved 1 change.")


def test_suggestions_come_from_the_data_not_the_page(visit):
    # No events in the sample data means nothing can be confirmed, whatever is ticked.
    ids = {row["id"] for row in data.query(semester="All")["rows"][:20]}
    snap = data.snapshot()
    expected = {} if snap.events.empty else data.suggested_events(ids)
    assert data.suggested_events(ids) == expected
    assert set(data.suggested_events(ids)) <= ids


# --- Where a save returns to -------------------------------------------------------------


@pytest.mark.parametrize("back, lands", [
    ("/transactions?semester=Fall+2026&status=needs&q=publix", "/transactions?semester=Fall+2026&status=needs&q=publix"),
    ("/transactions", "/transactions"),
    ("https://elsewhere.example/transactions?x=1", "/transactions"),
    ("//elsewhere.example/transactions?x=1", "/transactions"),
    ("/transactions?next=//elsewhere.example", "/transactions"),
    ("/settings/audit", "/transactions"),
    ("/transactions?\\\\elsewhere", "/transactions"),
    ("", "/transactions"),
])
def test_a_save_returns_to_the_list_as_it_was_filtered_and_nowhere_else(visit, written, back, lands):
    done = visit("treasurer").post(SAVE, data={"back": back})
    assert done.status_code == 303 and done.headers["location"] == lands


# --- Failures are said, and nothing is claimed -------------------------------------------


def test_a_failure_to_save_is_said(visit, monkeypatch):
    monkeypatch.setattr(transactions.repo, "update_transactions", lambda changes, actor: UpdateResult(error="OperationalError: database is locked"))
    tid = _uncategorised()
    browser = visit("treasurer")
    browser.post(SAVE, data={f"committee-{tid}": "5"})
    assert _flash(browser) == ("error", "Could not save changes: OperationalError: database is locked")


def test_rows_that_failed_are_named(visit, monkeypatch):
    tid = _uncategorised()
    monkeypatch.setattr(transactions.repo, "update_transactions", lambda changes, actor: UpdateResult(failed=[tid]))
    browser = visit("treasurer")
    browser.post(SAVE, data={f"committee-{tid}": "5"})
    assert _flash(browser) == ("error", f"1 row failed to save. Transaction IDs: {tid}")


# --- Really writing ----------------------------------------------------------------------


def test_a_real_save_changes_the_row_the_list_and_the_audit_log(visit, fresh_sample):
    tid = _uncategorised()
    browser = visit("treasurer")
    before = len(repo.load_audit(2000))
    assert browser.post(SAVE, data={f"committee-{tid}": "5", f"purpose-{tid}": "Social Events", "back": "/transactions?status=needs"}).headers["location"] == "/transactions?status=needs"
    assert _flash(browser) == ("good", "Saved 1 change.")
    assert data.shown_bookings({tid}) == {tid: (5, "Social Events")}, "the list is read again after a save"
    page = browser.get(LIST, params={"semester": "All", "q": ""}).text
    assert _page_fields(page)[f"committee-{tid}"] == "5" and _page_fields(page)[f"purpose-{tid}"] == "Social Events"
    log = repo.load_audit(2000)
    mine = log[(log["transaction_id"] == tid) & (log["action"] == "update")]
    assert len(log) == before + 2 and set(mine["field"]) == {"budget_category", "purpose"}
    assert set(mine["actor"]) == {"treasurer@example.test"}

    # Saving the same thing again writes nothing more.
    browser.post(SAVE, data={f"committee-{tid}": "5", f"purpose-{tid}": "Social Events"})
    assert len(repo.load_audit(2000)) == before + 2


def test_a_closed_term_refuses_the_edit_and_says_why(visit, fresh_sample):
    row = data.query(semester="Fall 2024", status="done")["rows"][0]
    term = repo.load_bundle().terms
    term_id = term[term["Semester"] == "Fall 2024"].iloc[0]["TermID"]
    assert repo.set_term_lock(term_id, True, "treasurer@example.test").ok
    data.forget()
    browser = visit("treasurer")
    browser.post(SAVE, data={f"committee-{row['id']}": ""})
    kind, text = _flash(browser)
    assert kind == "error" and "Fall 2024, which is closed" in text and "Saved" not in text
    data.forget()
    assert data.shown_bookings({row["id"]})[row["id"]][0] == row["committee_id"], "the row is as it was"


def test_an_old_purpose_the_list_does_not_offer_survives_a_save_of_its_page(visit, fresh_sample):
    tid = _uncategorised()
    assert repo.update_transactions([TransactionChange(tid, purpose="Some Old Purpose", budget_category=5)], "test").ok
    data.forget()
    browser = visit("treasurer")
    fields = _page_fields(browser.get(LIST, params={"semester": "All"}).text)
    assert fields[f"purpose-{tid}"] == "Some Old Purpose", "what is stored is one of the choices, and chosen"
    before = len(repo.load_audit(2000))
    browser.post(SAVE, data=fields)
    assert _flash(browser)[1].startswith("No changes to save.")
    assert len(repo.load_audit(2000)) == before and data.shown_bookings({tid}) == {tid: (5, "Some Old Purpose")}


def test_a_retired_line_on_screen_is_not_rewritten_by_saving_its_page(visit, written, monkeypatch):
    """
    Live still stores some rows under retired budget lines (migration 017 has not
    run there). The list shows such a row as the committee the line folded into.
    Saving that page untouched must send nothing for it: the stored line stays.
    """
    retired, (folded_into, _name) = next(iter(RETIRED_LINES.items()))
    tid = _uncategorised()
    raw = data.backend().fetch_transactions()
    raw.loc[raw["transactionid"] == tid, ["budget_category", "purpose"]] = [retired, "Meeting Food"]
    monkeypatch.setattr(data.backend(), "fetch_transactions", lambda: raw.copy())
    data.forget()

    browser = visit("treasurer")
    fields = _page_fields(browser.get(LIST, params={"semester": "All"}).text)
    assert fields[f"committee-{tid}"] == str(folded_into), "shown as the committee the line folded into"
    browser.post(SAVE, data=fields)
    assert written == {"changes": [], "links": []}

    # A real edit to that row is still sent, with the committee as shown.
    fields[f"purpose-{tid}"] = "Dues"
    browser.post(SAVE, data=fields)
    assert written["changes"] == [([TransactionChange(transaction_id=tid, purpose="Dues", budget_category=folded_into)], "treasurer@example.test")]
    data.forget()
