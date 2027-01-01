"""Help (the runbook): who reads it, its live figures, its sections, and that it links only where a reader can go."""

from __future__ import annotations

import html
import re

import pandas as pd
import pytest

from ais_fmd.data import repositories as repo
from ais_fmd.domain.terms import ordered_semesters
from routes import help as runbook

PAGE = "/assistant/help"


@pytest.fixture(autouse=True)
def _sample_data():
    import data

    data.backend()


def _text(page: str) -> str:
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page)))


def _article(page: str) -> str:
    return page.split('<article class="runbook">')[1].split("</article>")[0]


def _links(page: str) -> list[str]:
    return re.findall(r'<a href="([^"]+)"', _article(page))


# --- Who gets it -------------------------------------------------------------------------


@pytest.mark.parametrize("person", ["member", "treasurer", "president", "admin"])
def test_everyone_but_a_vp_reads_the_runbook(visit, person):
    page = visit(person).get(PAGE)
    assert page.status_code == 200 and "How to operate this system, written for whoever inherits it." in page.text
    assert "The monthly routine" in page.text


def test_a_vp_has_no_help_as_in_streamlit(visit):
    for section in ("", "?section=reference"):
        refused = visit("vp").get(PAGE + section)
        assert refused.status_code == 403 and "Where things live" not in refused.text and "monthly routine" not in refused.text
    assert f'href="{PAGE}"' not in visit("vp").get("/committee").text


# --- Where things stand ------------------------------------------------------------------


def test_the_live_figures_are_read_from_the_data(visit):
    bundle = repo.load_bundle()
    waiting = int((bundle.transactions["budget_category"].isna() | bundle.transactions["purpose"].isna()).sum())
    text = _text(visit("member").get(PAGE).text)
    assert (
        f"Transactions {len(bundle.transactions):,} Terms defined {len(ordered_semesters(bundle.terms))} "
        f"Closed terms {len(repo.locked_semesters())} Awaiting review {waiting:,}"
    ) in text
    latest = repo.load_uploaded_files().iloc[0]
    assert f"Most recent statement imported: {latest['file_name']} ({latest['row_count']} rows) on {latest['uploaded_at']}." in text


def test_with_no_statements_and_a_closed_term_it_says_so(visit, monkeypatch):
    monkeypatch.setattr(runbook.repo, "load_uploaded_files", lambda: pd.DataFrame())
    monkeypatch.setattr(runbook.repo, "locked_semesters", lambda: {"Spring 2025", "Fall 2024"})
    browser = visit("treasurer")
    front = _text(browser.get(PAGE).text)
    assert "No statements imported yet." in front and "Closed terms 2 " in front
    assert "Currently closed: Fall 2024, Spring 2025." in _text(browser.get(PAGE, params={"section": "close"}).text)


def test_an_open_book_says_no_terms_are_closed(visit):
    assert not repo.locked_semesters()
    assert "No terms are closed yet." in visit("member").get(PAGE, params={"section": "close"}).text


# --- The sections ------------------------------------------------------------------------


@pytest.mark.parametrize("section, heading, absent", [
    ("monthly", "The monthly routine", "Closing a term</h2>"),
    ("close", "Closing a term", "The monthly routine"),
    ("problems", "When something breaks", "Where things live"),
    ("reference", "Where things live", "The monthly routine"),
])
def test_each_section_has_its_own_address(visit, section, heading, absent):
    page = visit("member").get(PAGE, params={"section": section}).text
    assert f"<h2>{heading}</h2>" in page and absent not in _article(page)
    current = re.search(r'<a href="([^"]+)"[^>]*aria-current="page">([^<]+)</a>', page.split('id="help-body"')[1])
    assert current.group(1) == (PAGE if section == "monthly" else f"{PAGE}?section={section}")
    assert current.group(2) == runbook.SECTIONS[section]


@pytest.mark.parametrize("asked", ["nonsense", "", "<script>", "REFERENCE"])
def test_a_section_typed_wrong_shows_the_first(visit, asked):
    page = visit("member").get(PAGE, params={"section": asked})
    assert page.status_code == 200 and "<h2>The monthly routine</h2>" in page.text and "<script>" not in _article(page.text)


def test_the_dollar_figures_in_the_troubleshooting_text_reach_the_page(visit):
    # Streamlit once read these as LaTeX and swallowed the section.
    text = _text(visit("member").get(PAGE, params={"section": "problems"}).text)
    assert "imported every transaction as $0.00 without complaint" in text and "Check for $0.00 rows" in text


# --- Links only where the reader can go --------------------------------------------------


def test_a_treasurer_is_linked_to_every_page_the_text_names(visit):
    browser = visit("treasurer")
    assert _links(browser.get(PAGE).text) == ["/transactions/import", "/reconciliation", "/transactions/review", "/alerts"]
    assert _links(browser.get(PAGE, params={"section": "close"}).text) == ["/reconciliation", "/alerts?view=pack", "/treasury"]
    assert _links(browser.get(PAGE, params={"section": "problems"}).text) == ["/alerts/data-quality", "/reconciliation"]


def test_a_member_is_linked_only_to_what_a_member_can_open(visit):
    browser = visit("member")
    front = browser.get(PAGE).text
    assert _links(front) == ["/reconciliation", "/alerts"]
    # The steps are all still there, as words.
    for words in ("Transactions → Import & review", "Transactions → Needs attention", "Alerts & Data Quality → Alerts & Reports"):
        assert words in _text(front)
    close = browser.get(PAGE, params={"section": "close"}).text
    assert _links(close) == ["/reconciliation", "/alerts?view=pack"] and "Treasury → Terms" in _text(close)
    assert _links(browser.get(PAGE, params={"section": "problems"}).text) == ["/reconciliation"]
    for href in set(_links(front) + _links(close)):
        assert browser.get(href).status_code == 200, f"{href} opens for the member it was offered to"


# --- Reference ---------------------------------------------------------------------------


def test_the_reference_names_the_mode_and_the_terms_without_a_path_off_the_project(visit):
    page = visit("member").get(PAGE, params={"section": "reference"}).text
    text = _text(page)
    assert "Current mode Sandbox" in text and "Sandbox database" in text
    shown = re.search(r'Sandbox database</th><td class="wrap" data-label="Where"><span><code>([^<]+)</code>', page).group(1)
    assert not shown.startswith("/") and ".." not in shown and "Users" not in shown
    terms = repo.load_bundle().terms
    for _, term in terms.iterrows():
        assert f"{term['TermID']} {term['Semester']} {term['start_date']} {term['end_date']} open" in text
    assert "web/DEPLOY.md" in text


def test_the_reference_lists_secret_names_and_never_a_value(visit, monkeypatch):
    # The stand-in values are deliberately not shaped like real keys: tests/test_no_secrets.py scans this file too.
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "made-up-service-key-for-this-test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "made-up-model-key-for-this-test")
    page = visit("member").get(PAGE, params={"section": "reference"}).text
    assert "SUPABASE_SERVICE_KEY" in page and "ANTHROPIC_API_KEY" in page
    assert "made-up-service-key-for-this-test" not in page and "made-up-model-key-for-this-test" not in page


def test_a_closed_term_is_marked_in_the_reference(visit, monkeypatch):
    bundle = repo.load_bundle()
    terms = bundle.terms.copy()
    terms.loc[terms.index[0], "locked"] = 1
    monkeypatch.setattr(runbook.repo, "load_bundle", lambda: type(bundle)(**{**bundle.__dict__, "terms": terms}))
    text = _text(visit("member").get(PAGE, params={"section": "reference"}).text)
    first = terms.iloc[0]
    assert f"{first['TermID']} {first['Semester']} {first['start_date']} {first['end_date']} closed" in text
