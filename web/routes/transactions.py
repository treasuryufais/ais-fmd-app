"""
Transactions > All transactions.

  GET  /transactions          the page
  GET  /transactions/table    the table alone, swapped in by HTMX when a filter changes
  POST /transactions/save     save staged category changes and confirm ticked event matches

The filters, the order (`sort=-amount`) and the page are all in the address.

Everyone but a VP reads it: it lists every committee's money. A VP's own list is
/committee/transactions. Saving is the Treasurer's (and Admin's). The edit controls
are shown only to them, and the save route refuses everyone else whatever they send.

A save is compared with what the list showed, row by row, and only rows that
differ are written, in one batch (the Streamlit page's finding F6). The event a
tick confirms is worked out here, never read from the page.
"""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from starlette.exceptions import HTTPException as FormRefused

import data
import identity as who
import render
import tables
from freshterm import opens_on
from ais_fmd.auth import Identity
from ais_fmd.config.categories import COMMITTEES, PURPOSES, current_committee_id
from ais_fmd.data import repositories as repo
from ais_fmd.data.backend import TransactionChange

router = APIRouter()
_gate = who.tab("transactions", "/transactions")

COLUMNS = [
    tables.Column("date", "Date", "date"),
    tables.Column("amount", "Amount", "money"),
    tables.Column("details", "Details"),
    tables.Column("committee", "Committee"),
    tables.Column("purpose", "Purpose"),
    tables.Column("event", "Event", sortable=False),
    tables.Column("match", "Match", sortable=False),
]


def _params(request: Request) -> dict:
    p = request.query_params
    page = p.get("page", "1")
    return {
        "semester": p.get("semester"),
        "status": p.get("status", "all") if p.get("status") in data.STATUSES else "all",
        "kind": p.get("kind", "all") if p.get("kind") in data.KINDS else "all",
        "q": p.get("q", ""),
        "page": int(page) if page.isdigit() else 1,
        "sort": tables.chosen(COLUMNS, p.get("sort"), data.NEWEST_FIRST),
    }


def _context(request: Request, identity: Identity) -> dict:
    raw = request.query_params.get("raw") == "1"
    asked = _params(request)
    if asked["semester"] is None:
        data.backend()
        asked["semester"] = opens_on(identity, repo.load_bundle())
    r = data.query(**asked)

    def link(**changes) -> str:
        """This view with one thing changed. What is the page's own choice stays out of the address."""
        now = {"semester": r["semester"], "status": r["status"], "kind": r["kind"], "q": r["q"].strip(),
               "raw": "1" if raw else "", "sort": r["sort"], "page": r["page"], **changes}
        quiet = {"status": "all", "kind": "all", "q": "", "raw": "", "sort": data.NEWEST_FIRST, "page": 1}
        query = {name: value for name, value in now.items() if name not in quiet or value != quiet[name]}
        return "/transactions?" + urlencode(query)

    return {
        "r": r, "raw": raw, "can_edit": identity.can_write, "read_only": identity.read_only,
        # A new order starts again from the first page.
        "headers": tables.headers(COLUMNS, r["sort"], lambda order: link(sort=order, page=1)),
        "sort": "" if r["sort"] == data.NEWEST_FIRST else r["sort"],
        "address": link(),
    }


@router.get("/transactions")
def transactions(request: Request, identity: Identity = Depends(_gate)):
    return render.page(request, "transactions.html", _context(request, identity))


@router.get("/transactions/table")
def transactions_table(request: Request, identity: Identity = Depends(_gate)):
    context = _context(request, identity)
    response = render.page(request, "_table.html", context)
    # The view lives in the address bar, so it can be shared or refreshed.
    response.headers["HX-Push-Url"] = context["address"]
    return response


# --- Saving ----------------------------------------------------------------------------

MOST_FIELDS = 1000      # a full page posts at most 200 rows x 3 fields; anything past this is not this form
FIELDS = ("committee", "purpose", "confirm")
TOO_MANY = ("That is more than one page of changes.", "Save a page at a time.")


async def _posted(request: Request) -> list[tuple[str, str]]:
    try:
        form = await request.form(max_fields=MOST_FIELDS)
    except FormRefused:
        # Starlette's own cap on a form's fields, where the installed version has one.
        raise who.Refused(*TOO_MANY, status=413) from None
    return [(name, value) for name, value in form.multi_items() if isinstance(value, str)]


def _back(address: str) -> str:
    """Where to return after a save: the list as it was filtered, and nowhere off this page."""
    return address if address.startswith("/transactions?") and "\\" not in address and "//" not in address else "/transactions"


def _plural(count: int, one: str, many: str) -> str:
    return f"{count:,} {one if count == 1 else many}"


def _read(posted: list[tuple[str, str]]) -> tuple[dict[int, dict], set[int], str]:
    """The fields that are this form's: per transaction, the committee and purpose sent; and the ticks."""
    edits: dict[int, dict] = {}
    ticks: set[int] = set()
    back = "/transactions"
    for name, value in posted:
        if name == "back":
            back = _back(value)
            continue
        field, _, raw_id = name.partition("-")
        if field not in FIELDS or not raw_id.isdigit() or len(raw_id) > 12:
            continue
        if field == "confirm":
            if value:
                ticks.add(int(raw_id))
        else:
            edits.setdefault(int(raw_id), {})[field] = value.strip()
    return edits, ticks, back


def _changes(edits: dict[int, dict]) -> tuple[list[TransactionChange], list[str]]:
    """
    The rows that differ from what the list showed, and anything sent that the
    form could not have offered. One problem and nothing at all is written.
    """
    shown = data.shown_bookings(set(edits))
    offered = {c.id for c in COMMITTEES if current_committee_id(c.id) == c.id}
    changes, problems = [], []
    for transaction_id, sent in edits.items():
        if transaction_id not in shown:
            problems.append(f"Transaction {transaction_id} is not in the ledger.")
            continue
        committee, purpose = shown[transaction_id]
        if "committee" in sent:
            raw = sent["committee"]
            if raw == "":
                committee = None
            elif raw.isdigit() and (int(raw) in offered or int(raw) == shown[transaction_id][0]):
                committee = int(raw)
            else:
                problems.append(f"Transaction {transaction_id}: that is not one of the committees.")
                continue
        if "purpose" in sent:
            raw = sent["purpose"]
            if raw == "":
                purpose = None
            elif raw in PURPOSES or raw == shown[transaction_id][1]:
                purpose = raw
            else:
                problems.append(f"Transaction {transaction_id}: that is not one of the purposes.")
                continue
        if (committee, purpose) != shown[transaction_id]:
            changes.append(TransactionChange(transaction_id=transaction_id, purpose=purpose, budget_category=committee))
    return changes, problems


@router.post("/transactions/save")
def save(
    request: Request,
    posted: list = Depends(_posted),
    _reader: Identity = Depends(_gate),          # first: is the list theirs at all (a VP's is not)
    identity: Identity = Depends(who.writer),    # then: may they change anything (the President may not)
):
    if len(posted) > MOST_FIELDS:
        raise who.Refused(*TOO_MANY, status=413)
    edits, ticks, back = _read(posted)
    changes, problems = _changes(edits)
    if problems:
        shown_problems = " ".join(problems[:5]) + (f" And {len(problems) - 5} more." if len(problems) > 5 else "")
        render.flash(request, "error", f"Nothing was saved. {shown_problems}")
        return RedirectResponse(back, status_code=303)

    # A tick on a row with nothing suggested, or already confirmed, has nothing to confirm.
    confirmations = sorted(data.suggested_events(ticks).items()) if ticks else []
    if not changes and not confirmations:
        render.flash(request, "good", "No changes to save. Unchanged rows are not written.")
        return RedirectResponse(back, status_code=303)

    said, failed = [], []
    if confirmations:
        linked = repo.link_transactions_to_events(confirmations, identity.email, None)
        if linked.error:
            failed.append(f"Could not confirm event matches: {linked.error}")
        else:
            said.append(f"Confirmed {_plural(linked.updated, 'event match', 'event matches')}.")
    if changes:
        result = repo.update_transactions(changes, identity.email)
        if result.error:
            failed.append(f"Could not save changes: {result.error}")
        elif result.failed:
            ids = ", ".join(str(i) for i in result.failed[:20])
            failed.append(f"{_plural(len(result.failed), 'row', 'rows')} failed to save. Transaction IDs: {ids}")
        if result.updated or (not result.error and not result.failed):
            said.append(
                f"Saved {_plural(result.updated, 'change', 'changes')}."
                + (f" {_plural(result.unchanged, 'row was', 'rows were')} already up to date." if result.unchanged else "")
            )
    data.forget()   # the list is read again, so it shows what is now stored
    render.flash(request, "error" if failed else "good", " ".join(failed + said))
    return RedirectResponse(back, status_code=303)
