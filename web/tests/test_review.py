"""
Needs attention > Uncategorized: who reads it, what it lists, and that booking a
row touches only rows with no committee, logs the label, and trusts nothing the
page says about what was suggested.
"""

from __future__ import annotations

import html
import re

import pandas as pd
import pytest

import attention
import data
from ais_fmd.config.categories import RETIRED_LINES, current_committee_id
from ais_fmd.data import repositories as repo
from ais_fmd.data.backend import TransactionChange, UpdateResult
from routes import review

PAGE = "/transactions/review"
LIST = PAGE + "?view=uncategorized"
EVERY = attention.Filters(period="all", count=attention.MOST)


@pytest.fixture(autouse=True)
def _sample_data():
    data.backend()
    data.forget()


@pytest.fixture
def fresh_sample():
    yield
    data.reseed()


@pytest.fixture
def written(monkeypatch):
    """Stands in for both writes: the bookings and the training labels, and by whom."""
    calls = {"changes": [], "labels": []}

    def update(changes, actor):
        calls["changes"].append((list(changes), actor))
        return UpdateResult(updated=len(changes))

    def labels(examples, actor):
        calls["labels"].append((list(examples), actor))
        return UpdateResult(updated=len(examples))

    monkeypatch.setattr(review.repo, "update_transactions", update)
    monkeypatch.setattr(review.repo, "record_labels", labels)
    return calls


def _rows() -> list[dict]:
    """Every uncategorized row with its suggestion, as the page works them out."""
    transactions = repo.load_transactions()
    blank = transactions[transactions["budget_category"].isna()]
    return attention.suggested(blank.to_dict("records"))


def _one(want) -> dict:
    return next(row for row in _rows() if want(row))


def _plain() -> dict:
    """A row the categorizer has nothing to say about."""
    return _one(lambda r: not r["options"])


def _suggested() -> dict:
    """A row with a suggestion on a current committee."""
    return _one(lambda r: r["options"] and r["options"][0] not in RETIRED_LINES)


def _retired() -> dict:
    """A row whose suggestion is a retired budget line (GBM food and the like)."""
    return _one(lambda r: r["options"] and r["options"][0] in RETIRED_LINES)


def _flash(browser) -> tuple[str, str]:
    page = browser.get(LIST).text
    found = re.search(r'<p class="notice (\w+) flash" role="status">(.*?)</p>', page, re.S)
    return (found.group(1), html.unescape(found.group(2))) if found else ("", "")


def _nothing(written) -> bool:
    return written == {"changes": [], "labels": []}


# --- Reading -----------------------------------------------------------------------------


@pytest.mark.parametrize("person", ["member", "vp"])
def test_a_member_and_a_vp_are_refused(visit, person):
    assert visit(person).get(PAGE).status_code == 403


def test_the_president_reads_it_and_can_change_nothing(visit):
    page = visit("president").get(LIST).text
    assert "read-only for you" in page and 'class="card outline row"' in page
    for control in ('name="pick-', 'name="other-', 'name="purpose-', 'id="bookform"', "data-book-all"):
        assert control not in page


@pytest.mark.parametrize("person", ["treasurer", "admin"])
def test_a_writer_gets_the_choices_and_the_save_bar(visit, person):
    page = visit(person).get(LIST).text
    assert 'name="other-' in page and 'name="purpose-' in page and 'id="bookform"' in page
    assert 'action="/transactions/review"' in page and "read-only for you" not in page


def test_the_counts_and_figures_are_the_ledgers(visit):
    transactions = repo.load_transactions()
    blank = int(transactions["budget_category"].isna().sum())
    page = visit("treasurer").get(LIST + "&period=all").text
    assert f'<b class="n">{blank:,}</b><b>Uncategorized</b>' in page
    assert f'<span class="metric-value">{blank:,}</span>' in page
    assert f'<span class="metric-value">{len(transactions) - blank:,}</span>' in page
    assert f"{(len(transactions) - blank) / len(transactions) * 100:.1f}%" in page


def test_only_rows_with_no_committee_are_ever_listed():
    transactions = repo.load_transactions()
    booked = set(transactions[transactions["budget_category"].notna()]["transactionid"].astype(int))
    listed = {card["id"] for card in attention.queue(EVERY, transactions)["cards"]}
    assert listed and not listed & booked
    assert attention.open_rows(set(list(booked)[:25])) == {}, "a booked row is not open, whoever asks"


def test_the_period_is_counted_back_from_the_newest_row_not_from_today(visit):
    transactions = repo.load_transactions()
    year = attention.queue(attention.Filters(), transactions)
    everything = attention.queue(attention.Filters(period="all"), transactions)
    assert year["hidden"] > 0 and year["awaiting"] + year["hidden"] == everything["awaiting"]
    page = visit("treasurer").get(LIST).text
    assert f"{year['hidden']:,} older hidden" in page and "<b>past year</b>" in page
    assert "older hidden" not in visit("treasurer").get(LIST + "&period=all").text


def test_the_order_and_the_number_shown_follow_the_address():
    transactions = repo.load_transactions()
    oldest = attention.queue(attention.Filters(period="all", order="oldest", count=50), transactions)["cards"]
    largest = attention.queue(attention.Filters(period="all", count=50), transactions)["cards"]
    assert len(oldest) == len(largest) == min(50, int(transactions["budget_category"].isna().sum()))
    assert {c["id"] for c in oldest} != {c["id"] for c in largest} or len(oldest) < 50
    sure = attention.queue(attention.Filters(period="all", order="confidence", count=5), transactions)["cards"]
    assert all(card["options"] for card in sure), "the surest suggestions come first"


@pytest.mark.parametrize("asked, shown", [("2", 5), ("500", 50), ("x", 12), ("", 12), ("7", 7)])
def test_how_many_to_show_stays_within_its_limits(asked, shown):
    assert attention.Filters.read({"n": asked}).count == shown


def test_what_the_address_cannot_mean_falls_back_to_the_usual_view(visit):
    page = visit("treasurer").get(PAGE, params={"view": "nope", "period": "decade", "show": "<b>", "order": "1"}).text
    assert "<b>past year</b> · <b>everything</b> · <b>largest amount first</b>" in page


def test_the_show_choice_narrows_the_list_and_says_when_nothing_is_left(visit, monkeypatch):
    transactions = repo.load_transactions()
    quiet = attention.queue(attention.Filters(period="all", show="none"), transactions)
    assert quiet["cards"] and all(not card["options"] for card in quiet["cards"])
    settled = attention.queue(attention.Filters(period="all", show="resolvable"), transactions)
    assert settled["cards"] and all(card["options"] for card in settled["cards"])

    # With nothing held back as uncertain, that view is empty and the figures above it stay.
    monkeypatch.setattr(attention, "suggested", lambda records: [
        {**r, "suggested_committee": None, "match_rule": "", "match_source": "none", "confidence": 0.0,
         "contested": False, "options": [], "magnitude": abs(float(r["amount"]))} for r in records])
    page = visit("treasurer").get(LIST + "&show=proposed").text
    assert "Nothing in this view" in page and "Awaiting review" in page and 'class="card outline row"' not in page


def test_look_alike_charges_sit_together_and_offer_to_be_booked_together():
    cards = attention.queue(EVERY, repo.load_transactions())["cards"]
    lead = next(card for card in cards if card["group"])
    at = cards.index(lead)
    members = cards[at:at + lead["group"]["count"]]
    assert lead["group"]["ids"] == [card["id"] for card in members] and len(members) > 1
    assert {card["merchant"] for card in members} == {lead["merchant"]}
    assert all(card["group"] is None for card in members[1:])


def test_a_retired_line_is_offered_as_the_committee_and_the_purpose_it_keeps():
    line, (committee, purpose) = next(iter(RETIRED_LINES.items()))
    assert attention.offer(line).endswith(f" · {purpose}") and attention.offer(line).split(" · ")[0]
    assert " · " not in attention.offer(committee)


def test_with_a_dispute_open_the_page_opens_on_the_disputes(visit, monkeypatch):
    flags = pd.DataFrame({"status": ["open", "resolved"]})
    monkeypatch.setattr(attention.repo, "load_flags", lambda committees=None: flags)
    browser = visit("treasurer")
    page = browser.get(PAGE).text
    assert '<b class="n">1</b><b>Disputed by VPs</b>' in page
    assert re.search(r'view=disputes"\s+aria-current="page"', page)
    # Asked for by name, the uncategorized list still opens.
    assert re.search(r'view=uncategorized[^"]*"\s+aria-current="page"', browser.get(LIST).text)


def test_a_deployment_that_cannot_store_flags_or_reviews_still_shows_the_page(visit, monkeypatch):
    def missing(*_args, **_kwargs):
        raise RuntimeError("no such table")

    monkeypatch.setattr(attention.repo, "load_flags", missing)
    monkeypatch.setattr(attention.repo, "load_spend_reviews", missing)
    page = visit("treasurer").get(PAGE).text
    assert '<b class="n">0</b><b>Disputed by VPs</b>' in page and '<b class="n">0</b><b>AI check flags</b>' in page


def test_a_bank_line_with_markup_in_it_is_shown_as_text(visit, monkeypatch):
    transactions = repo.load_transactions().copy()
    target = transactions[transactions["budget_category"].isna()].sort_values("amount").index[0]
    transactions.loc[target, "details"] = 'PURCHASE <script>alert(1)</script> "CAFE" CARD 1234'
    monkeypatch.setattr(repo, "load_transactions", lambda: transactions)
    page = visit("treasurer").get(LIST + "&period=all").text
    assert "<script>alert(1)</script>" not in page and "&lt;script&gt;alert(1)&lt;/script&gt;" in page


def test_a_filter_change_by_htmx_puts_the_clean_address_in_the_bar(visit):
    answer = visit("treasurer").get(PAGE, params={"view": "uncategorized", "period": "year", "show": "all", "order": "oldest", "n": "12"},
                                    headers={"HX-Request": "true"})
    assert answer.headers["HX-Push-Url"] == "/transactions/review?view=uncategorized&order=oldest"


def test_an_empty_ledger_says_so(visit, monkeypatch):
    nothing = repo.load_transactions().iloc[0:0]
    monkeypatch.setattr(repo, "load_transactions", lambda: nothing)
    page = visit("treasurer").get(PAGE).text
    assert "No transactions yet" in page and 'id="bookform"' not in page


def test_a_period_with_nothing_unresolved_says_so(visit, monkeypatch):
    transactions = repo.load_transactions().copy()
    transactions["budget_category"] = transactions["budget_category"].fillna(2)
    monkeypatch.setattr(repo, "load_transactions", lambda: transactions)
    page = visit("treasurer").get(LIST).text
    assert "Nothing unresolved in this period" in page and '<b class="n">0</b><b>Uncategorized</b>' in page


# --- Who may book ------------------------------------------------------------------------


@pytest.mark.parametrize("person", ["member", "vp", "president"])
def test_nobody_but_a_writer_can_book(visit, written, person):
    tid = int(_plain()["transactionid"])
    refused = visit(person).post(PAGE, data={f"other-{tid}": "5", f"purpose-{tid}": "Dues"})
    assert refused.status_code == 403 and _nothing(written)


def test_a_booking_from_another_site_is_refused(visit, written):
    tid = int(_plain()["transactionid"])
    for headers in ({"Origin": "https://elsewhere.example"}, {"Sec-Fetch-Site": "cross-site"}):
        assert visit("treasurer").post(PAGE, data={f"other-{tid}": "5"}, headers=headers).status_code == 403
    assert _nothing(written)


def test_with_the_routes_gate_taken_away_the_data_layer_still_refuses_the_president(visit):
    import app as site
    import identity as who

    tid = int(_plain()["transactionid"])
    before = len(repo.load_audit(2000))
    site.app.dependency_overrides[who.writer] = who.current
    try:
        browser = visit("president")
        assert browser.post(PAGE, data={f"other-{tid}": "5"}).status_code == 303
        kind, text = _flash(browser)
        assert kind == "error" and text.startswith("Could not save those choices:") and "read-only" in text
    finally:
        site.app.dependency_overrides.clear()
    data.forget()
    assert tid in attention.open_rows({tid}) and len(repo.load_audit(2000)) == before


# --- What a booking writes ---------------------------------------------------------------


def test_taking_the_suggestion_books_it_and_logs_what_was_suggested(visit, written):
    row = _suggested()
    tid, committee = int(row["transactionid"]), row["options"][0]
    browser = visit("treasurer")
    # The page claims a different suggestion; what is logged is worked out on the server.
    done = browser.post(PAGE, data={f"pick-{tid}": str(committee), f"other-{tid}": "", f"purpose-{tid}": "",
                                    f"model_committee-{tid}": "3", "model_confidence": "0.01"})
    assert done.status_code == 303
    purpose = review.COMMITTEE_PURPOSE.get(committee, "") or None
    assert written["changes"] == [([TransactionChange(transaction_id=tid, purpose=purpose, budget_category=committee)], "treasurer@example.test")]
    (labels, actor), = written["labels"]
    assert actor == "treasurer@example.test" and len(labels) == 1
    label = labels[0]
    assert label["transaction_id"] == tid and label["committee_id"] == committee and label["purpose"] == purpose
    assert label["model_committee"] == committee and label["model_confidence"] == row["confidence"] and label["model_source"] == row["match_source"]
    assert label["source"] == "review" and label["source_ref"] == "review-queue" and label["natural_key"] == f"review:{tid}"
    assert label["labeled_by"] == "treasurer@example.test" and label["amount"] == float(row["amount"]) and label["details"] == row["details"]
    assert _flash(browser) == ("good", "Categorized 1 transaction. Logged 1 for training.")


def test_choosing_another_committee_is_logged_as_overriding_the_suggestion(visit, written):
    row = _suggested()
    tid, suggestion = int(row["transactionid"]), row["options"][0]
    other = next(cid for cid, _ in attention.committees() if cid != suggestion)
    browser = visit("treasurer")
    browser.post(PAGE, data={f"pick-{tid}": "", f"other-{tid}": str(other)})
    label = written["labels"][0][0][0]
    assert label["committee_id"] == other and label["model_committee"] == suggestion
    assert _flash(browser) == ("good", "Categorized 1 transaction. Logged 1 for training (1 overrode the suggestion).")


def test_a_row_with_no_suggestion_logs_that_there_was_none(visit, written):
    tid = int(_plain()["transactionid"])
    visit("treasurer").post(PAGE, data={f"other-{tid}": "5"})
    label = written["labels"][0][0][0]
    assert label["model_committee"] is None and label["model_source"] == "none" and label["model_confidence"] == 0.0


def test_a_suggestion_on_a_retired_line_is_booked_as_the_import_would_book_it(visit, written):
    row = _retired()
    tid, line = int(row["transactionid"]), row["options"][0]
    committee, kept = RETIRED_LINES[line]
    browser = visit("treasurer")
    browser.post(PAGE, data={f"pick-{tid}": str(line)})
    assert written["changes"][0][0] == [TransactionChange(transaction_id=tid, purpose=kept, budget_category=committee)]
    label = written["labels"][0][0][0]
    assert (label["committee_id"], label["purpose"], label["model_committee"]) == (committee, kept, line)
    assert _flash(browser)[1] == "Categorized 1 transaction. Logged 1 for training.", "taking the suggestion is not overriding it"
    assert current_committee_id(line) == committee


def test_the_purpose_can_be_chosen_or_left_empty(visit, written):
    row = _suggested()
    tid, committee = int(row["transactionid"]), row["options"][0]
    browser = visit("treasurer")
    browser.post(PAGE, data={f"pick-{tid}": str(committee), f"purpose-{tid}": "Marketing"})
    browser.post(PAGE, data={f"pick-{tid}": str(committee), f"purpose-{tid}": review.NO_PURPOSE})
    assert [call[0][0].purpose for call in written["changes"]] == ["Marketing", None]
    assert [call[0][0]["purpose"] for call in written["labels"]] == ["Marketing", None]


def test_the_same_committee_by_button_and_by_list_is_one_choice(visit, written):
    row = _suggested()
    tid, committee = int(row["transactionid"]), row["options"][0]
    visit("treasurer").post(PAGE, data={f"pick-{tid}": str(committee), f"other-{tid}": str(committee)})
    assert len(written["changes"]) == 1 and written["changes"][0][0][0].budget_category == committee


def test_several_rows_go_in_one_batch(visit, written):
    rows = [r for r in _rows() if not r["options"]][:3]
    browser = visit("treasurer")
    browser.post(PAGE, data={f"other-{int(r['transactionid'])}": "5" for r in rows})
    assert len(written["changes"]) == 1 and len(written["changes"][0][0]) == 3 and len(written["labels"][0][0]) == 3
    assert _flash(browser)[1] == "Categorized 3 transactions. Logged 3 for training."


# --- What is refused or left alone -------------------------------------------------------


@pytest.mark.parametrize("fields, said", [
    ({"pick-{tid}": "5", "other-{tid}": "7"}, "two committees were chosen"),
    ({"other-{tid}": "999"}, "that is not one of the committees"),
    ({"other-{tid}": "<b>5</b>"}, "that is not one of the committees"),
    ({"other-{tid}": "-5"}, "that is not one of the committees"),
    ({"other-{tid}": "5", "purpose-{tid}": "Slush fund"}, "that is not one of the purposes"),
])
def test_one_bad_choice_and_nothing_at_all_is_saved(visit, written, fields, said):
    tid, good = int(_plain()["transactionid"]), int(_suggested()["transactionid"])
    sent = {name.format(tid=tid): value for name, value in fields.items()}
    sent[f"other-{good}"] = "5"          # a perfectly good choice, sent alongside
    browser = visit("treasurer")
    assert browser.post(PAGE, data=sent).status_code == 303 and _nothing(written)
    kind, text = _flash(browser)
    assert kind == "error" and text.startswith("Nothing was saved.") and said in text and "<b>" not in text


def test_a_retired_line_nobody_suggested_cannot_be_chosen(visit, written):
    tid = int(_plain()["transactionid"])
    browser = visit("treasurer")
    browser.post(PAGE, data={f"other-{tid}": str(next(iter(RETIRED_LINES)))})
    assert _nothing(written) and "not one of the committees" in _flash(browser)[1]


def test_a_row_that_has_a_committee_is_never_touched_from_here(visit, written):
    transactions = repo.load_transactions()
    booked = int(transactions[transactions["budget_category"].notna()].iloc[0]["transactionid"])
    open_one = int(_plain()["transactionid"])
    browser = visit("treasurer")
    browser.post(PAGE, data={f"other-{booked}": "5", f"other-{open_one}": "5", "other-99999999": "5"})
    assert [c.transaction_id for c in written["changes"][0][0]] == [open_one]
    assert [label["transaction_id"] for label in written["labels"][0][0]] == [open_one]
    kind, text = _flash(browser)
    assert kind == "warn" and text == "Categorized 1 transaction. Logged 1 for training. 2 rows were no longer uncategorized and were left as stored."


def test_only_stale_rows_saves_nothing_and_says_why(visit, written):
    transactions = repo.load_transactions()
    booked = int(transactions[transactions["budget_category"].notna()].iloc[0]["transactionid"])
    browser = visit("treasurer")
    browser.post(PAGE, data={f"other-{booked}": "5"})
    assert _nothing(written)
    assert _flash(browser) == ("warn", "Nothing was saved. 1 row was no longer uncategorized and was left as stored.")


def test_no_choice_saves_nothing(visit, written):
    tid = int(_plain()["transactionid"])
    browser = visit("treasurer")
    browser.post(PAGE, data={f"pick-{tid}": "", f"other-{tid}": "", f"purpose-{tid}": "Dues", "pick-abc": "5", f"committee-{tid}": "5"})
    assert _nothing(written) and _flash(browser) == ("good", "No committee was chosen, so nothing was saved.")


def test_far_more_fields_than_a_page_holds_is_refused(visit, written):
    fields = {f"other-{n}": "" for n in range(review.MOST_FIELDS + 1)}
    assert visit("treasurer").post(PAGE, data=fields).status_code == 413 and _nothing(written)


@pytest.mark.parametrize("back, lands", [
    ("/transactions/review?view=uncategorized&order=oldest&n=30", "/transactions/review?view=uncategorized&order=oldest&n=30"),
    ("/transactions/review", "/transactions/review?view=uncategorized"),
    ("https://elsewhere.example/transactions/review?x=1", "/transactions/review?view=uncategorized"),
    ("//elsewhere.example/transactions/review?x=1", "/transactions/review?view=uncategorized"),
    ("/transactions/review?next=//elsewhere.example", "/transactions/review?view=uncategorized"),
    ("/transactions?status=needs", "/transactions/review?view=uncategorized"),
    ("", "/transactions/review?view=uncategorized"),
])
def test_a_save_returns_to_this_list_as_it_was_filtered_and_nowhere_else(visit, written, back, lands):
    done = visit("treasurer").post(PAGE, data={"back": back})
    assert done.status_code == 303 and done.headers["location"] == lands


# --- Failures are said -------------------------------------------------------------------


def test_a_failure_to_save_is_said_and_nothing_is_logged(visit, written, monkeypatch):
    monkeypatch.setattr(review.repo, "update_transactions", lambda changes, actor: UpdateResult(error="OperationalError: database is locked"))
    tid = int(_plain()["transactionid"])
    browser = visit("treasurer")
    browser.post(PAGE, data={f"other-{tid}": "5"})
    assert written["labels"] == []
    assert _flash(browser) == ("error", "Could not save those choices: OperationalError: database is locked")


def test_a_training_log_failure_is_said_after_the_save(visit, written, monkeypatch):
    monkeypatch.setattr(review.repo, "record_labels", lambda examples, actor: UpdateResult(error="no such table: labeled_examples"))
    tid = int(_plain()["transactionid"])
    browser = visit("treasurer")
    browser.post(PAGE, data={f"other-{tid}": "5"})
    assert _flash(browser) == ("warn", "Categorized 1 transaction. Saved, but the training log failed: no such table: labeled_examples")


def test_rows_in_a_closed_term_fail_and_the_rest_are_saved_and_logged(visit, written, monkeypatch):
    first, second = [int(r["transactionid"]) for r in _rows() if not r["options"]][:2]
    closed = "Some transactions fall in Fall 2024, which is closed. Reopen the term before editing them."
    monkeypatch.setattr(review.repo, "update_transactions", lambda changes, actor: UpdateResult(updated=1, failed=[first], error=closed))
    browser = visit("treasurer")
    browser.post(PAGE, data={f"other-{first}": "5", f"other-{second}": "5"})
    assert [label["transaction_id"] for label in written["labels"][0][0]] == [second], "only what was booked is logged"
    assert _flash(browser) == ("error", f"{closed} Categorized 1 transaction. Logged 1 for training.")


# --- Really writing ----------------------------------------------------------------------


def test_a_real_booking_leaves_the_queue_and_is_audited_and_logged_once(visit, fresh_sample):
    row = _retired()
    tid, line = int(row["transactionid"]), row["options"][0]
    committee, kept = RETIRED_LINES[line]
    browser = visit("treasurer")
    audit_before, labels_before = len(repo.load_audit(2000)), len(data.backend().fetch_labeled_examples())
    waiting_before = attention.counts(repo.load_transactions())["uncategorized"]

    browser.post(PAGE, data={f"pick-{tid}": str(line)})
    assert _flash(browser) == ("good", "Categorized 1 transaction. Logged 1 for training.")
    assert attention.open_rows({tid}) == {} and attention.counts(repo.load_transactions())["uncategorized"] == waiting_before - 1
    assert data.shown_bookings({tid}) == {tid: (committee, kept)}, "the Transactions list shows it too"
    log = repo.load_audit(2000)
    mine = log[(log["transaction_id"] == tid) & (log["action"] == "update")]
    assert len(log) == audit_before + 2 and set(mine["field"]) == {"budget_category", "purpose"} and set(mine["actor"]) == {"treasurer@example.test"}
    labels = data.backend().fetch_labeled_examples()
    assert len(labels) == labels_before + 1 and labels.iloc[-1]["natural_key"] == f"review:{tid}"

    # Sent again (a second tab, a double press): the row has a committee now, so nothing more is written.
    browser.post(PAGE, data={f"other-{tid}": "5"})
    assert _flash(browser) == ("warn", "Nothing was saved. 1 row was no longer uncategorized and was left as stored.")
    assert len(repo.load_audit(2000)) == audit_before + 2 and len(data.backend().fetch_labeled_examples()) == labels_before + 1
    assert data.shown_bookings({tid}) == {tid: (committee, kept)}
