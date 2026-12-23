"""
A rough budget, for a term the treasurer has not set a budget for yet (Mason, 2026-12-23).

VPs get the site before their budgets are ready. Until a committee's budget is set, its
pages plan against what it had in the same season a year before (Spring 2027: Spring
2026), or its most recent budget when it had none then, called "rough" wherever it
shows. It is worked out on the way to the page and never saved, so the moment the treasurer sets the real one, that is what shows.

The figure comes from the budgets the viewer is already given (`data.py`), so a VP's
rough budget is one they have seen before.
"""

from __future__ import annotations

import dataclasses
import re
from typing import Callable

import pandas as pd

import boot  # noqa: F401

from ais_fmd.config import vp_committees  # noqa: E402
from ais_fmd.domain import pace  # noqa: E402
from ais_fmd.domain.terms import ordered_semesters  # noqa: E402

_SEASONS = {"winter": 0, "spring": 1, "summer": 2, "fall": 3}


@dataclasses.dataclass(frozen=True)
class Rough:
    semester: str       # the term with no budget yet
    source: str         # the earlier term the figure is from
    amount: float


def season_year(name: str) -> tuple[int, int]:
    """(year, season) of "Spring 2027", in the order terms run; a name that is not one sorts last."""
    match = re.match(r"^\s*(spring|summer|fall|winter)\s+(\d{4})", name or "", re.I)
    return (int(match.group(2)), _SEASONS[match.group(1).lower()]) if match else (9999, 0)


def latest(terms: pd.DataFrame, semester: str, budget_for: Callable[[str], float]) -> tuple[str, float] | None:
    """
    The budget for the same season a year before `semester`, else the most recent one of any earlier term.

    Not an older one of the same season: Operations had no budget in Spring 2025 or 2026, and what it had
    last fall says more about Spring 2027 than what it had in Spring 2024.
    """
    now = season_year(semester)
    earlier = sorted((n for n in ordered_semesters(terms) if season_year(n) < now), key=season_year, reverse=True)
    figures = [(n, b) for n, b in ((n, budget_for(n)) for n in earlier) if b > 0]
    same = [f for f in figures if season_year(f[0]) == (now[0] - 1, now[1])]
    return (same or figures or [None])[0]


def fill(bundle, committee_id: int, semester: str):
    """
    (bundle, None) as it came when the committee has a budget for the semester, or the semester is over.

    Otherwise a copy of the bundle whose budgets hold the rough figure for this committee and semester, and the
    `Rough` to say so with. Everything worked out from that copy (the bar, the pace, the report) then agrees.
    """
    lines = vp_committees.budget_ids_for(committee_id)
    budgets, terms = bundle.budgets, bundle.terms
    row = terms[terms["Semester"] == semester] if not terms.empty else terms
    if not lines or row.empty or budgets.empty:
        return bundle, None
    clock = pace.term_clock(terms, semester)
    if clock is not None and clock.finished:
        return bundle, None

    ids = dict(zip(terms["Semester"], terms["TermID"]))
    mine = budgets[budgets["committeeid"].isin(lines)]

    def budget_for(name: str) -> float:
        return float(pd.to_numeric(mine.loc[mine["termid"] == ids[name], "budget_amount"], errors="coerce").fillna(0).sum())

    if budget_for(semester) > 0:
        return bundle, None
    found = latest(terms, semester, budget_for)
    if found is None:
        return bundle, None
    term_id = ids[semester]
    kept = budgets[~(budgets["committeeid"].isin(lines) & (budgets["termid"] == term_id))]
    guess = pd.DataFrame([{"committeeid": int(lines[0]), "termid": term_id, "budget_amount": found[1]}])
    filled = pd.concat([kept, guess], ignore_index=True)
    return dataclasses.replace(bundle, budgets=filled), Rough(semester=semester, source=found[0], amount=found[1])


def says(rough: Rough, title: str) -> str:
    """The one sentence under the word "rough", the same on every page."""
    return (f"The treasurer hasn't set {title}'s {rough.semester} budget yet, so this is what {title} had in "
            f"{rough.source}. Expect it to change.")
