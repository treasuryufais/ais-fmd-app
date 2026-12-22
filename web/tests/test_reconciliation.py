"""Reconciliation: who reads it, that its figures are the domain's, and the table's filters and order."""

from __future__ import annotations

import dataclasses
import html
import re
from decimal import Decimal

import pandas as pd
import pytest

from ais_fmd.data import repositories as repo
from ais_fmd.domain.money import format_currency
from routes import reconciliation

PAGE = "/reconciliation"
HX = {"HX-Request": "true"}


@pytest.fixture(autouse=True)
def _sample_data():
    import data

    data.backend()


def _text(page: str) -> str:
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page)))


def _periods(page: str) -> list[tuple[str, str]]:
    """(account, period) of each row of the table, in the order shown."""
    body = page.split("<tbody>")[1].split("</tbody>")[0]
    return re.findall(r'data-label="Account">([^<]*)</th>\s*<td class="date" data-label="Period">([^<]*)</td>', body)


def _as_shown(result) -> tuple[str, str]:
    return result.account, f"{result.period_start:%Y-%m-%d} → {result.period_end:%Y-%m-%d}"


# --- Who gets it -------------------------------------------------------------------------


@pytest.mark.parametrize("person", ["member", "treasurer", "president", "admin"])
def test_everyone_but_a_vp_reads_the_reconciliation(visit, person):
    page = visit(person).get(PAGE)
    assert page.status_code == 200 and "Periods checked" in page.text and "<tbody>" in page.text


def test_a_vp_is_refused(visit):
    for headers in ({}, HX):
        refused = visit("vp").get(PAGE, headers=headers)
        assert refused.status_code == 403 and "Periods checked" not in refused.text


def test_only_the_president_is_told_the_page_is_read_only(visit):
    notice = "You are signed in as President: this page is read-only for you."
    assert notice in visit("president").get(PAGE).text
    for person in ("member", "treasurer", "admin"):
        assert notice not in visit(person).get(PAGE).text


def test_recording_a_period_is_not_here_yet_and_only_those_who_could_are_told(visit):
    told = "Recording a statement period has not moved to this site yet."
    for person, expected in (("treasurer", True), ("admin", True), ("president", False), ("member", False)):
        page = visit(person).get(PAGE).text
        assert (told in page) is expected
        assert "<form" not in page.split('id="periods"')[1], "nothing on the page submits a period"
    for person in ("treasurer", "member"):
        assert visit(person).post(PAGE, data={"account": "Venmo", "opening_balance": "0"}).status_code == 405


# --- The figures -------------------------------------------------------------------------


def test_the_headline_and_the_problem_periods_are_the_domains(visit):
    results = repo.reconcile_all()
    unbalanced = [result for result in results if not result.balanced]
    assert results and unbalanced, "the sample data has a period that does not reconcile"
    text = _text(visit("treasurer").get(PAGE).text)
    assert f"Periods checked {len(results)} Reconciled {len(results) - len(unbalanced)} Out of balance {len(unbalanced)}" in text
    assert f"Total unexplained {format_currency(sum(abs(result.discrepancy) for result in unbalanced))}" in text
    for result in unbalanced:
        assert f"out of balance {result.account} · {result.period_start:%b %d, %Y} – {result.period_end:%b %d, %Y}" in text
        assert result.explain() in text
        assert (
            f"Opening {format_currency(result.opening_balance)} Transactions {result.transaction_count:,} "
            f"Expected closing {format_currency(result.expected_closing)} Statement says {format_currency(result.closing_balance)}"
        ) in text


def test_every_period_is_listed_in_the_domains_order_with_a_total(visit):
    results = repo.reconcile_all()
    page = visit("treasurer").get(PAGE).text
    assert _periods(page) == [_as_shown(result) for result in results]
    foot = _text(page.split("<tfoot>")[1].split("</tfoot>")[0])
    net = float(sum(result.discrepancy for result in results))
    assert f"Total {len(results)} periods" in foot
    assert f"{sum(result.transaction_count for result in results):,}" in foot
    assert f"{'-' if net < 0 else ''}${abs(net):,.2f}" in foot


def test_when_everything_reconciles_the_page_says_so(visit, monkeypatch):
    balanced = [result for result in repo.reconcile_all() if result.balanced]
    monkeypatch.setattr(reconciliation.repo, "reconcile_all", lambda: balanced)
    page = visit("treasurer").get(PAGE).text
    assert "Every recorded statement period reconciles." in page and "Periods that do not reconcile" not in page


def test_activity_gaps_are_named_up_to_four(visit, monkeypatch):
    results = repo.reconcile_all()
    odd = next(result for result in results if not result.balanced)
    gaps = [(pd.Timestamp(2025, 10, day), pd.Timestamp(2025, 10, day + 3)) for day in (1, 6, 11, 16, 21)]
    monkeypatch.setattr(reconciliation.repo, "reconcile_all", lambda: [dataclasses.replace(odd, date_gaps=gaps)])
    text = _text(visit("treasurer").get(PAGE).text)
    assert "Activity gaps in this period: Oct 01 → Oct 04; Oct 06 → Oct 09; Oct 11 → Oct 14; Oct 16 → Oct 19. A long silence" in text
    assert "Oct 21" not in text


def test_with_no_statement_balances_there_is_nothing_to_check(visit, monkeypatch):
    monkeypatch.setattr(reconciliation.repo, "load_statement_balances", lambda: pd.DataFrame())
    treasurer = visit("treasurer").get(PAGE).text
    assert "No statement balances recorded" in treasurer and "<table" not in treasurer and "Periods checked" not in treasurer
    assert "Once the treasurer records a statement period" in visit("member").get(PAGE).text


# --- The table: filters and order, in the address ----------------------------------------


def test_the_account_and_status_filters_narrow_the_table(visit):
    results = repo.reconcile_all()
    browser = visit("member")
    account = results[0].account
    only = browser.get(PAGE, params={"account": account}).text
    assert _periods(only) == [_as_shown(result) for result in results if result.account == account]
    assert f"of {len(results)} periods" in _text(only)

    out = browser.get(PAGE, params={"status": "out"}).text
    assert _periods(out) == [_as_shown(result) for result in results if not result.balanced]
    ok = browser.get(PAGE, params={"status": "ok"}).text
    assert _periods(ok) == [_as_shown(result) for result in results if result.balanced]

    # The headline is about every period, whatever the table is narrowed to.
    assert f"Periods checked {len(results)} " in _text(out)


def test_filters_that_match_nothing_say_so(visit):
    results = repo.reconcile_all()
    clean = next(account for account in {r.account for r in results} if all(r.balanced for r in results if r.account == account))
    page = visit("treasurer").get(PAGE, params={"account": clean, "status": "out"}).text
    assert "No periods match" in page and "<tbody>" not in page


def test_a_heading_orders_the_table_on_the_server(visit):
    results = repo.reconcile_all()
    browser = visit("treasurer")
    largest = browser.get(PAGE, params={"sort": "-discrepancy"}).text
    worst = max(results, key=lambda result: result.discrepancy)
    assert _periods(largest)[0] == _as_shown(worst)
    assert 'aria-sort="descending"' in largest and 'name="sort" form="rec-pick" value="-discrepancy"' in largest
    newest = browser.get(PAGE, params={"sort": "-start"}).text
    assert [period for _, period in _periods(newest)] == sorted((p for _, p in _periods(newest)), reverse=True)
    busiest = browser.get(PAGE, params={"sort": "-transactions", "account": results[0].account}).text
    counts = [r.transaction_count for r in results if r.account == results[0].account]
    assert re.findall(r'data-label="Transactions">([\d,]+)</td>', busiest.split("<tbody>")[1].split("</tbody>")[0]) == [f"{n:,}" for n in sorted(counts, reverse=True)]


@pytest.mark.parametrize("params", [{"sort": "nonsense"}, {"sort": "--start"}, {"account": "Nowhere Bank"}, {"status": "<b>"}, {"account": "", "status": "", "sort": ""}])
def test_an_address_typed_wrong_falls_back_to_the_whole_table(visit, params):
    results = repo.reconcile_all()
    page = visit("treasurer").get(PAGE, params=params)
    assert page.status_code == 200 and _periods(page.text) == [_as_shown(result) for result in results]
    assert "<b>" not in page.text.split('id="periods"')[1].split("<table")[0]


def test_the_address_htmx_shows_leaves_unset_choices_out(visit):
    browser = visit("treasurer")
    swapped = browser.get(PAGE, params={"account": "", "status": "out", "sort": ""}, headers=HX)
    assert swapped.headers["HX-Push-Url"] == "/reconciliation?status=out"
    assert browser.get(PAGE, params={"account": "", "status": ""}, headers=HX).headers["HX-Push-Url"] == "/reconciliation"
    assert "HX-Push-Url" not in browser.get(PAGE, params={"status": "out"}).headers
    heading = re.search(r'<a class="sort" href="([^"]+)"[^>]*>Opening', browser.get(PAGE, params={"status": "ok"}).text)
    assert html.unescape(heading.group(1)) == "/reconciliation?status=ok&sort=-opening"


def test_a_short_period_reads_as_short(visit, monkeypatch):
    odd = next(result for result in repo.reconcile_all() if not result.balanced)
    short = dataclasses.replace(odd, discrepancy=Decimal("-40.00"), expected_closing=odd.closing_balance - Decimal("40.00"))
    monkeypatch.setattr(reconciliation.repo, "reconcile_all", lambda: [short])
    page = visit("treasurer").get(PAGE).text
    assert '<span class="pill over">short</span>' in page and 'class="num bad" data-label="Discrepancy">-$40.00<' in page
    assert "$40.00 less than the bank reports" in _text(page)
