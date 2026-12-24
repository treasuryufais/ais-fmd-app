"""
My Transactions (`ais_fmd/views/MyTransactions.py`): a VP's own committee's ledger.

  GET  /committee/transactions                the list (?semester=&type=&q=&line=&raw=1&sort=&page=)
  GET  /committee/transactions/download.csv   the list as filtered, as a file
  POST /committee/transactions/flag           "This isn't ours": flag a charge for the treasurer

A VP's page, and only a VP's. The committee is the signed-in person's own
(`identity.committee_id`). Nothing in the address or a form can widen it: a
`committee` or `line` that names anyone else's is refused (`who.lines_for`), and
only rows booked to the VP's own budget lines are ever selected, here and in the
download.

Read-only but for the flag, which changes no booking: it is a note to the
treasurer, who decides. A charge can be flagged only if it is one of the
committee's own. This route checks that, and so does the shared repository
(`create_flag`), which is handed the committee's lines and refuses any other
charge whatever the route let through.
"""

from __future__ import annotations

from urllib.parse import urlencode, urlsplit

import pandas as pd
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse, Response
from starlette.datastructures import QueryParams
from starlette.exceptions import HTTPException as FormRefused

import data
import identity as who
import render
import tables
from ais_fmd.auth import Identity
from ais_fmd.config import vp_committees
from ais_fmd.config.categories import committee_name
from ais_fmd.data import repositories as repo
from ais_fmd.domain import exports, vp_metrics
from ais_fmd.domain import flags as flags_domain
from ais_fmd.domain.details import tidy
from ais_fmd.domain.money import format_currency
from ais_fmd.domain.terms import attach_semester, ordered_semesters
from freshterm import is_fresh, opens_on

router = APIRouter()
ROUTE = "/committee/transactions"
_gate = who.page("my-transactions")

TYPES = (("all", "All"), ("income", "Income"), ("expense", "Expense"))
PAGE_SIZE = 200
MOST_SEARCH = 100
MAX_CHOICES = 200      # charges offered in "Which charge?", newest first (`ais_fmd/ui/flags.py`)
NEWEST_FIRST = "-date"


def _columns(lines: tuple[int, ...], flagged: bool) -> list[tables.Column]:
    columns = [tables.Column("date", "Date", "date")]
    if len(lines) > 1:
        columns.append(tables.Column("line", "Line"))
    columns += [tables.Column("amount", "Amount", "money"), tables.Column("purpose", "Purpose"),
                tables.Column("details", "Details")]
    if flagged:
        columns.append(tables.Column("flag", "Flag", sortable=False))
    return columns


def _or_none(load, *args):
    """A loader's frame, or None when this deployment cannot store that yet (no such table)."""
    try:
        return load(*args)
    except Exception:  # noqa: BLE001 - a missing table is a deployment state, not an error
        return None


def _mine(request: Request, identity: Identity, committee: int | None):
    """(bundle, this committee's budget lines, its rows with their semester): the only rows this page reads."""
    lines = who.lines_for(identity, committee)
    # The budget-line filter is one of the committee's own lines, or the request is refused too.
    line = request.query_params.get("line", "")
    if line.isascii() and line.isdigit() and len(line) < 6:
        who.lines_for(identity, int(line))
    data.backend()
    bundle = repo.load_bundle()
    tagged = attach_semester(bundle.transactions, bundle.terms)
    return bundle, lines, tagged[tagged["budget_category"].isin(lines)]


def _asked(p: QueryParams, identity: Identity, bundle, lines: tuple[int, ...]) -> dict:
    """The filters in the address, each one of the choices the page offers or its default."""
    semesters = ordered_semesters(bundle.terms)
    usual = opens_on(identity, bundle) if semesters else "All"
    line = p.get("line", "")
    page = p.get("page", "1")
    return {
        "semesters": ["All"] + semesters, "usual": usual,
        "semester": p.get("semester") if p.get("semester") in ["All"] + semesters else usual,
        "type": p.get("type") if p.get("type") in dict(TYPES) else "all",
        "q": p.get("q", "").strip()[:MOST_SEARCH],
        "line": int(line) if len(lines) > 1 and line.isascii() and line.isdigit() and int(line) in lines else None,
        "raw": p.get("raw") == "1",
        "page": int(page) if page.isascii() and page.isdigit() and len(page) < 6 else 1,
    }


def _filtered(mine: pd.DataFrame, asked: dict) -> pd.DataFrame:
    """The committee's rows the filters leave, newest first, as the Streamlit page narrows them."""
    view = mine
    if asked["line"] is not None:
        view = view[view["budget_category"] == asked["line"]]
    if asked["semester"] != "All":
        view = view[view["Semester"] == asked["semester"]]
    if asked["type"] == "income":
        view = view[view["amount"] > 0]
    elif asked["type"] == "expense":
        view = view[view["amount"] < 0]
    if asked["q"]:
        view = view[
            view["details"].str.contains(asked["q"], case=False, na=False, regex=False)
            | view["details"].map(tidy).str.contains(asked["q"], case=False, na=False, regex=False)
        ]
    return view.sort_values("transaction_date", ascending=False)


def _rows(view: pd.DataFrame, status: dict[int, str]) -> list[dict]:
    rows = []
    for record in view.to_dict("records"):
        tid = int(record["transactionid"])
        raw = "" if pd.isna(record["details"]) else str(record["details"])
        rows.append({
            "id": tid, "date": pd.Timestamp(record["transaction_date"]).date(),
            "line": committee_name(int(record["budget_category"])),
            "amount": float(record["amount"]),
            "purpose": "—" if pd.isna(record["purpose"]) else str(record["purpose"]),
            "details": tidy(record["details"]), "raw": raw,
            "flag": flags_domain.vp_status_label(status[tid]) if tid in status else "",
            "open": status.get(tid) == flags_domain.OPEN,
        })
    return rows


def _table(rows: list[dict], lines: tuple[int, ...], flagged: bool, raw: bool) -> pd.DataFrame:
    """The table as the page shows it, for the download (`exports.transactions_csv`)."""
    table = pd.DataFrame({
        "Date": [row["date"] for row in rows], "Amount": [row["amount"] for row in rows],
        "Purpose": [row["purpose"] for row in rows],
        "Details": [row["raw"] if raw else row["details"] for row in rows],
    })
    if len(lines) > 1:
        table.insert(1, "Line", [row["line"] for row in rows])
    if flagged:
        table["Flag"] = [row["flag"] for row in rows]
    return table


def _flagged(flags: pd.DataFrame, transactions: pd.DataFrame) -> list[dict]:
    """ "Your flagged charges": each flag beside its charge, as `vp_panel` lists them."""
    joined = flags_domain.with_charges(flags, transactions)
    return [{
        "flagged": "" if pd.isna(r["flagged_at"]) else str(pd.to_datetime(r["flagged_at"]).date()),
        "date": "" if pd.isna(r["transaction_date"]) else str(pd.to_datetime(r["transaction_date"]).date()),
        "amount": None if pd.isna(r["amount"]) else float(r["amount"]),
        "details": tidy(r["details"])[:60],
        "note": "" if pd.isna(r["note"]) else str(r["note"]),
        "status": flags_domain.vp_status_label(r["status"]),
        "reply": "" if pd.isna(r.get("resolution_note")) else str(r["resolution_note"]),
    } for r in joined.to_dict("records")]


def _page(request: Request, identity: Identity, committee: int | None = None, *, typed: dict | None = None,
          failure: tuple[str, str] | None = None, code: int = 200, view_of: str | None = None):
    """
    The page. `view_of` is the address of the list a refused flag was sent from, so
    the page comes back filtered as it was, with the chosen charge still offered.
    """
    params = request.query_params if view_of is None else QueryParams(urlsplit(view_of).query)
    title = vp_committees.title_for(identity.committee_id) if identity.committee_id is not None else ""
    if identity.committee_id is None:
        return render.page(request, "my_transactions.html", {"state": "unassigned", "title": title}, status=code)
    bundle, lines, mine = _mine(request, identity, committee)
    if bundle.transactions.empty:
        return render.page(request, "my_transactions.html", {"state": "empty", "title": title}, status=code)

    asked = _asked(params, identity, bundle, lines)
    fresh = is_fresh(identity, bundle, asked["semester"])
    view = _filtered(mine, asked)
    flags = _or_none(repo.load_flags, lines)
    status = flags_domain.status_by_transaction(flags) if flags is not None else {}
    columns = _columns(lines, bool(status))
    rows, sort = tables.order(_rows(view, status), columns, params.get("sort"), NEWEST_FIRST)

    pages = max(1, (len(rows) - 1) // PAGE_SIZE + 1)
    page = min(max(1, asked["page"]), pages)

    def link(path: str = ROUTE, **changes) -> str:
        """This view with some choices changed. A choice left at the page's own stays out of the address."""
        now = {"semester": asked["semester"], "type": asked["type"], "q": asked["q"], "line": asked["line"] or "",
               "raw": "1" if asked["raw"] else "", "sort": sort, "page": page, **changes}
        quiet = {"semester": asked["usual"], "type": "all", "q": "", "line": "", "raw": "", "sort": NEWEST_FIRST, "page": 1}
        query = urlencode({name: value for name, value in now.items() if value != quiet.get(name, "")})
        return path + (f"?{query}" if query else "")

    # What can be flagged: the charges in this view with no open flag, newest first.
    choices = [row for row in _rows(view, status) if not row["open"]][:MAX_CHOICES]
    picked = (typed or {}).get("charge") or params.get("flag", "")
    return render.page(request, "my_transactions.html", {
        "state": "list", "title": title,
        "freshness": vp_metrics.freshness_text(bundle.transactions, repo.load_uploaded_files()),
        "asked": asked, "types": TYPES, "lines": [(cid, committee_name(cid)) for cid in lines] if len(lines) > 1 else [],
        "metrics": [
            ("Charged", format_currency(float(-view.loc[view["amount"] < 0, "amount"].sum()))),
            ("Received", format_currency(float(view.loc[view["amount"] > 0, "amount"].sum()))),
            ("Transactions", f"{len(view):,}"),
        ],
        "headers": tables.headers(columns, sort, lambda order: link(sort=order, page=1)),
        "sort": "" if sort == NEWEST_FIRST else sort, "many_lines": len(lines) > 1, "has_flags": bool(status),
        "rows": rows[(page - 1) * PAGE_SIZE: page * PAGE_SIZE], "total": len(rows), "of": len(mine),
        "page": page, "pages": pages, "size": PAGE_SIZE,
        "previous": link(page=page - 1) if page > 1 else None,
        "following": link(page=page + 1) if page < pages else None,
        "download": link(ROUTE + "/download.csv", page=1), "address": link(),
        "flags_stored": flags is not None,
        "choices": [{"id": row["id"], "label": f"{row['date']}  ·  {format_currency(row['amount'])}  ·  {row['details'][:48]}"}
                    for row in choices],
        "picked": picked, "note": (typed or {}).get("note", ""), "failure": failure,
        "note_most": flags_domain.MAX_NOTE_LENGTH, "note_least": flags_domain.MIN_NOTE_LENGTH,
        # A fresh semester starts clean: what was flagged before it is on "All" and on its own semester.
        "your_flags": _flagged(flags, bundle.transactions) if flags is not None and not fresh else [],
        "fresh": fresh,
        "flag_link": lambda tid: link(flag=tid) + "#flag",
    }, status=code)


@router.get(ROUTE)
def my_transactions(request: Request, committee: int | None = Query(None), identity: Identity = Depends(_gate)):
    return _page(request, identity, committee)


@router.get(ROUTE + "/download.csv")
def download(request: Request, committee: int | None = Query(None), identity: Identity = Depends(_gate)):
    if identity.committee_id is None:
        raise who.Refused("No committee assigned to your account.", "Ask the treasurer to add your email under Officer Access.", status=404)
    bundle, lines, mine = _mine(request, identity, committee)
    asked = _asked(request.query_params, identity, bundle, lines)
    flags = _or_none(repo.load_flags, lines)
    status = flags_domain.status_by_transaction(flags) if flags is not None else {}
    columns = _columns(lines, bool(status))
    rows, _sort = tables.order(_rows(_filtered(mine, asked), status), columns, request.query_params.get("sort"), NEWEST_FIRST)
    name = f"{exports.slug(vp_committees.title_for(identity.committee_id))}_transactions.csv"
    return Response(exports.transactions_csv(_table(rows, lines, bool(status), asked["raw"])), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


async def _fields(request: Request) -> dict[str, str]:
    try:
        form = await request.form(max_fields=6)
    except FormRefused:
        raise who.Refused("That is not a form from this page.", "Nothing was flagged.", status=400) from None
    return {name: value for name, value in form.multi_items() if isinstance(value, str)}


def _back(address: str) -> str:
    """Where to return after a flag: the list as it was filtered, and nowhere off this page."""
    return address if (address == ROUTE or address.startswith(ROUTE + "?")) and "\\" not in address and "//" not in address else ROUTE


@router.post(ROUTE + "/flag")
def flag(request: Request, fields: dict = Depends(_fields), committee: int | None = Query(None),
         identity: Identity = Depends(_gate)):
    if identity.committee_id is None:
        raise who.Refused("No committee assigned to your account.", "Ask the treasurer to add your email under Officer Access.")
    _bundle, lines, mine = _mine(request, identity, committee)
    typed = {"charge": fields.get("charge", "").strip(), "note": fields.get("note", "")}
    charge, back = typed["charge"], _back(fields.get("back", ROUTE))

    def refused(code: int, why: str):
        return _page(request, identity, committee, typed=typed, code=code, failure=("Not flagged", why), view_of=back)

    if not (charge.isascii() and charge.isdigit() and len(charge) <= 12):
        return refused(422, "Choose which charge you mean.")
    # The charge must be one of this committee's own. The repository checks it again.
    if not _is_mine(mine, int(charge)):
        raise who.Refused("That charge is not booked to your committee, so you cannot flag it.",
                          "Nothing was flagged. A VP sees and flags only their own committee's charges.")
    note, problem = flags_domain.clean_note(typed["note"])
    if problem:
        return refused(422, problem)
    result = repo.create_flag(int(charge), lines, note, identity.email)
    if result.error:
        return refused(403 if "not booked to your committee" in result.error else 502, result.error)
    data.forget()
    if result.unchanged:
        render.flash(request, "info", "That charge is already flagged and waiting for the treasurer.")
    else:
        render.flash(request, "good", "Flagged. The treasurer will see it in their review queue.")
    return RedirectResponse(back + "#flag", status_code=303)


def _is_mine(mine: pd.DataFrame, charge: int) -> bool:
    return bool((mine["transactionid"] == charge).any())
