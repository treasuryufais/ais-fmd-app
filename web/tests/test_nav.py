"""The navigation: the same pages as the Streamlit app, for the same people."""

from __future__ import annotations

import ast
from pathlib import Path

import nav
from ais_fmd import nav as shared_nav

from .conftest import PEOPLE

ROOT = Path(__file__).resolve().parents[2]


def _streamlit_pages() -> dict[str, list[tuple[str, str, str, str]]]:
    """PAGES as written in the root app.py, read without running it."""
    tree = ast.parse((ROOT / "app.py").read_text(encoding="utf-8"))
    constants = {
        node.targets[0].id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.targets[0], ast.Name)
    }
    literal = next(
        node.value for node in tree.body
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "PAGES"
    )
    pages = {}
    for key, entries in zip(literal.keys, literal.values):
        section = key.value if isinstance(key, ast.Constant) else constants[key.id]
        pages[section] = [
            (path.value, title.value, icon.value, ast.unparse(role).removeprefix("auth."))
            for path, title, icon, role in (entry.elts for entry in entries.elts)
        ]
    return pages


def test_the_page_list_matches_the_streamlit_app():
    mine = {
        section: [(path, title, icon, f"Role.{role.name}") for path, title, icon, role in entries]
        for section, entries in nav.STREAMLIT_PAGES.items()
    }
    assert mine == _streamlit_pages()


def test_every_vp_page_has_a_route():
    for path, title, _icon, _role in shared_nav.VP_PAGES:
        assert nav._BY_VIEW[path].title == title


def test_routes_are_unique():
    routes = [tab.route for page in nav.PAGES + nav.VP_ONLY for tab in page.tabs]
    assert len(routes) == len(set(routes))


def _titles(person: str, section: str = "") -> list[str]:
    return [page.title for page in nav.visible(PEOPLE[person]).get(section, [])]


def test_a_member_sees_the_open_pages_only():
    assert _titles("member") == ["Home", "Dues", "Transactions", "Events", "Assistant"]
    assert _titles("member", nav.PROFILE) == ["Alerts & Data Quality", "Reconciliation"]


def test_a_vp_sees_their_five_pages_and_no_profile_pages():
    assert _titles("vp") == ["My Committee", "My Transactions", "My Plan", "Events", "Assistant"]
    assert _titles("vp", nav.PROFILE) == []
    assert nav.landing(PEOPLE["vp"]) == "/committee"


def test_the_treasurer_sees_everything():
    assert _titles("treasurer") == ["Home", "Dues", "Transactions", "Events", "Planner", "Assistant", "My Committee", "Treasury"]
    assert _titles("treasurer", nav.PROFILE) == ["Alerts & Data Quality", "Reconciliation", "Settings"]


def test_the_president_sees_everything_with_my_committee_after_home():
    assert _titles("president") == ["Home", "My Committee", "Dues", "Transactions", "Events", "Planner", "Assistant", "Treasury"]


def test_hub_tabs_follow_the_role():
    transactions, assistant = nav.BY_KEY["transactions"], nav.BY_KEY["assistant"]
    assert [t.label for t in nav.tabs_for(PEOPLE["member"], transactions)] == ["All transactions"]
    assert [t.label for t in nav.tabs_for(PEOPLE["treasurer"], transactions)] == ["Import & review", "All transactions", "Needs attention"]
    # Streamlit gives a VP the Assistant page itself, not the hub with Help.
    assert [t.label for t in nav.tabs_for(PEOPLE["vp"], assistant)] == ["Assistant"]
    assert [t.label for t in nav.tabs_for(PEOPLE["member"], assistant)] == ["Assistant", "Help"]
