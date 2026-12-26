"""
Which semester a VP's pages open on.

The shared rule (`terms.default_semester`) is the latest term with a charge in it, which is right for the treasurer
but leaves a VP on last semester from its last day until the first charge of the next one is uploaded. Most VPs are
new each semester, so over that stretch they saw somebody else's spending (Mason, 2026-12-24). Once that term is
over, a VP's pages open on the next one the treasurer has set up. Earlier terms stay in every Semester picker.

Closing (locking) a term has no part in this: that only makes its charges read-only.
"""

from __future__ import annotations

import pandas as pd

from ais_fmd.auth import Identity
from ais_fmd.domain import pace
from ais_fmd.domain.terms import date_range_for_semester, default_semester, ordered_semesters


def today() -> pd.Timestamp:
    return pd.Timestamp.today().normalize()


def term_over(terms: pd.DataFrame, semester: str | None) -> bool:
    """The term's last day has passed. Between terms, the semester to work on is the next one."""
    clock = pace.term_clock(terms, semester) if semester else None
    return clock is not None and clock.finished


def opens_on(identity: Identity, bundle) -> str | None:
    """The semester this person's pages open on when the address names none."""
    usual = default_semester(bundle.transactions, bundle.terms)
    if not identity.committee_scoped or usual is None or not term_over(bundle.terms, usual):
        return usual
    order = ordered_semesters(bundle.terms)
    for name in order[order.index(usual) + 1:]:
        window = date_range_for_semester(bundle.terms, name)
        if window is not None and pd.notna(window[1]) and pd.Timestamp(window[1]) >= today():
            return name
    return usual


def is_fresh(identity: Identity, bundle, semester: str | None) -> bool:
    """A VP is on the semester that comes next, and no charge of anybody's is in it yet."""
    return semester is not None and semester == opens_on(identity, bundle) != default_semester(bundle.transactions, bundle.terms)
