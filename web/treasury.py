"""
Treasury (`ais_fmd/views/Treasury.py`): what the Budgets, Terms and Export views show,
and reading the Budgets form.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import pandas as pd

from ais_fmd.config.categories import BUDGETED_COMMITTEE_IDS, committee_name
from ais_fmd.data import repositories as repo
from ais_fmd.domain import dues, sponsorship
from ais_fmd.domain.budgets import budget_vs_actual
from ais_fmd.domain.terms import validate_semester_name

VIEWS = (("", "Budgets"), ("terms", "Terms"), ("export", "Export"))
MOST = Decimal("1000000")            # a single committee's allocation for a term; far above any real one
MOST_BUFFER = Decimal("50")          # percent held back; past half, the figure a VP sees stops meaning much
CENT = Decimal("0.01")
EXPORTS = ("transactions", "budgets", "terms", "committees", "merchants", "audit_log")
AUDIT_ROWS = 10_000

HISTORY = ("chart", "table")
MOST_RATES = 8                       # different dues amounts one term can charge
MOST_RATE = Decimal("1000")          # one member's dues
MOST_GOAL = Decimal("1000000")
MOST_SPONSOR = 120                   # characters in a sponsor's name
MOST_SEMESTER = 40
MOST_TERM_DAYS = 366
NEAR_TERM_DAYS = 366                 # how far outside its term a dues date may sit
_TERM_ID = re.compile(r"^[A-Z0-9]{2,10}$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_NOT_AMOUNT = "Enter an amount in dollars, such as 1500 or 1500.00."


def _money(value: object) -> float:
    number = pd.to_numeric(value, errors="coerce")
    return 0.0 if pd.isna(number) else float(number)


def term_ids(terms: pd.DataFrame) -> list[str]:
    """Newest first, as the Streamlit page lists them."""
    return terms.sort_values("start_date", ascending=False)["TermID"].tolist()


def budgets(terms: pd.DataFrame, term: str, typed: dict[int, str] | None = None) -> dict:
    """The Budgets view for one term: three figures, and a row per budgeted committee."""
    ids = term_ids(terms)
    semester = dict(zip(terms["TermID"], terms["Semester"]))
    stored = repo.load_budgets()
    current, previous = {}, {}
    if not stored.empty:
        scoped = stored[stored["termid"] == term]
        current = dict(zip(scoped["committeeid"], scoped["budget_amount"]))
        position = ids.index(term)
        if position + 1 < len(ids):
            before = stored[stored["termid"] == ids[position + 1]]
            previous = dict(zip(before["committeeid"], before["budget_amount"]))

    # Context only, as in Streamlit: a failure here never blocks budgeting.
    try:
        actuals = budget_vs_actual(repo.load_transactions(), stored, terms, semester.get(term, ""))
        spent = dict(zip(actuals["Committee_Name"], actuals["Spent"]))
    except Exception:  # noqa: BLE001
        spent = {}

    # The boxes and the three figures are the real budgets: what a VP sees plus what is held
    # back for them (the hidden buffer). With no buffer the two are the same number.
    kept = buffer(term)
    held = kept["held"]
    before = buffer(ids[ids.index(term) + 1])["held"] if previous else {}
    shown_total = sum(_money(v) for k, v in current.items() if k in BUDGETED_COMMITTEE_IDS)
    held_total = sum(held.values())
    saved_total = shown_total + held_total
    previous_total = sum(_money(v) for k, v in previous.items() if k in BUDGETED_COMMITTEE_IDS) + sum(before.values())
    spent_total = sum(_money(spent.get(committee_name(c))) for c in BUDGETED_COMMITTEE_IDS)
    change = saved_total - previous_total

    asked = requests(terms, term, current, held)
    asked_for = {row["id"]: row["asked"] for row in asked["rows"]}

    rows = []
    for cid in BUDGETED_COMMITTEE_IDS:
        last = previous.get(cid)
        note = f"VP sees ${_money(current.get(cid)):,.2f} · " if held.get(cid) else ""
        note += f"Spent ${_money(spent.get(committee_name(cid))):,.0f}"
        if last is not None:
            note += f" · last term ${_money(last) + before.get(cid, 0.0):,.0f}"
        if cid in asked_for:
            note += f" · asked for {asked_for[cid]}"
        rows.append({
            "id": cid, "name": committee_name(cid), "note": note,
            "value": typed[cid] if typed and cid in typed else f"{_money(current.get(cid)) + held.get(cid, 0.0):.2f}",
        })
    return {
        "terms": [(tid, f"{tid} — {semester.get(tid, '')}") for tid in ids], "term": term,
        "semester": semester.get(term, ""),
        "figures": [
            {"label": "Total budgeted", "value": f"${saved_total:,.2f}",
             "delta": f"${abs(change):,.2f}" if previous and change else "", "up": change > 0, "good": change > 0,
             "note": f"VPs see ${shown_total:,.2f}" if held_total else ""},
            {"label": "Last term", "value": f"${previous_total if previous else 0.0:,.2f}"},
            {"label": "Spent so far", "value": f"${spent_total:,.2f}"},
        ],
        "rows": rows,
        "asked": asked,
        "buffer": {
            "available": kept["available"], "on": bool(held_total),
            "value": typed["buffer"] if typed and "buffer" in typed else f"{kept['percent']:g}",
            "held": f"${held_total:,.2f}", "shown": f"${shown_total:,.2f}",
        },
    }


# --- The hidden buffer -------------------------------------------------------------------
#
# `committeebudgets.budget_amount` is what a VP sees, here and in the Streamlit app. The
# Treasurer types the real budget; the site saves it less the buffer, and keeps what was held
# back in `budget_buffers`, a table no VP page reads. Real = shown + held.

def _buffers() -> pd.DataFrame | None:
    """Every buffer row, or None where this database has no table for them yet."""
    import data

    return data.unless_absent("budget_buffers", repo.load_budget_buffers)


def buffer(term: str) -> dict:
    """One term's buffer: whether it can be kept here, the percent last typed, and dollars held per committee."""
    frame = _buffers()
    if frame is None:
        return {"available": False, "percent": 0.0, "held": {}, "rows": 0}
    scoped = frame[frame["termid"] == term] if not frame.empty else frame
    held = {int(c): _money(a) for c, a in zip(scoped.get("committeeid", []), scoped.get("buffer_amount", []))
            if int(c) in BUDGETED_COMMITTEE_IDS and _money(a) > 0}
    percent = max((_money(v) for v in scoped.get("buffer_percent", [])), default=0.0)
    return {"available": True, "percent": percent, "held": held, "rows": len(scoped)}


def real_budgets(budgets: pd.DataFrame) -> pd.DataFrame:
    """The budgets with every buffer added back. For the Treasurer's and President's pages only."""
    frame = _buffers()
    if frame is None or frame.empty or budgets.empty:
        return budgets
    held = {(str(t), int(c)): _money(a) for t, c, a in zip(frame["termid"], frame["committeeid"], frame["buffer_amount"])}
    out = budgets.copy()
    out["budget_amount"] = [
        _money(amount) + held.get((str(t), int(c)), 0.0)
        for t, c, amount in zip(out["termid"], out["committeeid"], out["budget_amount"])
    ]
    return out


def read_buffer(posted: dict[str, str]) -> tuple[Decimal, str, str]:
    """The buffer percent the form asked for, what was typed, and what is wrong with it."""
    raw = posted.get("buffer")
    if raw is None:
        return Decimal(0), "", "The buffer was not sent. Reload the page and try again."
    text = raw.replace("%", "").strip() or "0"
    try:
        value = Decimal(text)
    except InvalidOperation:
        return Decimal(0), raw, "Enter a percentage, such as 10 or 12.5."
    if not value.is_finite():
        return Decimal(0), raw, "Enter a percentage, such as 10 or 12.5."
    if value < 0:
        return Decimal(0), raw, "The buffer cannot be less than zero."
    if value > MOST_BUFFER:
        return Decimal(0), raw, f"That is more than {MOST_BUFFER}%. Check the figure."
    if value != value.quantize(Decimal("0.1")):
        return Decimal(0), raw, "Use at most one decimal place."
    return value, raw, ""


def split(real: dict[int, float], percent: Decimal) -> tuple[dict[int, float], dict[int, float]]:
    """Each real budget as what the VP sees and what is held back. The two always add up to the cent."""
    shown, held = {}, {}
    for cid, amount in real.items():
        whole = Decimal(str(amount)).quantize(CENT)
        back = (whole * percent / 100).quantize(CENT, rounding=ROUND_HALF_UP)
        shown[cid], held[cid] = float(whole - back), float(back)
    return shown, held


def _requests() -> pd.DataFrame | None:
    """Every committee's budget request, or None where the table is not there to read."""
    try:
        return repo.load_budget_requests(None, None)
    except Exception:  # noqa: BLE001 - context for budgeting, as `spent` is: it never blocks the page
        return None


def _sent(value: object) -> str:
    when = pd.to_datetime(value, errors="coerce")
    return "" if pd.isna(when) else when.strftime("%b %d, %Y")


def requests(terms: pd.DataFrame, term: str, current: dict | None = None, held: dict | None = None) -> dict:
    """
    What each committee's VP asked for (My Plan > Next semester > Budget request).

    A request is kept under its semester's name, so it shows on the term with that name. One for a
    semester that has no term yet cannot be budgeted here until the term is added; those are counted,
    so they are not lost sight of.
    """
    found = _requests()
    empty = {"rows": [], "total": "", "unplaced": [], "readable": found is not None}
    if found is None or found.empty:
        return empty
    semester = dict(zip(terms["TermID"], terms["Semester"])).get(term, "")
    named = set(terms["Semester"])
    found = found[found["committee_id"].isin(BUDGETED_COMMITTEE_IDS)]
    here = found[found["semester"] == semester].sort_values("committee_id")
    current = current or {}
    rows = []
    for record in here.to_dict("records"):
        cid, amount, now = int(record["committee_id"]), _money(record["amount"]), _money(current.get(int(record["committee_id"])))
        gap = amount - now
        rows.append({
            "id": cid, "name": committee_name(cid), "asked": f"${amount:,.2f}", "now": f"${now:,.2f}", "set": now > 0,
            "gap": "" if not now else "the same" if abs(gap) < 0.005 else f"${abs(gap):,.2f} {'less' if gap > 0 else 'more'} than asked",
            "real": f"${now + (held or {}).get(cid, 0.0):,.2f}" if (held or {}).get(cid) else "",
            "reason": str(record["reason"]), "by": str(record["requested_by"]), "when": _sent(record.get("requested_at")),
        })
    elsewhere = found[~found["semester"].isin(named)]
    unplaced = [
        {"semester": name, "count": len(group), "names": ", ".join(committee_name(int(c)) for c in sorted(group["committee_id"]))}
        for name, group in elsewhere.groupby("semester")
    ]
    return {"rows": rows, "total": f"${sum(_money(r['amount']) for r in here.to_dict('records')):,.2f}",
            "unplaced": unplaced, "readable": True}


def waiting(terms: pd.DataFrame) -> list[dict]:
    """
    Requests nobody has answered: the committee has no budget for that semester yet. For Home.

    Setting the committee's budget for the term, to any amount, is the answer, and takes it off the list.
    """
    found = _requests()
    if found is None or found.empty or terms.empty:
        return []
    stored = repo.load_budgets()
    term_of = dict(zip(terms["Semester"], terms["TermID"]))
    has_budget = set() if stored.empty else {
        (tid, int(cid)) for tid, cid, amount in zip(stored["termid"], stored["committeeid"], stored["budget_amount"]) if _money(amount) > 0
    }
    found = found[found["committee_id"].isin(BUDGETED_COMMITTEE_IDS)]
    out = []
    for name, group in found.groupby("semester"):
        tid = term_of.get(name)
        open_ = [int(c) for c in group["committee_id"] if tid is None or (tid, int(c)) not in has_budget]
        if open_:
            out.append({"semester": name, "term": tid, "count": len(open_),
                        "names": ", ".join(committee_name(c) for c in sorted(open_))})
    return out


def unbudgeted(terms: pd.DataFrame, semester: str) -> dict | None:
    """
    The budgeted committees that have no budget for this semester, or None when every one has. For Home.

    Until a committee's budget is set, its VP plans the semester against what the committee had a year
    before (Events > Plan says "Budget (assumed)"), so between terms this is the treasurer's first job.
    `term` is None when the semester has no term yet: it has to be added before budgets can be typed.
    """
    term = None if terms.empty else dict(zip(terms["Semester"], terms["TermID"])).get(semester)
    stored = repo.load_budgets()
    have = set() if term is None or stored.empty else {
        int(cid) for tid, cid, amount in zip(stored["termid"], stored["committeeid"], stored["budget_amount"])
        if tid == term and _money(amount) > 0
    }
    without = [cid for cid in BUDGETED_COMMITTEE_IDS if cid not in have]
    if not without:
        return None
    return {"semester": semester, "term": term, "count": len(without), "every": len(without) == len(BUDGETED_COMMITTEE_IDS),
            "names": ", ".join(committee_name(cid) for cid in sorted(without))}


def _dollars(raw: str, most: Decimal, what: str = "An amount") -> tuple[Decimal | None, str]:
    """One amount typed in a box, or what is wrong with it. "$1,250.50" is read as typed."""
    text = raw.replace("$", "").replace(",", "").strip()
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None, _NOT_AMOUNT
    if not value.is_finite():
        return None, _NOT_AMOUNT
    if value < 0:
        return None, f"{what} cannot be less than zero."
    if value > most:
        return None, f"That is more than ${most:,.0f}. Check the figure."
    if value != value.quantize(Decimal("0.01")):
        return None, "Use at most two decimal places."
    return value, ""


def _day(raw: str) -> tuple[date | None, str]:
    """A date as a date box sends it (2026-08-15), or what is wrong with it."""
    if not _DAY.match(raw):
        return None, "Enter a date as YYYY-MM-DD, such as 2026-08-15."
    try:
        day = date.fromisoformat(raw)
    except ValueError:
        return None, "That is not a day on the calendar."
    if not 2000 <= day.year <= 2100:
        return None, "Check the year."
    return day, ""


def read_budgets(posted: dict[str, str]) -> tuple[dict[int, float], dict[int, str], dict[int, str]]:
    """
    The allocations the form asked for, what was typed, and what is wrong with each.
    Every budgeted committee must be there: a missing box is a problem, never a zero.
    """
    amounts: dict[int, float] = {}
    typed: dict[int, str] = {}
    problems: dict[int, str] = {}
    for cid in BUDGETED_COMMITTEE_IDS:
        raw = posted.get(f"budget-{cid}")
        if raw is None:
            problems[cid] = "This amount was not sent. Reload the page and try again."
            continue
        typed[cid] = raw
        value, wrong = _dollars(raw, MOST, "A budget")
        if wrong:
            problems[cid] = wrong
        else:
            amounts[cid] = float(value)
    return amounts, typed, problems


def terms_table(terms: pd.DataFrame) -> list[dict]:
    """Every term, newest first, with its status and dues rates."""
    if terms.empty:
        return []
    rows = []
    for row in terms.sort_values("start_date", ascending=False).to_dict("records"):
        rates = row.get("dues_rates")
        rows.append({
            "id": row["TermID"], "semester": row["Semester"],
            "start": str(row.get("start_date") or "")[:10], "end": str(row.get("end_date") or "")[:10],
            "status": "closed" if _money(row.get("locked")) else "open",
            "rates": "—" if rates is None or pd.isna(rates) or str(rates) == "" else str(rates),
            "confirmed": "yes" if _money(row.get("dues_rates_verified")) else "no",
        })
    return rows


def exports() -> dict[str, pd.DataFrame]:
    """The six tables the Export view offers, as the Streamlit page builds them."""
    bundle = repo.load_bundle()
    return {
        "transactions": bundle.transactions, "budgets": bundle.budgets, "terms": bundle.terms,
        "committees": bundle.committees, "merchants": repo.load_merchants(), "audit_log": repo.load_audit(AUDIT_ROWS),
    }


# --- Terms: one term's settings ----------------------------------------------------------


def _blank(value: object) -> bool:
    return value is None or (not isinstance(value, str) and pd.isna(value)) or str(value).strip() == ""


def _stored_day(value: object) -> str:
    stamp = pd.to_datetime(value, errors="coerce")
    return "" if pd.isna(stamp) else stamp.date().isoformat()


def settings(terms: pd.DataFrame, term: str) -> dict:
    """What is stored for one term, as each form on the Terms view first shows it."""
    row = terms[terms["TermID"] == term].iloc[0].to_dict()
    price = lambda field: "" if _blank(row.get(field)) else f"{float(row[field]):.2f}"  # noqa: E731
    return {
        "id": term, "semester": row["Semester"],
        "start": _stored_day(row.get("start_date")), "end": _stored_day(row.get("end_date")),
        "locked": bool(_money(row.get("locked"))),
        "rates": "" if _blank(row.get("dues_rates")) else str(row["dues_rates"]),
        "confirmed": bool(_money(row.get("dues_rates_verified"))),
        "early": price("dues_early_price"), "late": price("dues_late_price"),
        "increase": _stored_day(row.get("dues_increase_date")), "cutoff": _stored_day(row.get("dues_late_cutoff")),
        "goal": price("sponsorship_goal"),
    }


def read_rates(posted: dict[str, str]) -> tuple[str, bool, dict[str, str]]:
    """
    The rates to store ("35.00,52.50", or "" for none), whether they are confirmed, and
    what is wrong. Every part between the commas must be an amount above zero: one that
    is not is a problem, never dropped.
    """
    raw = posted.get("rates", "")
    confirmed = posted.get("confirmed") == "1"
    parts = [part.strip() for part in raw.replace(";", ",").split(",")]
    parts = [part for part in parts if part]
    if len(parts) > MOST_RATES:
        return "", confirmed, {"rates": f"At most {MOST_RATES} rates for one term."}
    rates: list[Decimal] = []
    for part in parts:
        value, wrong = _dollars(part.replace(",", ""), MOST_RATE, "A rate")
        if wrong or value == 0:
            return "", confirmed, {"rates": f"\"{part[:20]}\" is not a rate. Enter amounts separated by commas, for example 35.00,52.50."}
        rates.append(value)
    return (dues.format_rates(rates) if rates else ""), confirmed, {}


def read_prices(posted: dict[str, str], stored: dict) -> tuple[tuple, dict[str, str]]:
    """
    (early price, late price, early-price-through, late-after) to store, and what is
    wrong. Both prices or neither; with prices, the day the early one ends.
    """
    problems: dict[str, str] = {}
    prices: dict[str, float | None] = {}
    for field in ("early", "late"):
        raw = posted.get(field, "")
        if raw == "":
            prices[field] = None
            continue
        value, wrong = _dollars(raw, MOST_RATE, "A price")
        if wrong:
            problems[field] = wrong
        else:
            prices[field] = float(value)
    days: dict[str, date | None] = {}
    first = date.fromisoformat(stored["start"]) - timedelta(days=NEAR_TERM_DAYS) if stored["start"] else None
    last = date.fromisoformat(stored["end"]) + timedelta(days=NEAR_TERM_DAYS) if stored["end"] else None
    for field in ("increase", "cutoff"):
        raw = posted.get(field, "")
        if raw == "":
            days[field] = None
            continue
        day, wrong = _day(raw)
        if not wrong and ((first and day < first) or (last and day > last)):
            wrong = f"That is more than a year from {stored['semester']} ({stored['start']} to {stored['end']}). Check the year."
        if wrong:
            problems[field] = wrong
        else:
            days[field] = day
    if not problems:
        if (prices["early"] is None) != (prices["late"] is None):
            problems["early" if prices["early"] is None else "late"] = "Fill in both prices, or neither."
        elif prices["early"] is not None and days["increase"] is None:
            problems["increase"] = "The checks need the last day of the early price."
    if problems:
        return (), problems
    iso = lambda day: day.isoformat() if day else None  # noqa: E731
    return (prices["early"], prices["late"], iso(days["increase"]), iso(days["cutoff"])), {}


def read_goal(posted: dict[str, str]) -> tuple[float | None, dict[str, str]]:
    """The goal to store, or None for "no goal" (an empty box). $0 is a goal of nothing."""
    raw = posted.get("goal", "")
    if raw == "":
        return None, {}
    value, wrong = _dollars(raw, MOST_GOAL, "A goal")
    return (None, {"goal": wrong}) if wrong else (float(value), {})


def read_term(posted: dict[str, str], terms: pd.DataFrame) -> tuple[tuple, dict[str, str]]:
    """
    (id, semester, start, end) for a new term, and what is wrong. There is no way to
    change or remove a term afterwards, so this is stricter than the Streamlit form:
    the id and the semester must be new, and the dates must not overlap another term.
    """
    problems: dict[str, str] = {}
    term_id = posted.get("id", "").upper()
    semester = posted.get("semester", "").title()
    have_ids = set() if terms.empty else {str(value).upper() for value in terms["TermID"]}
    have_names = set() if terms.empty else {str(value).lower() for value in terms["Semester"]}
    if not term_id:
        problems["id"] = "Term ID is required."
    elif not _TERM_ID.match(term_id):
        problems["id"] = "Two to ten letters and digits, such as FA26."
    elif term_id in have_ids:
        problems["id"] = f"There is already a term {term_id}."
    valid, message = validate_semester_name(semester)
    if not valid:
        problems["semester"] = message
    elif len(semester) > MOST_SEMESTER:
        problems["semester"] = f"At most {MOST_SEMESTER} characters."
    elif semester.lower() in have_names:
        problems["semester"] = f"There is already a {semester}."
    start, wrong = _day(posted.get("start", ""))
    if wrong:
        problems["start"] = wrong
    end, wrong = _day(posted.get("end", ""))
    if wrong:
        problems["end"] = wrong
    if start and end:
        if end <= start:
            problems["end"] = "End date must be after the start date."
        elif (end - start).days > MOST_TERM_DAYS:
            problems["end"] = "A term cannot be longer than a year. Check the dates."
        elif not terms.empty:
            for row in terms.to_dict("records"):
                theirs = (_stored_day(row.get("start_date")), _stored_day(row.get("end_date")))
                if all(theirs) and start.isoformat() <= theirs[1] and end.isoformat() >= theirs[0]:
                    problems["start"] = f"Those dates overlap {row['TermID']} ({theirs[0]} to {theirs[1]})."
                    break
    if problems:
        return (), problems
    return (term_id, semester, start.isoformat(), end.isoformat()), {}


# --- Terms: sponsorship history ----------------------------------------------------------


def history(terms: pd.DataFrame) -> pd.DataFrame:
    """Every term, newest first, with its goal and what came in (`sponsorship.compare_semesters`)."""
    semesters = terms.sort_values("start_date", ascending=False)["Semester"].tolist()
    return sponsorship.compare_semesters(repo.load_transactions(), terms, semesters)


def history_rows(frame: pd.DataFrame) -> list[dict]:
    return [{
        "semester": row["Semester"],
        "goal": "—" if pd.isna(row["Goal"]) else f"${row['Goal']:,.2f}",
        "raised": f"${row['Raised']:,.2f}",
        "percent": "—" if pd.isna(row["% of Goal"]) else f"{row['% of Goal']:.0f}%",
        "payments": int(row["Payments"]),
    } for row in frame.to_dict("records")]


def payments(terms: pd.DataFrame, semester: str) -> pd.DataFrame:
    """The sponsorship payments behind one semester's total, oldest first."""
    return sponsorship.transactions_for_semester(repo.load_transactions(), terms, semester)


def payment_groups(terms: pd.DataFrame, frame: pd.DataFrame, typed: dict | None = None) -> list[dict]:
    """A group per semester that has a payment: its rows, and whether its term is closed."""
    by_name = {row["Semester"]: row for row in terms.to_dict("records")}
    groups = []
    for row in frame[frame["Payments"] > 0].to_dict("records"):
        semester = row["Semester"]
        detail = payments(terms, semester)
        term = by_name.get(semester, {})
        mine = typed if typed and typed.get("semester") == semester else {}
        groups.append({
            "semester": semester, "term": term.get("TermID", ""), "closed": bool(_money(term.get("locked"))),
            "count": len(detail),
            "rows": [{
                "id": int(r["transactionid"]),
                "date": "" if pd.isna(r["Date"]) else r["Date"].strftime("%Y-%m-%d"),
                "amount": float(r["Amount"]), "details": str(r["Details"] or ""),
                "sponsor": mine.get(f"sponsor-{int(r['transactionid'])}", str(r["Sponsor"] or "")),
            } for r in detail.to_dict("records")],
        })
    return groups


def read_sponsors(posted: dict[str, str], detail: pd.DataFrame) -> tuple[list[tuple[int, str]], dict[int, str], bool]:
    """
    The names that differ from what is stored, what is wrong with each, and whether the
    post named a payment that is not one of this semester's sponsorship payments.
    """
    stored = {int(i): (str(name).strip() or None) for i, name in zip(detail["transactionid"], detail["Sponsor"])}
    changes: list[tuple[int, str]] = []
    problems: dict[int, str] = {}
    stray = False
    for name, value in posted.items():
        if not name.startswith("sponsor-"):
            continue
        key = name.removeprefix("sponsor-")
        if not key.isascii() or not key.isdigit() or int(key) not in stored:
            stray = True
            continue
        cleaned = " ".join(value.split())
        if len(cleaned) > MOST_SPONSOR:
            problems[int(key)] = f"At most {MOST_SPONSOR} characters."
        elif (cleaned or None) != stored[int(key)]:
            changes.append((int(key), cleaned))
    return changes, problems, stray
