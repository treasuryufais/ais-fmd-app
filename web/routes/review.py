"""
Transactions > Needs attention (the Review Queue): everything waiting on the
treasurer, from every statement.

  GET  /transactions/review                 the page; `view` picks one of the three lists
  POST /transactions/review                 book the chosen uncategorized rows

Three lists: Uncategorized (rows with no committee, with what the categorizer
proposes), Disputed by VPs, and AI check flags. With no `view` in the address the
page opens on the disputes when some are open, as the Streamlit page does.

The Treasurer's page. The President reads it and can change nothing; a Member and
a VP are refused by the hub's gate. Booking is the Treasurer's (and Admin's).

Stored categorizations are the record: this page only ever books a row that has NO
committee. A choice sent for a row that has one by now is left alone and said so.
What the categorizer proposed for a row is worked out again here when it is saved,
never read from the page, and is logged beside the choice as a label (M19) whether
or not the two agree.
"""

from __future__ import annotations

from urllib.parse import urlencode

import pandas as pd
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from starlette.exceptions import HTTPException as FormRefused

import attention
import charts as draw
import data
import identity as who
import render
from ais_fmd.auth import Identity
from ais_fmd.config.categories import PURPOSES, current_booking, current_committee_id
from ais_fmd.data import repositories as repo
from ais_fmd.data.backend import TransactionChange
from ais_fmd.domain.categorize.predicates import COMMITTEE_PURPOSE
from ais_fmd.domain.categorize.scoring import current_era
from ais_fmd.ui import charts

router = APIRouter()
ROUTE = "/transactions/review"
_gate = who.tab("transactions", ROUTE)

VIEWS = {"uncategorized": "Uncategorized", "disputes": "Disputed by VPs", "ai": "AI check flags"}
NO_PURPOSE = "-"        # the Purpose picker's "None"; a blank means "from the committee"
MOST_FIELDS = 1000


def _link(view: str, filters: attention.Filters | None = None, **changes) -> str:
    query = {"view": view, **(filters.query(**changes) if filters else {})}
    return f"{ROUTE}?{urlencode(query)}"


def _page(request: Request, identity: Identity):
    data.backend()
    transactions = repo.load_transactions()
    if transactions.empty:
        return render.page(request, "review.html", {"empty": True})

    counts = attention.counts(transactions)
    asked = request.query_params.get("view")
    view = asked if asked in VIEWS else ("disputes" if counts["disputes"] else "uncategorized")
    filters = attention.Filters.read(request.query_params)
    context = {
        "empty": False,
        "counts": counts,
        "view": view,
        "views": [{"key": key, "label": label, "href": _link(key, filters if key == "uncategorized" else None),
                   "current": key == view} for key, label in VIEWS.items()],
        "can_book": identity.can_write,
        "read_only": identity.read_only,
    }
    if view == "uncategorized":
        q = attention.queue(filters, transactions)
        if q.get("confidences") is not None:
            values = q["confidences"]
            q["histogram"] = draw.draw(lambda t: charts.confidence_histogram(values))
        context.update(
            q=q, filters=filters, address=_link("uncategorized", filters),
            periods=attention.PERIODS, shows=attention.SHOWS, orders=attention.ORDERS,
            fewest=attention.FEWEST, most=attention.MOST,
            committees=attention.committees(), purposes=list(PURPOSES), no_purpose=NO_PURPOSE,
            # What "from the committee" will fill in, for the page to say as a committee is picked.
            purpose_of={str(cid): COMMITTEE_PURPOSE.get(cid, "") for cid, _ in attention.committees()}
            | {str(cid): purpose for cid, purpose in COMMITTEE_PURPOSE.items()},
        )
    response = render.page(request, "review.html", context)
    if request.headers.get("HX-Request") == "true" and view == "uncategorized":
        response.headers["HX-Push-Url"] = context["address"]
    return response


@router.get(ROUTE)
def review(request: Request, identity: Identity = Depends(_gate)):
    return _page(request, identity)


# --- Booking the chosen rows -------------------------------------------------------------


async def _posted(request: Request) -> list[tuple[str, str]]:
    try:
        form = await request.form(max_fields=MOST_FIELDS)
    except FormRefused:
        raise who.Refused("That is more than one page of choices.", "Save a page at a time.", status=413) from None
    return [(name, value) for name, value in form.multi_items() if isinstance(value, str)]


def _back(address: str) -> str:
    """Where to return after a save: this list as it was filtered, and nowhere else."""
    ok = address.startswith(ROUTE + "?") and "\\" not in address and "//" not in address
    return address if ok else _link("uncategorized")


def _plural(count: int, one: str, many: str) -> str:
    return f"{count:,} {one if count == 1 else many}"


def _read(posted: list[tuple[str, str]]) -> tuple[dict[int, dict], str]:
    """
    Per transaction: the committees chosen for it (the suggestion buttons are
    `pick-<id>`, the full list is `other-<id>`) and the purpose sent.
    """
    rows: dict[int, dict] = {}
    back = _link("uncategorized")
    for name, value in posted:
        if name == "back":
            back = _back(value)
            continue
        field, _, raw_id = name.partition("-")
        if field not in ("pick", "other", "purpose") or not raw_id.isdigit() or len(raw_id) > 12:
            continue
        row = rows.setdefault(int(raw_id), {"committees": set(), "purpose": ""})
        value = value.strip()
        if field == "purpose":
            row["purpose"] = value
        elif value:
            row["committees"].add(value)
    return {tid: row for tid, row in rows.items() if row["committees"]}, back


def _decisions(chosen: dict[int, dict]) -> tuple[list[dict], list[int], list[str]]:
    """
    The choices that can be booked, the rows that already have a committee (left
    alone), and anything sent that the page could not have offered.
    """
    open_rows = attention.open_rows(set(chosen))
    offered = {cid for cid, _ in attention.committees()}
    decisions, taken, problems = [], [], []
    for tid, sent in chosen.items():
        row = open_rows.get(tid)
        if row is None:
            taken.append(tid)
            continue
        if len(sent["committees"]) > 1:
            problems.append(f"Transaction {tid}: two committees were chosen.")
            continue
        raw = next(iter(sent["committees"]))
        if not raw.isdigit() or int(raw) not in offered | set(row["options"]):
            problems.append(f"Transaction {tid}: that is not one of the committees.")
            continue
        # A suggestion on a retired budget line is booked as the import would have
        # booked it: to the committee the line folded into, keeping the line's name
        # as the purpose ("Meeting Food"). What is stored and logged is that booking.
        if sent["purpose"] == "":
            committee, purpose = current_booking(int(raw), COMMITTEE_PURPOSE.get(int(raw), "") or None)
        elif sent["purpose"] == NO_PURPOSE:
            committee, purpose = current_committee_id(int(raw)), None
        elif sent["purpose"] in PURPOSES:
            committee, purpose = current_committee_id(int(raw)), sent["purpose"]
        else:
            problems.append(f"Transaction {tid}: that is not one of the purposes.")
            continue
        decisions.append({"row": row, "committee": committee, "purpose": purpose})
    return decisions, taken, problems


def _label(decision: dict, era: str, actor: str) -> dict:
    """One training example: what was chosen, beside what the categorizer had proposed (M19)."""
    row, tid = decision["row"], int(decision["row"]["transactionid"])
    suggestion = row["suggested_committee"]
    return {
        "source": "review",
        "source_ref": "review-queue",
        "era": era,
        "transaction_id": tid,
        "transaction_date": str(row["transaction_date"]),
        "amount": float(row["amount"]),
        "details": str(row["details"]),
        "account": None if pd.isna(row["account"]) else str(row["account"]),
        "committee_id": decision["committee"],
        "purpose": decision["purpose"],
        "model_committee": int(suggestion) if suggestion is not None and not pd.isna(suggestion) else None,
        "model_confidence": float(row["confidence"]),
        "model_source": str(row["match_source"]),
        "labeled_by": actor,
        # Keyed on the transaction, so deciding a row again logs nothing twice.
        "natural_key": f"review:{tid}",
    }


@router.post(ROUTE)
def book(
    request: Request,
    posted: list = Depends(_posted),
    _reader: Identity = Depends(_gate),          # first: is the page theirs at all
    identity: Identity = Depends(who.writer),    # then: may they change anything (the President may not)
):
    data.backend()
    chosen, back = _read(posted)
    decisions, taken, problems = _decisions(chosen)
    if problems:
        said = " ".join(problems[:5]) + (f" And {len(problems) - 5} more." if len(problems) > 5 else "")
        render.flash(request, "error", f"Nothing was saved. {said}")
        return RedirectResponse(back, status_code=303)

    left = (
        f" {_plural(len(taken), 'row was', 'rows were')} no longer uncategorized and "
        f"{'was' if len(taken) == 1 else 'were'} left as stored."
    ) if taken else ""
    if not decisions:
        render.flash(request, "warn" if taken else "good", ("No committee was chosen, so nothing was saved." if not taken else "Nothing was saved.") + left)
        return RedirectResponse(back, status_code=303)

    changes = [TransactionChange(transaction_id=int(d["row"]["transactionid"]), purpose=d["purpose"], budget_category=d["committee"]) for d in decisions]
    result = repo.update_transactions(changes, identity.email)
    if result.error and not result.updated:
        render.flash(request, "error", f"Could not save those choices: {result.error}")
        return RedirectResponse(back, status_code=303)

    # Labels for the rows that were booked, whether or not the choice agreed with the
    # suggestion: overrides are the most informative rows in the set, so a failure to
    # log them is said, not swallowed.
    failed = set(result.failed)
    era = current_era()
    labels = [_label(d, era, identity.email) for d in decisions if int(d["row"]["transactionid"]) not in failed]
    message = f"Categorized {_plural(result.updated, 'transaction', 'transactions')}."
    kind = "good"
    logged = repo.record_labels(labels, identity.email)
    if logged.error:
        kind, message = "warn", message + f" Saved, but the training log failed: {logged.error}"
    else:
        overrides = sum(
            1 for item in labels
            if item["model_committee"] is not None and current_committee_id(item["model_committee"]) != item["committee_id"]
        )
        message += f" Logged {logged.updated:,} for training" + (f" ({overrides:,} overrode the suggestion)." if overrides else ".")
    if result.error:
        kind, message = "error", f"{result.error} {message}"
    elif taken:
        kind = "warn"
    data.forget()   # every list is read again, so the booked rows leave this one
    render.flash(request, kind, message + left)
    return RedirectResponse(back, status_code=303)
