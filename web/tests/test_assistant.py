"""
Assistant: who may ask what. The page decides nothing itself: the shared tools refuse
from the role and committee of whoever is signed in, and these tests hold it to that.
"""

from __future__ import annotations

import html
import re

import pandas as pd
import pytest

from ais_fmd.auth import Identity, Role
from ais_fmd.data import repositories as repo
from ais_fmd.domain import assistant
from routes import assistant as page

from .conftest import PEOPLE

HERE = "/assistant"
EVERYTHING = ("treasurer", "president", "admin")
CONSULTING = "How much has Consulting spent this semester?"
UNPAID = "Who hasn't paid dues yet?"
REFUSED_VP = "I can only share figures for your own committee (Membership). For Consulting, ask its VP or the treasurer."
REFUSED_MEMBER = "Committee figures are only available to that committee's officer or the treasurer. Ask your VP or the treasurer."
ROSTER = ("Avery Stone", "Jordan Vale", "Riley Marsh")


@pytest.fixture(autouse=True)
def _sample_data():
    import data

    data.backend()


@pytest.fixture
def roster(monkeypatch):
    """Three made-up members on the roster, none of whom has paid. Counts how often it is read."""
    read = []

    def members(term_id=None):
        read.append(term_id)
        return pd.DataFrame([{"full_name": name, "match_key": name.lower(), "alt_keys": "", "preferred_name": "", "claims_paid": 0}
                             for name in ROSTER])

    monkeypatch.setattr(repo, "load_members", members)
    return read


def _text(markup: str) -> str:
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", markup))).strip()


def _ask(browser, question: str, **more):
    return browser.get(HERE, params={"q": question, **more})


def _turn(answer) -> str:
    """The one answer on the page, as markup."""
    assert answer.status_code == 200
    turns = re.findall(r'<article class="turn".*?</article>', answer.text, re.S)
    assert len(turns) == 1
    return turns[0]


def _status(turn: str) -> str:
    return re.search(r'data-status="([a-z]+)"', turn).group(1)


def _cells(turn: str, label: str) -> list[str]:
    return [_text(cell) for cell in re.findall(rf'<td data-label="{re.escape(label)}"[^>]*>(.*?)</td>', turn, re.S)]


def _examples(markup: str) -> list[str]:
    block = markup.split('<div class="ask-examples">')[1].split("</div>")[0]
    return [_text(link) for link in re.findall(r'<a .*?">(.*?)</a>', block, re.S)]       # an attribute holds a ">"


# --- Who gets the page ---------------------------------------------------------------------


@pytest.mark.parametrize("person", list(PEOPLE))
def test_everyone_opens_the_assistant(visit, person):
    answer = visit(person).get(HERE)
    assert answer.status_code == 200
    text = _text(answer.text)
    assert "Answers are computed from the data by named tools, so every number is checkable." in text
    assert "Try one of these" in text and 'placeholder="Ask a question about AIS finances…"' in answer.text
    assert '<article class="turn"' not in answer.text                      # nothing asked, nothing answered
    assert "How this works, and why it was rebuilt" in text and "No model is contacted on this site." in text
    for tool in assistant.TOOLS:
        assert f"<code>{tool.name}</code>" in answer.text


@pytest.mark.parametrize("person, kind", [("member", "member"), ("vp", "officer"), ("treasurer", "everything"),
                                          ("president", "everything"), ("admin", "everything")])
def test_the_examples_are_the_ones_this_person_can_be_answered(visit, person, kind):
    answer = visit(person).get(HERE)
    assert _examples(answer.text) == list(page.EXAMPLES[kind])
    assert 'href="/assistant?q=' in answer.text                             # each works as a plain link


def test_a_vp_has_no_help_beside_the_assistant(visit):
    assert 'href="/assistant/help"' not in visit("vp").get(HERE).text
    assert 'href="/assistant/help"' in visit("member").get(HERE).text


def test_the_scope_comes_from_who_is_signed_in():
    assert page.scope_of(PEOPLE["member"]) == assistant.Scope(role="member", committee=None)
    assert page.scope_of(PEOPLE["vp"]) == assistant.Scope(role="officer", committee="Membership")
    assert page.scope_of(PEOPLE["treasurer"]) == assistant.Scope(role="treasurer", committee=None)
    assert page.scope_of(PEOPLE["president"]).role == "president" and page.scope_of(PEOPLE["admin"]).role == "admin"


# --- A VP: their own committee, and nobody else's ----------------------------------------------


def test_a_vp_asking_for_another_committee_is_refused(visit):
    turn = _turn(_ask(visit("vp"), CONSULTING))
    assert _status(turn) == "refused" and REFUSED_VP in _text(turn)
    assert "<table" not in turn and 'class="chart"' not in turn and "$" not in _text(turn)
    assert "Check it on" not in _text(turn)


@pytest.mark.parametrize("more", [{"committee": "7"}, {"committee": "Consulting"}, {"role": "treasurer"}, {"as": "Treasurer"},
                                  {"scope": "admin"}])
def test_nothing_in_the_address_widens_what_a_vp_is_told(visit, more):
    turn = _turn(_ask(visit("vp"), CONSULTING, **more))
    assert _status(turn) == "refused" and REFUSED_VP in _text(turn)


def test_the_refusal_is_the_shared_tools_not_the_pages(visit):
    """The route passes the question on; `run_tool` is what says no, whatever asked it for the figures."""
    context = page.context_for(PEOPLE["vp"])
    for tool, args in (("committee_spending", {"committee": "Consulting"}), ("budget_status", {"committee": "Consulting"}),
                       ("recent_charges", {"committee": "Consulting"}), ("largest_transactions", {"committee": "Consulting"}),
                       ("committee_briefing", {"committee": "Consulting"})):
        answer = assistant.run_tool(tool, args, context)
        assert answer.status == assistant.REFUSED and answer.table is None, tool
    assert assistant.run_tool("unpaid_dues", {}, context).status == assistant.REFUSED


@pytest.mark.parametrize("question", ["Catch me up on my committee", "Show me all transactions over $1",
                                      "Show me my committee's latest charges"])
def test_a_vps_listings_hold_only_their_own_committee(visit, question):
    turn = _turn(_ask(visit("vp"), question))
    committees = _cells(turn, "Committee")
    assert _status(turn) == "answered" and committees and set(committees) == {"Membership"}


def test_a_vp_gets_their_own_budget_with_a_way_to_check_it(visit):
    turn = _turn(_ask(visit("vp"), "How much is left in my budget?"))
    text = _text(turn)
    assert _status(turn) == "answered" and text.startswith("You asked: How much is left in my budget? Membership has $")
    assert "Answered by the budget_status tool with committee: Membership, semester:" in text
    assert '<a href="/committee"><b>My Committee</b></a>' in turn
    assert _cells(turn, "Committee") == ["Membership"] and 'class="chart"' in turn


def test_a_vp_asking_about_everyone_gets_their_own_figures_only(visit):
    """Organisation-wide questions are answered from a VP's own rows: no other committee's line appears."""
    vp, treasurer = _turn(_ask(visit("vp"), "Which committees are over budget?")), None
    assert "Consulting" not in _text(vp) and "Marketing" not in _text(vp)
    visit("vp").cookies.clear()
    treasurer = _turn(_ask(visit("treasurer"), "Which committees are over budget?"))
    assert "Consulting" in _text(treasurer)


def test_a_vp_with_no_committee_is_told_why_there_is_nothing(visit, monkeypatch):
    monkeypatch.setitem(PEOPLE, "vp", Identity("unassigned@example.test", Role.OFFICER, None))
    turn = _turn(_ask(visit("vp"), "How much is left in my budget?"))
    assert _status(turn) == "refused" and "Your account isn't linked to a committee yet" in _text(turn)
    assert "$" not in _text(turn)


def test_a_vp_is_pointed_only_at_pages_in_their_own_menu(visit):
    turn = _turn(_ask(visit("vp"), "Where do I upload a bank statement?"))
    assert "That page covers every committee, so it isn't in a VP's menu." in _text(turn)
    assert re.findall(r'<a href="([^"]+)"', turn) == ["/committee"]


# --- A member: the organisation's totals -------------------------------------------------------


def test_a_member_gets_the_totals_without_any_committees_line(visit):
    turn = _turn(_ask(visit("member"), "How much of the budget has been spent this semester?"))
    assert _status(turn) == "answered" and re.search(r"\$[\d,]+\.\d\d of \$[\d,]+\.\d\d allocated has been spent", _text(turn))
    assert "<table" not in turn and 'class="chart"' not in turn


@pytest.mark.parametrize("question", [CONSULTING, "Show me all transactions over $500", "What did Marketing buy recently?"])
def test_a_member_is_refused_a_committees_figures(visit, question):
    turn = _turn(_ask(visit("member"), question))
    assert _status(turn) == "refused" and REFUSED_MEMBER in _text(turn)
    assert "<table" not in turn and 'class="chart"' not in turn


@pytest.mark.parametrize("person", ["member", "vp"])
def test_only_those_who_see_everything_learn_who_has_not_paid(visit, roster, person):
    turn = _turn(_ask(visit(person), UNPAID))
    assert _status(turn) == "refused" and "Only the treasurer can see who hasn't paid dues" in _text(turn)
    assert not any(name in turn for name in ROSTER)
    assert roster == []                                                    # the roster was never even read for them


def test_a_member_is_sent_to_the_page_they_can_open(visit):
    turn = _turn(_ask(visit("member"), "Where do I see unpaid dues?"))
    assert "which only the treasurer can open" in _text(turn)
    assert re.findall(r'<a href="([^"]+)"', turn) == ["/dues"]


# --- The treasurer, the President and the Admin: everything -------------------------------------


@pytest.mark.parametrize("person", EVERYTHING)
def test_those_who_see_everything_get_any_committees_figures(visit, person):
    turn = _turn(_ask(visit(person), CONSULTING))
    assert _status(turn) == "answered" and re.search(r"Consulting spent \$[\d,]+\.\d\d", _text(turn))
    assert "with committee: Consulting, semester:" in _text(turn)


@pytest.mark.parametrize("person", EVERYTHING)
def test_those_who_see_everything_get_every_committees_budget(visit, person):
    turn = _turn(_ask(visit(person), "Which committees are over budget?"))
    committees = _cells(turn, "Committee")
    assert {"Consulting", "Membership", "Marketing"} <= set(committees) and len(committees) == 8, "seven committees and Passport"
    assert all(cell.startswith("$") or cell.startswith("-$") for cell in _cells(turn, "Budget") + _cells(turn, "Remaining"))
    assert all(cell.endswith("%") for cell in _cells(turn, "% spent"))
    assert 'class="chart"' in turn and turn.count('<script type="application/json"') == 2      # drawn light and dark


@pytest.mark.parametrize("person", EVERYTHING)
def test_those_who_see_everything_get_the_names(visit, roster, person):
    turn = _turn(_ask(visit(person), UNPAID))
    assert _status(turn) == "answered" and "3 of 3 members on the" in _text(turn)
    assert _cells(turn, "Member") == sorted(ROSTER) or set(_cells(turn, "Member")) == set(ROSTER)
    assert '<a href="/dues/roster"><b>Dues → Roster</b></a>' in turn and roster


def test_with_no_roster_the_treasurer_is_told_where_to_upload_one(visit, monkeypatch):
    monkeypatch.setattr(repo, "load_members", lambda term_id=None: pd.DataFrame())
    turn = _turn(_ask(visit("treasurer"), UNPAID))
    assert _status(turn) == "unknown" and "No membership roster is uploaded for" in _text(turn) and "<table" not in turn


# --- The answer on the page ----------------------------------------------------------------------


def test_a_question_nothing_covers_gets_i_dont_know(visit):
    turn = _turn(_ask(visit("treasurer"), "Will it rain at the tailgate?"))
    assert _status(turn) == "unknown" and "I don't know." in _text(turn)
    assert "Answered by the cannot_answer tool" in _text(turn) and "<table" not in turn and 'class="chart"' not in turn


def test_comparing_terms_draws_them_side_by_side(visit):
    turn = _turn(_ask(visit("treasurer"), "How does this semester compare to last semester?"))
    assert len(_cells(turn, "Semester")) == 2 and 'class="chart"' in turn
    assert "with semesters: " in _text(turn)
    # The bars are income and spending, and say so (the shared chart calls them Budget and Actual).
    assert '"name":"Income"' in turn and '"name":"Expenses"' in turn and '"name":"Budget"' not in turn and '"name":"Actual"' not in turn


def test_one_committees_spending_has_no_picture(visit):
    turn = _turn(_ask(visit("treasurer"), CONSULTING))
    assert 'class="chart"' not in turn


@pytest.mark.parametrize("blank", ["", "   ", "\n\t"])
def test_an_empty_question_asks_nothing(visit, blank):
    answer = _ask(visit("treasurer"), blank)
    assert answer.status_code == 200 and '<article class="turn"' not in answer.text


def test_a_question_is_shown_as_text_never_as_markup(visit):
    turn = _turn(_ask(visit("treasurer"), '<script>alert(1)</script> **bold** how much did <b>Consulting</b> spend?'))
    assert "<script>alert(1)</script>" not in turn and "&lt;script&gt;alert(1)&lt;/script&gt;" in turn
    assert "<b>Consulting</b> spend" not in turn


def test_a_long_question_is_cut_and_its_spaces_tidied(visit):
    turn = _turn(_ask(visit("treasurer"), "how   much\n did Consulting spend " + "x" * 400))
    asked = _text(re.search(r'<p class="turn-q">(.*?)</p>', turn, re.S).group(1)).removeprefix("You asked: ")
    assert asked.startswith("how much did Consulting spend x") and len(asked) == page.MOST_QUESTION


def test_an_answers_markdown_is_set_and_escaped():
    said = str(page.say("**Membership, Fall 2026**  \nSpent `$5` of <b>$10</b>  \nlast line\n\nA second & final paragraph."))
    assert said == ("<p><b>Membership, Fall 2026</b><br>Spent <code>$5</code> of &lt;b&gt;$10&lt;/b&gt;<br>last line</p>"
                    "<p>A second &amp; final paragraph.</p>")
    assert str(page.say(None)) == "" and str(page.say("one\ntwo")) == "<p>one two</p>"


def test_a_long_table_shows_its_first_fifty_rows_and_says_so():
    table = page._table(pd.DataFrame({"Details": [f"row {n}" for n in range(60)], "Amount": [float(n) for n in range(60)]}))  # noqa: SLF001
    assert len(table["rows"]) == 50 and table["more"] == 10
    assert table["rows"][3][1] == {"text": "$3.00", "num": True, "label": "Amount", "wrap": False}
    assert table["rows"][3][0] == {"text": "row 3", "num": False, "label": "Details", "wrap": True}
    assert page._table(None) is None and page._table(pd.DataFrame()) is None  # noqa: SLF001


def test_a_tables_blanks_and_dates_are_readable():
    table = page._table(pd.DataFrame({"Date": [pd.Timestamp("2026-12-08")], "Email": [""], "Budget": [None], "% Spent": [48.0952],  # noqa: SLF001
                                      "Transactions": [12.0]}))
    assert [cell["text"] for cell in table["rows"][0]] == ["Dec 8, 2026", "—", "—", "48.1%", "12"]
    assert [column["name"] for column in table["columns"]] == ["Date", "Email", "Budget", "% spent", "Transactions"]


def test_the_page_to_check_on_is_a_link_only_where_the_reader_can_open_it():
    assert page._source(PEOPLE["treasurer"], "Dues → Roster") == {"path": "Dues → Roster", "href": "/dues/roster"}  # noqa: SLF001
    assert page._source(PEOPLE["member"], "Dues → Roster") == {"path": "Dues → Roster", "href": None}  # noqa: SLF001
    assert page._source(PEOPLE["member"], "My Committee")["href"] is None  # noqa: SLF001
    assert page._source(PEOPLE["vp"], "My Transactions")["href"] == "/committee/transactions"  # noqa: SLF001
    assert page._source(PEOPLE["vp"], "Transactions → All transactions")["href"] is None  # noqa: SLF001
    assert page._source(PEOPLE["treasurer"], "A page nobody wrote down") == {"path": "A page nobody wrote down", "href": None}  # noqa: SLF001
    assert page._source(PEOPLE["treasurer"], None) is None  # noqa: SLF001


def test_every_page_the_assistant_can_name_has_an_address_here():
    from ais_fmd.domain import assistant_pages
    import nav

    assert set(page.PLACES) == {info.name for info in assistant_pages.PAGES}
    routes = {tab.route for entry in nav.PAGES + nav.VP_ONLY for tab in entry.tabs}
    for name, (key, route) in page.PLACES.items():
        assert key in nav.BY_KEY and route in routes, name


def test_with_no_transactions_there_is_nothing_to_ask(visit, monkeypatch):
    real = page.context_for

    def nothing(identity):
        context = real(identity)
        context.transactions = context.transactions.iloc[0:0]
        return context

    monkeypatch.setattr(page, "context_for", nothing)
    answer = _ask(visit("treasurer"), CONSULTING)
    assert answer.status_code == 200 and "No data to ask about yet" in answer.text
    assert '<article class="turn"' not in answer.text and 'name="q"' not in answer.text


def test_asking_changes_nothing(visit):
    before = repo.load_bundle().transactions.shape
    audit = len(repo.load_audit())
    for question in (CONSULTING, UNPAID, "Summarize this semester's finances"):
        _ask(visit("treasurer"), question)
    assert repo.load_bundle().transactions.shape == before and len(repo.load_audit()) == audit


@pytest.mark.parametrize("method", ["post", "put", "delete"])
def test_the_assistant_takes_no_writes(visit, method):
    assert getattr(visit("treasurer"), method)(HERE).status_code == 405
