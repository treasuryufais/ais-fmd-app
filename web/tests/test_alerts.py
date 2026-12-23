"""Alerts & Reports: who gets it, the alerts and where their actions lead, the board pack and its file."""

from __future__ import annotations

import re

import pytest

from ais_fmd.data import repositories as repo
from ais_fmd.domain import alerts as alert_domain
from ais_fmd.domain import report as report_domain
from ais_fmd.domain.terms import default_semester_index, ordered_semesters
from routes import alerts

READERS = ("member", "president", "treasurer", "admin")


@pytest.fixture(autouse=True)
def _sample_data():
    import data

    data.backend()      # the sample database exists before a test reads it directly


def _text(page: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page))


def _usual_semester() -> str:
    bundle = repo.load_bundle()
    return ordered_semesters(bundle.terms)[default_semester_index(bundle.transactions, bundle.terms)]


def _alert(code: str, severity: str = "warning", action: str = "Do the thing.") -> alert_domain.Alert:
    return alert_domain.Alert(code=code, severity=severity, title=f"{code} title", detail=f"{code} detail", action=action)


# --- Who gets it -------------------------------------------------------------------------


@pytest.mark.parametrize("person", READERS)
def test_everyone_but_a_vp_reads_the_alerts(visit, person):
    page = visit(person).get("/alerts")
    assert page.status_code == 200
    assert "What needs attention now, and a printable summary for the board." in page.text
    assert '<a href="/alerts?semester=' in page.text and 'aria-current="page">Alerts</a>' in page.text
    # Data Quality is a treasurer's view; a Member's hub has no switcher at all.
    assert ('href="/alerts/data-quality"' in page.text) == (person != "member")


@pytest.mark.parametrize("route", ["/alerts", "/alerts?view=pack", "/alerts/report", "/alerts/report?inline=1"])
def test_a_vp_is_refused_the_page_and_the_file(visit, route):
    refused = visit("vp").get(route)
    assert refused.status_code == 403
    assert "Summary as it will appear" not in refused.text and "TREASURY REPORT" not in refused.text.upper()


# --- Alerts ------------------------------------------------------------------------------


def test_the_alerts_are_the_domains_for_the_semester_shown(visit):
    semester = _usual_semester()
    expected = repo.evaluate_alerts(semester=semester)
    assert expected, "the sample data raises alerts"
    page = _text(visit("member").get("/alerts").text)
    for alert in expected:
        assert alert.title in page and alert.detail in page
    for label, level in (("Critical", "critical"), ("Warnings", "warning"), ("For information", "info")):
        assert f"{label} {sum(1 for a in expected if a.severity == level)} " in page
    # Another semester has its own.
    other = next(s for s in ordered_semesters(repo.load_bundle().terms) if s != semester)
    theirs = _text(visit("member").get("/alerts", params={"semester": other}).text)
    for alert in repo.evaluate_alerts(semester=other):
        assert alert.title in theirs


def test_an_alerts_action_is_a_link_only_where_the_person_can_follow_it(visit, monkeypatch):
    raised = [_alert("unreconciled", "critical"), _alert("uncategorized_backlog"), _alert("stale_data"),
              _alert("unbudgeted_spend"), _alert("budget_over", "critical"), _alert("large_transactions", "info", action="")]
    monkeypatch.setattr(alerts.repo, "evaluate_alerts", lambda semester=None: raised)

    def links(person: str) -> list[str]:
        return re.findall(r'<a class="golink" href="([^"]+)"', visit(person).get("/alerts").text)

    assert links("treasurer") == ["/reconciliation", "/transactions/review", "/transactions/import", "/treasury"]
    # A Member has neither the Review Queue, the Import view nor Treasury: the hub's own view, or just the words.
    assert links("member") == ["/reconciliation", "/transactions", "/transactions"]
    member = visit("member").get("/alerts").text
    assert member.count('<p class="caption small">→ Do the thing.</p>') == 2      # Treasury, and the alert with no page
    assert '<span class="pill over">critical</span>' in member and '<span class="pill approaching">warning</span>' in member
    assert member.count("→ Do the thing.") + member.count("</span>Do the thing.</a>") == 5   # none for the one with no action


def test_a_quiet_term_says_nothing_needs_attention(visit, monkeypatch):
    monkeypatch.setattr(alerts.repo, "evaluate_alerts", lambda semester=None: [])
    page = visit("treasurer").get("/alerts").text
    assert "Nothing needs attention. Budgets are within limits and the ledger reconciles." in page
    assert "What needs attention</h2>" not in page and 'class="metric-label">Critical' not in page


def test_no_terms_is_an_empty_state_not_an_error(visit, monkeypatch):
    real = repo.load_bundle

    def without_terms():
        bundle = real()
        return type(bundle)(**{**bundle.__dict__, "terms": bundle.terms.iloc[0:0]})

    monkeypatch.setattr(alerts.repo, "load_bundle", without_terms)
    page = visit("treasurer").get("/alerts")
    assert page.status_code == 200 and "No terms defined" in page.text and "Add an academic term first." in page.text
    assert visit("treasurer").get("/alerts/report").status_code == 404


# --- The address -------------------------------------------------------------------------


def test_the_semester_and_the_half_showing_live_in_the_address(visit):
    browser = visit("treasurer")
    pack = browser.get("/alerts", params={"semester": "Spring 2026", "view": "pack"}).text
    assert '<option selected>Spring 2026</option>' in pack
    assert 'aria-current="page">Board pack</a>' in pack and "Summary as it will appear" in pack
    assert '<a href="/alerts?semester=Spring+2026" ' in pack                       # back to Alerts: the default stays out
    assert '<input type="hidden" name="view" form="alerts-pick" value="pack">' in pack   # a new semester keeps the half
    assert 'href="/alerts/report?semester=Spring+2026" download' in pack
    plain = browser.get("/alerts", params={"semester": "Spring 2026"}).text
    assert 'name="view"' not in plain and "Summary as it will appear" not in plain
    for nonsense in ({"view": "everything"}, {"semester": "Winter 1900"}):
        usual = browser.get("/alerts", params=nonsense)
        assert usual.status_code == 200 and f"<option selected>{_usual_semester()}</option>" in usual.text
        assert 'aria-current="page">Alerts</a>' in usual.text


# --- The board pack ----------------------------------------------------------------------


def test_the_board_pack_summary_is_the_reports_own(visit):
    semester = _usual_semester()
    bundle = repo.load_bundle()
    pack = report_domain.build(bundle.transactions, bundle.budgets, bundle.terms, semester, repo.load_statement_balances())
    page = _text(visit("member").get("/alerts", params={"view": "pack"}).text)
    assert pack.narrative and all(line in page for line in pack.narrative)
    assert f"Income ${pack.totals['income']:,.2f} " in page and f"Expenses ${pack.totals['expenses']:,.2f} " in page
    assert f"Net ${pack.totals['net']:,.2f} " in page and f"Outstanding items {len(pack.alerts)} " in page
    assert f"Download {semester} report" in page and "Preview the full report" in page


def test_the_report_downloads_as_a_file_and_previews_in_place(visit):
    browser = visit("member")
    file = browser.get("/alerts/report", params={"semester": "Spring 2026"})
    assert file.status_code == 200 and file.headers["content-type"].startswith("text/html")
    assert file.headers["content-disposition"] == 'attachment; filename="AIS_Spring_2026_report.html"'
    assert "Spring 2026" in file.text and "Budget against actual" in file.text
    shown = browser.get("/alerts/report", params={"semester": "Spring 2026", "inline": "1"})
    assert "content-disposition" not in shown.headers
    assert re.sub(r"Generated [^<]*", "", shown.text) == re.sub(r"Generated [^<]*", "", file.text)
    for answer in (file, shown):
        # A document, not a page of this site: no script, and not framed by anyone else.
        assert answer.headers["content-security-policy"] == "sandbox; frame-ancestors 'self'"
    pack = browser.get("/alerts", params={"semester": "Spring 2026", "view": "pack"}).text
    assert '<iframe title="Spring 2026 report, as it will print" src="/alerts/report?semester=Spring+2026&amp;inline=1" loading="lazy">' in pack
