"""Audit Log: who reads it, that it lists what the data layer recorded, and the table's filters, order and pages."""

from __future__ import annotations

import html
import re

import pandas as pd
import pytest

from ais_fmd.data import repositories as repo
from routes import audit

PAGE = "/settings/audit"
HX = {"HX-Request": "true"}


@pytest.fixture(autouse=True)
def _sample_data():
    import data

    data.backend()


def _text(page: str) -> str:
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page)))


def _cells(page: str, label: str) -> list[str]:
    body = page.split("<tbody>")[1].split("</tbody>")[0]
    return [html.unescape(re.sub(r"<[^>]+>", "", cell)).strip() for cell in re.findall(rf'data-label="{label}">(.*?)</td>', body, re.S)]


def _log(rows: list[dict]) -> pd.DataFrame:
    columns = ["audit_id", "transaction_id", "action", "field", "old_value", "new_value", "actor", "changed_at"]
    return pd.DataFrame(rows, columns=columns)


@pytest.fixture
def made_up(monkeypatch):
    """A small log with two actors, three actions, and blanks where the real one has them."""
    rows = [
        {"audit_id": 6, "transaction_id": None, "action": "budget", "field": "FA26/committee 5", "old_value": "100", "new_value": "250", "actor": "tre@example.org", "changed_at": "2026-12-05 10:00:00"},
        {"audit_id": 5, "transaction_id": 412.0, "action": "update", "field": "purpose", "old_value": "Food & Drink", "new_value": "<b>Social</b>", "actor": "tre@example.org", "changed_at": "2026-12-04T09:30:00.123456+00:00"},
        {"audit_id": 4, "transaction_id": 41.0, "action": "update", "field": "budget_category", "old_value": None, "new_value": "5", "actor": "vp@example.org", "changed_at": "2026-12-03 09:00:00"},
        {"audit_id": 3, "transaction_id": 7.0, "action": "insert", "field": None, "old_value": None, "new_value": "2026-12-01 -20.00 PUBLIX", "actor": "tre@example.org", "changed_at": "2026-12-02 08:00:00"},
        {"audit_id": 2, "transaction_id": 124.0, "action": "insert", "field": None, "old_value": None, "new_value": "2026-11-30 50.00 VENMO", "actor": "tre@example.org", "changed_at": "2026-12-01 08:00:00"},
        {"audit_id": 1, "transaction_id": 9.0, "action": "insert", "field": None, "old_value": None, "new_value": "x", "actor": "vp@example.org", "changed_at": "not a time"},
    ]
    monkeypatch.setattr(audit.repo, "load_audit", lambda limit=500: _log(rows))
    return rows


# --- Who gets it -------------------------------------------------------------------------


@pytest.mark.parametrize("person", ["treasurer", "president", "admin"])
def test_those_who_keep_the_books_read_the_log(visit, person):
    page = visit(person).get(PAGE)
    assert page.status_code == 200 and "Who changed what, and when." in page.text and "<tbody>" in page.text


@pytest.mark.parametrize("person", ["member", "vp"])
def test_nobody_else_reads_the_log(visit, person, made_up):
    for headers in ({}, HX):
        refused = visit(person).get(PAGE, headers=headers)
        assert refused.status_code == 403
        assert "example.org" not in refused.text and "<table" not in refused.text


def test_nothing_on_the_page_can_change_the_log(visit):
    main = visit("treasurer").get(PAGE).text.split("<main")[1].split("</main>")[0]
    assert 'method="post"' not in main.lower() and "hx-post" not in main and "hx-delete" not in main
    assert visit("treasurer").post(PAGE, data={"action": "insert"}).status_code == 405


# --- What it lists -----------------------------------------------------------------------


def test_the_sample_log_is_listed_newest_first_with_its_counts(visit):
    log = repo.load_audit(audit.LOADED)
    page = visit("treasurer").get(PAGE).text
    text = _text(page)
    assert f"Entries {len(log):,} Actors {log['actor'].nunique():,} Edits {int((log['action'] == 'update').sum()):,} Imports {int((log['action'] == 'insert').sum()):,}" in text
    assert f"{len(log):,} of {len(log):,} entries." in text
    first = log.head(audit.PAGE_SIZE)
    assert _cells(page, "Actor") == first["actor"].tolist()
    assert _cells(page, "Action") == first["action"].tolist()
    assert _cells(page, "Txn") == ["" if pd.isna(txn) else str(int(txn)) for txn in first["transaction_id"]]
    assert _cells(page, "When") == first["changed_at"].tolist(), "the sample stores the moment as it is shown"


def test_blanks_times_and_markup_are_shown_safely(visit, made_up):
    page = visit("treasurer").get(PAGE).text
    assert _cells(page, "When") == ["2026-12-05 10:00:00", "2026-12-04 09:30:00", "2026-12-03 09:00:00", "2026-12-02 08:00:00", "2026-12-01 08:00:00", "not a time"]
    assert _cells(page, "Txn") == ["", "412", "41", "7", "124", "9"]
    assert _cells(page, "Field")[3] == "" and _cells(page, "From")[2] == ""
    assert "&lt;b&gt;Social&lt;/b&gt;" in page and "<b>Social</b>" not in page
    assert "Food &amp; Drink" in page
    assert "Entries 6 Actors 2 Edits 2 Imports 3" in _text(page)


def test_an_empty_log_says_so(visit, monkeypatch):
    monkeypatch.setattr(audit.repo, "load_audit", lambda limit=500: _log([]))
    page = visit("treasurer").get(PAGE).text
    assert "No audit entries yet" in page and "<table" not in page and "Entries" not in _text(page).split("No audit entries yet")[1]


def test_a_full_load_says_older_entries_are_not_listed(visit, monkeypatch, made_up):
    assert "older entries are kept but not listed here" not in visit("treasurer").get(PAGE).text
    monkeypatch.setattr(audit, "LOADED", len(made_up))
    assert "These are the newest 6; older entries are kept but not listed here." in _text(visit("treasurer").get(PAGE).text)


# --- Filters, order and pages, in the address --------------------------------------------


def test_the_filters_narrow_the_table_and_the_counts_stay_whole(visit, made_up):
    browser = visit("treasurer")
    inserts = browser.get(PAGE, params={"action": "insert"}).text
    assert _cells(inserts, "Txn") == ["7", "124", "9"] and "3 of 6 entries." in inserts
    assert "Entries 6 " in _text(inserts)

    token = audit._token("vp@example.org")
    theirs = browser.get(PAGE, params={"actor": token}).text
    assert _cells(theirs, "Txn") == ["41", "9"] and set(_cells(theirs, "Actor")) == {"vp@example.org"}
    assert f'<option value="{token}" selected>vp@example.org</option>' in theirs

    both = browser.get(PAGE, params={"actor": token, "action": "update"}).text
    assert _cells(both, "Txn") == ["41"]

    assert _cells(browser.get(PAGE, params={"txn": "41"}).text, "Txn") == ["412", "41"]
    assert _cells(browser.get(PAGE, params={"txn": " 12 "}).text, "Txn") == ["412", "124"]
    nothing = browser.get(PAGE, params={"txn": "999"}).text
    assert "No entries match" in nothing and "0 of 6 entries." in nothing and "<tbody>" not in nothing


def test_an_actor_is_never_named_in_an_address(visit, made_up):
    browser = visit("treasurer")
    page = browser.get(PAGE, params={"actor": audit._token("tre@example.org"), "sort": "action"}).text
    addresses = re.findall(r'(?:href|hx-get)="([^"]+)"', page)
    assert any("/settings/audit?" in address for address in addresses)
    assert not any("example.org" in address or "%40" in address for address in addresses)
    # The address itself is not a way in: an email there is not a filter.
    by_email = browser.get(PAGE, params={"actor": "vp@example.org"}).text
    assert "6 of 6 entries." in by_email


def test_a_heading_orders_the_table_on_the_server(visit, made_up):
    browser = visit("treasurer")
    assert _cells(browser.get(PAGE, params={"sort": "txn"}).text, "Txn") == ["7", "9", "41", "124", "412", ""]
    assert _cells(browser.get(PAGE, params={"sort": "-txn"}).text, "Txn") == ["412", "124", "41", "9", "7", ""]
    oldest = browser.get(PAGE, params={"sort": "when"}).text
    assert _cells(oldest, "When") == ["2026-12-01 08:00:00", "2026-12-02 08:00:00", "2026-12-03 09:00:00", "2026-12-04 09:30:00", "2026-12-05 10:00:00", "not a time"]
    assert 'aria-sort="ascending"' in oldest and 'name="sort" form="audit-pick" value="when"' in oldest
    assert _cells(browser.get(PAGE, params={"sort": "field"}).text, "Field")[:3] == ["budget_category", "FA26/committee 5", "purpose"]


@pytest.mark.parametrize("params", [{"sort": "nonsense"}, {"action": "drop table"}, {"actor": "zzzz"}, {"txn": "abc"}, {"page": "-3"}, {"page": "99"}, {"page": "x"}])
def test_an_address_typed_wrong_never_fails(visit, made_up, params):
    page = visit("treasurer").get(PAGE, params=params)
    assert page.status_code == 200 and len(_cells(page.text, "Txn")) == 6


def test_the_log_comes_a_page_at_a_time(visit, monkeypatch):
    rows = [
        {"audit_id": n, "transaction_id": float(n), "action": "insert", "field": None, "old_value": None, "new_value": "x", "actor": "tre@example.org", "changed_at": f"2026-12-01 08:{n // 60:02d}:{n % 60:02d}"}
        for n in range(250, 0, -1)
    ]
    monkeypatch.setattr(audit.repo, "load_audit", lambda limit=500: _log(rows))
    browser = visit("treasurer")
    first = browser.get(PAGE).text
    assert _cells(first, "Txn") == [str(n) for n in range(250, 150, -1)]
    assert "Page 1 of 3 (showing 100 at a time)" in first and 'href="/settings/audit?page=2"' in first
    assert '<span class="btn" aria-disabled="true">Previous</span>' in first
    last = browser.get(PAGE, params={"page": "3", "sort": "txn"}).text
    assert _cells(last, "Txn") == [str(n) for n in range(201, 251)]
    assert 'href="/settings/audit?sort=txn&amp;page=2"' in last and '<span class="btn" aria-disabled="true">Next</span>' in last
    # A new order starts again from the first page; past the end is the last page.
    assert 'href="/settings/audit?sort=-when"' in last
    assert _cells(browser.get(PAGE, params={"page": "40"}).text, "Txn") == [str(n) for n in range(50, 0, -1)]
    # A filter that leaves one page has no pager.
    assert "Page 1 of" not in browser.get(PAGE, params={"txn": "25"}).text


def test_the_address_htmx_shows_leaves_unset_choices_out(visit, made_up):
    browser = visit("treasurer")
    swapped = browser.get(PAGE, params={"action": "update", "actor": "", "txn": "", "sort": ""}, headers=HX)
    assert swapped.headers["HX-Push-Url"] == "/settings/audit?action=update"
    assert browser.get(PAGE, params={"action": "", "actor": "", "txn": ""}, headers=HX).headers["HX-Push-Url"] == "/settings/audit"
    assert "HX-Push-Url" not in browser.get(PAGE, params={"action": "update"}).headers
