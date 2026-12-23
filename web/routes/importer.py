"""
Transactions > Import & review: a bank statement, from the file to the books.

  GET  /transactions/import            choose a file; the statements already in the books
  POST /transactions/import            read the file: set aside what is already stored, sort the rest by the rules
  POST /transactions/import/review     the same statement again, with the choices sent so far applied
  POST /transactions/import/ask        one metered Haiku run over the rows the rules left
  POST /transactions/import/save       write the new rows to the books
  GET  /transactions/import?saved=1    what was just saved, and its AI check
  POST /transactions/import/balance    what the bank said the account held on the file's last day

Nothing is kept on the server between these. The statement, once read, rides in
the page as a signed field (web/upload.py) and every later request starts from
it; only a row's committee and purpose are taken from the form, and those are
checked against what the page offers.

Reading a file writes nothing, so the President may do it and see how the rules
would sort it. Asking Haiku costs money and saving writes: both are the
Treasurer's (and Admin's). A Member and a VP are refused by the hub's gate.

After a save, and when a file held nothing new, the page asks what the bank said
the account held on the file's last day. That one number and the file's own rows
give the balance on its first day, so the period is recorded and checked exactly
as Reconciliation records one, and Home's balance is the bank's.

Saving goes through the shared insert: the rows and the file's marker commit
together or not at all, the database's own unique index rejects a row that is
already there, and rows left with no committee wait in Needs attention.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as FormRefused

import aicheck
import data
import identity as who
import render
import upload
from ais_fmd.auth import Identity
from ais_fmd.data import repositories as repo
from ais_fmd.domain import reconcile

router = APIRouter()
ROUTE = "/transactions/import"
_gate = who.tab("transactions", ROUTE)

MOST_FIELDS = 4 * upload.MOST_ROWS + 40     # a pick, a committee and a purpose for every row, and some room
SAVED = "imported"                          # the session's note of the statement just saved
_TOO_BIG = who.Refused(
    "That file is too large.",
    f"The most is {upload.MOST_BYTES // (1024 * 1024)} MB. Export a shorter range of dates and upload the parts one after another.",
    status=413,
)


# --- The pages ---------------------------------------------------------------------------


def _common(identity: Identity) -> dict:
    return {"can_book": identity.can_write, "read_only": identity.read_only, "source_name": upload.SOURCE_NAME,
            "most_mb": upload.MOST_BYTES // (1024 * 1024), "kinds": ",".join(upload.KINDS)}


def _start(request: Request, identity: Identity, *, problem: upload.Unreadable | None = None, code: int = 200):
    data.backend()
    context = _common(identity) | {
        "state": "start",
        "bar": upload.bar_unreadable(problem.file) if problem and problem.file else upload.bar_start(),
        "problem": {"headline": problem.headline, "parts": problem.detail.split("\n\n")} if problem else None,
        "warnings": problem.warnings if problem else [],
        "statements": upload.statements(repo.load_transactions()),
    }
    return render.page(request, "import.html", context, status=code)


def _staged(request: Request, identity: Identity, staged: dict, posted: dict[str, str], *,
            notice: tuple[str, str] | None = None, code: int = 200, balance: tuple[str, str] | None = None):
    context = _common(identity) | upload.view(staged, posted) | {"notice": notice}
    if not identity.can_write:
        context["balance"] = None                # recording a balance writes: the President reads
    elif balance is not None:
        context["balance"] = upload.balance_card(staged.get("bank"), *balance)
    return render.page(request, "import.html", context, status=code)


def _done(request: Request, identity: Identity, saved: dict, *, typed: str = "", problem: str = "", code: int = 200):
    data.backend()
    transactions = repo.load_transactions()
    context = _common(identity) | upload.done(saved, transactions) | {
        "state": "done", "message": saved.get("message", ""), "a": aicheck.view(transactions), "closings": aicheck.CLOSINGS,
        "balance": upload.balance_card(saved.get("bank"), typed, problem) if identity.can_write else None,
    }
    return render.page(request, "import.html", context, status=code)


@router.get(ROUTE)
def start(request: Request, identity: Identity = Depends(_gate)):
    saved = request.session.get(SAVED)
    if request.query_params.get("saved") == "1" and isinstance(saved, dict) and saved.get("by") == identity.email:
        return _done(request, identity, saved)
    return _start(request, identity)


# --- Reading a file ----------------------------------------------------------------------


async def _file(request: Request) -> tuple[str, bytes]:
    """The uploaded file's name and bytes. Refused before it is read when it is plainly too large."""
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > upload.MOST_BYTES + 64 * 1024:
        raise _TOO_BIG
    try:
        form = await request.form(max_files=1, max_fields=4)
    except FormRefused:
        raise who.Refused("That is not a statement upload.", "Choose one file and send it from the page.", status=400) from None
    sent = form.get("statement")
    if not isinstance(sent, UploadFile) or not sent.filename:
        return "", b""
    content = await sent.read(upload.MOST_BYTES + 1)
    if len(content) > upload.MOST_BYTES:
        raise _TOO_BIG
    return upload.name_of(sent.filename), content


@router.post(ROUTE)
def read(request: Request, sent: tuple[str, bytes] = Depends(_file), identity: Identity = Depends(_gate)):
    name, content = sent
    if not name:
        nothing = upload.Unreadable("No file was chosen", "Choose the export from Wells Fargo, then press Read this statement.")
        return _start(request, identity, problem=nothing, code=422)
    data.backend()
    try:
        staged = upload.stage(name, content, identity.email)
    except upload.Unreadable as problem:
        return _start(request, identity, problem=problem, code=422)
    return _staged(request, identity, staged, {})


# --- Working on a staged statement -------------------------------------------------------


async def _posted(request: Request) -> dict[str, str]:
    try:
        form = await request.form(max_fields=MOST_FIELDS)
    except FormRefused:
        raise who.Refused("That is more than one statement's worth of choices.", "Upload the file again.", status=413) from None
    return {name: value.strip() if name != "staged" else value for name, value in form.multi_items() if isinstance(value, str)}


def _open(posted: dict[str, str], identity: Identity) -> dict:
    staged = upload.unseal(posted.get("staged"), identity.email)
    if staged is None:
        raise who.Refused(
            "That statement can no longer be read.",
            f"It was uploaded more than {upload.HOURS} hours ago, by someone else, or before the site last restarted. "
            "Nothing was saved. Upload the file again.",
            status=422,
        )
    return staged


@router.post(ROUTE + "/review")
def again(request: Request, posted: dict[str, str] = Depends(_posted), identity: Identity = Depends(_gate)):
    staged = _open(posted, identity)
    data.backend()
    if posted.get("skip") == "1":
        staged = {**staged, "skip": True}
    return _staged(request, identity, staged, posted)


@router.post(ROUTE + "/ask")
def ask(request: Request, posted: dict[str, str] = Depends(_posted),
        _reader: Identity = Depends(_gate), identity: Identity = Depends(who.writer)):
    """
    One metered run. The shared run decides what is sent and refuses when the
    model is off, the month's cap is reached or another run is going. A statement
    Haiku has already answered is not sent twice.
    """
    staged = _open(posted, identity)
    data.backend()
    if staged.get("haiku") is not None:
        return _staged(request, identity, staged, posted, notice=("warn", "Haiku has already looked at this statement. Nothing was sent."))
    final, _problems = upload.settle(staged, posted)
    decided = {index for index, settled in enumerate(final) if settled["chose"]}
    answered, report = upload.ask(staged, decided, identity.email)
    if not report.started:
        return _staged(request, identity, staged, posted, notice=("warn", f"Nothing was sent. {report.refusal or ''}".strip()))
    # A row Haiku booked is a different kind of row now: what the page sent for it as an open row no longer applies.
    booked = {str(index) for index, (before, after) in enumerate(zip(staged["rows"], answered["rows"]))
              if before["committee"] is None and after["committee"] is not None}
    kept = {name: value for name, value in posted.items() if name.rpartition("-")[2] not in booked}
    return _staged(request, identity, answered, kept)


@router.post(ROUTE + "/save")
def save(request: Request, posted: dict[str, str] = Depends(_posted),
         _reader: Identity = Depends(_gate), identity: Identity = Depends(who.writer)):
    staged = _open(posted, identity)
    data.backend()
    if not staged["rows"]:
        return RedirectResponse(ROUTE, status_code=303)
    final, problems = upload.settle(staged, posted)
    if problems:
        more = f" And {len(problems) - 4} more." if len(problems) > 4 else ""
        return _staged(request, identity, staged, posted, code=422,
                       notice=("error", "Nothing was saved. " + " ".join(problems[:4]) + more))
    counts = upload.tally(staged, final)
    receipt = repo.insert_transactions(upload.to_insert(staged, final), staged["file"], identity.email)
    if not receipt.ok:
        return _staged(request, identity, staged, posted, code=502,
                       notice=("error", f"Saving failed — nothing was written. {receipt.error or ''}".strip()))
    data.forget()
    message = f"Saved {receipt.inserted} transaction(s) from {staged['file']}." + (
        f" {receipt.duplicates_skipped} rejected as duplicates by the database." if receipt.duplicates_skipped else ""
    )
    request.session[SAVED] = {
        "by": identity.email, "file": staged["file"], "bank": staged.get("bank"), "message": message, "inserted": receipt.inserted,
        "duplicates": counts["duplicates"], "by_rules": counts["by_rules"], "by_haiku": counts["by_haiku"],
        "haiku_used": counts["haiku_used"], "left": counts["left"],
    }
    return RedirectResponse(ROUTE + "?saved=1", status_code=303)


# --- What the bank said ------------------------------------------------------------------


@router.post(ROUTE + "/balance")
def balance(request: Request, posted: dict[str, str] = Depends(_posted),
            _reader: Identity = Depends(_gate), identity: Identity = Depends(who.writer)):
    """
    The bank's balance on the last day of a file. Which file comes from the server's
    own note of the statement just saved, or from the signed statement the page
    carries when nothing in it was new; the account, the days and the total are
    never taken from the form.
    """
    staged = _open(posted, identity) if posted.get("staged") else None
    saved = request.session.get(SAVED)
    if staged is None and not (isinstance(saved, dict) and saved.get("by") == identity.email):
        raise who.Refused("There is no statement to record a balance for.", "Nothing was saved. Upload the file again.", status=409)
    source = staged if staged is not None else saved
    bank = upload.bank_of(source.get("bank"))
    if bank is None:
        raise who.Refused("That statement was read before balances were asked for.", "Nothing was saved. Upload the file again.", status=409)
    typed = posted.get("balance", "")
    amount = upload.balance_typed(typed)
    if amount is None:
        problem = "Enter the balance first." if not typed else "Enter the balance as dollars and cents, like 4,512.07."
        if staged is not None:
            data.backend()
            return _staged(request, identity, staged, {}, code=422, balance=(typed[:40], problem))
        return _done(request, identity, saved, typed=typed[:40], problem=problem, code=422)

    data.backend()
    opening = amount - bank["total"]
    result = repo.record_statement_balance(
        {"account": bank["account"], "period_start": bank["first"].isoformat(), "period_end": bank["last"].isoformat(),
         "opening_balance": float(opening), "closing_balance": float(amount), "source_file": source["file"]},
        identity.email,
    )
    if result.error:
        raise who.Refused("The balance could not be saved.", f"Nothing was saved. {result.error}", status=502)
    data.forget()
    check = reconcile.reconcile_period(
        repo.load_transactions(), account=bank["account"], period_start=bank["first"], period_end=bank["last"],
        opening_balance=opening, closing_balance=amount,
    )
    render.flash(request, "good" if check.balanced else "warn", check.explain())
    return RedirectResponse(ROUTE + ("" if staged is not None else "?saved=1"), status_code=303)
