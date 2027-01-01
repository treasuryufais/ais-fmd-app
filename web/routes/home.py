"""
Home: now and next, then the term in detail (`ais_fmd/views/Home.py`).

  GET /               the page

Every figure comes from the same domain functions the Streamlit page calls, in the
same order, through the same repository loaders. One Semester picker beside the
greeting sets the term for every number on the page (staging #74); it lives in the
address (`?semester=…`), so a view can be shared.

A VP has no Home (it shows every committee and the bank balance). They are sent to
their first page, as the Streamlit app does after sign-in.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

import charts as draw
import data
import identity as who
import memo
import nav
import planpace
import render
import treasury as treasury_view
from freshterm import is_fresh, opens_on
from ais_fmd.auth import Identity, Role
from ais_fmd.config.categories import BUDGETED_COMMITTEE_IDS, committee_name
from ais_fmd.data import repositories as repo
from ais_fmd.domain import alerts as alert_domain
from ais_fmd.domain import committee_plan
from ais_fmd.domain import dues as dues_domain
from ais_fmd.domain import pace
from ais_fmd.domain import roster as roster_domain
from ais_fmd.domain import sponsorship as sponsorship_domain
from ais_fmd.domain.money import format_currency, format_delta
from ais_fmd.domain.terms import default_semester, ordered_semesters, term_id_for_semester
from ais_fmd.ui import charts

router = APIRouter()

ANCHOR = "term-detail"
TODO_ROWS = 4        # rows shown in Needs you before "N more"
PAIR_HEIGHT = 340    # Committee budgets and Where the money went end level
# The club's clock. The Streamlit app greets by the server's hour, which on a host is UTC.
CAMPUS = ZoneInfo("America/New_York")


# --- The small pieces ------------------------------------------------------------------


def _metric(label: str, value: object, *, delta: object = None, inverse: bool = False,
            currency: bool = True, hero: bool = False, bars=None, bars_label: str = "", note: str | None = None) -> dict:
    """One KPI tile, formatted as `shell.metric` formats it."""
    shown = format_currency(value) if currency else (value if isinstance(value, str) else f"{value:,}")
    if currency:
        change = format_delta(delta)
    elif isinstance(delta, str):
        change = delta
    else:
        change = f"{delta:+,}" if delta else None
    up = bool(change) and not change.startswith(("-", "−"))
    return {
        "label": label, "value": shown, "delta": change, "up": up,
        # Spending more is not an improvement: `inverse` colours a rise as bad (F11).
        "good": up != inverse, "hero": hero, "bars": bars, "bars_label": bars_label, "note": note,
    }


def _pill(label: str, kind: str = "muted") -> dict:
    return {"label": label, "kind": {"on track": "ontrack"}.get(kind, kind)}


def _pace_rows(table: pd.DataFrame, fraction: float, rows: int = 3, held: dict[str, float] | None = None) -> dict:
    """
    "Committees to watch": the data behind `shell.pace_rows`, for the template to draw.

    `held` is the Treasurer's hidden buffer by committee name, passed only for the Treasurer and the
    President. With it, a committee past the budget its VP sees is told apart from one past its real budget.
    """
    out = []
    for row in table.head(rows).to_dict("records"):
        used = float(row["Used"])
        detail = f"{format_currency(float(row['Spent']))} of {format_currency(float(row['Budget']))}"
        runs_out = row.get("Runs out")
        if runs_out is not None and not pd.isna(runs_out) and used < 100:
            detail += f" · runs out {pd.Timestamp(runs_out):%b %d}"
        back = (held or {}).get(str(row["Committee_Name"]), 0.0)
        over = float(row["Spent"]) - float(row["Budget"])
        if used >= 100 and back and over <= back:
            detail += f" · over, inside the buffer ({format_currency(back - over)} of {format_currency(back)} left)"
        elif used >= 100 and back:
            detail += f" · truly over: past the real budget of {format_currency(float(row['Budget']) + back)}"
        elif used >= 100:
            detail += " · over budget"
        out.append({
            "name": str(row["Committee_Name"]), "used": used, "width": min(used, 100.0),
            "status": str(row["Status"]).replace(" ", ""), "detail": detail,
        })
    return {"rows": out, "mark": max(0.0, min(fraction * 100, 100.0))}


def _readout_column(figure, t) -> None:
    """
    Lifted from `ui/term_analysis.py`: move each bar's "91% · $7,584 of $8,300" out
    to an aligned column at the right edge, clear of the Term mark and the 100% line.
    """
    bars = figure.data[0]
    if not bars.text:
        return
    for name, text in zip(bars.y, bars.text):
        figure.add_annotation(
            x=1, xref="paper", y=name, yref="y", text=text, showarrow=False,
            xanchor="left", xshift=8, font=dict(color=t.INK_SOFT, size=12),
        )
    bars.update(text=None)
    figure.update_layout(margin=dict(l=8, r=165, t=28, b=8))
    figure.update_yaxes(tickfont=dict(color=t.INK, size=13))
    figure.update_xaxes(tickfont=dict(color=t.INK_SOFT, size=12))


# --- Needs you -------------------------------------------------------------------------


def _todo(identity: Identity, bundle, balances, semester: str) -> dict:
    """Alerts, then (for someone who can act on them) the data-quality chores."""
    items = []
    for alert in alert_domain.evaluate(bundle.transactions, bundle.budgets, bundle.terms, balances, semester=semester):
        code = alert.code.lower()
        if "budget" in code:
            href = f"#{ANCHOR}"          # the committee budgets section below
        elif "backlog" in code or "uncateg" in code:
            href = nav.way_to(identity, "transactions", "/transactions/review")
        elif "reconcil" in code:
            href = nav.way_to(identity, "reconciliation")
        elif "stale" in code:
            href = nav.way_to(identity, "transactions", "/transactions/import")
        else:
            href = nav.way_to(identity, "alerts", "/alerts")
        if href is None:
            continue                     # a page they cannot open: not theirs to work
        icon = {"critical": "error", "warning": "warning"}.get(alert.severity, "info")
        items.append({"title": alert.title, "detail": alert.detail, "icon": icon, "href": href})
    # A read-only President sees the alerts (the state of things) but is not handed the chores.
    if identity.can(Role.TREASURER) and not identity.read_only:
        items[:0] = _next_term(identity, bundle, semester)
        for issue in repo.run_quality_checks():
            if issue.severity in {"critical", "high", "medium"}:
                items.append({
                    "title": f"{issue.count:,} · {issue.title}",
                    "detail": f"{issue.severity} · open Data Quality to see the rows",
                    "icon": "rule", "href": nav.way_to(identity, "alerts", "/alerts/data-quality"),
                })
    if identity.read_only:
        # Nothing to act on: only the link down the page stays a link.
        for item in items:
            if not item["href"].startswith("#"):
                item["href"] = None
    return {
        "title": "Worth knowing" if identity.read_only else "Needs you",
        "pill": _pill(str(len(items)), "over" if items else "on track"),
        "shown": items[:TODO_ROWS],
        "more": max(len(items) - TODO_ROWS, 0),
        "more_href": nav.way_to(identity, "alerts"),
    }


def _between_terms(terms: pd.DataFrame, semester: str) -> bool:
    """The term's last day has passed."""
    clock = pace.term_clock(terms, semester)
    return clock is not None and clock.finished


def _next_term(identity: Identity, bundle, semester: str) -> list[dict]:
    """
    Between terms, for the treasurer: the next semester's budgets, while any is missing.

    Only once the latest term's last day has passed, and on the new term itself until its first charge is
    uploaded. VPs plan the next semester in the break, and until its budgets are set they plan against
    last year's figures.
    """
    if nav.way_to(identity, "treasury") is None:
        return []
    if is_fresh(identity, bundle, semester):
        coming = semester
    elif semester == default_semester(bundle.transactions, bundle.terms) and _between_terms(bundle.terms, semester):
        coming = committee_plan.next_semester_name(semester)
    else:
        coming = None
    gap = treasury_view.unbudgeted(bundle.terms, coming) if coming else None
    if gap is None:
        return []
    until = "VPs are planning against last year's figures until then"
    if gap["term"] is None:
        return [{"title": f"{coming} has no term or budgets yet", "detail": f"Add the term on Treasury, then set its budgets · {until}",
                 "icon": "event_upcoming", "href": "/treasury/terms#add"}]
    return [{
        "title": (f"No budgets set for {coming}" if gap["every"] else
                  f"{gap['count']} committee{'' if gap['count'] == 1 else 's'} without a budget for {coming}"),
        "detail": until if gap["every"] else f"{gap['names']} · {until}",
        "icon": "account_balance_wallet", "href": nav.way_to(identity, "treasury") + f"?term={gap['term']}",
    }]


# --- The top half: now and next ----------------------------------------------------------


def _part_of_day() -> str:
    hour = datetime.now(CAMPUS).hour
    return "morning" if hour < 12 else "afternoon" if hour < 18 else "evening"


def _budgeted(bundle, term_id: str | None) -> list[int]:
    """The committees with a budget this term, whose events a projection would be missing without a plan."""
    if bundle.budgets.empty or not term_id:
        return []
    rows = bundle.budgets[(bundle.budgets["termid"] == term_id) & (pd.to_numeric(bundle.budgets["budget_amount"], errors="coerce") > 0)]
    return sorted({int(i) for i in rows["committeeid"]} & set(BUDGETED_COMMITTEE_IDS))


def _overview(identity: Identity, bundle, semester: str, clock, prior: str | None, *, past: bool = False) -> dict:
    balances = repo.load_statement_balances()
    # The Treasurer and the President plan cash against the real budgets, hidden buffer included.
    # Everyone else's Home is worked out from the budgets they can see, and never reads the buffer.
    term_id = term_id_for_semester(bundle.terms, semester)
    knows = identity.can(Role.TREASURER)
    held = treasury_view.buffer(term_id)["held"] if knows and term_id else {}
    cash_budgets = treasury_view.real_budgets(bundle.budgets) if knows else bundle.budgets
    runway = pace.cash_runway(
        bundle.transactions, cash_budgets, bundle.terms, balances, clock, prior=prior,
        expected=sponsorship_domain.still_expected(bundle.transactions, bundle.terms, semester),
    )
    as_of = f" on {clock.end:%b} {clock.end.day}" if clock.finished and past else ""
    # Once the term is over nothing more is assumed spent: the balance is today's, plus sponsor money still owed.
    owed = f"{format_currency(runway.expected)} is still expected from sponsors. " if runway.expected else ""
    if runway.finished:
        outlook = f"{semester} is over, so no more spending is assumed. {owed}"
        ahead = "Once sponsors pay" if runway.expected else f"{semester} final"
    else:
        outlook = f"{owed}Likely range at term end {format_currency(runway.end_low)} to {format_currency(runway.end_high)}. "
        ahead = f"Projected {clock.end:%b %d}"

    budget_total = pace.budget_totals(bundle.budgets, bundle.terms).get(semester, 0.0)
    spent = pace.cumulative_by_day(bundle.transactions, bundle.terms, semester, measure="expenses", through_day=clock.day)
    prior_spent = pace.cumulative_by_day(bundle.transactions, bundle.terms, prior, measure="expenses") if prior else None
    expected = budget_total * clock.fraction
    actual = float(spent["Value"].iloc[-1]) if not spent.empty else 0.0
    ratio = actual / expected if expected else 0.0
    if not budget_total:
        status = _pill("no budget set")
    elif ratio <= 1.05:
        status = _pill("On pace", "on track")
    elif ratio <= 1.2:
        status = _pill("Ahead of pace", "approaching")
    else:
        status = _pill(f"{ratio:.1f}× pace", "over")

    committees = pace.committee_pace(bundle.transactions, bundle.budgets, bundle.terms, clock)
    # Where the term ends if the planned events cost what their plans say. A term that is over has nothing ahead of it.
    today = datetime.now(CAMPUS).date()
    plan = None if today > clock.end.date() else planpace.load(None, semester, today)
    line = plan.line(actual, today, clock.start.date(), clock.end.date()) if plan and plan.total else []

    def pace_chart(t):
        figure = charts.spend_pace(spent, prior_spent, clock, budget=budget_total, prior_label=prior)
        if line:
            planpace.draw_on(figure, [((day - clock.start.date()).days, value) for day, value in line], t)
        return figure

    summary = dues_domain.summarize(bundle.transactions, bundle.terms, semester)
    roster = repo.load_members(term_id) if term_id else None
    # Counted against the roster, as Dues counts it: somebody who paid and isn't on the roster is not one of its members.
    on_roster = None
    if roster is not None and not roster.empty:
        on_roster = roster_domain.reconcile(
            roster_domain.semester_dues_rows(bundle.transactions, bundle.terms, semester), roster_domain.members_from_rows(roster)).summary()
    curve = dues_domain.collection_curve(bundle.transactions, bundle.terms, semester)
    prior_curve = dues_domain.collection_curve(bundle.transactions, bundle.terms, prior) if prior else None
    collected = summary.total_collected
    dues_delta = None
    if prior_curve is not None and not prior_curve.empty:
        at_day = prior_curve[prior_curve["Day"] <= clock.day]["Cumulative"]
        prior_collected = float(at_day.iloc[-1]) if not at_day.empty else 0.0
        change = collected - prior_collected
        compact = f"${abs(change) / 1000:,.1f}k" if abs(change) >= 1000 else f"${abs(change):,.0f}"
        dues_delta = f"{'-' if change < 0 else '+'}{compact} vs {prior}"

    return {
        "greeting": _part_of_day(),
        # The balance is the bank's only once a statement balance has been recorded (Import asks for it).
        # A finished term other than the current one shows its closing balance, and says which day that was.
        "bank": _metric(f"In the bank{as_of}" if runway.anchored else f"In the books{as_of}, not checked against the bank",
                        runway.today_balance),
        "projected": _metric(ahead, runway.end_mid, delta=runway.end_mid - pace.RESERVE_FLOOR),
        "runway": draw.draw(lambda t: charts.cash_runway(runway, clock, reserve=pace.RESERVE_FLOOR)),
        "runway_alt": ("Bank balance from the start of term to its end. " if runway.finished else
                       "Bank balance from the start of term to today, and the projected range through the end of term. "),
        "runway_note": (
            f"{runway.anchor}. {outlook}The change shown above is against the "
            f"{format_currency(pace.RESERVE_FLOOR)} reserve."
            + (" Budgets are counted in full, hidden buffer included." if held and not runway.finished else "")
        ),
        "pace_status": status,
        "pace": draw.draw(pace_chart), "pace_planned": bool(line),
        "pace_says": planpace.says(plan, actual, budget_total, budgeted=_budgeted(bundle, term_id)),
        "watch": _pace_rows(committees, clock.fraction, held={committee_name(c): v for c, v in held.items()})
        if not committees.empty else None,
        "committee_count": len(committees),
        "dues": _metric(
            "Dues",
            f"{on_roster['paid']:,} / {on_roster['expected']:,} paid" if on_roster else f"{summary.unique_payers:,} paid",
            delta=dues_delta, currency=False,
        ),
        "dues_curve": draw.draw(lambda t: charts.dues_curve(curve, prior_curve, clock, prior_label=prior)),
        "dues_note": f"{format_currency(collected)} collected this term.",
        "todo": _todo(identity, bundle, balances, semester),
    }


# --- The bottom half: this term in detail --------------------------------------------------


def _short(semester: str) -> str:
    """ "Fall 2024" -> "F24", "Spring 2026" -> "S26" """
    parts = semester.split()
    return f"{parts[0][0]}{parts[-1][-2:]}" if len(parts) >= 2 else semester[:4]


def _detail(bundle, semesters: list[str], semester: str) -> dict:
    clock = pace.term_clock(bundle.terms, semester)
    prior = pace.equivalent_prior(bundle.terms, semester)
    if clock is None:
        subtitle = semester
    elif clock.finished:
        subtitle = f"{semester}, whole term" + (f", against {prior}" if prior else "")
    else:
        subtitle = f"{semester} at day {clock.day}" + (f", against {prior} at the same day" if prior else "")
    view = {
        "anchor": ANCHOR, "semester": semester,
        "subtitle": subtitle, "dated": clock is not None, "prior": prior,
    }
    if clock is None:
        return view

    transactions, budgets = bundle.transactions, bundle.budgets

    day = None if clock.finished else clock.day
    recent = semesters[: semesters.index(semester) + 1][-5:]
    history = pace.same_day_history(transactions, bundle.terms, recent + ([prior] if prior else []), day, budgets)
    now, then = history[semester], (history.get(prior) if prior else None)
    labels = [_short(s) for s in recent]
    note = f"Same day of the last {len(recent)} terms" if len(recent) > 1 else None

    def bars(field: str, *, percent: bool = False, hero: bool = False) -> dict:
        series = [float(history[s][field] or 0.0) for s in recent]
        hover = []
        for s in recent:
            value = history[s][field]
            text = "—" if value is None else (f"{value:.1f}%" if percent else format_currency(float(value)))
            hover.append(f"{s}: {text}")
        return {
            "bars": draw.draw(lambda t: charts.sparkline(series, color="#FFFFFF" if hero else t.INK, labels=labels, hover=hover)),
            "bars_label": "; ".join(hover), "note": note,
        }

    def delta(field: str):
        return None if then is None else now[field] - then[field]

    used_now, used_then = now["used"], (then["used"] if then else None)
    view["kpis"] = [
        _metric("Net this term", now["net"], delta=delta("net"), hero=True, **bars("net", hero=True)),
        _metric("Income", now["income"], delta=delta("income"), **bars("income")),
        _metric("Expenses", now["expenses"], delta=delta("expenses"), inverse=True, **bars("expenses")),
        _metric(
            "Budget used", "—" if used_now is None else f"{used_now:.1f}%",
            delta=None if used_now is None or used_then is None else f"{used_now - used_then:+.1f} pts",
            inverse=True, currency=False, **bars("used", percent=True),
        ),
    ]

    # One committee's ledger line, not an org-wide figure, so a note rather than a card.
    sponsorship = sponsorship_domain.summarize(bundle.transactions, bundle.terms, semester)
    view["sponsorship"] = {
        "raised": f"${sponsorship.raised:,.2f}",
        "goal": None if sponsorship.goal is None else f"${sponsorship.goal:,.2f}",
        "percent": None if sponsorship.goal is None else sponsorship.percent_of_goal,
    }

    committees = pace.committee_pace(transactions, budgets, bundle.terms, clock)
    if not committees.empty:
        def budgets_figure(t):
            figure = charts.budget_health(committees, clock)
            _readout_column(figure, t)
            return figure

        view["budgets"] = draw.draw(budgets_figure, height=PAIR_HEIGHT)
        view["table"] = [
            {
                "committee": str(row["Committee_Name"]), "used": float(row["Used"]),
                "status": str(row["Status"]).replace(" ", ""),
                "budget": float(row["Budget"]), "spent": float(row["Spent"]), "left": float(row["Remaining"]),
                "runs_out": None if pd.isna(row["Runs out"]) else f"{pd.Timestamp(row['Runs out']):%b} {pd.Timestamp(row['Runs out']).day}",
            }
            for row in committees.to_dict("records")
        ]
        view["table_total"] = {
            "budget": float(committees["Budget"].sum()), "spent": float(committees["Spent"].sum()),
            "left": float(committees["Remaining"].sum()),
        }

    steps = pace.flow_steps(bundle.transactions, bundle.terms, semester)
    view["flow"] = draw.draw(lambda t: charts.flow_waterfall(steps), height=PAIR_HEIGHT)

    lines = [(semester, pace.cumulative_by_day(transactions, bundle.terms, semester, through_day=day))]
    earlier = prior
    while earlier and len(lines) < 3:
        lines.append((earlier, pace.cumulative_by_day(transactions, bundle.terms, earlier)))
        earlier = pace.equivalent_prior(bundle.terms, earlier)
    view["net_lines"] = [label for label, _ in lines]
    view["net"] = draw.draw(lambda t: charts.net_by_week(lines, clock))
    return view


# --- Routes ------------------------------------------------------------------------------


def _load():
    data.backend()  # sample mode: makes sure the sample database exists before the first read
    bundle = repo.load_bundle()
    return bundle, ordered_semesters(bundle.terms)


def _head(semester: str, clock) -> dict:
    """The line under the greeting, and the term's progress while it is running."""
    started = clock.start <= pd.Timestamp.today().normalize()
    if not started:
        said = f"{semester} starts {clock.start:%b} {clock.start.day}"
    elif clock.finished:
        said = f"{semester}, finished {clock.end:%b} {clock.end.day}"
    else:
        said = f"{semester} · week {clock.week} of {clock.weeks}"
    running = started and not clock.finished
    return {"said": said, "progress": {"text": f"Day {clock.day} of {clock.length}", "fraction": clock.fraction} if running else None}


@router.get("/")
def home(request: Request, identity: Identity = Depends(who.current)):
    if "home" not in nav.keys_for(identity):
        return RedirectResponse(nav.landing(identity), status_code=303)
    request.state.page = nav.BY_KEY["home"]

    bundle, semesters = _load()
    if not semesters:
        return render.page(request, "home.html", {
            "empty": ("No terms defined yet", "Add an academic term from Treasury → Manage Terms to get started."),
        })
    # One picker, beside the greeting, sets the term for every number on the page.
    current = opens_on(identity, bundle)
    semester = request.query_params.get("semester")
    if semester not in semesters:
        semester = current
    picker = {"semesters": list(reversed(semesters)), "semester": semester}
    clock = pace.term_clock(bundle.terms, semester)
    if clock is None:
        return render.page(request, "home.html", {
            "empty": (f"{semester} has no start and end dates", "Set them on Treasury → Manage Terms."), "picker": picker,
        })
    prior = pace.equivalent_prior(bundle.terms, semester)
    # The two halves are the same for everyone with this role and committee until the data changes (memo.py).
    viewer = (identity.role, identity.committee_id)
    return render.page(request, "home.html", {
        "semester": semester, "clock": clock, "picker": picker, "head": _head(semester, clock),
        "o": memo.kept(("home.overview", viewer, semester, _part_of_day()),
                       lambda: _overview(identity, bundle, semester, clock, prior, past=semester != current)),
        "d": memo.kept(("home.detail", semester), lambda: _detail(bundle, semesters, semester)),
        "plotly_src": draw.PLOTLY_SRC,
        "can_open_dues": "dues" in nav.keys_for(identity),
    })
