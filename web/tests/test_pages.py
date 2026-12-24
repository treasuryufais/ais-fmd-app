"""The pages that exist so far: Transactions and the shell around them."""

from __future__ import annotations

import json
import re

import pytest


def _matching(fragment: str) -> int:
    """The number in "654 of 967 transactions match."."""
    return int(re.search(r"([\d,]+) of [\d,]+ transactions match", fragment).group(1).replace(",", ""))


def test_transactions_lists_the_sample_ledger(visit):
    page = visit("treasurer").get("/transactions")
    assert page.status_code == 200
    assert "<h1>Transactions</h1>" in page.text
    assert "transactions match." in page.text and "<table" in page.text
    # The hub's three views, the current one marked.
    assert 'href="/transactions/import"' in page.text and 'href="/transactions/review"' in page.text
    assert '<a href="/transactions" aria-current="page">All transactions</a>' in page.text


def test_only_someone_who_can_save_gets_the_edit_controls(visit):
    writer = visit("treasurer").get("/transactions").text
    assert 'name="committee-' in writer and 'id="saveform"' in writer and 'id="save"' in writer
    for reader in ("member", "president"):
        page = visit(reader).get("/transactions").text
        assert "<table" in page
        assert 'name="committee-' not in page and 'name="purpose-' not in page and 'name="confirm-' not in page
        assert 'id="saveform"' not in page and 'id="save"' not in page


def test_a_member_sees_no_view_switcher_on_transactions(visit):
    page = visit("member").get("/transactions").text
    assert 'class="subtabs"' not in page and "/transactions/import" not in page


def test_filters_narrow_the_table_and_stay_in_the_address(visit):
    browser = visit("treasurer")
    everything = browser.get("/transactions/table", params={"semester": "All"})
    income = browser.get("/transactions/table", params={"semester": "All", "kind": "in"})
    assert everything.headers["HX-Push-Url"] == "/transactions?semester=All"
    assert income.headers["HX-Push-Url"] == "/transactions?semester=All&kind=in"
    assert "<html" not in income.text
    assert _matching(income.text) < _matching(everything.text)
    nothing = browser.get("/transactions/table", params={"q": "no merchant is called this"})
    assert "Nothing matches these filters" in nothing.text


def test_the_list_opens_on_the_latest_term_with_transactions_in_it(visit, monkeypatch):
    """A term set up ahead of time has nothing in it yet; the page does not open there (Streamlit's does)."""
    import dataclasses

    import data

    real = data.snapshot()
    latest = real.semesters[-1]
    ahead = dataclasses.replace(real, semesters=[*real.semesters, "Spring 2099"])
    monkeypatch.setattr(data, "snapshot", lambda max_age=120: ahead)
    assert data.usual_semester(ahead) == latest
    page = visit("treasurer").get("/transactions").text
    assert f"<option selected>{latest}</option>" in page and "<option >Spring 2099</option>" in page
    assert "Nothing matches these filters" not in page
    # Asked for by name, the empty term still shows, empty.
    assert "Nothing matches these filters" in visit("treasurer").get("/transactions", params={"semester": "Spring 2099"}).text
    assert data.usual_semester(dataclasses.replace(real, semesters=[])) == "All"
    assert data.usual_semester(dataclasses.replace(real, transactions=real.transactions.iloc[0:0])) == latest


def test_a_nonsense_filter_falls_back_instead_of_failing(visit):
    assert visit("treasurer").get("/transactions", params={"status": "??", "kind": "sideways", "page": "x"}).status_code == 200


def test_no_page_is_still_waiting_to_be_moved():
    """Every page and hub view has its own module now; the stand-in for unmoved ones serves nothing."""
    import nav
    from routes import pending

    assert all(tab.built for page in nav.PAGES + nav.VP_ONLY for tab in page.tabs)
    assert pending.router.routes == []


def test_the_profile_menu_holds_the_admin_pages_for_those_who_have_them(visit):
    # Settings opens on Officer Access, its first view. The President has only the Audit Log there.
    treasurer = visit("treasurer").get("/transactions").text
    assert 'href="/settings"' in treasurer and 'href="/reconciliation"' in treasurer
    president = visit("president").get("/transactions").text
    assert 'href="/settings/audit"' in president and 'href="/settings"' not in president
    member = visit("member").get("/transactions").text
    assert 'href="/reconciliation"' in member and 'href="/settings' not in member


def test_static_files_are_served_from_the_site_itself(client):
    assert client.get("/static/fmd.css").status_code == 200
    assert "htmx" in client.get("/static/htmx.min.js").text
    page = client.get("/transactions").text
    assert "/static/htmx.min.js" in page and "cdn.jsdelivr.net" not in page


# --- Speed: what makes moving between tabs quick ---------------------------------------------


def test_a_stamped_static_file_is_kept_by_the_browser_and_restamped_when_it_changes(client, tmp_path, monkeypatch):
    import render

    address = render._static("fmd.css")
    stamp = address.split("?v=")[1]
    assert re.fullmatch(r"[0-9a-f]{10}", stamp), "a fingerprint of the file, not a time: every file on the host has the build's time"
    answer = client.get(address)
    assert answer.status_code == 200 and answer.headers["cache-control"] == "private, max-age=31536000, immutable"
    # Asked for bare, it may change under the same address, so nothing says to keep it.
    assert "cache-control" not in client.get("/static/fmd.css").headers
    assert "cache-control" not in client.get("/static/nothing-here.css?v=1").headers
    # The same file gives the same address; a changed file gives a new one.
    (tmp_path / "static").mkdir()
    (tmp_path / "static" / "a.css").write_text("a { color: red; }")
    monkeypatch.setattr(render, "WEB", tmp_path)
    first = render._static("a.css")
    assert render._static("a.css") == first
    (tmp_path / "static" / "a.css").write_text("a { color: blue; } /* longer */")
    assert render._static("a.css") != first and render._static("missing.css") == "/static/missing.css?v=0"


def test_a_tabs_page_is_fetched_ahead_only_for_plain_pages(visit):
    page = visit("treasurer").get("/").text
    rules = json.loads(re.search(r'<script type="speculationrules">(.*?)</script>', page, re.S).group(1))
    assert rules == {"prefetch": [{"where": {"selector_matches": ".pills a, .morenav a, .profile a.menulink, .subtabs a"},
                                   "eagerness": "conservative"}]}      # on press, never on hover: nothing shown is stale
    # Every link those selectors reach is a page read with GET: the tabs, the menu's pages, the views under a title.
    # What changes something in the bar (appearance, view as, sign out) is a form's button, never a link.
    bar = page.split("</header>")[0]
    reached = [href for href in re.findall(r'<a [^>]*href="([^"]+)"', bar) if href != "#main"]      # the skip link
    assert reached and all(href.startswith("/") and "logout" not in href and "reseed" not in href for href in reached)


def test_the_sign_in_page_fetches_nothing_ahead(gated):
    page = gated.get("/login")
    assert page.status_code == 200 and "speculationrules" not in page.text


def test_a_page_fetched_ahead_leaves_the_message_for_the_page_that_is_opened(client):
    import identity as who
    import render

    from .conftest import PEOPLE, session_cookie

    said = '<p class="notice good flash" role="status">Saved 3 changes.</p>'
    client.cookies.set("fmd_session", session_cookie({
        who.SESSION_SAMPLE: who.to_session(PEOPLE["treasurer"], "sample"), render.FLASH: {"kind": "good", "text": "Saved 3 changes."},
    }))
    ahead = client.get("/dues", headers={"Sec-Purpose": "prefetch"})
    assert ahead.status_code == 200 and said not in ahead.text
    assert said in client.get("/transactions").text, "the message waited for a page someone opened"
    assert said not in client.get("/transactions").text, "and is said once"


def test_the_transactions_pages_read_the_tables_the_other_pages_already_read(visit, monkeypatch):
    """Home and Transactions used to read the transactions once each. Now one read serves both."""
    import data

    data.forget()
    reads = []
    real = data.backend().fetch_transactions
    monkeypatch.setattr(data.backend(), "fetch_transactions", lambda: reads.append(1) or real())
    browser = visit("treasurer")
    assert browser.get("/").status_code == 200 and browser.get("/transactions").status_code == 200
    assert browser.get("/events/charges").status_code == 200 and browser.get("/transactions/review").status_code == 200
    assert len(reads) == 1
    data.forget()                                             # a save: everything is read again, once
    assert browser.get("/transactions").status_code == 200 and browser.get("/").status_code == 200
    assert len(reads) == 2


def test_reading_ahead_fetches_the_common_tables_together_once(monkeypatch):
    import threading
    import time

    import data

    assert data.read_ahead() is False, "never on the sample file: it answers at once, and its connection is one thread's"
    monkeypatch.setattr(data, "SOURCE", "staging")
    data.forget()
    together = threading.Barrier(3, timeout=5)
    asked = []

    def table(name, fail=False):
        def read():
            asked.append(name)
            together.wait()                                   # all three must be in flight at once to get past this
            if fail:
                raise RuntimeError("no such table")
        return read

    monkeypatch.setattr(data, "_ahead_reads", lambda: [table("transactions"), table("terms"), table("flags", fail=True)])
    started = time.monotonic()
    assert data.read_ahead() is True and sorted(asked) == ["flags", "terms", "transactions"]
    assert time.monotonic() - started < 4, "together, not one after another"
    # Remembered: nothing is asked for again until a save or the loaders' five minutes.
    monkeypatch.setattr(data, "_ahead_reads", lambda: pytest.fail("read ahead twice"))
    assert data.read_ahead() is False
    monkeypatch.setattr(data, "_ahead_reads", lambda: [])
    data.forget()
    assert data.read_ahead() is True                          # after a save
    assert data.read_ahead() is False
    monkeypatch.setattr(data, "_ahead", (data._ahead[0], data._ahead[1] - data.READ_AHEAD_EVERY - 1))
    assert data.read_ahead() is True                          # after five minutes
    data.forget()


def test_home_keeps_what_it_worked_out_until_the_data_changes(visit, monkeypatch):
    import data
    import memo
    from routes import home

    monkeypatch.setattr(memo, "KEEP_SECONDS", 120.0)
    drawn = []
    real = home._overview
    monkeypatch.setattr(home, "_overview", lambda *a, **k: drawn.append(a[0].role) or real(*a, **k))
    treasurer = visit("treasurer")
    first = treasurer.get("/").text
    assert treasurer.get("/").text == first and len(drawn) == 1
    # Another role is worked out for itself: the President's Home is not the Treasurer's.
    visit("president").get("/")
    assert len(drawn) == 2 and drawn[0] != drawn[1]
    # Another semester too.
    semesters = re.findall(r"<option[^>]*>([^<]+)</option>", first.split('name="semester"')[1].split("</select>")[0])
    visit("treasurer").get("/", params={"semester": semesters[-1]})
    assert len(drawn) == 3
    # A save changes the data, so the next visit works it out again.
    data.forget()
    visit("treasurer").get("/")
    assert len(drawn) == 4
    # The greeting is not kept past the part of the day it was written in.
    later = "morning" if home._part_of_day() == "evening" else "evening"
    monkeypatch.setattr(home, "_part_of_day", lambda: later)
    assert f"Good {later}" in visit("treasurer").get("/").text and len(drawn) == 5


def test_my_committee_and_plan_keep_what_they_worked_out_one_committee_and_role_at_a_time(visit, monkeypatch):
    import data
    import eventplan
    import memo
    from routes import committee

    from .conftest import OTHER_COMMITTEE, OWN_COMMITTEE

    monkeypatch.setattr(memo, "KEEP_SECONDS", 120.0)
    drawn = []
    real = committee._body
    monkeypatch.setattr(committee, "_body", lambda who_, bundle, cid, term: drawn.append((who_.role, cid)) or real(who_, bundle, cid, term))
    own = visit("vp").get("/committee").text
    assert visit("vp").get("/committee").text == own and len(drawn) == 1
    visit("treasurer").get("/committee", params={"committee": OTHER_COMMITTEE})
    assert len(drawn) == 2 and drawn[1][1] == OTHER_COMMITTEE
    # The treasurer's page for the VP's committee is worked out for the treasurer, never taken from the VP's.
    visit("treasurer").get("/committee", params={"committee": OWN_COMMITTEE})
    assert len(drawn) == 3 and drawn[2] != drawn[0]
    data.forget()                                             # a save
    visit("vp").get("/committee")
    assert len(drawn) == 4

    built = []
    real_profiles = eventplan.recommender.build_profiles
    monkeypatch.setattr(eventplan.recommender, "build_profiles", lambda *a, **k: built.append(a[4]) or real_profiles(*a, **k))
    plan = visit("vp").get("/events/plan").text
    assert visit("vp").get("/events/plan").text == plan and built == [OWN_COMMITTEE]
    visit("treasurer").get("/events/plan", params={"committee": OTHER_COMMITTEE})
    assert built == [OWN_COMMITTEE, OTHER_COMMITTEE], "another committee's history is its own"


def test_dues_the_planner_and_transactions_keep_what_they_worked_out_until_the_data_changes(visit, monkeypatch):
    import data
    import memo
    from routes import dues, planner

    monkeypatch.setattr(memo, "KEEP_SECONDS", 120.0)
    treasurer = visit("treasurer")

    compared = []
    real = dues.dues_domain.compare_semesters
    monkeypatch.setattr(dues.dues_domain, "compare_semesters", lambda *a, **k: compared.append(1) or real(*a, **k))
    first = treasurer.get("/dues").text
    assert treasurer.get("/dues").text == first and len(compared) == 1
    # The page a member opens is the same one, less the link to the Roster, which is never taken from what was kept.
    member = visit("member").get("/dues").text
    assert len(compared) == 1 and 'href="/dues/roster' in first and 'href="/dues/roster' not in member
    # An order of the table is in the address, so it is worked out for itself.
    order = re.search(r'href="(/dues\?[^"]*payers=[^"]+)"', first).group(1).replace("&amp;", "&")
    visit("treasurer").get(order)
    assert len(compared) == 2

    built = []
    real_base = planner.scenarios.build_baseline
    monkeypatch.setattr(planner.scenarios, "build_baseline", lambda *a, **k: built.append(a[3]) or real_base(*a, **k))
    plain = visit("treasurer").get("/planner").text
    after_one = len(built)
    # Moving a slider changes the projection and nothing it starts from.
    moved = visit("treasurer").get("/planner", params={"members": "5"}).text
    assert len(built) == after_one and moved != plain

    scored = []
    real_score = data.events_domain.suggest_links
    monkeypatch.setattr(data.events_domain, "suggest_links", lambda frame, *a, **k: scored.append(len(frame)) or real_score(frame, *a, **k))
    listed = visit("treasurer").get("/transactions").text
    assert visit("treasurer").get("/transactions").text == listed and len(scored) == 1
    # Other charges are another question.
    visit("treasurer").get("/transactions", params={"q": "publix"})
    assert len(scored) == 2 and scored[1] != scored[0]

    data.forget()                                             # a save
    visit("treasurer").get("/dues"), visit("treasurer").get("/planner"), visit("treasurer").get("/transactions")
    assert len(compared) == 3 and len(built) > after_one and len(scored) == 3


def test_my_plan_keeps_what_it_worked_out_but_never_a_refused_save(visit, monkeypatch):
    import data
    import memo
    from routes import my_plan

    from .conftest import OWN_COMMITTEE

    monkeypatch.setattr(memo, "KEEP_SECONDS", 120.0)
    built = []
    real = my_plan._body
    monkeypatch.setattr(my_plan, "_body", lambda who_, s, view, show, month, typed:
                        built.append((s.committee_id, view, show, month)) or real(who_, s, view, show, month, typed))
    vp = visit("vp")
    first = vp.get("/committee/plan?view=this&show=sheet").text
    assert vp.get("/committee/plan?view=this&show=sheet").text == first and built == [(OWN_COMMITTEE, "this", "sheet", None)]
    # The other semester, the calendar and another of its months are other pages.
    for address in ("view=next", "view=next", "view=next&month=2027-02"):
        vp.get(f"/committee/plan?{address}")
    assert built[1:] == [(OWN_COMMITTEE, "next", "calendar", None), (OWN_COMMITTEE, "next", "calendar", (2027, 2))]
    # A save that is refused comes back with what was typed. That is worked out for that answer alone,
    # and the next plain visit is given the kept page, not the refused one.
    refused = vp.post("/committee/plan/sheet", data={"view": "this", "seen": "stale", "title-0": "Bowling"})
    assert refused.status_code == 409 and len(built) == 4 and "Not saved" in refused.text and 'value="Bowling"' in refused.text
    after = vp.get("/committee/plan?view=this&show=sheet").text
    assert after == first and "Not saved" not in after and len(built) == 4
    data.forget()                                             # a save
    vp.get("/committee/plan?view=this&show=sheet")
    assert len(built) == 5

def test_a_table_this_database_lacks_is_asked_for_once_not_on_every_visit(visit, monkeypatch):
    """FMD Staging had no buffer table: every visit to Treasury asked for it twice and was refused twice."""
    import data
    import treasury

    class Missing(Exception):
        code = "PGRST205"

    asked = []

    def refuse(kind, saying):
        def load():
            asked.append(kind.__name__)
            raise kind(saying)
        return load

    monkeypatch.setattr(treasury.repo, "load_budget_buffers", refuse(Missing, "not in the schema cache"))
    page = visit("treasurer")
    assert page.get("/treasury").status_code == 200 and page.get("/treasury").status_code == 200
    assert asked == ["Missing"], "found missing once, then left alone"
    data.forget()                                             # a save: asked once more
    page.get("/treasury")
    assert asked == ["Missing", "Missing"]
    monkeypatch.setattr(data.time, "monotonic", lambda: 10 ** 9)   # five minutes on
    page.get("/treasury")
    assert len(asked) == 3

    # A read that failed some other way is not remembered: the table may well be there.
    data.forget(), asked.clear()
    monkeypatch.setattr(treasury.repo, "load_budget_buffers", refuse(TimeoutError, "the read timed out"))
    assert not data.table_missing(TimeoutError("timed out"))
    page.get("/treasury")
    first = len(asked)
    page.get("/treasury")
    assert first >= 1 and len(asked) == 2 * first

    # And one that answers is used, and clears what was remembered.
    assert data.unless_absent("budget_buffers", lambda: "rows") == "rows" and "budget_buffers" not in data._absent
    assert data.table_missing(Exception("no such table: budget_buffers"))


def test_reseeding_the_sample_data_keeps_the_site_working(client):
    assert client.post("/profile/reseed", headers={"Referer": "http://localhost/transactions"}).headers["location"] == "/transactions"
    assert "<table" in client.get("/transactions").text


# --- Transactions: order, totals, and what a reader is told -------------------------------


def _cells(fragment: str, label: str) -> list[str]:
    return [cell.strip() for cell in re.findall(rf'<td[^>]*data-label="{label}"[^>]*>([^<]*)<', fragment.split("<tfoot>")[0])]


def _amounts(fragment: str) -> list[float]:
    return [float(cell.replace("$", "").replace(",", "")) for cell in _cells(fragment, "Amount")]


def test_the_list_opens_newest_first_and_says_so(visit):
    table = visit("member").get("/transactions/table").text
    dates = _cells(table, "Date")
    assert dates == sorted(dates, reverse=True) and len(dates) > 20
    assert re.search(r'<th scope="col" aria-sort="descending">\s*<a class="sort" href="/transactions\?semester=Fall\+2026&amp;sort=date"', table)


def test_any_column_heading_reorders_every_matching_row_not_just_the_page(visit):
    browser = visit("member")
    largest = browser.get("/transactions/table", params={"semester": "All", "sort": "-amount"})
    smallest = browser.get("/transactions/table", params={"semester": "All", "sort": "amount"})
    assert _amounts(largest.text) == sorted(_amounts(largest.text), reverse=True)
    assert _amounts(smallest.text) == sorted(_amounts(smallest.text))
    assert min(_amounts(largest.text)) >= max(_amounts(smallest.text))     # page 1 of each end, not one page shuffled
    assert largest.headers["HX-Push-Url"] == "/transactions?semester=All&sort=-amount"
    second = browser.get("/transactions/table", params={"semester": "All", "sort": "-amount", "page": "2"})
    assert max(_amounts(second.text)) <= min(_amounts(largest.text))
    assert second.headers["HX-Push-Url"] == "/transactions?semester=All&sort=-amount&page=2"


def test_names_sort_without_regard_to_case_and_blanks_go_last(visit):
    browser = visit("member")
    details = _cells(browser.get("/transactions/table", params={"sort": "details"}).text, "Details")
    assert details == sorted(details, key=str.casefold)
    for way in ("purpose", "-purpose"):
        purposes = _cells(browser.get("/transactions/table", params={"sort": way}).text, "Purpose")
        filled = [p for p in purposes if p != "—"]
        assert purposes[: len(filled)] == filled and "—" in purposes, "a blank purpose belongs at the end"
        assert filled == sorted(filled, key=str.casefold, reverse=way.startswith("-"))


def test_the_order_travels_with_the_filters_and_a_nonsense_one_is_dropped(visit):
    browser = visit("treasurer")
    table = browser.get("/transactions/table", params={"sort": "-amount", "kind": "out"}).text
    assert '<input type="hidden" name="sort" form="filters" value="-amount">' in table
    assert "kind=out&amp;sort=amount" in table                 # the Amount heading now points the other way
    assert "kind=out&amp;sort=-date" not in table              # newest first is the page's own order: left out
    for nonsense in ("event", "--amount", "amount;drop", "<b>"):
        answer = browser.get("/transactions/table", params={"sort": nonsense})
        assert answer.status_code == 200 and '<input type="hidden" name="sort" form="filters" value="">' in answer.text
        assert "sort=" not in answer.headers["HX-Push-Url"]


def test_the_total_row_is_the_sum_of_everything_that_matches(visit):
    browser = visit("member")
    table = browser.get("/transactions/table").text            # one page: every matching row is on it
    assert "Page 1 of" not in table
    foot = table.split("<tfoot>")[1]
    net, money_in, money_out = [float((sign + value).replace(",", "")) for sign, value in re.findall(r"(-?)\$([\d,]+\.\d\d)", foot)]
    amounts = _amounts(table)
    assert sum(amounts) == pytest.approx(net, abs=0.01)
    assert sum(a for a in amounts if a > 0) == pytest.approx(money_in, abs=0.01)
    assert sum(a for a in amounts if a < 0) == pytest.approx(money_out, abs=0.01)
    # Across several pages it still covers every matching row, and says so.
    everything = browser.get("/transactions/table", params={"semester": "All"}).text
    assert "that match, not only this page" in everything.split("<tfoot>")[1]


def test_a_reader_is_told_the_page_is_read_only(visit):
    member = visit("member").get("/transactions").text
    assert "Read-only. Treasurer access is required to make changes." in member
    assert "You are signed in as President" not in member
    president = visit("president").get("/transactions").text
    assert "You are signed in as President: this page is read-only for you." in president
    assert "Read-only. Treasurer access is required to make changes." in president
    treasurer = visit("treasurer").get("/transactions").text
    assert "Read-only." not in treasurer and "You are signed in as President" not in treasurer


def test_a_blank_committee_or_purpose_reads_as_a_dash(visit):
    table = visit("member").get("/transactions/table", params={"status": "needs"}).text
    rows = list(zip(_cells(table, "Committee"), _cells(table, "Purpose")))
    assert rows and all("—" in row for row in rows)


@pytest.mark.parametrize("filters", [{}, {"semester": "All"}, {"status": "needs"}, {"semester": "All", "kind": "in", "q": "zelle"}])
def test_the_list_holds_the_rows_the_streamlit_page_would_in_its_order(visit, filters):
    # The Streamlit page's own steps (views/Transactions.py), on the shared loaders.
    from ais_fmd.data import repositories as repo
    from ais_fmd.domain.details import tidy
    from ais_fmd.domain.terms import attach_semester, ordered_semesters

    visit("member")                                             # the sample database is in place
    bundle = repo.load_bundle()
    view = attach_semester(bundle.transactions, bundle.terms)
    semester = filters.get("semester", ordered_semesters(bundle.terms)[-1])
    if semester != "All":
        view = view[view["Semester"] == semester]
    if filters.get("status") == "needs":
        view = view[view["budget_category"].isna() | view["purpose"].isna()]
    if filters.get("kind") == "in":
        view = view[view["amount"] > 0]
    if filters.get("q"):
        wanted = filters["q"]
        view = view[view["details"].str.contains(wanted, case=False, na=False, regex=False)
                    | view["details"].map(tidy).str.contains(wanted, case=False, na=False, regex=False)]
    view = view.sort_values("transaction_date", ascending=False).reset_index(drop=True)

    import data

    ours = data.query(**filters)
    assert ours["total"] == len(view)
    assert [row["id"] for row in ours["rows"]] == [int(i) for i in view["transactionid"].head(200)]


def test_the_radio_pill_style_does_not_reach_the_filter_forms():
    """`form.pick` is a filter form on five pages; a bare `.pick input` rule once hid the Audit Log's search box."""
    from pathlib import Path

    css = (Path(__file__).resolve().parents[1] / "static" / "fmd.css").read_text()
    for line in css.splitlines():
        if line.startswith(".pick input") or line.startswith(".pick span"):
            raise AssertionError(f"scope this to label.pick: {line[:60]}")
