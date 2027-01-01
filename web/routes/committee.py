"""
My Committee: one committee's budget, spending and history (`ais_fmd/views/Officer.py`).

  GET /committee           the page
  GET /committee/report    the printable one-page report, as a file

Which committee is decided here, on the server, before anything is read. A VP gets
the committee on their profile and nothing else: `?committee=` naming another is
refused (identity.lines_for), on the page and on the report alike. A treasurer or
the President may pick any committee, and the choice lives in the address with the
semester (`?committee=5&semester=Fall+2026`).

Every figure comes from the domain functions the Streamlit page calls, in the same
order. Its HTML panels (`ais_fmd/ui/committee_panels.py`) are drawn by the template
here instead: that module imports Streamlit's components.
"""

from __future__ import annotations

from datetime import datetime
from urllib.parse import urlencode

import pandas as pd
from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

import apart
import attendance
import charts as draw
import data
import identity as who
import memo
import nav
import planpace
import render
import rough
from ais_fmd.auth import Identity, Role
from ais_fmd.config import vp_committees
from ais_fmd.config.categories import BUDGETED_COMMITTEE_IDS, committee_name
from ais_fmd.data import repositories as repo
from ais_fmd.domain import budgets as budget_domain
from ais_fmd.domain import committee_plan as plan_domain
from ais_fmd.domain import committee_report, exports, member_payments, spend_kinds, vp_history, vp_metrics
from ais_fmd.domain import flags as flags_domain
from ais_fmd.domain.money import format_currency
from ais_fmd.domain.terms import (
    attach_semester,
    date_range_for_semester,
    default_semester,
    ordered_semesters,
)
from ais_fmd.ui import committee_charts
from freshterm import is_fresh, opens_on, term_over, today

router = APIRouter()
_gate = who.tab("committee", "/committee")

MAX_UPDATES = 5      # flag updates listed at once; the rest are on My Transactions
PACE_HEIGHT = 360
# Status from `vp_metrics.status_for` -> the tone the tiles and the bar take.
TONES = {"on track": "ok", "approaching": "warn", "over": "over"}
PILLS = {"on track": "ontrack", "approaching": "warn", "over": "over"}


# --- Whose committee --------------------------------------------------------------------


def _scope(identity: Identity, request: Request) -> tuple[int | None, bool]:
    """
    (the committee this request is about, whether this person may pick another).

    `lines_for` is the refusal: a VP who names a line their committee does not own
    never gets past it. After it, a VP's committee is the one on their profile,
    whatever the address said.
    """
    raw = request.query_params.get("committee", "")
    asked = int(raw) if raw.isdigit() else None
    who.lines_for(identity, asked)
    can_choose = identity.can(Role.TREASURER)
    if not can_choose:
        return identity.committee_id, False
    if asked in BUDGETED_COMMITTEE_IDS:
        return asked, True
    own = identity.committee_id
    return (own if own in BUDGETED_COMMITTEE_IDS else BUDGETED_COMMITTEE_IDS[0]), True


def _semester(request: Request, identity: Identity, bundle, semesters: list[str]) -> str:
    asked = request.query_params.get("semester")
    return asked if asked in semesters else opens_on(identity, bundle)


# --- The small pieces -------------------------------------------------------------------


def _kind_bars(kinds: pd.DataFrame, colour: str):
    """
    The shared chart, made to fit a phone: "$1,128 · 44%" beside the longest bar ran off
    the card at 375px. A kind's bracketed half goes on a second line, which gives the bars
    a third more width, and the longest bar stops at half of it, leaving the amount its room.
    """
    narrow = kinds.assign(Kind=kinds["Kind"].str.replace(" (", "<br>(", regex=False))
    figure = committee_charts.kind_bars(narrow, colour)
    figure.update_xaxes(range=[0, float(kinds["Amount"].max()) * 2.0])
    return figure


def _whole(amount: float) -> str:
    # Whole dollars: three tiles side by side cut cents-wide figures off.
    return f"{'-' if amount < 0 else ''}${abs(amount):,.0f}"


def _pct(value) -> str:
    return "—" if value is None or pd.isna(value) else f"{value:.0f}%"


def _or_none(load, *args):
    """A loader's frame, or None when this deployment cannot store that yet (no such table)."""
    try:
        return load(*args)
    except Exception:  # noqa: BLE001 - a missing table is a deployment state, not an error
        return None


# --- Between terms: what comes next -------------------------------------------------------


def ahead(identity: Identity, bundle, committee_id: int, semester: str) -> dict | None:
    """
    For a VP between terms: the next semester's events to plan (My Plan), and how far that has got.

    Only for the VP's own committee, on the term that just ended or on the one after it while it has no charges
    yet, which is where the page opens (`freshterm`). An older term has nothing next.
    """
    if not identity.committee_scoped or identity.committee_id != committee_id:
        return None
    fresh = is_fresh(identity, bundle, semester)
    if not fresh and (semester != default_semester(bundle.transactions, bundle.terms) or not term_over(bundle.terms, semester)):
        return None
    coming = semester if fresh else plan_domain.next_semester_name(semester)
    if coming is None:
        return None
    own = (int(committee_id),)
    steps = []

    to_plan = nav.way_to(identity, "my-plan", "/events/plan")
    planned = _or_none(repo.load_planned_events, own, coming)
    if to_plan and planned is not None:
        cost = 0.0 if planned.empty else float(pd.to_numeric(planned["estimated_cost"], errors="coerce").fillna(0).sum())
        count = len(planned)
        steps.append({
            "title": "Plan your events", "done": count > 0,
            "state": (f"{count} {'event' if count == 1 else 'events'} planned, about {format_currency(cost)}."
                      if count else "Nothing planned yet. The planner suggests events from what your committee did before."),
            "href": f"{to_plan}?{urlencode({'semester': coming})}", "action": "Open My Plan",
        })

    if not steps:
        return None
    window = date_range_for_semester(bundle.terms, semester)
    if fresh:
        start = pd.Timestamp(window[0])
        why = (f"{semester} {'starts' if start > today() else 'started'} {start:%b} {start.day}. "
               "Nothing is spent yet. Earlier semesters are in the Semester box above.")
    else:
        why = f"{semester} ended {pd.Timestamp(window[1]):%b %d}." if window is not None else f"{semester} is over."
    return {"title": f"Start here: {coming}" if fresh else f"Next: {coming}", "semester": coming, "steps": steps, "why": why}


def _came(identity: Identity, committee_id: int, semester: str) -> dict | None:
    """For a VP: today's event to count people into, or how many past ones have no number yet."""
    if not identity.committee_scoped or identity.committee_id != committee_id or not attendance.may_record(identity):
        return None
    try:
        sheet = attendance.open_sheet(identity, attendance.Asked(semester=semester))
    except Exception:  # noqa: BLE001 - a nudge is never a reason to break the page it is on
        return None
    if sheet.semester != semester:
        return None
    if sheet.now:
        return {"lead": "Today:", "text": f"{sheet.now[0].title}.", "action": "Count who comes", "href": sheet.asked.href()}
    if sheet.missing:
        count = len(sheet.missing)
        return {"lead": f"{count} {'event needs' if count == 1 else 'events need'} a number", "text": "of how many came.",
                "action": "Add attendance", "href": sheet.asked.href()}
    return None


def _updates(transactions: pd.DataFrame, line_ids: tuple[int, ...]) -> dict | None:
    """What happened to charges this committee flagged, and charges moved into it."""
    own, arrivals = _or_none(repo.load_flags, line_ids), _or_none(repo.load_flags_moved_into, line_ids)
    if own is None and arrivals is None:
        return None
    updates = flags_domain.notifications(own, arrivals, transactions, line_ids, today=pd.Timestamp.today().normalize())
    if updates.empty:
        return None
    good = {flags_domain.MOVED_OUT, flags_domain.ARRIVED}
    rows = [
        {
            "headline": update["headline"],
            "charge": f"{pd.Timestamp(update['transaction_date']):%b %d, %Y}  ·  "
                      f"{format_currency(update['amount'])}  ·  {str(update['details'])[:48]}",
            "reply": update["reply"],
            "good": update["kind"] in good,
        }
        for _, update in updates.head(MAX_UPDATES).iterrows()
    ]
    more = f"Showing the latest {MAX_UPDATES} of {len(updates)}. Everything is on My Transactions." if len(updates) > MAX_UPDATES else ""
    return {"rows": rows, "more": more, "count": len(updates)}


def _budget_card(position: dict, status: str, elapsed: float | None, left_at_end: float | None, guess) -> dict:
    """
    The whole budget in one card, each figure on it once (Mason, 2026-12-23: the tiles and the tall bar beside
    them said the same things twice). What is left leads; a bar is filled to the share spent, with a mark
    at how much of the term has passed.
    """
    percent, tone = position["percent"], TONES.get(status, "muted")
    figures = [
        {"label": "Rough budget" if guess else "Budget", "value": _whole(position["budget"]), "tone": "", "tip": ""},
        {"label": "Spent", "value": _whole(position["spent"]), "tone": "", "tip": ""},
    ]
    if left_at_end is not None:
        figures.append({
            "label": "Left at term end" if left_at_end >= 0 else "Over at term end", "value": _whole(abs(left_at_end)),
            "tone": "over" if left_at_end < 0 else "",
            "tip": "An estimate. It assumes you keep spending at the pace you have so far.",
        })
    return {
        "tone": tone,
        "pill": {"label": status, "kind": PILLS.get(status, "muted")},
        "left": _whole(position["remaining"]), "left_tone": "over" if position["remaining"] < 0 else tone,
        "figures": figures,
        "percent": _pct(percent),
        "fill": 0.0 if percent is None else max(0.0, min(percent, 100.0)),
        "pace": None if elapsed is None else min(max(elapsed, 0.0), 100.0),
        "elapsed": None if elapsed is None else f"{elapsed:.0f}%",
    }


def _comparison(past: vp_history.PastComparison, status: str) -> list[dict]:
    """
    The table's rows: this term, then past terms. Each past row's bar carries a mark
    at where this term is now, so ahead or behind reads down the column.
    """
    current = past.current_percent
    values = [current, *past.table["Of its budget"].tolist()]
    scale = max([100.0] + [v for v in values if v is not None and v == v])

    def width(value) -> float:
        return 0.0 if value is None or pd.isna(value) else max(0.0, min(value / scale * 100, 100.0))

    rows = [{
        "term": past.semester, "now": True, "same_season": False, "tone": TONES.get(status, ""),
        "spent": format_currency(past.current_spent), "percent": _pct(current), "width": width(current),
        "mark": None, "ended": "Still going",
    }]
    for _, row in past.table.iterrows():
        rows.append({
            "term": row["Semester"], "now": False, "same_season": bool(row["Same season"]), "tone": "",
            "spent": format_currency(row["Spent by this point"]), "percent": _pct(row["Of its budget"]),
            "width": width(row["Of its budget"]),
            "mark": None if current is None else min(current / scale * 100, 100.0),
            "ended": _pct(row["Ended the term at"]),
        })
    return rows


def _past(bundle, line_ids, semester, through, status) -> dict | None:
    """Where this committee stood at the same point in earlier terms, when there is something to say."""
    today = pd.Timestamp.today().normalize()
    past = vp_history.same_point_in_past_terms(
        bundle.transactions, bundle.budgets, bundle.terms, line_ids, semester, through=through, today=today,
    )
    if past is None:
        return None
    usual = vp_history.compare_to_usual(past)
    tag = vp_history.VERDICT_TAGS.get(usual["verdict"]) if usual else None
    kind = {"more": "approaching", "same": "ontrack", "less": "ontrack"}.get(usual["verdict"] if usual else "", "muted")
    # A bare column of percentages says nothing about what they are of.
    # Once the term is over, "by now" and "by its last day" are the same figures: one column says it.
    over = past.elapsed_percent >= 100
    plain = "Every percentage is a share of that term's own budget: 50% means half of it was spent. " + (
        f"{past.semester} is over, so these are whole terms side by side." if over
        else f"“By this point” is {past.elapsed_percent:.0f}% of the way through the term, where {past.semester} is now.")
    return {
        "tag": {"label": tag, "kind": kind} if tag else None,
        "sentence": vp_history.short_sentence(past),
        "plain": plain,
        "over": over,
        "rows": _comparison(past, status),
        "measured": f"Measured as of {past.as_of:%b} {past.as_of.day} (the earlier of today and the latest charge "
                    "on record). The line on each past bar is where this term is now: a bar that stops short "
                    "of it spent more slowly.",
    }


# --- The page ---------------------------------------------------------------------------


def _body(identity: Identity, bundle, committee_id: int, semester: str) -> dict:
    """Everything under the pickers, for one committee and one term."""
    # A committee can own several budget lines. Everything is about all of them together.
    line_ids = vp_committees.budget_ids_for(committee_id)
    line_names = [committee_name(cid) for cid in line_ids]
    chosen_name = vp_committees.title_for(committee_id)
    transactions = bundle.transactions
    # No budget yet: everything below is measured against a rough one, and says so.
    bundle, guess = rough.fill(bundle, committee_id, semester)

    uploaded = repo.load_uploaded_files()
    freshness = vp_metrics.data_freshness(transactions, uploaded)
    fresh = is_fresh(identity, bundle, semester)
    body = {
        "title": chosen_name,
        "ahead": ahead(identity, bundle, committee_id, semester),
        "came": _came(identity, committee_id, semester),
        "freshness": vp_metrics.freshness_text(transactions, uploaded),
        "empty": None,
    }

    # Scope: this committee's rows only, before anything is computed.
    mine = transactions if transactions.empty else transactions[transactions["budget_category"].isin(line_ids)]
    scoped = attach_semester(mine, bundle.terms)
    scoped = scoped[scoped["Semester"] == semester]

    summary = budget_domain.budget_vs_actual(transactions, bundle.budgets, bundle.terms, semester)
    lines = summary[summary["Committee_Name"].isin(line_names)]
    if lines.empty:
        body["empty"] = (
            f"No budget or spending recorded for {chosen_name} in {semester}",
            "Ask the treasurer to set an allocation for this term.",
        )
        return body

    # --- Headline
    position = vp_metrics.rollup(summary, line_names)
    status = vp_metrics.status_for(position["percent"], position["spent"])
    # Pace: money used against the share of the term that has passed.
    elapsed = vp_metrics.term_elapsed_percent(bundle.terms, semester)
    projected = vp_metrics.projected_spend(position["spent"], elapsed) if elapsed else None
    left_at_end = None if projected is None else position["budget"] - projected

    # --- Where the money went, and the pace
    spending = scoped if scoped.empty else scoped[~budget_domain.is_transfer(scoped)]
    kinds = spend_kinds.kind_split(spending)
    stores = [k for k in kinds["Kind"] if k in set(spend_kinds.BIG_STORES.values())]
    window = date_range_for_semester(bundle.terms, semester)
    pace, plan_says = None, ""
    if window is not None:
        term_start, term_end = window
        so_far = vp_metrics.cumulative_spend(scoped, term_start, term_end, freshness["through"])
        today = pd.Timestamp.today().normalize()
        # The same line as on Home, for this committee's own plan. A term that is over has nothing ahead of it.
        plan = planpace.load(tuple(line_ids), semester, today.date()) if today <= term_end else None
        # It starts where the solid line ends, so the two always meet.
        spent_now = float(so_far["spent"].iloc[-1]) if not so_far.empty else 0.0
        line = plan.line(spent_now, today.date(), term_start.date(), term_end.date()) if plan and plan.total else []
        plan_says = planpace.says(plan, spent_now, position["budget"])

        def pace_chart(t):
            figure = committee_charts.pace_chart(so_far, position["budget"], term_start, term_end, today=today)
            if line and figure.data:
                planpace.draw_on(figure, line, t)
            return figure

        pace = draw.draw(pace_chart, height=PACE_HEIGHT)

    # Formal, merch and Passport: why Spent is less than the charges add up to.
    away = apart.table(bundle, line_ids, committee_id, semester)
    paid = member_payments.sentence(scoped)
    body.update({
        "semester": semester,
        "paid": paid, "apart": away,
        "extra": apart.extra(scoped) if position["surplus"] else "",
        "rough": rough.says(guess, chosen_name) if guess else "",
        "budget": _budget_card(position, status, elapsed, left_at_end, guess),
        "over": (
            f"{chosen_name} is over its {'rough budget' if guess else 'allocation'} by {format_currency(abs(position['remaining']))}. "
            "Speak to the treasurer before committing anything further."
            if status == "over" else ""
        ),
        "updates": None if fresh else _updates(transactions, line_ids),
        # Seven bars fit beside the pace chart; the smallest kinds are added into the last one,
        # and the fold under the pair lists every kind (staging #74).
        "kinds": None if kinds.empty else draw.draw(
            lambda t: _kind_bars(spend_kinds.fold_small(kinds, spend_kinds.FOLD_TO), committee_charts.committee_color(committee_id))
        ),
        "all_kinds": [
            {"kind": row["Kind"], "amount": float(row["Amount"]), "charges": int(row["Charges"]),
             "share": f"{row['Share']:.0f}%"}
            for _, row in kinds.iterrows()
        ] if len(kinds) > spend_kinds.FOLD_TO else [],
        "kinds_note": "Grouped by what the merchant sells."
        + (" The small kinds are added together in the last bar." if len(kinds) > spend_kinds.FOLD_TO else "") + (
            f" {', '.join(stores)} {'is' if len(stores) == 1 else 'are'} shown by name: a big-store receipt "
            "could be food, drinks or supplies, and the bank doesn't say which." if stores else ""
        ) + (" These are the full charges, with the ones kept out of the budget." if away else ""),
        "pace": pace, "pace_says": plan_says,
        # A committee that owns several budget lines keeps a per-line breakdown. None do today.
        "by_line": [
            {"line": row["Committee_Name"], "budget": float(row["Budget"]), "spent": float(row["Spent"]),
             "percent": "—" if pd.isna(row["% Spent"]) else f"{row['% Spent']:.1f}%", "status": row["Status"]}
            for _, row in lines.iterrows()
        ] if len(line_names) > 1 else [],
        "past": _past(bundle, line_ids, semester, freshness["through"], status),
    })
    return body


@router.get("/committee")
def committee(request: Request, identity: Identity = Depends(_gate)):
    committee_id, can_choose = _scope(identity, request)
    data.backend()  # sample mode: makes sure the sample database exists before the first read
    bundle = repo.load_bundle()
    semesters = ordered_semesters(bundle.terms)
    context: dict = {"can_choose": can_choose, "empty": None, "plotly_src": draw.PLOTLY_SRC}
    if not semesters:
        context["empty"] = ("No terms defined", "")
    elif committee_id is None:
        # No picker for an officer with no committee: a picker would let them open any
        # committee, which is the one thing this page exists to prevent.
        context["empty"] = ("No committee assigned to your account", "Ask the treasurer to add your email under Officer Access.")
    else:
        semester = _semester(request, identity, bundle, semesters)
        query = {"semester": semester, **({"committee": committee_id} if can_choose else {})}
        context.update({
            "semesters": semesters, "semester": semester, "committee_id": committee_id,
            "committees": [{"id": cid, "name": committee_name(cid)} for cid in BUDGETED_COMMITTEE_IDS],
            # The same for everyone with this role and committee until the data changes (memo.py). What depends on
            # who is looking is their role and their committee, and both are in the key.
            "b": memo.kept(("committee.body", identity.role, identity.committee_id, committee_id, semester, today()),
                           lambda: _body(identity, bundle, committee_id, semester)),
            "report_href": "/committee/report?" + urlencode(query),
        })
    return render.page(request, "committee.html", context)


@router.get("/committee/report")
def report(request: Request, identity: Identity = Depends(_gate)):
    """
    The one-page report, as a file that opens in any browser and prints to PDF.
    Built by a function that does its own scoping from the committee decided here.
    """
    committee_id, _ = _scope(identity, request)
    data.backend()
    bundle = repo.load_bundle()
    semesters = ordered_semesters(bundle.terms)
    if committee_id is None or not semesters:
        raise who.Refused("There is no report to make.", "A committee report needs a committee and a term.", status=404)
    semester = _semester(request, identity, bundle, semesters)
    note = vp_metrics.freshness_text(bundle.transactions, repo.load_uploaded_files())
    bundle, guess = rough.fill(bundle, committee_id, semester)
    if guess:
        note = f"Rough budget: {rough.says(guess, vp_committees.title_for(committee_id))} {note}"
    html = committee_report.build_for_committee(
        bundle.transactions, bundle.budgets, bundle.terms, committee_id, semester,
        generated=datetime.now(),
        data_note=note,
        sandbox=data.SOURCE == "sample",
    )
    name = f"{exports.slug(vp_committees.title_for(committee_id))}_{exports.slug(semester)}_report.html"
    return Response(html, media_type="text/html", headers={"Content-Disposition": f'attachment; filename="{name}"'})
