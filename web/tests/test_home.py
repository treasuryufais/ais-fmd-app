"""Home: who gets it, what each role is shown, and the one Semester picker that sets every number."""

from __future__ import annotations

import dataclasses
import html
import json
import re
from datetime import datetime

import pandas as pd
import plotly.graph_objects as go
import pytest

import charts as draw
from ais_fmd.config.categories import committee_name
from routes import home


@pytest.fixture(autouse=True)
def _in_term(monkeypatch):
    """
    Once a term's last day has passed, Needs you leads with the next semester's budgets. These tests are
    about the rest of the page, so the term is held as still running; the tests of that row say otherwise.
    """
    monkeypatch.setattr(home, "_between_terms", lambda terms, semester: False)


def _todo(page: str) -> str:
    """The Needs you / Worth knowing card."""
    return re.search(r'<section class="card" aria-labelledby="todo-title">(.*?)</section>', page, re.S).group(1)


def _links(fragment: str) -> list[str]:
    return re.findall(r'href="([^"]+)"', fragment)


def _figures(page: str) -> list[dict]:
    return [json.loads(text) for text in re.findall(r'<script type="application/json" data-mode="\w+">(.*?)</script>', page, re.S)]


def _detail(page: str) -> str:
    """ "This term in detail", the lower half of the page."""
    return page[page.index('id="term-detail"'):]


def _dollars(cell: str) -> float:
    return float(cell.replace("$", "").replace(",", ""))


# --- Who gets the page -------------------------------------------------------------------


@pytest.mark.parametrize("person", ["member", "president", "treasurer", "admin"])
def test_home_opens_for_everyone_but_a_vp(visit, person):
    page = visit(person).get("/")
    assert page.status_code == 200
    assert "In the bank" in page.text and "Spend pace" in page.text and "Committees to watch" in page.text
    assert 'id="term-detail"' in page.text and "This term in detail" in page.text
    assert '<a href="/" aria-current="page">' in page.text


def test_a_vp_has_no_home_and_is_sent_to_their_committee(visit):
    answer = visit("vp").get("/")
    assert answer.status_code == 303 and answer.headers["location"] == "/committee"
    assert "In the bank" not in answer.text


def test_a_vp_asking_for_any_term_is_still_sent_away(visit):
    # The page holds every committee's figures and the org's income: the gate is on the route.
    for query in ({}, {"semester": "Spring 2026"}):
        answer = visit("vp").get("/", params=query)
        assert answer.status_code == 303 and "Net this term" not in answer.text and "Committee budgets" not in answer.text


def test_nobody_signed_in_gets_the_page(gated):
    assert gated.get("/").status_code == 303 and gated.get("/").headers["location"].startswith("/login")


def test_the_detail_is_part_of_the_page_and_no_longer_a_route_of_its_own(visit):
    assert visit("treasurer").get("/home/detail").status_code == 404


def test_signed_in_through_the_gate_each_role_gets_what_the_sample_site_gives(signed_in):
    assert signed_in("treasurer").get("/").status_code == 200
    assert signed_in("vp").get("/").status_code == 303


# --- The balance: the bank's, or only the books' ------------------------------------------


def _tiles(page: str) -> list[str]:
    return [html.unescape(label) for label in re.findall(r'<span class="metric-label">([^<]+)</span>', page)][:2]


def _cash(visit, monkeypatch, **changed) -> str:
    """Home's top card with the shared projection's answer altered as given."""
    real = home.pace.cash_runway

    def altered(*args, **kwargs):
        return dataclasses.replace(real(*args, **kwargs), **changed)

    monkeypatch.setattr(home.pace, "cash_runway", altered)
    return visit("treasurer").get("/").text


def test_the_balance_is_called_the_banks_only_once_a_statement_balance_ties_it(visit, monkeypatch):
    tied = _cash(visit, monkeypatch, anchored=True)
    assert _tiles(tied)[0] == "In the bank"
    loose = _cash(visit, monkeypatch, anchored=False)
    assert _tiles(loose)[0] == "In the books, not checked against the bank" and "In the bank<" not in loose


def test_with_no_statement_balance_recorded_home_says_the_books_are_unchecked(visit, monkeypatch):
    monkeypatch.setattr(home.repo, "load_statement_balances", lambda: pd.DataFrame())
    page = visit("treasurer").get("/").text
    assert _tiles(page)[0] == "In the books, not checked against the bank"
    assert "Ledger running total; no statement balance recorded" in page


def test_a_term_still_running_shows_a_range_and_any_sponsor_money_owed(visit, monkeypatch):
    page = _cash(visit, monkeypatch, finished=False, expected=1500.0)
    assert _tiles(page)[1].startswith("Projected ")
    assert "$1,500.00 is still expected from sponsors. Likely range at term end" in page
    assert "Likely range at term end" in _cash(visit, monkeypatch, finished=False, expected=0.0)
    assert "still expected from sponsors" not in _cash(visit, monkeypatch, finished=False, expected=0.0)


def test_a_finished_term_assumes_no_more_spending(visit, monkeypatch):
    owed = _cash(visit, monkeypatch, finished=True, expected=1500.0)
    assert _tiles(owed)[1] == "Once sponsors pay"
    assert "is over, so no more spending is assumed. $1,500.00 is still expected from sponsors." in owed
    assert "Likely range at term end" not in owed
    settled = _cash(visit, monkeypatch, finished=True, expected=0.0)
    assert _tiles(settled)[1].endswith(" final") and "still expected from sponsors" not in settled


def test_what_sponsors_still_owe_is_handed_to_the_projection(visit, monkeypatch):
    seen = {}
    real = home.pace.cash_runway

    def watched(*args, **kwargs):
        seen.update(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(home.pace, "cash_runway", watched)
    monkeypatch.setattr(home.sponsorship_domain, "still_expected", lambda transactions, terms, semester: 725.0)
    assert visit("treasurer").get("/").status_code == 200
    assert seen["expected"] == 725.0


# --- Needs you ---------------------------------------------------------------------------


def test_the_treasurer_is_handed_the_chores(visit):
    page = visit("treasurer").get("/").text
    card = _todo(page)
    assert "Needs you" in card and "Worth knowing" not in card
    assert "/alerts/data-quality" in _links(card)
    assert 'href="/dues"' in page and "Open Dues" in page


def test_the_president_reads_the_alerts_but_gets_no_chores_and_no_links_out(visit):
    card = _todo(visit("president").get("/").text)
    assert "Worth knowing" in card and "Needs you" not in card
    assert "mappings that contradict" not in card and "/alerts/data-quality" not in card
    # Nothing to act on: the only link left in a row is the one down the page.
    rows = re.search(r'<ul class="todo">(.*?)</ul>', card, re.S).group(1)
    assert set(_links(rows)) <= {"#term-detail"}


def test_a_member_is_not_shown_the_treasurers_chores(visit):
    card = _todo(visit("member").get("/").text)
    assert "/alerts/data-quality" not in card and "mappings that contradict" not in card
    assert "/transactions/review" not in card and "/transactions/import" not in card


@pytest.mark.parametrize("person", ["member", "president", "treasurer", "admin"])
def test_no_row_leads_somewhere_the_person_is_refused(visit, person):
    browser = visit(person)
    page = browser.get("/").text
    for link in _links(_todo(page)):
        if not link.startswith("#"):
            assert browser.get(link).status_code == 200, f"{person} is sent to {link}"


def test_a_row_for_a_page_someone_cannot_open_is_dropped(visit, monkeypatch):
    # As the Streamlit page does: an alert about a page that is not yours is not yours to work.
    monkeypatch.setattr(home.nav, "keys_for", lambda identity: {"home"})
    card = _todo(visit("treasurer").get("/").text)
    assert "do not reconcile" not in card and "awaiting categorisation" not in card
    assert "approaching its budget" in card            # that one points down this page
    assert 'class="todomore"' not in card


# --- This term in detail -----------------------------------------------------------------


def test_one_semester_picker_sets_every_number_on_the_page(visit):
    """Staging #74: the picker beside the greeting, and no pickers in the detail section."""
    browser = visit("treasurer")
    now = browser.get("/").text
    head = now[now.index('<div class="homehead">'):now.index("</form>", now.index('<div class="homehead">'))]
    assert 'class="termpick" method="get" action="/"' in head and 'name="semester"' in head
    offered = re.findall(r"<option (?:selected)?>([^<]+)</option>", head)
    assert offered == list(reversed(home.ordered_semesters(home.repo.load_bundle().terms))), "newest first"
    assert now.count('name="semester"') == 1 and 'name="scope"' not in now and "hx-get" not in _detail(now)

    then = browser.get("/", params={"semester": "Spring 2026"}).text
    assert "<option selected>Spring 2026</option>" in then
    assert "Spring 2026, finished " in then and "Spring 2026 · week" not in then, "the line under the greeting follows the term"
    assert "Spring 2026, whole term, against Spring 2025" in _detail(then), "and so does the detail"
    top = lambda text: re.findall(r'<span class="metric-value">([^<]+)</span>', text[:text.index('id="term-detail"')])  # noqa: E731
    assert top(then) != top(now), "the top half is that term's too"


def test_a_past_term_says_which_day_its_balance_is_for_and_shows_no_progress(visit):
    browser = visit("treasurer")
    then = browser.get("/", params={"semester": "Spring 2026"}).text
    clock = home.pace.term_clock(home.repo.load_bundle().terms, "Spring 2026")
    assert re.search(rf"In the (bank|books) on {clock.end:%b} {clock.end.day}", then)
    assert "<progress" not in then[:then.index('id="term-detail"')].split('class="homegrid"')[0]


def test_the_line_under_the_greeting_says_where_the_term_is(monkeypatch):
    terms = home.repo.load_bundle().terms
    clock = home.pace.term_clock(terms, "Spring 2026")
    before = dataclasses.replace(clock, today=clock.start)
    monkeypatch.setattr(home.pd.Timestamp, "today", classmethod(lambda cls, *a, **k: clock.start - pd.Timedelta(days=3)))
    head = home._head("Spring 2026", before)
    assert head["said"] == f"Spring 2026 starts {clock.start:%b} {clock.start.day}" and head["progress"] is None
    monkeypatch.undo()
    running = dataclasses.replace(clock, today=clock.start + pd.Timedelta(days=20))
    monkeypatch.setattr(home.pd.Timestamp, "today", classmethod(lambda cls, *a, **k: running.today))
    head = home._head("Spring 2026", running)
    assert head["said"] == f"Spring 2026 · week {running.week} of {running.weeks}"
    assert head["progress"]["text"] == f"Day {running.day} of {running.length}"


def test_a_scope_in_an_old_address_is_ignored(visit):
    browser = visit("treasurer")
    table = lambda text: re.findall(r'<th scope="row"[^>]*>([^<]+)</th>', _detail(text))  # noqa: E731
    assert table(browser.get("/", params={"scope": "Membership"}).text) == table(browser.get("/").text)
    assert len(table(browser.get("/").text)) > 2


def test_a_nonsense_picker_falls_back_instead_of_failing(visit):
    answer = visit("treasurer").get("/", params={"semester": "Winter 1999", "scope": "<script>"})
    assert answer.status_code == 200 and "Winter 1999" not in answer.text and "<script>alert" not in answer.text
    current = home.default_semester(home.repo.load_bundle().transactions, home.repo.load_bundle().terms)
    assert f"<option selected>{current}</option>" in answer.text


def test_the_budgets_table_adds_up(visit):
    text = _detail(visit("treasurer").get("/").text)
    body = text[text.index("<table"):text.index("</table>")]
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", body, re.S)
    money = [[_dollars(cell) for cell in re.findall(r">\s*(-?\$[\d,]+\.\d\d)\s*<", row)] for row in rows]
    committees, total = [row for row in money[:-1] if row], money[-1]
    assert len(committees) >= 3 and len(total) == 3
    for column in range(3):
        assert sum(row[column] for row in committees) == pytest.approx(total[column], abs=0.01)
    # Budget less spent is what is left, on every line.
    for budget, spent, left in committees + [total]:
        assert budget - spent == pytest.approx(left, abs=0.011)


# --- Charts ------------------------------------------------------------------------------


def test_every_chart_is_drawn_for_light_and_for_dark(visit):
    page = visit("treasurer").get("/").text
    charts = re.findall(r'<div class="chart" role="img" aria-label="([^"]*)">(.*?)</div>', page, re.S)
    assert len(charts) >= 9
    for label, inside in charts:
        assert label.strip(), "a chart with nothing said about it"
        assert re.findall(r'data-mode="(\w+)"', inside) == ["light", "dark"]
    for figure in _figures(page):
        assert figure["data"] and "layout" in figure
    assert 'src="https://cdn.plot.ly/plotly-' in page and "/static/charts.js" in page


def test_a_figure_cannot_close_its_own_script_tag():
    figure = draw.draw(lambda t: go.Figure(go.Bar(x=[1], y=["</script><b>x"])))
    for mode in ("light", "dark"):
        assert "</" not in figure[mode]
        assert json.loads(figure[mode])["data"][0]["y"] == ["</script><b>x"]


def test_listed_ticks_keep_their_percent_sign():
    def build(t):
        figure = go.Figure(go.Bar(x=[10, 93], y=["a", "b"], orientation="h"))
        figure.update_layout(xaxis=dict(range=[0, 130], ticksuffix="%", tickvals=[0, 50, 100]))
        return figure

    axis = json.loads(draw.draw(build)["light"])["layout"]["xaxis"]
    assert axis["ticktext"] == ["0%", "50%", "100%"]


def test_light_and_dark_differ_only_in_colour(visit):
    figures = _figures(_detail(visit("treasurer").get("/").text))
    light, dark = figures[0], figures[1]
    assert light["data"][0]["y"] == dark["data"][0]["y"]
    assert json.dumps(light) != json.dumps(dark)


# --- Edges -------------------------------------------------------------------------------


def test_no_terms_yet_says_so(visit, monkeypatch):
    monkeypatch.setattr(home, "ordered_semesters", lambda terms: [])
    browser = visit("treasurer")
    page = browser.get("/")
    assert page.status_code == 200 and "No terms defined yet" in page.text and "In the bank" not in page.text


def test_a_term_without_dates_says_so(visit, monkeypatch):
    monkeypatch.setattr(home.pace, "term_clock", lambda terms, semester: None)
    page = visit("treasurer").get("/")
    assert page.status_code == 200 and "has no start and end dates" in page.text and "In the bank" not in page.text


@pytest.mark.parametrize("hour, word", [(9, "morning"), (14, "afternoon"), (20, "evening")])
def test_the_greeting_goes_by_the_campus_clock(visit, monkeypatch, hour, word):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is home.CAMPUS, "the greeting must not go by the server's own time zone"
            return datetime(2026, 10, 5, hour, 0, tzinfo=tz)

    monkeypatch.setattr(home, "datetime", Clock)
    assert f"Good {word}, Treasurer" in visit("treasurer").get("/").text


# --- Between terms: the next semester's budgets ---------------------------------------------------


def _rows(page: str) -> list[str]:
    return [html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", row))).strip()
            for row in re.findall(r"<li.*?</li>", _todo(page), re.S)]


def test_between_terms_the_treasurer_is_told_the_next_semester_has_no_budgets(visit, monkeypatch):
    from ais_fmd.config.categories import BUDGETED_COMMITTEE_IDS
    from ais_fmd.data import repositories as repo

    asked = []
    monkeypatch.setattr(home, "_between_terms", lambda terms, semester: asked.append(semester) or True)
    # Spring 2027 has no term in the sample data: it has to be added before budgets can be typed.
    page = visit("treasurer").get("/").text
    first = _rows(page)[0]
    assert asked == ["Fall 2026"]
    assert first == "event_upcoming Spring 2027 has no term or budgets yet" and _links(_todo(page))[0] == "/treasury/terms#add"
    # The rest is the row's tooltip, as on every row of the list.
    assert ('title="Add the term on Treasury, then set its budgets · VPs are planning against last year&#39;s figures until then"'
            in _todo(page))

    # With the term there and no budgets: one row, to that term's budgets.
    terms, budgets = repo.load_terms(), repo.load_budgets()
    coming = terms.iloc[[0]].assign(TermID="SP27", Semester="Spring 2027")
    with_term = pd.concat([terms, coming], ignore_index=True)
    assert home.treasury_view.unbudgeted(with_term, "Spring 2027") == {
        "semester": "Spring 2027", "term": "SP27", "count": len(BUDGETED_COMMITTEE_IDS), "every": True,
        "names": home.treasury_view.unbudgeted(with_term, "Spring 2027")["names"],
    }
    # Some set, some not: the ones left are named. All set: nothing to say.
    some = pd.DataFrame({"termid": "SP27", "committeeid": list(BUDGETED_COMMITTEE_IDS)[1:], "budget_amount": 500.0})
    monkeypatch.setattr(home.treasury_view.repo, "load_budgets", lambda: pd.concat([budgets, some], ignore_index=True))
    gap = home.treasury_view.unbudgeted(with_term, "Spring 2027")
    assert (gap["count"], gap["every"], gap["names"]) == (1, False, committee_name(list(BUDGETED_COMMITTEE_IDS)[0]))
    every = pd.DataFrame({"termid": "SP27", "committeeid": list(BUDGETED_COMMITTEE_IDS), "budget_amount": 500.0})
    monkeypatch.setattr(home.treasury_view.repo, "load_budgets", lambda: pd.concat([budgets, every], ignore_index=True))
    assert home.treasury_view.unbudgeted(with_term, "Spring 2027") is None
    # A budget of nothing is not a budget.
    zero = every.assign(budget_amount=0.0)
    monkeypatch.setattr(home.treasury_view.repo, "load_budgets", lambda: pd.concat([budgets, zero], ignore_index=True))
    assert home.treasury_view.unbudgeted(with_term, "Spring 2027")["every"] is True


def test_the_next_semesters_budgets_are_the_treasurers_row_only_and_only_on_the_latest_term(visit, monkeypatch):
    monkeypatch.setattr(home, "_between_terms", lambda terms, semester: True)
    assert "has no term or budgets yet" in visit("treasurer").get("/").text
    # An earlier term on the picker is history: nothing comes next from there.
    assert "has no term or budgets yet" not in visit("treasurer").get("/", params={"semester": "Spring 2026"}).text
    # The President reads the state of things and is handed no chores; a VP and a member have no Treasury page.
    for person in ("president", "vp", "member"):
        visit(person).cookies.clear()
        assert "has no term or budgets yet" not in visit(person).get("/", follow_redirects=True).text, person


def test_while_the_term_runs_nothing_is_said_about_the_next_one(visit):
    assert "has no term or budgets yet" not in visit("treasurer").get("/").text
