"""
Dues > Roster (`ais_fmd/views/Roster.py`): the membership list for a semester, set beside who has paid.

  GET  /dues/roster                 the roster for a semester and its six lists (?semester=&view=&order=)
  POST /dues/roster                 read an uploaded membership list and show it; writes nothing
  POST /dues/roster/save            replace the semester's roster with the list that was read
  POST /dues/roster/alias           confirm a likely match: teach the roster that spelling
  GET  /dues/roster/unpaid.csv      the chase list
  GET  /dues/roster/claims.csv      members who say they paid, with no payment found

The Treasurer's page (and the Admin's); the President reads it and may preview a
list, with no way to save. A Member is refused by the view's own role and a VP by
the hub's gate. The two writes go through the shared repository, which refuses the
President again on its own.

Member names stay out of addresses: the semester, the list being shown and its
order are in the address, a confirmation is a form post, and the alias that is
stored is worked out here from the roster and the payments, never taken from the
form.
"""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as FormRefused

import data
import identity as who
import membership
import render
import tables
from freshterm import opens_on
from ais_fmd.auth import Identity
from ais_fmd.data import repositories as repo
from ais_fmd.domain.terms import ordered_semesters, term_id_for_semester

router = APIRouter()
ROUTE = "/dues/roster"
_gate = who.tab("dues", ROUTE)

_TOO_BIG = who.Refused(
    "That file is too large.",
    f"The most is {membership.MOST_BYTES // (1024 * 1024)} MB. A membership sheet is far smaller: check it is the right file.",
    status=413,
)
_STALE = who.Refused(
    "That list can no longer be read.",
    "It was read too long ago, or by someone else. Nothing was saved. Upload the membership list again.",
    status=422,
)


def _semesters(identity: Identity, bundle, asked: str | None) -> tuple[list[str], str]:
    semesters = ordered_semesters(bundle.terms)
    if not semesters:
        return [], ""
    return semesters, asked if asked in semesters else opens_on(identity, bundle)


def _href(semester: str, view: str = "", order: str = "") -> str:
    query = {"semester": semester}
    if view and view != membership.VIEWS[0]:
        query["view"] = view
    if order:
        query["order"] = order
    return f"{ROUTE}?{urlencode(query)}"


def _page(request: Request, identity: Identity, semester_asked: str | None, *, view: str = "", order: str | None = None,
          staged: dict | None = None, problem: membership.Unreadable | None = None,
          failure: tuple[str, str] | None = None, code: int = 200):
    data.backend()
    bundle = repo.load_bundle()
    semesters, semester = _semesters(identity, bundle, semester_asked)
    if not semesters:
        return render.page(request, "roster.html", {"empty": True}, status=code)

    term_id = term_id_for_semester(bundle.terms, semester) or ""
    stored = repo.load_members(term_id)
    which = view if view in membership.VIEWS else membership.VIEWS[0]
    context = {
        "semesters": semesters, "semester": semester, "can_save": identity.can_write, "read_only": identity.read_only,
        "kinds": ",".join(membership.KINDS), "has_roster": not stored.empty, "stored": len(stored),
        "problem": {"headline": problem.headline, "detail": problem.detail} if problem else None,
        "warnings": problem.warnings if problem else [], "failure": failure,
        "preview": membership.preview(staged, len(stored)) if staged else None,
        # The President's page shows the list that was read and carries nothing to send back.
        "sealed": membership.seal(staged) if staged and identity.can_write else "",
    }
    if not stored.empty:
        columns = membership.COLUMNS.get(which)
        kept = tables.chosen(columns, order) if columns else ""
        context |= membership.view(
            membership.reconcile(bundle, semester, stored), which, kept,
            lambda view, order: _href(semester, view, order),
        )
        context["downloads"] = {key: f"{ROUTE}/{key}.csv?{urlencode({'semester': semester})}" for key in ("unpaid", "claims")}
    return render.page(request, "roster.html", context, status=code)


@router.get(ROUTE)
def roster(request: Request, identity: Identity = Depends(_gate)):
    asked = request.query_params
    return _page(request, identity, asked.get("semester"), view=asked.get("view", ""), order=asked.get("order"))


# --- Reading a list ----------------------------------------------------------------------


async def _sent(request: Request) -> tuple[str, str, bytes]:
    """The semester, and the uploaded file's name and bytes. Refused before it is read when plainly too large."""
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > membership.MOST_BYTES + 64 * 1024:
        raise _TOO_BIG
    try:
        form = await request.form(max_files=1, max_fields=4)
    except FormRefused:
        raise who.Refused("That is not a roster upload.", "Choose one file and send it from the page.", status=400) from None
    semester = form.get("semester")
    sent = form.get("list")
    if not isinstance(sent, UploadFile) or not sent.filename:
        return str(semester or ""), "", b""
    content = await sent.read(membership.MOST_BYTES + 1)
    if len(content) > membership.MOST_BYTES:
        raise _TOO_BIG
    return str(semester or ""), membership.name_of(sent.filename), content


@router.post(ROUTE)
def read(request: Request, sent: tuple[str, str, bytes] = Depends(_sent), identity: Identity = Depends(_gate)):
    asked, name, content = sent
    data.backend()
    bundle = repo.load_bundle()
    semesters, semester = _semesters(identity, bundle, asked)
    if not semesters or asked != semester:
        raise who.Refused("That is not one of the semesters.", "Nothing was read. Choose the semester on the page first.", status=422)
    if not name:
        nothing = membership.Unreadable("No file was chosen", "Choose the membership sheet, then press Read this list.")
        return _page(request, identity, semester, problem=nothing, code=422)
    term_id = term_id_for_semester(bundle.terms, semester) or ""
    try:
        staged = membership.stage(name, content, semester, term_id, identity.email)
    except membership.Unreadable as problem:
        return _page(request, identity, semester, problem=problem, code=422)
    return _page(request, identity, semester, staged=staged)


# --- The two writes ----------------------------------------------------------------------


async def _fields(request: Request) -> dict[str, str]:
    try:
        form = await request.form(max_fields=6)
    except FormRefused:
        raise who.Refused("That is not a form from this page.", "Nothing was saved.", status=400) from None
    return {name: value for name, value in form.multi_items() if isinstance(value, str)}


@router.post(ROUTE + "/save")
def save(request: Request, fields: dict = Depends(_fields), _page_gate: Identity = Depends(_gate),
         identity: Identity = Depends(who.writer)):
    staged = membership.unseal(fields.get("staged"), identity.email)
    if staged is None:
        raise _STALE
    data.backend()
    bundle = repo.load_bundle()
    semester = staged["semester"]
    # The term is looked up again: the list was read for a semester, and that semester must still be here.
    if semester not in ordered_semesters(bundle.terms) or term_id_for_semester(bundle.terms, semester) != staged["term"]:
        raise _STALE
    result = repo.replace_members(staged["term"], membership.to_store(staged), staged["file"], identity.email)
    if not result.ok:
        return _page(request, identity, semester, staged=staged, code=502,
                     failure=("Could not save the roster", f"Nothing was changed. {result.error or ''}".strip()))
    data.forget()
    render.flash(request, "good", f"Saved {result.updated:,} members to {semester}.")
    return RedirectResponse(_href(semester), status_code=303)


@router.post(ROUTE + "/alias")
def alias(request: Request, fields: dict = Depends(_fields), _page_gate: Identity = Depends(_gate),
          identity: Identity = Depends(who.writer)):
    data.backend()
    bundle = repo.load_bundle()
    semesters, semester = _semesters(identity, bundle, fields.get("semester"))
    if not semesters or semester != fields.get("semester"):
        raise who.Refused("That is not one of the semesters.", "Nothing was saved.", status=422)
    term_id = term_id_for_semester(bundle.terms, semester) or ""
    stored = repo.load_members(term_id)
    pairs = [] if stored.empty else membership.likely(membership.reconcile(bundle, semester, stored))
    # The member and the spelling must be a match this page is offering now. The spelling the form
    # carries is only compared; what is stored is the one worked out here.
    pair = next((p for p in pairs if p["key"] == fields.get("member") and p["alias"] == fields.get("seen")), None)
    if pair is None:
        return _page(request, identity, semester, view="likely", code=409, failure=(
            "That match is no longer open",
            "Nothing was saved. The roster or the payments have changed since the page was loaded; the list below is current.",
        ))
    result = repo.add_member_alias(term_id, pair["key"], pair["alias"], identity.email)
    if not result.ok:
        return _page(request, identity, semester, view="likely", code=502,
                     failure=("Could not save that alias", f"Nothing was changed. {result.error or ''}".strip()))
    data.forget()
    render.flash(request, "good", f"Taught the roster '{pair['payer']}' = {pair['member']}.")
    return RedirectResponse(_href(semester, "likely"), status_code=303)


# --- The two lists as files --------------------------------------------------------------


def _download(request: Request, identity: Identity, which: str, stem: str) -> Response:
    data.backend()
    bundle = repo.load_bundle()
    semesters, semester = _semesters(identity, bundle, request.query_params.get("semester"))
    term_id = term_id_for_semester(bundle.terms, semester) or "" if semesters else ""
    stored = repo.load_members(term_id) if term_id else None
    if stored is None or stored.empty:
        raise who.Refused("There is no roster for that semester.", "Upload a membership list first.", status=404)
    body = membership.as_csv(membership.reconcile(bundle, semester, stored), which)
    safe = "".join(c for c in term_id if c.isalnum() or c in "-_") or "term"
    return Response(body, media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="{stem}-{safe}.csv"', "Cache-Control": "no-store",
    })


@router.get(ROUTE + "/unpaid.csv")
def unpaid_file(request: Request, identity: Identity = Depends(_gate)):
    return _download(request, identity, "unpaid", "unpaid")


@router.get(ROUTE + "/claims.csv")
def claims_file(request: Request, identity: Identity = Depends(_gate)):
    return _download(request, identity, "claims", "disputed")
