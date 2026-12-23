"""
Who can sign in with Google, and as what (`ais_fmd/views/OfficerAccess.py`).

Two lists decide it, and the first wins: the officer mailboxes written into the
app (`ais_fmd/config/officer_roster.json`), then the people added on this page
(the `profiles` table). The page shows both, because "who has access" is not
answered by the second alone.
"""

from __future__ import annotations

import json
import re

import pandas as pd

from ais_fmd import auth
from ais_fmd.config.categories import BUDGETED_COMMITTEE_IDS, committee_label
from ais_fmd.data.backend import normalize_email

# Only committee heads sign in: a VP per committee, the Treasurer and the President.
# "member" and "admin" are still valid stored roles, but nobody is given them here.
ROLES = {"officer": "VP", "treasurer": "Treasurer", "president": "President"}
ROLE_HELP = {
    "officer": "Sees and adds to their own committee only.",
    "treasurer": "Full write access: uploads, categorisation, budgets, and this page.",
    "president": "Sees everything the treasurer sees; cannot change anything.",
}
STORED_ROLES = ROLES | {"member": "Member", "admin": "Admin", "vp": "VP"}
MOST_EMAIL, MOST_NAME = 254, 120
_EMAIL = re.compile(r"[^@\s<>\"',;]+@[^@\s<>\"',;]+\.[^@\s<>\"',;]+")


def committees() -> list[tuple[int, str]]:
    return [(cid, committee_label(cid)) for cid in BUDGETED_COMMITTEE_IDS]


def read(posted: dict[str, str]) -> tuple[dict, dict[str, str]]:
    """What the form asked for, and what is wrong with it field by field. Nothing is saved with any problem."""
    problems: dict[str, str] = {}
    email = normalize_email(posted.get("email", ""))
    if not email or len(email) > MOST_EMAIL or not _EMAIL.fullmatch(email):
        problems["email"] = "Enter a valid email address."
    name = " ".join(posted.get("name", "").split())
    if len(name) > MOST_NAME:
        problems["name"] = f"Keep the name under {MOST_NAME} characters."
    role = posted.get("role", "")
    if role not in ROLES:
        problems["role"] = "Choose VP, Treasurer or President."
    raw = posted.get("committee", "")
    committee = None
    if raw:
        if raw.isdigit() and int(raw) in BUDGETED_COMMITTEE_IDS:
            committee = int(raw)
        else:
            problems["committee"] = "That is not one of the committees."
    elif role == "officer":
        # A VP is defined by their committee. Saved without one they would sign in and see nothing.
        problems["committee"] = "A VP needs a committee. Pick one."
    return {"email": email, "name": name, "role": role, "committee": committee}, problems


def built_in() -> list[dict]:
    """The officer mailboxes in officer_roster.json, which win over anything saved here."""
    try:
        roster = json.loads(auth._ROSTER_PATH.read_text(encoding="utf-8"))  # noqa: SLF001
    except (OSError, ValueError):
        return []
    rows = []
    for email, entry in roster.items():
        if email.startswith("_") or not isinstance(entry, dict):
            continue
        committee = entry.get("committee")
        rows.append({
            "email": email, "role": STORED_ROLES.get(str(entry.get("role") or "").lower(), str(entry.get("role") or "—")),
            "committee": committee_label(committee) or "—",
        })
    return rows


def listed(profiles: pd.DataFrame) -> list[dict]:
    """The people added on this page, as the table shows them."""
    fixed = {row["email"] for row in built_in()}
    rows = []
    for row in profiles.to_dict("records"):
        email = str(row.get("email") or "")
        committee = row.get("committee_id")
        name = row.get("display_name")
        role = str(row.get("role") or "")
        rows.append({
            "email": email, "name": "" if name is None or pd.isna(name) else str(name),
            "role": STORED_ROLES.get(role, role or "—"), "role_key": role if role in ROLES else "",
            "committee": committee_label(int(committee)) if pd.notna(committee) else "—",
            "committee_id": int(committee) if pd.notna(committee) else None,
            "shadowed": email.lower() in fixed,
        })
    return rows
