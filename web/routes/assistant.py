"""
Assistant (`ais_fmd/views/Assistant.py`): questions about the finances, answered by
named tools that compute over the data.

  GET /assistant      ?q=<question>    the page, with that question answered

Everyone opens it. Nothing here decides who sees what: `ais_fmd.domain.assistant.run_tool`
does, from the role and committee of whoever is signed in (never from the question, or
from anything in the address). A member gets organisation-wide totals; a VP their own
committee's figures and nobody else's; the treasurer, the President and the Admin
everything, including who has not paid dues.

No model is contacted, here or on the Streamlit page: the shared module picks the tool
with a keyword router (`answer_question`), and no other chooser exists in the code. The
page writes nothing.

Asking is a GET, so an answer has an address. With scripts on, each question's answer
is added under the last, as Streamlit keeps a conversation for the session; without,
the page shows the one question the address holds.
"""

from __future__ import annotations

import re
from urllib.parse import urlencode

import pandas as pd
from fastapi import APIRouter, Depends, Request
from markupsafe import Markup, escape

import charts as draw
import data
import identity as who
import nav
import render
from ais_fmd.auth import Identity, Role
from ais_fmd.config.categories import committee_name
from ais_fmd.data import repositories as repo
from ais_fmd.domain import assistant
from ais_fmd.domain import assistant_pages as pages
from ais_fmd.domain import roster as roster_domain
from ais_fmd.domain.money import format_currency
from ais_fmd.domain.terms import term_id_for_semester
from ais_fmd.ui import charts, theme

router = APIRouter()
ROUTE = "/assistant"
_gate = who.tab("assistant", ROUTE)

MOST_QUESTION = 300
MOST_ROWS = 50          # of an answer's table, as on Streamlit

ROLE_NAMES = {Role.MEMBER: "member", Role.OFFICER: "officer", Role.TREASURER: "treasurer",
              Role.PRESIDENT: "president", Role.ADMIN: "admin"}

EXAMPLES = {
    "officer": ("Catch me up on my committee", "How much is left in my budget?", "What did my committee spend this month?",
                "Show me my committee's latest charges", "How much in dues have we collected this semester?",
                "Where can I see my committee's budget?"),
    "everything": ("Summarize this semester's finances", "Which committees are over budget?",
                   "How much has Consulting spent this month?", "Who hasn't paid dues yet?",
                   "Show me all transactions over $500", "Where do I upload a bank statement?"),
    "member": ("How much of the budget has been spent this semester?", "How much in dues have we collected this semester?",
               "What was our total income this month?", "Where do I see unpaid dues?",
               "Where can I find the list of transactions?", "How does this semester compare to last semester?"),
}

# Where each page the assistant can name is on this site: (page, the view inside it).
PLACES = {
    "Home": ("home", "/"), "Dues": ("dues", "/dues"), "Roster": ("dues", "/dues/roster"),
    "Transactions": ("transactions", "/transactions"), "Needs attention": ("transactions", "/transactions/review"),
    "Import": ("transactions", "/transactions/import"), "Events": ("events", "/events"), "Planner": ("planner", "/planner"),
    "Assistant": ("assistant", "/assistant"), "Help": ("assistant", "/assistant/help"),
    "My Committee": ("committee", "/committee"), "My Transactions": ("my-transactions", "/committee/transactions"),
    "My Plan": ("my-plan", "/committee/plan"), "Reconciliation": ("reconciliation", "/reconciliation"),
    "Alerts & Reports": ("alerts", "/alerts"), "Data Quality": ("alerts", "/alerts/data-quality"),
    "Treasury": ("treasury", "/treasury"), "Audit Log": ("settings", "/settings/audit"),
}
_BY_PATH = {page.path: page.name for page in pages.PAGES}

_MONEY = {"Budget", "Spent", "Remaining", "Amount", "Income", "Expenses", "Net"}
_NUMBERS = _MONEY | {"% Spent", "Transactions"}
_HEADINGS = {"Committee_Name": "Committee", "% Spent": "% spent"}
_LONG = {"Details"}     # columns whose text wraps rather than widening the table
_CODE = re.compile(r"`([^`]+)`")
_BOLD = re.compile(r"\*\*([^*]+)\*\*")


def scope_of(identity: Identity) -> assistant.Scope:
    """Who is asking, as the shared module is told: the role, and a VP's own committee."""
    return assistant.Scope(role=ROLE_NAMES[identity.role], committee=committee_name(identity.committee_id) or None)


def _text(value: object) -> str:
    return "" if value is None or (isinstance(value, float) and pd.isna(value)) else str(value)


def _members_for(scope: assistant.Scope, terms: pd.DataFrame, semester: str | None) -> dict[str, list]:
    """The stored roster for one term. Only ever loaded for someone who sees every committee."""
    if not semester or not scope.sees_every_committee:
        return {}
    term_id = term_id_for_semester(terms, semester)
    stored = repo.load_members(term_id) if term_id else pd.DataFrame()
    members = [
        roster_domain.Member(
            full_name=_text(row.get("full_name")), match_key=_text(row.get("match_key")),
            alt_keys=tuple(p.strip() for p in _text(row.get("alt_keys")).split(",") if p.strip()),
            preferred_name=_text(row.get("preferred_name")), claims_paid=bool(row.get("claims_paid") or 0))
        for row in stored.to_dict("records")
    ]
    return {semester: members} if members else {}


def context_for(identity: Identity) -> assistant.Context:
    bundle = repo.load_bundle()
    scope = scope_of(identity)
    context = assistant.Context(transactions=bundle.transactions, budgets=bundle.budgets, terms=bundle.terms, scope=scope)
    context.members = _members_for(scope, bundle.terms, assistant.current_semester(context))
    return context


def examples_for(scope: assistant.Scope) -> tuple[str, ...]:
    return EXAMPLES["officer" if scope.role == "officer" else "everything" if scope.sees_every_committee else "member"]


def say(text: object) -> Markup:
    """
    An answer's text as HTML. The tools write a little Markdown, which Streamlit
    renders: **bold**, `code`, and a line ending in two spaces breaks there.
    Everything is escaped first, so nothing in an answer can become a tag.
    """
    blocks = []
    for block in re.split(r"\n\s*\n", str(text or "").strip()):
        lines = [line for line in block.split("\n") if line.strip()]
        if not lines:
            continue
        parts = []
        for position, line in enumerate(lines):
            inner = _BOLD.sub(r"<b>\1</b>", _CODE.sub(r"<code>\1</code>", str(escape(line.strip()))))
            last = position == len(lines) - 1
            parts.append(inner + ("" if last else "<br>" if line.endswith("  ") else " "))
        blocks.append("<p>" + "".join(parts) + "</p>")
    return Markup("".join(blocks))


def _cell(column: str, value: object) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "—"
    if column in _MONEY:
        try:
            return format_currency(float(value))
        except (TypeError, ValueError):
            return str(value)
    if column == "% Spent":
        try:
            return f"{float(value):.1f}%"
        except (TypeError, ValueError):
            return str(value)
    if isinstance(value, pd.Timestamp):
        return f"{value:%b} {value.day}, {value.year}"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip() or "—"


def _table(frame: pd.DataFrame | None) -> dict | None:
    if frame is None or frame.empty:
        return None
    shown = frame.head(MOST_ROWS)
    columns = [str(c) for c in shown.columns]
    return {
        "columns": [{"name": _HEADINGS.get(c, c), "num": c in _NUMBERS} for c in columns],
        "rows": [[{"text": _cell(c, row[c]), "num": c in _NUMBERS, "label": _HEADINGS.get(c, c), "wrap": c in _LONG} for c in columns]
                 for row in shown.to_dict("records")],
        "more": len(frame) - len(shown),
    }


def _chart(answer: assistant.Answer) -> tuple[dict | None, str]:
    """The picture Streamlit draws under an answer of this kind, and what it shows."""
    table = answer.table
    if answer.status != assistant.ANSWERED or table is None or table.empty:
        return None, ""
    hint = answer.chart_hint
    if hint == "committee_spending" and "Committee_Name" in table.columns and len(table) > 1:
        return draw.draw(lambda t: charts.ranked_bar(table, label_column="Committee_Name", value_column="Spent",
                                                     color=theme.active().expense)), "Spending by committee, largest first"
    if hint == "budget":
        return draw.draw(lambda t: charts.budget_bullet(table)), "Each committee's spending against its budget"
    if hint == "income":
        return draw.draw(lambda t: charts.ranked_bar(table, label_column="Category", value_column="Amount",
                                                     color=theme.active().income)), "Income by source, largest first"
    if hint == "comparison":
        compared = table.rename(columns={"Expenses": "Spent"})
        compared["Budget"] = compared["Income"]
        return draw.draw(lambda t: _named(charts.trend_bars(compared[["Semester", "Budget", "Spent"]]))), "Income and spending, term by term"
    return None, ""


# The shared chart is the budget-against-actual one, borrowed for income against spending.
# Streamlit shows it with the borrowed chart's labels; here the bars say what they are.
_NAMES = {"Budget": ("Income", "Income"), "Actual": ("Expenses", "Expenses"), "Over budget": ("Spent more than came in", "")}


def _named(figure):
    for trace in figure.data:
        name, hover = _NAMES.get(trace.name, (trace.name, ""))
        trace.name = name
        if hover:
            trace.hovertemplate = hover + ": $%{y:,.2f}<extra></extra>"
    return figure


def _source(identity: Identity, path: str | None) -> dict | None:
    """The page an answer says to check it on: a link where this reader can open that page here."""
    if not path:
        return None
    place = PLACES.get(_BY_PATH.get(path, ""))
    href = nav.way_to(identity, *place) if place else None
    return {"path": path, "href": href if place and href == place[1] else None}


def turn(identity: Identity, question: str, context: assistant.Context) -> dict:
    """One question and its answer, ready for the template."""
    answer = assistant.answer_question(question, context)
    figure, shows = _chart(answer)
    shown = {k: v for k, v in answer.arguments.items() if k != "topic"}
    return {
        "question": question, "text": say(answer.text), "status": answer.status, "tool": answer.tool,
        "arguments": ", ".join(f"{name}: {', '.join(map(str, value)) if isinstance(value, (list, tuple)) else value}"
                               for name, value in shown.items()),
        "source": _source(identity, answer.source), "table": _table(answer.table), "chart": figure, "chart_says": shows,
    }


@router.get(ROUTE)
def page(request: Request, identity: Identity = Depends(_gate)):
    data.backend()
    context = context_for(identity)
    question = " ".join(str(request.query_params.get("q") or "").split())[:MOST_QUESTION]
    empty = context.transactions.empty
    return render.page(request, "assistant.html", {
        "empty": empty,
        "examples": [] if empty else [{"text": e, "href": f"{ROUTE}?{_query(e)}"} for e in examples_for(context.scope)],
        "question": question,
        "turn": turn(identity, question, context) if question and not empty else None,
        "tools": assistant.tool_catalogue().to_dict("records"),
        "plotly_src": draw.PLOTLY_SRC,
        "most": MOST_QUESTION,
    })


def _query(question: str) -> str:
    return urlencode({"q": question})
