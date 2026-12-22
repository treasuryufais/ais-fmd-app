"""
Transactions > Needs attention (the Review Queue): everything waiting on the
treasurer, from every statement.

  GET  /transactions/review                 the page; `view` picks one of the three lists
  POST /transactions/review                 book the chosen uncategorized rows
  POST /transactions/review/flags/{id}      the treasurer's verdict on one VP flag
  POST /transactions/review/check           start one metered run of the AI check
  POST /transactions/review/checks/{id}     close one of the AI check's flags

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

A verdict on a flag is checked against the flag as it stands now: it must still be
open, the committee or event chosen must be one this page offers for it, and a
charge that moved since it was flagged cannot be moved again from here.
"""

from __future__ import annotations

from urllib.parse import urlencode

import pandas as pd
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from starlette.exceptions import HTTPException as FormRefused

import aicheck
import attention
import charts as draw
import data
import disputes
import identity as who
import nav
import render
from ais_fmd.auth import Identity
from ais_fmd.config.categories import PURPOSES, committee_name, current_booking, current_committee_id
from ais_fmd.data import repositories as repo
from ais_fmd.data.backend import TransactionChange
from ais_fmd.domain import flags as flags_domain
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


def _page(request: Request, identity: Identity, *, view: str | None = None, problem: dict | None = None, code: int = 200):
    """
    The page. `view` forces one of the lists (a verdict that could not be applied
    comes back to the disputes); `problem` is that verdict: the flag, what was
    wrong with each field, and what was typed.
    """
    data.backend()
    transactions = repo.load_transactions()
    if transactions.empty:
        return render.page(request, "review.html", {"empty": True})

    counts = attention.counts(transactions)
    asked = view or request.query_params.get("view")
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
    elif view == "disputes":
        charges = nav.way_to(identity, "events", "/events/charges")
        context.update(
            d=disputes.view(transactions), problem=problem or {}, max_reply=disputes.MAX_REPLY,
            link_verdicts=disputes.LINK_VERDICTS, charges=charges if charges == "/events/charges" else None,
        )
    else:
        run = request.query_params.get("run", "")
        context.update(a=aicheck.view(transactions, int(run) if run.isdigit() and len(run) < 12 else None))
    response = render.page(request, "review.html", context, status=code)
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


# --- The verdict on a VP's flag ----------------------------------------------------------


def _checked_verdict(card: dict, verdict: str, destination: str, event: str, reply: str) -> dict:
    """What is wrong with this verdict for this flag, by field. Empty means it can be applied."""
    errors = {}
    if len(reply) > disputes.MAX_REPLY:
        errors["reply"] = f"Keep the reply under {disputes.MAX_REPLY} characters (this is {len(reply)})."
    if card["kind"] == "link":
        if verdict not in disputes.LINK_VERDICTS:
            errors["verdict"] = "Choose what to do with the link."
        elif verdict == "restore" and not card["can_restore"]:
            errors["verdict"] = "This dispute does not record which event it pointed to, so the link cannot be restored."
        elif verdict == "relink" and not (event.isdigit() and int(event) in {eid for eid, _ in card["others"]}):
            errors["event"] = "Choose one of the events listed."
    elif verdict == "move" and card["moved_since"]:
        errors["verdict"] = "This charge has moved since it was flagged, so it cannot be moved again from here."
    elif verdict not in disputes.VERDICTS:
        errors["verdict"] = "Choose a decision."
    elif verdict == "move" and not (destination.isdigit() and int(destination) in {cid for cid, _ in card["destinations"]}):
        errors["destination"] = "Choose the committee to move it to."
    return errors


@router.post(ROUTE + "/flags/{flag_id}")
def decide(
    request: Request,
    flag_id: int,
    verdict: str = Form(""),
    destination: str = Form(""),
    event: str = Form(""),
    reply: str = Form(""),
    _reader: Identity = Depends(_gate),
    identity: Identity = Depends(who.writer),
):
    data.backend()
    back = RedirectResponse(_link("disputes"), status_code=303)
    card = disputes.find(disputes.view(repo.load_transactions()), flag_id)
    if card is None:
        render.flash(request, "warn", "That flag is no longer open, so nothing was changed.")
        return back

    reply = reply.strip()
    typed = {"verdict": verdict, "destination": destination, "event": event, "reply": reply}
    errors = _checked_verdict(card, verdict, destination, event, reply)
    if errors:
        return _page(request, identity, view="disputes", problem={"flag": flag_id, "errors": errors, "typed": typed}, code=422)

    if card["kind"] == "link":
        result = repo.resolve_event_dispute(flag_id, verdict, identity.email, event_id=int(event) if verdict == "relink" else None, note=reply)
        done = {
            "restore": f"Link restored to {card['pointed']}. The dispute is closed.",
            "relink": "Linked to the other event. The dispute is closed.",
            "leave": "Left unlinked. The dispute is closed and that match will not be suggested again.",
        }[verdict]
    elif verdict == "move":
        result = repo.move_flagged_charge(flag_id, int(destination), identity.email, reply)
        done = f"Moved to {committee_name(int(destination))}. The flag is closed and every total has updated."
    elif verdict == "keep":
        result = repo.resolve_flag(flag_id, flags_domain.DISMISSED, identity.email, reply)
        done = f"Flag closed. The charge stays with {card['current_name']}."
    else:
        result = repo.resolve_flag(flag_id, flags_domain.RESOLVED, identity.email, reply)
        done = "Flag marked resolved."

    if result.error:
        # Left on the page with what was chosen. If the charge did move but the flag
        # could not close, the card now says it has moved, and the flag can be closed.
        return _page(request, identity, view="disputes", problem={"flag": flag_id, "errors": {"save": result.error}, "typed": typed}, code=502)
    data.forget()
    if result.updated:
        render.flash(request, "good", done)
    else:
        render.flash(request, "warn", "That flag was already closed, so nothing was changed.")
    return back


# --- The AI check ------------------------------------------------------------------------


@router.post(ROUTE + "/check")
def check(request: Request, _reader: Identity = Depends(_gate), identity: Identity = Depends(who.writer)):
    """
    One metered run over the charges not yet checked. The shared run decides what is
    sent and refuses when the model is off, the month's cap is reached or another run
    is going; this only starts it and says what it did. It changes no booking.
    """
    data.backend()
    report = repo.run_spend_review(identity.email)
    render.flash(request, *aicheck.summary(report))
    data.forget()
    # The run's own table is shown on the page that follows, by its id in the address.
    return RedirectResponse(_link("ai") + (f"&run={report.run_id}" if report.run_id is not None else ""), status_code=303)


@router.post(ROUTE + "/checks/{review_id}")
def close_check(
    request: Request,
    review_id: int,
    status: str = Form(""),
    _reader: Identity = Depends(_gate),
    identity: Identity = Depends(who.writer),
):
    if status not in aicheck.CLOSINGS:
        raise who.Refused("That is not one of the choices.", "A flag is closed as Done or as Fine as booked.", status=422)
    data.backend()
    result = repo.resolve_spend_review(review_id, status, identity.email)
    if result.error:
        render.flash(request, "error", f"Could not close it: {result.error}")
    elif result.updated:
        render.flash(request, "good", "Closed.")
    else:
        render.flash(request, "warn", "That flag was already closed, so nothing was changed.")
    data.forget()
    return RedirectResponse(_link("ai"), status_code=303)
