"""
Alerts & Data Quality > Alerts & Reports (`ais_fmd/views/Reports.py`).

  GET /alerts           the page: what needs attention, or the board pack
  GET /alerts/report    the semester report, as a file (or `?inline=1`, for the preview)

Everyone but a VP: both halves are about the whole organisation. The semester and
which half is showing live in the address (`?semester=Fall+2026&view=pack`).

Alerts report on the state of the finances; Data Quality, the hub's other view,
reports on the integrity of the records.
"""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

import data
import identity as who
import nav
import render
from freshterm import opens_on
from ais_fmd.auth import Identity
from ais_fmd.data import repositories as repo
from ais_fmd.domain import report as report_domain
from ais_fmd.domain.terms import ordered_semesters

router = APIRouter()
_gate = who.tab("alerts", "/alerts")

VIEWS = {"alerts": "Alerts", "pack": "Board pack"}
# Where each alert's action leads: (page, the hub view to open on).
ACTION_TARGETS = {
    "unreconciled": ("reconciliation", None),
    "uncategorized_backlog": ("transactions", "/transactions/review"),
    "stale_data": ("transactions", "/transactions/import"),
    "unbudgeted_spend": ("treasury", None),
}
PILLS = {"critical": "over", "warning": "approaching", "info": "muted"}


def _chosen(request: Request, identity: Identity) -> tuple[object, list[str], str | None]:
    """(the data, the semesters, the one this request is about)."""
    data.backend()  # sample mode: makes sure the sample database exists before the first read
    bundle = repo.load_bundle()
    semesters = ordered_semesters(bundle.terms)
    if not semesters:
        return bundle, semesters, None
    asked = request.query_params.get("semester")
    return bundle, semesters, asked if asked in semesters else opens_on(identity, bundle)


def _alerts(identity: Identity, semester: str) -> dict:
    alerts = repo.evaluate_alerts(semester=semester)
    rows = []
    for alert in alerts:
        target = ACTION_TARGETS.get(alert.code)
        rows.append({
            "severity": alert.severity, "pill": PILLS.get(alert.severity, "muted"),
            "title": alert.title, "detail": alert.detail, "action": alert.action,
            # A link only where this person can open the page it names.
            "href": nav.way_to(identity, *target) if alert.action and target else None,
        })
    return {
        "rows": rows,
        "counts": [
            ("Critical", sum(1 for a in alerts if a.severity == "critical")),
            ("Warnings", sum(1 for a in alerts if a.severity == "warning")),
            ("For information", sum(1 for a in alerts if a.severity == "info")),
        ],
    }


def _pack(bundle, semester: str):
    return report_domain.build(bundle.transactions, bundle.budgets, bundle.terms, semester, repo.load_statement_balances())


@router.get("/alerts")
def alerts(request: Request, identity: Identity = Depends(_gate)):
    bundle, semesters, semester = _chosen(request, identity)
    if semester is None:
        return render.page(request, "alerts.html", {"empty": ("No terms defined", "Add an academic term first.")})
    view = request.query_params.get("view")
    view = view if view in VIEWS else "alerts"

    def link(**changes) -> str:
        now = {"semester": semester, "view": view, **changes}
        return "/alerts?" + urlencode({k: v for k, v in now.items() if not (k == "view" and v == "alerts")})

    context = {
        "empty": None, "semesters": semesters, "semester": semester, "view": view,
        "views": [{"label": label, "href": link(view=key), "current": key == view} for key, label in VIEWS.items()],
    }
    if view == "alerts":
        context["a"] = _alerts(identity, semester)
    else:
        pack = _pack(bundle, semester)
        report = "/alerts/report?" + urlencode({"semester": semester})
        context["p"] = {
            "narrative": pack.narrative,
            "metrics": [
                ("Income", f"${pack.totals['income']:,.2f}"), ("Expenses", f"${pack.totals['expenses']:,.2f}"),
                ("Net", f"${pack.totals['net']:,.2f}"), ("Outstanding items", f"{len(pack.alerts):,}"),
            ],
            "download": report, "preview": report + "&inline=1",
        }
    return render.page(request, "alerts.html", context)


@router.get("/alerts/report")
def report(request: Request, identity: Identity = Depends(_gate)):
    """The board pack: a self-contained HTML file that opens in any browser and prints to PDF."""
    bundle, _, semester = _chosen(request, identity)
    if semester is None:
        raise who.Refused("There is no report to make.", "Add an academic term first.", status=404)
    html = report_domain.to_html(_pack(bundle, semester))
    # The file is a document, never a page of this site: it may not run script or be framed elsewhere.
    headers = {"Content-Security-Policy": "sandbox; frame-ancestors 'self'", "X-Content-Type-Options": "nosniff"}
    if request.query_params.get("inline") != "1":
        headers["Content-Disposition"] = f'attachment; filename="AIS_{semester.replace(" ", "_")}_report.html"'
    return Response(html, media_type="text/html", headers=headers)
