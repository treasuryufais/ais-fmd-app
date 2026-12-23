"""Dues: who gets it, what each role is shown, the tables' order, and the roster and price paths."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

import pandas as pd
import pytest

from ais_fmd.domain import dues as dues_domain
from ais_fmd.domain import dues_checks
from ais_fmd.domain import roster as roster_domain
from routes import dues

SEMESTER = "Fall 2026"


def _region(page: str, element_id: str) -> str:
    start = page.index(f'id="{element_id}"')
    return page[start:page.index("</table>", start)]


def _payers(page: str) -> list[str]:
    return re.findall(r'<th scope="row">([^<]+)</th>', _region(page, "payers").split("<tfoot>")[0])


def _money(text: str) -> list[float]:
    return [float(m.replace(",", "")) for m in re.findall(r"\$([\d,]+\.\d\d)", text)]


@pytest.fixture
def with_roster(monkeypatch):
    """Fall 2026 has a roster: everyone who paid but two, and three who have not."""

    def stored(term_id=None):
        import data
        from ais_fmd.data import repositories as repo

        data.backend()
        bundle = repo.load_bundle()
        paid = list(dues_domain.payer_roster(bundle.transactions, bundle.terms, SEMESTER)["Payer"])
        names = paid[:-2] + ["Marcus Bell", "Lena Fischer", "Tomas Rivera"]
        members = [roster_domain.member_from_name(name) for name in names]
        return pd.DataFrame([
            {"full_name": m.full_name, "match_key": m.match_key, "alt_keys": ",".join(m.alt_keys),
             "preferred_name": m.preferred_name, "claims_paid": 0, "email": "", "ufid": ""}
            for m in members
        ])

    monkeypatch.setattr(dues.repo, "load_members", stored)


@pytest.fixture
def with_prices(monkeypatch):
    """$50 through Aug 19, then $65, and anything after Aug 31 is worth a look."""
    prices = dues_checks.DuesPrices(Decimal("50"), Decimal("65"), date(2026, 8, 19), date(2026, 8, 31))
    monkeypatch.setattr(dues_checks, "prices_for", lambda terms, semester: prices)


# --- Who gets the page -------------------------------------------------------------------


@pytest.mark.parametrize("person", ["member", "president", "treasurer", "admin"])
def test_dues_opens_for_everyone_but_a_vp(visit, person):
    page = visit(person).get("/dues")
    assert page.status_code == 200
    assert "<h1>Dues</h1>" in page.text and "Collected" in page.text
    assert "Who has paid" in page.text and "Across semesters" in page.text and "Payment amounts" in page.text
    assert len(_payers(page.text)) >= 5


def test_a_vp_is_refused_and_shown_nobody(visit):
    browser = visit("vp")
    for query in ({}, {"semester": SEMESTER}, {"payers": "payer"}):
        answer = browser.get("/dues", params=query)
        assert answer.status_code == 403
        assert "Who has paid" not in answer.text and "Collected" not in answer.text and "<table" not in answer.text


def test_nobody_signed_in_is_sent_to_sign_in(gated):
    answer = gated.get("/dues")
    assert answer.status_code == 303 and answer.headers["location"].startswith("/login")


def test_signed_in_through_the_gate(signed_in):
    assert signed_in("member").get("/dues").status_code == 200
    assert signed_in("vp").get("/dues").status_code == 403


def test_only_those_with_the_roster_view_are_pointed_at_it(visit):
    for person in ("treasurer", "president", "admin"):
        page = visit(person).get("/dues").text
        assert 'href="/dues/roster?semester=Fall+2026"' in page and "Upload roster" in page
    member = visit("member").get("/dues").text
    assert "/dues/roster" not in member and "Upload roster" not in member


def test_the_view_switcher_shows_what_each_person_has(visit):
    assert '<a href="/dues" aria-current="page">Dues</a>' in visit("treasurer").get("/dues").text
    assert 'class="subtabs"' not in visit("member").get("/dues").text


# --- The figures --------------------------------------------------------------------------


def test_the_page_agrees_with_the_domain(visit):
    import data
    from ais_fmd.data import repositories as repo

    page = visit("treasurer").get("/dues").text
    data.backend()
    bundle = repo.load_bundle()
    summary = dues_domain.summarize(bundle.transactions, bundle.terms, SEMESTER)
    assert f"${summary.total_collected:,.2f}" in page
    assert f'<span class="metric-value">{summary.unique_payers:,}</span>' in page
    roster = dues_domain.payer_roster(bundle.transactions, bundle.terms, SEMESTER)
    assert _payers(page) == list(roster["Payer"])            # the domain's order: most paid first


def test_the_tables_add_up(visit):
    page = visit("treasurer").get("/dues").text
    body, foot = _region(page, "payers").split("<tfoot>")
    paid = _money(body)
    assert len(paid) == len(_payers(page)) and sum(paid) == pytest.approx(_money(foot)[0])
    rates = page[page.index('id="rates-title"'):page.index('id="payers-title"')]
    counts = [int(n) for n in re.findall(r'data-label="Payments">([\d,]+)<', rates)]
    assert sum(counts[:-1]) == counts[-1] and len(counts) >= 2


def test_without_a_roster_the_page_says_what_is_missing(visit):
    page = visit("treasurer").get("/dues").text
    assert "Members paid" in page and "No roster to compare against" in page
    assert "Needs the Fall 2026 roster" in page and "<progress" not in page


def test_with_a_roster_it_counts_who_has_paid(visit, with_roster):
    page = visit("treasurer").get("/dues").text
    paid, expected = re.search(r'<span class="metric-value">(\d+) of (\d+)</span>', page).groups()
    assert int(expected) == int(paid) + 3
    assert "3 not paid yet" in page and "not on the roster" in page
    assert "See who hasn't paid" in page and "Upload roster" not in page
    rate = re.search(r'<span class="metric-value">(\d+)%</span>', page).group(1)
    assert int(rate) == round(int(paid) / int(expected) * 100)
    assert "<progress" in page
    # A Member reads the same counts and still gets no way into the roster.
    member = visit("member").get("/dues").text
    assert f"{paid} of {expected}" in member and "/dues/roster" not in member


def test_without_prices_there_is_nothing_to_check_against(visit):
    page = visit("treasurer").get("/dues").text
    assert "No price dates set for Fall 2026" in page and 'id="checks"' not in page


def test_with_prices_each_payment_is_checked(visit, with_prices):
    page = visit("treasurer").get("/dues").text
    assert "$50.00 through Aug 19, then $65.00, late after Aug 31." in page
    table = _region(page, "checks")
    rows = re.findall(r"<tr>(.*?)</tr>", table.split("<tfoot>")[0], re.S)[1:]
    count = int(re.search(r'<span class="pill over">(\d+)</span>', page).group(1))
    assert count == len(rows) > 0
    assert all("Late in the term" in row or "Underpaid" in row or "Covers" in row or "early" in row for row in rows)
    matching = int(re.search(r"(\d+) of (\d+) payments match", page).group(1))
    total = int(re.search(r"(\d+) of (\d+) payments match", page).group(2))
    assert matching + count == total
    amounts, foot = table.split("<tfoot>")
    assert sum(_money(amounts)) == pytest.approx(_money(foot)[0])


def test_checks_can_be_put_in_another_order(visit, with_prices):
    browser = visit("treasurer")
    by_payer = _region(browser.get("/dues", params={"checks": "payer"}).text, "checks")
    names = re.findall(r'data-label="Payer">([^<]*)<', by_payer)
    assert names == sorted(names, key=str.casefold) and len(set(names)) > 1
    assert 'aria-sort="ascending"' in by_payer
    # Detail is prose: not something to sort by.
    assert "checks=detail" not in by_payer and "checks=-detail" not in by_payer


# --- The address --------------------------------------------------------------------------


def test_who_has_paid_can_be_put_in_another_order(visit):
    browser = visit("treasurer")
    given = _payers(browser.get("/dues").text)
    by_name = browser.get("/dues", params={"payers": "payer"}).text
    assert _payers(by_name) == sorted(given, key=str.casefold) != given
    assert _payers(browser.get("/dues", params={"payers": "-payer"}).text) == sorted(given, key=str.casefold, reverse=True)
    table = _region(by_name, "payers")
    assert 'aria-sort="ascending"' in table and 'href="/dues?semester=Fall+2026&amp;payers=-payer"' in table
    # The other headings keep the semester and start a new order.
    assert 'href="/dues?semester=Fall+2026&amp;payers=-paid"' in table


def test_each_table_keeps_the_others_order(visit, with_prices):
    page = visit("treasurer").get("/dues", params={"payers": "payer", "checks": "-amount"}).text
    assert "payers=payer&amp;checks=amount" in _region(page, "checks")
    assert "payers=-payer&amp;checks=-amount" in _region(page, "payers")


def test_another_semester_and_a_nonsense_one(visit):
    browser = visit("treasurer")
    spring = browser.get("/dues", params={"semester": "Spring 2026"}).text
    assert "<option selected>Spring 2026</option>" in spring and 'aria-current="true"' in spring
    assert _payers(spring) and "semester=Spring+2026" in _region(spring, "payers")
    fallback = browser.get("/dues", params={"semester": "Winter 1999", "payers": "'; drop", "checks": "<b>"})
    assert fallback.status_code == 200 and "<option selected>Fall 2026</option>" in fallback.text
    assert "drop" not in fallback.text and "<b>" not in _region(fallback.text, "payers")


def test_the_name_search_never_leaves_the_page(visit):
    browser = visit("treasurer")
    page = browser.get("/dues").text
    box = re.search(r'<input[^>]*id="payer-search"[^>]*>', page).group(0)
    assert "name=" not in box and "hx-" not in box          # nothing to send, nowhere to send it
    assert _payers(browser.get("/dues", params={"q": "zzzz"}).text) == _payers(page)


# --- Edges --------------------------------------------------------------------------------


def test_a_term_with_no_dues_says_so_and_stops(visit, monkeypatch):
    monkeypatch.setattr(dues.dues_domain, "summarize",
                        lambda transactions, terms, semester: dues_domain.DuesSummary(semester, 0.0, 0, 0, {}, None, None))
    page = visit("treasurer").get("/dues").text
    assert "No dues payments found in Fall 2026" in page and "<option selected>Fall 2026</option>" in page
    assert "Who has paid" not in page and "Across semesters" not in page


def test_no_terms_yet_says_so(visit, monkeypatch):
    monkeypatch.setattr(dues, "ordered_semesters", lambda terms: [])
    page = visit("treasurer").get("/dues")
    assert page.status_code == 200 and "No terms defined" in page.text and "<select" not in page.text.split("<main")[1]


def test_no_names_recovered_says_so(visit, monkeypatch):
    monkeypatch.setattr(dues.dues_domain, "payer_roster",
                        lambda transactions, terms, semester: pd.DataFrame(columns=["Payer", "Paid", "Payments", "First payment"]))
    page = visit("treasurer").get("/dues").text
    assert "No payer names could be recovered" in page and 'id="payer-search"' not in page


def test_the_semesters_chart_is_drawn_both_ways(visit):
    page = visit("treasurer").get("/dues").text
    assert re.findall(r'data-mode="(\w+)"', page) == ["light", "dark"]
    assert 'src="https://cdn.plot.ly/plotly-' in page
