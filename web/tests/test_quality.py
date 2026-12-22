"""Data Quality: who gets it, the findings, a finding's rows sorted on the server, and the text filter."""

from __future__ import annotations

import html
import re

import pandas as pd
import pytest

import render
from ais_fmd.data import repositories as repo
from ais_fmd.domain import quality as quality_domain
from routes import quality

PAGE, ROWS = "/alerts/data-quality", "/alerts/data-quality/rows"
HX = {"HX-Request": "true", "HX-Current-URL": "http://localhost/alerts/data-quality"}


@pytest.fixture(autouse=True)
def _sample_data():
    import data

    data.backend()


def _text(page: str) -> str:
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page)))


def _with_rows():
    return next(issue for issue in repo.run_quality_checks() if issue.rows is not None and len(issue.rows) > 3)


def _column(fragment: str, label: str) -> list[str]:
    return [cell.strip() for cell in re.findall(rf'<td class="[a-z]+" data-label="{label}">([^<]*)</td>', fragment)]


# --- Who gets it -------------------------------------------------------------------------


@pytest.mark.parametrize("person", ["treasurer", "president", "admin"])
def test_those_who_keep_the_books_read_the_findings(visit, person):
    page = visit(person).get(PAGE)
    assert page.status_code == 200 and "Everything the integrity checks found, worst first." in page.text
    assert f'<a href="{PAGE}" aria-current="page">Data Quality</a>' in page.text


@pytest.mark.parametrize("person", ["member", "vp"])
def test_nobody_else_gets_the_findings_or_their_rows(visit, person):
    code = _with_rows().code
    for route in (PAGE, f"{ROWS}?issue={code}"):
        for headers in ({}, HX):
            refused = visit(person).get(route, headers=headers)
            assert refused.status_code == 403 and "<table" not in refused.text


# --- The findings ------------------------------------------------------------------------


def test_every_finding_is_listed_worst_first_with_its_count(visit):
    issues = repo.run_quality_checks()
    assert issues, "the sample data has findings"
    page = visit("treasurer").get(PAGE).text
    text = _text(page)
    places = [text.index(issue.title) for issue in issues]
    assert places == sorted(places), "in the order the checks rank them"
    for issue in issues:
        assert f"{issue.title} · {issue.count:,} row(s)" in text
    for level in quality.LEVELS:
        assert f"{level.title()} {sum(1 for issue in issues if issue.severity == level)} " in text
    # The rows are not on the page: each finding fetches its own when opened.
    assert "<td" not in page.split("Disputed purpose mappings")[0]
    opened = _with_rows()
    assert f'hx-get="{ROWS}?issue={opened.code}" hx-trigger="toggle from:closest details once"' in page
    assert f"Show affected rows ({min(len(opened.rows), quality.SHOWN)} shown)" in page


def test_a_clean_ledger_says_every_check_passes(visit, monkeypatch):
    monkeypatch.setattr(quality.repo, "run_quality_checks", lambda: [])
    page = visit("treasurer").get(PAGE).text
    assert "Every check passes. Nothing to report." in page and "Findings, worst first" not in page


def test_the_disputed_mappings_table_adds_up(visit):
    report = quality_domain.disputed_mapping_report(repo.load_bundle().transactions)
    text = _text(visit("treasurer").get(PAGE).text)
    for _, row in report.iterrows():
        assert f"{row['Purpose']} {row['Currently mapped to']} {int(row['Transactions']):,} ${row['Total amount']:,.2f}" in text
    assert f"Total {int(report['Transactions'].sum()):,} ${report['Total amount'].sum():,.2f}" in text


# --- A finding's rows --------------------------------------------------------------------


def test_a_findings_rows_come_as_a_table_alone_or_as_a_page(visit):
    issue = _with_rows()
    browser = visit("treasurer")
    fragment = browser.get(ROWS, params={"issue": issue.code}, headers=HX)
    assert fragment.status_code == 200 and "<html" not in fragment.text
    assert fragment.text.split("<tbody>")[1].count("<tr>") == min(len(issue.rows), quality.SHOWN)
    for name in issue.rows.columns:
        assert f">{name}<" in fragment.text
    assert "hx-push-url" not in fragment.text, "inside Data Quality the address stays that page's"
    page = browser.get(ROWS, params={"issue": issue.code})
    assert "<html" in page.text and issue.title in page.text and 'href="/alerts/data-quality"' in page.text
    assert 'hx-push-url="true"' in page.text


def test_a_heading_reorders_the_rows_on_the_server(visit, monkeypatch):
    rows = pd.DataFrame({
        "transactionid": [3, 1, 2, 4],
        "transaction_date": pd.to_datetime(["2026-03-01", "2026-01-15", None, "2026-02-01"]),
        "amount": [-20.0, 1500.5, -3.25, 0.0],
        "details": ["beta", "Alpha", "gamma", None],
    })
    found = quality_domain.Issue(code="made_up", severity="low", title="Made up", detail="For the test.", count=4, rows=rows)
    monkeypatch.setattr(quality.repo, "run_quality_checks", lambda: [found])
    browser = visit("treasurer")

    def got(sort: str | None, label: str) -> list[str]:
        params = {"issue": "made_up", **({"sort": sort} if sort else {})}
        return _column(browser.get(ROWS, params=params, headers=HX).text, label)

    assert got(None, "transactionid") == ["3", "1", "2", "4"]                     # as the check listed them
    assert got("-c2", "amount") == ["$1,500.50", "$0.00", "-$3.25", "-$20.00"]
    assert got("c2", "amount") == ["-$20.00", "-$3.25", "$0.00", "$1,500.50"]
    assert got("c1", "transaction_date") == ["2026-01-15", "2026-02-01", "2026-03-01", ""]   # a blank goes last
    assert got("-c1", "transaction_date") == ["2026-03-01", "2026-02-01", "2026-01-15", ""]
    assert got("c3", "details") == ["Alpha", "beta", "gamma", ""]
    for nonsense in ("c9", "--c1", "amount", "<b>"):
        assert got(nonsense, "transactionid") == ["3", "1", "2", "4"]
    fragment = browser.get(ROWS, params={"issue": "made_up", "sort": "-c2"}, headers=HX).text
    assert 'aria-sort="descending"' in fragment and "issue=made_up&amp;sort=c2" in fragment


def test_a_finding_that_is_gone_is_not_found(visit, monkeypatch):
    browser = visit("treasurer")
    assert browser.get(ROWS, params={"issue": "no_such_check"}).status_code == 404
    assert browser.get(ROWS).status_code == 404
    rowless = quality_domain.Issue(code="rowless", severity="low", title="Rowless", detail="-", count=0, rows=None)
    monkeypatch.setattr(quality.repo, "run_quality_checks", lambda: [rowless])
    assert browser.get(ROWS, params={"issue": "rowless"}).status_code == 404
    assert "Show affected rows" not in browser.get(PAGE).text


# --- The findings' own text --------------------------------------------------------------


def test_the_text_filter_sets_the_domains_light_markup():
    shown = str(render.prose("First -- with `a/file.json` and **weight**.\n\nCards: 12 -> Membership\n\n- one\n- **two** things"))
    assert shown == (
        "<p>First — with <code>a/file.json</code> and <b>weight</b>.</p>"
        "<p>Cards: 12 → Membership</p>"
        "<ul><li>one</li><li><b>two</b> things</li></ul>"
    )
    assert str(render.prose("")) == "" and str(render.prose(None)) == ""


def test_the_text_filter_never_lets_text_become_a_tag():
    shown = str(render.prose('Paid to <script>alert(1)</script> & "Sons" `<b>` **<i>x</i>**'))
    assert "<script" not in shown and "<i>" not in shown
    assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; " in shown
    assert "<code>&lt;b&gt;</code>" in shown and "<b>&lt;i&gt;x&lt;/i&gt;</b>" in shown
