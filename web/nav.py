"""
Which pages exist, where they live, and who may open them.

The decision itself is not made here. `ais_fmd.nav.visible_pages` (shared with the
Streamlit app, and tested there) takes the same page list `app.py` holds and
answers for an identity: the short committee-scoped set for a VP, otherwise every
page the role reaches, with the President's My Committee moved up. This module
gives each of those pages a route, and the route gate (`identity.page`) asks the
same function, so a page that is not in someone's navigation cannot be opened by
typing its address either.

`tests/test_nav.py` reads `PAGES` out of the root `app.py` and fails if this copy
drifts from it while both apps are alive.
"""

from __future__ import annotations

from dataclasses import dataclass

import boot  # noqa: F401
from ais_fmd import nav as shared_nav
from ais_fmd.auth import Identity, Role

PROFILE = "Profile"
_VIEWS = "ais_fmd/views/"


@dataclass(frozen=True)
class Tab:
    """One view inside a hub page (`shell.hub` in the Streamlit app)."""

    label: str
    route: str
    view: str           # the Streamlit file it replaces
    role: Role = Role.MEMBER
    built: bool = False
    # Streamlit gives a VP `Assistant.py` directly, not the hub, so no Help tab.
    for_vp: bool = True
    # A view that only changes things (`auth.refuse_read_only`): the read-only President has nothing to open.
    writers_only: bool = False


@dataclass(frozen=True)
class Page:
    key: str
    title: str
    icon: str           # a Material Symbols name
    role: Role
    view: str           # the Streamlit file `app.py` registers
    tabs: tuple[Tab, ...]
    section: str = ""

    @property
    def route(self) -> str:
        """The page's own address: its always-visible tab, or its first."""
        return next((tab.route for tab in self.tabs if tab.role <= self.role), self.tabs[0].route)

    @property
    def built(self) -> bool:
        return all(tab.built for tab in self.tabs)


def _page(key, title, icon, role, view, *tabs, section="") -> Page:
    if not tabs:
        raise ValueError(f"{key} needs at least one tab")
    return Page(key, title, icon, role, _VIEWS + view, tuple(tabs), section)


# The same order as PAGES in app.py.
PAGES: tuple[Page, ...] = (
    _page("home", "Home", "home", Role.MEMBER, "Home.py",
          Tab("Home", "/", "Home.py", built=True)),
    _page("dues", "Dues", "groups", Role.MEMBER, "DuesHub.py",
          Tab("Dues", "/dues", "Dues.py", built=True),
          Tab("Roster", "/dues/roster", "Roster.py", Role.TREASURER, built=True)),
    _page("transactions", "Transactions", "table_rows", Role.MEMBER, "TransactionsHub.py",
          Tab("Import & review", "/transactions/import", "ImportStatement.py", Role.TREASURER, built=True),
          Tab("All transactions", "/transactions", "Transactions.py", built=True),
          Tab("Needs attention", "/transactions/review", "ReviewQueue.py", Role.TREASURER, built=True)),
    _page("events", "Events", "calendar_month", Role.MEMBER, "EventsHub.py",
          Tab("Calendar", "/events", "Events.py", built=True),
          # Who came, counted or typed on a phone: a VP's own committee's events, the treasurer's all of them.
          Tab("Attendance", "/events/attendance", "Events.py", Role.OFFICER, built=True),
          # A VP has the planner under My Plan, so Events is the club calendar for them. Matching charges to
          # events is the treasurer's weekly job, not a VP's (Mason, 2026-12-26).
          Tab("Plan", "/events/plan", "EventPlan.py", Role.OFFICER, for_vp=False, built=True),
          Tab("Charges", "/events/charges", "EventCharges.py", Role.OFFICER, for_vp=False, built=True)),
    _page("planner", "Planner", "insights", Role.TREASURER, "Planner.py",
          Tab("Planner", "/planner", "Planner.py", Role.TREASURER, built=True)),
    _page("assistant", "Assistant", "smart_toy", Role.MEMBER, "AssistantHub.py",
          Tab("Assistant", "/assistant", "Assistant.py", built=True),
          Tab("Help", "/assistant/help", "Runbook.py", for_vp=False, built=True)),
    _page("committee", "My Committee", "badge", Role.OFFICER, "Officer.py",
          Tab("My Committee", "/committee", "Officer.py", Role.OFFICER, built=True)),
    _page("treasury", "Treasury", "account_balance", Role.TREASURER, "Treasury.py",
          Tab("Treasury", "/treasury", "Treasury.py", Role.TREASURER, built=True)),
    # Opened from the profile menu, not the top bar.
    _page("alerts", "Alerts & Data Quality", "notifications", Role.MEMBER, "AlertsHub.py",
          Tab("Alerts & Reports", "/alerts", "Reports.py", built=True),
          Tab("Data Quality", "/alerts/data-quality", "DataQuality.py", Role.TREASURER, built=True),
          section=PROFILE),
    _page("reconciliation", "Reconciliation", "balance", Role.MEMBER, "Reconciliation.py",
          Tab("Reconciliation", "/reconciliation", "Reconciliation.py", built=True),
          section=PROFILE),
    _page("settings", "Settings", "settings", Role.TREASURER, "SettingsHub.py",
          Tab("Officer Access", "/settings", "OfficerAccess.py", Role.TREASURER, built=True, writers_only=True),
          Tab("Audit Log", "/settings/audit", "AuditLog.py", Role.TREASURER, built=True),
          section=PROFILE),
)

# Pages only a VP's navigation has (`ais_fmd.nav.VP_PAGES`).
VP_ONLY: tuple[Page, ...] = (
    _page("my-transactions", "My Transactions", "table_rows", Role.OFFICER, "MyTransactions.py",
          Tab("My Transactions", "/committee/transactions", "MyTransactions.py", Role.OFFICER, built=True)),
    _page("my-plan", "My Plan", "event_note", Role.OFFICER, "MyPlan.py",
          # One plan, two ways to work on it: the planner's calendar, and the same events as a spreadsheet.
          Tab("Planner", "/events/plan", "EventPlan.py", Role.OFFICER, built=True),
          Tab("Spreadsheet", "/committee/plan", "MyPlan.py", Role.OFFICER, built=True)),
)

BY_KEY: dict[str, Page] = {page.key: page for page in PAGES + VP_ONLY}
_BY_VIEW: dict[str, Page] = {page.view: page for page in PAGES + VP_ONLY}
# A VP's Assistant entry is the plain page; here it is the same route with one tab.
_BY_VIEW[_VIEWS + "Assistant.py"] = BY_KEY["assistant"]

# What `ais_fmd.nav.visible_pages` takes: {section: [(path, title, icon, role)]}.
STREAMLIT_PAGES: dict[str, list[tuple[str, str, str, Role]]] = {}
for _entry in PAGES:
    STREAMLIT_PAGES.setdefault(_entry.section, []).append(
        (_entry.view, _entry.title, f":material/{_entry.icon}:", _entry.role)
    )


def visible(identity: Identity) -> dict[str, list[Page]]:
    """The pages `identity` may open, by section, in navigation order."""
    answer = shared_nav.visible_pages(identity, STREAMLIT_PAGES)
    return {section: [_BY_VIEW[path] for path, *_ in entries] for section, entries in answer.items()}


def keys_for(identity: Identity) -> set[str]:
    return {page.key for pages in visible(identity).values() for page in pages}


def tabs_for(identity: Identity, page: Page) -> list[Tab]:
    """The hub tabs this identity may open, in order."""
    return [
        tab for tab in page.tabs
        if identity.can(tab.role) and (tab.for_vp or not identity.committee_scoped)
        and not (tab.writers_only and identity.read_only)
    ]


def href(identity: Identity, page: Page) -> str:
    """
    Where the navigation link goes: the first tab this person may open, as in the
    Streamlit hubs (a treasurer lands on Import & review, a member on All
    transactions). While pages are still being moved, a tab that exists here is
    preferred over one that does not.
    """
    allowed = tabs_for(identity, page)
    if not allowed:
        return page.route
    return next((tab.route for tab in allowed if tab.built), allowed[0].route)


def way_to(identity: Identity, page_key: str, route: str | None = None) -> str | None:
    """
    Where a link to a page leads for this person, or None if it is not theirs to open.

    `route` names one tab of a hub. Someone who may open the hub but not that tab
    (a Member and the Review Queue) lands on the tab they do get, as the Streamlit
    hub does when the tab it was asked for is not on offer.
    """
    if page_key not in keys_for(identity):
        return None
    page = BY_KEY[page_key]
    if route and any(tab.route == route for tab in tabs_for(identity, page)):
        return route
    return href(identity, page)


def landing(identity: Identity) -> str:
    """The first page in this person's navigation: Home, or My Committee for a VP."""
    primary = visible(identity).get("", [])
    return href(identity, primary[0]) if primary else "/"
