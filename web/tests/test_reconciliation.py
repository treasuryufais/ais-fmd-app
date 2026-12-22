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


def test_only_those_who_may_record_a_period_are_shown_the_form(visit):
    for person, expected in (("treasurer", True), ("admin", True), ("president", False), ("member", False)):
        page = visit(person).get(PAGE).text
        assert ('<form method="post" action="/reconciliation#record"' in page) is expected
        assert ("Record a statement period" in page) is expected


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


# --- Recording a statement period ---------------------------------------------------------

GOOD = {"account": "Venmo", "period_start": "2031-03-01", "period_end": "2031-03-31", "opening_balance": "1,250.50", "closing_balance": "$1,250.50"}


@pytest.fixture
def recorded(monkeypatch):
    """Stands in for the write: what would have been recorded, and by whom."""
    from ais_fmd.data.backend import UpdateResult

    calls = []

    def record(balance, actor):
        calls.append((balance, actor))
        return UpdateResult(updated=1)

    monkeypatch.setattr(reconciliation.repo, "record_statement_balance", record)
    return calls


@pytest.fixture
def fresh_sample():
    """For the tests that really write: the sample data is put back afterwards."""
    yield
    import data

    data.reseed()


@pytest.mark.parametrize("person, why", [
    ("member", "Treasurer"),
    ("president", "Read-only access."),
    ("vp", ""),
])
def test_nobody_but_a_writer_can_record_a_period(visit, recorded, person, why):
    refused = visit(person).post(PAGE, data=GOOD)
    assert refused.status_code == 403 and why in refused.text
    assert recorded == [], "the refusal comes before anything is written"


def test_a_post_from_another_site_is_refused(visit, recorded):
    browser = visit("treasurer")
    for headers in ({"Origin": "https://elsewhere.example"}, {"Sec-Fetch-Site": "cross-site"}):
        assert browser.post(PAGE, data=GOOD, headers=headers).status_code == 403
    assert recorded == []
    assert browser.post(PAGE, data=GOOD, headers={"Origin": "http://localhost", "Sec-Fetch-Site": "same-origin"}).status_code == 303
    assert len(recorded) == 1


def test_a_good_period_is_recorded_as_typed_under_the_writers_name(visit, recorded):
    done = visit("treasurer").post(PAGE, data=GOOD)
    assert done.status_code == 303 and done.headers["location"] == "/reconciliation#main"
    assert recorded == [({
        "account": "Venmo", "period_start": "2031-03-01", "period_end": "2031-03-31",
        "opening_balance": 1250.5, "closing_balance": 1250.5, "source_file": None,
    }, "treasurer@example.test")]


def test_the_result_is_said_once_on_the_page_that_follows(visit, recorded):
    browser = visit("treasurer")
    browser.post(PAGE, data=GOOD)
    after = browser.get(PAGE).text
    said = "Venmo reconciles for Mar 01 – Mar 31, 2031: 0 transactions totalling $0.00 take $1,250.50 to $1,250.50."
    assert f'<p class="notice good flash" role="status">{said}</p>' in html.unescape(after)
    assert "flash" not in browser.get(PAGE).text, "a reload does not say it again"


def test_a_period_that_does_not_balance_is_recorded_and_the_gap_is_said(visit, recorded):
    browser = visit("admin")
    assert browser.post(PAGE, data={**GOOD, "closing_balance": "1300.50"}).status_code == 303
    assert len(recorded) == 1 and recorded[0][1] == "treasurer"
    after = html.unescape(browser.get(PAGE).text)
    assert '<p class="notice warn flash" role="status">Venmo does not reconcile. The ledger accounts for $50.00 less than the bank reports.' in after


def test_a_message_waiting_is_not_spent_on_a_part_of_a_page(visit, recorded):
    browser = visit("treasurer")
    browser.post(PAGE, data=GOOD)
    assert "flash" not in browser.get(PAGE, params={"status": "out"}, headers=HX).text
    assert "Venmo reconciles for" in browser.get(PAGE).text


@pytest.mark.parametrize("change, field, message", [
    ({"account": "Chase"}, "account", "Choose one of the accounts listed."),
    ({"period_start": ""}, "period_start", "Give the period's start as a date."),
    ({"period_end": "31/03/2031"}, "period_end", "Give the period's end as a date."),
    ({"period_end": "2031-03-01"}, "period_end", "Period end must be after the period start."),
    ({"period_end": "2031-02-01"}, "period_end", "Period end must be after the period start."),
    ({"opening_balance": ""}, "opening_balance", "Give the opening balance in dollars and cents, like 1,234.56."),
    ({"opening_balance": "about 300"}, "opening_balance", "Give the opening balance"),
    ({"closing_balance": "12.345"}, "closing_balance", "Give the closing balance"),
    ({"closing_balance": "NaN"}, "closing_balance", "Give the closing balance"),
    ({"closing_balance": "1e12"}, "closing_balance", "Give the closing balance"),
    ({"closing_balance": "Infinity"}, "closing_balance", "Give the closing balance"),
])
def test_a_field_typed_wrong_records_nothing_and_says_which(visit, recorded, change, field, message):
    typed = {**GOOD, **change}
    page = visit("treasurer").post(PAGE, data=typed)
    assert page.status_code == 422 and recorded == []
    assert "Nothing was recorded." in page.text
    assert f'id="err-{field}">{message}' in html.unescape(page.text)
    assert page.text.count('class="fielderr"') == 1, "only the field that is wrong is marked"
    # What was typed comes back, so one slip does not cost the other four fields.
    for name in ("period_start", "period_end", "opening_balance", "closing_balance"):
        assert f'name="{name}" value="{html.escape(typed[name])}"' in page.text


def test_an_empty_form_marks_every_field_it_needs(visit, recorded):
    page = visit("treasurer").post(PAGE, data={})
    assert page.status_code == 422 and recorded == []
    assert page.text.count('class="fielderr"') == 5


def test_markup_typed_into_a_field_comes_back_as_text(visit, recorded):
    page = visit("treasurer").post(PAGE, data={**GOOD, "opening_balance": '"><script>alert(1)</script>'})
    assert page.status_code == 422 and "<script>alert(1)</script>" not in page.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page.text


def test_a_failure_to_save_is_said_and_nothing_is_claimed(visit, monkeypatch):
    from ais_fmd.data.backend import UpdateResult

    monkeypatch.setattr(reconciliation.repo, "record_statement_balance", lambda balance, actor: UpdateResult(error="OperationalError: database is locked"))
    browser = visit("treasurer")
    page = browser.post(PAGE, data=GOOD)
    assert page.status_code == 502
    assert "Could not record the period" in page.text and "database is locked" in page.text
    assert 'name="opening_balance" value="1,250.50"' in page.text
    assert "flash" not in browser.get(PAGE).text


@pytest.mark.parametrize("typed, value", [
    ("300", "300"), ("300.5", "300.5"), ("$1,234.56", "1234.56"), (" -40.00 ", "-40.00"), ("0", "0"), ("1 000.25", "1000.25"),
])
def test_a_balance_is_read_as_it_is_written_on_a_statement(typed, value):
    assert reconciliation._amount(typed) == Decimal(value)


@pytest.mark.parametrize("typed", ["", "  ", "abc", "12.345", "1.2.3", "NaN", "inf", "-Infinity", "1e9", "100000000", "$", "--5"])
def test_what_is_not_a_balance_is_not_taken_for_one(typed):
    assert reconciliation._amount(typed) is None


def test_recording_really_adds_the_period_and_the_same_dates_again_correct_it(visit, fresh_sample):
    before = len(repo.reconcile_all())
    browser = visit("treasurer")
    assert browser.post(PAGE, data={**GOOD, "closing_balance": "1,300.50"}).status_code == 303
    results = repo.reconcile_all()
    mine = [r for r in results if r.account == "Venmo" and f"{r.period_start:%Y-%m-%d}" == "2031-03-01"]
    assert len(results) == before + 1 and len(mine) == 1
    assert not mine[0].balanced and mine[0].discrepancy == Decimal("-50.00")
    page = browser.get(PAGE).text
    assert f"Periods checked {before + 1} " in _text(page) and ("Venmo", "2031-03-01 → 2031-03-31") in _periods(page)

    # The closing balance was typed wrong: the same account and dates again replace it.
    assert browser.post(PAGE, data=GOOD).status_code == 303
    results = repo.reconcile_all()
    mine = [r for r in results if r.account == "Venmo" and f"{r.period_start:%Y-%m-%d}" == "2031-03-01"]
    assert len(results) == before + 1 and len(mine) == 1 and mine[0].balanced


def test_the_first_period_can_be_recorded_from_the_empty_page(visit, monkeypatch, recorded):
    monkeypatch.setattr(reconciliation.repo, "load_statement_balances", lambda: pd.DataFrame())
    browser = visit("treasurer")
    empty = browser.get(PAGE).text
    assert "No statement balances recorded" in empty and "Add a statement period below" in empty
    assert '<form method="post" action="/reconciliation#record"' in empty
    assert browser.post(PAGE, data=GOOD).status_code == 303 and len(recorded) == 1
    wrong = browser.post(PAGE, data={**GOOD, "period_end": "x"})
    assert wrong.status_code == 422 and "No statement balances recorded" in wrong.text and 'id="err-period_end"' in wrong.text
